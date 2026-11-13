"""Interpreter, validation and job execution for pipelines."""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time

from pipe_lang import (
    BUILTINS, Assign, BinOp, Block, Break, Call, Continue, Decl, Env, ExprStmt,
    For, If, Index, InvalidPipe, ListLit, Lit, Parser, PipeSyntaxError, Ref,
    Return, Str, TaskVariant, Unary, Var, While, dedent_run, walk,
)
from pipe_cache import (
    DEFAULT_LOCATION, CacheError, CacheStore, apply_overrides, compute_key, normalize_config, ttl_seconds,
)


class EvalError(Exception):
    pass


class RequireFailed(Exception):
    pass


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class Stream:
    def __init__(self, name, text):
        self.name = name
        self.text = text


# ----------------------------------------------------------------- values

def type_name(t):
    if isinstance(t, tuple):
        return f"list[{type_name(t[1])}]"
    return t


def fmt(v):
    if isinstance(v, Stream):
        return v.text
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        raise EvalError("lists cannot be converted to a string")
    return str(v)


def fmt_shell(v):
    if isinstance(v, list):
        return " ".join(fmt_shell(x) for x in v)
    return fmt(v)


def check_type(value, typ, what):
    """Validate (and lightly coerce) value against typ. Raises EvalError."""
    if isinstance(value, Stream):
        value = value.text
    if isinstance(typ, tuple):
        if not isinstance(value, list):
            raise EvalError(f"{what}: expected {type_name(typ)}, got {value!r}")
        return [check_type(v, typ[1], what) for v in value]
    if typ == "int":
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    elif typ == "float":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    elif typ == "bool":
        if isinstance(value, bool):
            return value
    elif typ == "string":
        if isinstance(value, str):
            return value
    raise EvalError(f"{what}: expected {type_name(typ)}, got {value!r}")


def cast_env(raw, typ, what):
    """Dynamic cast of an environment string to typ."""
    if isinstance(typ, tuple):
        raise EvalError(f"{what}: environment variables cannot be used for list types")
    s = raw.strip()
    try:
        if typ == "string":
            return raw
        if typ == "int":
            try:
                return int(s)
            except ValueError:
                f = float(s)
                if f.is_integer():
                    return int(f)
                raise
        if typ == "float":
            return float(s)
        if typ == "bool":
            low = s.lower()
            if low in ("true", "1", "yes", "on"):
                return True
            if low in ("false", "0", "no", "off", ""):
                return False
            f = float(s)
            return f != 0
    except ValueError:
        pass
    raise EvalError(f"{what}: cannot convert {raw!r} to {type_name(typ)}")


def auto_cast(raw):
    s = raw.strip()
    if s in ("TRUE", "FALSE"):
        return s == "TRUE"
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return raw


REF_RE = re.compile(r"\$\{\s*(params\.[A-Za-z_][A-Za-z0-9_]*|workspace|output)\s*\}")


# ----------------------------------------------------------------- interpreter

class Context:
    def __init__(self, engine, params, cwd, output_abs, stdout="", stderr="",
                 exit_code=0, task_caller=None):
        self.engine = engine
        self.params = params
        self.cwd = cwd
        self.output_abs = output_abs
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.task_caller = task_caller
        self.vars = {}

    def ref(self, name):
        if name == "workspace":
            return self.engine.workspace
        if name == "output":
            return self.output_abs if self.output_abs is not None else self.cwd
        if name.startswith("params."):
            key = name[7:]
            if key not in self.params:
                raise EvalError(f"unknown parameter '{key}'")
            return self.params[key]
        v = self.engine.getenv(name)
        if v is None:
            raise EvalError(f"undefined reference ${{{name}}}")
        return auto_cast(v)

    def interpolate(self, s):
        return REF_RE.sub(lambda m: fmt(self.ref(m.group(1))), s)

    def path(self, p):
        return os.path.join(self.cwd, p)


def _num(v, op):
    if isinstance(v, Stream):
        v = v.text
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise EvalError(f"operator '{op}' requires numbers, got {v!r}")
    return v


def _plain(v):
    return v.text if isinstance(v, Stream) else v


def truthy(v):
    v = _plain(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, list)):
        return len(v) > 0
    return bool(v)


def eval_expr(node, ctx):
    if isinstance(node, Lit):
        return node.v
    if isinstance(node, Str):
        return ctx.interpolate(node.v)
    if isinstance(node, Ref):
        return ctx.ref(node.name)
    if isinstance(node, Env):
        v = ctx.engine.getenv(node.name)
        if v is None:
            raise EvalError(f"undefined environment variable ${node.name}")
        return auto_cast(v)
    if isinstance(node, Var):
        if node.name in ctx.vars:
            return ctx.vars[node.name]
        if node.name == "stdout":
            return Stream("stdout", ctx.stdout)
        if node.name == "stderr":
            return Stream("stderr", ctx.stderr)
        if node.name in ("exit_code", "exitcode", "code"):
            return ctx.exit_code
        raise EvalError(f"undefined variable '{node.name}'")
    if isinstance(node, ListLit):
        return [eval_expr(i, ctx) for i in node.items]
    if isinstance(node, Index):
        target = _plain(eval_expr(node.target, ctx))
        idx = eval_expr(node.idx, ctx)
        if not isinstance(target, (list, str)):
            raise EvalError("indexing requires a list or string")
        if isinstance(idx, bool) or not isinstance(idx, int):
            raise EvalError("index must be an int")
        try:
            return target[idx]
        except IndexError:
            raise EvalError(f"index {idx} out of range")
    if isinstance(node, Unary):
        v = eval_expr(node.e, ctx)
        if node.op == "!":
            return not truthy(v)
        n = _num(v, node.op)
        return -n if node.op == "-" else n
    if isinstance(node, BinOp):
        op = node.op
        if op == "&&":
            return truthy(eval_expr(node.l, ctx)) and truthy(eval_expr(node.r, ctx))
        if op == "||":
            return truthy(eval_expr(node.l, ctx)) or truthy(eval_expr(node.r, ctx))
        lv = eval_expr(node.l, ctx)
        rv = eval_expr(node.r, ctx)
        if op == "%":
            return fmt(lv) + fmt(rv)
        if op in ("==", "!="):
            a, b = _plain(lv), _plain(rv)
            eq = a == b and (isinstance(a, bool) == isinstance(b, bool))
            return eq if op == "==" else not eq
        if op in ("<", "<=", ">", ">="):
            a, b = _plain(lv), _plain(rv)
            if isinstance(a, str) and isinstance(b, str):
                pass
            else:
                a, b = _num(a, op), _num(b, op)
            return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        if op == "+" and isinstance(_plain(lv), str) and isinstance(_plain(rv), str):
            return _plain(lv) + _plain(rv)
        if op == "+" and isinstance(lv, list) and isinstance(rv, list):
            return lv + rv
        a, b = _num(lv, op), _num(rv, op)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise EvalError("division by zero")
            if isinstance(a, int) and isinstance(b, int):
                q = abs(a) // abs(b)
                return q if (a >= 0) == (b >= 0) else -q
            return a / b
        raise EvalError(f"unknown operator {op}")
    if isinstance(node, Call):
        return eval_call(node, ctx)
    raise EvalError(f"cannot evaluate {type(node).__name__}")


def _source_text(v, ctx):
    """Resolve the first argument of contains/equals to text (or None)."""
    if isinstance(v, Stream):
        return v.text
    if isinstance(v, str):
        p = ctx.path(v)
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        return None
    return v


def eval_call(node, ctx):
    name = node.name
    if name in ("fail", "fails"):
        if len(node.args) != 1 or node.kwargs or not isinstance(node.args[0], Call) \
                or node.args[0].name in BUILTINS:
            raise EvalError(f"{name}() expects a single task call")
        if ctx.task_caller is None:
            raise EvalError(f"{name}() is only allowed in requires")
        return not ctx.task_caller(node.args[0], ctx)
    if name not in BUILTINS:
        if ctx.task_caller is None:
            raise EvalError(f"task call '{name}' is only allowed in requires")
        return ctx.task_caller(node, ctx)
    if node.kwargs:
        raise EvalError(f"{name}() takes no keyword arguments")
    args = [eval_expr(a, ctx) for a in node.args]
    if name == "len":
        if len(args) != 1:
            raise EvalError("len() takes one argument")
        v = _plain(args[0])
        if not isinstance(v, (list, str)):
            raise EvalError("len() requires a list or string")
        return len(v)
    if name == "exists":
        if len(args) != 1:
            raise EvalError("exists() takes one argument")
        return os.path.exists(ctx.path(fmt(args[0])))
    if name in ("contains", "equals"):
        if len(args) != 2:
            raise EvalError(f"{name}() takes two arguments")
        src = _source_text(args[0], ctx)
        if src is None:
            return False
        target = _plain(args[1])
        if name == "equals":
            if isinstance(src, str) and not isinstance(target, str):
                target = fmt(target)
            elif not isinstance(src, str) and isinstance(target, str):
                return fmt(src) == target
            return src == target and isinstance(src, bool) == isinstance(target, bool)
        src = fmt(src)
        target = fmt(target)
        if target in src:
            return True
        try:
            return re.search(target, src, re.MULTILINE) is not None
        except re.error:
            return False
    raise EvalError(f"unknown function {name}")


def exec_stmts(stmts, ctx, blocking):
    for s in stmts:
        exec_stmt(s, ctx, blocking)


def exec_stmt(s, ctx, blocking):
    if isinstance(s, ExprStmt):
        e = s.e
        v = eval_expr(e, ctx)
        if blocking and isinstance(e, Call) and (e.name not in BUILTINS or e.name in ("fail", "fails")):
            if not v:
                raise RequireFailed(e.name)
        return
    if isinstance(s, TaskVariant):
        return  # resolved statically by Engine.validate
    if isinstance(s, Decl):
        if s.value is None:
            defaults = {"int": 0, "float": 0.0, "string": "", "bool": False}
            ctx.vars[s.name] = [] if isinstance(s.typ, tuple) else defaults[s.typ]
        else:
            ctx.vars[s.name] = check_type(eval_expr(s.value, ctx), s.typ, f"variable '{s.name}'")
        return
    if isinstance(s, Assign):
        v = eval_expr(s.value, ctx)
        if s.op == "=":
            ctx.vars[s.name] = _plain(v)
            return
        if s.name not in ctx.vars:
            raise EvalError(f"undefined variable '{s.name}'")
        cur = ctx.vars[s.name]
        ctx.vars[s.name] = eval_expr(BinOp(s.op[0], Lit(cur), Lit(v)), ctx)
        return
    if isinstance(s, If):
        for cond, body in s.branches:
            if truthy(eval_expr(cond, ctx)):
                exec_stmts(body, ctx, blocking)
                return
        if s.else_body is not None:
            exec_stmts(s.else_body, ctx, blocking)
        return
    if isinstance(s, While):
        while truthy(eval_expr(s.cond, ctx)):
            try:
                exec_stmts(s.body, ctx, blocking)
            except _Break:
                break
            except _Continue:
                continue
        return
    if isinstance(s, For):
        if s.init is not None:
            exec_stmt(s.init, ctx, blocking)
        while s.cond is None or truthy(eval_expr(s.cond, ctx)):
            try:
                exec_stmts(s.body, ctx, blocking)
            except _Break:
                break
            except _Continue:
                pass
            if s.step is not None:
                exec_stmt(s.step, ctx, blocking)
        return
    if isinstance(s, Break):
        raise _Break()
    if isinstance(s, Continue):
        raise _Continue()
    if isinstance(s, Return):
        raise _Return(None if s.value is None else eval_expr(s.value, ctx))
    raise EvalError(f"cannot execute {type(s).__name__}")


# ----------------------------------------------------------------- engine

def within(path, root):
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Engine:
    def __init__(self, tasks, workspace, out_dir, env, clean_cwd=False, cache_settings=None):
        self.tasks = tasks
        cs = cache_settings or {}
        self.cache_global_enabled = cs.get("enabled", True)
        self.cache_global_location = cs.get("location")
        self.force_refresh = set(cs.get("force_refresh", []))
        self.cache_cfgs = {}
        self.variants = {}  # caller task name -> {alias: (base task name, cache cfg)}
        self.cache_stores = {}
        self.workspace = os.path.realpath(workspace)
        self.out_dir = out_dir
        self.env = env
        self.clean_cwd = clean_cwd
        self.counter = 0
        self.jobs_path = os.path.join(out_dir, "jobs.jsonl")
        self.proc_env = dict(os.environ)
        self.proc_env.update(env)

    def getenv(self, name):
        if name in self.env:
            return self.env[name]
        return os.environ.get(name)

    # -------------------------------------------------- validation
    def validate(self):
        for task in self.tasks.values():
            self._resolve_defaults(task)
        for task in self.tasks.values():
            if task.cache is not None:
                self.cache_cfgs[task.name] = self._normalize_cache(task, task.cache)
        for task in self.tasks.values():
            self._collect_variants(task)
        for task in self.tasks.values():
            for n in walk(task.requires or []):
                if isinstance(n, Call) and n.name not in BUILTINS:
                    self._check_call_static(n, task.name)
            for _, crit in task.success:
                body = crit.body if isinstance(crit, Block) else [crit]
                for n in walk(body):
                    if isinstance(n, Call) and n.name not in BUILTINS:
                        raise InvalidPipe(f"task '{task.name}': task call '{n.name}' not allowed in success")
                    if isinstance(n, Call) and n.name in ("fail", "fails"):
                        raise InvalidPipe(f"task '{task.name}': {n.name}() only allowed in requires")
            for n in walk(task.requires or []):
                if isinstance(n, Call) and n.name in ("fail", "fails"):
                    if len(n.args) != 1 or n.kwargs or not isinstance(n.args[0], Call) \
                            or n.args[0].name in BUILTINS:
                        raise InvalidPipe(f"task '{task.name}': {n.name}() expects a task call")
            if task.output is not None and "${params." not in task.output:
                self.resolve_output(task, {}, self.workspace)
            if task.timeout is not None and task.timeout <= 0:
                raise InvalidPipe(f"task '{task.name}': timeout must be positive")
        self._check_cycles()

    def _normalize_cache(self, task, raw, label=None):
        cfg = normalize_config(label or task.name, raw)
        key = cfg.get("key") or {}
        pnames = {p.name for p in task.params}
        for lst in key.values():
            for n in lst:
                if n not in pnames:
                    raise CacheError(f"task '{label or task.name}' cache key: unknown parameter '{n}'")
        return cfg

    def _collect_variants(self, task):
        found = {}
        for n in walk(task.requires or []):
            if not isinstance(n, TaskVariant):
                continue
            where = f"task '{task.name}'"
            if n.base not in self.tasks:
                raise InvalidPipe(f"{where}: CachedTask variant '{n.name}' of undefined task '{n.base}'")
            if n.name in self.tasks or n.name in BUILTINS or n.name == "CachedTask":
                raise InvalidPipe(f"{where}: variant name '{n.name}' shadows a task or builtin")
            if n.name in found:
                raise InvalidPipe(f"{where}: duplicate variant '{n.name}'")
            base = self.tasks[n.base]
            label = f"{n.base}' variant '{n.name}"
            raw = apply_overrides(base.cache, n.overrides)
            found[n.name] = (n.base, self._normalize_cache(base, raw, label))
        self.variants[task.name] = found

    def resolve_call(self, caller_name, call_name):
        """Map a call name inside caller's requires to (task, cache cfg override or None)."""
        v = self.variants.get(caller_name, {}).get(call_name)
        if v is not None:
            return self.tasks[v[0]], v[1]
        return self.tasks.get(call_name), None

    # -------------------------------------------------- caching
    def cache_config(self, task, override=None):
        """Effective cache config for task, or None if the task is not cacheable."""
        cfg = override if override is not None else self.cache_cfgs.get(task.name)
        if cfg is None or not cfg["enabled"] or not self.cache_global_enabled:
            return None
        if task.name in self.force_refresh:
            return None
        return cfg

    def cache_store(self, cfg):
        loc = cfg.get("location") or self.cache_global_location or DEFAULT_LOCATION
        loc = os.path.abspath(os.path.join(self.workspace, os.path.expanduser(loc)))
        store = self.cache_stores.get(loc)
        if store is None:
            store = self.cache_stores[loc] = CacheStore(loc)
        return store

    def resolve_inputs(self, task, params, cwd):
        if task.inputs is None:
            return None
        ctx = Context(self, params, cwd, None)
        out = []
        for node in task.inputs:
            try:
                v = _plain(eval_expr(node, ctx))
                items = v if isinstance(v, list) else [v]
                for it in items:
                    out.append(os.path.normpath(os.path.join(cwd, fmt(it))))
            except EvalError as e:
                raise InvalidPipe(f"task '{task.name}' inputs: {e}")
        return out

    def _resolve_defaults(self, task):
        dummy = Context(self, {}, self.workspace, None)
        for p in task.params:
            if not p.has_default:
                continue
            what = f"task '{task.name}' parameter '{p.name}' default"
            try:
                if isinstance(p.default, Env) or (isinstance(p.default, Ref) and not p.default.name.startswith("params.")
                                                  and p.default.name not in ("workspace", "output")):
                    raw = self.getenv(p.default.name)
                    if raw is None:
                        raise EvalError(f"{what}: undefined environment variable {p.default.name}")
                    p.default_value = cast_env(raw, p.type, what)
                else:
                    p.default_value = check_type(eval_expr(p.default, dummy), p.type, what)
            except EvalError as e:
                raise InvalidPipe(str(e))

    def _check_call_static(self, call, caller):
        target, _ = self.resolve_call(caller, call.name)
        if target is None:
            raise InvalidPipe(f"task '{caller}' calls undefined task '{call.name}'")
        self._check_arity(target, len(call.args), list(call.kwargs.keys()), f"in task '{caller}': ")
        # static type checks for literal args
        names = [p.name for p in target.params]
        pmap = {p.name: p for p in target.params}
        lits = list(zip(names, call.args)) + list(call.kwargs.items())
        for pname, arg in lits:
            if isinstance(arg, (Lit, ListLit)) and all(isinstance(x, Lit) for x in getattr(arg, "items", [])):
                try:
                    check_type(eval_expr(arg, Context(self, {}, self.workspace, None)), pmap[pname].type,
                               f"argument '{pname}' of '{call.name}'")
                except EvalError as e:
                    raise InvalidPipe(f"in task '{caller}': {e}")

    @staticmethod
    def _check_arity(target, npos, kwnames, prefix=""):
        names = [p.name for p in target.params]
        if npos > len(names):
            raise InvalidPipe(f"{prefix}too many arguments for task '{target.name}'")
        given = set(names[:npos])
        for k in kwnames:
            if k not in names:
                raise InvalidPipe(f"{prefix}task '{target.name}' has no parameter '{k}'")
            if k in given:
                raise InvalidPipe(f"{prefix}parameter '{k}' of task '{target.name}' given twice")
            given.add(k)
        for p in target.params:
            if p.name not in given and not p.has_default:
                raise InvalidPipe(f"{prefix}missing argument '{p.name}' for task '{target.name}'")

    def _check_cycles(self):
        graph = {}
        for name, task in self.tasks.items():
            graph[name] = [self.resolve_call(name, n.name)[0].name for n in walk(task.requires or [])
                           if isinstance(n, Call) and n.name not in BUILTINS]
        state = {}

        def dfs(n, stack):
            state[n] = 1
            stack.append(n)
            for m in graph.get(n, []):
                if m == n:
                    raise InvalidPipe(f"recursive call: task '{n}' requires itself")
                if state.get(m) == 1:
                    cyc = stack[stack.index(m):] + [m]
                    raise InvalidPipe("circular dependency: " + " -> ".join(cyc))
                if state.get(m) is None:
                    dfs(m, stack)
            stack.pop()
            state[n] = 2

        for n in graph:
            if state.get(n) is None:
                dfs(n, [])

    # -------------------------------------------------- helpers
    def bind(self, task, args, kwargs):
        self._check_arity(task, len(args), list(kwargs.keys()))
        names = [p.name for p in task.params]
        given = dict(zip(names, args))
        given.update(kwargs)
        out = {}
        for p in task.params:
            if p.name in given:
                try:
                    out[p.name] = check_type(given[p.name], p.type, f"argument '{p.name}' of task '{task.name}'")
                except EvalError as e:
                    raise InvalidPipe(str(e))
            else:
                out[p.name] = p.default_value
        return out

    def resolve_output(self, task, params, parent_cwd):
        if task.output is None:
            return None, None
        ctx = Context(self, params, parent_cwd, None)
        try:
            rel = REF_RE.sub(lambda m: fmt(ctx.ref(m.group(1))) if m.group(1) != "output" else m.group(0),
                             task.output)
        except EvalError as e:
            raise InvalidPipe(f"task '{task.name}' output: {e}")
        absp = os.path.normpath(os.path.join(parent_cwd, rel))
        if not within(absp, self.workspace):
            raise InvalidPipe(f"task '{task.name}' output '{rel}' escapes the workspace")
        return rel, absp

    def emit(self, event, job_id, task, parent, **extra):
        rec = {"event": event, "job_id": job_id, "task": task, "parent": parent}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def write_job(self, rec):
        with open(self.jobs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    # -------------------------------------------------- execution
    def start(self, task_name, args, kwargs):
        if task_name not in self.tasks:
            raise InvalidPipe(f"entry task '{task_name}' is not defined")
        task = self.tasks[task_name]
        params = self.bind(task, args, kwargs)
        os.makedirs(self.out_dir, exist_ok=True)
        open(self.jobs_path, "w").close()
        if self.clean_cwd:
            for entry in os.listdir(self.workspace):
                p = os.path.join(self.workspace, entry)
                if os.path.realpath(p) == os.path.realpath(self.out_dir):
                    continue
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
        return self.run_job(task, params, None, self.workspace)

    def run_job(self, task, params, parent, parent_cwd, cache_override=None):
        self.counter += 1
        job_id = self.counter
        t0 = time.monotonic()
        rel_out, abs_out = self.resolve_output(task, params, parent_cwd)
        self.emit("TASK_STARTED", job_id, task.name, parent, params=params)
        if abs_out is not None:
            os.makedirs(abs_out, exist_ok=True)
        cwd = abs_out if abs_out is not None else parent_cwd

        cache_cfg = self.cache_config(task, cache_override)
        inputs = self.resolve_inputs(task, params, cwd)
        rec = {"job_id": job_id, "task": task.name, "params": params, "stdout": "", "stderr": "",
               "timed_out": False, "success": {}, "output": rel_out, "exit_code": None,
               "parent": parent, "duration": 0.0, "inputs": inputs,
               "cache": dict(cache_cfg) if cache_cfg is not None else None}
        if cache_cfg is not None:
            rec["cache_hit"] = False
            rec["cache_key"] = None

        ok = True
        reason = None
        if task.requires is not None:
            def caller(call, cctx):
                target, override = self.resolve_call(task.name, call.name)
                if target is None:
                    raise InvalidPipe(f"undefined task '{call.name}'")
                a = [_plain(eval_expr(x, cctx)) for x in call.args]
                kw = {k: _plain(eval_expr(v, cctx)) for k, v in call.kwargs.items()}
                p = self.bind(target, a, kw)
                return self.run_job(target, p, job_id, cwd, override)

            rctx = Context(self, params, cwd, abs_out, task_caller=caller)
            try:
                exec_stmts(task.requires, rctx, blocking=True)
            except RequireFailed as e:
                ok = False
                reason = f"requirement '{e}' failed"
            except _Return:
                pass
            except (_Break, _Continue):
                pass
            except EvalError as e:
                raise InvalidPipe(f"task '{task.name}' requires: {e}")

        script = self.build_script(task, params, cwd, abs_out) if ok and task.run is not None else None
        hit = None
        if ok and cache_cfg is not None:
            store = self.cache_store(cache_cfg)
            key = compute_key(task, cache_cfg, params, inputs, task.run)
            rec["cache_key"] = key
            self.emit("CACHE_CHECK", job_id, task.name, parent, cache_key=key,
                      strategy=cache_cfg["strategy"])
            ttl = ttl_seconds(cache_cfg) if cache_cfg["strategy"] == "stale" else None
            hit = store.lookup(key, ttl)
            if hit is not None:
                self.emit("CACHE_HIT", job_id, task.name, parent, cache_key=key)
                store.restore_output(key, abs_out)
                rec.update(stdout=hit.get("stdout", ""), stderr=hit.get("stderr", ""),
                           timed_out=hit.get("timed_out", False), exit_code=hit.get("exit_code", 0),
                           success=hit.get("success", {}), cache_hit=True)
                ok = rec["exit_code"] == 0 and all(rec["success"].values())
                if not ok:
                    reason = "cached result failed"
            else:
                self.emit("CACHE_MISS", job_id, task.name, parent, cache_key=key)

        if ok and hit is None:
            self.emit("TASK_RUNNING", job_id, task.name, parent)
            code = 0
            if script is not None:
                code, out, err, timed_out = self.execute(task, script, cwd)
                rec.update(stdout=out, stderr=err, timed_out=timed_out)
            rec["exit_code"] = code
            success = {}
            sctx = Context(self, params, cwd, abs_out, rec["stdout"], rec["stderr"], code)
            for name, crit in task.success:
                success[name] = self.eval_criterion(crit, sctx)
            rec["success"] = success
            ok = code == 0 and all(success.values())
            if not ok:
                reason = f"exit code {code}" if code != 0 else "success criteria failed"
            elif cache_cfg is not None:
                snapshot = abs_out
                if snapshot is not None and within(store.location, snapshot):
                    snapshot = None
                store.store(rec["cache_key"], {
                    "task": task.name, "params": params, "stdout": rec["stdout"],
                    "stderr": rec["stderr"], "exit_code": code, "timed_out": rec["timed_out"],
                    "success": success, "output": rel_out,
                }, snapshot)

        rec["duration"] = round(time.monotonic() - t0, 4)
        self.write_job(rec)
        if ok:
            self.emit("TASK_COMPLETED", job_id, task.name, parent, duration=rec["duration"])
        else:
            self.emit("TASK_FAILED", job_id, task.name, parent, duration=rec["duration"], reason=reason)
        return ok

    def eval_criterion(self, crit, base):
        ctx = Context(self, base.params, base.cwd, base.output_abs, base.stdout, base.stderr, base.exit_code)
        try:
            if isinstance(crit, Block):
                try:
                    exec_stmts(crit.body, ctx, blocking=False)
                except _Return as r:
                    return truthy(r.value)
                return False
            return truthy(eval_expr(crit, ctx))
        except (EvalError, _Break, _Continue):
            return False

    def build_script(self, task, params, cwd, abs_out):
        ctx = Context(self, params, cwd, abs_out)

        def sub(m):
            try:
                return fmt_shell(ctx.ref(m.group(1)))
            except EvalError as e:
                raise InvalidPipe(f"task '{task.name}' run: {e}")

        return REF_RE.sub(sub, dedent_run(task.run))

    def execute(self, task, script, cwd):
        proc = subprocess.Popen(["/bin/sh", "-c", script], cwd=cwd, env=self.proc_env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        timed_out = False
        try:
            out, err = proc.communicate(timeout=task.timeout)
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
        return code, clean(out), clean(err), timed_out


def clean(b):
    s = b.decode("utf-8", errors="replace") if isinstance(b, bytes) else (b or "")
    return s.replace("‘", "'").replace("’", "'")


def parse_entry(text):
    p = Parser(text)
    node = p.parse_expr()
    if p.peek().kind != "EOF":
        p.error("unexpected trailing input in entry")
    if isinstance(node, Var):
        return node.name, [], {}
    if isinstance(node, Call):
        return node.name, node.args, node.kwargs
    raise PipeSyntaxError("entry must be a task name or a task call")
