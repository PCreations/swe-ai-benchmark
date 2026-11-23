"""Validation, expression evaluation and task execution."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import glob
import time

import pipecache
from pipelang import (DOLLAR_SENTINEL, Parser, PipeError, invalid, syntax)

BUILTINS = {"len": (1, 1), "contains": (2, 2), "equals": (2, 2), "exists": (1, 1)}
REQ_BUILTINS = {"fail": (1, 1), "fails": (1, 1)}
STREAM_NAMES = {"stdout": "stdout", "stderr": "stderr", "exit_code": "exit_code",
                "exitcode": "exit_code"}


def type_str(t):
    return t[0] if t[0] != "list" else "list[%s]" % type_str(t[1])


def check_type(value, t, what):
    k = t[0]
    if isinstance(value, Stream):
        value = value.value
    if k == "int":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif k == "float":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif k == "bool":
        if isinstance(value, bool):
            return value
    elif k == "string":
        if isinstance(value, str):
            return value
    elif k == "list":
        if isinstance(value, list):
            return [check_type(v, t[1], what) for v in value]
    raise invalid("type mismatch for %s: expected %s, got %s" % (what, type_str(t), fmt_value(value)))


def fmt_value(v):
    try:
        return json.dumps(v)
    except Exception:
        return repr(v)


def cast_env(s, t, what):
    k = t[0]
    st = s.strip()
    try:
        if k == "string":
            return s
        if k == "int":
            return int(st)
        if k == "float":
            return float(st)
        if k == "bool":
            if st.upper() in ("TRUE", "1", "YES", "Y", "ON", "T"):
                return True
            if st.upper() in ("FALSE", "0", "NO", "N", "OFF", "F", ""):
                return False
            raise ValueError
    except ValueError:
        pass
    raise invalid("type mismatch for %s: cannot cast %r to %s" % (what, s, type_str(t)))


def to_str(v):
    if isinstance(v, Stream):
        v = v.value
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        raise invalid("lists cannot be converted to a string")
    if v is None:
        return ""
    return str(v)


class Stream:
    def __init__(self, name, value):
        self.name = name
        self.value = value


class Break(Exception):
    pass


class Continue(Exception):
    pass


class Return(Exception):
    def __init__(self, value):
        self.value = value


class RequiresFailed(Exception):
    pass


def iter_exprs_stmt(s):
    k = s[0]
    if k == "decl":
        if s[3] is not None:
            yield s[3]
    elif k == "assign":
        yield s[1]
        yield s[3]
    elif k == "incr":
        yield s[1]
    elif k == "expr":
        yield s[1]
    elif k == "return":
        if s[1] is not None:
            yield s[1]
    elif k == "block":
        for x in s[1]:
            yield from iter_exprs_stmt(x)
    elif k == "if":
        for c, b in s[1]:
            yield c
            for x in b:
                yield from iter_exprs_stmt(x)
        for x in s[2] or []:
            yield from iter_exprs_stmt(x)
    elif k == "while":
        yield s[1]
        for x in s[2]:
            yield from iter_exprs_stmt(x)
    elif k == "for":
        if s[1]:
            yield from iter_exprs_stmt(s[1])
        if s[2]:
            yield s[2]
        if s[3]:
            yield from iter_exprs_stmt(s[3])
        for x in s[4]:
            yield from iter_exprs_stmt(x)
    elif k == "forin":
        yield s[3]
        for x in s[4]:
            yield from iter_exprs_stmt(x)
    elif k == "cached":
        for _, kind, v in s[3]:
            if kind == "ast":
                yield v


def iter_stmts(stmts):
    for s in stmts or []:
        yield s
        k = s[0]
        if k == "block":
            yield from iter_stmts(s[1])
        elif k == "if":
            for _, b in s[1]:
                yield from iter_stmts(b)
            yield from iter_stmts(s[2])
        elif k == "while":
            yield from iter_stmts(s[2])
        elif k == "for":
            if s[1]:
                yield s[1]
            if s[3]:
                yield s[3]
            yield from iter_stmts(s[4])
        elif k == "forin":
            yield from iter_stmts(s[4])


class TaskAlias:
    """A task bound to an overridden cache configuration (CachedTask)."""

    def __init__(self, task, cfg):
        self.task = task
        self.cfg = cfg


NULL_NAMES = ("null", "none", "None", "NULL")


def const_override_value(e):
    """Returns (True, value) when a CachedTask override AST is a constant."""
    if e[0] == "var":
        return True, (None if e[1] in NULL_NAMES else e[1])
    if all(x[0] in ("lit", "list", "un", "bin") for x in walk_expr(e)) or \
            (e[0] == "str" and "$" not in e[1]):
        return True, None
    return False, None


def walk_expr(e):
    yield e
    k = e[0]
    if k in ("un",):
        yield from walk_expr(e[2])
    elif k in ("bin",):
        yield from walk_expr(e[2])
        yield from walk_expr(e[3])
    elif k in ("and", "or", "idx"):
        yield from walk_expr(e[1])
        yield from walk_expr(e[2])
    elif k == "list":
        for x in e[1]:
            yield from walk_expr(x)
    elif k == "call":
        for x in e[2]:
            yield from walk_expr(x)
        for _, x in e[3]:
            yield from walk_expr(x)


DREF_RE = re.compile(r"\$\{\s*([^}]*?)\s*\}")
ENV_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


class Pipeline:
    def __init__(self, tasks, env, workspace, outdir, clean_cwd):
        self.tasks = tasks
        self.env = env  # config env
        self.workspace = workspace
        self.outdir = outdir
        self.clean_cwd = clean_cwd
        self.job_counter = 0
        self.jobs_path = os.path.join(outdir, "jobs.jsonl")
        self.stack = []
        self.cache_enabled = True
        self.cache_location = None
        self.force_refresh = set()
        self.protected = []
        self.stores = {}
        self.child_keys = []
        self.extra_roots = set()

    def configure_cache(self, conf):
        if conf is None:
            return
        if not isinstance(conf, dict):
            raise pipecache.cache_error("[cache] must be a table")
        en = conf.get("enabled", True)
        if not isinstance(en, bool):
            raise pipecache.cache_error("cache.enabled must be a boolean")
        self.cache_enabled = en
        loc = conf.get("location")
        if loc is not None:
            if not isinstance(loc, str) or not loc.strip():
                raise pipecache.cache_error("cache.location must be a non-empty string")
            self.cache_location = loc
        fr = conf.get("force_refresh", [])
        if isinstance(fr, str):
            fr = [fr]
        if not isinstance(fr, list) or not all(isinstance(x, str) for x in fr):
            raise pipecache.cache_error("cache.force_refresh must be a list of task names")
        self.force_refresh = set(fr)

    def cache_cfg(self, task, override=None):
        cfg = override if override is not None else getattr(task, "cache_cfg", None)
        if cfg is None or not cfg["enabled"] or not self.cache_enabled:
            return None
        if task.name in self.force_refresh:
            return None
        return cfg

    def cache_root(self, cfg):
        loc = cfg["location"]
        if not cfg["explicit_location"] and self.cache_location is not None:
            loc = self.cache_location
        loc = os.path.expanduser(loc)
        return os.path.normpath(os.path.join(self.workspace, loc))

    def cache_roots(self):
        roots = []
        for t in self.tasks.values():
            cfg = self.cache_cfg(t)
            if cfg is not None:
                roots.append(self.cache_root(cfg))
        for r in sorted(self.extra_roots):
            if r not in roots:
                roots.append(r)
        return roots

    def override_cfg(self, task, overrides):
        raw = pipecache.apply_overrides(task.cache, overrides, task.name)
        cfg = pipecache.normalize_task_cache(task, pipecache.DEFAULT_LOCATION, raw, use_task=False)
        if cfg is None:
            cfg = pipecache.normalize_task_cache(task, pipecache.DEFAULT_LOCATION, {}, use_task=False)
        return cfg

    def store_for(self, root):
        st = self.stores.get(root)
        if st is None:
            st = self.stores[root] = pipecache.CacheStore(root)
        return st

    def getenv(self, name):
        if name in self.env:
            return self.env[name]
        return os.environ.get(name)

    # ------------------------------------------------------------------ validation
    def validate(self):
        for t in self.tasks.values():
            t.cache_cfg = pipecache.normalize_task_cache(t, pipecache.DEFAULT_LOCATION)
        for t in self.tasks.values():
            t.aliases = {}
            for s in iter_stmts(t.requires):
                if s[0] != "cached":
                    continue
                _, base, var, overrides = s
                if base not in self.tasks:
                    raise invalid("undefined task %r in CachedTask declaration" % base)
                if var in self.tasks:
                    raise invalid("CachedTask variable %r shadows a task" % var)
                prev = t.aliases.get(var)
                if prev is not None and prev != base:
                    raise invalid("CachedTask variable %r redeclared with a different task" % var)
                t.aliases[var] = base
                consts = []
                static = True
                for path, kind, v in overrides:
                    if kind == "const":
                        consts.append((path, v))
                        continue
                    ok, val = const_override_value(v)
                    if not ok:
                        static = False
                        break
                    if v[0] != "var":
                        val = Interp(self, None, {}, self.workspace, "const").eval(v)
                    consts.append((path, val))
                if static:
                    cfg = self.override_cfg(self.tasks[base], consts)
                    c = self.cache_cfg(self.tasks[base], cfg)
                    if c is not None:
                        self.extra_roots.add(self.cache_root(c))
        for t in self.tasks.values():
            pnames = {p[0] for p in t.params}
            for e in (t.inputs or []):
                self.check_expr(e, t, pnames, False)
            for name, typ, dflt in t.params:
                if dflt is None:
                    continue
                t.defaults[name] = self.eval_default(t, name, typ, dflt)
            # param references
            texts = []
            if t.run:
                texts.append(t.run)
            if t.output:
                texts.append(t.output)
            for txt in texts:
                self.check_drefs_text(txt, pnames, t.name)
            all_exprs = []
            if t.requires:
                for s in t.requires:
                    all_exprs.extend(iter_exprs_stmt(s))
            req_exprs = list(all_exprs)
            succ_exprs = []
            for _, kind, ast in t.success:
                if kind == "expr":
                    succ_exprs.append(ast)
                else:
                    for s in ast:
                        succ_exprs.extend(iter_exprs_stmt(s))
            for e in req_exprs:
                self.check_expr(e, t, pnames, True)
            for e in succ_exprs:
                self.check_expr(e, t, pnames, False)
        self.check_cycles()

    def eval_default(self, task, name, typ, ast):
        what = "default of %s.%s" % (task.name, name)
        if ast[0] in ("env", "dref"):
            var = ast[1]
            if ast[0] == "dref" and (var.startswith("params.") or var in ("workspace", "output")):
                raise invalid("%s cannot reference %s" % (what, var))
            val = self.getenv(var)
            if val is None:
                raise invalid("environment variable %r used by %s is undefined" % (var, what))
            if typ[0] == "list":
                raise invalid("%s: environment variables cannot be used for list types" % what)
            return cast_env(val, typ, what)
        for sub in walk_expr(ast):
            if sub[0] in ("var", "call", "idx"):
                raise invalid("%s must be a constant value" % what)
            if sub[0] == "dref" and (sub[1].startswith("params.") or sub[1] == "output"):
                raise invalid("%s cannot reference %s" % (what, sub[1]))
        interp = Interp(self, None, {}, self.workspace, "const")
        val = interp.eval(ast)
        return check_type(val, typ, what)

    def check_drefs_text(self, txt, pnames, tname):
        for m in DREF_RE.finditer(txt):
            ref = m.group(1)
            if ref.startswith("params."):
                pn = ref[len("params."):]
                if pn not in pnames:
                    raise invalid("task %r references undefined parameter %r" % (tname, pn))

    def check_expr(self, e, task, pnames, in_requires):
        for sub in walk_expr(e):
            k = sub[0]
            if k == "dref" and sub[1].startswith("params."):
                pn = sub[1][len("params."):]
                if pn not in pnames:
                    raise invalid("task %r references undefined parameter %r" % (task.name, pn))
            elif k == "str":
                self.check_drefs_text(sub[1], pnames, task.name)
            elif k == "call":
                fname = sub[1]
                nargs = len(sub[2]) + len(sub[3])
                if fname in BUILTINS or (in_requires and fname in REQ_BUILTINS):
                    lo, hi = BUILTINS.get(fname) or REQ_BUILTINS[fname]
                    if sub[3] or not (lo <= nargs <= hi):
                        raise invalid("wrong number of arguments to %s()" % fname)
                    if fname in REQ_BUILTINS and sub[2][0][0] != "call":
                        raise invalid("%s() expects a task invocation" % fname)
                    continue
                aliases = getattr(task, "aliases", None) or {}
                if in_requires and fname in aliases:
                    self.check_call_static(("call", aliases[fname], sub[2], sub[3]), task.name)
                    continue
                if fname not in self.tasks:
                    raise invalid("undefined task or function %r" % fname)
                if not in_requires:
                    raise invalid("task %r cannot be invoked outside of requires" % fname)
                self.check_call_static(sub, task.name)

    def check_call_static(self, call, caller):
        target = self.tasks[call[1]]
        params = target.params
        args, kwargs = call[2], call[3]
        if len(args) > len(params):
            raise invalid("too many arguments to task %r" % target.name)
        bound = {}
        for i, a in enumerate(args):
            bound[params[i][0]] = a
        pmap = {p[0]: p for p in params}
        for k, a in kwargs:
            if k not in pmap:
                raise invalid("task %r has no parameter %r" % (target.name, k))
            if k in bound:
                raise invalid("multiple values for parameter %r of task %r" % (k, target.name))
            bound[k] = a
        for name, typ, dflt in params:
            if name not in bound:
                if dflt is None:
                    raise invalid("missing argument %r for task %r" % (name, target.name))
                continue
            a = bound[name]
            if all(s[0] in ("lit", "list", "un", "bin") for s in walk_expr(a)) or a[0] == "str" and "$" not in a[1]:
                try:
                    val = Interp(self, None, {}, self.workspace, "const").eval(a)
                except PipeError:
                    continue
                check_type(val, typ, "argument %r of task %r" % (name, target.name))

    def check_cycles(self):
        graph = {}
        for t in self.tasks.values():
            deps = set()
            if t.requires:
                for s in t.requires:
                    for e in iter_exprs_stmt(s):
                        for sub in walk_expr(e):
                            if sub[0] == "call" and sub[1] in self.tasks:
                                deps.add(sub[1])
                for s in iter_stmts(t.requires):
                    if s[0] == "cached" and s[1] in self.tasks:
                        deps.add(s[1])
            graph[t.name] = deps
        state = {}

        def dfs(n, path):
            state[n] = 1
            for d in sorted(graph[n]):
                if state.get(d) == 1:
                    raise invalid("circular dependency: %s" % " -> ".join(path + [d]))
                if state.get(d) is None:
                    dfs(d, path + [d])
            state[n] = 2

        for n in graph:
            if state.get(n) is None:
                dfs(n, [n])

    # ------------------------------------------------------------------ execution
    def bind(self, task, args, kwargs):
        params = task.params
        if len(args) > len(params):
            raise invalid("too many arguments to task %r" % task.name)
        values = {}
        for i, a in enumerate(args):
            values[params[i][0]] = a
        pmap = {p[0]: p for p in params}
        for k, v in kwargs:
            if k not in pmap:
                raise invalid("task %r has no parameter %r" % (task.name, k))
            if k in values:
                raise invalid("multiple values for parameter %r of task %r" % (k, task.name))
            values[k] = v
        out = {}
        for name, typ, dflt in params:
            if name in values:
                out[name] = check_type(values[name], typ, "argument %r of task %r" % (name, task.name))
            elif name in task.defaults:
                out[name] = task.defaults[name]
            else:
                raise invalid("missing argument %r for task %r" % (name, task.name))
        return out

    def subst_text(self, text, params, cwd, shell=False):
        def rep(m):
            ref = m.group(1)
            if ref.startswith("params."):
                pn = ref[len("params."):]
                if pn not in params:
                    raise invalid("undefined parameter %r" % pn)
                v = params[pn]
                if isinstance(v, list):
                    return " ".join(to_str(x) for x in v)
                return to_str(v)
            if ref == "workspace":
                return self.workspace
            if ref == "output":
                return cwd if cwd is not None else self.workspace
            if shell:
                return m.group(0)
            val = self.getenv(ref)
            return val if val is not None else ""
        return DREF_RE.sub(rep, text)

    def emit(self, event, job_id, task, **extra):
        rec = {"event": event, "job_id": job_id, "task": task.name}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def write_record(self, rec):
        with open(self.jobs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def within_workspace(self, path):
        ws = os.path.realpath(self.workspace)
        p = os.path.realpath(path)
        return p == ws or p.startswith(ws.rstrip(os.sep) + os.sep)

    def run_job(self, task, args, kwargs, parent_id, parent_cwd, cfg_override=None):
        if task.name in self.stack:
            raise invalid("recursive call of task %r" % task.name)
        params = self.bind(task, args, kwargs)
        output_str = None
        cwd = parent_cwd
        if task.output is not None:
            output_str = self.subst_text(task.output, params, None)
            output_str = ENV_RE.sub(lambda m: self.getenv(m.group(1)) or "", output_str)
            output_str = output_str.replace(DOLLAR_SENTINEL, "$")
            cwd = os.path.normpath(os.path.join(parent_cwd, output_str))
            if not self.within_workspace(cwd):
                raise invalid("output path %r of task %r escapes the workspace" % (output_str, task.name))
            if not os.path.isabs(output_str):
                output_str = os.path.relpath(cwd, self.workspace)
        input_patterns = None
        if task.inputs is not None:
            ii = Interp(self, task, params, cwd, "const")
            input_patterns = []
            for e in task.inputs:
                v = ii.eval(e)
                if isinstance(v, Stream):
                    v = v.value
                for item in (v if isinstance(v, list) else [v]):
                    input_patterns.append(os.path.normpath(os.path.join(cwd, to_str(item))))
        cfg = self.cache_cfg(task, cfg_override)
        if cfg is not None and cfg_override is not None:
            self.extra_roots.add(self.cache_root(cfg))
        self.job_counter += 1
        job_id = self.job_counter
        start = time.monotonic()
        self.emit("TASK_STARTED", job_id, task, params=params, parent=parent_id, output=output_str)
        if task.output is not None:
            if self.clean_cwd and os.path.isdir(cwd) and os.path.realpath(cwd) != os.path.realpath(self.workspace):
                wipe_dir(cwd, self.protected)
            os.makedirs(cwd, exist_ok=True)
        rec = {"job_id": job_id, "task": task.name, "params": params, "stdout": "", "stderr": "",
               "timed_out": False, "success": {}, "output": output_str, "exit_code": None,
               "parent": parent_id, "duration": 0.0,
               "inputs": expand_inputs(input_patterns),
               "cache": pipecache.public_config(cfg) if cfg else None}
        if cfg:
            rec["cache_hit"] = False
            rec["cache_key"] = None
        self.stack.append(task.name)
        saved_children = self.child_keys
        self.child_keys = []
        my_key = None
        try:
            req_ok = True
            if task.requires:
                interp = Interp(self, task, params, cwd, "requires", job_id=job_id)
                try:
                    interp.exec_block(task.requires)
                except RequiresFailed:
                    req_ok = False
                except Return as r:
                    if r.value is not None and not truthy(r.value):
                        req_ok = False
                except (Break, Continue):
                    pass
            if not req_ok:
                rec["duration"] = round(time.monotonic() - start, 4)
                self.write_record(rec)
                self.emit("TASK_FAILED", job_id, task, reason="requires failed",
                          duration=rec["duration"])
                return False
            rec["inputs"] = expand_inputs(input_patterns)
            entry = None
            if cfg:
                my_key = pipecache.compute_key(task, cfg, params, rec["inputs"], self.child_keys)
                rec["cache_key"] = my_key
                root = self.cache_root(cfg)
                store = self.store_for(root)
                self.emit("CACHE_CHECK", job_id, task, cache_key=my_key, strategy=cfg["strategy"],
                          location=root)
                entry, reason = store.lookup(my_key, cfg)
                if entry is not None:
                    store.restore(entry, cwd if task.output is not None else None)
                    rec.update(stdout=entry.get("stdout", ""), stderr=entry.get("stderr", ""),
                               exit_code=entry.get("exit_code"), timed_out=False,
                               success=entry.get("success", {}), cache_hit=True)
                    ok = bool(entry.get("ok", True))
                    self.emit("CACHE_HIT", job_id, task, cache_key=my_key)
                    rec["duration"] = round(time.monotonic() - start, 4)
                    self.write_record(rec)
                    self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task,
                              exit_code=rec["exit_code"], success=rec["success"],
                              duration=rec["duration"], cached=True)
                    return ok
                self.emit("CACHE_MISS", job_id, task, cache_key=my_key, reason=reason)
            self.emit("TASK_RUNNING", job_id, task)
            ok = True
            if task.run is not None:
                script = self.subst_text(task.run, params, cwd, shell=True)
                code, out, err, timed_out = run_shell(script, cwd, self.proc_env(), task.timeout)
                rec.update(stdout=clean(out), stderr=clean(err), exit_code=code, timed_out=timed_out)
                ok = code == 0 and not timed_out
            results = {}
            for name, kind, ast in task.success:
                interp = Interp(self, task, params, cwd, "success",
                                streams=(rec["stdout"], rec["stderr"], rec["exit_code"]))
                if kind == "expr":
                    val = interp.eval(ast)
                else:
                    val = None
                    try:
                        interp.exec_block(ast)
                    except Return as r:
                        val = r.value
                    except (Break, Continue):
                        pass
                results[name] = truthy(val)
                if not results[name]:
                    ok = False
            rec["success"] = results
            if cfg and ok:
                # Inputs may be produced/modified by the task itself: fingerprint
                # them as they are after the run so the next lookup matches.
                post_inputs = expand_inputs(input_patterns)
                keys = pipecache.storage_keys(task, cfg, params, post_inputs, self.child_keys)
                my_key = keys[0]
                for k in keys:
                    self.store_for(self.cache_root(cfg)).store(
                        k,
                        {"task": task.name, "params": params, "stdout": rec["stdout"],
                         "stderr": rec["stderr"], "exit_code": rec["exit_code"],
                         "success": results, "ok": ok},
                        cwd if task.output is not None else None, self.cache_roots())
            rec["duration"] = round(time.monotonic() - start, 4)
            self.write_record(rec)
            self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task,
                      exit_code=rec["exit_code"], success=results, duration=rec["duration"])
            return ok
        finally:
            self.stack.pop()
            self.child_keys = saved_children
            self.child_keys.append([task.name, my_key if my_key else fmt_value(params)])

    def proc_env(self):
        env = dict(os.environ)
        env.update(self.env)
        env["WORKSPACE"] = env.get("WORKSPACE", self.workspace)
        return env


GLOB_CHARS = set("*?[")


def expand_inputs(patterns):
    if patterns is None:
        return None
    out = []
    for p in patterns:
        if any(c in GLOB_CHARS for c in p):
            matches = sorted(glob.glob(p, recursive=True))
            if matches:
                out.extend(m for m in matches if m not in out)
                continue
        if p not in out:
            out.append(p)
    return out


def truthy(v):
    if isinstance(v, Stream):
        v = v.value
    if v is None:
        return False
    return bool(v)


def clean(s):
    return (s.replace("‘", "'").replace("’", "'")
            .replace("“", '"').replace("”", '"'))


def wipe_dir(path, protected=()):
    prot = {os.path.realpath(p) for p in protected}
    for name in os.listdir(path):
        full = os.path.join(path, name)
        rp = os.path.realpath(full)
        if any(rp == p or p.startswith(rp + os.sep) for p in prot):
            if os.path.isdir(full) and not os.path.islink(full) and rp not in prot:
                wipe_dir(full, protected)
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
        else:
            try:
                os.remove(full)
            except OSError:
                pass


def run_shell(script, cwd, env, timeout):
    start_kwargs = {}
    if hasattr(os, "setsid"):
        start_kwargs["start_new_session"] = True
    proc = subprocess.Popen(["/bin/sh", "-c", script], cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, **start_kwargs)
    timed_out = False
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
    code = 124 if timed_out else proc.returncode
    if code is not None and code < 0:
        code = 128 - code
    return (code, out.decode("utf-8", errors="replace"),
            err.decode("utf-8", errors="replace"), timed_out)


class Interp:
    def __init__(self, pipe, task, params, cwd, mode, job_id=None, streams=None):
        self.pipe = pipe
        self.task = task
        self.params = params
        self.cwd = cwd
        self.mode = mode
        self.job_id = job_id
        self.streams = streams
        self.vars = {}
        self.types = {}
        self.if_depth = 0

    # statements
    def exec_block(self, stmts):
        for s in stmts:
            self.exec(s)

    def exec(self, s):
        k = s[0]
        if k == "expr":
            e = s[1]
            if self.mode == "requires" and self.if_depth == 0 and e[0] == "call":
                if e[1] in self.pipe.tasks or isinstance(self.vars.get(e[1]), TaskAlias):
                    if not self.call_task(e):
                        raise RequiresFailed()
                    return
                if e[1] in REQ_BUILTINS:
                    if self.call_task(e[2][0]):
                        raise RequiresFailed()
                    return
            self.eval(e)
        elif k == "decl":
            _, typ, name, e = s
            if e is None:
                val = default_for(typ)
            else:
                val = check_type(self.eval(e), typ, "variable %r" % name)
            self.vars[name] = val
            self.types[name] = typ
        elif k == "assign":
            _, target, op, e = s
            val = self.eval(e)
            if op != "=":
                cur = self.eval(target)
                val = self.binop(op[0], cur, val)
            self.store(target, val)
        elif k == "incr":
            cur = self.eval(s[1])
            self.store(s[1], self.binop("+", cur, s[2]))
        elif k == "block":
            self.exec_block(s[1])
        elif k == "if":
            self.if_depth += 1
            try:
                for cond, body in s[1]:
                    if truthy(self.eval(cond)):
                        self.exec_block(body)
                        return
                if s[2] is not None:
                    self.exec_block(s[2])
            finally:
                self.if_depth -= 1
        elif k == "while":
            n = 0
            while truthy(self.eval(s[1])):
                n += 1
                self.guard(n)
                try:
                    self.exec_block(s[2])
                except Break:
                    break
                except Continue:
                    continue
        elif k == "for":
            _, init, cond, update, body = s
            if init:
                self.exec(init)
            n = 0
            while cond is None or truthy(self.eval(cond)):
                n += 1
                self.guard(n)
                try:
                    self.exec_block(body)
                except Break:
                    break
                except Continue:
                    pass
                if update:
                    self.exec(update)
        elif k == "forin":
            _, typ, name, it, body = s
            seq = self.eval(it)
            if isinstance(seq, Stream):
                seq = seq.value
            if not isinstance(seq, (list, str)):
                raise invalid("cannot iterate over %s" % fmt_value(seq))
            for item in list(seq):
                if typ is not None:
                    item = check_type(item, typ, "variable %r" % name)
                    self.types[name] = typ
                self.vars[name] = item
                try:
                    self.exec_block(body)
                except Break:
                    break
                except Continue:
                    continue
        elif k == "break":
            raise Break()
        elif k == "continue":
            raise Continue()
        elif k == "return":
            raise Return(self.eval(s[1]) if s[1] is not None else None)
        elif k == "cached":
            _, base, var, overrides = s
            if base not in self.pipe.tasks:
                raise invalid("undefined task %r in CachedTask declaration" % base)
            vals = []
            for path, kind, v in overrides:
                if kind == "const":
                    vals.append((path, v))
                elif v[0] == "var" and v[1] not in self.vars:
                    vals.append((path, None if v[1] in NULL_NAMES else v[1]))
                else:
                    val = self.eval(v)
                    if isinstance(val, Stream):
                        val = val.value
                    vals.append((path, val))
            task = self.pipe.tasks[base]
            self.vars[var] = TaskAlias(task, self.pipe.override_cfg(task, vals))
            self.types.pop(var, None)
        else:
            raise invalid("unknown statement %r" % k)

    def guard(self, n):
        if n > 10_000_000:
            raise invalid("loop iteration limit exceeded")

    def store(self, target, val):
        if target[0] == "var":
            name = target[1]
            if name in self.types:
                val = check_type(val, self.types[name], "variable %r" % name)
            self.vars[name] = val
        else:
            seq = self.eval(target[1])
            idx = self.eval(target[2])
            if not isinstance(seq, list) or not isinstance(idx, int) or isinstance(idx, bool):
                raise invalid("invalid indexed assignment")
            try:
                seq[idx] = val
            except IndexError:
                raise invalid("index %d out of range" % idx)

    # expressions
    def eval(self, e):
        k = e[0]
        if k == "lit":
            return e[1]
        if k == "str":
            return self.interp_str(e[1], e[2])
        if k == "list":
            return [self.eval(x) for x in e[1]]
        if k == "var":
            name = e[1]
            if name in self.vars:
                return self.vars[name]
            if self.mode == "success" and name in STREAM_NAMES:
                kind = STREAM_NAMES[name]
                so, se, code = self.streams
                return Stream(kind, {"stdout": so, "stderr": se, "exit_code": code}[kind])
            raise invalid("undefined variable %r" % name)
        if k == "dref":
            return self.deref(e[1])
        if k == "env":
            v = self.pipe.getenv(e[1])
            return v if v is not None else ""
        if k == "un":
            v = self.eval(e[2])
            if isinstance(v, Stream):
                v = v.value
            if e[1] == "!":
                return not truthy(v)
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                raise invalid("bad operand for unary %s" % e[1])
            return -v if e[1] == "-" else v
        if k == "and":
            return truthy(self.eval(e[1])) and truthy(self.eval(e[2]))
        if k == "or":
            return truthy(self.eval(e[1])) or truthy(self.eval(e[2]))
        if k == "bin":
            return self.binop(e[1], self.eval(e[2]), self.eval(e[3]))
        if k == "idx":
            seq = self.eval(e[1])
            if isinstance(seq, Stream):
                seq = seq.value
            idx = self.eval(e[2])
            if not isinstance(seq, (list, str)) or not isinstance(idx, int) or isinstance(idx, bool):
                raise invalid("invalid index operation")
            try:
                return seq[idx]
            except IndexError:
                raise invalid("index %d out of range" % idx)
        if k == "call":
            return self.call(e)
        raise invalid("unknown expression %r" % k)

    def deref(self, ref):
        if ref.startswith("params."):
            pn = ref[len("params."):]
            if pn not in self.params:
                raise invalid("undefined parameter %r" % pn)
            v = self.params[pn]
            return list(v) if isinstance(v, list) else v
        if ref == "workspace":
            return self.pipe.workspace
        if ref == "output":
            return self.cwd
        v = self.pipe.getenv(ref)
        return v if v is not None else ""

    def interp_str(self, s, dq):
        if "$" in s:
            def rep(m):
                v = self.deref(m.group(1).strip())
                return to_str(v) if not isinstance(v, list) else " ".join(to_str(x) for x in v)
            s = DREF_RE.sub(rep, s)
            if dq:
                s = ENV_RE.sub(lambda m: self.pipe.getenv(m.group(1)) or "", s)
        return s.replace(DOLLAR_SENTINEL, "$")

    def binop(self, op, a, b):
        if isinstance(a, Stream):
            a = a.value
        if isinstance(b, Stream):
            b = b.value
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
        if op == "%":
            if num(a) and num(b):
                if b == 0:
                    raise invalid("modulo by zero")
                return a % b
            return to_str(a) + to_str(b)
        if op in ("==", "!="):
            if isinstance(a, bool) != isinstance(b, bool):
                eq = False
            else:
                eq = a == b
            return eq if op == "==" else not eq
        if op in ("<", "<=", ">", ">="):
            if not ((num(a) and num(b)) or (isinstance(a, str) and isinstance(b, str))):
                raise invalid("cannot compare %s and %s" % (fmt_value(a), fmt_value(b)))
            return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        if op == "+":
            if num(a) and num(b):
                return a + b
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            if isinstance(a, list) and isinstance(b, list):
                return a + b
            raise invalid("unsupported operands for +")
        if not (num(a) and num(b)):
            raise invalid("unsupported operands for %s" % op)
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "**":
            return a ** b
        if op == "/":
            if b == 0:
                raise invalid("division by zero")
            if isinstance(a, int) and isinstance(b, int) and a % b == 0:
                return a // b
            return a / b
        raise invalid("unknown operator %s" % op)

    def resolve_path(self, p):
        p = to_str(p)
        return os.path.join(self.cwd, p)

    def target_text(self, t):
        """Returns (text or None)."""
        if isinstance(t, Stream):
            return to_str(t.value) if t.value is not None else ""
        if not isinstance(t, str):
            return None
        path = self.resolve_path(t)
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    def call(self, e):
        fname = e[1]
        if isinstance(self.vars.get(fname), TaskAlias) and self.mode == "requires":
            return self.call_task(e)
        if fname in self.pipe.tasks and self.mode == "requires":
            return self.call_task(e)
        if fname in REQ_BUILTINS and self.mode == "requires":
            return not self.call_task(e[2][0])
        args = [self.eval(a) for a in e[2]]
        if fname == "len":
            v = args[0]
            if isinstance(v, Stream):
                v = v.value
            if not isinstance(v, (list, str)):
                raise invalid("len() expects a list or string")
            return len(v)
        if fname == "exists":
            return os.path.exists(self.resolve_path(args[0]))
        if fname == "contains":
            text = self.target_text(args[0])
            if text is None:
                return False
            pat = to_str(args[1])
            if pat in text:
                return True
            try:
                return re.search(pat, text, re.MULTILINE) is not None
            except re.error:
                return False
        if fname == "equals":
            t, v = args
            if isinstance(t, Stream) and t.name == "exit_code":
                code = t.value
                if isinstance(v, str):
                    try:
                        v = int(v.strip())
                    except ValueError:
                        return False
                return code is not None and not isinstance(v, bool) and code == v
            text = self.target_text(t)
            if text is None:
                if isinstance(t, (int, float, bool, list)):
                    return self.binop("==", t, v)
                return False
            if isinstance(v, str):
                return text == v
            return text.strip() == to_str(v)
        raise invalid("undefined function %r" % fname)

    def call_task(self, e):
        alias = self.vars.get(e[1]) if e[0] == "call" else None
        if not isinstance(alias, TaskAlias):
            alias = None
        if e[0] != "call" or (alias is None and e[1] not in self.pipe.tasks):
            raise invalid("expected a task invocation")
        args = [self.eval(a) for a in e[2]]
        kwargs = [(k, self.eval(a)) for k, a in e[3]]
        args = [a.value if isinstance(a, Stream) else a for a in args]
        kwargs = [(k, a.value if isinstance(a, Stream) else a) for k, a in kwargs]
        if alias is not None:
            return self.pipe.run_job(alias.task, args, kwargs, self.job_id, self.cwd,
                                     cfg_override=alias.cfg)
        task = self.pipe.tasks[e[1]]
        return self.pipe.run_job(task, args, kwargs, self.job_id, self.cwd)


def default_for(typ):
    return {"int": 0, "float": 0.0, "bool": False, "string": "", "list": []}[typ[0]] \
        if typ[0] != "list" else []


def parse_entry(text):
    try:
        p = Parser(text)
        e = p.parse_expr()
        if not p.at_eof():
            raise syntax("unexpected trailing tokens in entry")
    except PipeError as ex:
        raise syntax("invalid entry %r: %s" % (text, ex.msg))
    if e[0] == "var":
        return e[1], [], []
    if e[0] != "call":
        raise syntax("invalid entry %r" % text)
    return e[1], e[2], e[3]
