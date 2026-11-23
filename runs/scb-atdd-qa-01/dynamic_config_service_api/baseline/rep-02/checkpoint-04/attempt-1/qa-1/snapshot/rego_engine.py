"""Minimal deterministic Rego interpreter (pure Python).

Supports the commonly used subset of Rego: packages, imports, complete /
partial-set / partial-object rules, functions, defaults, else chains,
`some`, `some .. in`, `every`, `not`, comprehensions, refs with iteration,
unification / assignment, arithmetic, set operators and a set of pure
builtins.  No I/O builtins are provided; bundles referencing them are
rejected at compile time.
"""
import json
import math
import re
import time

__all__ = ["RegoError", "EvalTimeout", "compile_bundle", "Bundle", "to_json"]


class RegoError(Exception):
    pass


class EvalTimeout(Exception):
    pass


class _Undef(object):
    def __repr__(self):
        return "UNDEF"


UNDEF = _Undef()
UNBOUND = object()

FORBIDDEN_PREFIXES = ("http.", "net.", "opa.", "io.", "rego.", "os.", "file.")
KEYWORDS = {"package", "import", "default", "not", "some", "every", "in",
            "if", "contains", "else", "with", "as", "true", "false", "null"}


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

class RSet(object):
    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.add(v)

    def add(self, v):
        self.items.setdefault(freeze(v), v)

    def __contains__(self, v):
        return freeze(v) in self.items

    def __iter__(self):
        for k in sorted(self.items):
            yield self.items[k]

    def __len__(self):
        return len(self.items)


def freeze(v):
    if v is None:
        return (0,)
    if isinstance(v, bool):
        return (1, v)
    if isinstance(v, (int, float)):
        return (2, v)
    if isinstance(v, str):
        return (3, v)
    if isinstance(v, list):
        return (4, tuple(freeze(x) for x in v))
    if isinstance(v, dict):
        return (5, tuple(sorted((freeze(k), freeze(x)) for k, x in v.items())))
    if isinstance(v, RSet):
        return (6, tuple(sorted(v.items)))
    if isinstance(v, LazyData):
        return freeze(v.materialize())
    raise RegoError("unsupported value type")


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def norm_num(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e16:
        return int(v)
    return v


def to_json(v):
    if isinstance(v, LazyData):
        v = v.materialize()
    if isinstance(v, RSet):
        return [to_json(x) for x in v]
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if not isinstance(k, str):
                k = json.dumps(to_json(k), sort_keys=True, separators=(",", ":"))
            out[k] = to_json(x)
        return out
    return norm_num(v)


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
    if isinstance(v, (dict, LazyData)):
        return "object"
    if isinstance(v, RSet):
        return "set"
    return "unknown"


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
 (?P<ws>[ \t\r\f]+)
|(?P<comment>\#[^\n]*)
|(?P<nl>\n)
|(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
|(?P<str>"(?:[^"\\\n]|\\.)*")
|(?P<raw>`[^`]*`)
|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)
|(?P<op>:=|==|!=|<=|>=|[<>=+\-*/%|&{}\[\]().,;:])
""", re.X)


def tokenize(src):
    toks = []
    pos = 0
    line = 1
    n = len(src)
    while pos < n:
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise RegoError("line %d: unexpected character %r" % (line, src[pos]))
        kind = m.lastgroup
        text = m.group(kind)
        pos = m.end()
        if kind in ("ws", "comment"):
            continue
        if kind == "nl":
            toks.append(("nl", "\n", line))
            line += 1
            continue
        if kind == "num":
            val = float(text) if any(c in text for c in ".eE") else int(text)
            toks.append(("const", norm_num(val), line))
        elif kind == "str":
            try:
                toks.append(("const", json.loads(text), line))
            except ValueError:
                raise RegoError("line %d: invalid string literal" % line)
        elif kind == "raw":
            toks.append(("const", text[1:-1], line))
            line += text.count("\n")
        elif kind == "ident":
            toks.append(("ident", text, line))
        else:
            toks.append(("op", text, line))
    toks.append(("eof", None, line))
    return toks


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Rule(object):
    def __init__(self, pkg, name, kind, module):
        self.pkg = pkg
        self.name = name
        self.kind = kind          # complete | set | object | function | default
        self.module = module
        self.key = None
        self.value = ("const", True)
        self.body = []
        self.args = []
        self.elses = []           # [(value_node, body)]


class Module(object):
    def __init__(self, filename):
        self.filename = filename
        self.pkg = ()
        self.aliases = {}
        self.rules = []


class Parser(object):
    def __init__(self, src, filename):
        self.toks = tokenize(src)
        self.pos = 0
        self.nl_skip = [False]
        self.mod = Module(filename)

    # token helpers
    def _skip(self):
        if self.nl_skip[-1]:
            while self.toks[self.pos][0] == "nl":
                self.pos += 1

    def peek(self):
        self._skip()
        return self.toks[self.pos]

    def peek_raw(self):
        return self.toks[self.pos]

    def next(self):
        self._skip()
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def is_op(self, op):
        t = self.peek()
        return t[0] == "op" and t[1] == op

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "ident" and t[1] == kw

    def expect_op(self, op):
        t = self.next()
        if t[0] != "op" or t[1] != op:
            raise RegoError("line %d: expected %r, got %r" % (t[2], op, t[1]))
        return t

    def expect_ident(self):
        t = self.next()
        if t[0] != "ident":
            raise RegoError("line %d: expected identifier, got %r" % (t[2], t[1]))
        return t[1]

    def skip_nl(self):
        while self.toks[self.pos][0] == "nl" or (
                self.toks[self.pos][0] == "op" and self.toks[self.pos][1] == ";"):
            self.pos += 1

    def err(self, msg):
        t = self.toks[self.pos]
        return RegoError("line %d: %s" % (t[2], msg))

    # module
    def parse_module(self):
        self.skip_nl()
        if not self.is_kw("package"):
            raise self.err("module must start with a package declaration")
        self.next()
        self.mod.pkg = tuple(self.parse_path())
        self.end_stmt()
        while True:
            self.skip_nl()
            t = self.peek()
            if t[0] == "eof":
                break
            if t[0] == "ident" and t[1] == "import":
                self.next()
                self.parse_import()
            else:
                self.parse_rule()
            self.end_stmt()
        return self.mod

    def end_stmt(self):
        t = self.peek_raw()
        if t[0] in ("nl", "eof") or (t[0] == "op" and t[1] == ";"):
            return
        raise self.err("unexpected token %r" % (t[1],))

    def parse_path(self):
        parts = [self.expect_ident()]
        while True:
            t = self.peek_raw()
            if t[0] == "op" and t[1] == ".":
                self.next()
                parts.append(self.expect_ident())
            elif t[0] == "op" and t[1] == "[":
                self.next()
                c = self.next()
                if c[0] != "const" or not isinstance(c[1], str):
                    raise self.err("invalid path segment")
                parts.append(c[1])
                self.expect_op("]")
            else:
                return parts

    def parse_import(self):
        parts = self.parse_path()
        alias = None
        if self.peek_raw()[0] == "ident" and self.peek_raw()[1] == "as":
            self.next()
            alias = self.expect_ident()
        if parts[0] in ("future", "rego"):
            return
        if parts[0] not in ("data", "input"):
            raise self.err("unsupported import %s" % ".".join(parts))
        if alias is None:
            if len(parts) == 1:
                return
            alias = parts[-1]
        node = ("ref", ("var", parts[0]), [("dot", p) for p in parts[1:]])
        if len(parts) == 1:
            node = ("var", parts[0])
        self.mod.aliases[alias] = node

    def parse_rule(self):
        pkg = self.mod.pkg
        if self.is_kw("default"):
            self.next()
            name = self.expect_ident()
            t = self.next()
            if t[0] != "op" or t[1] not in ("=", ":="):
                raise self.err("expected = in default rule")
            r = Rule(pkg, name, "default", self.mod)
            r.value = self.parse_or()
            self.mod.rules.append(r)
            return
        name = self.expect_ident()
        if name in KEYWORDS:
            raise self.err("unexpected keyword %r" % name)
        r = Rule(pkg, name, "complete", self.mod)
        t = self.peek_raw()
        if t[0] == "op" and t[1] == "(":
            self.next()
            self.nl_skip.append(True)
            r.kind = "function"
            while not self.is_op(")"):
                r.args.append(self.parse_or())
                if self.is_op(","):
                    self.next()
            self.nl_skip.pop()
            self.expect_op(")")
        elif t[0] == "op" and t[1] == "[":
            self.next()
            self.nl_skip.append(True)
            r.key = self.parse_or()
            self.nl_skip.pop()
            self.expect_op("]")
            r.kind = "set"
        elif t[0] == "ident" and t[1] == "contains":
            self.next()
            r.key = self.parse_or()
            r.kind = "set"
        if self.is_op("=") or self.is_op(":="):
            self.next()
            if r.kind == "set":
                r.kind = "object"
            r.value = self.parse_or()
        r.body = self.parse_rule_body()
        while True:
            save = self.pos
            while self.toks[self.pos][0] == "nl":
                self.pos += 1
            if self.is_kw("else"):
                self.next()
                val = ("const", True)
                if self.is_op("=") or self.is_op(":="):
                    self.next()
                    val = self.parse_or()
                r.elses.append((val, self.parse_rule_body()))
            else:
                self.pos = save
                break
        self.mod.rules.append(r)

    def parse_rule_body(self):
        t = self.peek_raw()
        if t[0] == "ident" and t[1] == "if":
            self.next()
            if self.peek_raw()[0] == "op" and self.peek_raw()[1] == "{":
                self.next()
                body = self.parse_body("}")
                self.expect_op("}")
                return body
            return [self.parse_literal()]
        if t[0] == "op" and t[1] == "{":
            self.next()
            body = self.parse_body("}")
            self.expect_op("}")
            return body
        return []

    def parse_body(self, closer):
        self.nl_skip.append(False)
        lits = []
        while True:
            self.skip_nl()
            t = self.peek_raw()
            if t[0] == "op" and t[1] == closer:
                break
            if t[0] == "eof":
                raise self.err("unterminated body")
            lits.append(self.parse_literal())
            t = self.peek_raw()
            if not (t[0] == "nl" or (t[0] == "op" and t[1] in (";", closer))):
                raise self.err("unexpected token %r" % (t[1],))
        self.nl_skip.pop()
        return lits

    def parse_literal(self):
        t = self.peek()
        if t[0] == "ident" and t[1] == "some":
            self.next()
            items = [self.parse_add()]
            while self.is_op(","):
                self.next()
                items.append(self.parse_add())
            if self.is_kw("in"):
                self.next()
                coll = self.parse_add()
                if len(items) == 1:
                    return ("some_in", None, items[0], coll)
                if len(items) == 2:
                    return ("some_in", items[0], items[1], coll)
                raise self.err("invalid some declaration")
            names = []
            for it in items:
                if it[0] != "var":
                    raise self.err("some expects variable names")
                names.append(it[1])
            return ("some", names)
        if t[0] == "ident" and t[1] == "not":
            self.next()
            return ("not", self.parse_literal())
        if t[0] == "ident" and t[1] == "every":
            self.next()
            a = self.parse_add()
            k = None
            if self.is_op(","):
                self.next()
                k, a = a, self.parse_add()
            if not self.is_kw("in"):
                raise self.err("expected in")
            self.next()
            coll = self.parse_add()
            self.expect_op("{")
            body = self.parse_body("}")
            self.expect_op("}")
            return ("every", k, a, coll, body)
        expr = self.parse_expr()
        if self.peek_raw()[0] == "ident" and self.peek_raw()[1] == "with":
            raise self.err("'with' is not supported")
        return ("expr", expr)

    def parse_expr(self):
        left = self.parse_or()
        if self.is_op(":="):
            self.next()
            return ("assign", left, self.parse_or())
        if self.is_op("="):
            self.next()
            return ("unify", left, self.parse_or())
        return left

    def parse_or(self, no_bar=False):
        left = self.parse_and()
        while not no_bar and self.is_op("|"):
            self.next()
            left = ("bin", "|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_in()
        while self.is_op("&"):
            self.next()
            left = ("bin", "&", left, self.parse_in())
        return left

    def parse_in(self):
        left = self.parse_cmp()
        while self.is_kw("in"):
            self.next()
            left = ("in", left, self.parse_cmp())
        return left

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t[0] == "op" and t[1] in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            return ("bin", t[1], left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("+", "-"):
                self.next()
                left = ("bin", t[1], left, self.parse_mul())
            else:
                return left

    def parse_mul(self):
        left = self.parse_unary()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("*", "/", "%"):
                self.next()
                left = ("bin", t[1], left, self.parse_unary())
            else:
                return left

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            t = self.peek()
            if t[0] == "const" and is_num(t[1]):
                self.next()
                return ("const", -t[1])
            return ("bin", "-", ("const", 0), self.parse_unary())
        return self.parse_postfix(self.parse_primary())

    def parse_postfix(self, node):
        ops = []
        while True:
            t = self.peek_raw()
            if t[0] == "op" and t[1] == ".":
                self.next()
                ops.append(("dot", self.expect_ident()))
            elif t[0] == "op" and t[1] == "[":
                self.next()
                self.nl_skip.append(True)
                idx = self.parse_or()
                self.nl_skip.pop()
                self.expect_op("]")
                ops.append(("idx", idx))
            else:
                break
        if not ops:
            return node
        if node[0] == "ref":
            return ("ref", node[1], node[2] + ops)
        return ("ref", node, ops)

    def parse_args(self):
        self.expect_op("(")
        self.nl_skip.append(True)
        args = []
        while not self.is_op(")"):
            args.append(self.parse_or())
            if self.is_op(","):
                self.next()
            elif not self.is_op(")"):
                raise self.err("expected , or )")
        self.nl_skip.pop()
        self.expect_op(")")
        return args

    def parse_primary(self):
        t = self.next()
        kind, val = t[0], t[1]
        if kind == "const":
            return ("const", val)
        if kind == "ident":
            if val == "true":
                return ("const", True)
            if val == "false":
                return ("const", False)
            if val == "null":
                return ("const", None)
            if val in KEYWORDS and val not in ("contains",):
                raise RegoError("line %d: unexpected keyword %r" % (t[2], val))
            # function call with dotted name?
            parts = [val]
            save = self.pos
            while (self.peek_raw()[0] == "op" and self.peek_raw()[1] == "."
                   and self.toks[self.pos + 1][0] == "ident"):
                self.pos += 1
                parts.append(self.toks[self.pos][1])
                self.pos += 1
            nt = self.peek_raw()
            if nt[0] == "op" and nt[1] == "(":
                if parts == ["set"]:
                    self.parse_args()
                    return ("set", [])
                args = self.parse_args()
                if parts[0] in self.mod.aliases:
                    alias = self.mod.aliases[parts[0]]
                    prefix = _ref_path(alias)
                    if prefix is not None:
                        parts = prefix + parts[1:]
                return ("call", tuple(parts), args)
            self.pos = save
            if val in self.mod.aliases:
                return self.mod.aliases[val]
            return ("var", val)
        if kind == "op" and val == "(":
            self.nl_skip.append(True)
            e = self.parse_expr()
            self.nl_skip.pop()
            self.expect_op(")")
            return e
        if kind == "op" and val == "[":
            self.nl_skip.append(True)
            if self.is_op("]"):
                self.nl_skip.pop()
                self.next()
                return ("array", [])
            first = self.parse_or(no_bar=True)
            if self.is_op("|"):
                self.next()
                body = self.parse_body("]")
                self.nl_skip.pop()
                self.expect_op("]")
                return ("arraycomp", first, body)
            items = [first]
            while self.is_op(","):
                self.next()
                if self.is_op("]"):
                    break
                items.append(self.parse_or())
            self.nl_skip.pop()
            self.expect_op("]")
            return ("array", items)
        if kind == "op" and val == "{":
            self.nl_skip.append(True)
            if self.is_op("}"):
                self.nl_skip.pop()
                self.next()
                return ("object", [])
            first = self.parse_or(no_bar=True)
            if self.is_op(":"):
                self.next()
                fv = self.parse_or(no_bar=True)
                if self.is_op("|"):
                    self.next()
                    body = self.parse_body("}")
                    self.nl_skip.pop()
                    self.expect_op("}")
                    return ("objcomp", first, fv, body)
                pairs = [(first, fv)]
                while self.is_op(","):
                    self.next()
                    if self.is_op("}"):
                        break
                    k = self.parse_or()
                    self.expect_op(":")
                    pairs.append((k, self.parse_or()))
                self.nl_skip.pop()
                self.expect_op("}")
                return ("object", pairs)
            if self.is_op("|"):
                self.next()
                body = self.parse_body("}")
                self.nl_skip.pop()
                self.expect_op("}")
                return ("setcomp", first, body)
            items = [first]
            while self.is_op(","):
                self.next()
                if self.is_op("}"):
                    break
                items.append(self.parse_or())
            self.nl_skip.pop()
            self.expect_op("}")
            return ("set", items)
        raise RegoError("line %d: unexpected token %r" % (t[2], val))


def _ref_path(node):
    if node[0] == "var":
        return [node[1]]
    if node[0] == "ref" and node[1][0] == "var" and all(o[0] == "dot" for o in node[2]):
        return [node[1][1]] + [o[1] for o in node[2]]
    return None


# --------------------------------------------------------------------------
# Builtins
# --------------------------------------------------------------------------

def _fmt_value(v, verb="v"):
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if verb == "q" else v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if is_num(v):
        if verb == "d":
            return str(int(v))
        if verb == "f":
            return "%f" % v
        return str(norm_num(v))
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def _sprintf(fmt, args):
    if not isinstance(fmt, str) or not isinstance(args, list):
        return UNDEF
    out = []
    it = iter(args)
    i = 0
    while i < len(fmt):
        c = fmt[i]
        if c == "%" and i + 1 < len(fmt):
            j = i + 1
            while j < len(fmt) and fmt[j] in "+-#0 .123456789":
                j += 1
            verb = fmt[j] if j < len(fmt) else "v"
            if verb == "%":
                out.append("%")
            else:
                try:
                    out.append(_fmt_value(next(it), verb))
                except StopIteration:
                    out.append("%!" + verb + "(MISSING)")
            i = j + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _need(*checks):
    for ok in checks:
        if not ok:
            raise _BuiltinTypeError()


class _BuiltinTypeError(Exception):
    pass


def _count(x):
    _need(isinstance(x, (list, dict, RSet, str)))
    return len(x)


def _coll_vals(x):
    _need(isinstance(x, (list, RSet)))
    return list(x)


def _sum(x):
    vals = _coll_vals(x)
    _need(all(is_num(v) for v in vals))
    return norm_num(sum(vals))


def _max(x):
    vals = _coll_vals(x)
    if not vals:
        return UNDEF
    return max(vals, key=freeze)


def _min(x):
    vals = _coll_vals(x)
    if not vals:
        return UNDEF
    return min(vals, key=freeze)


def _strs(*xs):
    _need(all(isinstance(x, str) for x in xs))


def _concat(sep, xs):
    vals = _coll_vals(xs)
    _need(isinstance(sep, str) and all(isinstance(v, str) for v in vals))
    return sep.join(vals)


def _object_get(obj, key, default):
    _need(isinstance(obj, dict))
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and is_num(k) and 0 <= k < len(cur) and int(k) == k:
                cur = cur[int(k)]
            else:
                return default
        return cur
    return obj.get(key, default) if key in obj else default


def _union_objs(a, b):
    _need(isinstance(a, dict) and isinstance(b, dict))
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _union_objs(out[k], v)
        else:
            out[k] = v
    return out


def _to_number(x):
    if x is None:
        return 0
    if isinstance(x, bool):
        return 1 if x else 0
    if is_num(x):
        return x
    _need(isinstance(x, str))
    try:
        return norm_num(float(x)) if any(c in x for c in ".eE") else int(x)
    except ValueError:
        raise _BuiltinTypeError()


def _set_union(xs):
    out = RSet()
    for s in _coll_vals(xs):
        _need(isinstance(s, RSet))
        for v in s:
            out.add(v)
    return out


def _set_inter(xs):
    sets = _coll_vals(xs)
    if not sets:
        return RSet()
    out = RSet(sets[0])
    for s in sets[1:]:
        out = RSet(v for v in out if v in s)
    return out


def _round(x):
    _need(is_num(x))
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _parse_rfc3339(s):
    import datetime
    _strs(s)
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)[Tt](\d\d):(\d\d):(\d\d)(\.\d+)?"
                 r"(Z|z|[+-]\d\d:\d\d)$", s)
    _need(m is not None)
    y, mo, d, h, mi, se = (int(m.group(i)) for i in range(1, 7))
    frac = m.group(7) or ""
    tz = m.group(8)
    dt = datetime.datetime(y, mo, d, h, mi, se, tzinfo=datetime.timezone.utc)
    secs = int((dt - datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)).total_seconds())
    if tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        secs -= sign * (int(tz[1:3]) * 3600 + int(tz[4:6]) * 60)
    ns = int((frac[1:] + "000000000")[:9]) if frac else 0
    return secs * 1000000000 + ns


BUILTINS = {
    "count": _count,
    "sum": _sum,
    "max": _max,
    "min": _min,
    "product": lambda x: norm_num(math.prod(_coll_vals(x))) if hasattr(math, "prod") else UNDEF,
    "sort": lambda x: sorted(_coll_vals(x), key=freeze),
    "concat": _concat,
    "sprintf": _sprintf,
    "format_int": lambda n, b: (_need(is_num(n) and b in (2, 8, 10, 16)),
                                {2: "{:b}", 8: "{:o}", 10: "{:d}", 16: "{:x}"}[b].format(int(n)))[1],
    "startswith": lambda s, p: (_strs(s, p), s.startswith(p))[1],
    "endswith": lambda s, p: (_strs(s, p), s.endswith(p))[1],
    "contains": lambda s, p: (_strs(s, p), p in s)[1],
    "lower": lambda s: (_strs(s), s.lower())[1],
    "upper": lambda s: (_strs(s), s.upper())[1],
    "split": lambda s, d: (_strs(s, d), s.split(d))[1],
    "replace": lambda s, o, n: (_strs(s, o, n), s.replace(o, n))[1],
    "trim": lambda s, c: (_strs(s, c), s.strip(c))[1],
    "trim_left": lambda s, c: (_strs(s, c), s.lstrip(c))[1],
    "trim_right": lambda s, c: (_strs(s, c), s.rstrip(c))[1],
    "trim_prefix": lambda s, p: (_strs(s, p), s[len(p):] if s.startswith(p) else s)[1],
    "trim_suffix": lambda s, p: (_strs(s, p), s[:-len(p)] if p and s.endswith(p) else s)[1],
    "trim_space": lambda s: (_strs(s), s.strip())[1],
    "indexof": lambda s, p: (_strs(s, p), s.find(p))[1],
    "substring": lambda s, o, l: (_need(isinstance(s, str) and is_num(o) and is_num(l)),
                                  s[int(o):] if l < 0 else s[int(o):int(o) + int(l)])[1],
    "strings.reverse": lambda s: (_strs(s), s[::-1])[1],
    "strings.replace_n": lambda m, s: (_need(isinstance(m, dict)), _replace_n(m, s))[1],
    "regex.match": lambda p, s: (_strs(p, s), re.search(p, s) is not None)[1],
    "re_match": lambda p, s: (_strs(p, s), re.search(p, s) is not None)[1],
    "to_number": _to_number,
    "abs": lambda x: (_need(is_num(x)), abs(x))[1],
    "round": _round,
    "ceil": lambda x: (_need(is_num(x)), int(math.ceil(x)))[1],
    "floor": lambda x: (_need(is_num(x)), int(math.floor(x)))[1],
    "numbers.range": lambda a, b: (_need(is_num(a) and is_num(b)),
                                   list(range(int(a), int(b) + 1)) if a <= b
                                   else list(range(int(a), int(b) - 1, -1)))[1],
    "is_string": lambda x: isinstance(x, str),
    "is_number": is_num,
    "is_boolean": lambda x: isinstance(x, bool),
    "is_array": lambda x: isinstance(x, list),
    "is_object": lambda x: isinstance(x, dict),
    "is_set": lambda x: isinstance(x, RSet),
    "is_null": lambda x: x is None,
    "type_name": type_name,
    "object.get": _object_get,
    "object.keys": lambda o: (_need(isinstance(o, dict)), RSet(o.keys()))[1],
    "object.union": _union_objs,
    "object.remove": lambda o, ks: (_need(isinstance(o, dict)),
                                    {k: v for k, v in o.items()
                                     if RSet(ks.keys() if isinstance(ks, dict) else ks).__contains__(k) is False})[1],
    "object.filter": lambda o, ks: (_need(isinstance(o, dict)),
                                    {k: v for k, v in o.items()
                                     if k in RSet(ks.keys() if isinstance(ks, dict) else ks)})[1],
    "array.concat": lambda a, b: (_need(isinstance(a, list) and isinstance(b, list)), a + b)[1],
    "array.slice": lambda a, i, j: (_need(isinstance(a, list) and is_num(i) and is_num(j)),
                                    a[max(0, int(i)):max(0, int(j))])[1],
    "array.reverse": lambda a: (_need(isinstance(a, list)), a[::-1])[1],
    "union": _set_union,
    "intersection": _set_inter,
    "json.marshal": lambda x: json.dumps(to_json(x), sort_keys=True, separators=(",", ":"),
                                         ensure_ascii=False),
    "json.unmarshal": lambda s: (_strs(s), json.loads(s))[1],
    "time.parse_rfc3339_ns": _parse_rfc3339,
    "print": lambda *a: True,
    "any": lambda x: any(v is True for v in _coll_vals(x)),
    "all": lambda x: all(v is True for v in _coll_vals(x)),
}


def _replace_n(m, s):
    _strs(s)
    for k in sorted(m):
        s = s.replace(k, m[k])
    return s


# --------------------------------------------------------------------------
# Bundle (compiled set of modules) and evaluator
# --------------------------------------------------------------------------

class LazyData(object):
    __slots__ = ("ev", "path")

    def __init__(self, ev, path):
        self.ev = ev
        self.path = path

    def child(self, key):
        return self.ev.data_child(self.path, key)

    def materialize(self):
        return self.ev.data_materialize(self.path)


def _walk_nodes(node, fn):
    if isinstance(node, tuple):
        fn(node)
        for x in node[1:]:
            _walk_nodes(x, fn)
    elif isinstance(node, list):
        for x in node:
            _walk_nodes(x, fn)


class Bundle(object):
    def __init__(self, modules, data):
        self.modules = modules
        self.data = data if isinstance(data, dict) else {}
        self.rules = {}      # (pkg, name) -> [Rule]
        self.defaults = {}   # (pkg, name) -> Rule
        self.prefixes = set()
        for m in modules:
            for i in range(1, len(m.pkg) + 1):
                self.prefixes.add(m.pkg[:i])
            for r in m.rules:
                key = (m.pkg, r.name)
                if r.kind == "default":
                    self.defaults[key] = r
                    self.rules.setdefault(key, [])
                    continue
                defs = self.rules.setdefault(key, [])
                kinds = set(d.kind for d in defs)
                if kinds and r.kind not in kinds:
                    raise RegoError("conflicting rule types for %s" % r.name)
                defs.append(r)
        self.packages = set(m.pkg for m in modules)
        self._check_calls()

    def rule_kind(self, key):
        defs = self.rules.get(key)
        if defs is None:
            return None
        if defs:
            return defs[0].kind
        return "complete"

    def _check_calls(self):
        problems = []

        def visit(node):
            if node[0] != "call":
                return
            parts = node[1]
            name = ".".join(parts)
            if any(name.startswith(p) for p in FORBIDDEN_PREFIXES) or name in (
                    "trace", "time.now_ns"):
                if name != "time.now_ns":
                    problems.append("forbidden builtin %s (external I/O is not allowed)" % name)
                return
            if parts[0] == "data":
                key = (tuple(parts[1:-1]), parts[-1])
                if self.rule_kind(key) != "function":
                    problems.append("unknown function %s" % name)
                return
            if name in BUILTINS:
                return
            ok = False
            for m in self.modules:
                if self.rule_kind((m.pkg, name)) == "function":
                    ok = True
            if not ok:
                problems.append("unknown function %s" % name)

        for m in self.modules:
            for r in m.rules:
                _walk_nodes([r.key, r.value, r.body, r.args, r.elses], visit)
        if problems:
            raise RegoError(sorted(set(problems))[0])

    def evaluate(self, query_pkg, name, input_doc, deadline):
        ev = Evaluator(self, input_doc, deadline)
        return ev.rule_value((tuple(query_pkg), name))


def compile_bundle(modules, data):
    """modules: {filename: source}. Returns Bundle or raises RegoError."""
    parsed = []
    for fname in sorted(modules):
        src = modules[fname]
        if not isinstance(src, str):
            raise RegoError("module %s must be a string" % fname)
        try:
            parsed.append(Parser(src, fname).parse_module())
        except RecursionError:
            raise RegoError("%s: module too deeply nested" % fname)
        except RegoError as exc:
            raise RegoError("%s: %s" % (fname, exc))
    return Bundle(parsed, data)


class Evaluator(object):
    def __init__(self, bundle, input_doc, deadline):
        self.b = bundle
        self.input = input_doc
        self.deadline = deadline
        self.cache = {}
        self.in_progress = set()
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps & 255 == 0 and self.deadline is not None \
                and time.monotonic() > self.deadline:
            raise EvalTimeout()

    # ---- data tree ----
    def data_child(self, path, key):
        if not isinstance(key, str):
            return UNDEF
        p = path + (key,)
        if p in self.b.prefixes:
            return LazyData(self, p)
        if path in self.b.packages and self.b.rule_kind((path, key)) is not None:
            if self.b.rule_kind((path, key)) == "function":
                return UNDEF
            return self.rule_value((path, key))
        cur = self.b.data
        for k in p:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                return UNDEF
        return cur

    def data_materialize(self, path):
        cur = self.b.data
        base = {}
        for k in path:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                cur = None
                break
        if isinstance(cur, dict):
            base = dict(cur)
        names = set()
        for pre in self.b.prefixes:
            if len(pre) == len(path) + 1 and pre[:len(path)] == path:
                names.add(pre[-1])
        if path in self.b.packages:
            for (pkg, n) in self.b.rules:
                if pkg == path:
                    names.add(n)
        for n in sorted(names):
            v = self.data_child(path, n)
            if isinstance(v, LazyData):
                v = v.materialize()
            if v is not UNDEF:
                base[n] = v
        return base

    # ---- rules ----
    def rule_value(self, key):
        if key in self.cache:
            return self.cache[key]
        defs = self.b.rules.get(key)
        if defs is None:
            return UNDEF
        if key in self.in_progress:
            raise RegoError("recursion detected in rule %s" % key[1])
        self.in_progress.add(key)
        try:
            kind = defs[0].kind if defs else "complete"
            if kind == "set":
                out = RSet()
                for d in defs:
                    for env in self.eval_body(d.body, 0, {}, d.module):
                        for v, _ in self.eval_term(d.key, env, d.module):
                            out.add(v)
                value = out
            elif kind == "object":
                out = {}
                for d in defs:
                    for env in self.eval_body(d.body, 0, {}, d.module):
                        for k, env2 in self.eval_term(d.key, env, d.module):
                            for v, _ in self.eval_term(d.value, env2, d.module):
                                out[k if isinstance(k, str) else
                                    json.dumps(to_json(k), sort_keys=True)] = v
                value = out
            elif kind == "function":
                value = UNDEF
            else:
                value = UNDEF
                for d in defs:
                    v = self.eval_complete(d, {})
                    if v is not UNDEF:
                        value = v
                        break
                if value is UNDEF and key in self.b.defaults:
                    dr = self.b.defaults[key]
                    for v, _ in self.eval_term(dr.value, {}, dr.module):
                        value = v
                        break
        finally:
            self.in_progress.discard(key)
        self.cache[key] = value
        return value

    def eval_complete(self, d, env0):
        for env in self.eval_body(d.body, 0, env0, d.module):
            for v, _ in self.eval_term(d.value, env, d.module):
                return v
        for val, body in d.elses:
            for env in self.eval_body(body, 0, env0, d.module):
                for v, _ in self.eval_term(val, env, d.module):
                    return v
        return UNDEF

    def call_function(self, key, args):
        defs = self.b.rules.get(key) or []
        for d in defs:
            if len(d.args) != len(args):
                raise RegoError("function %s called with wrong arity" % key[1])
            env = {}
            ok = True
            for pat, val in zip(d.args, args):
                env = self.bind(pat, val, env, d.module)
                if env is None:
                    ok = False
                    break
            if not ok:
                continue
            v = self.eval_complete(d, env)
            if v is not UNDEF:
                return v
        if key in self.b.defaults:
            dr = self.b.defaults[key]
            for v, _ in self.eval_term(dr.value, {}, dr.module):
                return v
        return UNDEF

    # ---- bodies ----
    def eval_body(self, lits, i, env, mod):
        if i == len(lits):
            yield env
            return
        for env2 in self.eval_lit(lits[i], env, mod):
            yield from self.eval_body(lits, i + 1, env2, mod)

    def eval_lit(self, lit, env, mod):
        self.tick()
        kind = lit[0]
        if kind == "expr":
            node = lit[1]
            if node[0] == "assign":
                for v, env1 in self.eval_term(node[2], env, mod):
                    env2 = self.bind(node[1], v, env1, mod, fresh=True)
                    if env2 is not None:
                        yield env2
                return
            if node[0] == "unify":
                yield from self.unify(node[1], node[2], env, mod)
                return
            for v, env2 in self.eval_term(node, env, mod):
                if v is not False and v is not UNDEF:
                    yield env2
            return
        if kind == "not":
            for _ in self.eval_lit(lit[1], env, mod):
                return
            yield env
            return
        if kind == "some":
            env2 = dict(env)
            for n in lit[1]:
                env2[n] = UNBOUND
            yield env2
            return
        if kind == "some_in":
            _, kpat, vpat, coll = lit
            env0 = dict(env)
            for pat in (kpat, vpat):
                if pat is not None:
                    for n in self._pattern_vars(pat):
                        env0[n] = UNBOUND
            for c, env1 in self.eval_term(coll, env0, mod):
                for k, v in self.iterate(c):
                    env2 = env1
                    if kpat is not None:
                        env2 = self.bind(kpat, k, env2, mod)
                        if env2 is None:
                            continue
                    env2 = self.bind(vpat, v, env2, mod)
                    if env2 is not None:
                        yield env2
            return
        if kind == "every":
            _, kpat, vpat, coll, body = lit
            for c, env1 in self.eval_term(coll, env, mod):
                ok = True
                for k, v in self.iterate(c):
                    e = dict(env1)
                    for pat in (kpat, vpat):
                        if pat is not None:
                            for n in self._pattern_vars(pat):
                                e[n] = UNBOUND
                    if kpat is not None:
                        e = self.bind(kpat, k, e, mod)
                    if e is not None:
                        e = self.bind(vpat, v, e, mod)
                    if e is None or not any(True for _ in self.eval_body(body, 0, e, mod)):
                        ok = False
                        break
                if ok:
                    yield env1
            return
        raise RegoError("unknown literal %s" % kind)

    def _pattern_vars(self, pat):
        out = []
        if pat[0] == "var" and pat[1] != "_":
            out.append(pat[1])
        elif pat[0] == "array":
            for x in pat[1]:
                out.extend(self._pattern_vars(x))
        elif pat[0] == "object":
            for _, x in pat[1]:
                out.extend(self._pattern_vars(x))
        return out

    def iterate(self, c):
        if isinstance(c, LazyData):
            c = c.materialize()
        if isinstance(c, list):
            return list(enumerate(c))
        if isinstance(c, dict):
            return [(k, c[k]) for k in sorted(c, key=freeze)]
        if isinstance(c, RSet):
            return [(v, v) for v in c]
        return []

    # ---- unification ----
    def is_unbound(self, node, env, mod):
        if node[0] == "var":
            n = node[1]
            if n == "_":
                return True
            if n in env:
                return env[n] is UNBOUND
            if n in ("input", "data"):
                return False
            if self.b.rule_kind((mod.pkg, n)) is not None:
                return False
            return True
        return False

    def has_unbound(self, node, env, mod):
        if node[0] == "var":
            return self.is_unbound(node, env, mod)
        if node[0] == "array":
            return any(self.has_unbound(x, env, mod) for x in node[1])
        if node[0] == "object":
            return any(self.has_unbound(x, env, mod) for _, x in node[1])
        return False

    def bind(self, pat, value, env, mod, fresh=False):
        """Bind pattern to value. Returns new env or None."""
        kind = pat[0]
        if kind == "var":
            n = pat[1]
            if n == "_":
                return env
            if fresh or self.is_unbound(pat, env, mod):
                env2 = dict(env)
                env2[n] = value
                return env2
            for cur, _ in self.eval_term(pat, env, mod):
                return env if freeze(cur) == freeze(value) else None
            return None
        if kind == "array":
            if isinstance(value, LazyData) or not isinstance(value, list) \
                    or len(value) != len(pat[1]):
                return None
            for p, v in zip(pat[1], value):
                env = self.bind(p, v, env, mod, fresh)
                if env is None:
                    return None
            return env
        if kind == "object" and self.has_unbound(pat, env, mod):
            if isinstance(value, LazyData):
                value = value.materialize()
            if not isinstance(value, dict) or len(value) != len(pat[1]):
                return None
            for kn, vn in pat[1]:
                for k, _ in self.eval_term(kn, env, mod):
                    if k not in value:
                        return None
                    env = self.bind(vn, value[k], env, mod, fresh)
                    if env is None:
                        return None
                    break
                else:
                    return None
            return env
        for cur, env2 in self.eval_term(pat, env, mod):
            if freeze(cur) == freeze(value):
                return env2
        return None

    def unify(self, left, right, env, mod):
        if self.has_unbound(left, env, mod):
            for v, env1 in self.eval_term(right, env, mod):
                env2 = self.bind(left, v, env1, mod)
                if env2 is not None:
                    yield env2
            return
        if self.has_unbound(right, env, mod):
            for v, env1 in self.eval_term(left, env, mod):
                env2 = self.bind(right, v, env1, mod)
                if env2 is not None:
                    yield env2
            return
        for a, env1 in self.eval_term(left, env, mod):
            for b, env2 in self.eval_term(right, env1, mod):
                if freeze(a) == freeze(b):
                    yield env2

    # ---- terms ----
    def eval_term(self, node, env, mod):
        """Yield (value, env) pairs."""
        self.tick()
        kind = node[0]
        if kind == "const":
            yield node[1], env
            return
        if kind == "var":
            n = node[1]
            if n in env:
                if env[n] is UNBOUND:
                    raise RegoError("var %s is unsafe" % n)
                yield env[n], env
                return
            if n == "input":
                if self.input is not UNDEF:
                    yield self.input, env
                return
            if n == "data":
                yield LazyData(self, ()), env
                return
            k = self.b.rule_kind((mod.pkg, n))
            if k is not None and k != "function":
                v = self.rule_value((mod.pkg, n))
                if v is not UNDEF:
                    yield v, env
                return
            raise RegoError("var %s is unsafe" % n)
        if kind == "ref":
            for head, env1 in self.eval_term(node[1], env, mod):
                yield from self.walk_ref(head, node[2], 0, env1, mod)
            return
        if kind == "call":
            yield from self.eval_call(node, env, mod)
            return
        if kind == "array":
            for vals, env1 in self.eval_list(node[1], env, mod):
                yield list(vals), env1
            return
        if kind == "set":
            for vals, env1 in self.eval_list(node[1], env, mod):
                yield RSet(vals), env1
            return
        if kind == "object":
            flat = []
            for k, v in node[1]:
                flat.append(k)
                flat.append(v)
            for vals, env1 in self.eval_list(flat, env, mod):
                out = {}
                for i in range(0, len(vals), 2):
                    k = vals[i]
                    if not isinstance(k, str):
                        k = json.dumps(to_json(k), sort_keys=True, separators=(",", ":"))
                    out[k] = vals[i + 1]
                yield out, env1
            return
        if kind == "arraycomp":
            out = []
            for e in self.eval_body(node[2], 0, dict(env), mod):
                for v, _ in self.eval_term(node[1], e, mod):
                    out.append(v)
            yield out, env
            return
        if kind == "setcomp":
            out = RSet()
            for e in self.eval_body(node[2], 0, dict(env), mod):
                for v, _ in self.eval_term(node[1], e, mod):
                    out.add(v)
            yield out, env
            return
        if kind == "objcomp":
            out = {}
            for e in self.eval_body(node[3], 0, dict(env), mod):
                for k, e2 in self.eval_term(node[1], e, mod):
                    for v, _ in self.eval_term(node[2], e2, mod):
                        out[k if isinstance(k, str) else json.dumps(to_json(k))] = v
            yield out, env
            return
        if kind == "bin":
            op = node[1]
            for a, env1 in self.eval_term(node[2], env, mod):
                for b, env2 in self.eval_term(node[3], env1, mod):
                    r = self.binop(op, a, b)
                    if r is not UNDEF:
                        yield r, env2
            return
        if kind == "in":
            for v, env1 in self.eval_term(node[1], env, mod):
                for c, env2 in self.eval_term(node[2], env1, mod):
                    fv = freeze(v)
                    yield any(freeze(x) == fv for _, x in self.iterate(c)), env2
            return
        if kind in ("assign", "unify"):
            for e in self.eval_lit(("expr", node), env, mod):
                yield True, e
            return
        raise RegoError("cannot evaluate %s" % kind)

    def eval_list(self, nodes, env, mod, i=0, acc=()):
        if i == len(nodes):
            yield acc, env
            return
        for v, env1 in self.eval_term(nodes[i], env, mod):
            if isinstance(v, LazyData):
                v = v.materialize()
            yield from self.eval_list(nodes, env1, mod, i + 1, acc + (v,))

    def walk_ref(self, val, ops, i, env, mod):
        if i == len(ops):
            if isinstance(val, LazyData):
                val = val.materialize()
            yield val, env
            return
        op = ops[i]
        if op[0] == "dot":
            child = self.get(val, op[1])
            if child is not UNDEF:
                yield from self.walk_ref(child, ops, i + 1, env, mod)
            return
        idx = op[1]
        if idx[0] == "var" and self.is_unbound(idx, env, mod):
            for k, v in self.iterate(val):
                env2 = env
                if idx[1] != "_":
                    env2 = dict(env)
                    env2[idx[1]] = k
                yield from self.walk_ref(v, ops, i + 1, env2, mod)
            return
        for k, env1 in self.eval_term(idx, env, mod):
            child = self.get(val, k)
            if child is not UNDEF:
                yield from self.walk_ref(child, ops, i + 1, env1, mod)

    def get(self, val, key):
        if isinstance(val, LazyData):
            return val.child(key)
        if isinstance(val, dict):
            if isinstance(key, str) and key in val:
                return val[key]
            return UNDEF
        if isinstance(val, list):
            if is_num(key) and int(key) == key and 0 <= key < len(val):
                return val[int(key)]
            return UNDEF
        if isinstance(val, RSet):
            return key if key in val else UNDEF
        return UNDEF

    def eval_call(self, node, env, mod):
        parts = node[1]
        name = ".".join(parts)
        for args, env1 in self.eval_list(node[2], env, mod):
            if parts[0] == "data":
                key = (tuple(parts[1:-1]), parts[-1])
                r = self.call_function(key, list(args))
            elif self.b.rule_kind((mod.pkg, name)) == "function":
                r = self.call_function((mod.pkg, name), list(args))
            elif name in BUILTINS:
                try:
                    r = BUILTINS[name](*args)
                except (_BuiltinTypeError, TypeError, ValueError, re.error,
                        KeyError, IndexError, OverflowError):
                    r = UNDEF
            elif name == "time.now_ns":
                now = self.input.get("now") if isinstance(self.input, dict) else None
                try:
                    r = _parse_rfc3339(now)
                except Exception:
                    r = 0
            else:
                found = None
                for m in self.b.modules:
                    if self.b.rule_kind((m.pkg, name)) == "function":
                        found = (m.pkg, name)
                        break
                if found is None:
                    raise RegoError("unknown function %s" % name)
                r = self.call_function(found, list(args))
            if r is not UNDEF:
                yield r, env1

    def binop(self, op, a, b):
        if isinstance(a, LazyData):
            a = a.materialize()
        if isinstance(b, LazyData):
            b = b.materialize()
        if op == "==":
            return freeze(a) == freeze(b)
        if op == "!=":
            return freeze(a) != freeze(b)
        if op in ("<", "<=", ">", ">="):
            fa, fb = freeze(a), freeze(b)
            return {"<": fa < fb, "<=": fa <= fb, ">": fa > fb, ">=": fa >= fb}[op]
        if op in ("|", "&") or (op == "-" and isinstance(a, RSet)):
            if not (isinstance(a, RSet) and isinstance(b, RSet)):
                return UNDEF
            if op == "|":
                return RSet(list(a) + list(b))
            if op == "&":
                return RSet(v for v in a if v in b)
            return RSet(v for v in a if v not in b)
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
            return norm_num(a / b)
        if op == "%":
            if b == 0 or not (int(a) == a and int(b) == b):
                return UNDEF
            r = abs(int(a)) % abs(int(b))
            return -r if a < 0 else r
        return UNDEF
