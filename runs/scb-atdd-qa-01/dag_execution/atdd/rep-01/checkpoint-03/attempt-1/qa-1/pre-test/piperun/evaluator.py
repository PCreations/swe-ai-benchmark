"""Interpreter for success / requires expressions."""
import os
import re

from .errors import InvalidPipe

BUILTINS = ("len", "contains", "equals", "exists", "fail", "fails")
REF_RE = re.compile(r"\$\{([^}]*)\}")


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value):
        self.value = value


class RequiresFailed(Exception):
    pass


class Stream:
    """Marker for stdout / stderr / exit code references."""

    def __init__(self, name):
        self.name = name


def to_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        raise InvalidPipe("lists cannot be converted to a string")
    if isinstance(v, Stream):
        raise InvalidPipe(f"{v.name} cannot be used as a value here")
    return str(v)


def truthy(v):
    if isinstance(v, (list, Stream)):
        raise InvalidPipe("invalid condition value")
    return bool(v)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class Context:
    """Information available to an expression evaluation."""

    def __init__(self, params, workspace, output_dir, cwd, env,
                 stdout=None, stderr=None, exit_code=None, call_task=None, make_variant=None):
        self.params = params
        self.workspace = workspace
        self.output_dir = output_dir
        self.cwd = cwd
        self.env = env
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.call_task = call_task
        self.make_variant = make_variant

    def lookup_env(self, name):
        if name in self.env:
            return self.env[name]
        if name in os.environ:
            return os.environ[name]
        raise InvalidPipe(f"undefined environment variable {name!r}")

    def resolve_ref(self, name):
        if name.startswith("params."):
            key = name[len("params."):]
            if key not in self.params:
                raise InvalidPipe(f"undefined parameter {key!r}")
            return self.params[key]
        if name == "workspace":
            return self.workspace
        if name == "output":
            return self.output_dir
        return self.lookup_env(name)

    def interpolate(self, s):
        return REF_RE.sub(lambda m: to_str(self.resolve_ref(m.group(1).strip())), s)


class Interpreter:
    def __init__(self, ctx, task_names=()):
        self.ctx = ctx
        self.task_names = set(task_names)
        self.vars = {}
        self.variants = {}  # variable name -> variant Task

    # ------------------------------------------------------------ statements
    def run_block(self, stmts, requires_mode=False):
        for s in stmts:
            self.exec_stmt(s, requires_mode)

    def run_function(self, stmts):
        try:
            self.run_block(stmts)
        except _Return as r:
            return r.value
        except (_Break, _Continue):
            raise InvalidPipe("break/continue outside of loop")
        return None

    def exec_stmt(self, s, rq):
        k = s[0]
        if k == "decl":
            _, typ, name, e = s
            v = self.eval(e)
            if typ[0] == "float" and is_num(v):
                v = float(v)
            self.vars[name] = v
        elif k == "cached_decl":
            _, base, var, overrides = s
            if base not in self.task_names:
                raise InvalidPipe(f"undefined task {base!r}")
            if self.ctx.make_variant is None:
                raise InvalidPipe("CachedTask is only allowed in requires")
            vals = [(path, self.eval_cache_value(v)) for path, v in overrides]
            self.variants[var] = self.ctx.make_variant(base, vals)
        elif k == "assign":
            _, name, op, e = s
            v = self.eval(e)
            if op != "=":
                if name not in self.vars:
                    raise InvalidPipe(f"undefined variable {name!r}")
                v = self.binop(op[0], self.vars[name], v)
            self.vars[name] = v
        elif k == "incr":
            _, name, d = s
            if name not in self.vars:
                raise InvalidPipe(f"undefined variable {name!r}")
            self.vars[name] = self.binop("+", self.vars[name], d)
        elif k == "if":
            for cond, block in s[1]:
                if truthy(self.eval(cond)):
                    self.run_block(block, rq)
                    return
            if s[2] is not None:
                self.run_block(s[2], rq)
        elif k == "while":
            while truthy(self.eval(s[1])):
                try:
                    self.run_block(s[2], rq)
                except _Break:
                    break
                except _Continue:
                    continue
        elif k == "for":
            _, init, cond, update, body = s
            if init is not None:
                self.exec_stmt(init, rq)
            while cond is None or truthy(self.eval(cond)):
                try:
                    self.run_block(body, rq)
                except _Break:
                    break
                except _Continue:
                    pass
                if update is not None:
                    self.exec_stmt(update, rq)
        elif k == "break":
            raise _Break()
        elif k == "continue":
            raise _Continue()
        elif k == "return":
            raise _Return(None if s[1] is None else self.eval(s[1]))
        elif k == "block":
            self.run_block(s[1], rq)
        elif k == "expr":
            e = s[1]
            v = self.eval(e)
            if rq and self.is_task_stmt(e) and v is False:
                raise RequiresFailed()
        else:
            raise InvalidPipe(f"unknown statement {k}")

    def eval_cache_value(self, v):
        if v[0] == "obj":
            return {k: self.eval_cache_value(x) for k, x in v[1]}
        return self.eval(v)

    def is_task_stmt(self, e):
        if e[0] == "call" and (e[1] in self.task_names or e[1] in self.variants
                               or e[1] in ("fail", "fails")):
            return True
        if e[0] == "unary" and e[1] == "!":
            return self.is_task_stmt(e[2])
        return False

    # ------------------------------------------------------------ expressions
    def eval(self, e):
        k = e[0]
        if k in ("num", "bool"):
            return e[1]
        if k == "str":
            return self.ctx.interpolate(e[1])
        if k == "list":
            return [self.eval(x) for x in e[1]]
        if k == "ref":
            return self.ctx.resolve_ref(e[1])
        if k == "env":
            return self.ctx.lookup_env(e[1])
        if k == "var":
            if e[1] in self.vars:
                return self.vars[e[1]]
            if e[1] in self.ctx.params:
                return self.ctx.params[e[1]]
            raise InvalidPipe(f"undefined variable {e[1]!r}")
        if k == "stream":
            return Stream(e[1])
        if k == "index":
            obj = self.eval(e[1])
            idx = self.eval(e[2])
            if not isinstance(obj, (list, str)) or not isinstance(idx, int) or isinstance(idx, bool):
                raise InvalidPipe("invalid indexing")
            try:
                return obj[idx]
            except IndexError:
                raise InvalidPipe("index out of range")
        if k == "unary":
            v = self.eval(e[2])
            if e[1] == "!":
                return not truthy(v)
            if not is_num(v):
                raise InvalidPipe("cannot negate non-number")
            return -v
        if k == "bin":
            op = e[1]
            if op == "&&":
                return truthy(self.eval(e[2])) and truthy(self.eval(e[3]))
            if op == "||":
                return truthy(self.eval(e[2])) or truthy(self.eval(e[3]))
            return self.binop(op, self.eval(e[2]), self.eval(e[3]))
        if k == "call":
            return self.call(e)
        raise InvalidPipe(f"unknown expression {k}")

    def binop(self, op, a, b):
        if op == "%":
            if is_num(a) and is_num(b):
                if b == 0:
                    raise InvalidPipe("modulo by zero")
                if isinstance(a, int) and isinstance(b, int):
                    r = abs(a) % abs(b)
                    return r if a >= 0 else -r
                import math
                return math.fmod(a, b)
            return to_str(a) + to_str(b)
        if op in ("==", "!="):
            if isinstance(a, Stream) or isinstance(b, Stream):
                raise InvalidPipe("invalid comparison")
            r = a == b
            return r if op == "==" else not r
        if op in ("<", "<=", ">", ">="):
            if not ((is_num(a) and is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
                raise InvalidPipe(f"cannot compare {a!r} and {b!r}")
            return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        if op == "+" and isinstance(a, str) and isinstance(b, str):
            return a + b
        if op == "+" and isinstance(a, list) and isinstance(b, list):
            return a + b
        if not (is_num(a) and is_num(b)):
            raise InvalidPipe(f"invalid operands for {op!r}")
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
        raise InvalidPipe(f"unknown operator {op!r}")

    # ------------------------------------------------------------ builtins
    def _path(self, p):
        if not isinstance(p, str):
            raise InvalidPipe("expected a file path")
        return os.path.join(self.ctx.cwd, p)

    def _content(self, v):
        if isinstance(v, Stream):
            if v.name == "stdout":
                return self.ctx.stdout if self.ctx.stdout is not None else ""
            if v.name == "stderr":
                return self.ctx.stderr if self.ctx.stderr is not None else ""
            return self.ctx.exit_code
        path = self._path(v)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None

    def call(self, e):
        _, name, args, kwargs = e
        if name in ("fail", "fails"):
            if (len(args) != 1 or kwargs or args[0][0] != "call"
                    or (args[0][1] not in self.task_names and args[0][1] not in self.variants)):
                raise InvalidPipe(f"{name}() expects a single task call")
            if self.ctx.call_task is None:
                raise InvalidPipe("task calls are only allowed in requires")
            return not self.call(args[0])
        if name in self.variants:
            if self.ctx.call_task is None:
                raise InvalidPipe("task calls are only allowed in requires")
            a = [self.eval(x) for x in args]
            kw = {k: self.eval(v) for k, v in kwargs.items()}
            return self.ctx.call_task(self.variants[name], a, kw)
        if name in self.task_names:
            if self.ctx.call_task is None:
                raise InvalidPipe("task calls are only allowed in requires")
            a = [self.eval(x) for x in args]
            kw = {k: self.eval(v) for k, v in kwargs.items()}
            return self.ctx.call_task(name, a, kw)
        if kwargs:
            raise InvalidPipe(f"{name}() takes no keyword arguments")
        vals = [self.eval(x) for x in args]
        if name == "len":
            if len(vals) != 1 or not isinstance(vals[0], (list, str)):
                raise InvalidPipe("len() expects a list or string")
            return len(vals[0])
        if name == "exists":
            if len(vals) != 1:
                raise InvalidPipe("exists() expects one argument")
            return os.path.exists(self._path(vals[0]))
        if name == "contains":
            if len(vals) != 2:
                raise InvalidPipe("contains() expects two arguments")
            src, pat = vals
            if isinstance(src, Stream) and src.name == "exit_code":
                raise InvalidPipe("contains() cannot be used on exit code")
            content = self._content(src)
            if content is None:
                return False
            pat = to_str(pat)
            if pat in content:
                return True
            try:
                return re.search(pat, content, re.MULTILINE) is not None
            except re.error:
                return False
        if name == "equals":
            if len(vals) != 2:
                raise InvalidPipe("equals() expects two arguments")
            src, val = vals
            content = self._content(src)
            if isinstance(src, Stream) and src.name == "exit_code":
                if isinstance(val, str):
                    try:
                        val = int(val)
                    except ValueError:
                        return False
                return content == val
            if content is None:
                return False
            return content == to_str(val)
        raise InvalidPipe(f"undefined task or function {name!r}")
