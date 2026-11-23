"""Job execution."""
import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import time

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
    def __init__(self, tasks, workspace, out_dir, env):
        self.tasks = tasks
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

    def run_task(self, name, args, kwargs, parent_id, parent_cwd):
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
                              call_task=lambda n, a, k: self.run_task(n, a, k, job_id, cwd))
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
        if ok_requires:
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
        else:
            passed = False

        duration = round(time.monotonic() - start, 4)
        rec = {
            "job_id": job_id, "task": name, "params": params,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "success": success, "output": out_str, "exit_code": exit_code,
            "parent": parent_id, "duration": duration,
        }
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
