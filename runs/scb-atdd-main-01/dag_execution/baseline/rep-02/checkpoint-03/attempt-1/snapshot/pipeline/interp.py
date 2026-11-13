"""Evaluator for the expression language used in success / requires blocks."""
import os
import re

from .errors import InvalidPipe

BUILTINS = ("len", "contains", "equals", "exists", "fail", "fails", "str", "int", "float", "bool")
REQUIRES_ONLY = ("fail", "fails")


# ---------------------------------------------------------------- types
def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_name(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "list"
    return type(v).__name__


def coerce(v, typ, what="value"):
    """Type check value against type string; returns possibly converted value."""
    if typ.startswith("list["):
        inner = typ[5:-1]
        if not isinstance(v, list):
            raise InvalidPipe("type mismatch for %s: expected %s, got %s" % (what, typ, type_name(v)))
        return [coerce(x, inner, what) for x in v]
    if typ == "int":
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    elif typ == "float":
        if is_num(v):
            return float(v)
    elif typ == "bool":
        if isinstance(v, bool):
            return v
    elif typ == "string":
        if isinstance(v, str):
            return v
    raise InvalidPipe("type mismatch for %s: expected %s, got %s" % (what, typ, type_name(v)))


def cast_string(s, typ, what="value"):
    """Dynamic cast of an environment variable string to a type."""
    s0 = s.strip()
    try:
        if typ == "string":
            return s
        if typ == "int":
            try:
                return int(s0)
            except ValueError:
                f = float(s0)
                if f.is_integer():
                    return int(f)
                raise
        if typ == "float":
            return float(s0)
        if typ == "bool":
            low = s0.lower()
            if low in ("true", "1", "yes", "on"):
                return True
            if low in ("false", "0", "no", "off", ""):
                return False
            try:
                return float(s0) != 0
            except ValueError:
                pass
            raise ValueError
    except ValueError:
        pass
    raise InvalidPipe("cannot cast environment value %r to %s for %s" % (s, typ, what))


def to_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, list):
        raise InvalidPipe("lists cannot be converted to a string")
    if isinstance(v, float):
        return repr(v)
    return str(v)


# ---------------------------------------------------------------- control flow
class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class _Return(Exception):
    def __init__(self, value):
        super().__init__()
        self.value = value


class RequiresFailed(Exception):
    pass


class Context:
    def __init__(self, workspace, cwd, params, env, mode,
                 stdout="", stderr="", exit_code=None, call_task=None,
                 make_cached=None):
        self.workspace = workspace
        self.cwd = cwd
        self.params = params
        self.env = env
        self.mode = mode
        self.stdout = stdout
        self.stderr = stderr
        self.exit_code = exit_code
        self.call_task = call_task
        self.make_cached = make_cached


class CachedAlias:
    """A task bound to a dynamic cache configuration (CachedTask(...))."""

    def __init__(self, task, cfg):
        self.task = task
        self.cfg = cfg  # normalized cache config, or None when caching is off


class Interp:
    def __init__(self, ctx):
        self.ctx = ctx
        self.vars = {}  # name -> [type, value]

    # ------------------------------------------------------------ statements
    def run_block(self, stmts):
        for s in stmts:
            self.exec_stmt(s)

    def run_program(self, stmts):
        """Execute statements; returns the returned value (or None)."""
        try:
            self.run_block(stmts)
        except _Return as r:
            return r.value
        except (_Break, _Continue):
            raise InvalidPipe("break/continue outside of loop")
        return None

    def exec_stmt(self, s):
        k = s[0]
        if k == "expr":
            e = s[1]
            if e[0] == "call" and self.ctx.mode == "requires":
                name = e[1]
                if name in REQUIRES_ONLY:
                    ok = self.eval_call(e)
                    if not ok:
                        raise RequiresFailed()
                    return
                if name not in BUILTINS:
                    ok = self.eval_call(e)
                    if not ok:
                        raise RequiresFailed()
                    return
            self.eval(e)
        elif k == "decl":
            _, typ, name, expr = s
            if expr is None:
                val = default_for(typ)
            else:
                val = coerce(self.eval(expr), typ, "variable '%s'" % name)
            self.vars[name] = [typ, val]
        elif k == "cached":
            _, tname, var, overrides, line = s
            if self.ctx.mode != "requires" or self.ctx.make_cached is None:
                raise InvalidPipe("CachedTask is only allowed in requires (line %d)" % line)
            vals = [(path, self.eval_cached_value(v)) for path, v in overrides]
            self.vars[var] = ["cached", self.ctx.make_cached(tname, vals, line, var)]
        elif k == "assign":
            self.exec_assign(s[1], s[2], s[3])
        elif k == "if":
            for cond, block in s[1]:
                if self.truthy(self.eval(cond)):
                    self.run_block(block)
                    return
            if s[2] is not None:
                self.run_block(s[2])
        elif k == "while":
            while self.truthy(self.eval(s[1])):
                try:
                    self.run_block(s[2])
                except _Break:
                    break
                except _Continue:
                    continue
        elif k == "for":
            _, init, cond, update, body = s
            if init is not None:
                self.exec_for_part(init)
            while cond is None or self.truthy(self.eval(cond)):
                try:
                    self.run_block(body)
                except _Break:
                    break
                except _Continue:
                    pass
                if update is not None:
                    self.exec_for_part(update)
        elif k == "break":
            raise _Break()
        elif k == "continue":
            raise _Continue()
        elif k == "return":
            raise _Return(None if s[1] is None else self.eval(s[1]))
        else:
            raise InvalidPipe("unknown statement %r" % (k,))

    def eval_cached_value(self, e):
        if e[0] == "dict":
            return {k: self.eval_cached_value(v) for k, v in e[1]}
        if e[0] == "list":
            return [self.eval_cached_value(v) for v in e[1]]
        if e[0] == "var" and e[1] not in self.vars:
            # bare words are strings, as in cache blocks
            if e[1] in ("null", "none", "None", "NULL"):
                return None
            return e[1]
        return self.eval(e)

    def exec_for_part(self, s):
        if s[0] == "assign" and s[1][0] == "var" and s[1][1] not in self.vars and s[2] == "=":
            # untyped initialisation, e.g. for {i=0; ...}
            val = self.eval(s[3])
            self.vars[s[1][1]] = [None, val]
            return
        self.exec_stmt(s)

    def exec_assign(self, target, op, rhs):
        val = self.eval(rhs)
        if target[0] == "var":
            name = target[1]
            if name not in self.vars:
                if op != "=":
                    raise InvalidPipe("undefined variable '%s'" % name)
                self.vars[name] = [None, val]
                return
            slot = self.vars[name]
            if op != "=":
                val = self.binop(op[0], slot[1], val)
            if slot[0] is not None:
                val = coerce(val, slot[0], "variable '%s'" % name)
            slot[1] = val
        else:
            container = self.eval(target[1])
            idx = self.eval(target[2])
            if not isinstance(container, list):
                raise InvalidPipe("cannot assign into %s" % type_name(container))
            idx = self.check_index(container, idx)
            if op != "=":
                val = self.binop(op[0], container[idx], val)
            container[idx] = val

    # ------------------------------------------------------------ expressions
    def truthy(self, v):
        if isinstance(v, bool):
            return v
        if isinstance(v, list):
            return len(v) > 0
        return bool(v)

    def check_index(self, container, idx):
        if not (isinstance(idx, int) and not isinstance(idx, bool)):
            raise InvalidPipe("index must be int, got %s" % type_name(idx))
        if idx < -len(container) or idx >= len(container):
            raise InvalidPipe("index %d out of range" % idx)
        return idx

    def resolve_ref(self, name):
        c = self.ctx
        if name.startswith("params."):
            p = name[7:]
            if p not in c.params:
                raise InvalidPipe("unknown parameter '%s'" % p)
            v = c.params[p]
            return list(v) if isinstance(v, list) else v
        if name == "workspace":
            return c.workspace
        if name == "output":
            return c.cwd
        if name in c.env:
            return c.env[name]
        raise InvalidPipe("unknown reference ${%s}" % name)

    def eval(self, e):
        k = e[0]
        if k == "lit":
            return e[1]
        if k == "list":
            return [self.eval(x) for x in e[1]]
        if k == "ref":
            return self.resolve_ref(e[1])
        if k == "env":
            return self.ctx.env.get(e[1], "")
        if k == "var":
            name = e[1]
            if name in self.vars:
                if self.vars[name][0] == "cached":
                    raise InvalidPipe("cached task '%s' can only be called" % name)
                return self.vars[name][1]
            if self.ctx.mode == "success":
                if name == "stdout":
                    return self.ctx.stdout
                if name == "stderr":
                    return self.ctx.stderr
                if name in ("exit_code", "exitcode", "code"):
                    return self.ctx.exit_code
            raise InvalidPipe("undefined variable '%s'" % name)
        if k == "un":
            v = self.eval(e[2])
            if e[1] == "!":
                return not self.truthy(v)
            if not is_num(v):
                raise InvalidPipe("cannot negate %s" % type_name(v))
            return -v
        if k == "bin":
            op = e[1]
            if op == "&&":
                return self.truthy(self.eval(e[2])) and self.truthy(self.eval(e[3]))
            if op == "||":
                return self.truthy(self.eval(e[2])) or self.truthy(self.eval(e[3]))
            return self.binop(op, self.eval(e[2]), self.eval(e[3]))
        if k == "idx":
            c = self.eval(e[1])
            i = self.eval(e[2])
            if not isinstance(c, (list, str)):
                raise InvalidPipe("cannot index %s" % type_name(c))
            return c[self.check_index(c, i)]
        if k == "call":
            return self.eval_call(e)
        if k == "dict":
            return self.eval_cached_value(e)
        raise InvalidPipe("unknown expression %r" % (k,))

    def binop(self, op, a, b):
        if op == "%":
            if isinstance(a, list) or isinstance(b, list):
                raise InvalidPipe("lists cannot be converted to a string")
            if is_num(a) and is_num(b):
                if b == 0:
                    raise InvalidPipe("modulo by zero")
                if isinstance(a, int) and isinstance(b, int):
                    return int(_fmod(a, b))
                return _fmod(a, b)
            return to_str(a) + to_str(b)
        if op in ("==", "!="):
            eq = self.equal(a, b)
            return eq if op == "==" else not eq
        if op in ("<", "<=", ">", ">="):
            a, b = self.comparable(a, b)
            if op == "<":
                return a < b
            if op == "<=":
                return a <= b
            if op == ">":
                return a > b
            return a >= b
        if op == "+":
            if isinstance(a, str) and isinstance(b, str):
                return a + b
            if isinstance(a, list) and isinstance(b, list):
                return a + b
        if is_num(a) and is_num(b):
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
        raise InvalidPipe("unsupported operands for '%s': %s and %s" % (op, type_name(a), type_name(b)))

    def comparable(self, a, b):
        if is_num(a) and is_num(b):
            return a, b
        if isinstance(a, str) and isinstance(b, str):
            return a, b
        if isinstance(a, str) and is_num(b):
            try:
                return float(a), b
            except ValueError:
                pass
        if is_num(a) and isinstance(b, str):
            try:
                return a, float(b)
            except ValueError:
                pass
        raise InvalidPipe("cannot compare %s and %s" % (type_name(a), type_name(b)))

    def equal(self, a, b):
        if is_num(a) and is_num(b):
            return a == b
        if isinstance(a, bool) and isinstance(b, bool):
            return a == b
        if isinstance(a, str) and isinstance(b, str):
            return a == b
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(self.equal(x, y) for x, y in zip(a, b))
        if isinstance(a, str) and not isinstance(b, list):
            return a.strip() == to_str(b)
        if isinstance(b, str) and not isinstance(a, list):
            return b.strip() == to_str(a)
        return False

    # ------------------------------------------------------------ calls
    def path(self, p):
        return p if os.path.isabs(p) else os.path.join(self.ctx.cwd, p)

    def source_text(self, node, allow_exit=False):
        """Returns (kind, value) for contains/equals first argument."""
        if node[0] == "var" and node[1] not in self.vars:
            name = node[1]
            if name in ("stdout", "stderr", "exit_code", "exitcode", "code"):
                if self.ctx.mode != "success":
                    raise InvalidPipe("'%s' is only available in success" % name)
                if name == "stdout":
                    return "text", self.ctx.stdout
                if name == "stderr":
                    return "text", self.ctx.stderr
                if not allow_exit:
                    raise InvalidPipe("exit code not valid here")
                return "exit", self.ctx.exit_code
        v = self.eval(node)
        if not isinstance(v, str):
            raise InvalidPipe("expected file path string, got %s" % type_name(v))
        p = self.path(v)
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                return "text", f.read()
        except (OSError, IOError):
            return "missing", None

    def eval_call(self, e):
        _, name, args, kwargs, line = e
        if name in ("fail", "fails"):
            if self.ctx.mode != "requires":
                raise InvalidPipe("'%s' only allowed in requires" % name)
            if len(args) != 1 or kwargs or args[0][0] != "call" or args[0][1] in BUILTINS:
                raise InvalidPipe("'%s' expects a single task call" % name)
            return not self.eval_call(args[0])
        if name in BUILTINS:
            if kwargs:
                raise InvalidPipe("builtin '%s' does not accept keyword arguments" % name)
            if name == "len":
                self.arity(name, args, 1)
                v = self.eval(args[0])
                if not isinstance(v, (list, str)):
                    raise InvalidPipe("len() expects a list, got %s" % type_name(v))
                return len(v)
            if name == "exists":
                self.arity(name, args, 1)
                v = self.eval(args[0])
                if not isinstance(v, str):
                    raise InvalidPipe("exists() expects a path string")
                return os.path.exists(self.path(v))
            if name == "contains":
                self.arity(name, args, 2)
                kind, text = self.source_text(args[0])
                pat = self.eval(args[1])
                if isinstance(pat, list):
                    raise InvalidPipe("contains() pattern cannot be a list")
                pat = to_str(pat)
                if kind == "missing":
                    return False
                if pat in text:
                    return True
                try:
                    return re.search(pat, text, re.MULTILINE) is not None
                except re.error:
                    return False
            if name == "equals":
                self.arity(name, args, 2)
                kind, text = self.source_text(args[0], allow_exit=True)
                val = self.eval(args[1])
                if kind == "missing":
                    return False
                if kind == "exit":
                    if text is None:
                        return False
                    if is_num(val):
                        return text == val
                    if isinstance(val, str):
                        try:
                            return text == int(val.strip())
                        except ValueError:
                            return False
                    return False
                if isinstance(val, str):
                    return text == val
                if isinstance(val, list):
                    raise InvalidPipe("lists cannot be converted to a string")
                return text.strip() == to_str(val)
            if name == "str":
                self.arity(name, args, 1)
                return to_str(self.eval(args[0]))
            if name in ("int", "float", "bool"):
                self.arity(name, args, 1)
                v = self.eval(args[0])
                if isinstance(v, str):
                    return cast_string(v, name)
                if name == "int" and is_num(v):
                    return int(v)
                if name == "float" and is_num(v):
                    return float(v)
                if name == "bool":
                    return self.truthy(v)
                raise InvalidPipe("cannot convert %s to %s" % (type_name(v), name))
        # task call
        if self.ctx.mode != "requires" or self.ctx.call_task is None:
            raise InvalidPipe("unknown function '%s' (line %d)" % (name, line))
        alias = None
        if name in self.vars:
            slot = self.vars[name]
            if slot[0] != "cached":
                raise InvalidPipe("variable '%s' is not callable (line %d)" % (name, line))
            alias = slot[1]
        argv = [self.eval(a) for a in args]
        kw = [(k, self.eval(v)) for k, v in kwargs]
        if alias is not None:
            return bool(self.ctx.call_task(alias.task, argv, kw, line, alias=alias))
        return bool(self.ctx.call_task(name, argv, kw, line))

    def arity(self, name, args, n):
        if len(args) != n:
            raise InvalidPipe("%s() expects %d argument(s), got %d" % (name, n, len(args)))


def _fmod(a, b):
    import math
    return math.fmod(a, b)


def default_for(typ):
    if typ.startswith("list"):
        return []
    return {"int": 0, "float": 0.0, "string": "", "bool": False}[typ]
