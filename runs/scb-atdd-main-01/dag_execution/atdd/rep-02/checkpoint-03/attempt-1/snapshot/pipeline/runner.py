"""Job execution."""
import json
import os
import shutil
import signal
import subprocess
import sys
import time

from .errors import InvalidPipe
from .interp import (Ctx, exec_block, eval_expr, truthy, check_type, fmt_shell,
                     REF_RE, RequiresFailed, ReturnEx, BreakEx, ContinueEx)
from .pipefile import MISSING
from .cache import CacheStore, compute_key, expand_inputs


def clean_text(s):
    return s.replace("\u2018", "'").replace("\u2019", "'")


def bind_params(task, args, kwargs):
    names = task.param_names()
    if len(args) > len(names):
        raise InvalidPipe(
            f"task {task.name!r} takes {len(names)} arguments but {len(args)} were given")
    vals = dict(zip(names, args))
    for k, v in kwargs:
        if k not in names:
            raise InvalidPipe(f"task {task.name!r} has no parameter {k!r}")
        if k in vals:
            raise InvalidPipe(f"parameter {k!r} of task {task.name!r} given twice")
        vals[k] = v
    out = {}
    for p in task.params:
        if p.name in vals:
            try:
                out[p.name] = check_type(vals[p.name], p.type)
            except InvalidPipe as e:
                raise InvalidPipe(f"task {task.name!r} parameter {p.name!r}: {e}")
        elif p.default is not MISSING:
            out[p.name] = p.default
        else:
            raise InvalidPipe(f"task {task.name!r} missing required argument {p.name!r}")
    return out


def within(path, root):
    path = os.path.realpath(path)
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def substitute(text, params, workspace, output_abs, task_name, keep_unknown=True):
    def repl(m):
        name = m.group(1)
        if name.startswith("params."):
            p = name[len("params."):]
            if p not in params:
                raise InvalidPipe(f"task {task_name!r} has no parameter {p!r}")
            return fmt_shell(params[p])
        if name == "workspace":
            return workspace
        if name == "output":
            return output_abs or workspace
        if keep_unknown:
            return m.group(0)
        raise InvalidPipe(f"cannot resolve {m.group(0)}")
    return REF_RE.sub(repl, text)


def resolve_output(task, params, workspace):
    if task.output is None:
        return None, None
    rel = substitute(task.output, params, workspace, None, task.name, keep_unknown=False)
    abs_path = os.path.normpath(os.path.join(workspace, rel))
    if not within(abs_path, workspace):
        raise InvalidPipe(f"output {rel!r} of task {task.name!r} escapes the workspace")
    return rel, abs_path


class Runner:
    def __init__(self, tasks, workspace, outdir, env):
        self.tasks = tasks
        self.workspace = workspace
        self.env = env
        self.next_id = 0
        self.stack = []
        self.jobs_path = os.path.join(outdir, "jobs.jsonl")
        self.jobs_file = open(self.jobs_path, "w", encoding="utf-8")
        self.stores = {}

    def cache_location(self, cfg):
        return os.path.normpath(os.path.join(self.workspace, cfg["location"]))

    def prepare_caches(self):
        all_tasks = list(self.tasks.values())
        for t in self.tasks.values():
            all_tasks.extend(t.variants.values())
        for t in all_tasks:
            if t.cache_cfg is not None:
                loc = self.cache_location(t.cache_cfg)
                if loc not in self.stores:
                    self.stores[loc] = CacheStore(loc)
                self.stores[loc].ensure()

    def cache_dirs(self):
        return list(self.stores)

    def store_for(self, cfg):
        loc = self.cache_location(cfg)
        if loc not in self.stores:
            self.stores[loc] = CacheStore(loc)
        return self.stores[loc]

    def close(self):
        self.jobs_file.close()

    def emit(self, event, job_id, task, params, parent, **extra):
        rec = {"event": event, "job_id": job_id, "task": task, "params": params,
               "parent": parent, "time": time.time()}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def write_job(self, rec):
        self.jobs_file.write(json.dumps(rec) + "\n")
        self.jobs_file.flush()

    def call(self, name, args, kwargs, parent, task=None):
        if task is None:
            task = self.tasks.get(name)
        if task is None:
            raise InvalidPipe(f"undefined task {name!r}")
        name = task.name
        if name in self.stack:
            raise InvalidPipe(f"recursive call to task {name!r}")
        params = bind_params(task, args, kwargs)
        self.next_id += 1
        job_id = self.next_id
        self.stack.append(name)
        try:
            return self._execute(task, params, job_id, parent)
        finally:
            self.stack.pop()

    def _execute(self, task, params, job_id, parent):
        start = time.time()
        self.emit("TASK_STARTED", job_id, task.name, params, parent)
        out_rel, out_abs = resolve_output(task, params, self.workspace)
        if out_abs:
            os.makedirs(out_abs, exist_ok=True)
        rec = {"job_id": job_id, "task": task.name, "params": params,
               "stdout": "", "stderr": "", "timed_out": False, "success": {},
               "output": out_rel, "exit_code": None, "parent": parent,
               "duration": 0.0}
        inputs = None
        if task.inputs is not None:
            inputs = [substitute(p, params, self.workspace, out_abs, task.name,
                                 keep_unknown=False) for p in task.inputs]
        rec["inputs"] = (None if inputs is None else
                         [os.path.normpath(os.path.join(self.workspace, p))
                          for p in inputs])
        cfg = task.cache_cfg
        rec["cache"] = dict(cfg) if cfg is not None else None

        ok = True
        if task.requires is not None:
            ctx = Ctx("requires", params, self.workspace, out_abs, self.env,
                      runner=self, job_id=job_id, tasks=self.tasks)
            ctx.variants = task.variants
            try:
                exec_block(task.requires, ctx)
            except RequiresFailed:
                ok = False
            except ReturnEx as r:
                if r.value is not None and not truthy(r.value):
                    ok = False
            except (BreakEx, ContinueEx):
                pass
        if not ok:
            rec["duration"] = round(time.time() - start, 4)
            self.write_job(rec)
            self.emit("TASK_FAILED", job_id, task.name, params, parent,
                      reason="requires failed")
            return False

        store = key = None
        if cfg is not None:
            store = self.store_for(cfg)
            key = compute_key(task, cfg, params, inputs or [], self.workspace,
                              self.cache_dirs())
            rec["cache_hit"] = False
            rec["cache_key"] = key
            self.emit("CACHE_CHECK", job_id, task.name, params, parent,
                      cache_key=key, strategy=cfg["strategy"])
            meta = store.lookup(key, cfg)
            if meta is not None:
                store.restore(key, meta, out_abs)
                self.emit("CACHE_HIT", job_id, task.name, params, parent, cache_key=key)
                rec.update(stdout=meta.get("stdout", ""), stderr=meta.get("stderr", ""),
                           exit_code=meta.get("exit_code"),
                           timed_out=meta.get("timed_out", False),
                           success=meta.get("success", {}), cache_hit=True)
                ok = (rec["exit_code"] is None or rec["exit_code"] == 0) and all(
                    rec["success"].values())
                rec["duration"] = round(time.time() - start, 4)
                self.write_job(rec)
                self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task.name,
                          params, parent, exit_code=rec["exit_code"], cached=True)
                return ok
            self.emit("CACHE_MISS", job_id, task.name, params, parent, cache_key=key)

        self.emit("TASK_RUNNING", job_id, task.name, params, parent)
        code = None
        stdout = stderr = ""
        timed_out = False
        if task.run is not None:
            if out_abs and inputs:
                self._stage_inputs(inputs, out_abs)
            script = substitute(task.run, params, self.workspace, out_abs, task.name)
            stdout, stderr, code, timed_out = self._run_shell(
                script, task.timeout, out_abs or self.workspace)
        rec.update(stdout=stdout, stderr=stderr, exit_code=code, timed_out=timed_out)

        success = {}
        for name, kind, node in task.success:
            ctx = Ctx("success", params, self.workspace, out_abs, self.env,
                      stdout=stdout, stderr=stderr, exit_code=code, tasks=self.tasks)
            if kind == "expr":
                val = eval_expr(node, ctx)
            else:
                try:
                    exec_block(node, ctx)
                    val = False
                except ReturnEx as r:
                    val = r.value
                except (BreakEx, ContinueEx):
                    val = False
            success[name] = truthy(val)
        rec["success"] = success
        ok = (code is None or code == 0) and all(success.values())
        if store is not None and not timed_out:
            store.store(key, {"stdout": stdout, "stderr": stderr, "exit_code": code,
                              "timed_out": timed_out, "success": success},
                        out_abs, self.cache_dirs())
        rec["duration"] = round(time.time() - start, 4)
        self.write_job(rec)
        self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task.name,
                  params, parent, exit_code=code)
        return ok

    def _stage_inputs(self, inputs, out_abs):
        """Make workspace-relative input files available in the task's output dir."""
        for f in expand_inputs(inputs, self.workspace, self.cache_dirs()):
            if not within(f, self.workspace) or within(f, out_abs):
                continue
            dst = os.path.join(out_abs, os.path.relpath(f, self.workspace))
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(f, dst)
            except OSError:
                pass

    def _run_shell(self, script, timeout, cwd):
        proc = subprocess.Popen(
            ["/bin/sh", "-c", script], cwd=cwd, env=self.env,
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
        out = clean_text(out.decode("utf-8", errors="replace"))
        err = clean_text(err.decode("utf-8", errors="replace"))
        return out, err, code, timed_out
