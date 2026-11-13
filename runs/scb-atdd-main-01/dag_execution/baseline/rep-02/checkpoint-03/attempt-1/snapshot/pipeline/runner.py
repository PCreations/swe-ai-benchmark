"""Static validation and execution of pipelines."""
import json
import os
import re
import shutil
import signal
import subprocess
import time

from .cache import CacheStore, compute_key, merge_overrides, normalize_cache
from .errors import InvalidPipe, SyntaxErr
from .interp import (BUILTINS, CachedAlias, Context, Interp, RequiresFailed,
                     cast_string, coerce, to_str)

REF_RE = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\s*\}")


# ---------------------------------------------------------------- static analysis
def _walk_exprs(stmts):
    """Yield every expression node in a statement list (recursively)."""
    for s in stmts:
        k = s[0]
        if k == "expr":
            yield from _walk_expr(s[1])
        elif k == "decl":
            if s[3] is not None:
                yield from _walk_expr(s[3])
        elif k == "assign":
            yield from _walk_expr(s[1])
            yield from _walk_expr(s[3])
        elif k == "if":
            for c, b in s[1]:
                yield from _walk_expr(c)
                yield from _walk_exprs(b)
            if s[2]:
                yield from _walk_exprs(s[2])
        elif k == "while":
            yield from _walk_expr(s[1])
            yield from _walk_exprs(s[2])
        elif k == "for":
            for part in (s[1], s[3]):
                if part is not None:
                    yield from _walk_exprs([part])
            if s[2] is not None:
                yield from _walk_expr(s[2])
            yield from _walk_exprs(s[4])
        elif k == "return":
            if s[1] is not None:
                yield from _walk_expr(s[1])
        elif k == "cached":
            for _, v in s[3]:
                yield from _walk_expr(v)


def _walk_cached(stmts):
    """Yield every CachedTask declaration statement (recursively)."""
    for s in stmts:
        k = s[0]
        if k == "cached":
            yield s
        elif k == "if":
            for _, b in s[1]:
                yield from _walk_cached(b)
            if s[2]:
                yield from _walk_cached(s[2])
        elif k == "while":
            yield from _walk_cached(s[2])
        elif k == "for":
            yield from _walk_cached(s[4])


def _walk_expr(e):
    yield e
    k = e[0]
    if k == "list":
        for x in e[1]:
            yield from _walk_expr(x)
    elif k == "un":
        yield from _walk_expr(e[2])
    elif k == "bin":
        yield from _walk_expr(e[2])
        yield from _walk_expr(e[3])
    elif k == "idx":
        yield from _walk_expr(e[1])
        yield from _walk_expr(e[2])
    elif k == "call":
        for a in e[2]:
            yield from _walk_expr(a)
        for _, a in e[3]:
            yield from _walk_expr(a)
    elif k == "dict":
        for _, a in e[1]:
            yield from _walk_expr(a)


class _NotStatic(Exception):
    pass


def _static_cached_value(e):
    if e[0] == "dict":
        return {k: _static_cached_value(v) for k, v in e[1]}
    if e[0] == "list":
        return [_static_cached_value(v) for v in e[1]]
    if e[0] == "var":
        if e[1] in ("null", "none", "None", "NULL"):
            return None
        raise _NotStatic()
    if _is_literal(e):
        return _literal_value(e)
    raise _NotStatic()


def _is_literal(e):
    if e[0] == "lit":
        return True
    if e[0] == "list":
        return all(_is_literal(x) for x in e[1])
    if e[0] == "un" and e[1] == "-" and e[2][0] == "lit":
        return True
    return False


def _literal_value(e):
    if e[0] == "lit":
        return e[1]
    if e[0] == "list":
        return [_literal_value(x) for x in e[1]]
    return -e[2][1]


def check_param_refs(task, text, where):
    names = {p[0] for p in task.params}
    for m in REF_RE.finditer(text):
        ref = m.group(1)
        if ref.startswith("params.") and ref[7:] not in names:
            raise InvalidPipe("task '%s' %s references unknown parameter '%s'" % (task.name, where, ref[7:]))


def bind_args(task, args, kwargs, env, what=None):
    """Bind call arguments to task params. Returns ordered dict of values."""
    what = what or "task '%s'" % task.name
    params = task.params
    if len(args) > len(params):
        raise InvalidPipe("%s takes %d argument(s), got %d" % (what, len(params), len(args)))
    values = {}
    for (pname, ptype, _), v in zip(params, args):
        values[pname] = coerce(v, ptype, "parameter '%s' of %s" % (pname, what))
    pmap = {p[0]: p for p in params}
    for k, v in kwargs:
        if k not in pmap:
            raise InvalidPipe("%s has no parameter '%s'" % (what, k))
        if k in values:
            raise InvalidPipe("%s got multiple values for parameter '%s'" % (what, k))
        values[k] = coerce(v, pmap[k][1], "parameter '%s' of %s" % (k, what))
    out = {}
    for pname, ptype, default in params:
        if pname in values:
            out[pname] = values[pname]
        elif default is not None:
            out[pname] = eval_default(task, pname, ptype, default, env)
        else:
            raise InvalidPipe("%s missing argument '%s'" % (what, pname))
    return out


def eval_default(task, pname, ptype, node, env):
    what = "default of parameter '%s' in task '%s'" % (pname, task.name)
    if node[0] in ("env", "ref") and not (node[0] == "ref" and node[1].startswith("params.")):
        name = node[1]
        if node[0] == "ref" and name == "workspace":
            raise InvalidPipe("%s cannot use ${workspace}" % what)
        if name not in env:
            raise InvalidPipe("%s: environment variable '%s' is not defined" % (what, name))
        raw = env[name]
        if ptype.startswith("list"):
            raise InvalidPipe("%s: list parameters cannot use environment variables" % what)
        return cast_string(raw, ptype, what)
    if not _is_literal(node):
        raise InvalidPipe("%s must be a literal value" % what)
    return coerce(_literal_value(node), ptype, what)


def validate(tasks, env):
    graph = {}
    for name, task in tasks.items():
        if task.run is None and task.requires is None:
            raise InvalidPipe("task '%s' must have a run or requires field" % name)
        for pname, ptype, default in task.params:
            if default is not None:
                eval_default(task, pname, ptype, default, env)
        if task.run is not None:
            check_param_refs(task, task.run, "run")
        if task.output is not None:
            check_param_refs(task, task.output, "output")
        for inp in task.inputs or []:
            check_param_refs(task, inp, "inputs")
        names = {p[0] for p in task.params}
        deps = []
        exprs = []
        aliases = {}
        for st in _walk_cached(task.requires or []):
            _, tname, var, overrides, _line = st
            if tname not in tasks:
                raise InvalidPipe("task '%s' requires undefined task '%s'" % (name, tname))
            if tname in BUILTINS or var in BUILTINS:
                raise InvalidPipe("invalid CachedTask declaration in task '%s'" % name)
            aliases[var] = tname
            deps.append(tname)
            try:
                vals = [(path, _static_cached_value(v)) for path, v in overrides]
            except _NotStatic:
                continue
            normalize_cache(tasks[tname], merge_overrides(tasks[tname], vals))
        if task.requires:
            exprs.extend(("requires", e) for e in _walk_exprs(task.requires))
        for _, (kind, body) in task.success:
            nodes = _walk_expr(body) if kind == "expr" else _walk_exprs(body)
            exprs.extend(("success", e) for e in nodes)
        for mode, e in exprs:
            if e[0] == "ref" and e[1].startswith("params.") and e[1][7:] not in names:
                raise InvalidPipe("task '%s' references unknown parameter '%s'" % (name, e[1][7:]))
            if e[0] != "call":
                continue
            cname = e[1]
            if cname in BUILTINS:
                if cname in ("fail", "fails"):
                    if mode != "requires":
                        raise InvalidPipe("'%s' only allowed in requires (task '%s')" % (cname, name))
                    if len(e[2]) != 1 or e[3] or e[2][0][0] != "call" or e[2][0][1] in BUILTINS:
                        raise InvalidPipe("'%s' expects a single task call (task '%s')" % (cname, name))
                continue
            if mode != "requires":
                raise InvalidPipe("unknown function '%s' in success of task '%s'" % (cname, name))
            if cname in aliases and cname not in tasks:
                cname = aliases[cname]
            if cname not in tasks:
                raise InvalidPipe("task '%s' requires undefined task '%s'" % (name, cname))
            deps.append(cname)
            # static argument check where possible
            target = tasks[cname]
            if len(e[2]) > len(target.params):
                raise InvalidPipe("task '%s' takes %d argument(s), got %d" % (cname, len(target.params), len(e[2])))
            pmap = {p[0]: p for p in target.params}
            given = set(p[0] for p in target.params[:len(e[2])])
            for (pname, ptype, _), a in zip(target.params, e[2]):
                if _is_literal(a):
                    coerce(_literal_value(a), ptype, "parameter '%s' of task '%s'" % (pname, cname))
            for k, a in e[3]:
                if k not in pmap:
                    raise InvalidPipe("task '%s' has no parameter '%s'" % (cname, k))
                if k in given:
                    raise InvalidPipe("task '%s' got multiple values for parameter '%s'" % (cname, k))
                given.add(k)
                if _is_literal(a):
                    coerce(_literal_value(a), pmap[k][1], "parameter '%s' of task '%s'" % (k, cname))
            for pname, _, default in target.params:
                if pname not in given and default is None:
                    raise InvalidPipe("call to task '%s' missing argument '%s'" % (cname, pname))
        graph[name] = deps
    # cycle detection
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in tasks}

    def dfs(n, stack):
        color[n] = GREY
        stack.append(n)
        for d in graph.get(n, []):
            if color[d] == GREY:
                cyc = stack[stack.index(d):] + [d]
                raise InvalidPipe("circular dependency: %s" % " -> ".join(cyc))
            if color[d] == WHITE:
                dfs(d, stack)
        stack.pop()
        color[n] = BLACK

    for n in tasks:
        if color[n] == WHITE:
            dfs(n, [])


def prepare_cache(tasks, cache_cfg):
    """Attach the effective (normalized) cache config to every task."""
    for name, task in tasks.items():
        task.cache_cfg = None
        if task.cache is None:
            continue
        task.cache_cfg = effective_cache(task, task.cache, cache_cfg)


def effective_cache(task, raw, cache_cfg, alias_name=None):
    """Normalize a raw cache block; None if caching is off for this call."""
    force = set(cache_cfg.get("force_refresh") or [])
    cfg = normalize_cache(task, raw, cache_cfg.get("location"))
    if not cache_cfg.get("enabled", True) or task.name in force or (
            alias_name is not None and alias_name in force):
        return None
    return cfg if cfg["enabled"] else None


# ---------------------------------------------------------------- runtime
def fmt_value(v):
    if isinstance(v, list):
        return " ".join(fmt_value(x) for x in v)
    return to_str(v)


def clean_text(s):
    return s.replace("‘", "'").replace("’", "'")


def within(path, root):
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Runner:
    def __init__(self, tasks, workspace, output_dir, env, cache_cfg=None):
        self.tasks = tasks
        self.workspace = os.path.abspath(workspace)
        self.output_dir = os.path.abspath(output_dir)
        self.env = env  # merged env used for $VAR resolution
        self.proc_env = dict(os.environ)
        self.proc_env.update(env)
        self.counter = 0
        self.cache_cfg = cache_cfg or {}
        self.stores = {}
        self.stack = []
        self.jobs_path = os.path.join(self.output_dir, "jobs.jsonl")
        with open(self.jobs_path, "w"):
            pass

    def emit(self, event, job_id, **extra):
        rec = {"event": event, "job_id": job_id}
        rec.update(extra)
        print(json.dumps(rec), flush=True)

    def substitute(self, text, params, cwd, allow_output=True):
        def rep(m):
            ref = m.group(1)
            if ref.startswith("params."):
                p = ref[7:]
                if p not in params:
                    raise InvalidPipe("unknown parameter '%s'" % p)
                return fmt_value(params[p])
            if ref == "workspace":
                return self.workspace
            if ref == "output" and allow_output:
                return cwd
            return m.group(0)
        return REF_RE.sub(rep, text)

    def run_entry(self, name, args, kwargs):
        if name not in self.tasks:
            raise InvalidPipe("entry task '%s' is not defined" % name)
        return self.run_job(name, args, kwargs, None, self.workspace)

    def make_cached(self, tname, overrides, line, var=None):
        if tname not in self.tasks:
            raise InvalidPipe("undefined task '%s' (line %d)" % (tname, line))
        task = self.tasks[tname]
        raw = merge_overrides(task, overrides)
        return CachedAlias(tname, effective_cache(task, raw, self.cache_cfg, var))

    def run_job(self, name, args, kwargs, parent, parent_cwd, alias=None):
        if name not in self.tasks:
            raise InvalidPipe("undefined task '%s'" % name)
        if name in self.stack:
            raise InvalidPipe("recursive call to task '%s'" % name)
        task = self.tasks[name]
        params = bind_args(task, args, kwargs, self.env)

        output_str = None
        cwd = parent_cwd
        if task.output is not None:
            output_str = self.substitute(task.output, params, parent_cwd, allow_output=False)
            if os.path.isabs(output_str):
                cwd = os.path.normpath(output_str)
            else:
                cwd = os.path.normpath(os.path.join(parent_cwd, output_str))
            if not within(cwd, self.workspace):
                raise InvalidPipe("output path '%s' of task '%s' escapes the workspace" % (output_str, name))

        self.counter += 1
        job_id = self.counter
        start = time.time()
        self.emit("TASK_STARTED", job_id, task=name, params=params, parent=parent)
        if output_str is not None:
            os.makedirs(cwd, exist_ok=True)

        self.stack.append(name)
        try:
            req_ok = True
            if task.requires is not None:
                def call_task(cname, cargs, ckw, line, alias=None):
                    return self.run_job(cname, cargs, ckw, job_id, cwd, alias=alias)
                ctx = Context(self.workspace, cwd, params, self.env, "requires",
                              call_task=call_task, make_cached=self.make_cached)
                try:
                    rv = Interp(ctx).run_program(task.requires)
                    if rv is not None and rv is False:
                        req_ok = False
                except RequiresFailed:
                    req_ok = False
        finally:
            self.stack.pop()

        stdout = ""
        stderr = ""
        exit_code = None
        timed_out = False
        success = {}
        ok = False
        inputs = None
        if task.inputs is not None:
            inputs = []
            for inp in task.inputs:
                v = self.substitute(inp, params, cwd)
                if not os.path.isabs(v):
                    v = os.path.join(cwd, v)
                inputs.append(os.path.normpath(v))
        ccfg = alias.cfg if alias is not None else getattr(task, "cache_cfg", None)
        cache_extra = {"cache_hit": False, "cache_key": None} if ccfg is not None else {}
        cached = None
        if req_ok and ccfg is not None:
            store = self.store_for(ccfg)
            key = compute_key(task, ccfg, params, inputs)
            self.emit("CACHE_CHECK", job_id, task=name, cache_key=key, strategy=ccfg["strategy"])
            cached = store.lookup(name, key, ccfg)
            cache_extra = {"cache_hit": cached is not None, "cache_key": key}
            if cached is not None:
                self.emit("CACHE_HIT", job_id, task=name, cache_key=key)
                store.restore_files(name, key, cwd if output_str is not None else None)
                stdout = cached.get("stdout", "")
                stderr = cached.get("stderr", "")
                exit_code = cached.get("exit_code")
                timed_out = bool(cached.get("timed_out", False))
                success = cached.get("success", {}) or {}
                ok = bool(cached.get("ok", False))
            else:
                self.emit("CACHE_MISS", job_id, task=name, cache_key=key)
        if req_ok and cached is None:
            self.emit("TASK_RUNNING", job_id, task=name)
            if task.run is not None and task.run.strip():
                script = self.substitute(task.run, params, cwd)
                stdout, stderr, exit_code, timed_out = self.execute(script, cwd, task.timeout)
            else:
                exit_code = 0
            ctx = Context(self.workspace, cwd, params, self.env, "success",
                          stdout=stdout, stderr=stderr, exit_code=exit_code)
            all_ok = True
            for cname, (kind, body) in task.success:
                interp = Interp(ctx)
                if kind == "expr":
                    v = interp.eval(body)
                else:
                    v = interp.run_program(body)
                v = bool(interp.truthy(v)) if v is not None else False
                success[cname] = v
                all_ok = all_ok and v
            # explicit success criteria replace the default exit-code check
            if task.success:
                ok = (not timed_out) and all_ok
            else:
                ok = (not timed_out) and exit_code == 0
            if ccfg is not None:
                store.store(name, key, {
                    "stdout": stdout, "stderr": stderr, "exit_code": exit_code,
                    "timed_out": timed_out, "success": success, "ok": ok,
                    "params": params, "inputs": inputs,
                }, cwd if output_str is not None else None)
        duration = round(time.time() - start, 4)

        rec = {
            "job_id": job_id, "task": name, "params": params,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "success": success, "output": output_str, "exit_code": exit_code,
            "parent": parent, "duration": duration,
            "inputs": inputs, "cache": dict(ccfg) if ccfg is not None else None,
        }
        rec.update(cache_extra)
        with open(self.jobs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task=name,
                  exit_code=exit_code, success=success, duration=duration)
        return ok

    def store_for(self, ccfg):
        loc = ccfg["location"]
        if not os.path.isabs(loc):
            loc = os.path.join(self.workspace, loc)
        loc = os.path.normpath(loc)
        if loc not in self.stores:
            self.stores[loc] = CacheStore(loc)
        return self.stores[loc]

    def execute(self, script, cwd, timeout):
        proc = subprocess.Popen(
            script, shell=True, cwd=cwd, env=self.proc_env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True)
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
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            code = 124
        if code is not None and code < 0:
            code = 128 - code
        out = clean_text(out.decode("utf-8", errors="replace"))
        err = clean_text(err.decode("utf-8", errors="replace"))
        return out, err, code, timed_out


def clean_dir(path, keep):
    keep = [os.path.realpath(k) for k in keep]
    for entry in os.listdir(path):
        full = os.path.join(path, entry)
        real = os.path.realpath(full)
        if any(k == real or k.startswith(real + os.sep) for k in keep):
            if os.path.isdir(full) and not os.path.islink(full):
                clean_dir(full, keep)
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full)
        else:
            os.remove(full)
