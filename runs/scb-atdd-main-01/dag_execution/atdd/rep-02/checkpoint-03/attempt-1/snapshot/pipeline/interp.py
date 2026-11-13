"""Interpreter for the expression language and value helpers."""
import os
import re

from .errors import InvalidPipe

BUILTINS = ("len", "contains", "equals", "exists")
REQUIRES_BUILTINS = ("fail", "fails")
REF_RE = re.compile(r"\$\{\s*([^}]*?)\s*\}")


class Stream:
    """Reference to the stdout/stderr of the current task."""

    def __init__(self, name, text):
        self.name = name
        self.text = text


class BreakEx(Exception):
    pass


class ContinueEx(Exception):
    pass


class ReturnEx(Exception):
    def __init__(self, value):
        super().__init__()
        self.value = value


class RequiresFailed(Exception):
    pass


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def fmt(v):
    """Convert a value to its string form for interpolation/concat."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        raise InvalidPipe("lists cannot be converted to a string")
    if isinstance(v, Stream):
        return v.text
    if v is None:
        return ""
    return str(v)


def fmt_shell(v):
    if isinstance(v, list):
        return " ".join(fmt_shell(x) for x in v)
    return fmt(v)


def type_name(t):
    if t[0] == "list":
        return f"list[{type_name(t[1])}]"
    return t[0]


def check_type(value, typ):
    """Validate value against a declared type; return coerced value."""
    k = typ[0]
    if k == "int":
        if is_number(value) and isinstance(value, int):
            return value
    elif k == "float":
        if is_number(value):
            return float(value)
    elif k == "bool":
        if isinstance(value, bool):
            return value
    elif k == "string":
        if isinstance(value, str):
            return value
    elif k == "list":
        if isinstance(value, list):
            return [check_type(x, typ[1]) for x in value]
    raise InvalidPipe(f"type mismatch: expected {type_name(typ)}, got {value!r}")


def cast_str(s, typ):
    """Dynamic cast of an environment variable string to a type."""
    k = typ[0]
    s2 = s.strip()
    try:
        if k == "string":
            return s
        if k == "int":
            try:
                return int(s2)
            except ValueError:
                f = float(s2)
                if f.is_integer():
                    return int(f)
                raise
        if k == "float":
            return float(s2)
        if k == "bool":
            low = s2.lower()
            if low in ("true", "1", "yes", "on"):
                return True
            if low in ("false", "0", "no", "off", ""):
                return False
            f = float(s2)
            return f != 0
    except ValueError:
        pass
    raise InvalidPipe(f"cannot convert {s!r} to {type_name(typ)}")


def truthy(v):
    if isinstance(v, Stream):
        return bool(v.text)
    return bool(v)


class Ctx:
    def __init__(self, mode, params, workspace, output_abs, env, runner=None,
                 job_id=None, stdout="", stderr="", exit_code=None, tasks=None):
        self.mode = mode  # 'requires' | 'success' | 'static'
        self.params = params
        self.workspace = workspace
        self.output_abs = output_abs
        self.env = env
        self.runner = runner
        self.job_id = job_id
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.tasks = tasks or {}
        self.variants = {}
        self.vars = {}

    def resolve_ref(self, name):
        if name.startswith("params."):
            p = name[len("params."):]
            if self.params is None or p not in self.params:
                raise InvalidPipe(f"unknown parameter {p!r}")
            return self.params[p]
        if name == "workspace":
            return self.workspace
        if name == "output":
            return self.output_abs or self.workspace
        if name in self.env:
            return self.env[name]
        raise InvalidPipe(f"cannot resolve ${{{name}}}")

    def interpolate(self, s):
        if "${" not in s:
            return s
        return REF_RE.sub(lambda m: fmt(self.resolve_ref(m.group(1))), s)


def coerce_pair(a, b):
    if isinstance(a, Stream):
        a = a.text
    if isinstance(b, Stream):
        b = b.text
    if is_number(a) and isinstance(b, str):
        b = _to_num(b, b)
    elif is_number(b) and isinstance(a, str):
        a = _to_num(a, a)
    return a, b


def _to_num(s, fallback):
    try:
        return int(s.strip())
    except ValueError:
        try:
            return float(s.strip())
        except ValueError:
            return fallback


def binop(op, a, b):
    if op == "%":
        if isinstance(a, (str, Stream)) or isinstance(b, (str, Stream)) \
                or isinstance(a, bool) or isinstance(b, bool):
            return fmt(a) + fmt(b)
        if is_number(a) and is_number(b):
            if b == 0:
                raise InvalidPipe("modulo by zero")
            return a % b
        raise InvalidPipe(f"cannot apply % to {a!r} and {b!r}")
    a, b = coerce_pair(a, b)
    try:
        if op == "+":
            if isinstance(a, list) and isinstance(b, list):
                return a + b
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            if is_number(a) and is_number(b):
                return a + b
        elif op == "-":
            if is_number(a) and is_number(b):
                return a - b
        elif op == "*":
            if is_number(a) and is_number(b):
                return a * b
        elif op == "/":
            if is_number(a) and is_number(b):
                if b == 0:
                    raise InvalidPipe("division by zero")
                if isinstance(a, int) and isinstance(b, int):
                    q = abs(a) // abs(b)
                    return q if (a >= 0) == (b >= 0) else -q
                return a / b
        elif op == "==":
            return a == b
        elif op == "!=":
            return a != b
        elif op in ("<", ">", "<=", ">="):
            if op == "<":
                return a < b
            if op == ">":
                return a > b
            if op == "<=":
                return a <= b
            return a >= b
    except TypeError:
        pass
    raise InvalidPipe(f"cannot apply {op} to {a!r} and {b!r}")


def default_for(typ):
    return {"int": 0, "float": 0.0, "bool": False, "string": "", "list": []}[typ[0]]


def coerce_decl(v, typ):
    k = typ[0]
    if isinstance(v, Stream):
        v = v.text
    if isinstance(v, str) and k in ("int", "float", "bool"):
        return cast_str(v, typ)
    if k == "float" and is_number(v):
        return float(v)
    if k == "int" and isinstance(v, float) and v.is_integer():
        return int(v)
    return check_type(v, typ)


def _source_text(src, ctx):
    """Return text for stdout/stderr ref or file path; None if file missing."""
    if isinstance(src, Stream):
        return src.text
    if isinstance(src, str):
        path = os.path.join(ctx.workspace, src)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    return f.read()
            except OSError:
                return None
        return None
    return None


def call_builtin(name, args, ctx):
    if name == "len":
        if len(args) != 1:
            raise InvalidPipe("len() takes one argument")
        a = args[0]
        if isinstance(a, Stream):
            return len(a.text)
        if isinstance(a, (list, str)):
            return len(a)
        raise InvalidPipe(f"len() of non-sequence {a!r}")
    if name == "exists":
        if len(args) != 1:
            raise InvalidPipe("exists() takes one argument")
        return os.path.exists(os.path.join(ctx.workspace, fmt(args[0])))
    if name == "contains":
        if len(args) != 2:
            raise InvalidPipe("contains() takes two arguments")
        text = _source_text(args[0], ctx)
        if text is None:
            return False
        pat = fmt(args[1])
        if pat in text:
            return True
        try:
            return re.search(pat, text, re.M) is not None
        except re.error:
            return False
    if name == "equals":
        if len(args) != 2:
            raise InvalidPipe("equals() takes two arguments")
        src, val = args
        if isinstance(src, Stream):
            return src.text == fmt(val)
        if isinstance(src, str):
            text = _source_text(src, ctx)
            if text is not None:
                return text == fmt(val)
            if isinstance(val, str):
                return src == val
            return False
        a, b = coerce_pair(src, val)
        return a == b
    raise InvalidPipe(f"unknown function {name!r}")


def eval_expr(node, ctx):
    k = node[0]
    if k == "num" or k == "bool":
        return node[1]
    if k == "str":
        return ctx.interpolate(node[1])
    if k == "ref":
        return ctx.resolve_ref(node[1])
    if k == "env":
        return ctx.env.get(node[1], "")
    if k == "var":
        name = node[1]
        if name in ctx.vars:
            return ctx.vars[name]
        if name == "stdout":
            return Stream("stdout", ctx.stdout)
        if name == "stderr":
            return Stream("stderr", ctx.stderr)
        if name in ("exit_code", "exitcode", "exit"):
            return ctx.exit_code
        raise InvalidPipe(f"undefined variable {name!r}")
    if k == "list":
        return [eval_expr(e, ctx) for e in node[1]]
    if k == "index":
        base = eval_expr(node[1], ctx)
        idx = eval_expr(node[2], ctx)
        if isinstance(base, Stream):
            base = base.text
        if not isinstance(base, (list, str)) or not is_number(idx) or not isinstance(idx, int):
            raise InvalidPipe(f"cannot index {base!r} with {idx!r}")
        try:
            return base[idx]
        except IndexError:
            raise InvalidPipe(f"index {idx} out of range")
    if k == "unary":
        v = eval_expr(node[2], ctx)
        if node[1] == "!":
            return not truthy(v)
        if isinstance(v, str):
            v = _to_num(v, v)
        if not is_number(v):
            raise InvalidPipe(f"cannot negate {v!r}")
        return -v if node[1] == "-" else v
    if k == "bin":
        op = node[1]
        if op == "&&":
            left = eval_expr(node[2], ctx)
            return truthy(eval_expr(node[3], ctx)) if truthy(left) else False
        if op == "||":
            left = eval_expr(node[2], ctx)
            return True if truthy(left) else truthy(eval_expr(node[3], ctx))
        return binop(op, eval_expr(node[2], ctx), eval_expr(node[3], ctx))
    if k == "call":
        return eval_call(node, ctx)
    raise InvalidPipe(f"bad expression node {k!r}")


def eval_call(node, ctx):
    _, name, arg_nodes, kw_nodes = node
    if name in REQUIRES_BUILTINS:
        if ctx.mode != "requires":
            raise InvalidPipe(f"{name}() only allowed in requires")
        if len(arg_nodes) != 1 or kw_nodes:
            raise InvalidPipe(f"{name}() takes one task call")
        return not truthy(eval_expr(arg_nodes[0], ctx))
    if name in BUILTINS:
        if kw_nodes:
            raise InvalidPipe(f"{name}() takes no keyword arguments")
        return call_builtin(name, [eval_expr(a, ctx) for a in arg_nodes], ctx)
    if ctx.mode != "requires" or ctx.runner is None:
        raise InvalidPipe(f"task call {name!r} not allowed here")
    args = [eval_expr(a, ctx) for a in arg_nodes]
    kwargs = [(kname, eval_expr(e, ctx)) for kname, e in kw_nodes]
    return ctx.runner.call(name, args, kwargs, ctx.job_id,
                           task=ctx.variants.get(name))


def exec_block(stmts, ctx):
    for s in stmts:
        exec_stmt(s, ctx)


def _is_task_call(e, ctx):
    return e[0] == "call" and e[1] not in BUILTINS and e[1] not in REQUIRES_BUILTINS


def exec_stmt(s, ctx):
    k = s[0]
    if k == "decl":
        _, typ, name, e = s
        v = eval_expr(e, ctx) if e is not None else default_for(typ)
        ctx.vars[name] = coerce_decl(v, typ)
    elif k == "assign":
        _, name, op, e = s
        if op in ("++", "--"):
            if name not in ctx.vars:
                raise InvalidPipe(f"undefined variable {name!r}")
            ctx.vars[name] = binop("+" if op == "++" else "-", ctx.vars[name], 1)
        elif op == "=":
            ctx.vars[name] = eval_expr(e, ctx)
        else:
            if name not in ctx.vars:
                raise InvalidPipe(f"undefined variable {name!r}")
            ctx.vars[name] = binop(op[0], ctx.vars[name], eval_expr(e, ctx))
    elif k == "expr":
        e = s[1]
        v = eval_expr(e, ctx)
        if ctx.mode == "requires" and e[0] == "call" and (
                e[1] in REQUIRES_BUILTINS or _is_task_call(e, ctx)):
            if not truthy(v):
                raise RequiresFailed()
    elif k == "variant":
        pass  # resolved statically before execution
    elif k == "if":
        for cond, body in s[1]:
            if truthy(eval_expr(cond, ctx)):
                exec_block(body, ctx)
                return
        if s[2] is not None:
            exec_block(s[2], ctx)
    elif k == "for":
        _, init, cond, update, body = s
        if init is not None:
            exec_stmt(init, ctx)
        while cond is None or truthy(eval_expr(cond, ctx)):
            try:
                exec_block(body, ctx)
            except BreakEx:
                break
            except ContinueEx:
                pass
            if update is not None:
                exec_stmt(update, ctx)
    elif k == "while":
        while truthy(eval_expr(s[1], ctx)):
            try:
                exec_block(s[2], ctx)
            except BreakEx:
                break
            except ContinueEx:
                continue
    elif k == "return":
        raise ReturnEx(eval_expr(s[1], ctx) if s[1] is not None else None)
    elif k == "break":
        raise BreakEx()
    elif k == "continue":
        raise ContinueEx()
    else:
        raise InvalidPipe(f"bad statement {k!r}")
