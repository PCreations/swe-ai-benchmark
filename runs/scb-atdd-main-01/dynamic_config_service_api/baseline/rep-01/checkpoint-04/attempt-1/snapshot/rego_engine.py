"""A small, deterministic, pure-Python interpreter for a practical subset of Rego.

Supports v0 and v1 syntax: packages, imports, complete/partial set/partial
object rules, functions, defaults, else chains, `some`, `some .. in`, `every`,
`not`, comprehensions, unification, arithmetic/comparison/set operators and a
selection of pure built-in functions.  Non-deterministic or I/O built-ins
(http.send, net.*, opa.runtime, rand.*, ...) are rejected at compile time.
"""

import json
import math
import re
import time


class RegoError(Exception):
    """Compile (parse/load) error."""

    def __init__(self, message, line=None, module=None):
        super().__init__(message)
        self.message = message
        self.line = line
        self.module = module


class EvalError(Exception):
    pass


class EvalTimeout(Exception):
    pass


class _Undef(object):
    __slots__ = ()

    def __repr__(self):
        return "UNDEF"


UNDEF = _Undef()


class _Unbound(object):
    __slots__ = ()


UNBOUND = _Unbound()

# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------


class RSet(object):
    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.items[vkey(v)] = v

    def add(self, v):
        self.items[vkey(v)] = v

    def __contains__(self, v):
        return vkey(v) in self.items

    def __len__(self):
        return len(self.items)

    def values(self):
        return [self.items[k] for k in sorted(self.items)]


def vkey(v):
    if v is None:
        return (0,)
    if v is True or v is False:
        return (1, v)
    if isinstance(v, (int, float)):
        return (2, v)
    if isinstance(v, str):
        return (3, v)
    if isinstance(v, list):
        return (4, tuple(vkey(x) for x in v))
    if isinstance(v, dict):
        return (5, tuple(sorted((vkey(k), vkey(x)) for k, x in v.items())))
    if isinstance(v, RSet):
        return (6, tuple(sorted(v.items)))
    raise EvalError("unsupported value")


def to_json(v):
    if isinstance(v, RSet):
        return [to_json(x) for x in v.values()]
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            out[k if isinstance(k, str) else json.dumps(to_json(k), sort_keys=True)] = to_json(x)
        return out
    return v


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, RSet):
        return "set"
    return "unknown"


def norm_num(x):
    if isinstance(x, float) and math.isfinite(x) and x.is_integer() and abs(x) < 2 ** 53:
        return int(x)
    return x


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

_OPS2 = (":=", "==", "!=", "<=", ">=")
_OPS1 = "<>=+-*/%|&[](){},.;:"
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUM_RE = re.compile(r"[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?")
KEYWORDS = {"package", "import", "default", "not", "some", "every", "with", "as",
            "if", "contains", "in", "else", "true", "false", "null"}


class Tok(object):
    __slots__ = ("kind", "val", "line")

    def __init__(self, kind, val, line):
        self.kind = kind
        self.val = val
        self.line = line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


def tokenize(src):
    toks = []
    i, n, line = 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            toks.append(Tok("nl", None, line))
            line += 1
            i += 1
        elif c in " \t\r\f\v":
            i += 1
        elif c == "#":
            while i < n and src[i] != "\n":
                i += 1
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 1
                if j < n and src[j] == "\n":
                    raise RegoError("unterminated string", line)
                j += 1
            if j >= n:
                raise RegoError("unterminated string", line)
            try:
                s = json.loads(src[i:j + 1])
            except ValueError:
                raise RegoError("invalid string literal", line)
            toks.append(Tok("str", s, line))
            i = j + 1
        elif c == "`":
            j = src.find("`", i + 1)
            if j < 0:
                raise RegoError("unterminated raw string", line)
            s = src[i + 1:j]
            toks.append(Tok("str", s, line))
            line += s.count("\n")
            i = j + 1
        elif c.isdigit():
            m = _NUM_RE.match(src, i)
            text = m.group(0)
            val = float(text) if ("." in text or "e" in text or "E" in text) else int(text)
            toks.append(Tok("num", norm_num(val), line))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = _IDENT_RE.match(src, i)
            toks.append(Tok("ident", m.group(0), line))
            i = m.end()
        elif src[i:i + 2] in _OPS2:
            toks.append(Tok("op", src[i:i + 2], line))
            i += 2
        elif c in _OPS1:
            toks.append(Tok("op", c, line))
            i += 1
        else:
            raise RegoError("unexpected character %r" % c, line)
    toks.append(Tok("eof", None, line))
    return toks


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
# Term AST (tuples):
#   ("scalar", v) ("var", name) ("ref", head, [("dot", s) | ("br", term)])
#   ("array", [t]) ("object", [(k, v)]) ("set", [t])
#   ("arraycomp", t, body) ("setcomp", t, body) ("objcomp", k, v, body)
#   ("call", [parts], [args]) ("binop", op, l, r) ("neg", t)
#   ("unify", l, r) ("assign", l, r)
# Literal: ("expr", term) ("not", literal) ("some", [names])
#   ("somein", keyterm|None, valterm, coll) ("every", k|None, v, coll, body)


class RuleDef(object):
    def __init__(self, kind, name, key, args, alts, ctx, line):
        self.kind = kind   # complete | set | object | func
        self.name = name
        self.key = key     # term for set/object rules
        self.args = args   # list of terms for functions
        self.alts = alts   # list of (value_term, body) (else chain)
        self.ctx = ctx
        self.line = line


class ModuleCtx(object):
    def __init__(self, pkg, imports):
        self.pkg = pkg
        self.imports = imports  # alias -> list of path parts (first is 'data' or 'input')


TRUE_TERM = ("scalar", True)


class Parser(object):
    def __init__(self, src, module_name):
        self.toks = tokenize(src)
        self.i = 0
        self.module = module_name

    # -- helpers
    def peek(self, off=0):
        return self.toks[min(self.i + off, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_op(self, v, off=0):
        t = self.peek(off)
        return t.kind == "op" and t.val == v

    def is_kw(self, v, off=0):
        t = self.peek(off)
        return t.kind == "ident" and t.val == v

    def err(self, msg):
        raise RegoError(msg, self.peek().line, self.module)

    def expect_op(self, v):
        if not self.is_op(v):
            self.err("expected %r" % v)
        return self.next()

    def skip_nl(self):
        while self.peek().kind == "nl":
            self.i += 1

    def skip_seps(self):
        while self.peek().kind == "nl" or self.is_op(";"):
            self.i += 1

    def ident(self):
        t = self.peek()
        if t.kind != "ident":
            self.err("expected identifier")
        self.i += 1
        return t.val

    # -- module
    def parse_module(self):
        self.skip_seps()
        if not self.is_kw("package"):
            self.err("module must start with a package declaration")
        self.next()
        pkg = self.parse_path()
        if pkg and pkg[0] == "data":
            pkg = pkg[1:]
        if not pkg:
            self.err("invalid package path")
        imports = {}
        rules = []
        self.skip_seps()
        while self.is_kw("import"):
            self.next()
            path = self.parse_path()
            alias = None
            if self.is_kw("as"):
                self.next()
                alias = self.ident()
            if path[0] in ("future", "rego"):
                pass
            elif path[0] in ("data", "input"):
                imports[alias or path[-1]] = path
            else:
                self.err("invalid import path")
            self.skip_seps()
        ctx = ModuleCtx(tuple(pkg), imports)
        while self.peek().kind != "eof":
            rules.extend(self.parse_rule(ctx))
            self.skip_seps()
        return ctx, rules

    def parse_path(self):
        parts = [self.ident()]
        while True:
            if self.is_op("."):
                self.next()
                parts.append(self.ident())
            elif self.is_op("[") and self.peek(1).kind == "str" and self.is_op("]", 2):
                self.next()
                parts.append(self.next().val)
                self.next()
            else:
                break
        return parts

    def parse_rule(self, ctx):
        line = self.peek().line
        if self.is_kw("default"):
            self.next()
            name = self.ident()
            if self.is_op("(") :
                self.err("default functions are not supported")
            if not (self.is_op("=") or self.is_op(":=")):
                self.err("expected = after default rule name")
            self.next()
            val = self.parse_or()
            return [RuleDef("default", name, None, None, [(val, [])], ctx, line)]
        name = self.ident()
        if name in KEYWORDS:
            self.err("unexpected keyword %r" % name)
        kind, key, args, value = "complete", None, None, TRUE_TERM
        if self.is_op("("):
            self.next()
            args = self.parse_list(")")
            kind = "func"
            if self.is_op("=") or self.is_op(":="):
                self.next()
                value = self.parse_or()
        elif self.is_op("["):
            self.next()
            self.skip_nl()
            key = self.parse_expr()
            self.skip_nl()
            self.expect_op("]")
            if self.is_op("=") or self.is_op(":="):
                self.next()
                value = self.parse_or()
                kind = "object"
            else:
                kind = "set"
        elif self.is_kw("contains"):
            self.next()
            key = self.parse_or()
            kind = "set"
        elif self.is_op("=") or self.is_op(":="):
            self.next()
            value = self.parse_or()
        elif self.is_op(".") :
            self.err("multi-level rule heads are not supported")
        body = self.parse_rule_body(require=False)
        alts = [(value, body)]
        defs = []
        while True:
            save = self.i
            self.skip_nl()
            if self.is_kw("else"):
                if kind not in ("complete", "func"):
                    self.err("else is only allowed on complete rules and functions")
                self.next()
                ev = TRUE_TERM
                if self.is_op("=") or self.is_op(":="):
                    self.next()
                    ev = self.parse_or()
                alts.append((ev, self.parse_rule_body(require=False)))
            elif self.is_op("{") and body is not None and kind != "func" and False:
                pass
            else:
                self.i = save
                break
        defs.append(RuleDef(kind, name, key, args, alts, ctx, line))
        return defs

    def parse_rule_body(self, require):
        has_if = False
        if self.is_kw("if"):
            self.next()
            has_if = True
        if self.is_op("{"):
            # A '{' directly after a head is always a body.
            self.next()
            return self.parse_body("}")
        if has_if:
            return [self.parse_literal()]
        if require:
            self.err("expected rule body")
        return []

    def parse_body(self, closer):
        lits = []
        self.skip_seps()
        while not self.is_op(closer):
            if self.peek().kind == "eof":
                self.err("unexpected end of input in body")
            lits.append(self.parse_literal())
            if not (self.peek().kind == "nl" or self.is_op(";") or self.is_op(closer)):
                self.err("unexpected token %r" % (self.peek().val,))
            self.skip_seps()
        self.next()
        return lits

    def parse_literal(self):
        if self.is_kw("not"):
            self.next()
            return ("not", self.parse_literal())
        if self.is_kw("some"):
            self.next()
            terms = [self.parse_postfix_only()]
            while self.is_op(","):
                self.next()
                terms.append(self.parse_postfix_only())
            if self.is_kw("in"):
                self.next()
                coll = self.parse_rel()
                if len(terms) == 1:
                    return self._with(("somein", None, terms[0], coll))
                if len(terms) == 2:
                    return self._with(("somein", terms[0], terms[1], coll))
                self.err("too many terms in some..in")
            names = []
            for t in terms:
                if t[0] != "var":
                    self.err("some must declare variables")
                names.append(t[1])
            return ("some", names)
        if self.is_kw("every"):
            self.next()
            a = self.ident()
            b = None
            if self.is_op(","):
                self.next()
                b = self.ident()
            if not self.is_kw("in"):
                self.err("expected in")
            self.next()
            coll = self.parse_rel()
            self.expect_op("{")
            body = self.parse_body("}")
            if b is None:
                return ("every", None, ("var", a), coll, body)
            return ("every", ("var", a), ("var", b), coll, body)
        return self._with(("expr", self.parse_expr()))

    def _with(self, lit):
        if self.is_kw("with"):
            self.err("'with' modifiers are not supported")
        return lit

    def parse_postfix_only(self):
        return self.parse_postfix()

    def parse_list(self, closer):
        items = []
        self.skip_nl()
        while not self.is_op(closer):
            items.append(self.parse_or())
            self.skip_nl()
            if self.is_op(","):
                self.next()
                self.skip_nl()
            elif not self.is_op(closer):
                self.err("expected , or %s" % closer)
        self.next()
        return items

    # -- expressions
    def parse_expr(self):
        left = self.parse_or()
        if self.is_op(":=") or self.is_op("="):
            op = self.next().val
            self.skip_nl()
            right = self.parse_or()
            return ("assign" if op == ":=" else "unify", left, right)
        return left

    def _binary(self, sub, ops):
        left = sub()
        while self.peek().kind == "op" and self.peek().val in ops:
            op = self.next().val
            self.skip_nl()
            left = ("binop", op, left, sub())
        return left

    def parse_or(self):
        return self._binary(self.parse_and, ("|",))

    def parse_and(self):
        return self._binary(self.parse_in, ("&",))

    def parse_in(self):
        left = self.parse_rel()
        while self.is_kw("in"):
            self.next()
            left = ("binop", "in", left, self.parse_rel())
        return left

    def parse_rel(self):
        left = self.parse_add()
        while self.peek().kind == "op" and self.peek().val in ("==", "!=", "<", "<=", ">", ">="):
            op = self.next().val
            self.skip_nl()
            left = ("binop", op, left, self.parse_add())
        return left

    def parse_add(self):
        return self._binary(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary(self.parse_unary, ("*", "/", "%"))

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            t = self.parse_unary()
            if t[0] == "scalar" and is_num(t[1]):
                return ("scalar", -t[1])
            return ("neg", t)
        return self.parse_postfix()

    def parse_postfix(self):
        t = self.parse_primary()
        segs = []
        while True:
            if self.is_op("."):
                self.next()
                segs.append(("dot", self.ident()))
            elif self.is_op("["):
                self.next()
                self.skip_nl()
                e = self.parse_or()
                self.skip_nl()
                self.expect_op("]")
                segs.append(("br", e))
            elif self.is_op("(") and t[0] == "var" and all(s[0] == "dot" for s in segs):
                self.next()
                args = self.parse_list(")")
                parts = [t[1]] + [s[1] for s in segs]
                t, segs = ("call", parts, args), []
            else:
                break
        if segs:
            return ("ref", t, segs)
        return t

    def parse_primary(self):
        t = self.peek()
        if t.kind == "num" or t.kind == "str":
            self.next()
            return ("scalar", t.val)
        if t.kind == "ident":
            if t.val in ("true", "false"):
                self.next()
                return ("scalar", t.val == "true")
            if t.val == "null":
                self.next()
                return ("scalar", None)
            if t.val in KEYWORDS:
                self.err("unexpected keyword %r" % t.val)
            self.next()
            return ("var", t.val)
        if t.kind == "op":
            if t.val == "(":
                self.next()
                self.skip_nl()
                e = self.parse_or()
                self.skip_nl()
                self.expect_op(")")
                return e
            if t.val == "[":
                self.next()
                self.skip_nl()
                if self.is_op("]"):
                    self.next()
                    return ("array", [])
                first = self.parse_and()
                self.skip_nl()
                if self.is_op("|"):
                    self.next()
                    return ("arraycomp", first, self.parse_body("]"))
                items = [first]
                while self.is_op(","):
                    self.next()
                    self.skip_nl()
                    if self.is_op("]"):
                        break
                    items.append(self.parse_or())
                    self.skip_nl()
                self.expect_op("]")
                return ("array", items)
            if t.val == "{":
                self.next()
                self.skip_nl()
                if self.is_op("}"):
                    self.next()
                    return ("object", [])
                first = self.parse_and()
                self.skip_nl()
                if self.is_op(":"):
                    self.next()
                    self.skip_nl()
                    val = self.parse_and()
                    self.skip_nl()
                    if self.is_op("|"):
                        self.next()
                        return ("objcomp", first, val, self.parse_body("}"))
                    pairs = [(first, val)]
                    while self.is_op(","):
                        self.next()
                        self.skip_nl()
                        if self.is_op("}"):
                            break
                        k = self.parse_or()
                        self.skip_nl()
                        self.expect_op(":")
                        self.skip_nl()
                        pairs.append((k, self.parse_or()))
                        self.skip_nl()
                    self.expect_op("}")
                    return ("object", pairs)
                if self.is_op("|"):
                    self.next()
                    return ("setcomp", first, self.parse_body("}"))
                items = [first]
                while self.is_op(","):
                    self.next()
                    self.skip_nl()
                    if self.is_op("}"):
                        break
                    items.append(self.parse_or())
                    self.skip_nl()
                self.expect_op("}")
                return ("set", items)
        self.err("unexpected token %r" % (t.val,))


# ---------------------------------------------------------------------------
# Built-ins
# ---------------------------------------------------------------------------

FORBIDDEN_PREFIXES = ("http.", "net.", "opa.", "rand.", "io.", "uuid.", "crypto.x509.",
                      "providers.", "time.now", "rego.")
FORBIDDEN_NAMES = {"http.send", "opa.runtime", "time.now_ns", "trace_file"}


def _fmt_v(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if is_num(v):
        v = norm_num(v)
        return repr(v) if isinstance(v, float) else str(v)
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


_FMT_RE = re.compile(r"%([-+ #0]*)(\d+)?(?:\.(\d+))?([a-zA-Z%])")


def b_sprintf(fmt, args):
    if not isinstance(fmt, str) or not isinstance(args, list):
        return UNDEF
    out = []
    idx = [0]

    def repl(m):
        flags, width, prec, verb = m.groups()
        if verb == "%":
            return "%"
        if idx[0] >= len(args):
            return "%!" + verb + "(MISSING)"
        a = args[idx[0]]
        idx[0] += 1
        if verb in ("d", "i") and is_num(a):
            s = str(int(a))
        elif verb in ("f", "F", "e", "g") and is_num(a):
            s = ("%" + ("." + prec if prec is not None else "") + verb) % a
        elif verb == "q" and isinstance(a, str):
            s = json.dumps(a, ensure_ascii=False)
        elif verb == "t" and isinstance(a, bool):
            s = "true" if a else "false"
        elif verb == "x" and is_num(a):
            s = "%x" % int(a)
        else:
            s = _fmt_v(a)
        if width:
            s = s.ljust(int(width)) if "-" in flags else s.rjust(int(width))
        return s

    out.append(_FMT_RE.sub(repl, fmt))
    return "".join(out)


def _coll(v):
    if isinstance(v, RSet):
        return v.values()
    if isinstance(v, list):
        return v
    return None


def _nums(v):
    c = _coll(v)
    if c is None or not all(is_num(x) for x in c):
        return None
    return c


def b_count(v):
    if isinstance(v, (list, dict, RSet, str)):
        return len(v)
    return UNDEF


def _req(pred, *vals):
    return all(pred(v) for v in vals)


def _str(v):
    return isinstance(v, str)


def b_object_get(obj, key, default):
    if not isinstance(obj, dict):
        return UNDEF
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and is_num(k) and 0 <= int(k) < len(cur):
                cur = cur[int(k)]
            else:
                return default
        return cur
    try:
        return obj.get(key, default)
    except TypeError:
        return default


def _union_obj(a, b):
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _union_obj(out[k], v)
        else:
            out[k] = v
    return out


def _round(x):
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _parse_rfc3339(s):
    import datetime
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$", s)
    if not m:
        return UNDEF
    y, mo, d, h, mi, se = (int(x) for x in m.groups()[:6])
    frac = m.group(7) or ""
    ns = int((frac[1:] + "000000000")[:9]) if frac else 0
    tz = m.group(8)
    off = 0
    if tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        off = sign * (int(tz[1:3]) * 3600 + int(tz[4:6]) * 60)
    dt = datetime.datetime(y, mo, d, h, mi, se, tzinfo=datetime.timezone.utc)
    secs = int(dt.timestamp()) - off
    return secs * 1000000000 + ns


def _regex(pattern, s):
    if not _str(pattern) or not _str(s):
        return UNDEF
    return re.search(pattern, s) is not None


def _set_union(s):
    if not isinstance(s, RSet):
        return UNDEF
    out = RSet()
    for x in s.values():
        if not isinstance(x, RSet):
            return UNDEF
        for y in x.values():
            out.add(y)
    return out


def _set_inter(s):
    if not isinstance(s, RSet):
        return UNDEF
    vals = s.values()
    if not vals:
        return RSet()
    if not all(isinstance(x, RSet) for x in vals):
        return UNDEF
    keys = set(vals[0].items)
    for x in vals[1:]:
        keys &= set(x.items)
    return RSet(vals[0].items[k] for k in keys)


def _to_number(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return 1 if v else 0
    if v is None:
        return 0
    if isinstance(v, str):
        try:
            return norm_num(float(v)) if any(c in v for c in ".eE") else int(v)
        except ValueError:
            return UNDEF
    return UNDEF


def _json_unmarshal(s):
    try:
        return json.loads(s)
    except (ValueError, TypeError):
        return UNDEF


def _keys(o):
    if isinstance(o, dict):
        return RSet(o.keys())
    return UNDEF


def _obj_remove(o, ks):
    if not isinstance(o, dict):
        return UNDEF
    ks = _coll(ks) if not isinstance(ks, dict) else list(ks.keys())
    if ks is None:
        return UNDEF
    out = dict(o)
    for k in ks:
        out.pop(k, None) if isinstance(k, str) else None
    return out


def _obj_filter(o, ks):
    if not isinstance(o, dict):
        return UNDEF
    ks = _coll(ks) if not isinstance(ks, dict) else list(ks.keys())
    if ks is None:
        return UNDEF
    return {k: o[k] for k in ks if isinstance(k, str) and k in o}


def _split(s, d):
    if not _str(s) or not _str(d):
        return UNDEF
    return s.split(d) if d else list(s)


def _substring(s, start, length):
    if not _str(s) or not is_num(start) or not is_num(length):
        return UNDEF
    start = int(start)
    if start < 0:
        return UNDEF
    if length < 0:
        return s[start:]
    return s[start:start + int(length)]


def _array_slice(a, i, j):
    if not isinstance(a, list) or not is_num(i) or not is_num(j):
        return UNDEF
    i, j = max(0, int(i)), min(len(a), int(j))
    return a[i:j] if i <= j else []


def _numbers_range(a, b):
    if not is_num(a) or not is_num(b):
        return UNDEF
    a, b = int(a), int(b)
    return list(range(a, b + 1)) if a <= b else list(range(a, b - 1, -1))


def _walk_paths(v, path, out):
    out.append([list(path), v])
    if isinstance(v, dict):
        for k in sorted(v):
            _walk_paths(v[k], path + [k], out)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _walk_paths(x, path + [i], out)


def _glob_match(pattern, delims, s):
    if not _str(pattern) or not _str(s):
        return UNDEF
    if delims is None:
        delims = ["."]
    if not isinstance(delims, list):
        return UNDEF
    sep = "".join(re.escape(d) for d in delims if isinstance(d, str))
    notsep = "[^%s]" % sep if sep else "."
    rx, i = "", 0
    while i < len(pattern):
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                rx += ".*"
                i += 2
                continue
            rx += notsep + "*"
        elif c == "?":
            rx += notsep
        else:
            rx += re.escape(c)
        i += 1
    return re.fullmatch(rx, s) is not None


def _all(c):
    c = _coll(c)
    return UNDEF if c is None else all(x is True for x in c)


def _any(c):
    c = _coll(c)
    return UNDEF if c is None else any(x is True for x in c)


def _concat(d, c):
    c = _coll(c)
    if not _str(d) or c is None or not all(_str(x) for x in c):
        return UNDEF
    return d.join(c)


def _sort(c):
    c = _coll(c)
    if c is None:
        return UNDEF
    return sorted(c, key=vkey)


def _minmax(c, fn):
    c = _coll(c)
    if not c:
        return UNDEF
    return fn(c, key=vkey)


def _sum(c):
    c = _nums(c)
    return UNDEF if c is None else norm_num(sum(c))


def _product(c):
    c = _nums(c)
    if c is None:
        return UNDEF
    p = 1
    for x in c:
        p *= x
    return norm_num(p)


BUILTINS = {
    "count": (1, b_count),
    "sum": (1, _sum),
    "product": (1, _product),
    "max": (1, lambda c: _minmax(c, max)),
    "min": (1, lambda c: _minmax(c, min)),
    "sort": (1, _sort),
    "all": (1, _all),
    "any": (1, _any),
    "concat": (2, _concat),
    "contains": (2, lambda s, x: (x in s) if _req(_str, s, x) else UNDEF),
    "startswith": (2, lambda s, x: s.startswith(x) if _req(_str, s, x) else UNDEF),
    "endswith": (2, lambda s, x: s.endswith(x) if _req(_str, s, x) else UNDEF),
    "lower": (1, lambda s: s.lower() if _str(s) else UNDEF),
    "upper": (1, lambda s: s.upper() if _str(s) else UNDEF),
    "split": (2, _split),
    "replace": (3, lambda s, a, b: s.replace(a, b) if _req(_str, s, a, b) else UNDEF),
    "strings.replace_n": (2, lambda m, s: UNDEF if not (isinstance(m, dict) and _str(s)) else
                          _replace_n(m, s)),
    "trim": (2, lambda s, c: s.strip(c) if _req(_str, s, c) else UNDEF),
    "trim_left": (2, lambda s, c: s.lstrip(c) if _req(_str, s, c) else UNDEF),
    "trim_right": (2, lambda s, c: s.rstrip(c) if _req(_str, s, c) else UNDEF),
    "trim_space": (1, lambda s: s.strip() if _str(s) else UNDEF),
    "trim_prefix": (2, lambda s, p: (s[len(p):] if s.startswith(p) else s) if _req(_str, s, p) else UNDEF),
    "trim_suffix": (2, lambda s, p: (s[:-len(p)] if p and s.endswith(p) else s) if _req(_str, s, p) else UNDEF),
    "indexof": (2, lambda s, x: s.find(x) if _req(_str, s, x) else UNDEF),
    "substring": (3, _substring),
    "sprintf": (2, b_sprintf),
    "format_int": (2, lambda n, b: _format_int(n, b)),
    "to_number": (1, _to_number),
    "abs": (1, lambda x: abs(x) if is_num(x) else UNDEF),
    "round": (1, lambda x: _round(x) if is_num(x) else UNDEF),
    "ceil": (1, lambda x: int(math.ceil(x)) if is_num(x) else UNDEF),
    "floor": (1, lambda x: int(math.floor(x)) if is_num(x) else UNDEF),
    "is_string": (1, lambda v: isinstance(v, str)),
    "is_number": (1, is_num),
    "is_boolean": (1, lambda v: isinstance(v, bool)),
    "is_array": (1, lambda v: isinstance(v, list)),
    "is_object": (1, lambda v: isinstance(v, dict)),
    "is_set": (1, lambda v: isinstance(v, RSet)),
    "is_null": (1, lambda v: v is None),
    "type_name": (1, type_name),
    "array.concat": (2, lambda a, b: a + b if isinstance(a, list) and isinstance(b, list) else UNDEF),
    "array.slice": (3, _array_slice),
    "array.reverse": (1, lambda a: a[::-1] if isinstance(a, list) else UNDEF),
    "object.get": (3, b_object_get),
    "object.keys": (1, _keys),
    "object.remove": (2, _obj_remove),
    "object.filter": (2, _obj_filter),
    "object.union": (2, lambda a, b: _union_obj(a, b) if isinstance(a, dict) and isinstance(b, dict) else UNDEF),
    "union": (1, _set_union),
    "intersection": (1, _set_inter),
    "regex.match": (2, _regex),
    "re_match": (2, _regex),
    "glob.match": (3, _glob_match),
    "json.marshal": (1, lambda v: json.dumps(to_json(v), sort_keys=True, separators=(",", ":"))),
    "json.unmarshal": (1, _json_unmarshal),
    "time.parse_rfc3339_ns": (1, lambda s: _parse_rfc3339(s) if _str(s) else UNDEF),
    "numbers.range": (2, _numbers_range),
    "walk_paths": (1, None),
    "strings.reverse": (1, lambda s: s[::-1] if _str(s) else UNDEF),
    "print": (-1, lambda *a: True),
    "set": (0, lambda: RSet()),
    "cast_array": (1, lambda v: list(_coll(v)) if _coll(v) is not None else UNDEF),
    "cast_set": (1, lambda v: RSet(_coll(v)) if _coll(v) is not None else UNDEF),
    "units.parse_bytes": (1, lambda s: _parse_bytes(s)),
}
del BUILTINS["walk_paths"]


def _replace_n(m, s):
    for k in sorted(m):
        if not _str(m[k]):
            return UNDEF
        s = s.replace(k, m[k])
    return s


def _format_int(n, b):
    if not is_num(n) or b not in (2, 8, 10, 16):
        return UNDEF
    n = int(math.floor(n)) if n >= 0 else -int(math.floor(-n))
    neg = n < 0
    n = abs(n)
    s = {2: "{:b}", 8: "{:o}", 10: "{:d}", 16: "{:x}"}[b].format(n)
    return "-" + s if neg else s


def _parse_bytes(s):
    if not _str(s):
        return UNDEF
    m = re.fullmatch(r"\s*([0-9.]+)\s*([a-zA-Z]*)\s*", s)
    if not m:
        return UNDEF
    units = {"": 1, "b": 1, "k": 1000, "kb": 1000, "ki": 1024, "kib": 1024, "m": 10 ** 6,
             "mb": 10 ** 6, "mi": 2 ** 20, "mib": 2 ** 20, "g": 10 ** 9, "gb": 10 ** 9,
             "gi": 2 ** 30, "gib": 2 ** 30}
    u = m.group(2).lower()
    if u not in units:
        return UNDEF
    return int(float(m.group(1)) * units[u])


def is_forbidden(name):
    return name in FORBIDDEN_NAMES or any(name.startswith(p) for p in FORBIDDEN_PREFIXES)


# ---------------------------------------------------------------------------
# Compiled bundle
# ---------------------------------------------------------------------------


class RuleSet(object):
    def __init__(self, name, kind):
        self.name = name
        self.kind = kind
        self.defs = []
        self.default = None  # term


class Package(object):
    def __init__(self, path):
        self.path = path
        self.rules = {}


class CompiledBundle(object):
    def __init__(self, modules, data):
        self.data = data if isinstance(data, dict) else {}
        self.packages = {}
        for mname in sorted(modules):
            src = modules[mname]
            ctx, defs = Parser(src, mname).parse_module()
            pkg = self.packages.setdefault(ctx.pkg, Package(ctx.pkg))
            for d in defs:
                rs = pkg.rules.get(d.name)
                if d.kind == "default":
                    if rs is None:
                        rs = pkg.rules[d.name] = RuleSet(d.name, "complete")
                    if rs.kind != "complete":
                        raise RegoError("default on non-complete rule %s" % d.name, d.line, mname)
                    if rs.default is not None:
                        raise RegoError("multiple default rules for %s" % d.name, d.line, mname)
                    rs.default = d.alts[0][0]
                    continue
                if rs is None:
                    rs = pkg.rules[d.name] = RuleSet(d.name, d.kind)
                if rs.kind != d.kind:
                    raise RegoError("conflicting rule types for %s" % d.name, d.line, mname)
                if d.kind == "func" and rs.defs and len(rs.defs[0].args) != len(d.args):
                    raise RegoError("conflicting arity for function %s" % d.name, d.line, mname)
                rs.defs.append(d)
        self._check()

    # -- static checks: function calls must be known & safe
    def _check(self):
        for pkg in self.packages.values():
            for rs in pkg.rules.values():
                for d in rs.defs:
                    terms = []
                    if d.key is not None:
                        terms.append(d.key)
                    for a in d.args or []:
                        terms.append(a)
                    for val, body in d.alts:
                        terms.append(val)
                        for lit in body:
                            terms.append(lit)
                    for t in terms:
                        self._walk(t, d)
                if rs.default is not None:
                    self._walk(rs.default, None)

    def _walk(self, node, d):
        if isinstance(node, tuple):
            if node and node[0] == "call":
                self.resolve_call(node[1], d.ctx if d else None, check=True, line=d.line if d else None)
            for x in node:
                self._walk(x, d)
        elif isinstance(node, list):
            for x in node:
                self._walk(x, d)

    def resolve_call(self, parts, ctx, check=False, line=None):
        """Return ("user", pkg, name) or ("builtin", name)."""
        if ctx is not None:
            if len(parts) == 1:
                rs = self.packages[ctx.pkg].rules.get(parts[0])
                if rs is not None and rs.kind == "func":
                    return ("user", ctx.pkg, parts[0])
            if parts[0] in ctx.imports and len(parts) > 1:
                parts = list(ctx.imports[parts[0]]) + list(parts[1:])
        if parts[0] == "data" and len(parts) >= 3:
            pkg = tuple(parts[1:-1])
            p = self.packages.get(pkg)
            if p is not None and parts[-1] in p.rules and p.rules[parts[-1]].kind == "func":
                return ("user", pkg, parts[-1])
            if check:
                raise RegoError("undefined function %s" % ".".join(parts), line)
            raise EvalError("undefined function %s" % ".".join(parts))
        name = ".".join(parts)
        if is_forbidden(name):
            raise RegoError("built-in %s is not allowed (I/O or non-deterministic)" % name, line)
        if name not in BUILTINS:
            if check:
                raise RegoError("undefined function %s" % name, line)
            raise EvalError("undefined function %s" % name)
        return ("builtin", name)


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------


class DataNode(object):
    __slots__ = ("path",)

    def __init__(self, path):
        self.path = path


class Evaluator(object):
    def __init__(self, bundle, input_doc, deadline=None):
        self.b = bundle
        self.input = input_doc
        self.deadline = deadline
        self.cache = {}
        self.fcache = {}
        self.inprogress = set()
        self.ticks = 0

    def tick(self):
        self.ticks += 1
        if self.deadline is not None and (self.ticks & 63) == 0:
            if time.monotonic() > self.deadline:
                raise EvalTimeout()

    # -- data tree
    def _static(self, path):
        cur = self.b.data
        for p in path:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return UNDEF
        return cur

    def _has_pkg_under(self, path):
        n = len(path)
        return any(p[:n] == path for p in self.b.packages)

    def index_data(self, node, key):
        if not isinstance(key, str):
            return UNDEF
        path = node.path + (key,)
        pkg = self.b.packages.get(node.path)
        if pkg is not None and key in pkg.rules:
            rs = pkg.rules[key]
            if rs.kind == "func":
                raise EvalError("function used as value")
            return self.rule_value(node.path, key)
        if self._has_pkg_under(path):
            return DataNode(path)
        return self._static(path)

    def materialize(self, v):
        if not isinstance(v, DataNode):
            return v
        path = v.path
        st = self._static(path)
        out = dict(st) if isinstance(st, dict) else {}
        pkg = self.b.packages.get(path)
        if pkg is not None:
            for name in sorted(pkg.rules):
                if pkg.rules[name].kind == "func":
                    continue
                rv = self.rule_value(path, name)
                if rv is not UNDEF:
                    out[name] = rv
        n = len(path)
        children = sorted(set(p[n] for p in self.b.packages if len(p) > n and p[:n] == path))
        for c in children:
            out[c] = self.materialize(DataNode(path + (c,)))
        return out

    # -- rules
    def rule_value(self, pkgpath, name):
        key = (pkgpath, name)
        if key in self.cache:
            return self.cache[key]
        if key in self.inprogress:
            raise EvalError("recursion detected in rule %s" % name)
        self.inprogress.add(key)
        try:
            rs = self.b.packages[pkgpath].rules[name]
            if rs.kind == "set":
                result = RSet()
                for d in rs.defs:
                    for env in self.eval_body(d.alts[0][1], {}, d.ctx):
                        for k, _ in self.eval_term(d.key, env, d.ctx):
                            result.add(k)
            elif rs.kind == "object":
                result = {}
                for d in rs.defs:
                    for env in self.eval_body(d.alts[0][1], {}, d.ctx):
                        for k, e2 in self.eval_term(d.key, env, d.ctx):
                            for v, _ in self.eval_term(d.alts[0][0], e2, d.ctx):
                                if k in result and vkey(result[k]) != vkey(v):
                                    raise EvalError("object keys must be unique in rule %s" % name)
                                result[k] = v
            else:
                values = {}
                for d in rs.defs:
                    self._eval_alts(d, {}, values)
                if len(values) > 1:
                    raise EvalError("complete rule %s produced conflicting values" % name)
                if values:
                    result = list(values.values())[0]
                elif rs.default is not None:
                    result = UNDEF
                    for v, _ in self.eval_term(rs.default, {}, None):
                        result = v
                        break
                else:
                    result = UNDEF
        finally:
            self.inprogress.discard(key)
        self.cache[key] = result
        return result

    def _eval_alts(self, d, env0, values):
        for val_term, body in d.alts:
            got = False
            for env in self.eval_body(body, env0, d.ctx):
                for v, _ in self.eval_term(val_term, env, d.ctx):
                    values[vkey(v)] = v
                    got = True
            if got:
                return

    def call_user(self, pkgpath, name, args):
        ck = (pkgpath, name, tuple(vkey(a) for a in args))
        if ck in self.fcache:
            return self.fcache[ck]
        if ck in self.inprogress:
            raise EvalError("recursion detected in function %s" % name)
        self.inprogress.add(ck)
        try:
            rs = self.b.packages[pkgpath].rules[name]
            values = {}
            for d in rs.defs:
                if len(d.args) != len(args):
                    raise EvalError("wrong number of arguments for %s" % name)
                for env in self._bind_args(d.args, args, 0, {}, d.ctx):
                    self._eval_alts(d, env, values)
            if len(values) > 1:
                raise EvalError("function %s produced conflicting outputs" % name)
            result = list(values.values())[0] if values else UNDEF
        finally:
            self.inprogress.discard(ck)
        self.fcache[ck] = result
        return result

    def _bind_args(self, pats, vals, i, env, ctx):
        if i == len(pats):
            yield env
            return
        p = pats[i]
        if p[0] == "var":
            e2 = env
            if p[1] != "_":
                if p[1] in env and env[p[1]] is not UNBOUND:
                    if vkey(env[p[1]]) != vkey(vals[i]):
                        return
                else:
                    e2 = dict(env)
                    e2[p[1]] = vals[i]
            for e3 in self._bind_args(pats, vals, i + 1, e2, ctx):
                yield e3
            return
        for e2 in self.unify_pattern(p, vals[i], env, ctx, local=True):
            for e3 in self._bind_args(pats, vals, i + 1, e2, ctx):
                yield e3

    # -- variables
    def is_global(self, name, ctx):
        if name in ("input", "data"):
            return True
        if ctx is None:
            return False
        if name in ctx.imports:
            return True
        return name in self.b.packages[ctx.pkg].rules

    def is_unbound(self, t, env, ctx):
        if t[0] != "var":
            return False
        name = t[1]
        if name == "_":
            return True
        if name in env:
            return env[name] is UNBOUND
        return not self.is_global(name, ctx)

    def has_unbound(self, t, env, ctx):
        k = t[0]
        if k == "var":
            return self.is_unbound(t, env, ctx)
        if k in ("array", "set"):
            return any(self.has_unbound(x, env, ctx) for x in t[1])
        if k == "object":
            return any(self.has_unbound(v, env, ctx) for _, v in t[1])
        return False

    def lookup_var(self, name, env, ctx):
        """Return the value of a global/bound var (may be DataNode), or UNDEF."""
        if name in env and env[name] is not UNBOUND:
            return env[name]
        if name == "input":
            return self.input if self.input is not None else UNDEF
        if name == "data":
            return DataNode(())
        if ctx is not None:
            pkg = self.b.packages[ctx.pkg]
            if name in pkg.rules:
                if pkg.rules[name].kind == "func":
                    raise EvalError("function %s used as value" % name)
                return self.rule_value(ctx.pkg, name)
            if name in ctx.imports:
                path = ctx.imports[name]
                cur = self.input if path[0] == "input" else DataNode(())
                for p in path[1:]:
                    cur = self.index(cur, p)
                    if cur is UNDEF:
                        return UNDEF
                return cur
        raise EvalError("var %s is unsafe" % name)

    # -- indexing
    def index(self, val, key):
        if isinstance(val, DataNode):
            return self.index_data(val, key)
        if isinstance(val, dict):
            try:
                return val.get(key, UNDEF) if not isinstance(key, (list, dict, RSet)) else UNDEF
            except TypeError:
                return UNDEF
        if isinstance(val, list):
            if is_num(key) and float(key).is_integer() and 0 <= key < len(val):
                return val[int(key)]
            return UNDEF
        if isinstance(val, RSet):
            try:
                return key if key in val else UNDEF
            except EvalError:
                return UNDEF
        return UNDEF

    def items(self, val):
        val = self.materialize(val)
        if isinstance(val, dict):
            return [(k, val[k]) for k in sorted(val, key=vkey)]
        if isinstance(val, list):
            return list(enumerate(val))
        if isinstance(val, RSet):
            return [(x, x) for x in val.values()]
        return []

    # -- term evaluation: yields (value, env)
    def eval_term(self, t, env, ctx):
        k = t[0]
        if k == "scalar":
            yield t[1], env
        elif k == "var":
            if t[1] == "_" or (t[1] in env and env[t[1]] is UNBOUND):
                raise EvalError("var %s is unsafe" % t[1])
            v = self.lookup_var(t[1], env, ctx)
            if v is not UNDEF:
                yield self.materialize(v), env
        elif k == "ref":
            for x in self.eval_ref(t, env, ctx):
                yield x
        elif k == "array":
            for vals, e2 in self._eval_list(t[1], 0, env, ctx):
                yield list(vals), e2
        elif k == "set":
            for vals, e2 in self._eval_list(t[1], 0, env, ctx):
                yield RSet(vals), e2
        elif k == "object":
            flat = []
            for kt, vt in t[1]:
                flat.append(kt)
                flat.append(vt)
            for vals, e2 in self._eval_list(flat, 0, env, ctx):
                obj = {}
                ok = True
                for i in range(0, len(vals), 2):
                    key = vals[i]
                    if isinstance(key, (list, dict, RSet)):
                        key = json.dumps(to_json(key), sort_keys=True)
                    obj[key] = vals[i + 1]
                if ok:
                    yield obj, e2
        elif k == "arraycomp":
            out = []
            for e2 in self.eval_body(t[2], env, ctx):
                for v, _ in self.eval_term(t[1], e2, ctx):
                    out.append(v)
            yield out, env
        elif k == "setcomp":
            out = RSet()
            for e2 in self.eval_body(t[2], env, ctx):
                for v, _ in self.eval_term(t[1], e2, ctx):
                    out.add(v)
            yield out, env
        elif k == "objcomp":
            out = {}
            for e2 in self.eval_body(t[3], env, ctx):
                for kv, e3 in self.eval_term(t[1], e2, ctx):
                    for vv, _ in self.eval_term(t[2], e3, ctx):
                        if kv in out and vkey(out[kv]) != vkey(vv):
                            raise EvalError("object comprehension produced conflicting keys")
                        out[kv] = vv
            yield out, env
        elif k == "call":
            target = self.b.resolve_call(t[1], ctx)
            for vals, e2 in self._eval_list(t[2], 0, env, ctx):
                if target[0] == "user":
                    r = self.call_user(target[1], target[2], vals)
                else:
                    arity, fn = BUILTINS[target[1]]
                    if arity >= 0 and arity != len(vals):
                        raise EvalError("%s expects %d arguments" % (target[1], arity))
                    try:
                        r = fn(*vals)
                    except (TypeError, ValueError, ZeroDivisionError, OverflowError,
                            re.error, KeyError, IndexError, AttributeError):
                        r = UNDEF
                    if r is not UNDEF:
                        r = norm_num(r) if is_num(r) else r
                if r is not UNDEF:
                    yield r, e2
        elif k == "binop":
            for a, e1 in self.eval_term(t[2], env, ctx):
                for b, e2 in self.eval_term(t[3], e1, ctx):
                    r = binop(t[1], a, b)
                    if r is not UNDEF:
                        yield r, e2
        elif k == "neg":
            for a, e1 in self.eval_term(t[1], env, ctx):
                if is_num(a):
                    yield -a, e1
        elif k in ("unify", "assign"):
            # used as a term (e.g. in a comprehension body position) -> boolean
            for e2 in self.eval_lit(("expr", t), env, ctx):
                yield True, e2
        else:
            raise EvalError("unsupported term %s" % k)

    def _eval_list(self, terms, i, env, ctx):
        if i == len(terms):
            yield [], env
            return
        for v, e2 in self.eval_term(terms[i], env, ctx):
            for rest, e3 in self._eval_list(terms, i + 1, e2, ctx):
                yield [v] + rest, e3

    def eval_ref(self, t, env, ctx):
        head, segs = t[1], t[2]
        if head[0] == "var":
            if head[1] == "_" or (head[1] in env and env[head[1]] is UNBOUND):
                raise EvalError("var %s is unsafe" % head[1])
            base = self.lookup_var(head[1], env, ctx)
            if base is UNDEF:
                return
            bases = [(base, env)]
        else:
            bases = self.eval_term(head, env, ctx)
        for b, e in bases:
            for x in self._walk(b, segs, 0, e, ctx):
                yield x

    def _walk(self, val, segs, i, env, ctx):
        self.tick()
        if i == len(segs):
            yield self.materialize(val), env
            return
        kind, s = segs[i]
        if kind == "dot":
            child = self.index(val, s)
            if child is not UNDEF:
                for x in self._walk(child, segs, i + 1, env, ctx):
                    yield x
            return
        if self.is_unbound(s, env, ctx):
            for key, child in self.items(val):
                if s[1] == "_":
                    e2 = env
                else:
                    e2 = dict(env)
                    e2[s[1]] = key
                for x in self._walk(child, segs, i + 1, e2, ctx):
                    yield x
            return
        if self.has_unbound(s, env, ctx):
            for key, child in self.items(val):
                for e2 in self.unify_pattern(s, key, env, ctx):
                    for x in self._walk(child, segs, i + 1, e2, ctx):
                        yield x
            return
        for key, e2 in self.eval_term(s, env, ctx):
            child = self.index(val, key)
            if child is not UNDEF:
                for x in self._walk(child, segs, i + 1, e2, ctx):
                    yield x

    # -- unification
    def unify_pattern(self, pat, value, env, ctx, local=False):
        k = pat[0]
        if k == "var":
            if pat[1] == "_":
                yield env
                return
            if self.is_unbound(pat, env, ctx) or (local and pat[1] not in env):
                e2 = dict(env)
                e2[pat[1]] = value
                yield e2
                return
        if k == "array" and self.has_unbound(pat, env, ctx):
            if not isinstance(value, list) or len(value) != len(pat[1]):
                return
            for e2 in self._unify_seq(pat[1], value, 0, env, ctx):
                yield e2
            return
        if k == "object" and self.has_unbound(pat, env, ctx):
            if not isinstance(value, dict) or len(value) != len(pat[1]):
                return
            keys = []
            for kt, _ in pat[1]:
                kv = None
                for v, _ in self.eval_term(kt, env, ctx):
                    kv = v
                    break
                if kv is None or kv not in value:
                    return
                keys.append(kv)
            for e2 in self._unify_seq([vt for _, vt in pat[1]], [value[x] for x in keys], 0, env, ctx):
                yield e2
            return
        for v, e2 in self.eval_term(pat, env, ctx):
            if vkey(v) == vkey(value):
                yield e2

    def _unify_seq(self, pats, vals, i, env, ctx):
        if i == len(pats):
            yield env
            return
        for e2 in self.unify_pattern(pats[i], vals[i], env, ctx):
            for e3 in self._unify_seq(pats, vals, i + 1, e2, ctx):
                yield e3

    def unify_terms(self, a, b, env, ctx):
        if self.has_unbound(a, env, ctx):
            if self.has_unbound(b, env, ctx):
                if a[0] == "array" and b[0] == "array" and len(a[1]) == len(b[1]):
                    for e2 in self._unify_pairs(a[1], b[1], 0, env, ctx):
                        yield e2
                    return
                raise EvalError("unification of two unbound terms is unsafe")
            for v, e2 in self.eval_term(b, env, ctx):
                for e3 in self.unify_pattern(a, v, e2, ctx):
                    yield e3
            return
        for v, e2 in self.eval_term(a, env, ctx):
            for e3 in self.unify_pattern(b, v, e2, ctx):
                yield e3

    def _unify_pairs(self, xs, ys, i, env, ctx):
        if i == len(xs):
            yield env
            return
        for e2 in self.unify_terms(xs[i], ys[i], env, ctx):
            for e3 in self._unify_pairs(xs, ys, i + 1, e2, ctx):
                yield e3

    # -- bodies
    def eval_body(self, lits, env, ctx, i=0):
        if i == len(lits):
            yield env
            return
        self.tick()
        for e2 in self.eval_lit(lits[i], env, ctx):
            for e3 in self.eval_body(lits, e2, ctx, i + 1):
                yield e3

    def eval_lit(self, lit, env, ctx):
        k = lit[0]
        if k == "not":
            for _ in self.eval_lit(lit[1], env, ctx):
                return
            yield env
            return
        if k == "some":
            e2 = dict(env)
            for n in lit[1]:
                e2[n] = UNBOUND
            yield e2
            return
        if k == "somein":
            _, kt, vt, coll = lit
            e0 = dict(env)
            for pat in (kt, vt):
                if pat is not None:
                    for n in _vars_in(pat):
                        if n not in env or env[n] is UNBOUND:
                            e0[n] = UNBOUND
            for c, e1 in self.eval_term(coll, e0, ctx):
                for key, val in self.items(c):
                    if kt is None:
                        for e2 in self.unify_pattern(vt, val, e1, ctx):
                            yield e2
                    else:
                        for e2 in self.unify_pattern(kt, key, e1, ctx):
                            for e3 in self.unify_pattern(vt, val, e2, ctx):
                                yield e3
            return
        if k == "every":
            _, kt, vt, coll, body = lit
            for c, e1 in self.eval_term(coll, env, ctx):
                for key, val in self.items(c):
                    e2 = dict(e1)
                    if kt is not None:
                        e2[kt[1]] = key
                    e2[vt[1]] = val
                    ok = False
                    for _ in self.eval_body(body, e2, ctx):
                        ok = True
                        break
                    if not ok:
                        return
                yield e1
            return
        expr = lit[1]
        if expr[0] == "assign":
            lhs = expr[1]
            for v, e1 in self.eval_term(expr[2], env, ctx):
                e1 = dict(e1)
                for n in _vars_in(lhs):
                    e1[n] = UNBOUND
                for e2 in self.unify_pattern(lhs, v, e1, ctx):
                    yield e2
            return
        if expr[0] == "unify":
            for e2 in self.unify_terms(expr[1], expr[2], env, ctx):
                yield e2
            return
        if expr[0] == "binop" and expr[1] == "in" and self.has_unbound(expr[2], env, ctx):
            for c, e1 in self.eval_term(expr[3], env, ctx):
                for _, val in self.items(c):
                    for e2 in self.unify_pattern(expr[2], val, e1, ctx):
                        yield e2
            return
        for v, e2 in self.eval_term(expr, env, ctx):
            if v is not False:
                yield e2


def _vars_in(t):
    out = []
    if t[0] == "var":
        if t[1] != "_":
            out.append(t[1])
    elif t[0] in ("array", "set"):
        for x in t[1]:
            out.extend(_vars_in(x))
    elif t[0] == "object":
        for _, x in t[1]:
            out.extend(_vars_in(x))
    return out


def binop(op, a, b):
    if op == "==":
        return vkey(a) == vkey(b)
    if op == "!=":
        return vkey(a) != vkey(b)
    if op in ("<", "<=", ">", ">="):
        ka, kb = vkey(a), vkey(b)
        if op == "<":
            return ka < kb
        if op == "<=":
            return ka <= kb
        if op == ">":
            return ka > kb
        return ka >= kb
    if op == "in":
        if isinstance(b, RSet):
            return a in b
        if isinstance(b, list):
            ka = vkey(a)
            return any(vkey(x) == ka for x in b)
        if isinstance(b, dict):
            ka = vkey(a)
            return any(vkey(x) == ka for x in b.values())
        return False
    if isinstance(a, RSet) and isinstance(b, RSet):
        if op == "|":
            return RSet(a.values() + b.values())
        if op == "&":
            return RSet(a.items[k] for k in a.items if k in b.items)
        if op == "-":
            return RSet(a.items[k] for k in a.items if k not in b.items)
        return UNDEF
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return UNDEF
    if not (is_num(a) and is_num(b)):
        return UNDEF
    if op == "+":
        return norm_num(a + b)
    if op == "-":
        return norm_num(a - b)
    if op == "*":
        return norm_num(a * b)
    if op == "/":
        if b == 0:
            return UNDEF
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        return norm_num(a / b)
    if op == "%":
        if b == 0 or not (float(a).is_integer() and float(b).is_integer()):
            return UNDEF
        a, b = int(a), int(b)
        r = abs(a) % abs(b)
        return -r if a < 0 else r
    return UNDEF


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def compile_bundle(modules, data):
    return CompiledBundle(modules, data)


def evaluate_entrypoints(bundle, input_doc, pkg=("guardrails",), names=("deny", "warn"),
                         deadline=None):
    """Return {name: value-as-json or UNDEF}."""
    ev = Evaluator(bundle, input_doc, deadline)
    out = {}
    p = bundle.packages.get(pkg)
    for n in names:
        if p is None or n not in p.rules:
            out[n] = UNDEF
            continue
        if p.rules[n].kind == "func":
            raise EvalError("entrypoint %s is a function" % n)
        v = ev.rule_value(pkg, n)
        out[n] = v
    return out
