"""Expression interpreter and task runner."""
import json
import os
import re
import signal
import subprocess
import sys
import time

from .cache import CacheStore, compute_key, merge_cache_override, normalize_task_cache
from .errors import InvalidPipe, CacheError
from .expr import coerce, fmt, type_name
from .pipefile import MISSING

BUILTINS = ("len", "contains", "equals", "exists", "fail", "fails")
FAIL_FUNCS = ("fail", "fails")
MAX_LOOP = 10_000_000


class Stream:
    def __init__(self, name, text):
        self.name, self.text = name, text


class BreakEx(Exception):
    pass


class ContinueEx(Exception):
    pass


class ReturnEx(Exception):
    def __init__(self, value):
        self.value = value


class RequiresFailed(Exception):
    pass


def clean_text(s):
    return s.replace("‘", "'").replace("’", "'")


def truthy(v):
    if isinstance(v, Stream):
        return bool(v.text)
    return bool(v)


def plain(v):
    return v.text if isinstance(v, Stream) else v


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class TaskAlias:
    """A task bound to an overridden cache configuration (CachedTask)."""

    def __init__(self, task_name, cache):
        self.task_name = task_name
        self.cache = cache


class Context:
    """Evaluation context for a requires/success expression."""

    def __init__(self, runner, task, params, cwd, outdir, job_id, mode,
                 stdout=None, stderr=None, exit_code=None):
        self.runner = runner
        self.task = task
        self.params = params
        self.cwd = cwd
        self.outdir = outdir
        self.job_id = job_id
        self.mode = mode
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.vars = {}
        self.types = {}


class Interp:
    def __init__(self, ctx):
        self.c = ctx

    # -- statements ---------------------------------------------------------
    def exec_block(self, stmts):
        for s in stmts:
            self.exec_stmt(s)

    def exec_stmt(self, s):
        k = s[0]
        if k == "expr":
            e = s[1]
            if self.c.mode == "requires" and e[0] == "call" and (
                    e[1] in FAIL_FUNCS or self.is_task_call(e[1])):
                if not self.eval(e):
                    raise RequiresFailed()
            else:
                self.eval(e)
        elif k == "cached_decl":
            self.exec_cached_decl(s)
        elif k == "decl":
            _, typ, name, e = s
            if e is None:
                v = {"int": 0, "float": 0.0, "bool": False, "string": ""}.get(typ, [])
            else:
                v = plain(self.eval(e))
            self.c.vars[name] = coerce(v, typ, what="variable %r" % name)
            self.c.types[name] = typ
        elif k == "assign":
            _, name, op, e = s
            if name not in self.c.vars and op != "=":
                raise InvalidPipe("undefined variable %r" % name)
            v = plain(self.eval(e))
            if op != "=":
                v = self.binop(op[0], self.c.vars[name], v)
            self.set_var(name, v)
        elif k == "incr":
            _, name, d = s
            if name not in self.c.vars:
                raise InvalidPipe("undefined variable %r" % name)
            self.set_var(name, self.binop("+", self.c.vars[name], d))
        elif k == "block":
            self.exec_block(s[1])
        elif k == "if":
            for cond, body in s[1]:
                if truthy(self.eval(cond)):
                    self.exec_block(body)
                    return
            if s[2] is not None:
                self.exec_block(s[2])
        elif k == "while":
            n = 0
            while truthy(self.eval(s[1])):
                n += 1
                if n > MAX_LOOP:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.exec_block(s[2])
                except BreakEx:
                    break
                except ContinueEx:
                    continue
        elif k == "for":
            _, init, cond, step, body = s
            if init is not None:
                self.exec_stmt(init)
            n = 0
            while cond is None or truthy(self.eval(cond)):
                n += 1
                if n > MAX_LOOP:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.exec_block(body)
                except BreakEx:
                    break
                except ContinueEx:
                    pass
                if step is not None:
                    self.exec_stmt(step)
        elif k == "break":
            raise BreakEx()
        elif k == "continue":
            raise ContinueEx()
        elif k == "return":
            raise ReturnEx(None if s[1] is None else self.eval(s[1]))
        else:
            raise InvalidPipe("unknown statement %r" % k)

    def is_task_call(self, name):
        if isinstance(self.c.vars.get(name), TaskAlias):
            return True
        return name in self.c.runner.tasks and name not in self.c.vars

    def eval_cache_value(self, e):
        if e[0] == "dict":
            return {k: self.eval_cache_value(v) for k, v in e[1]}
        v = plain(self.eval(e))
        if isinstance(v, TaskAlias):
            raise CacheError("invalid cache parameter value")
        return v

    def exec_cached_decl(self, s):
        _, tname, var, kwargs = s
        if self.c.mode != "requires":
            raise InvalidPipe("CachedTask is only allowed in requires")
        runner = self.c.runner
        task = runner.tasks.get(tname)
        if task is None:
            raise InvalidPipe("undefined task %r" % tname)
        vals = [(k, self.eval_cache_value(v)) for k, v in kwargs]
        self.c.vars[var] = TaskAlias(tname, runner.alias_cache(task, var, vals))
        self.c.types.pop(var, None)

    def set_var(self, name, v):
        typ = self.c.types.get(name)
        if typ:
            if typ == "int" and isinstance(v, float) and v.is_integer():
                v = int(v)
            v = coerce(v, typ, what="variable %r" % name)
        self.c.vars[name] = v

    # -- expressions --------------------------------------------------------
    def eval(self, e):
        k = e[0]
        if k == "lit":
            return e[1]
        if k == "list":
            return [plain(self.eval(x)) for x in e[1]]
        if k == "var":
            name = e[1]
            if name in self.c.vars:
                v = self.c.vars[name]
                if isinstance(v, TaskAlias):
                    raise InvalidPipe("cached task %r must be called" % name)
                return v
            if name == "stdout" or name == "stderr":
                if self.c.mode != "success":
                    raise InvalidPipe("%s is only available in success criteria" % name)
                return Stream(name, getattr(self.c, name) or "")
            if name in ("exit_code", "exitcode"):
                if self.c.mode != "success":
                    raise InvalidPipe("exit code is only available in success criteria")
                return self.c.exit_code
            raise InvalidPipe("undefined variable %r" % name)
        if k == "ref":
            return self.c.runner.resolve_ref(e[1], self.c.params, self.c.outdir)
        if k == "env":
            return self.c.runner.env.get(e[1], "")
        if k == "un":
            v = plain(self.eval(e[2]))
            if e[1] == "!":
                return not truthy(v)
            if not is_num(v):
                raise InvalidPipe("unary %s on %s" % (e[1], type_name(v)))
            return -v if e[1] == "-" else v
        if k == "bin":
            op = e[1]
            if op == "&&":
                return truthy(self.eval(e[2])) and truthy(self.eval(e[3]))
            if op == "||":
                return truthy(self.eval(e[2])) or truthy(self.eval(e[3]))
            return self.binop(op, plain(self.eval(e[2])), plain(self.eval(e[3])))
        if k == "idx":
            a = plain(self.eval(e[1]))
            i = plain(self.eval(e[2]))
            if not isinstance(a, (list, str)):
                raise InvalidPipe("cannot index %s" % type_name(a))
            if not isinstance(i, int) or isinstance(i, bool):
                raise InvalidPipe("index must be int")
            if i < -len(a) or i >= len(a):
                raise InvalidPipe("index %d out of range" % i)
            return a[i]
        if k == "call":
            return self.call(e)
        raise InvalidPipe("bad expression")

    def binop(self, op, a, b):
        if op == "%":
            return fmt(a) + fmt(b)
        if op in ("==", "!="):
            if isinstance(a, bool) != isinstance(b, bool):
                eq = False
            else:
                eq = a == b
            return eq if op == "==" else not eq
        if op in ("<", ">", "<=", ">="):
            if not ((is_num(a) and is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
                raise InvalidPipe("cannot compare %s and %s" % (type_name(a), type_name(b)))
            return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
        if op == "+" and isinstance(a, str) and isinstance(b, str):
            return a + b
        if op == "+" and isinstance(a, list) and isinstance(b, list):
            return a + b
        if not (is_num(a) and is_num(b)):
            raise InvalidPipe("invalid operands for %s: %s and %s" % (op, type_name(a), type_name(b)))
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise InvalidPipe("division by zero")
            if isinstance(a, int) and isinstance(b, int) and a % b == 0:
                return a // b
            return a / b
        raise InvalidPipe("unknown operator %s" % op)

    def path(self, p):
        p = plain(p)
        if not isinstance(p, str):
            raise InvalidPipe("expected a path string, got %s" % type_name(p))
        return p if os.path.isabs(p) else os.path.join(self.c.cwd, p)

    def read_source(self, src):
        if isinstance(src, Stream):
            return src.text
        try:
            with open(self.path(src), "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None

    def call(self, e):
        _, name, args, kwargs = e
        runner = self.c.runner
        if self.is_task_call(name):
            if self.c.mode != "requires":
                raise InvalidPipe("task calls are only allowed in requires")
            pos = [plain(self.eval(a)) for a in args]
            kw = [(n, plain(self.eval(a))) for n, a in kwargs]
            alias = self.c.vars.get(name)
            if isinstance(alias, TaskAlias):
                return runner.run_task(alias.task_name, pos, kw, self.c.job_id, self.c.cwd,
                                       cache_override=alias)
            return runner.run_task(name, pos, kw, self.c.job_id, self.c.cwd)
        if name in FAIL_FUNCS:
            if self.c.mode != "requires":
                raise InvalidPipe("%s() is only allowed in requires" % name)
            if len(args) != 1 or kwargs or args[0][0] != "call" or not self.is_task_call(args[0][1]):
                raise InvalidPipe("%s() expects a single task call" % name)
            return not self.eval(args[0])
        if kwargs:
            raise InvalidPipe("%s() does not accept keyword arguments" % name)
        vals = [self.eval(a) for a in args]
        if name == "len":
            if len(vals) != 1:
                raise InvalidPipe("len() expects 1 argument")
            v = plain(vals[0])
            if not isinstance(v, (list, str)):
                raise InvalidPipe("len() of %s" % type_name(v))
            return len(v)
        if name == "exists":
            if len(vals) != 1:
                raise InvalidPipe("exists() expects 1 argument")
            return os.path.exists(self.path(vals[0]))
        if name == "contains":
            if len(vals) != 2:
                raise InvalidPipe("contains() expects 2 arguments")
            text = self.read_source(vals[0])
            pat = plain(vals[1])
            if not isinstance(pat, str):
                pat = fmt(pat)
            if text is None:
                return False
            if pat in text:
                return True
            try:
                return re.search(pat, text, re.MULTILINE) is not None
            except re.error:
                return False
        if name == "equals":
            if len(vals) != 2:
                raise InvalidPipe("equals() expects 2 arguments")
            src, val = vals[0], plain(vals[1])
            if isinstance(src, Stream):
                return src.text == (val if isinstance(val, str) else fmt(val))
            if isinstance(src, str):
                text = self.read_source(src)
                if text is None:
                    return False
                return text == (val if isinstance(val, str) else fmt(val))
            return self.binop("==", src, val)
        raise InvalidPipe("undefined function or task %r" % name)


_REF = re.compile(r"\$\{\s*([^}]*?)\s*\}")
_ENVREF = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)")


class Runner:
    def __init__(self, tasks, workspace, out_dir, env, jobs_file,
                 cache_enabled=True, force_refresh=(), global_location=None):
        self.global_location = global_location
        self.cache_enabled = cache_enabled
        self.force_refresh = set(force_refresh)
        self.tasks = tasks
        self.workspace = workspace
        self.out_dir = out_dir
        self.env = env
        self.jobs_file = jobs_file
        self.job_counter = 0
        self.stack = []

    # -- helpers ------------------------------------------------------------
    def emit(self, event, job_id, task, parent, **extra):
        rec = {"event": event, "job_id": job_id, "task": task, "parent": parent}
        rec.update(extra)
        sys.stdout.write(json.dumps(rec) + "\n")
        sys.stdout.flush()

    def write_job(self, rec):
        with open(self.jobs_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")

    def resolve_ref(self, name, params, outdir):
        if name.startswith("params."):
            pname = name[7:].strip()
            if pname not in params:
                raise InvalidPipe("unknown parameter %r" % pname)
            return params[pname]
        if name == "workspace":
            return self.workspace
        if name == "output":
            return outdir
        return self.env.get(name, "")

    def substitute(self, text, params, outdir, envvars):
        def rep(m):
            name = m.group(1)
            if name.startswith("params.") or name in ("workspace", "output"):
                return fmt(self.resolve_ref(name, params, outdir), for_shell=True)
            if envvars:
                return self.env.get(name, "")
            return m.group(0)
        text = _REF.sub(rep, text)
        if envvars:
            text = _ENVREF.sub(lambda m: self.env.get(m.group(1), ""), text)
        return text

    def bind(self, task, args, kwargs):
        params = {}
        if len(args) > len(task.params):
            raise InvalidPipe("task %r takes %d arguments, %d given" % (task.name, len(task.params), len(args)))
        for p, v in zip(task.params, args):
            params[p.name] = coerce(v, p.type, what="%s.%s" % (task.name, p.name))
        for n, v in kwargs:
            p = task.param(n)
            if p is None:
                raise InvalidPipe("task %r has no parameter %r" % (task.name, n))
            if n in params:
                raise InvalidPipe("parameter %r of task %r given twice" % (n, task.name))
            params[n] = coerce(v, p.type, what="%s.%s" % (task.name, n))
        out = {}
        for p in task.params:
            if p.name in params:
                out[p.name] = params[p.name]
            elif p.default is not MISSING:
                out[p.name] = p.default
            else:
                raise InvalidPipe("missing argument %r for task %r" % (p.name, task.name))
        return out

    def inside_workspace(self, path):
        ws = os.path.realpath(self.workspace)
        rp = os.path.realpath(path)
        return rp == ws or rp.startswith(ws.rstrip(os.sep) + os.sep)

    def alias_cache(self, task, var, overrides):
        where = "cached task %r (%s)" % (var, task.name)
        raw = merge_cache_override(task.cache_raw, overrides, where)
        cfg = normalize_task_cache(task, self.global_location, raw=raw, where=where)
        if cfg is None:
            cfg = task.cache
        return cfg

    def cache_cfg(self, task, override=None):
        cfg = task.cache if override is None else override.cache
        if (not self.cache_enabled or cfg is None or not cfg["enabled"]
                or task.name in self.force_refresh):
            return None
        return cfg

    def cache_root(self, cfg):
        loc = os.path.expanduser(cfg["location"])
        if not os.path.isabs(loc):
            loc = os.path.join(self.workspace, loc)
        return os.path.normpath(loc)

    def resolve_inputs(self, task, params, cwd):
        if task.inputs is None:
            return None
        out = []
        for pat in task.inputs:
            p = self.substitute(pat, params, cwd, envvars=True)
            if not os.path.isabs(p):
                p = os.path.join(cwd, p)
            out.append(os.path.normpath(p))
        return out

    # -- execution ----------------------------------------------------------
    def run_task(self, name, args, kwargs, parent, parent_cwd, cache_override=None):
        task = self.tasks.get(name)
        if task is None:
            raise InvalidPipe("undefined task %r" % name)
        if name in self.stack:
            raise InvalidPipe("recursive call to task %r" % name)
        params = self.bind(task, args, kwargs)

        self.job_counter += 1
        job_id = self.job_counter
        start = time.time()
        self.emit("TASK_STARTED", job_id, name, parent, params=params)

        out_rel = None
        cwd = parent_cwd
        if task.output is not None:
            out_rel = self.substitute(task.output, params, None, envvars=True)
            if "${workspace}" in task.output.replace(" ", "") or os.path.isabs(out_rel):
                path = out_rel
            else:
                path = os.path.join(parent_cwd, out_rel)
            path = os.path.normpath(path)
            if not self.inside_workspace(path):
                raise InvalidPipe("output path %r escapes the workspace" % out_rel)
            os.makedirs(path, exist_ok=True)
            cwd = path

        self.stack.append(name)
        ok = True
        try:
            if task.requires:
                ctx = Context(self, task, params, cwd, cwd, job_id, "requires")
                try:
                    Interp(ctx).exec_block(task.requires)
                except RequiresFailed:
                    ok = False
                except ReturnEx as r:
                    if r.value is not None and not truthy(plain(r.value)):
                        ok = False
                except (BreakEx, ContinueEx):
                    raise InvalidPipe("break/continue outside of a loop in %r" % name)
        finally:
            self.stack.pop()

        stdout = stderr = ""
        exit_code = None
        timed_out = False
        success = {}
        inputs = self.resolve_inputs(task, params, cwd)
        ccfg = self.cache_cfg(task, cache_override)
        cache_hit = False
        cache_key = None
        if ok and ccfg is not None:
            cache_key = compute_key(task, params, ccfg, inputs)
            store = CacheStore(self.cache_root(ccfg))
            self.emit("CACHE_CHECK", job_id, name, parent, cache_key=cache_key,
                      strategy=ccfg["strategy"])
            meta = store.lookup(cache_key, ccfg)
            if meta is not None:
                cache_hit = True
                self.emit("CACHE_HIT", job_id, name, parent, cache_key=cache_key)
                store.restore(cache_key, cwd if task.output is not None else None)
                stdout = meta.get("stdout", "")
                stderr = meta.get("stderr", "")
                exit_code = meta.get("exit_code")
                timed_out = meta.get("timed_out", False)
                success = meta.get("success", {})
                ok = meta.get("ok", True)
            else:
                self.emit("CACHE_MISS", job_id, name, parent, cache_key=cache_key)
        if ok and not cache_hit:
            self.emit("TASK_RUNNING", job_id, name, parent)
            if task.run is not None:
                cmd = self.substitute(task.run, params, cwd, envvars=False)
                stdout, stderr, exit_code, timed_out = self.execute(cmd, cwd, task.timeout)
            else:
                exit_code = 0
            ctx = Context(self, task, params, cwd, cwd, job_id, "success",
                          stdout=stdout, stderr=stderr, exit_code=exit_code)
            for cname, kind, ast in task.success:
                success[cname] = self.eval_criterion(ctx, kind, ast)
            if task.success:
                ok = all(success.values())
            else:
                ok = exit_code == 0
            if timed_out:
                ok = False
            if ok and ccfg is not None:
                store.store(cache_key, {
                    "task": name, "params": params, "stdout": stdout,
                    "stderr": stderr, "exit_code": exit_code,
                    "timed_out": timed_out, "success": success, "ok": ok,
                }, cwd if task.output is not None else None,
                    skip=(self.cache_root(ccfg), self.jobs_file))

        duration = round(time.time() - start, 4)
        rec = {
            "job_id": job_id, "task": name, "params": params,
            "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "success": success, "output": out_rel, "exit_code": exit_code,
            "parent": parent, "duration": duration,
            "inputs": inputs, "cache": ccfg,
        }
        if ccfg is not None:
            rec["cache_hit"] = cache_hit
            rec["cache_key"] = cache_key
        self.write_job(rec)
        self.emit("TASK_COMPLETED" if ok else "TASK_FAILED", job_id, name, parent,
                  exit_code=exit_code, duration=duration)
        return ok

    def eval_criterion(self, ctx, kind, ast):
        ctx.vars = {}
        ctx.types = {}
        it = Interp(ctx)
        try:
            if kind == "expr":
                return truthy(plain(it.eval(ast)))
            it.exec_block(ast)
            return False
        except ReturnEx as r:
            return truthy(plain(r.value))
        except (BreakEx, ContinueEx):
            raise InvalidPipe("break/continue outside of a loop")

    def execute(self, cmd, cwd, timeout):
        env = dict(self.env)
        try:
            proc = subprocess.Popen(cmd, shell=True, cwd=cwd, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError as ex:
            return "", str(ex), 127, False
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
            code = 124
        dec = lambda b: clean_text(b.decode("utf-8", errors="replace"))
        return dec(out), dec(err), code, timed_out
