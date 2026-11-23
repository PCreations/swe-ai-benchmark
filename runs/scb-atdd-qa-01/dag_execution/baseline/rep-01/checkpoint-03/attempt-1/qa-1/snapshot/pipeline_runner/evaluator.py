"""Interpreter for the expression language used in requires/success blocks."""
import os
import re

from .errors import InvalidPipe
from .values import check_value, to_str, value_type_name

BUILTINS = ("len", "contains", "equals", "exists", "fail", "fails")
STREAMS = ("stdout", "stderr", "exit_code")
DOLLAR_RE = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}")
MAX_ITERATIONS = 10_000_000


class BreakSignal(Exception):
    pass


class ContinueSignal(Exception):
    pass


class ReturnSignal(Exception):
    def __init__(self, value):
        super().__init__()
        self.value = value


class CachedTaskRef:
    """A task bound to an overridden cache configuration via CachedTask()."""

    def __init__(self, task, cfg):
        self.task = task
        self.cfg = cfg  # normalized cache cfg, or False when caching is off

    def __repr__(self):
        return "<CachedTask %s>" % self.task


class RequiresFailed(Exception):
    pass


class Context:
    def __init__(self, params, workspace, cwd, env, mode, result=None, runner=None,
                 job=None):
        self.params = params
        self.workspace = workspace
        self.cwd = cwd
        self.env = env
        self.mode = mode  # 'success' | 'requires' | 'const'
        self.result = result  # dict with stdout/stderr/exit_code
        self.runner = runner
        self.job = job
        self.vars = {}


def resolve_dollar(ctx, inner):
    if inner.startswith("params."):
        name = inner[len("params."):]
        if ctx.params is None or name not in ctx.params:
            raise InvalidPipe("undefined parameter %r" % name)
        return ctx.params[name]
    if inner == "workspace":
        if ctx.workspace is None:
            raise InvalidPipe("${workspace} is not available here")
        return ctx.workspace
    if inner == "output":
        if ctx.cwd is None:
            raise InvalidPipe("${output} is not available here")
        return ctx.cwd
    return ctx.env.get(inner, "")


def interpolate(ctx, s):
    if "${" not in s:
        return s.replace("\\$", "$")

    def repl(m):
        inner = m.group(1)
        if (inner.startswith("params.") or inner in ("workspace", "output")
                or inner in ctx.env):
            return to_str(resolve_dollar(ctx, inner))
        return m.group(0)

    parts = s.split("\\$")
    return "$".join(DOLLAR_RE.sub(repl, p) for p in parts)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


class Evaluator:
    def __init__(self, ctx):
        self.ctx = ctx

    # -- statements -----------------------------------------------------
    def run_block(self, stmts, top=True):
        for s in stmts:
            self.exec_stmt(s)

    def exec_stmt(self, s):
        k = s[0]
        ctx = self.ctx
        if k == "expr":
            e = s[1]
            if ctx.mode == "requires" and e[0] == "call":
                if e[1] in ("fail", "fails"):
                    if not self.call_fail_inner(e):
                        raise RequiresFailed()
                    return
                if e[1] not in BUILTINS:
                    if not self.call_task(e):
                        raise RequiresFailed()
                    return
            self.eval(e)
        elif k == "cached_decl":
            if ctx.mode != "requires" or ctx.runner is None:
                raise InvalidPipe("CachedTask() can only be used in requires")
            overrides = [(path, self.eval(v)) for path, v in s[3]]
            ctx.vars[s[2]] = ctx.runner.make_cached_ref(s[1], overrides, s[4])
        elif k == "decl":
            val = self.eval(s[3])
            ctx.vars[s[2]] = check_value(val, s[1], "variable %r" % s[2])
        elif k == "assign":
            self.assign(s[1], s[2], self.eval(s[3]))
        elif k == "incr":
            cur = self.eval(s[1])
            if not is_num(cur):
                raise InvalidPipe("cannot increment %s" % value_type_name(cur))
            self.store(s[1], cur + s[2])
        elif k == "if":
            for cond, body in s[1]:
                if self.truthy(self.eval(cond)):
                    self.run_block(body)
                    return
            if s[2] is not None:
                self.run_block(s[2])
        elif k == "while":
            n = 0
            while self.truthy(self.eval(s[1])):
                n += 1
                if n > MAX_ITERATIONS:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.run_block(s[2])
                except BreakSignal:
                    break
                except ContinueSignal:
                    continue
        elif k == "for":
            if s[1] is not None:
                self.exec_stmt(s[1])
            n = 0
            while s[2] is None or self.truthy(self.eval(s[2])):
                n += 1
                if n > MAX_ITERATIONS:
                    raise InvalidPipe("loop iteration limit exceeded")
                try:
                    self.run_block(s[4])
                except BreakSignal:
                    break
                except ContinueSignal:
                    pass
                if s[3] is not None:
                    self.exec_stmt(s[3])
        elif k == "break":
            raise BreakSignal()
        elif k == "continue":
            raise ContinueSignal()
        elif k == "return":
            raise ReturnSignal(None if s[1] is None else self.eval(s[1]))
        else:
            raise InvalidPipe("unknown statement %r" % k)

    def assign(self, target, op, val):
        if op != "=":
            cur = self.eval(target)
            val = self.binop(op[0], cur, val)
        if target[0] == "var" and target[1] in self.ctx.vars:
            old = self.ctx.vars[target[1]]
            if is_num(old) and is_num(val) and isinstance(old, float):
                val = float(val)
        self.store(target, val)

    def store(self, target, val):
        if target[0] == "var":
            self.ctx.vars[target[1]] = val
            return
        container = self.eval(target[1])
        idx = self.eval(target[2])
        if not isinstance(container, list):
            raise InvalidPipe("cannot index-assign into %s" % value_type_name(container))
        if not isinstance(idx, int) or isinstance(idx, bool):
            raise InvalidPipe("list index must be an int")
        try:
            container[idx] = val
        except IndexError:
            raise InvalidPipe("list index %d out of range" % idx)

    @staticmethod
    def truthy(v):
        if isinstance(v, list):
            raise InvalidPipe("list used as a condition")
        return bool(v)

    # -- expressions ----------------------------------------------------
    def eval(self, e):
        k = e[0]
        ctx = self.ctx
        if k in ("num", "bool"):
            return e[1]
        if k == "str":
            return interpolate(ctx, e[1])
        if k == "dict":
            return {key: self.eval(v) for key, v in e[1]}
        if k == "list":
            return [self.eval(x) for x in e[1]]
        if k == "dollar":
            return resolve_dollar(ctx, e[1])
        if k == "env":
            return ctx.env.get(e[1], "")
        if k == "var":
            name = e[1]
            if name in ctx.vars:
                return ctx.vars[name]
            if ctx.mode == "success" and ctx.result is not None and name in STREAMS:
                return ctx.result[name]
            if ctx.params is not None and name in ctx.params:
                return ctx.params[name]
            raise InvalidPipe("undefined variable %r" % name)
        if k == "index":
            container = self.eval(e[1])
            idx = self.eval(e[2])
            if not isinstance(container, (list, str)):
                raise InvalidPipe("cannot index %s" % value_type_name(container))
            if not isinstance(idx, int) or isinstance(idx, bool):
                raise InvalidPipe("index must be an int")
            try:
                return container[idx]
            except IndexError:
                raise InvalidPipe("index %d out of range" % idx)
        if k == "unary":
            v = self.eval(e[2])
            if e[1] == "!":
                return not self.truthy(v)
            if not is_num(v):
                raise InvalidPipe("bad operand for unary %s: %s" % (e[1], value_type_name(v)))
            return -v if e[1] == "-" else v
        if k == "bin":
            op = e[1]
            if op == "&&":
                return self.truthy(self.eval(e[2])) and self.truthy(self.eval(e[3]))
            if op == "||":
                return self.truthy(self.eval(e[2])) or self.truthy(self.eval(e[3]))
            return self.binop(op, self.eval(e[2]), self.eval(e[3]))
        if k == "call":
            return self.call(e)
        raise InvalidPipe("unknown expression %r" % k)

    def binop(self, op, a, b):
        if op == "%":
            if is_num(a) and is_num(b) and isinstance(a, int) and isinstance(b, int):
                if b == 0:
                    raise InvalidPipe("modulo by zero")
                return a % b
            return to_str(a) + to_str(b)
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op in ("<", ">", "<=", ">="):
            if not ((is_num(a) and is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
                raise InvalidPipe("cannot compare %s and %s"
                                  % (value_type_name(a), value_type_name(b)))
            return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
        if op == "+":
            if is_num(a) and is_num(b):
                return a + b
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            if isinstance(a, list) and isinstance(b, list):
                return a + b
        elif op in ("-", "*", "/"):
            if is_num(a) and is_num(b):
                if op == "-":
                    return a - b
                if op == "*":
                    return a * b
                if b == 0:
                    raise InvalidPipe("division by zero")
                if isinstance(a, int) and isinstance(b, int):
                    q = abs(a) // abs(b)
                    return q if (a >= 0) == (b >= 0) else -q
                return a / b
        raise InvalidPipe("unsupported operand types for %s: %s and %s"
                          % (op, value_type_name(a), value_type_name(b)))

    # -- calls ----------------------------------------------------------
    def stream_or_file(self, node):
        """Return (kind, value) where kind is 'stream'/'exit'/'file'."""
        ctx = self.ctx
        if (node[0] == "var" and node[1] in STREAMS and node[1] not in ctx.vars
                and ctx.result is not None):
            if node[1] == "exit_code":
                return "exit", ctx.result["exit_code"]
            return "stream", ctx.result[node[1]]
        path = self.eval(node)
        if not isinstance(path, str):
            raise InvalidPipe("expected a file path, got %s" % value_type_name(path))
        return "file", self.read_file(path)

    def abspath(self, path):
        base = self.ctx.cwd or self.ctx.workspace or os.getcwd()
        return os.path.normpath(os.path.join(base, path))

    def read_file(self, path):
        p = self.abspath(path)
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            return None

    def call(self, e):
        name, args, kwargs = e[1], e[2], e[3]
        ctx = self.ctx
        if name in ("fail", "fails"):
            if ctx.mode != "requires":
                raise InvalidPipe("%s() can only be used in requires" % name)
            return self.call_fail_inner(e)
        if name not in BUILTINS:
            if ctx.mode != "requires":
                raise InvalidPipe("task call %r not allowed here" % name)
            return self.call_task(e)
        if kwargs:
            raise InvalidPipe("%s() does not accept keyword arguments" % name)
        if name == "len":
            self.arity(name, args, 1)
            v = self.eval(args[0])
            if not isinstance(v, (list, str)):
                raise InvalidPipe("len() of %s" % value_type_name(v))
            return len(v)
        if name == "exists":
            self.arity(name, args, 1)
            p = self.eval(args[0])
            if not isinstance(p, str):
                raise InvalidPipe("exists() expects a string path")
            return os.path.exists(self.abspath(p))
        if name == "contains":
            self.arity(name, args, 2)
            kind, content = self.stream_or_file(args[0])
            pat = self.eval(args[1])
            if kind == "exit":
                content = str(content) if content is not None else ""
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
            self.arity(name, args, 2)
            kind, content = self.stream_or_file(args[0])
            val = self.eval(args[1])
            if kind == "exit":
                if content is None:
                    return False
                if is_num(val):
                    return content == val
                try:
                    return content == int(to_str(val).strip())
                except ValueError:
                    return False
            if content is None:
                return False
            return content == to_str(val)
        raise InvalidPipe("unknown function %r" % name)

    @staticmethod
    def arity(name, args, n):
        if len(args) != n:
            raise InvalidPipe("%s() takes %d argument(s), got %d" % (name, n, len(args)))

    def call_task(self, e):
        args = [self.eval(a) for a in e[2]]
        kwargs = [(k, self.eval(a)) for k, a in e[3]]
        ref = self.ctx.vars.get(e[1])
        if isinstance(ref, CachedTaskRef):
            return self.ctx.runner.run_task(ref.task, args, kwargs, self.ctx.job,
                                            cache_cfg=ref.cfg)
        return self.ctx.runner.run_task(e[1], args, kwargs, self.ctx.job)

    def call_fail_inner(self, e):
        """Run fail(<task>) and return True if the task failed."""
        if len(e[2]) != 1 or e[3] or e[2][0][0] != "call" or e[2][0][1] in BUILTINS:
            raise InvalidPipe("%s() expects a single task call" % e[1])
        return not self.call_task(e[2][0])


def eval_const(node, env):
    ctx = Context(None, None, None, env, "const")
    return Evaluator(ctx).eval(node)
