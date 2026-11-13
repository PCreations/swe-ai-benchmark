"""A small, deterministic, pure-Python interpreter for a practical subset of
Rego (Open Policy Agent's policy language).

Supported: packages, imports (data/input/future.keywords/rego.v1), complete
rules, partial set rules (``p[x] { }`` and ``p contains x if { }``), partial
object rules, functions, defaults, ``else`` chains, ``some``/``every``/``in``,
``not``, unification, comprehensions, and a set of side-effect-free builtins.
No builtin performs file or network I/O; bundles referencing such builtins are
rejected at compile time.
"""

import base64
import json
import math
import re
import time


class RegoCompileError(Exception):
    pass


class RegoEvalError(Exception):
    pass


class RegoTimeout(Exception):
    pass


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

class RegoSet:
    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.add(v)

    def add(self, v):
        self.items.setdefault(ckey(v), v)

    def __contains__(self, v):
        return ckey(v) in self.items

    def __len__(self):
        return len(self.items)

    def values(self):
        return [self.items[k] for k in sorted(self.items)]


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _numkey(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return repr(v)


def ckey(v):
    if v is None:
        return "n"
    if v is True:
        return "t"
    if v is False:
        return "f"
    if is_num(v):
        return "d" + _numkey(v)
    if isinstance(v, str):
        return "s" + json.dumps(v, ensure_ascii=False)
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(ckey(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(sorted(ckey(k) + ":" + ckey(x)
                                     for k, x in v.items())) + "}"
    if isinstance(v, RegoSet):
        return "<" + ",".join(sorted(v.items)) + ">"
    raise RegoEvalError("unsupported value type %s" % type(v).__name__)


def eq(a, b):
    if isinstance(a, str) and isinstance(b, str):
        return a == b
    if is_num(a) and is_num(b):
        return a == b
    return ckey(a) == ckey(b)


_TYPE_ORDER = {"null": 0, "boolean": 1, "number": 2, "string": 3, "array": 4,
               "object": 5, "set": 6}


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)):
        return "array"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, RegoSet):
        return "set"
    return "unknown"


def compare(a, b):
    ta, tb = type_name(a), type_name(b)
    if ta != tb:
        return -1 if _TYPE_ORDER[ta] < _TYPE_ORDER[tb] else 1
    if ta in ("number", "string", "boolean"):
        return (a > b) - (a < b)
    if ta == "null":
        return 0
    if ta == "array":
        for x, y in zip(a, b):
            c = compare(x, y)
            if c:
                return c
        return (len(a) > len(b)) - (len(a) < len(b))
    if ta == "set":
        return compare(a.values(), b.values())
    ka, kb = sorted(a, key=ckey), sorted(b, key=ckey)
    c = compare(ka, kb)
    if c:
        return c
    return compare([a[k] for k in ka], [b[k] for k in kb])


def to_json(v):
    if isinstance(v, RegoSet):
        return [to_json(x) for x in v.values()]
    if isinstance(v, dict):
        return {str(k) if not isinstance(k, str) else k: to_json(x)
                for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_json(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

_OPS2 = (":=", "==", "!=", "<=", ">=")
_OPS1 = "<>=+-*/%|&()[]{},;.:"
_NUM_RE = re.compile(r"\d+(\.\d+)?([eE][-+]?\d+)?")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def tokenize(src):
    toks = []
    i, n, line = 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            toks.append(("nl", None, line))
            line += 1
            i += 1
        elif c in " \t\r\f":
            i += 1
        elif c == "#":
            while i < n and src[i] != "\n":
                i += 1
        elif c.isalpha() or c == "_":
            m = _IDENT_RE.match(src, i)
            toks.append(("ident", m.group(0), line))
            i = m.end()
        elif c.isdigit():
            m = _NUM_RE.match(src, i)
            text = m.group(0)
            val = float(text) if ("." in text or "e" in text or "E" in text) \
                else int(text)
            toks.append(("num", val, line))
            i = m.end()
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 1
                elif src[j] == "\n":
                    raise RegoCompileError("line %d: unterminated string" % line)
                j += 1
            if j >= n:
                raise RegoCompileError("line %d: unterminated string" % line)
            try:
                val = json.loads(src[i:j + 1])
            except ValueError:
                raise RegoCompileError("line %d: invalid string literal" % line)
            toks.append(("str", val, line))
            i = j + 1
        elif c == "`":
            j = src.find("`", i + 1)
            if j < 0:
                raise RegoCompileError("line %d: unterminated raw string" % line)
            val = src[i + 1:j]
            toks.append(("str", val, line))
            line += val.count("\n")
            i = j + 1
        elif src[i:i + 2] in _OPS2:
            toks.append(("op", src[i:i + 2], line))
            i += 2
        elif c in _OPS1:
            toks.append(("op", c, line))
            i += 1
        else:
            raise RegoCompileError("line %d: unexpected character %r" % (line, c))
    toks.append(("eof", None, line))
    return toks


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

KEYWORDS = {"not", "some", "every", "in", "if", "contains", "else", "default",
            "with", "as", "import", "package"}


class Rule:
    def __init__(self, name, kind, ctx, line):
        self.name = name
        self.kind = kind   # complete | set | object | func
        self.ctx = ctx
        self.line = line
        self.key = None
        self.value = None
        self.args = None
        self.body = []
        self.chain = []    # list of (value_term, body)
        self.default = False


class ModuleCtx:
    def __init__(self, filename):
        self.filename = filename
        self.package = None
        self.imports = {}  # alias -> ('data'|'input', path tuple)


class Parser:
    def __init__(self, src, filename):
        self.toks = tokenize(src)
        self.pos = 0
        self.ctx = ModuleCtx(filename)
        self.rules = []

    # ---------------------------------------------------------- tokens
    def peek(self, skip_nl=False):
        if skip_nl:
            self.skip_nl()
        return self.toks[self.pos]

    def skip_nl(self):
        while self.toks[self.pos][0] == "nl":
            self.pos += 1

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def err(self, msg, tok=None):
        tok = tok or self.toks[self.pos]
        raise RegoCompileError("%s:%d: %s" % (self.ctx.filename, tok[2], msg))

    def is_op(self, op, skip_nl=False):
        t = self.peek(skip_nl)
        return t[0] == "op" and t[1] == op

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "ident" and t[1] == kw

    def expect_op(self, op, skip_nl=True):
        t = self.peek(skip_nl)
        if t[0] != "op" or t[1] != op:
            self.err("expected %r, got %r" % (op, t[1]))
        return self.next()

    def expect_ident(self):
        t = self.peek()
        if t[0] != "ident":
            self.err("expected identifier, got %r" % (t[1],))
        self.next()
        return t[1]

    # ---------------------------------------------------------- module
    def parse_module(self):
        self.skip_nl()
        if not self.is_kw("package"):
            self.err("module must start with a package declaration")
        self.next()
        self.ctx.package = tuple(self.parse_dotted())
        while True:
            self.skip_nl()
            t = self.peek()
            if t[0] == "eof":
                break
            if self.is_kw("import"):
                self.next()
                self.parse_import()
                continue
            if self.is_op(";"):
                self.next()
                continue
            self.parse_rule()
        return self.ctx, self.rules

    def parse_dotted(self):
        parts = [self.expect_ident()]
        while True:
            if self.is_op("."):
                self.next()
                parts.append(self.expect_ident())
            elif self.is_op("["):
                self.next()
                t = self.next()
                if t[0] != "str":
                    self.err("expected string in path", t)
                parts.append(t[1])
                self.expect_op("]", False)
            else:
                break
        return parts

    def parse_import(self):
        path = self.parse_dotted()
        alias = None
        if self.is_kw("as"):
            self.next()
            alias = self.expect_ident()
        root = path[0]
        if root in ("future", "rego"):
            return
        if root not in ("data", "input"):
            self.err("import must refer to data or input")
        if alias is None:
            alias = path[-1]
        self.ctx.imports[alias] = (root, tuple(path[1:]))

    def parse_rule(self):
        line = self.peek()[2]
        is_default = False
        if self.is_kw("default"):
            self.next()
            is_default = True
        name = self.expect_ident()
        if name in KEYWORDS:
            self.err("unexpected keyword %r" % name)
        rule = Rule(name, "complete", self.ctx, line)
        rule.default = is_default
        bracket = False
        if self.is_op("("):
            self.next()
            rule.kind = "func"
            rule.args = []
            self.skip_nl()
            if not self.is_op(")"):
                while True:
                    rule.args.append(self.parse_in_level())
                    if self.is_op(",", True):
                        self.next()
                        self.skip_nl()
                        continue
                    break
            self.expect_op(")")
        elif self.is_op("["):
            self.next()
            self.skip_nl()
            rule.key = self.parse_in_level()
            self.expect_op("]")
            rule.kind = "set"
            bracket = True
        if self.is_kw("contains"):
            self.next()
            rule.key = self.parse_in_level()
            rule.kind = "set"
        value = None
        if self.is_op(":=") or self.is_op("="):
            self.next()
            self.skip_nl()
            value = self.parse_in_level()
            if rule.kind == "set":
                if not bracket:
                    self.err("contains rules cannot have values")
                rule.kind = "object"
        rule.value = value if value is not None else ("scalar", True)
        if is_default:
            if rule.kind != "complete" or value is None:
                self.err("default rules must be complete rules with a value")
            self.rules.append(rule)
            return
        bodies = self.parse_rule_bodies()
        rule.body = bodies if bodies is not None else []
        rule.chain = [(rule.value, rule.body)]
        extra = []
        if bodies is not None:
            # v0 style multiple bodies: p { a } { b }
            while self.is_op("{"):
                extra.append(self.parse_body_block())
        while True:
            save = self.pos
            self.skip_nl()
            if not self.is_kw("else"):
                self.pos = save
                break
            if rule.kind != "complete" and rule.kind != "func":
                self.err("else is only allowed on complete rules and functions")
            self.next()
            ev = ("scalar", True)
            if self.is_op(":=") or self.is_op("="):
                self.next()
                ev = self.parse_in_level()
            b = self.parse_rule_bodies()
            rule.chain.append((ev, b if b is not None else []))
        self.rules.append(rule)
        for b in extra:
            r2 = Rule(name, rule.kind, self.ctx, line)
            r2.key, r2.value, r2.args, r2.body = rule.key, rule.value, rule.args, b
            r2.chain = [(rule.value, b)]
            self.rules.append(r2)

    def parse_rule_bodies(self):
        if self.is_kw("if"):
            self.next()
            if self.is_op("{"):
                return self.parse_body_block()
            return [self.parse_literal()]
        if self.is_op("{"):
            return self.parse_body_block()
        return None

    def parse_body_block(self):
        self.expect_op("{")
        body = self.parse_literals("}")
        self.expect_op("}")
        return body

    def parse_literals(self, closer):
        body = []
        while True:
            while True:
                t = self.peek()
                if t[0] == "nl" or (t[0] == "op" and t[1] == ";"):
                    self.next()
                else:
                    break
            if self.is_op(closer):
                break
            if self.peek()[0] == "eof":
                self.err("unexpected end of input")
            body.append(self.parse_literal())
            t = self.peek()
            if not (t[0] == "nl" or (t[0] == "op" and t[1] in (";", closer))):
                self.err("unexpected token %r" % (t[1],))
        if not body:
            self.err("empty body")
        return body

    def parse_literal(self):
        if self.is_kw("not"):
            self.next()
            expr = self.parse_expr()
            self.check_with()
            return ("expr", expr, True)
        if self.is_kw("some"):
            self.next()
            terms = [self.parse_or_level()]
            while self.is_op(","):
                self.next()
                self.skip_nl()
                terms.append(self.parse_or_level())
            if self.is_kw("in"):
                self.next()
                coll = self.parse_or_level()
                if len(terms) > 2:
                    self.err("some ... in takes at most two terms")
                key = terms[0] if len(terms) == 2 else None
                return ("some_in", key, terms[-1], coll)
            names = []
            for t in terms:
                if t[0] != "var":
                    self.err("some declarations must be variables")
                names.append(t[1])
            return ("some_decl", names)
        if self.is_kw("every"):
            self.next()
            terms = [self.parse_or_level()]
            if self.is_op(","):
                self.next()
                terms.append(self.parse_or_level())
            if not self.is_kw("in"):
                self.err("expected 'in' in every")
            self.next()
            coll = self.parse_or_level()
            body = self.parse_body_block()
            key = terms[0] if len(terms) == 2 else None
            return ("every", key, terms[-1], coll, body)
        expr = self.parse_expr()
        self.check_with()
        return ("expr", expr, False)

    def check_with(self):
        if self.is_kw("with"):
            self.err("'with' modifiers are not supported")

    # ---------------------------------------------------------- expressions
    def parse_expr(self):
        left = self.parse_in_level()
        if self.is_op(":="):
            self.next()
            self.skip_nl()
            return ("assign", left, self.parse_in_level())
        if self.is_op("="):
            self.next()
            self.skip_nl()
            return ("unify", left, self.parse_in_level())
        return left

    def parse_in_level(self):
        left = self.parse_or_level()
        while self.is_kw("in"):
            self.next()
            self.skip_nl()
            left = ("member", None, left, self.parse_or_level())
        return left

    def parse_or_level(self):
        left = self.parse_and_level()
        while self.is_op("|"):
            self.next()
            self.skip_nl()
            left = ("binop", "|", left, self.parse_and_level())
        return left

    def parse_and_level(self):
        left = self.parse_rel()
        while self.is_op("&"):
            self.next()
            self.skip_nl()
            left = ("binop", "&", left, self.parse_rel())
        return left

    def parse_rel(self):
        left = self.parse_add()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("==", "!=", "<", ">", "<=", ">="):
                self.next()
                self.skip_nl()
                left = ("binop", t[1], left, self.parse_add())
            else:
                return left

    def parse_add(self):
        left = self.parse_mul()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("+", "-"):
                self.next()
                self.skip_nl()
                left = ("binop", t[1], left, self.parse_mul())
            else:
                return left

    def parse_mul(self):
        left = self.parse_unary()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("*", "/", "%"):
                self.next()
                self.skip_nl()
                left = ("binop", t[1], left, self.parse_unary())
            else:
                return left

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            t = self.peek()
            if t[0] == "num":
                self.next()
                return self.parse_postfix(("scalar", -t[1]))
            return ("neg", self.parse_unary())
        return self.parse_postfix(self.parse_primary())

    def parse_primary(self):
        t = self.peek()
        if t[0] == "num" or t[0] == "str":
            self.next()
            return ("scalar", t[1])
        if t[0] == "ident":
            self.next()
            name = t[1]
            if name == "true":
                return ("scalar", True)
            if name == "false":
                return ("scalar", False)
            if name == "null":
                return ("scalar", None)
            if name in KEYWORDS:
                self.err("unexpected keyword %r" % name, t)
            return ("var", name)
        if t[0] == "op":
            if t[1] == "(":
                self.next()
                self.skip_nl()
                e = self.parse_expr()
                self.expect_op(")")
                return e
            if t[1] == "[":
                return self.parse_array()
            if t[1] == "{":
                return self.parse_brace()
        self.err("unexpected token %r" % (t[1],), t)

    def parse_array(self):
        self.next()
        self.skip_nl()
        if self.is_op("]"):
            self.next()
            return ("array", [])
        first = self.parse_and_level()
        if self.is_op("|", True):
            self.next()
            body = self.parse_literals("]")
            self.expect_op("]")
            return ("arraycomp", first, body)
        items = [first]
        while self.is_op(",", True):
            self.next()
            self.skip_nl()
            if self.is_op("]"):
                break
            items.append(self.parse_in_level())
        self.expect_op("]")
        return ("array", items)

    def parse_brace(self):
        self.next()
        self.skip_nl()
        if self.is_op("}"):
            self.next()
            return ("object", [])
        first = self.parse_and_level()
        if self.is_op(":", True):
            self.next()
            self.skip_nl()
            val = self.parse_and_level()
            if self.is_op("|", True):
                self.next()
                body = self.parse_literals("}")
                self.expect_op("}")
                return ("objcomp", first, val, body)
            items = [(first, val)]
            while self.is_op(",", True):
                self.next()
                self.skip_nl()
                if self.is_op("}"):
                    break
                k = self.parse_and_level()
                self.expect_op(":")
                self.skip_nl()
                items.append((k, self.parse_in_level()))
            self.expect_op("}")
            return ("object", items)
        if self.is_op("|", True):
            self.next()
            body = self.parse_literals("}")
            self.expect_op("}")
            return ("setcomp", first, body)
        items = [first]
        while self.is_op(",", True):
            self.next()
            self.skip_nl()
            if self.is_op("}"):
                break
            items.append(self.parse_in_level())
        self.expect_op("}")
        return ("set", items)

    def parse_postfix(self, term):
        while True:
            t = self.peek()
            if t[0] != "op":
                return term
            if t[1] == ".":
                self.next()
                name = self.expect_ident()
                term = self._ref_append(term, ("scalar", name))
            elif t[1] == "[":
                self.next()
                self.skip_nl()
                key = self.parse_expr()
                self.expect_op("]")
                term = self._ref_append(term, key)
            elif t[1] == "(":
                fname = self._call_name(term)
                if fname is None:
                    return term
                self.next()
                args = []
                self.skip_nl()
                if not self.is_op(")"):
                    while True:
                        args.append(self.parse_in_level())
                        if self.is_op(",", True):
                            self.next()
                            self.skip_nl()
                            continue
                        break
                self.expect_op(")")
                term = ("call", fname, args)
            else:
                return term

    @staticmethod
    def _ref_append(term, part):
        if term[0] == "ref":
            return ("ref", term[1], term[2] + [part])
        return ("ref", term, [part])

    @staticmethod
    def _call_name(term):
        if term[0] == "var":
            return term[1]
        if term[0] == "ref" and term[1][0] == "var":
            parts = [term[1][1]]
            for p in term[2]:
                if p[0] != "scalar" or not isinstance(p[1], str):
                    return None
                parts.append(p[1])
            return ".".join(parts)
        return None


# --------------------------------------------------------------------------
# Builtins
# --------------------------------------------------------------------------

class Undefined(Exception):
    pass


def _need(cond):
    if not cond:
        raise Undefined()


def _coll_values(c):
    if isinstance(c, RegoSet):
        return c.values()
    if isinstance(c, dict):
        return list(c.values())
    if isinstance(c, (list, tuple)):
        return list(c)
    raise Undefined()


def _num(v):
    _need(is_num(v))
    return v


def _str(v):
    _need(isinstance(v, str))
    return v


def _fmt_value(v, quote_str=False):
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if quote_str else v
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if is_num(v):
        if isinstance(v, float) and v.is_integer():
            return str(int(v))
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_fmt_value(x, True) for x in v) + "]"
    if isinstance(v, RegoSet):
        return "{" + ", ".join(_fmt_value(x, True) for x in v.values()) + "}"
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (_fmt_value(k, True), _fmt_value(v[k], True))
                               for k in sorted(v, key=ckey)) + "}"
    return str(v)


_FMT_RE = re.compile(r"%([-+# 0]*)(\d*)(?:\.(\d+))?([a-zA-Z%])")


def _sprintf(fmt, args):
    _str(fmt)
    _need(isinstance(args, (list, tuple)))
    args = list(args)
    idx = [0]

    def repl(m):
        flags, width, prec, verb = m.groups()
        if verb == "%":
            return "%"
        if idx[0] >= len(args):
            return "%!" + verb + "(MISSING)"
        a = args[idx[0]]
        idx[0] += 1
        if verb in ("v", "s"):
            out = _fmt_value(a)
        elif verb == "q":
            out = json.dumps(a, ensure_ascii=False) if isinstance(a, str) else _fmt_value(a)
        elif verb == "d":
            out = str(int(a)) if is_num(a) else _fmt_value(a)
        elif verb in ("f", "F", "e", "E", "g", "G"):
            if is_num(a):
                p = int(prec) if prec else (6 if verb in "fFeE" else None)
                spec = ("." + str(p) if p is not None else "") + verb.lower()
                out = format(float(a), spec)
            else:
                out = _fmt_value(a)
        elif verb in ("x", "X"):
            if is_num(a):
                out = format(int(a), verb)
            elif isinstance(a, str):
                out = a.encode("utf-8").hex()
            else:
                out = _fmt_value(a)
        elif verb == "t":
            out = _fmt_value(a)
        else:
            out = _fmt_value(a)
        if width:
            w = int(width)
            out = out.ljust(w) if "-" in flags else out.rjust(w, "0" if "0" in flags and verb in "dfx" else " ")
        return out

    return _FMT_RE.sub(repl, fmt)


def _to_number(v):
    if is_num(v):
        return v
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            f = float(v)
            _need(not (math.isinf(f) or math.isnan(f)))
            return f
    raise Undefined()


def _object_get(obj, key, default):
    _need(isinstance(obj, dict))
    if isinstance(key, (list, tuple)):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, (list, tuple)) and is_num(k) and \
                    0 <= int(k) < len(cur) and float(k).is_integer():
                cur = cur[int(k)]
            else:
                return default
        return cur
    return obj.get(key, default) if _hashable(key) else default


def _hashable(k):
    return isinstance(k, (str, int, float, bool)) or k is None


def _union_obj(a, b):
    _need(isinstance(a, dict) and isinstance(b, dict))
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _union_obj(out[k], v)
        else:
            out[k] = v
    return out


def _set_of(v):
    _need(isinstance(v, RegoSet))
    return v


def _sets_union(s):
    out = RegoSet()
    for x in _set_of(s).values():
        for y in _set_of(x).values():
            out.add(y)
    return out


def _sets_intersection(s):
    vals = _set_of(s).values()
    if not vals:
        return RegoSet()
    out = _set_of(vals[0]).values()
    for x in vals[1:]:
        other = _set_of(x)
        out = [y for y in out if y in other]
    return RegoSet(out)


def _object_remove(obj, keys):
    _need(isinstance(obj, dict))
    ks = RegoSet(_coll_values(keys) if not isinstance(keys, dict) else list(keys))
    return {k: v for k, v in obj.items() if k not in ks}


def _object_filter(obj, keys):
    _need(isinstance(obj, dict))
    ks = RegoSet(_coll_values(keys) if not isinstance(keys, dict) else list(keys))
    return {k: v for k, v in obj.items() if k in ks}


def _count(v):
    if isinstance(v, (str, list, tuple, dict, RegoSet)):
        return len(v)
    raise Undefined()


def _sum(v):
    return sum(_num(x) for x in _coll_values(v))


def _product(v):
    out = 1
    for x in _coll_values(v):
        out *= _num(x)
    return out


def _max(v):
    vals = _coll_values(v)
    _need(vals)
    best = vals[0]
    for x in vals[1:]:
        if compare(x, best) > 0:
            best = x
    return best


def _min(v):
    vals = _coll_values(v)
    _need(vals)
    best = vals[0]
    for x in vals[1:]:
        if compare(x, best) < 0:
            best = x
    return best


def _sort(v):
    import functools
    _need(isinstance(v, (list, tuple, RegoSet)))
    return sorted(_coll_values(v), key=functools.cmp_to_key(compare))


def _contains(s, sub):
    return _str(sub) in _str(s)


def _concat(sep, coll):
    vals = _coll_values(coll)
    return _str(sep).join(_str(x) for x in vals)


def _regex_match(pattern, value):
    return re.search(_str(pattern), _str(value)) is not None


def _substring(s, start, length):
    s = _str(s)
    start, length = int(_num(start)), int(_num(length))
    _need(start >= 0)
    if length < 0:
        return s[start:]
    return s[start:start + length]


def _format_int(n, base):
    n = int(math.floor(_num(n)))
    base = int(_num(base))
    if base == 10:
        return str(n)
    if base == 16:
        return format(n, "x")
    if base == 8:
        return format(n, "o")
    if base == 2:
        return format(n, "b")
    raise Undefined()


def _json_unmarshal(s):
    try:
        return json.loads(_str(s))
    except ValueError:
        raise Undefined()


def _numbers_range(a, b):
    a, b = int(_num(a)), int(_num(b))
    return list(range(a, b + 1)) if a <= b else list(range(a, b - 1, -1))


def _array_slice(arr, a, b):
    _need(isinstance(arr, (list, tuple)))
    a, b = max(0, int(_num(a))), min(len(arr), int(_num(b)))
    return list(arr[a:b]) if a < b else []


def _b64d(s):
    try:
        return base64.b64decode(_str(s)).decode("utf-8")
    except Exception:
        raise Undefined()


def _parse_rfc3339(s):
    from datetime import datetime
    s = _str(s)
    try:
        txt = s.replace("Z", "+00:00")
        m = re.match(r"^(.*T\d\d:\d\d:\d\d)(\.\d+)?(.*)$", txt)
        frac = 0
        if m and m.group(2):
            frac = int((m.group(2)[1:] + "000000000")[:9])
            txt = m.group(1) + m.group(3)
        dt = datetime.fromisoformat(txt)
    except Exception:
        raise Undefined()
    if dt.tzinfo is None:
        raise Undefined()
    return int(dt.timestamp()) * 1000000000 + frac


def _units_parse_bytes(s):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*$", _str(s))
    _need(m)
    n = float(m.group(1))
    unit = m.group(2).lower()
    mult = {"": 1, "b": 1, "k": 1000, "kb": 1000, "ki": 1024, "kib": 1024,
            "m": 10 ** 6, "mb": 10 ** 6, "mi": 2 ** 20, "mib": 2 ** 20,
            "g": 10 ** 9, "gb": 10 ** 9, "gi": 2 ** 30, "gib": 2 ** 30,
            "t": 10 ** 12, "tb": 10 ** 12, "ti": 2 ** 40, "tib": 2 ** 40}
    _need(unit in mult)
    return int(n * mult[unit])


def _bool(v):
    _need(isinstance(v, bool))
    return v


BUILTINS = {
    "count": _count,
    "sum": _sum,
    "product": _product,
    "max": _max,
    "min": _min,
    "sort": _sort,
    "abs": lambda x: abs(_num(x)),
    "round": lambda x: int(math.floor(_num(x) + 0.5)),
    "ceil": lambda x: int(math.ceil(_num(x))),
    "floor": lambda x: int(math.floor(_num(x))),
    "to_number": _to_number,
    "startswith": lambda s, p: _str(s).startswith(_str(p)),
    "endswith": lambda s, p: _str(s).endswith(_str(p)),
    "contains": _contains,
    "indexof": lambda s, sub: _str(s).find(_str(sub)),
    "lower": lambda s: _str(s).lower(),
    "upper": lambda s: _str(s).upper(),
    "trim": lambda s, c: _str(s).strip(_str(c)),
    "trim_space": lambda s: _str(s).strip(),
    "trim_left": lambda s, c: _str(s).lstrip(_str(c)),
    "trim_right": lambda s, c: _str(s).rstrip(_str(c)),
    "trim_prefix": lambda s, p: _str(s)[len(_str(p)):] if _str(s).startswith(_str(p)) else s,
    "trim_suffix": lambda s, p: _str(s)[:-len(_str(p))] if _str(p) and _str(s).endswith(_str(p)) else s,
    "split": lambda s, d: _str(s).split(_str(d)) if _str(d) else list(_str(s)),
    "concat": _concat,
    "replace": lambda s, o, n: _str(s).replace(_str(o), _str(n)),
    "substring": _substring,
    "sprintf": _sprintf,
    "format_int": _format_int,
    "strings.reverse": lambda s: _str(s)[::-1],
    "strings.replace_n": lambda pats, s: _replace_n(pats, s),
    "is_string": lambda v: _bool_or_undef(isinstance(v, str)),
    "is_number": lambda v: _bool_or_undef(is_num(v)),
    "is_boolean": lambda v: _bool_or_undef(isinstance(v, bool)),
    "is_array": lambda v: _bool_or_undef(isinstance(v, (list, tuple))),
    "is_object": lambda v: _bool_or_undef(isinstance(v, dict)),
    "is_set": lambda v: _bool_or_undef(isinstance(v, RegoSet)),
    "is_null": lambda v: _bool_or_undef(v is None),
    "type_name": type_name,
    "array.concat": lambda a, b: list(_coll_values(a)) + list(_coll_values(b)),
    "array.slice": _array_slice,
    "array.reverse": lambda a: list(reversed(_coll_values(a))),
    "object.get": _object_get,
    "object.keys": lambda o: RegoSet(list(o)) if isinstance(o, dict) else _raise(),
    "object.remove": _object_remove,
    "object.filter": _object_filter,
    "object.union": _union_obj,
    "union": _sets_union,
    "intersection": _sets_intersection,
    "json.marshal": lambda v: json.dumps(to_json(v), sort_keys=True,
                                         separators=(",", ":"), ensure_ascii=False),
    "json.unmarshal": _json_unmarshal,
    "json.is_valid": lambda s: _is_json(s),
    "base64.encode": lambda s: base64.b64encode(_str(s).encode("utf-8")).decode("ascii"),
    "base64.decode": _b64d,
    "regex.match": _regex_match,
    "re_match": _regex_match,
    "numbers.range": _numbers_range,
    "any": lambda c: any(x is True for x in _coll_values(c)),
    "all": lambda c: all(x is True for x in _coll_values(c)),
    "time.parse_rfc3339_ns": _parse_rfc3339,
    "units.parse_bytes": _units_parse_bytes,
    "print": lambda *a: True,
    "trace": lambda s: True,
    "and": lambda a, b: _bool(a) and _bool(b),
}


def _bool_or_undef(b):
    if not b:
        raise Undefined()
    return True


def _raise():
    raise Undefined()


def _is_json(s):
    try:
        json.loads(_str(s))
        return True
    except ValueError:
        return False


def _replace_n(pats, s):
    _need(isinstance(pats, dict))
    s = _str(s)
    for k in sorted(pats):
        s = s.replace(_str(k), _str(pats[k]))
    return s


FORBIDDEN_PREFIXES = ("http.", "net.", "opa.", "io.", "rego.", "crypto.x509",
                      "file", "os.")


# --------------------------------------------------------------------------
# Compiled policy
# --------------------------------------------------------------------------

UNBOUND = object()
_NS = object()


class Policy:
    def __init__(self, modules, data=None):
        """modules: dict filename -> source."""
        self.data = data if isinstance(data, dict) else {}
        self.rule_paths = {}   # path tuple -> [Rule]
        self.namespaces = set()
        self.packages = {}     # pkg tuple -> set(rule names)
        for fname in sorted(modules):
            ctx, rules = Parser(modules[fname], fname).parse_module()
            pkg = ctx.package
            for i in range(len(pkg) + 1):
                self.namespaces.add(pkg[:i])
            names = self.packages.setdefault(pkg, set())
            for r in rules:
                path = pkg + (r.name,)
                lst = self.rule_paths.setdefault(path, [])
                if lst and (lst[0].kind == "func") != (r.kind == "func"):
                    raise RegoCompileError("%s: conflicting rule types for %s"
                                           % (fname, r.name))
                if lst and lst[0].kind != r.kind and \
                        not (r.default or lst[0].default):
                    raise RegoCompileError("%s: conflicting rule types for %s"
                                           % (fname, r.name))
                lst.append(r)
                names.add(r.name)
        for path, rules in self.rule_paths.items():
            if sum(1 for r in rules if r.default) > 1:
                raise RegoCompileError("multiple default rules for %s"
                                       % ".".join(path))
            for r in rules:
                self._check_rule(r)

    # ---------------------------------------------------------- compile check
    def _check_rule(self, r):
        terms = []
        if r.key is not None:
            terms.append(r.key)
        for vt, body in r.chain:
            terms.append(vt)
            terms.extend(self._body_terms(body))
        if r.args:
            terms.extend(r.args)
        for t in terms:
            self._check_term(t, r.ctx)

    def _body_terms(self, body):
        out = []
        for lit in body:
            k = lit[0]
            if k == "expr":
                out.append(lit[1])
            elif k == "some_in":
                out.extend(t for t in lit[1:4] if t is not None)
            elif k == "every":
                out.extend(t for t in lit[1:4] if t is not None)
                out.extend(self._body_terms(lit[4]))
        return out

    def _check_term(self, t, ctx):
        kind = t[0]
        if kind == "call":
            self._resolve_call(t[1], ctx)
            for a in t[2]:
                self._check_term(a, ctx)
        elif kind == "ref":
            self._check_term(t[1], ctx)
            for p in t[2]:
                self._check_term(p, ctx)
        elif kind in ("array", "set"):
            for x in t[1]:
                self._check_term(x, ctx)
        elif kind == "object":
            for k, v in t[1]:
                self._check_term(k, ctx)
                self._check_term(v, ctx)
        elif kind in ("arraycomp", "setcomp"):
            self._check_term(t[1], ctx)
            for x in self._body_terms(t[2]):
                self._check_term(x, ctx)
        elif kind == "objcomp":
            self._check_term(t[1], ctx)
            self._check_term(t[2], ctx)
            for x in self._body_terms(t[3]):
                self._check_term(x, ctx)
        elif kind in ("binop", "assign", "unify"):
            for x in t[-2:]:
                self._check_term(x, ctx)
        elif kind == "neg":
            self._check_term(t[1], ctx)
        elif kind == "member":
            for x in t[1:]:
                if x is not None:
                    self._check_term(x, ctx)

    def _resolve_call(self, fname, ctx):
        parts = fname.split(".")
        path = None
        if len(parts) == 1 and ctx.package + (fname,) in self.rule_paths:
            path = ctx.package + (fname,)
        elif parts[0] in ctx.imports and ctx.imports[parts[0]][0] == "data":
            path = ("",) + ctx.imports[parts[0]][1] + tuple(parts[1:])
            path = path[1:]
        elif parts[0] == "data":
            path = tuple(parts[1:])
        if path is not None:
            rules = self.rule_paths.get(path)
            if not rules or rules[0].kind != "func":
                raise RegoCompileError("undefined function %s" % fname)
            return ("user", path)
        for pre in FORBIDDEN_PREFIXES:
            if fname.startswith(pre) or fname == pre.rstrip("."):
                raise RegoCompileError("builtin %s is not allowed (no I/O permitted)"
                                       % fname)
        if fname in ("time.now_ns",):
            return ("builtin", fname)
        if fname not in BUILTINS:
            raise RegoCompileError("undefined function %s" % fname)
        return ("builtin", fname)

    def has_rule(self, path):
        return path in self.rule_paths

    def rule_kind(self, path):
        rules = self.rule_paths.get(path)
        if not rules:
            return None
        for r in rules:
            if not r.default:
                return r.kind
        return rules[0].kind

    def evaluate(self, path, input_doc, deadline, now_ns=None):
        ev = Evaluator(self, input_doc, deadline, now_ns)
        return ev.query_path(path)


# --------------------------------------------------------------------------
# Evaluator
# --------------------------------------------------------------------------

class Evaluator:
    def __init__(self, policy, input_doc, deadline, now_ns=None):
        self.p = policy
        self.input = input_doc
        self.deadline = deadline
        self.now_ns = now_ns if now_ns is not None else time.time_ns()
        self.cache = {}
        self.ticks = 0

    def tick(self):
        self.ticks += 1
        if self.ticks & 63 == 0 and time.monotonic() > self.deadline:
            raise RegoTimeout()

    # ---------------------------------------------------------- queries
    def query_path(self, path):
        """Return value at data path or raise Undefined."""
        vals = list(self.eval_virtual(tuple(path), [], {}))
        if not vals:
            raise Undefined()
        return vals[0][0]

    def rule_value(self, path):
        if path in self.cache:
            v = self.cache[path]
            if v is _NS:
                raise RegoEvalError("recursion detected in %s" % ".".join(path))
            return v
        self.cache[path] = _NS
        try:
            v = self._compute_rule(path)
        finally:
            self.cache.pop(path, None)
        self.cache[path] = v
        return v

    def _compute_rule(self, path):
        rules = self.p.rule_paths[path]
        kind = self.p.rule_kind(path)
        if kind == "func":
            raise RegoEvalError("function %s used as value" % ".".join(path))
        if kind == "set":
            out = RegoSet()
            for r in rules:
                for env in self.eval_body(r.body, {}, r.ctx):
                    for k, _ in self.eval_term(r.key, env, r.ctx):
                        out.add(k)
            return out
        if kind == "object":
            out = {}
            for r in rules:
                for env in self.eval_body(r.body, {}, r.ctx):
                    for k, env2 in self.eval_term(r.key, env, r.ctx):
                        for v, _ in self.eval_term(r.value, env2, r.ctx):
                            if not _hashable(k):
                                raise RegoEvalError("object keys must be scalars")
                            if k in out and not eq(out[k], v):
                                raise RegoEvalError(
                                    "conflicting values for key in %s" % ".".join(path))
                            out[k] = v
            return out
        values = []
        default = Undefined
        for r in rules:
            if r.default:
                for v, _ in self.eval_term(r.value, {}, r.ctx):
                    default = v
                    break
                continue
            v = self._eval_chain(r.chain, {}, r.ctx)
            if v is not Undefined:
                if values and not eq(values[0], v):
                    raise RegoEvalError("complete rule %s produced conflicting values"
                                        % ".".join(path))
                values.append(v)
        if values:
            return values[0]
        return default

    def _eval_chain(self, chain, env, ctx):
        for vt, body in chain:
            for env2 in self.eval_body(body, env, ctx):
                for v, _ in self.eval_term(vt, env2, ctx):
                    return v
        return Undefined

    def call_user(self, path, args):
        rules = self.p.rule_paths[path]
        for r in rules:
            if len(r.args) != len(args):
                raise RegoEvalError("wrong number of arguments for %s" % ".".join(path))
            for env in self._unify_list(r.args, args, {}, r.ctx):
                v = self._eval_chain(r.chain, env, r.ctx)
                if v is not Undefined:
                    return v
        return Undefined

    def _unify_list(self, terms, values, env, ctx):
        if not terms:
            yield env
            return
        for env2 in self.unify(terms[0], values[0], env, ctx, declare=True):
            yield from self._unify_list(terms[1:], values[1:], env2, ctx)

    # ---------------------------------------------------------- bodies
    def eval_body(self, body, env, ctx, i=0):
        if i >= len(body):
            yield env
            return
        self.tick()
        for env2 in self.eval_literal(body[i], env, ctx):
            yield from self.eval_body(body, env2, ctx, i + 1)

    def eval_literal(self, lit, env, ctx):
        kind = lit[0]
        if kind == "expr":
            if lit[2]:
                for v, _ in self.eval_term(lit[1], env, ctx):
                    if v is not False:
                        return
                yield env
                return
            for v, env2 in self.eval_term(lit[1], env, ctx):
                if v is not False:
                    yield env2
            return
        if kind == "some_decl":
            env2 = dict(env)
            for n in lit[1]:
                env2[n] = UNBOUND
            yield env2
            return
        if kind == "some_in":
            _, kt, vt, ct = lit
            for coll, env2 in self.eval_term(ct, env, ctx):
                for k, v in self._members(coll):
                    if kt is not None:
                        for env3 in self.unify(kt, k, env2, ctx, declare=True):
                            yield from self.unify(vt, v, env3, ctx, declare=True)
                    else:
                        yield from self.unify(vt, v, env2, ctx, declare=True)
            return
        if kind == "every":
            _, kt, vt, ct, body = lit
            for coll, env2 in self.eval_term(ct, env, ctx):
                ok = True
                for k, v in self._members(coll):
                    found = False
                    envs = [env2]
                    if kt is not None:
                        envs = list(self.unify(kt, k, env2, ctx, declare=True))
                    for e3 in envs:
                        for e4 in self.unify(vt, v, e3, ctx, declare=True):
                            for _ in self.eval_body(body, e4, ctx):
                                found = True
                                break
                            if found:
                                break
                        if found:
                            break
                    if not found:
                        ok = False
                        break
                if ok:
                    yield env2
            return
        raise RegoEvalError("unknown literal")

    @staticmethod
    def _members(coll):
        if isinstance(coll, dict):
            return list(coll.items())
        if isinstance(coll, (list, tuple)):
            return list(enumerate(coll))
        if isinstance(coll, RegoSet):
            return [(v, v) for v in coll.values()]
        return []

    # ---------------------------------------------------------- variables
    def lookup_var(self, name, env, ctx):
        """Return (found, value). Raises Undefined if global but undefined."""
        if name in env:
            v = env[name]
            if v is UNBOUND:
                return False, None
            return True, v
        if name == "_":
            return False, None
        return False, None

    def is_global(self, name, env, ctx):
        if name in env:
            return False
        return name in ("input", "data") or name in ctx.imports or \
            ctx.package + (name,) in self.p.rule_paths

    def is_unbound(self, name, env, ctx):
        if name == "_":
            return True
        if name in env:
            return env[name] is UNBOUND
        return not self.is_global(name, env, ctx)

    def has_unbound(self, t, env, ctx):
        k = t[0]
        if k == "var":
            return self.is_unbound(t[1], env, ctx)
        if k == "array":
            return any(self.has_unbound(x, env, ctx) for x in t[1])
        if k == "object":
            return any(self.has_unbound(v, env, ctx) for _, v in t[1])
        return False

    # ---------------------------------------------------------- unification
    def unify(self, t, value, env, ctx, declare=False):
        k = t[0]
        if k == "var":
            name = t[1]
            if name == "_":
                yield env
                return
            if declare or self.is_unbound(name, env, ctx):
                env2 = dict(env)
                env2[name] = value
                yield env2
                return
            for v, env2 in self.eval_term(t, env, ctx):
                if eq(v, value):
                    yield env2
            return
        if k == "array" and (declare or self.has_unbound(t, env, ctx)):
            if not isinstance(value, (list, tuple)) or len(value) != len(t[1]):
                return
            yield from self._unify_seq(t[1], list(value), env, ctx, declare)
            return
        if k == "object" and (declare or self.has_unbound(t, env, ctx)):
            if not isinstance(value, dict) or len(value) != len(t[1]):
                return
            keys = []
            for kt, _ in t[1]:
                kv = list(self.eval_term(kt, env, ctx))
                if len(kv) != 1:
                    return
                keys.append(kv[0][0])
            if any(not _hashable(x) or x not in value for x in keys):
                return
            yield from self._unify_seq([vt for _, vt in t[1]],
                                       [value[x] for x in keys], env, ctx, declare)
            return
        for v, env2 in self.eval_term(t, env, ctx):
            if eq(v, value):
                yield env2

    def _unify_seq(self, terms, values, env, ctx, declare):
        if not terms:
            yield env
            return
        for env2 in self.unify(terms[0], values[0], env, ctx, declare):
            yield from self._unify_seq(terms[1:], values[1:], env2, ctx, declare)

    # ---------------------------------------------------------- terms
    def eval_term(self, t, env, ctx):
        k = t[0]
        if k == "scalar":
            yield t[1], env
        elif k == "var":
            yield from self._eval_ref(t, [], env, ctx)
        elif k == "ref":
            yield from self._eval_ref(t[1], t[2], env, ctx)
        elif k == "array":
            for vals, env2 in self._eval_list(t[1], env, ctx):
                yield vals, env2
        elif k == "set":
            for vals, env2 in self._eval_list(t[1], env, ctx):
                yield RegoSet(vals), env2
        elif k == "object":
            flat = []
            for kt, vt in t[1]:
                flat.extend((kt, vt))
            for vals, env2 in self._eval_list(flat, env, ctx):
                out = {}
                for i in range(0, len(vals), 2):
                    if not _hashable(vals[i]):
                        raise RegoEvalError("object keys must be scalars")
                    out[vals[i]] = vals[i + 1]
                yield out, env2
        elif k == "arraycomp":
            out = []
            for env2 in self.eval_body(t[2], env, ctx):
                for v, _ in self.eval_term(t[1], env2, ctx):
                    out.append(v)
            yield out, env
        elif k == "setcomp":
            out = RegoSet()
            for env2 in self.eval_body(t[2], env, ctx):
                for v, _ in self.eval_term(t[1], env2, ctx):
                    out.add(v)
            yield out, env
        elif k == "objcomp":
            out = {}
            for env2 in self.eval_body(t[3], env, ctx):
                for kv, env3 in self.eval_term(t[1], env2, ctx):
                    for vv, _ in self.eval_term(t[2], env3, ctx):
                        if not _hashable(kv):
                            raise RegoEvalError("object keys must be scalars")
                        if kv in out and not eq(out[kv], vv):
                            raise RegoEvalError("object comprehension key conflict")
                        out[kv] = vv
            yield out, env
        elif k == "call":
            yield from self._eval_call(t, env, ctx)
        elif k == "binop":
            for a, env2 in self.eval_term(t[2], env, ctx):
                for b, env3 in self.eval_term(t[3], env2, ctx):
                    try:
                        yield self._binop(t[1], a, b), env3
                    except Undefined:
                        pass
        elif k == "neg":
            for a, env2 in self.eval_term(t[1], env, ctx):
                if is_num(a):
                    yield -a, env2
        elif k == "assign":
            if t[1][0] not in ("var", "array", "object"):
                raise RegoEvalError("invalid assignment target")
            for v, env2 in self.eval_term(t[2], env, ctx):
                for env3 in self.unify(t[1], v, env2, ctx, declare=True):
                    yield True, env3
        elif k == "unify":
            left, right = t[1], t[2]
            if self.has_unbound(left, env, ctx):
                for v, env2 in self.eval_term(right, env, ctx):
                    for env3 in self.unify(left, v, env2, ctx):
                        yield True, env3
            elif self.has_unbound(right, env, ctx):
                for v, env2 in self.eval_term(left, env, ctx):
                    for env3 in self.unify(right, v, env2, ctx):
                        yield True, env3
            else:
                for a, env2 in self.eval_term(left, env, ctx):
                    for b, env3 in self.eval_term(right, env2, ctx):
                        if eq(a, b):
                            yield True, env3
        elif k == "member":
            for v, env2 in self.eval_term(t[2], env, ctx):
                for coll, env3 in self.eval_term(t[3], env2, ctx):
                    yield any(eq(v, m) for _, m in self._members(coll)), env3
        else:
            raise RegoEvalError("unknown term %s" % k)

    def _eval_list(self, terms, env, ctx, i=0, acc=None):
        acc = acc if acc is not None else []
        if i >= len(terms):
            yield list(acc), env
            return
        for v, env2 in self.eval_term(terms[i], env, ctx):
            acc.append(v)
            yield from self._eval_list(terms, env2, ctx, i + 1, acc)
            acc.pop()

    def _binop(self, op, a, b):
        if op == "==":
            return eq(a, b)
        if op == "!=":
            return not eq(a, b)
        if op in ("<", ">", "<=", ">="):
            c = compare(a, b)
            return {"<": c < 0, ">": c > 0, "<=": c <= 0, ">=": c >= 0}[op]
        if op == "|":
            _need(isinstance(a, RegoSet) and isinstance(b, RegoSet))
            return RegoSet(a.values() + b.values())
        if op == "&":
            _need(isinstance(a, RegoSet) and isinstance(b, RegoSet))
            return RegoSet([x for x in a.values() if x in b])
        if op == "-" and isinstance(a, RegoSet) and isinstance(b, RegoSet):
            return RegoSet([x for x in a.values() if x not in b])
        _need(is_num(a) and is_num(b))
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            _need(b != 0)
            r = a / b
            return int(r) if r.is_integer() and abs(r) < 2 ** 53 else r
        if op == "%":
            _need(b != 0)
            _need(isinstance(a, int) and isinstance(b, int))
            return int(math.fmod(a, b))
        raise Undefined()

    def _eval_call(self, t, env, ctx):
        fname, args = t[1], t[2]
        kind, target = self.p._resolve_call(fname, ctx)
        for vals, env2 in self._eval_list(args, env, ctx):
            self.tick()
            if kind == "user":
                v = self.call_user(target, vals)
                if v is not Undefined:
                    yield v, env2
                continue
            if target == "time.now_ns":
                yield self.now_ns, env2
                continue
            try:
                v = BUILTINS[target](*vals)
            except Undefined:
                continue
            except (TypeError, ValueError, KeyError, IndexError, AttributeError,
                    OverflowError, re.error, ZeroDivisionError):
                continue
            yield v, env2

    # ---------------------------------------------------------- refs
    def _eval_ref(self, head, parts, env, ctx):
        if head[0] == "var":
            name = head[1]
            if name in env and env[name] is not UNBOUND:
                yield from self._eval_parts(env[name], parts, env, ctx)
                return
            if name in env or name == "_":
                raise RegoEvalError("var %s is unsafe" % name)
            if name == "input":
                yield from self._eval_parts(self.input, parts, env, ctx)
                return
            if name == "data":
                yield from self.eval_virtual((), parts, env)
                return
            if name in ctx.imports:
                root, path = ctx.imports[name]
                if root == "input":
                    yield from self._eval_parts(self.input,
                                                [("scalar", p) for p in path] + parts,
                                                env, ctx)
                else:
                    yield from self.eval_virtual(path, parts, env, ctx)
                return
            if ctx.package + (name,) in self.p.rule_paths:
                yield from self.eval_virtual(ctx.package + (name,), parts, env, ctx)
                return
            raise RegoEvalError("var %s is unsafe" % name)
        for v, env2 in self.eval_term(head, env, ctx):
            yield from self._eval_parts(v, parts, env2, ctx)

    def eval_virtual(self, path, parts, env, ctx=None):
        ctx = ctx or ModuleCtx("<query>")
        ctx.package = ctx.package or ()
        while True:
            if path in self.p.rule_paths:
                v = self.rule_value(path)
                if v is Undefined:
                    return
                yield from self._eval_parts(v, parts, env, ctx)
                return
            if path not in self.p.namespaces:
                v = self.p.data
                for p in path:
                    if isinstance(v, dict) and p in v:
                        v = v[p]
                    else:
                        return
                yield from self._eval_parts(v, parts, env, ctx)
                return
            if not parts:
                yield self.build_namespace(path), env
                return
            p = parts[0]
            if p[0] == "scalar" and isinstance(p[1], str):
                path = path + (p[1],)
                parts = parts[1:]
                continue
            if p[0] == "var" and self.is_unbound(p[1], env, ctx):
                yield from self._eval_parts(self.build_namespace(path), parts, env, ctx)
                return
            for kv, env2 in self.eval_term(p, env, ctx):
                if isinstance(kv, str):
                    yield from self.eval_virtual(path + (kv,), parts[1:], env2, ctx)
            return

    def build_namespace(self, path):
        base = self.p.data
        for p in path:
            base = base.get(p) if isinstance(base, dict) else None
        out = dict(base) if isinstance(base, dict) else {}
        n = len(path)
        for rp in self.p.rule_paths:
            if len(rp) == n + 1 and rp[:n] == path:
                if self.p.rule_kind(rp) == "func":
                    continue
                v = self.rule_value(rp)
                if v is not Undefined:
                    out[rp[-1]] = v
        for ns in self.p.namespaces:
            if len(ns) == n + 1 and ns[:n] == path:
                out[ns[-1]] = self.build_namespace(ns)
        return out

    def _eval_parts(self, value, parts, env, ctx, i=0):
        if i >= len(parts):
            yield value, env
            return
        p = parts[i]
        if p[0] == "var" and self.is_unbound(p[1], env, ctx):
            for k, child in self._members(value):
                if p[1] == "_":
                    env2 = env
                else:
                    env2 = dict(env)
                    env2[p[1]] = k
                yield from self._eval_parts(child, parts, env2, ctx, i + 1)
            return
        if p[0] in ("array", "object") and self.has_unbound(p, env, ctx):
            for k, child in self._members(value):
                for env2 in self.unify(p, k, env, ctx):
                    yield from self._eval_parts(child, parts, env2, ctx, i + 1)
            return
        for k, env2 in self.eval_term(p, env, ctx):
            found, child = _index(value, k)
            if found:
                yield from self._eval_parts(child, parts, env2, ctx, i + 1)


def _index(value, k):
    if isinstance(value, dict):
        if _hashable(k) and k in value:
            return True, value[k]
        return False, None
    if isinstance(value, (list, tuple)):
        if is_num(k) and float(k).is_integer() and 0 <= int(k) < len(value):
            return True, value[int(k)]
        return False, None
    if isinstance(value, RegoSet):
        if k in value:
            return True, k
        return False, None
    return False, None
