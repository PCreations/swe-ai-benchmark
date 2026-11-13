"""Job execution."""
import json
import os
import signal
import subprocess
import sys
import time

from .errors import InvalidPipe
from .interp import (Ctx, exec_block, eval_expr, truthy, check_type, fmt_shell,
                     REF_RE, RequiresFailed, ReturnEx, BreakEx, ContinueEx)
from .pipefile import MISSING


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

    def call(self, name, args, kwargs, parent):
        task = self.tasks.get(name)
        if task is None:
            raise InvalidPipe(f"undefined task {name!r}")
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

        ok = True
        if task.requires is not None:
            ctx = Ctx("requires", params, self.workspace, out_abs, self.env,
                      runner=self, job_id=job_id, tasks=self.tasks)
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

        self.emit("TASK_RUNNING", job_id, task.name, params, parent)
        code = None
        stdout = stderr = ""
        timed_out = False
        if task.run is not None:
            script = substitute(task.run, params, self.workspace, out_abs, task.name)
            stdout, stderr, code, timed_out = self._run_shell(script, task.timeout)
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
        rec["duration"] = round(time.time() - start, 4)
        self.write_job(rec)
        self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, task.name,
                  params, parent, exit_code=code)
        return ok

    def _run_shell(self, script, timeout):
        proc = subprocess.Popen(
            ["/bin/sh", "-c", script], cwd=self.workspace, env=self.env,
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
