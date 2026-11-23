"""Static validation and job execution."""
import dataclasses
import json
import os
import signal
import subprocess
import time

from . import cache as cachemod
from .errors import InvalidPipe
from .evaluator import (BUILTINS, REF_RE, Context, Interpreter, RequiresFailed, to_str)
from .parser import Task, type_str

TIMEOUT_EXIT = 124


# --------------------------------------------------------------------------- typing

def check_value(typ, v, what):
    t = typ[0]
    if t == "int" and isinstance(v, int) and not isinstance(v, bool):
        return v
    if t == "float" and isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if t == "string" and isinstance(v, str):
        return v
    if t == "bool" and isinstance(v, bool):
        return v
    if t == "list" and isinstance(v, list):
        return [check_value(typ[1], x, what) for x in v]
    raise InvalidPipe(f"type mismatch for {what}: expected {type_str(typ)}, got {v!r}")


def cast_env(typ, s, what):
    t = typ[0]
    try:
        if t == "int":
            try:
                return int(s.strip())
            except ValueError:
                f = float(s.strip())
                if f.is_integer():
                    return int(f)
                raise
        if t == "float":
            return float(s.strip())
        if t == "bool":
            low = s.strip().lower()
            if low in ("1", "true", "yes", "on"):
                return True
            if low in ("0", "false", "no", "off", ""):
                return False
            f = float(low)
            return f != 0
        if t == "string":
            return s
    except ValueError:
        pass
    if t == "list":
        try:
            return check_value(typ, json.loads(s), what)
        except (ValueError, InvalidPipe):
            pass
    raise InvalidPipe(f"cannot convert environment value {s!r} to {type_str(typ)} for {what}")


def is_literal(e):
    k = e[0]
    if k in ("num", "bool"):
        return True
    if k == "str":
        return "${" not in e[1]
    if k == "list":
        return all(is_literal(x) for x in e[1])
    if k == "unary" and e[1] == "-":
        return is_literal(e[2])
    return False


def literal_value(e):
    ctx = Context({}, "", "", "", {})
    return Interpreter(ctx).eval(e)


def env_default(e):
    """Return env var name if default is an env reference, else None."""
    if e[0] == "env":
        return e[1]
    if e[0] == "ref" and not e[1].startswith("params.") and e[1] not in ("workspace", "output"):
        return e[1]
    return None


def bind_params(task, args, kwargs, env, ctx_factory=None):
    params = task.params
    if len(args) > len(params):
        raise InvalidPipe(f"too many arguments for task {task.name!r}")
    names = [p.name for p in params]
    for k in kwargs:
        if k not in names:
            raise InvalidPipe(f"unknown argument {k!r} for task {task.name!r}")
    out = {}
    for i, p in enumerate(params):
        what = f"{task.name}.{p.name}"
        if i < len(args):
            if p.name in kwargs:
                raise InvalidPipe(f"multiple values for argument {p.name!r} of task {task.name!r}")
            out[p.name] = check_value(p.type, args[i], what)
        elif p.name in kwargs:
            out[p.name] = check_value(p.type, kwargs[p.name], what)
        elif p.has_default:
            out[p.name] = eval_default(p, env, what)
        else:
            raise InvalidPipe(f"missing argument {p.name!r} for task {task.name!r}")
    return out


def eval_default(p, env, what):
    name = env_default(p.default)
    if name is not None:
        if name in env:
            raw = env[name]
        elif name in os.environ:
            raw = os.environ[name]
        else:
            raise InvalidPipe(f"undefined environment variable {name!r} for {what}")
        if not isinstance(raw, str):
            return check_value(p.type, raw, what)
        return cast_env(p.type, raw, what)
    ctx = Context({}, "", "", "", env)
    return check_value(p.type, Interpreter(ctx).eval(p.default), what)


# --------------------------------------------------------------------------- static validation

def make_variant(task, overrides):
    """Copy of `task` whose cache config has CachedTask(...) overrides applied."""
    variant = dataclasses.replace(task)
    variant.cache = cachemod.apply_overrides(task.cache_raw, overrides, task.name)
    cachemod.validate_task_cache(variant, [p.name for p in task.params])
    return variant


def walk_cached_decls(node, acc):
    if isinstance(node, tuple):
        if node and node[0] == "cached_decl":
            acc.append(node)
            return
        for x in node:
            walk_cached_decls(x, acc)
    elif isinstance(node, list):
        for x in node:
            walk_cached_decls(x, acc)


def static_cache_value(v):
    if v[0] == "obj":
        return {k: static_cache_value(x) for k, x in v[1]}
    if not is_literal(v):
        raise ValueError
    return literal_value(v)


def walk_calls(node, acc):
    if isinstance(node, tuple):
        if node and node[0] == "call":
            acc.append(node)
        for x in node:
            walk_calls(x, acc)
    elif isinstance(node, list):
        for x in node:
            walk_calls(x, acc)
    elif isinstance(node, dict):
        for x in node.values():
            walk_calls(x, acc)


def validate(tasks, env):
    graph = {}
    for name, task in tasks.items():
        if task.run is None and task.requires is None:
            raise InvalidPipe(f"task {name!r} needs a run or requires field")
        for p in task.params:
            if p.has_default and env_default(p.default) is None:
                if not is_literal(p.default):
                    continue
                check_value(p.type, literal_value(p.default), f"{name}.{p.name}")
        decls = []
        walk_cached_decls(task.requires or [], decls)
        variants = {}
        for _, base, var, overrides in decls:
            if base not in tasks:
                raise InvalidPipe(f"undefined task {base!r} in CachedTask of {name!r}")
            variants[var] = base
            try:
                vals = [(path, static_cache_value(v)) for path, v in overrides]
            except ValueError:
                continue
            make_variant(tasks[base], vals)
        calls = []
        walk_calls(task.requires or [], calls)
        deps = set()
        for c in calls:
            cname = c[1]
            if cname in variants:
                cname = variants[cname]
            if cname in tasks:
                deps.add(cname)
                if all(is_literal(a) for a in c[2]) and all(is_literal(v) for v in c[3].values()):
                    args = [literal_value(a) for a in c[2]]
                    kwargs = {k: literal_value(v) for k, v in c[3].items()}
                    bind_params(tasks[cname], args, kwargs, env)
            elif cname not in BUILTINS:
                raise InvalidPipe(f"undefined task {cname!r} called from {name!r}")
        scalls = []
        walk_calls([e[2] for e in task.success], scalls)
        for c in scalls:
            if c[1] in tasks or c[1] in ("fail", "fails"):
                raise InvalidPipe(f"task calls are not allowed in success of {name!r}")
            if c[1] not in BUILTINS:
                raise InvalidPipe(f"undefined function {c[1]!r} in {name!r}")
        cachemod.validate_task_cache(task, [p.name for p in task.params])
        graph[name] = deps

    state = {}

    def dfs(n, stack):
        state[n] = 1
        for d in sorted(graph[n]):
            if state.get(d) == 1:
                raise InvalidPipe("circular dependency: " + " -> ".join(stack + [n, d]))
            if d not in state:
                dfs(d, stack + [n])
        state[n] = 2

    for n in tasks:
        if n not in state:
            dfs(n, [])


# --------------------------------------------------------------------------- runner

def clean_text(s):
    return s.replace("‘", "'")


def within(path, root):
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Runner:
    def __init__(self, tasks, workspace, out_dir, env, cache_cfg=None):
        self.cache_cfg = cache_cfg or cachemod.load_global({})
        self.stores = {}
        self.tasks = tasks
        self.workspace = os.path.abspath(workspace)
        self.out_dir = out_dir
        self.env = env
        self.next_id = 1
        self.jobs_path = os.path.join(out_dir, "jobs.jsonl")
        with open(self.jobs_path, "w"):
            pass

    def emit(self, event, job_id, task, params, parent, **extra):
        rec = {"event": event, "job_id": job_id, "task": task, "params": params, "parent": parent}
        rec.update(extra)
        print(json.dumps(rec), flush=True)

    def record(self, rec):
        with open(self.jobs_path, "a") as fh:
            fh.write(json.dumps(rec) + "\n")

    def substitute(self, text, params, output_dir, for_shell=False):
        def rep(m):
            key = m.group(1).strip()
            if key.startswith("params."):
                k = key[len("params."):]
                if k not in params:
                    raise InvalidPipe(f"undefined parameter {k!r}")
                v = params[k]
                if isinstance(v, list):
                    return " ".join(to_str(x) for x in v)
                return to_str(v)
            if key == "workspace":
                return self.workspace
            if key == "output" and output_dir is not None:
                return output_dir
            if for_shell:
                return m.group(0)
            if key in self.env:
                return str(self.env[key])
            if key in os.environ:
                return os.environ[key]
            raise InvalidPipe(f"cannot resolve ${{{key}}}")
        return REF_RE.sub(rep, text)

    def make_variant(self, base, overrides):
        return make_variant(self.tasks[base], overrides)

    def call(self, name, args, kwargs, parent, base_cwd):
        task = name if isinstance(name, Task) else self.tasks.get(name)
        if task is None:
            raise InvalidPipe(f"undefined task {name!r}")
        params = bind_params(task, args, kwargs, self.env)
        return self.run_job(task, params, parent, base_cwd)

    def run_job(self, task, params, parent, base_cwd):
        job_id = self.next_id
        self.next_id += 1
        start = time.monotonic()
        self.emit("TASK_STARTED", job_id, task.name, params, parent)

        output_field = None
        cwd = base_cwd
        if task.output is not None:
            output_field = self.substitute(task.output, params, None)
            path = output_field if os.path.isabs(output_field) else os.path.join(base_cwd, output_field)
            path = os.path.normpath(path)
            if not within(path, self.workspace):
                raise InvalidPipe(f"output path {output_field!r} escapes the workspace")
            os.makedirs(path, exist_ok=True)
            cwd = path
            if not os.path.isabs(output_field):
                output_field = os.path.relpath(path, self.workspace)

        rec = {"job_id": job_id, "task": task.name, "params": params, "stdout": "",
               "stderr": "", "timed_out": False, "success": {}, "output": output_field,
               "exit_code": None, "parent": parent, "duration": 0.0,
               "inputs": None if task.inputs is None else cachemod.resolve_inputs(
                   [self.substitute(x, params, cwd) for x in task.inputs], cwd),
               "cache": None}
        ccfg = self.cache_config(task)
        if ccfg is not None:
            rec["cache"] = ccfg

        def finish(ok):
            rec["duration"] = round(time.monotonic() - start, 4)
            self.record(rec)
            self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task.name, params,
                      parent, exit_code=rec["exit_code"], success=rec["success"])
            return ok

        if task.requires is not None:
            ctx = Context(params, self.workspace, cwd, cwd, self.env,
                          call_task=lambda n, a, k: self.call(n, a, k, job_id, cwd),
                          make_variant=self.make_variant)
            interp = Interpreter(ctx, self.tasks.keys())
            try:
                interp.run_block(task.requires, requires_mode=True)
            except RequiresFailed:
                return finish(False)
            except Exception as exc:  # noqa: BLE001
                from .evaluator import _Return, _Break, _Continue
                if isinstance(exc, _Return):
                    if exc.value is False:
                        return finish(False)
                elif isinstance(exc, (_Break, _Continue)):
                    raise InvalidPipe("break/continue outside of loop")
                else:
                    raise

        cache_key = None
        if ccfg is not None:
            store = self.store_for(ccfg)
            cache_base, cache_key = cachemod.compute_key(task, params, ccfg, rec["inputs"], output_field)
            rec["cache_hit"] = False
            rec["cache_key"] = cache_key
            self.emit("CACHE_CHECK", job_id, task.name, params, parent,
                      cache_key=cache_key, strategy=ccfg["strategy"])
            meta, hit_key = store.lookup(cache_base, cache_key, ccfg)
            if meta is not None:
                if task.output is not None:
                    store.restore_files(hit_key, cwd)
                for k in ("stdout", "stderr", "exit_code", "timed_out", "success"):
                    rec[k] = meta.get(k, rec[k])
                rec["cache_hit"] = True
                self.emit("CACHE_HIT", job_id, task.name, params, parent, cache_key=cache_key)
                return finish(bool(meta.get("ok")))
            self.emit("CACHE_MISS", job_id, task.name, params, parent, cache_key=cache_key)

        self.emit("TASK_RUNNING", job_id, task.name, params, parent)
        ok = True
        if task.run is not None:
            script = self.substitute(task.run, params, cwd, for_shell=True)
            self.execute(script, cwd, task.timeout, rec)
            if rec["timed_out"]:
                ok = False
        if task.success:
            ctx = Context(params, self.workspace, cwd, cwd, self.env,
                          stdout=rec["stdout"], stderr=rec["stderr"], exit_code=rec["exit_code"])
            for name, kind, ast in task.success:
                interp = Interpreter(ctx, self.tasks.keys())
                if kind == "expr":
                    val = interp.eval(ast)
                else:
                    val = interp.run_function(ast)
                val = val is True
                rec["success"][name] = val
                ok = ok and val
        elif task.run is not None:
            ok = ok and rec["exit_code"] == 0
        if cache_key is not None and not rec["timed_out"]:
            meta = {k: rec[k] for k in ("stdout", "stderr", "exit_code", "timed_out", "success")}
            meta["ok"] = ok
            store.save(cache_base, cache_key, meta, cwd if task.output is not None else None)
        return finish(ok)

    def cache_config(self, task):
        g = self.cache_cfg
        if task.cache is None or not task.cache.get("enabled"):
            return None
        if not g["enabled"] or task.name in g["force_refresh"]:
            return None
        cfg = dict(task.cache)
        if g.get("location"):
            cfg["location"] = g["location"]
        return cfg

    def store_for(self, cfg):
        loc = cfg["location"]
        root = loc if os.path.isabs(loc) else os.path.join(self.workspace, loc)
        root = os.path.normpath(root)
        if root not in self.stores:
            self.stores[root] = cachemod.Store(root)
        return self.stores[root]

    def execute(self, script, cwd, timeout, rec):
        env = dict(os.environ)
        env.update({k: str(v) for k, v in self.env.items()})
        proc = subprocess.Popen(["/bin/sh", "-c", script], cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=timeout)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                out, err = b"", b""
            rec["timed_out"] = True
            code = TIMEOUT_EXIT
        if code is not None and code < 0 and not rec["timed_out"]:
            code = 128 - code
        rec["stdout"] = clean_text(out.decode("utf-8", errors="replace"))
        rec["stderr"] = clean_text(err.decode("utf-8", errors="replace"))
        rec["exit_code"] = code
