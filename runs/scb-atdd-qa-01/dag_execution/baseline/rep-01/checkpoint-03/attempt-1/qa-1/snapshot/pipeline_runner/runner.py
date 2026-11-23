"""Static validation and job execution."""
import json
import os
import re
import signal
import subprocess
import sys
import time

from .cache import (CacheStore, compute_keys, merge_overrides, normalize_task_cache,
                    public_config, snapshot)
from .errors import CacheError, InvalidPipe
from .evaluator import (BUILTINS, CachedTaskRef, Context, Evaluator, RequiresFailed, ReturnSignal,
                        BreakSignal, ContinueSignal, eval_const)
from .exprparser import walk_exprs, walk_stmts
from .values import cast_env, check_value, to_shell_str, to_str

PARAM_REF_RE = re.compile(r"\$\{\s*params\.([A-Za-z_][A-Za-z0-9_]*)\s*\}")
WORKSPACE_RE = re.compile(r"\$\{\s*workspace\s*\}")
OUTPUT_RE = re.compile(r"\$\{\s*output\s*\}")
ENV_RE = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}|\$([A-Za-z_][A-Za-z0-9_]*)")
CLEAN_MAP = {"‘": "'", "’": "'", "“": '"', "”": '"'}
TIMEOUT_EXIT = 124


# ---------------------------------------------------------------- validation
def literal_value(node):
    """Return (True, value) if node is a compile-time literal."""
    k = node[0]
    if k in ("num", "bool"):
        return True, node[1]
    if k == "str" and "${" not in node[1]:
        return True, node[1].replace("\\$", "$")
    if k == "dict":
        out = {}
        for key, x in node[1]:
            ok, v = literal_value(x)
            if not ok:
                return False, None
            out[key] = v
        return True, out
    if k == "list":
        out = []
        for x in node[1]:
            ok, v = literal_value(x)
            if not ok:
                return False, None
            out.append(v)
        return True, out
    return False, None


def check_call_static(task, args, kwargs, where):
    params = task.params
    if len(args) > len(params):
        raise InvalidPipe("%s: task %r takes %d argument(s), got %d"
                          % (where, task.name, len(params), len(args)))
    given = {}
    for i, a in enumerate(args):
        given[params[i].name] = a
    for k, a in kwargs:
        if task.param(k) is None:
            raise InvalidPipe("%s: task %r has no parameter %r" % (where, task.name, k))
        if k in given:
            raise InvalidPipe("%s: multiple values for parameter %r of task %r"
                              % (where, k, task.name))
        given[k] = a
    for p in params:
        if p.name not in given:
            if p.default_node is None:
                raise InvalidPipe("%s: missing argument %r for task %r"
                                  % (where, p.name, task.name))
            continue
        ok, v = literal_value(given[p.name])
        if ok:
            check_value(v, p.type, "parameter %r of task %r" % (p.name, task.name))


def eval_default(task, p, env):
    node = p.default_node
    what = "default of parameter %r in task %r" % (p.name, task.name)
    if node[0] == "env" or (node[0] == "dollar" and not node[1].startswith("params.")
                            and node[1] not in ("workspace", "output")):
        if node[1] not in env:
            raise InvalidPipe("environment variable %r used in %s is not defined"
                              % (node[1], what))
        return cast_env(env[node[1]], p.type, what)
    for sub in walk_exprs(node):
        if sub[0] in ("var", "call") or (sub[0] == "dollar"):
            raise InvalidPipe("%s must be a constant" % what)
    try:
        val = eval_const(node, env)
    except InvalidPipe as e:
        raise InvalidPipe("%s: %s" % (what, e.msg))
    return check_value(val, p.type, what)


def check_param_refs(task, text, where):
    for m in PARAM_REF_RE.finditer(text):
        if task.param(m.group(1)) is None:
            raise InvalidPipe("task %r %s references undefined parameter %r"
                              % (task.name, where, m.group(1)))


def validate(tasks_list, env):
    tasks = {}
    for t in tasks_list:
        if t.name in tasks:
            raise InvalidPipe("duplicate task %r" % t.name)
        if t.name in BUILTINS:
            raise InvalidPipe("task name %r shadows a builtin function" % t.name)
        tasks[t.name] = t
    graph = {}
    for t in tasks_list:
        t.defaults = {}
        for p in t.params:
            if p.default_node is not None:
                t.defaults[p.name] = eval_default(t, p, env)
        if t.run:
            check_param_refs(t, t.run, "run")
        if t.output:
            check_param_refs(t, t.output, "output")
        deps = set()
        graph[t.name] = deps
        if t.requires:
            check_exprs(t, tasks, t.requires, "requires", deps)
        for name, body in t.success:
            check_exprs(t, tasks, body, "success %r" % name, None)
    # cycle detection
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}

    def dfs(n, path):
        color[n] = GREY
        for d in sorted(graph[n]):
            if color[d] == GREY:
                cyc = path[path.index(d):] + [d] if d in path else [n, d]
                raise InvalidPipe("circular dependency: %s" % " -> ".join(cyc))
            if color[d] == WHITE:
                dfs(d, path + [d])
        color[n] = BLACK

    for n in graph:
        if color[n] == WHITE:
            dfs(n, [n])
    return tasks


def collect_cached_decls(stmts):
    """Return the list of cached_decl statements found in stmts."""
    return [s for s in walk_stmts(stmts) if s[0] == "cached_decl"]


def check_exprs(task, tasks, stmts, where, deps):
    cached = {}
    for decl in collect_cached_decls(stmts):
        if deps is None:
            raise InvalidPipe("task %r %s: CachedTask() only allowed in requires"
                              % (task.name, where))
        if decl[1] not in tasks:
            raise InvalidPipe("task %r %s: undefined task %r" % (task.name, where, decl[1]))
        if decl[2] in BUILTINS:
            raise InvalidPipe("task %r %s: cannot shadow builtin %r"
                              % (task.name, where, decl[2]))
        cached.setdefault(decl[2], set()).add(decl[1])
        deps.add(decl[1])
    for node in walk_exprs(stmts):
        k = node[0]
        if k == "dollar" and node[1].startswith("params."):
            if task.param(node[1][len("params."):]) is None:
                raise InvalidPipe("task %r %s references undefined parameter %r"
                                  % (task.name, where, node[1][len("params."):]))
        elif k == "str":
            check_param_refs(task, node[1], where)
        elif k == "call":
            name = node[1]
            if name in ("fail", "fails"):
                if deps is None:
                    raise InvalidPipe("task %r %s: %s() only allowed in requires"
                                      % (task.name, where, name))
                if (len(node[2]) != 1 or node[3] or node[2][0][0] != "call"
                        or node[2][0][1] in BUILTINS):
                    raise InvalidPipe("task %r %s: %s() expects a single task call"
                                      % (task.name, where, name))
            elif name in BUILTINS:
                continue
            elif name in cached:
                for base in sorted(cached[name]):
                    check_call_static(tasks[base], node[2], node[3],
                                      "task %r %s" % (task.name, where))
            elif name in tasks:
                if deps is None:
                    raise InvalidPipe("task %r %s: task calls not allowed in success"
                                      % (task.name, where))
                deps.add(name)
                check_call_static(tasks[name], node[2], node[3],
                                  "task %r %s" % (task.name, where))
            else:
                raise InvalidPipe("task %r %s: undefined task %r" % (task.name, where, name))


# ---------------------------------------------------------------- execution
class Job:
    def __init__(self, job_id, task, params, parent, cwd, output):
        self.id = job_id
        self.task = task
        self.params = params
        self.parent = parent
        self.cwd = cwd
        self.output = output


def clean_text(s):
    for k, v in CLEAN_MAP.items():
        s = s.replace(k, v)
    return s


def is_within(path, root):
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


class Runner:
    def __init__(self, tasks, workspace, env, jobs_fh, cache_global=None):
        self.tasks = tasks
        self.workspace = workspace
        self.real_workspace = os.path.realpath(workspace)
        self.env = env
        self.jobs_fh = jobs_fh
        self.next_id = 1
        self.stack = []
        self.cache_global = cache_global or {"enabled": True, "location": None,
                                             "force_refresh": []}
        self.cache_stores = {}
        self.cache_cfgs = {}
        self.check_cached_decls()
        if self.cache_global["enabled"]:
            for t in tasks.values():
                if t.cache is None or t.name in self.cache_global["force_refresh"]:
                    continue
                cfg = normalize_task_cache(t)
                if cfg["enabled"]:
                    self.cache_cfgs[t.name] = cfg
            for t in sorted(self.cache_cfgs):
                self.cache_store(self.cache_cfgs[t])

    def check_cached_decls(self):
        """Statically validate CachedTask() overrides with literal values."""
        for t in self.tasks.values():
            for decl in collect_cached_decls(t.requires):
                base = self.tasks[decl[1]]
                vals = []
                for path, node in decl[3]:
                    ok, v = literal_value(node)
                    if not ok:
                        break
                    vals.append((path, v))
                else:
                    normalize_task_cache(base, merge_overrides(base, vals, decl[4]))

    def make_cached_ref(self, task_name, overrides, positional=0):
        task = self.tasks.get(task_name)
        if task is None:
            raise InvalidPipe("undefined task %r" % task_name)
        cfg = normalize_task_cache(task, merge_overrides(task, overrides, positional))
        if (not cfg["enabled"] or not self.cache_global["enabled"]
                or task_name in self.cache_global["force_refresh"]):
            return CachedTaskRef(task_name, False)
        self.cache_store(cfg)
        return CachedTaskRef(task_name, cfg)

    def cache_store(self, cfg):
        loc = cfg["location"]
        if not cfg.get("_location_set") and self.cache_global.get("location"):
            loc = self.cache_global["location"]
        loc = os.path.expanduser(loc)
        loc = os.path.normpath(loc if os.path.isabs(loc)
                               else os.path.join(self.workspace, loc))
        store = self.cache_stores.get(loc)
        if store is None:
            try:
                os.makedirs(loc, exist_ok=True)
            except OSError as e:
                raise CacheError("cannot create cache directory %r: %s"
                                 % (loc, e.strerror or e))
            if not os.access(loc, os.W_OK):
                raise CacheError("cache directory %r is not writable" % loc)
            store = CacheStore(loc)
            self.cache_stores[loc] = store
        return store

    def resolve_inputs(self, job):
        if job.task.inputs is None:
            return None, None
        pats = []
        for pat in job.task.inputs:
            s = PARAM_REF_RE.sub(lambda m: to_shell_str(job.params[m.group(1)]), pat)
            s = WORKSPACE_RE.sub(lambda m: self.workspace, s)
            s = OUTPUT_RE.sub(lambda m: job.cwd, s)
            pats.append(s)
        shown = [os.path.normpath(p if os.path.isabs(p) else os.path.join(job.cwd, p))
                 for p in pats]
        return pats, shown

    def emit(self, event, job, **extra):
        rec = {"event": event, "job_id": job.id, "task": job.task.name,
               "parent": job.parent.id if job.parent else None}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def bind(self, task, args, kwargs):
        params = task.params
        if len(args) > len(params):
            raise InvalidPipe("task %r takes %d argument(s), got %d"
                              % (task.name, len(params), len(args)))
        values = {}
        for i, v in enumerate(args):
            values[params[i].name] = v
        for k, v in kwargs:
            if task.param(k) is None:
                raise InvalidPipe("task %r has no parameter %r" % (task.name, k))
            if k in values:
                raise InvalidPipe("multiple values for parameter %r of task %r"
                                  % (k, task.name))
            values[k] = v
        out = {}
        for p in params:
            if p.name in values:
                out[p.name] = check_value(values[p.name], p.type,
                                          "parameter %r of task %r" % (p.name, task.name))
            elif p.name in task.defaults:
                v = task.defaults[p.name]
                out[p.name] = list(v) if isinstance(v, list) else v
            else:
                raise InvalidPipe("missing argument %r for task %r" % (p.name, task.name))
        return out

    def resolve_output(self, task, params, parent_cwd):
        if task.output is None:
            return None, parent_cwd
        s = PARAM_REF_RE.sub(lambda m: to_shell_str(params[m.group(1)]), task.output)
        s = WORKSPACE_RE.sub(lambda m: self.workspace, s)

        def env_repl(m):
            name = m.group(1) or m.group(2)
            return self.env.get(name, "")
        s = ENV_RE.sub(env_repl, s)
        path = s if os.path.isabs(s) else os.path.join(parent_cwd, s)
        path = os.path.normpath(path)
        real = os.path.realpath(path)
        if not is_within(real, self.real_workspace):
            raise InvalidPipe("output path %r of task %r escapes the workspace"
                              % (s, task.name))
        if is_within(path, os.path.normpath(self.workspace)):
            display = os.path.relpath(path, self.workspace)
        else:
            display = os.path.relpath(real, self.real_workspace)
        return display, path

    def run_task(self, name, args, kwargs, parent, cache_cfg=None):
        task = self.tasks.get(name)
        if task is None:
            raise InvalidPipe("undefined task %r" % name)
        if name in self.stack:
            raise InvalidPipe("recursive call to task %r" % name)
        params = self.bind(task, args, kwargs)
        parent_cwd = parent.cwd if parent else self.workspace
        output, cwd = self.resolve_output(task, params, parent_cwd)
        job = Job(self.next_id, task, params, parent, cwd, output)
        job.cache_cfg = cache_cfg
        self.next_id += 1
        self.stack.append(name)
        try:
            return self.execute(job)
        finally:
            self.stack.pop()

    def execute(self, job):
        task = job.task
        start = time.time()
        self.emit("TASK_STARTED", job, params=job.params)
        os.makedirs(job.cwd, exist_ok=True)
        record = {"job_id": job.id, "task": task.name, "params": job.params,
                  "stdout": "", "stderr": "", "timed_out": False, "success": {},
                  "output": job.output, "exit_code": None,
                  "parent": job.parent.id if job.parent else None, "duration": 0.0}
        patterns, shown_inputs = self.resolve_inputs(job)
        cfg = getattr(job, "cache_cfg", None)
        if cfg is None:
            cfg = self.cache_cfgs.get(task.name)
        elif cfg is False:
            cfg = None
        record["inputs"] = shown_inputs
        record["cache"] = public_config(cfg) if cfg else None
        if cfg:
            record["cache_hit"] = False
            record["cache_key"] = None

        if task.requires:
            ctx = Context(job.params, self.workspace, job.cwd, self.env, "requires",
                          runner=self, job=job)
            ok = True
            try:
                Evaluator(ctx).run_block(task.requires)
            except RequiresFailed:
                ok = False
            except ReturnSignal as r:
                ok = r.value is None or bool(r.value)
            except (BreakSignal, ContinueSignal):
                pass
            if not ok:
                record["duration"] = round(time.time() - start, 4)
                self.write_record(record)
                self.emit("TASK_FAILED", job, reason="requires failed")
                return False

        store = key = None
        if cfg:
            store = self.cache_store(cfg)
            all_keys = compute_keys(task, cfg, job.params, patterns, job.cwd,
                                    self.workspace)
            key = all_keys[1] if cfg["strategy"] == "content" else all_keys[0]
            record["cache_key"] = key
            self.emit("CACHE_CHECK", job, cache_key=key, strategy=cfg["strategy"])
            entry = store.lookup(key, cfg)
            if entry is not None:
                store.restore(key, entry, job.cwd, overwrite=task.output is not None)
                record["stdout"] = entry.get("stdout", "")
                record["stderr"] = entry.get("stderr", "")
                record["exit_code"] = entry.get("exit_code")
                record["timed_out"] = False
                record["success"] = entry.get("success", {})
                record["cache_hit"] = True
                ok = bool(entry.get("ok"))
                self.emit("CACHE_HIT", job, cache_key=key)
                record["duration"] = round(time.time() - start, 4)
                self.write_record(record)
                self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job,
                          exit_code=record["exit_code"], success=record["success"],
                          cached=True)
                return ok
            self.emit("CACHE_MISS", job, cache_key=key)

        excl = set(os.path.normpath(st) for st in self.cache_stores)
        before = snapshot(job.cwd, excl) if cfg else None
        self.emit("TASK_RUNNING", job)
        result = {"stdout": "", "stderr": "", "exit_code": None}
        timed_out = False
        if task.run is not None:
            result, timed_out = self.run_command(job)
        record["stdout"] = result["stdout"]
        record["stderr"] = result["stderr"]
        record["exit_code"] = result["exit_code"]
        record["timed_out"] = timed_out

        crit = {}
        ctx = Context(job.params, self.workspace, job.cwd, self.env, "success",
                      result=result, job=job)
        for name, body in task.success:
            crit[name] = self.eval_criterion(ctx, body)
        record["success"] = crit
        if timed_out:
            ok = False
        elif task.success:
            ok = all(crit.values())
        else:
            ok = result["exit_code"] in (0, None)
        if cfg and not timed_out:
            after = snapshot(job.cwd, excl)
            if task.output is not None:
                files = sorted(after)
            else:
                files = sorted(f for f, st in after.items() if before.get(f) != st)
            payload = {"stdout": record["stdout"], "stderr": record["stderr"],
                       "exit_code": record["exit_code"], "success": crit,
                       "ok": ok, "task": task.name, "params": job.params}
            store.store(key, payload, job.cwd, files)
            for other in all_keys:
                if other != key:
                    store.store(other, payload, job.cwd, files)
        record["duration"] = round(time.time() - start, 4)
        self.write_record(record)
        self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job,
                  exit_code=record["exit_code"], success=crit)
        return ok

    @staticmethod
    def eval_criterion(ctx, body):
        ctx.vars = {}
        ev = Evaluator(ctx)
        if len(body) == 1 and body[0][0] == "expr":
            return bool(ev.eval(body[0][1]))
        try:
            ev.run_block(body)
        except ReturnSignal as r:
            v = r.value
            if isinstance(v, list):
                raise InvalidPipe("success criterion returned a list")
            return bool(v)
        except (BreakSignal, ContinueSignal):
            pass
        return False

    def run_command(self, job):
        script = PARAM_REF_RE.sub(lambda m: to_shell_str(job.params[m.group(1)]),
                                  job.task.run)
        script = WORKSPACE_RE.sub(lambda m: self.workspace, script)
        script = OUTPUT_RE.sub(lambda m: job.cwd, script)
        timeout = job.task.timeout
        proc = subprocess.Popen(["/bin/sh", "-c", script], cwd=job.cwd, env=self.env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        timed_out = False
        try:
            out, err = proc.communicate(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            out, err = proc.communicate()
            code = TIMEOUT_EXIT
        return ({"stdout": clean_text(out.decode("utf-8", errors="replace")),
                 "stderr": clean_text(err.decode("utf-8", errors="replace")),
                 "exit_code": code}, timed_out)

    def write_record(self, record):
        self.jobs_fh.write(json.dumps(record) + "\n")
        self.jobs_fh.flush()
