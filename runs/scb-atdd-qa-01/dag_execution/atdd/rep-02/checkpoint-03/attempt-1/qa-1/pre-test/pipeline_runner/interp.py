"""Evaluator for the expression language."""
import os
import re

from .errors import InvalidPipe
from .values import check_value, auto_cast, fmt, type_str


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class RequiresFailed(Exception):
    pass


MAX_LOOP = 1_000_000


class CachedTaskRef:
    """Value of a `<task> <var> = CachedTask(...)` declaration: the base task
    plus cache option overrides as a list of (path, value)."""
    def __init__(self, task, overrides):
        self.task = task
        self.overrides = overrides


class Context:
    """Evaluation context.

    params: dict of resolved params
    workspace: abs path
    output: abs output dir (or cwd)
    cwd: dir for relative file paths
    env: dict
    stdout/stderr/exit_code: run results (success only)
    call_task: callable(name, args, kwargs) -> bool (requires only)
    """

    def __init__(self, params, workspace, cwd, output, env, stdout="", stderr="",
                 exit_code=0, call_task=None, tasks=None):
        self.params = params
        self.workspace = workspace
        self.cwd = cwd
        self.output = output
        self.env = env
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.call_task = call_task
        self.tasks = tasks or {}
        self.vars = {}
        self.types = {}


def resolve_dvar(content, ctx):
    if content.startswith("params."):
        name = content[len("params."):]
        if name not in ctx.params:
            raise InvalidPipe(f"unknown parameter {name!r}")
        return ctx.params[name]
    if content == "workspace":
        return ctx.workspace
    if content == "output":
        return ctx.output
    if content in ctx.env:
        return auto_cast(ctx.env[content])
    raise InvalidPipe(f"undefined variable ${{{content}}}")


def interpolate(s, ctx):
    def rep(m):
        return fmt(resolve_dvar(m.group(1).strip(), ctx))

    s = re.sub(r"(?<!\\)\$\{([^}]*)\}", rep, s)
    return s.replace("\\$", "$")


def truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, list)):
        return len(v) > 0
    return bool(v)


def _source_text(src, ctx):
    """Return text of stdout/stderr marker or file contents (None if missing)."""
    if isinstance(src, tuple) and src[0] == "__special":
        if src[1] == "stdout":
            return ctx.stdout
        if src[1] == "stderr":
            return ctx.stderr
        if src[1] == "exit_code":
            return ctx.exit_code
    if isinstance(src, str):
        path = _path(src, ctx)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError:
            return None
    raise InvalidPipe(f"invalid source {src!r}")


def _path(p, ctx):
    if os.path.isabs(p):
        return p
    return os.path.join(ctx.cwd, p)


class Evaluator:
    def __init__(self, ctx, mode):
        self.ctx = ctx
        self.mode = mode  # "success" | "requires" | "const"

    # ---------------- statements
    def run_block(self, stmts):
        for s in stmts:
            self.exec(s)

    def run_function(self, stmts):
        try:
            self.run_block(stmts)
        except _Return as r:
            return r.value
        except (_Break, _Continue):
            raise InvalidPipe("break/continue outside loop")
        return None

    def exec(self, s):
        k = s[0]
        ctx = self.ctx
        if k == "nop":
            return
        if k == "decl":
            _, typ, name, expr = s
            if expr is None:
                val = {"int": 0, "float": 0.0, "string": "", "bool": False}.get(typ, []) \
                    if not isinstance(typ, tuple) else []
            else:
                val = self.eval(expr)
                if typ == "int" and isinstance(val, float):
                    val = int(val)
                val = check_value(val, typ, f"variable {name!r}")
            ctx.vars[name] = val
            ctx.types[name] = typ
            return
        if k == "cached_decl":
            _, tname, name, overrides = s
            if tname not in ctx.tasks:
                raise InvalidPipe(f"undefined task {tname!r} in CachedTask declaration")
            vals = [(path, self.eval_option(v)) for path, v in overrides]
            ctx.vars[name] = CachedTaskRef(tname, vals)
            ctx.types.pop(name, None)
            return
        if k == "assign":
            _, target, op, expr = s
            val = self.eval(expr)
            if op != "=":
                cur = self.eval(target)
                val = self.binop(op[0], cur, val)
            self.store(target, val)
            return
        if k == "incdec":
            _, target, op = s
            cur = self.eval(target)
            self.store(target, self.binop("+" if op == "++" else "-", cur, 1))
            return
        if k == "expr":
            e = s[1]
            if self.mode == "requires" and self.is_task_call(e):
                ok = self.eval(e)
                if not ok:
                    raise RequiresFailed()
            else:
                self.eval(e)
            return
        if k == "if":
            for cond, body in s[1]:
                if truthy(self.eval(cond)):
                    self.run_block(body)
                    return
            if s[2] is not None:
                self.run_block(s[2])
            return
        if k == "while":
            n = 0
            while truthy(self.eval(s[1])):
                n += 1
                if n > MAX_LOOP:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.run_block(s[2])
                except _Break:
                    break
                except _Continue:
                    continue
            return
        if k == "for":
            _, init, cond, step, body = s
            if init:
                self.exec(init)
            n = 0
            while cond is None or truthy(self.eval(cond)):
                n += 1
                if n > MAX_LOOP:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.run_block(body)
                except _Break:
                    break
                except _Continue:
                    pass
                if step:
                    self.exec(step)
            return
        if k == "break":
            raise _Break()
        if k == "continue":
            raise _Continue()
        if k == "return":
            raise _Return(None if s[1] is None else self.eval(s[1]))
        raise InvalidPipe(f"unknown statement {k}")

    def is_task_call(self, e):
        if e[0] != "call":
            return False
        if e[1] in ("fail", "fails"):
            return True
        return e[1] in self.ctx.tasks or self.cached_ref(e[1]) is not None

    def cached_ref(self, name):
        v = self.ctx.vars.get(name)
        return v if isinstance(v, CachedTaskRef) else None

    def eval_option(self, e):
        if e[0] == "dict":
            return {k: self.eval_option(v) for k, v in e[1]}
        return self.deref(self.eval(e))

    def store(self, target, val):
        ctx = self.ctx
        if target[0] == "var":
            name = target[1]
            if name in ctx.types:
                typ = ctx.types[name]
                if typ == "int" and isinstance(val, float):
                    val = int(val)
                val = check_value(val, typ, f"variable {name!r}")
            ctx.vars[name] = val
            return
        if target[0] == "index":
            container = self.eval(target[1])
            idx = self.eval(target[2])
            if not isinstance(container, list) or not isinstance(idx, int):
                raise InvalidPipe("invalid index assignment")
            try:
                container[idx] = val
            except IndexError:
                raise InvalidPipe("index out of range")
            return
        raise InvalidPipe("invalid assignment target")

    # ---------------- expressions
    def eval(self, e):
        k = e[0]
        ctx = self.ctx
        if k in ("num", "bool"):
            return e[1]
        if k == "str":
            return interpolate(e[1], ctx)
        if k == "list":
            return [self.eval(x) for x in e[1]]
        if k == "var":
            if e[1] in ctx.vars:
                return ctx.vars[e[1]]
            raise InvalidPipe(f"undefined variable {e[1]!r}")
        if k == "dvar":
            return resolve_dvar(e[1], ctx)
        if k == "env":
            if e[1] in ctx.env:
                return auto_cast(ctx.env[e[1]])
            raise InvalidPipe(f"undefined environment variable ${e[1]}")
        if k == "special":
            return ("__special", e[1])
        if k == "unary":
            v = self.eval(e[2])
            if e[1] == "!":
                return not truthy(v)
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                raise InvalidPipe("unary minus on non-number")
            return -v
        if k == "bin":
            op = e[1]
            if op == "&&":
                return truthy(self.eval(e[2])) and truthy(self.eval(e[3]))
            if op == "||":
                return truthy(self.eval(e[2])) or truthy(self.eval(e[3]))
            return self.binop(op, self.eval(e[2]), self.eval(e[3]))
        if k == "index":
            c = self.eval(e[1])
            i = self.eval(e[2])
            if not isinstance(i, int) or isinstance(i, bool):
                raise InvalidPipe("index must be int")
            if not isinstance(c, (list, str)):
                raise InvalidPipe("indexing non-list")
            try:
                return c[i]
            except IndexError:
                raise InvalidPipe("index out of range")
        if k == "call":
            return self.call(e)
        raise InvalidPipe(f"unknown expression {k}")

    def binop(self, op, a, b):
        a = self.deref(a)
        b = self.deref(b)
        if op == "%":
            isnum = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
            if not (isnum(a) and isnum(b)):
                return fmt(a) + fmt(b)
            if b == 0:
                raise InvalidPipe("modulo by zero")
            if isinstance(a, int) and isinstance(b, int):
                r = abs(a) % abs(b)
                return r if a >= 0 else -r
            import math
            return math.fmod(a, b)
        if op in ("==", "!="):
            eq = a == b and (isinstance(a, bool) == isinstance(b, bool))
            return eq if op == "==" else not eq
        if op in ("<", ">", "<=", ">="):
            try:
                return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
            except TypeError:
                raise InvalidPipe(f"cannot compare {a!r} and {b!r}")
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
        if op == "+" and isinstance(a, str) and isinstance(b, str):
            return a + b
        if op == "+" and isinstance(a, list) and isinstance(b, list):
            return a + b
        if not (num(a) and num(b)):
            raise InvalidPipe(f"invalid operands for {op}: {a!r}, {b!r}")
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            if b == 0:
                raise InvalidPipe("division by zero")
            if isinstance(a, int) and isinstance(b, int):
                q = abs(a) // abs(b)
                return q if (a >= 0) == (b >= 0) else -q
            return a / b
        raise InvalidPipe(f"unknown operator {op}")

    def deref(self, v):
        if isinstance(v, tuple) and v and v[0] == "__special":
            r = _source_text(v, self.ctx)
            return r
        return v

    def call(self, e):
        _, name, args, kwargs = e
        ctx = self.ctx
        if name in ("fail", "fails"):
            if self.mode != "requires":
                raise InvalidPipe(f"{name}() only allowed in requires")
            if len(args) != 1 or kwargs or not self.is_task_call(args[0]) \
                    or args[0][1] in ("fail", "fails"):
                raise InvalidPipe(f"{name}() expects a task invocation")
            return not self.eval(args[0])
        if name in ctx.tasks:
            if self.mode != "requires":
                raise InvalidPipe(f"task calls only allowed in requires")
            argv = [self.eval(a) for a in args]
            kw = {k: self.eval(v) for k, v in kwargs}
            return ctx.call_task(name, argv, kw)
        ref = self.cached_ref(name)
        if ref is not None:
            if self.mode != "requires":
                raise InvalidPipe(f"task calls only allowed in requires")
            argv = [self.eval(a) for a in args]
            kw = {k: self.eval(v) for k, v in kwargs}
            return ctx.call_task(ref.task, argv, kw, ref.overrides)
        vals = [self.eval(a) for a in args]
        if kwargs:
            raise InvalidPipe(f"{name}() takes no keyword arguments")
        if name == "len":
            self._arity(name, vals, 1)
            v = self.deref(vals[0])
            if not isinstance(v, (list, str)):
                raise InvalidPipe("len() expects a list or string")
            return len(v)
        if name == "exists":
            self._arity(name, vals, 1)
            if not isinstance(vals[0], str):
                raise InvalidPipe("exists() expects a path string")
            return os.path.exists(_path(vals[0], ctx))
        if name == "contains":
            self._arity(name, vals, 2)
            text = _source_text(vals[0], ctx)
            pat = self.deref(vals[1])
            if text is None:
                return False
            if isinstance(text, int):
                text = str(text)
            if isinstance(text, list):
                return pat in text
            pat = fmt(pat)
            if pat in text:
                return True
            try:
                return re.search(pat, text, re.MULTILINE) is not None
            except re.error:
                return False
        if name == "equals":
            self._arity(name, vals, 2)
            src = vals[0]
            other = self.deref(vals[1])
            if isinstance(src, tuple) and src[1] == "exit_code":
                if isinstance(other, str):
                    try:
                        other = int(other.strip())
                    except ValueError:
                        return False
                return ctx.exit_code == other
            text = _source_text(src, ctx)
            if text is None:
                return False
            if isinstance(other, str):
                return text == other
            return text.strip() == fmt(other)
        raise InvalidPipe(f"unknown function {name!r}")

    @staticmethod
    def _arity(name, vals, n):
        if len(vals) != n:
            raise InvalidPipe(f"{name}() expects {n} argument(s)")
