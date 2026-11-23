"""Job execution."""
import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import time

from .cache import (DEFAULT_LOCATION, CacheStore, apply_overrides, compute_key,
                    hash_inputs, resolve_config)
from .errors import InvalidPipe
from .interp import Context, Evaluator, RequiresFailed, interpolate
from .values import check_value, fmt_shell

TIMEOUT_EXIT = 124


def clean_text(s):
    return s.replace("‘", "'").replace("’", "'")


def bind_args(task, args, kwargs):
    params = task.params
    if len(args) > len(params):
        raise InvalidPipe(f"task {task.name!r} takes {len(params)} argument(s), got {len(args)}")
    bound = {}
    for p, v in zip(params, args):
        bound[p.name] = v
    names = {p.name for p in params}
    for k, v in kwargs.items():
        if k not in names:
            raise InvalidPipe(f"task {task.name!r} has no parameter {k!r}")
        if k in bound:
            raise InvalidPipe(f"task {task.name!r} got multiple values for {k!r}")
        bound[k] = v
    result = {}
    for p in params:
        if p.name in bound:
            result[p.name] = check_value(bound[p.name], p.type, f"{task.name}.{p.name}")
        elif p.has_default:
            v = p.default
            result[p.name] = list(v) if isinstance(v, list) else v
        else:
            raise InvalidPipe(f"missing argument {p.name!r} for task {task.name!r}")
    return result


def substitute_text(text, params, workspace, output):
    def rep(m):
        key = m.group(1).strip()
        if key.startswith("params."):
            name = key[len("params."):]
            if name not in params:
                raise InvalidPipe(f"unknown parameter {name!r}")
            return fmt_shell(params[name])
        if key == "workspace":
            return workspace
        if key == "output":
            return output
        return m.group(0)

    return re.sub(r"\$\{([^}]*)\}", rep, text)


def within(path, root):
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class Runner:
    def __init__(self, tasks, workspace, out_dir, env, cache_settings=None):
        self.tasks = tasks
        cs = cache_settings or {}
        self.cache_enabled = cs.get("enabled", True)
        self.cache_location = cs.get("location")
        self.force_refresh = set(cs.get("force_refresh") or [])
        self.stores = {}
        self.workspace = workspace
        self.out_dir = out_dir
        self.env = env
        self.counter = 0
        self.stack = []
        self.jobs_path = os.path.join(out_dir, "jobs.jsonl")
        open(self.jobs_path, "w").close()

    def emit(self, event, job_id, **extra):
        rec = {"event": event, "job_id": job_id}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def write_job(self, rec):
        with open(self.jobs_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def resolve_output(self, task, params, parent_cwd):
        if task.output is None:
            return None, parent_cwd
        out_str = substitute_text(task.output, params, self.workspace, parent_cwd)
        out_str = interpolate_env(out_str, self.env)
        path = out_str if os.path.isabs(out_str) else os.path.join(parent_cwd, out_str)
        path = os.path.normpath(path)
        if not within(path, self.workspace):
            raise InvalidPipe(f"output path {out_str!r} escapes the workspace")
        if not os.path.isabs(out_str):
            out_str = os.path.relpath(path, self.workspace).replace(os.sep, "/")
        return out_str, path

    def cache_config(self, task, params, cwd, overrides=None):
        cfg = getattr(task, "cache_cfg", None)
        if overrides:
            cfg = apply_overrides(task.cache, overrides, task.name)
        if cfg is not None and self.cache_enabled and task.name not in self.force_refresh:
            cfg = resolve_config(
                cfg, task.name,
                lambda s: interpolate_env(substitute_text(s, params, self.workspace, cwd),
                                          self.env))
        if (cfg is None or not cfg["enabled"] or not self.cache_enabled
                or task.name in self.force_refresh):
            return None
        return cfg

    def store_for(self, cfg):
        loc = cfg.get("location") or self.cache_location or DEFAULT_LOCATION
        loc = interpolate_env(loc.replace("${workspace}", self.workspace), self.env)
        loc = os.path.normpath(os.path.join(self.workspace, os.path.expanduser(loc)))
        if loc not in self.stores:
            self.stores[loc] = CacheStore(loc)
        return self.stores[loc]

    def resolve_inputs(self, task, params, cwd):
        if task.inputs is None:
            return None
        out = []
        for pat in task.inputs:
            p = substitute_text(pat, params, self.workspace, cwd)
            p = interpolate_env(p, self.env)
            out.append(os.path.normpath(os.path.join(cwd, p)))
        return out

    def run_task(self, name, args, kwargs, parent_id, parent_cwd, cache_overrides=None):
        task = self.tasks.get(name)
        if task is None:
            raise InvalidPipe(f"undefined task {name!r}")
        if name in self.stack:
            raise InvalidPipe(f"recursive call to task {name!r}")
        params = bind_args(task, args, kwargs)
        out_str, cwd = self.resolve_output(task, params, parent_cwd)

        self.counter += 1
        job_id = self.counter
        start = time.monotonic()
        info = {"task": name, "params": params, "parent": parent_id}
        self.emit("TASK_STARTED", job_id, **info)
        os.makedirs(cwd, exist_ok=True)

        self.stack.append(name)
        try:
            ok_requires = True
            if task.requires is not None:
                ctx = Context(params, self.workspace, cwd, cwd, self.env, tasks=self.tasks,
                              call_task=lambda n, a, k, o=None: self.run_task(
                                  n, a, k, job_id, cwd, o))
                try:
                    Evaluator(ctx, "requires").run_function(task.requires)
                except RequiresFailed:
                    ok_requires = False
        finally:
            self.stack.pop()

        stdout = stderr = ""
        exit_code = None
        timed_out = False
        success = {}
        inputs = self.resolve_inputs(task, params, cwd)
        cfg = self.cache_config(task, params, cwd, cache_overrides)
        cache_hit = False
        cache_key = None
        meta = None
        if ok_requires and cfg is not None:
            store = self.store_for(cfg)
            self.emit("CACHE_CHECK", job_id, **info)
            cache_key = compute_key(task, cfg, params, inputs or [])
            meta = store.lookup(cache_key, cfg)
            hit_key = cache_key
            if meta is None and cfg["strategy"] == "content":
                # Entry written by another strategy variant of this task (e.g. the
                # base task vs a CachedTask override): valid if inputs unchanged.
                shared_key = compute_key(task, cfg, params, inputs or [], include_inputs=False)
                shared = store.lookup(shared_key, cfg)
                if (shared is not None
                        and shared.get("inputs_hash") == hash_inputs(inputs or [])):
                    meta, hit_key = shared, shared_key
            if meta is not None:
                cache_hit = True
                store.restore(hit_key, meta, cwd if task.output is not None else None)
                self.emit("CACHE_HIT", job_id, **info, cache_key=cache_key)
            else:
                self.emit("CACHE_MISS", job_id, **info, cache_key=cache_key)
        if cache_hit:
            stdout, stderr = meta["stdout"], meta["stderr"]
            exit_code, timed_out = meta["exit_code"], meta["timed_out"]
            success = dict(meta["success"])
            passed = (not timed_out) and exit_code == 0 and all(success.values())
        elif ok_requires:
            self.emit("TASK_RUNNING", job_id, **info)
            exit_code = 0
            if task.run is not None:
                stdout, stderr, exit_code, timed_out = self.execute(task, params, cwd)
            ctx = Context(params, self.workspace, cwd, cwd, self.env, stdout=stdout,
                          stderr=stderr, exit_code=exit_code, tasks=self.tasks)
            for cname, kind, body in task.success:
                ev = Evaluator(ctx, "success")
                ctx.vars = {}
                ctx.types = {}
                if kind == "expr":
                    val = ev.eval(body)
                else:
                    val = ev.run_function(body)
                val = ev.deref(val)
                success[cname] = bool(val) if isinstance(val, (bool, int, float)) else False
            passed = (not timed_out) and exit_code == 0 and all(success.values())
            if cfg is not None and not timed_out:
                # Inputs as they are after the run, so a task that produces or
                # updates its own inputs hits next time.
                entry = {
                    "stdout": stdout, "stderr": stderr, "exit_code": exit_code,
                    "timed_out": timed_out, "success": success,
                    "inputs_hash": hash_inputs(inputs or []),
                }
                out_dir = cwd if task.output is not None else None
                store = self.store_for(cfg)
                # Strategy-independent entry, shared by all CachedTask variants.
                store.save(compute_key(task, cfg, params, inputs or [], include_inputs=False),
                           entry, out_dir)
                if cfg["strategy"] == "content":
                    store.save(compute_key(task, cfg, params, inputs or []), entry, out_dir)
        else:
            passed = False

        duration = round(time.monotonic() - start, 4)
        rec = {
            "job_id": job_id, "task": name, "params": params,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "success": success, "output": out_str, "exit_code": exit_code,
            "parent": parent_id, "duration": duration,
            "inputs": inputs, "cache": cfg,
        }
        if cfg is not None:
            rec["cache_hit"] = cache_hit
            rec["cache_key"] = cache_key
        self.write_job(rec)
        self.emit("TASK_COMPLETED" if passed else "TASK_FAILED", job_id, **info,
                  exit_code=exit_code, duration=duration)
        return passed

    def execute(self, task, params, cwd):
        script = substitute_text(task.run, params, self.workspace, cwd)
        script = textwrap.dedent(script).strip("\n") + "\n"
        shell = "/bin/sh" if os.path.exists("/bin/sh") else "sh"
        env = dict(os.environ)
        env.update(self.env)
        proc = subprocess.Popen(
            [shell, "-c", script], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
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
            code = TIMEOUT_EXIT
        dec = lambda b: clean_text((b or b"").decode("utf-8", errors="replace"))
        return dec(out), dec(err), code, timed_out


def interpolate_env(s, env):
    def rep(m):
        name = m.group(1) or m.group(2)
        return env.get(name, m.group(0))

    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", rep, s)
