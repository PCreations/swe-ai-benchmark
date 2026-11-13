"""A small, deterministic, sandboxed interpreter for a practical subset of Rego.

Supported: packages, imports (future.keywords / rego.v1 / data aliases),
complete rules, default rules, partial set rules (``deny[v] { ... }`` and
``deny contains v if { ... }``), partial object rules, functions, ``else``,
``not``, ``some``, ``some ... in``, ``every``, ``:=`` / ``=`` / comparisons,
arithmetic, refs with iteration, array/set/object literals and comprehensions,
and a set of pure builtins.  There is no file, network or clock access other
than ``time.now_ns`` (which returns the evaluation's fixed ``now``).
"""

import json
import math
import re
import time


class RegoError(Exception):
    def __init__(self, message, line=None):
        super().__init__(message)
        self.message = message
        self.line = line


class RegoParseError(RegoError):
    pass


class RegoEvalError(RegoError):
    pass


class RegoTimeout(RegoError):
    pass


class _Undefined(Exception):
    pass


UNBOUND = object()


# ---------------------------------------------------------------------- values


class RSet:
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


def _norm_num(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 63:
        return int(v)
    return v


def to_json(v):
    if isinstance(v, RSet):
        return [to_json(x) for x in v.values()]
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, float):
        return _norm_num(v)
    return v


def _tagged(v):
    if isinstance(v, RSet):
        return {"$set": [_tagged(x) for x in v.values()]}
    if isinstance(v, dict):
        return {k: _tagged(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_tagged(x) for x in v]
    if isinstance(v, float):
        return _norm_num(v)
    return v


def ckey(v):
    if isinstance(v, str):
        return '"' + v
    if v is None or isinstance(v, (bool, int)):
        return json.dumps(v)
    return json.dumps(_tagged(v), sort_keys=True, separators=(",", ":"))


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_rank(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1
    if is_num(v):
        return 2
    if isinstance(v, str):
        return 3
    if isinstance(v, list):
        return 4
    if isinstance(v, dict):
        return 5
    return 6


def compare(a, b):
    ra, rb = type_rank(a), type_rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra in (1, 2, 3):
        return (a > b) - (a < b)
    if ra == 0:
        return 0
    if ra == 4:
        for x, y in zip(a, b):
            c = compare(x, y)
            if c:
                return c
        return (len(a) > len(b)) - (len(a) < len(b))
    if ra == 5:
        ka, kb = sorted(a), sorted(b)
        for x, y in zip(ka, kb):
            c = compare(x, y)
            if c:
                return c
            c = compare(a[x], b[y])
            if c:
                return c
        return (len(ka) > len(kb)) - (len(ka) < len(kb))
    return compare(a.values(), b.values())


def equal(a, b):
    return ckey(a) == ckey(b)


def type_name(v):
    return ["null", "boolean", "number", "string", "array", "object", "set"][type_rank(v)]


# ----------------------------------------------------------------------- lexer

KEYWORDS = {"package", "import", "default", "not", "some", "every", "in", "if",
            "contains", "else", "with", "as", "true", "false", "null"}
OPS = [":=", "==", "!=", "<=", ">=", "<", ">", "=", "+", "-", "*", "/", "%", "|", "&",
       "{", "}", "[", "]", "(", ")", ",", ";", ".", ":"]
TOKEN_RE = re.compile(r"""
    (?P<ws>[ \t\r]+)
  | (?P<comment>\#[^\n]*)
  | (?P<nl>\n)
  | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"\\\n]|\\.)*")
  | (?P<raw>`[^`]*`)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>:=|==|!=|<=|>=|[<>=+\-*/%|&{}\[\](),;.:])
""", re.VERBOSE)


def tokenize(src):
    toks = []
    pos, line = 0, 1
    while pos < len(src):
        m = TOKEN_RE.match(src, pos)
        if not m:
            raise RegoParseError("unexpected character %r" % src[pos], line)
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "nl":
            toks.append(("nl", "\n", line))
            line += 1
        elif kind == "num":
            v = float(text) if any(c in text for c in ".eE") else int(text)
            toks.append(("num", _norm_num(v), line))
        elif kind == "str":
            try:
                toks.append(("str", json.loads(text), line))
            except ValueError:
                raise RegoParseError("invalid string literal", line)
        elif kind == "raw":
            toks.append(("str", text[1:-1], line))
            line += text.count("\n")
        elif kind == "ident":
            toks.append(("kw" if text in KEYWORDS else "ident", text, line))
        elif kind == "op":
            toks.append(("op", text, line))
        pos = m.end()
    toks.append(("eof", None, line))
    return toks


# ---------------------------------------------------------------------- parser


class Rule:
    def __init__(self, kind, name, line):
        self.kind = kind  # complete | set | object | func
        self.name = name
        self.line = line
        self.key = None
        self.value = None
        self.args = None
        self.body = []
        self.is_default = False
        self.elses = []  # list of (value, body)


class Module:
    def __init__(self, package, rules, imports):
        self.package = package
        self.rules = rules
        self.imports = imports


class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.i = 0

    # helpers
    def peek(self, off=0):
        return self.toks[min(self.i + off, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, kind, text=None, off=0):
        t = self.peek(off)
        return t[0] == kind and (text is None or t[1] == text)

    def at_op(self, text):
        return self.at("op", text)

    def at_kw(self, text):
        return self.at("kw", text)

    def expect(self, kind, text=None):
        t = self.next()
        if t[0] != kind or (text is not None and t[1] != text):
            raise RegoParseError("expected %s but found %r" % (text or kind, t[1]), t[2])
        return t

    def skip_nl(self):
        while self.at("nl") or self.at_op(";"):
            self.i += 1

    def skip_only_nl(self):
        while self.at("nl"):
            self.i += 1

    def error(self, msg=None):
        t = self.peek()
        raise RegoParseError(msg or "unexpected token %r" % (t[1],), t[2])

    # module
    def parse_module(self):
        self.skip_nl()
        self.expect("kw", "package")
        pkg = [self.expect("ident")[1]]
        while self.at_op("."):
            self.next()
            pkg.append(self.expect("ident")[1])
        imports = {}
        rules = []
        self.skip_nl()
        while self.at_kw("import"):
            self.next()
            path = [self.next()[1]]
            while self.at_op("."):
                self.next()
                path.append(self.next()[1])
            alias = None
            if self.at_kw("as"):
                self.next()
                alias = self.expect("ident")[1]
            if path[0] == "data" and len(path) > 1:
                imports[alias or path[-1]] = ("ref", ("var", "data"),
                                              [("const", p) for p in path[1:]])
            elif path[0] == "input" and len(path) > 1:
                imports[alias or path[-1]] = ("ref", ("var", "input"),
                                              [("const", p) for p in path[1:]])
            elif path[0] not in ("future", "rego", "input", "data"):
                raise RegoParseError("unsupported import %s" % ".".join(path), self.peek()[2])
            self.skip_nl()
        while not self.at("eof"):
            rules.append(self.parse_rule())
            self.skip_nl()
        return Module(tuple(pkg), rules, imports)

    def parse_rule(self):
        is_default = False
        if self.at_kw("default"):
            self.next()
            is_default = True
        t = self.expect("ident")
        name, line = t[1], t[2]
        if is_default:
            if not (self.at_op(":=") or self.at_op("=")):
                self.error("default rule requires a value")
            self.next()
            rule = Rule("complete", name, line)
            rule.is_default = True
            rule.value = self.parse_expr()
            return rule
        if self.at_op("("):
            self.next()
            args = []
            self.skip_only_nl()
            while not self.at_op(")"):
                args.append(self.parse_expr())
                self.skip_only_nl()
                if self.at_op(","):
                    self.next()
                    self.skip_only_nl()
                elif not self.at_op(")"):
                    self.error()
            self.next()
            rule = Rule("func", name, line)
            rule.args = args
            rule.value = ("const", True)
            if self.at_op(":=") or self.at_op("="):
                self.next()
                rule.value = self.parse_expr()
        elif self.at_op("["):
            self.next()
            key = self.parse_expr()
            self.expect("op", "]")
            if self.at_op(":=") or self.at_op("="):
                self.next()
                rule = Rule("object", name, line)
                rule.key = key
                rule.value = self.parse_expr()
            else:
                rule = Rule("set", name, line)
                rule.key = key
        elif self.at_kw("contains"):
            self.next()
            rule = Rule("set", name, line)
            rule.key = self.parse_expr()
        else:
            rule = Rule("complete", name, line)
            rule.value = ("const", True)
            if self.at_op(":=") or self.at_op("="):
                self.next()
                rule.value = self.parse_expr()
        rule.body = self.parse_rule_body()
        while self.at_kw("else"):
            self.next()
            value = ("const", True)
            if self.at_op(":=") or self.at_op("="):
                self.next()
                value = self.parse_expr()
            rule.elses.append((value, self.parse_rule_body()))
        return rule

    def parse_rule_body(self):
        if self.at_kw("if"):
            self.next()
            if self.at_op("{"):
                return self.parse_body()
            return [self.parse_literal()]
        if self.at_op("{"):
            return self.parse_body()
        return []

    def parse_body(self):
        self.expect("op", "{")
        lits = []
        self.skip_nl()
        while not self.at_op("}"):
            if self.at("eof"):
                self.error("unterminated rule body")
            lits.append(self.parse_literal())
            if not (self.at("nl") or self.at_op(";") or self.at_op("}")):
                self.error()
            self.skip_nl()
        self.next()
        return lits

    def parse_literal(self):
        if self.at_kw("not"):
            self.next()
            return ("not", self.parse_literal())
        if self.at_kw("some"):
            self.next()
            names = [self.parse_expr_noin()]
            while self.at_op(","):
                self.next()
                names.append(self.parse_expr_noin())
            if self.at_kw("in"):
                self.next()
                coll = self.parse_expr()
                if len(names) == 1:
                    return ("somein", None, names[0], coll)
                if len(names) == 2:
                    return ("somein", names[0], names[1], coll)
                self.error("too many variables in some ... in")
            for n in names:
                if n[0] != "var":
                    self.error("some requires variable names")
            return ("some", [n[1] for n in names])
        if self.at_kw("every"):
            self.next()
            first = self.parse_expr_noin()
            key = None
            if self.at_op(","):
                self.next()
                key, first = first, self.parse_expr_noin()
            self.expect("kw", "in")
            coll = self.parse_expr()
            body = self.parse_body()
            return ("every", key, first, coll, body)
        lhs = self.parse_expr()
        if self.at_op(":="):
            self.next()
            self.skip_only_nl()
            return ("assign", lhs, self.parse_expr())
        if self.at_op("="):
            self.next()
            self.skip_only_nl()
            return ("unify", lhs, self.parse_expr())
        if self.at_kw("with"):
            self.error("'with' modifiers are not supported")
        return ("expr", lhs)

    # expressions
    def parse_expr(self):
        return self.parse_or(True)

    def parse_expr_noin(self):
        return self.parse_or(False)

    def parse_or(self, allow_in):
        left = self.parse_and(allow_in)
        return left

    def parse_and(self, allow_in):
        left = self.parse_cmp(allow_in)
        while self.at_op("&"):
            self.next()
            self.skip_only_nl()
            left = ("binop", "&", left, self.parse_cmp(allow_in))
        return left

    def parse_cmp(self, allow_in):
        left = self.parse_add()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("==", "!=", "<", ">", "<=", ">="):
                self.next()
                self.skip_only_nl()
                left = ("binop", t[1], left, self.parse_add())
            elif allow_in and t[0] == "kw" and t[1] == "in":
                self.next()
                left = ("member", None, left, self.parse_add())
            else:
                return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at_op("+") or self.at_op("-"):
            op = self.next()[1]
            self.skip_only_nl()
            left = ("binop", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at_op("*") or self.at_op("/") or self.at_op("%"):
            op = self.next()[1]
            self.skip_only_nl()
            left = ("binop", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            operand = self.parse_unary()
            if operand[0] == "const" and is_num(operand[1]):
                return ("const", -operand[1])
            return ("neg", operand)
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        segs = []
        while True:
            if self.at_op("."):
                self.next()
                t = self.next()
                if t[0] not in ("ident", "kw"):
                    raise RegoParseError("expected field name", t[2])
                segs.append(("const", t[1]))
            elif self.at_op("["):
                self.next()
                self.skip_only_nl()
                segs.append(self.parse_expr())
                self.skip_only_nl()
                self.expect("op", "]")
            elif self.at_op("("):
                if node[0] != "var" or not all(
                        s[0] == "const" and isinstance(s[1], str) for s in segs):
                    self.error("invalid function call")
                fname = ".".join([node[1]] + [s[1] for s in segs])
                self.next()
                args = []
                self.skip_only_nl()
                while not self.at_op(")"):
                    args.append(self.parse_expr())
                    self.skip_only_nl()
                    if self.at_op(","):
                        self.next()
                        self.skip_only_nl()
                    elif not self.at_op(")"):
                        self.error()
                self.next()
                node, segs = ("call", fname, args), []
            else:
                break
        if segs:
            return ("ref", node, segs)
        return node

    def parse_collection_items(self, close):
        items = []
        self.skip_only_nl()
        while not self.at_op(close):
            items.append(self.parse_expr())
            self.skip_only_nl()
            if self.at_op(","):
                self.next()
                self.skip_only_nl()
            elif not self.at_op(close):
                self.error()
        self.next()
        return items

    def parse_primary(self):
        t = self.next()
        kind, val, line = t
        if kind == "num" or kind == "str":
            return ("const", val)
        if kind == "kw" and val in ("true", "false", "null"):
            return ("const", {"true": True, "false": False, "null": None}[val])
        if kind == "ident":
            return ("var", val)
        if kind == "op" and val == "(":
            self.skip_only_nl()
            e = self.parse_expr()
            self.skip_only_nl()
            self.expect("op", ")")
            return e
        if kind == "op" and val == "[":
            self.skip_only_nl()
            if self.at_op("]"):
                self.next()
                return ("array", [])
            first = self.parse_expr()
            self.skip_only_nl()
            if self.at_op("|"):
                self.next()
                body = self.parse_comp_body("]")
                return ("acomp", first, body)
            items = [first]
            if self.at_op(","):
                self.next()
                items += self.parse_collection_items("]")
            else:
                self.expect("op", "]")
            return ("array", items)
        if kind == "op" and val == "{":
            self.skip_only_nl()
            if self.at_op("}"):
                self.next()
                return ("object", [])
            first = self.parse_expr()
            self.skip_only_nl()
            if self.at_op(":"):
                self.next()
                self.skip_only_nl()
                v = self.parse_expr()
                self.skip_only_nl()
                if self.at_op("|"):
                    self.next()
                    return ("ocomp", first, v, self.parse_comp_body("}"))
                pairs = [(first, v)]
                while self.at_op(","):
                    self.next()
                    self.skip_only_nl()
                    if self.at_op("}"):
                        break
                    k = self.parse_expr()
                    self.skip_only_nl()
                    self.expect("op", ":")
                    self.skip_only_nl()
                    pairs.append((k, self.parse_expr()))
                    self.skip_only_nl()
                self.expect("op", "}")
                return ("object", pairs)
            if self.at_op("|"):
                self.next()
                return ("scomp", first, self.parse_comp_body("}"))
            items = [first]
            if self.at_op(","):
                self.next()
                items += self.parse_collection_items("}")
            else:
                self.expect("op", "}")
            return ("set", items)
        raise RegoParseError("unexpected token %r" % (val,), line)

    def parse_comp_body(self, close):
        lits = []
        self.skip_nl()
        while not self.at_op(close):
            if self.at("eof"):
                self.error("unterminated comprehension")
            lits.append(self.parse_literal())
            if not (self.at("nl") or self.at_op(";") or self.at_op(close)):
                self.error()
            self.skip_nl()
        self.next()
        return lits


def parse_module(src):
    try:
        return Parser(src).parse_module()
    except RecursionError:
        raise RegoParseError("policy nesting too deep")


# -------------------------------------------------------------------- builtins


def _num(v):
    if not is_num(v):
        raise _Undefined()
    return v


def _str(v):
    if not isinstance(v, str):
        raise _Undefined()
    return v


def _coll_values(v):
    if isinstance(v, RSet):
        return v.values()
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        return [v[k] for k in sorted(v)]
    raise _Undefined()


def _count(v):
    if isinstance(v, (list, dict, RSet, str)):
        return len(v)
    raise _Undefined()


def _fmt_value(v, verb):
    if verb == "d":
        if not is_num(v):
            raise _Undefined()
        return str(int(v))
    if verb == "s" and isinstance(v, str):
        return v
    if verb == "q":
        return json.dumps(v if isinstance(v, str) else to_json(v), ensure_ascii=False)
    if isinstance(v, str):
        return v
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sprintf(fmt, args):
    _str(fmt)
    if not isinstance(args, list):
        raise _Undefined()
    out, i, ai = [], 0, 0
    while i < len(fmt):
        ch = fmt[i]
        if ch != "%":
            out.append(ch)
            i += 1
            continue
        m = re.compile(r"%([-+ 0#]*)(\d*)(?:\.(\d+))?([a-zA-Z%])").match(fmt, i)
        if not m:
            out.append(ch)
            i += 1
            continue
        verb = m.group(4)
        i = m.end()
        if verb == "%":
            out.append("%")
            continue
        if ai >= len(args):
            out.append("%!" + verb + "(MISSING)")
            continue
        v = args[ai]
        ai += 1
        if verb in ("f", "e", "g") and is_num(v):
            prec = int(m.group(3)) if m.group(3) else 6
            out.append(("%." + str(prec) + verb) % v)
        else:
            out.append(_fmt_value(v, verb))
    return "".join(out)


def _object_get(obj, key, default):
    if not isinstance(obj, dict):
        raise _Undefined()
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and is_num(k) and 0 <= k < len(cur):
                cur = cur[int(k)]
            else:
                return default
        return cur
    return obj.get(key, default) if isinstance(key, str) else default


def _setop(fn):
    def inner(a, b):
        if not isinstance(a, RSet) or not isinstance(b, RSet):
            raise _Undefined()
        return fn(a, b)
    return inner


def _union_all(s):
    out = RSet()
    for x in _coll_values(s):
        if not isinstance(x, RSet):
            raise _Undefined()
        for y in x.values():
            out.add(y)
    return out


def _to_number(v):
    if is_num(v):
        return v
    if isinstance(v, bool) or v is None:
        return 1 if v else 0
    try:
        return _norm_num(float(_str(v))) if any(c in v for c in ".eE") else int(v)
    except ValueError:
        raise _Undefined()


def _regex_match(pattern, value):
    try:
        return re.search(_str(pattern), _str(value)) is not None
    except re.error:
        raise _Undefined()


def _round(v):
    v = _num(v)
    return int(math.floor(v + 0.5)) if v >= 0 else -int(math.floor(-v + 0.5))


def _div_safe(a, b):
    _num(a)
    if _num(b) == 0:
        raise _Undefined()
    return a / b


BUILTINS = {
    "count": (1, _count),
    "sum": (1, lambda v: _norm_num(sum(_num(x) for x in _coll_values(v)))),
    "product": (1, lambda v: _norm_num(math.prod(_num(x) for x in _coll_values(v)))),
    "max": (1, lambda v: max(_coll_values(v), key=_CmpKey) if _coll_values(v) else _raise()),
    "min": (1, lambda v: min(_coll_values(v), key=_CmpKey) if _coll_values(v) else _raise()),
    "sort": (1, lambda v: sorted(_coll_values(v), key=_CmpKey)),
    "all": (1, lambda v: all(x is True for x in _coll_values(v))),
    "any": (1, lambda v: any(x is True for x in _coll_values(v))),
    "abs": (1, lambda v: abs(_num(v))),
    "round": (1, _round),
    "ceil": (1, lambda v: math.ceil(_num(v))),
    "floor": (1, lambda v: math.floor(_num(v))),
    "concat": (2, lambda d, v: _str(d).join(_str(x) for x in _coll_values(v))),
    "sprintf": (2, _sprintf),
    "format_int": (2, lambda v, b: {2: bin, 8: oct, 10: str, 16: hex}[_num(b)](
        int(_num(v))).replace("0b", "").replace("0o", "").replace("0x", "")),
    "startswith": (2, lambda s, p: _str(s).startswith(_str(p))),
    "endswith": (2, lambda s, p: _str(s).endswith(_str(p))),
    "contains": (2, lambda s, p: _str(p) in _str(s)),
    "indexof": (2, lambda s, p: _str(s).find(_str(p))),
    "lower": (1, lambda s: _str(s).lower()),
    "upper": (1, lambda s: _str(s).upper()),
    "split": (2, lambda s, d: _str(s).split(_str(d))),
    "replace": (3, lambda s, o, n: _str(s).replace(_str(o), _str(n))),
    "substring": (3, lambda s, a, n: _str(s)[int(_num(a)):] if _num(n) < 0
                  else _str(s)[int(_num(a)):int(_num(a)) + int(_num(n))]),
    "trim": (2, lambda s, c: _str(s).strip(_str(c))),
    "trim_space": (1, lambda s: _str(s).strip()),
    "trim_prefix": (2, lambda s, p: _str(s)[len(p):] if s.startswith(_str(p)) else s),
    "trim_suffix": (2, lambda s, p: _str(s)[:-len(p)] if p and s.endswith(_str(p)) else s),
    "to_number": (1, _to_number),
    "is_string": (1, lambda v: isinstance(v, str)),
    "is_number": (1, is_num),
    "is_boolean": (1, lambda v: isinstance(v, bool)),
    "is_array": (1, lambda v: isinstance(v, list)),
    "is_object": (1, lambda v: isinstance(v, dict)),
    "is_set": (1, lambda v: isinstance(v, RSet)),
    "is_null": (1, lambda v: v is None),
    "type_name": (1, type_name),
    "set": (0, lambda: RSet()),
    "union": (1, _union_all),
    "intersection": (1, lambda s: _intersect_all(s)),
    "array.concat": (2, lambda a, b: list(a) + list(b) if isinstance(a, list)
                     and isinstance(b, list) else _raise()),
    "array.slice": (3, lambda a, i, j: a[int(_num(i)):int(_num(j))] if isinstance(a, list)
                    else _raise()),
    "object.get": (3, _object_get),
    "object.keys": (1, lambda o: RSet(o.keys()) if isinstance(o, dict) else _raise()),
    "regex.match": (2, _regex_match),
    "json.marshal": (1, lambda v: json.dumps(to_json(v), sort_keys=True,
                                             separators=(",", ":"), ensure_ascii=False)),
    "strings.reverse": (1, lambda s: _str(s)[::-1]),
    "numbers.range": (2, lambda a, b: list(range(int(_num(a)), int(_num(b)) + 1))
                      if a <= b else list(range(int(a), int(b) - 1, -1))),
}

FORBIDDEN = ("http.send", "net.", "opa.runtime", "io.", "rego.parse_module", "trace",
             "time.now_ns", "uuid.", "rand.", "crypto.", "glob.", "providers.")


def _raise():
    raise _Undefined()


def _intersect_all(s):
    sets = _coll_values(s)
    if not sets:
        return RSet()
    out = None
    for x in sets:
        if not isinstance(x, RSet):
            raise _Undefined()
        out = x if out is None else RSet(v for v in out.values() if v in x)
    return out


class _CmpKey:
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return compare(self.v, other.v) < 0


# ------------------------------------------------------------------ evaluation


class Policy:
    """Compiled set of modules plus static data."""

    def __init__(self, sources, data=None):
        self.data = data if data is not None else {}
        self.rules = {}  # (package tuple, name) -> [Rule]
        self.packages = set()
        self.imports = {}  # package -> alias map
        for fname in sorted(sources):
            try:
                mod = parse_module(sources[fname])
            except RegoParseError as exc:
                raise RegoParseError("%s:%s: %s" % (fname, exc.line, exc.message), exc.line)
            self.packages.add(mod.package)
            self.imports.setdefault(mod.package, {}).update(mod.imports)
            for r in mod.rules:
                self.rules.setdefault((mod.package, r.name), []).append(r)
        for (pkg, name), rules in self.rules.items():
            kinds = {r.kind for r in rules}
            if len(kinds) > 1:
                raise RegoParseError("conflicting definitions for rule %s" % name,
                                     rules[0].line)
            for r in rules:
                self._check_calls(pkg, r)

    def _check_calls(self, pkg, rule):
        def walk(node):
            if isinstance(node, tuple):
                if node and node[0] == "call":
                    fname = node[1]
                    if fname.startswith(FORBIDDEN) or fname == "trace":
                        raise RegoParseError("builtin %s is not allowed" % fname, rule.line)
                    if self.lookup_func(pkg, fname) is None and fname not in BUILTINS:
                        raise RegoParseError("unknown function %s" % fname, rule.line)
                for x in node:
                    walk(x)
            elif isinstance(node, list):
                for x in node:
                    walk(x)
        walk(rule.key)
        walk(rule.value)
        walk(rule.args)
        walk(rule.body)
        walk(rule.elses)

    def lookup_func(self, pkg, fname):
        parts = fname.split(".")
        if len(parts) == 1:
            rules = self.rules.get((pkg, fname))
        elif parts[0] == "data":
            rules = self.rules.get((tuple(parts[1:-1]), parts[-1]))
        else:
            rules = None
        if rules and rules[0].kind == "func":
            return rules
        return None

    def has_rule(self, pkg, name):
        return (tuple(pkg), name) in self.rules

    def rule_kind(self, pkg, name):
        rules = self.rules.get((tuple(pkg), name))
        return rules[0].kind if rules else None

    def evaluate(self, pkg, names, input_doc, timeout=0.5, now_ns=0):
        ev = Evaluator(self, input_doc, time.monotonic() + timeout)
        out = {}
        for name in names:
            v = ev.rule_value(tuple(pkg), name)
            out[name] = None if v is UNBOUND else to_json(v)
        return out


class Evaluator:
    def __init__(self, policy, input_doc, deadline):
        self.policy = policy
        self.input = input_doc
        self.deadline = deadline
        self.cache = {}
        self.steps = 0
        self.in_progress = set()

    def tick(self):
        self.steps += 1
        if self.steps & 127 == 0 and time.monotonic() > self.deadline:
            raise RegoTimeout("policy evaluation exceeded the time budget")

    # rules
    def rule_value(self, pkg, name):
        key = (pkg, name)
        if key in self.cache:
            return self.cache[key]
        rules = self.policy.rules.get(key)
        if not rules:
            return UNBOUND
        if key in self.in_progress:
            raise RegoEvalError("recursive rule %s" % name)
        self.in_progress.add(key)
        try:
            kind = rules[0].kind
            if kind == "set":
                result = RSet()
                for r in rules:
                    for env in self.eval_body(r.body, {}, pkg):
                        for v, _ in self.eval(r.key, env, pkg):
                            result.add(v)
            elif kind == "object":
                result = {}
                for r in rules:
                    for env in self.eval_body(r.body, {}, pkg):
                        for k, env2 in self.eval(r.key, env, pkg):
                            for v, _ in self.eval(r.value, env2, pkg):
                                if not isinstance(k, str):
                                    k = json.dumps(to_json(k), sort_keys=True)
                                if k in result and not equal(result[k], v):
                                    raise RegoEvalError("conflicting object keys in %s" % name)
                                result[k] = v
            elif kind == "func":
                raise RegoEvalError("function %s referenced without arguments" % name)
            else:
                result = UNBOUND
                default = UNBOUND
                for r in rules:
                    if r.is_default:
                        for v, _ in self.eval(r.value, {}, pkg):
                            default = v
                            break
                        continue
                    v = self._complete_value(r, {}, pkg)
                    if v is UNBOUND:
                        continue
                    if result is not UNBOUND and not equal(result, v):
                        raise RegoEvalError("complete rule %s produced conflicting values"
                                            % name)
                    result = v
                if result is UNBOUND:
                    result = default
        finally:
            self.in_progress.discard(key)
        self.cache[key] = result
        return result

    def _complete_value(self, r, env, pkg):
        branches = [(r.value, r.body)] + list(r.elses)
        for value, body in branches:
            for env2 in self.eval_body(body, env, pkg):
                for v, _ in self.eval(value, env2, pkg):
                    return v
        return UNBOUND

    def call_func(self, pkg, fname, args):
        rules = self.policy.lookup_func(pkg, fname)
        parts = fname.split(".")
        fpkg = pkg if len(parts) == 1 else tuple(parts[1:-1])
        results = []
        for r in rules:
            if len(r.args) != len(args):
                continue
            for env in self.unify_list(r.args, args, {}, fpkg):
                v = self._complete_value(r, env, fpkg)
                if v is not UNBOUND:
                    results.append(v)
                    break
        if not results:
            return UNBOUND
        first = results[0]
        for v in results[1:]:
            if not equal(v, first):
                raise RegoEvalError("function %s produced conflicting values" % fname)
        return first

    def unify_list(self, patterns, values, env, pkg):
        if not patterns:
            yield env
            return
        for env2 in self.unify_value(patterns[0], values[0], env, pkg):
            yield from self.unify_list(patterns[1:], values[1:], env2, pkg)

    # body
    def eval_body(self, lits, env, pkg, idx=0):
        if idx == len(lits):
            yield env
            return
        for env2 in self.eval_literal(lits[idx], env, pkg):
            yield from self.eval_body(lits, env2, pkg, idx + 1)

    def is_unbound(self, name, env, pkg):
        if name == "_":
            return True
        if name in env:
            return env[name] is UNBOUND
        if name in ("input", "data"):
            return False
        if self.policy.has_rule(pkg, name) or name in self.policy.imports.get(pkg, {}):
            return False
        return True

    def eval_literal(self, lit, env, pkg):
        self.tick()
        kind = lit[0]
        if kind == "expr":
            for v, env2 in self.eval(lit[1], env, pkg):
                if v is not False:
                    yield env2
        elif kind == "not":
            for _ in self.eval_literal(lit[1], env, pkg):
                return
            yield env
        elif kind == "some":
            env2 = dict(env)
            for n in lit[1]:
                env2[n] = UNBOUND
            yield env2
        elif kind == "assign":
            for v, env2 in self.eval(lit[2], env, pkg):
                yield from self.bind_pattern(lit[1], v, env2, pkg, fresh=True)
        elif kind == "unify":
            lhs, rhs = lit[1], lit[2]
            if self._pattern_unbound(lhs, env, pkg):
                for v, env2 in self.eval(rhs, env, pkg):
                    yield from self.unify_value(lhs, v, env2, pkg)
            else:
                for v, env2 in self.eval(lhs, env, pkg):
                    yield from self.unify_value(rhs, v, env2, pkg)
        elif kind == "somein":
            _, key, val, coll = lit
            for c, env2 in self.eval(coll, env, pkg):
                for k, v in self.iter_coll(c):
                    for env3 in self.unify_value(val, v, env2, pkg, fresh=True):
                        if key is None:
                            yield env3
                        else:
                            yield from self.unify_value(key, k, env3, pkg, fresh=True)
        elif kind == "every":
            _, key, val, coll, body = lit
            for c, env2 in self.eval(coll, env, pkg):
                ok = True
                for k, v in self.iter_coll(c):
                    sub = dict(env2)
                    if key is not None and key[0] == "var":
                        sub[key[1]] = k
                    if val[0] == "var":
                        sub[val[1]] = v
                    if not any(True for _ in self.eval_body(body, sub, pkg)):
                        ok = False
                        break
                if ok:
                    yield env2
        else:  # pragma: no cover
            raise RegoEvalError("unknown literal %s" % kind)

    def _pattern_unbound(self, node, env, pkg):
        if node[0] == "var":
            return self.is_unbound(node[1], env, pkg)
        if node[0] == "array":
            return any(self._pattern_unbound(x, env, pkg) for x in node[1])
        if node[0] == "object":
            return any(self._pattern_unbound(v, env, pkg) for _, v in node[1])
        return False

    def bind_pattern(self, pattern, value, env, pkg, fresh=False):
        yield from self.unify_value(pattern, value, env, pkg, fresh=fresh)

    def unify_value(self, pattern, value, env, pkg, fresh=False):
        kind = pattern[0]
        if kind == "var":
            name = pattern[1]
            if name == "_":
                yield env
                return
            if fresh or self.is_unbound(name, env, pkg):
                env2 = dict(env)
                env2[name] = value
                yield env2
                return
        if kind == "array" and isinstance(value, list):
            if len(pattern[1]) != len(value):
                return
            yield from self._unify_seq(pattern[1], value, env, pkg, fresh)
            return
        if kind == "object" and isinstance(value, dict) and len(pattern[1]) == len(value):
            pats, vals = [], []
            for kn, vn in pattern[1]:
                ks = [k for k, _ in self.eval(kn, env, pkg)]
                if not ks or not isinstance(ks[0], str) or ks[0] not in value:
                    return
                pats.append(vn)
                vals.append(value[ks[0]])
            yield from self._unify_seq(pats, vals, env, pkg, fresh)
            return
        for v, env2 in self.eval(pattern, env, pkg):
            if equal(v, value):
                yield env2

    def _unify_seq(self, pats, vals, env, pkg, fresh):
        if not pats:
            yield env
            return
        for env2 in self.unify_value(pats[0], vals[0], env, pkg, fresh):
            yield from self._unify_seq(pats[1:], vals[1:], env2, pkg, fresh)

    @staticmethod
    def iter_coll(c):
        if isinstance(c, list):
            return list(enumerate(c))
        if isinstance(c, dict):
            return [(k, c[k]) for k in sorted(c)]
        if isinstance(c, RSet):
            return [(v, v) for v in c.values()]
        return []

    # expressions
    def eval(self, node, env, pkg):
        self.tick()
        kind = node[0]
        if kind == "const":
            yield node[1], env
        elif kind == "var":
            name = node[1]
            if name in env:
                if env[name] is not UNBOUND:
                    yield env[name], env
            elif name == "input":
                if self.input is not None:
                    yield self.input, env
            elif name == "data":
                v = self.data_doc(())
                yield v, env
            elif self.policy.has_rule(pkg, name):
                v = self.rule_value(pkg, name)
                if v is not UNBOUND:
                    yield v, env
            elif name in self.policy.imports.get(pkg, {}):
                yield from self.eval(self.policy.imports[pkg][name], env, pkg)
        elif kind == "ref":
            yield from self.eval_ref(node, env, pkg)
        elif kind == "call":
            yield from self.eval_call(node, env, pkg)
        elif kind == "array":
            for vals, env2 in self.eval_seq(node[1], env, pkg):
                yield list(vals), env2
        elif kind == "set":
            for vals, env2 in self.eval_seq(node[1], env, pkg):
                yield RSet(vals), env2
        elif kind == "object":
            flat = [x for kv in node[1] for x in kv]
            for vals, env2 in self.eval_seq(flat, env, pkg):
                obj = {}
                for i in range(0, len(vals), 2):
                    k = vals[i]
                    if not isinstance(k, str):
                        k = json.dumps(to_json(k), sort_keys=True)
                    obj[k] = vals[i + 1]
                yield obj, env2
        elif kind == "acomp":
            yield [v for e in self.eval_body(node[2], env, pkg)
                   for v, _ in self.eval(node[1], e, pkg)], env
        elif kind == "scomp":
            yield RSet(v for e in self.eval_body(node[2], env, pkg)
                       for v, _ in self.eval(node[1], e, pkg)), env
        elif kind == "ocomp":
            obj = {}
            for e in self.eval_body(node[3], env, pkg):
                for k, e2 in self.eval(node[1], e, pkg):
                    for v, _ in self.eval(node[2], e2, pkg):
                        if not isinstance(k, str):
                            k = json.dumps(to_json(k), sort_keys=True)
                        obj[k] = v
            yield obj, env
        elif kind == "binop":
            yield from self.eval_binop(node, env, pkg)
        elif kind == "neg":
            for v, env2 in self.eval(node[1], env, pkg):
                if is_num(v):
                    yield -v, env2
        elif kind == "member":
            for x, env2 in self.eval(node[2], env, pkg):
                for c, env3 in self.eval(node[3], env2, pkg):
                    yield any(equal(x, v) for _, v in self.iter_coll(c)), env3
        else:  # pragma: no cover
            raise RegoEvalError("unknown expression %s" % kind)

    def eval_seq(self, nodes, env, pkg, acc=()):
        if not nodes:
            yield acc, env
            return
        for v, env2 in self.eval(nodes[0], env, pkg):
            yield from self.eval_seq(nodes[1:], env2, pkg, acc + (v,))

    def eval_call(self, node, env, pkg):
        _, fname, args = node
        for vals, env2 in self.eval_seq(args, env, pkg):
            if self.policy.lookup_func(pkg, fname) is not None:
                v = self.call_func(pkg, fname, list(vals))
                if v is not UNBOUND:
                    yield v, env2
                continue
            arity, fn = BUILTINS[fname]
            if arity != len(vals):
                raise RegoEvalError("%s expects %d arguments" % (fname, arity))
            try:
                v = fn(*vals)
            except _Undefined:
                continue
            except (TypeError, ValueError, KeyError, IndexError, AttributeError,
                    ZeroDivisionError, OverflowError):
                continue
            yield _norm_num(v) if isinstance(v, float) else v, env2

    ARITH = {
        "+": lambda a, b: a + b,
        "-": lambda a, b: a - b,
        "*": lambda a, b: a * b,
        "/": _div_safe,
        "%": lambda a, b: a % b if b != 0 else _raise(),
    }

    def eval_binop(self, node, env, pkg):
        _, op, ln, rn = node
        for a, env2 in self.eval(ln, env, pkg):
            for b, env3 in self.eval(rn, env2, pkg):
                if op == "==":
                    yield equal(a, b), env3
                elif op == "!=":
                    yield not equal(a, b), env3
                elif op in ("<", ">", "<=", ">="):
                    c = compare(a, b)
                    yield {"<": c < 0, ">": c > 0, "<=": c <= 0, ">=": c >= 0}[op], env3
                elif op == "&":
                    if isinstance(a, RSet) and isinstance(b, RSet):
                        yield RSet(v for v in a.values() if v in b), env3
                elif op == "-" and isinstance(a, RSet) and isinstance(b, RSet):
                    yield RSet(v for v in a.values() if v not in b), env3
                elif is_num(a) and is_num(b):
                    try:
                        yield _norm_num(self.ARITH[op](a, b)), env3
                    except (_Undefined, OverflowError):
                        continue

    def data_doc(self, path):
        """Materialises the data document at `path` (static data + rules)."""
        rules_here = {}
        for (pkg, name) in self.policy.rules:
            full = pkg + (name,)
            if full[:len(path)] == path and len(full) > len(path):
                rules_here.setdefault(full[len(path)], True)
        if (path[:-1], path[-1] if path else None) in self.policy.rules:
            return self.rule_value(path[:-1], path[-1])
        static = self.data_static(path)
        if not rules_here:
            return static
        out = dict(static) if isinstance(static, dict) else {}
        for seg in sorted(rules_here):
            if self.policy.rule_kind(path, seg) == "func":
                continue
            v = self.data_doc(path + (seg,))
            if v is not UNBOUND:
                out[seg] = v
        return out

    def data_static(self, path):
        cur = self.policy.data
        for seg in path:
            if isinstance(cur, dict) and seg in cur:
                cur = cur[seg]
            else:
                return UNBOUND
        return cur

    def _is_data_prefix(self, path):
        for (pkg, name) in self.policy.rules:
            full = pkg + (name,)
            if full[:len(path)] == path:
                return True
        return False

    def eval_ref(self, node, env, pkg):
        _, base, segs = node
        if base[0] == "var" and base[1] == "data" and "data" not in env:
            yield from self._walk_data((), segs, env, pkg)
            return
        if base[0] == "var" and base[1] in self.policy.imports.get(pkg, {}) \
                and base[1] not in env:
            imp = self.policy.imports[pkg][base[1]]
            yield from self.eval_ref(("ref", imp[1], imp[2] + segs), env, pkg)
            return
        for v, env2 in self.eval(base, env, pkg):
            yield from self._walk(v, segs, env2, pkg)

    def _walk_data(self, path, segs, env, pkg):
        # follow constant segments virtually while they address rules/packages
        i = 0
        while i < len(segs):
            seg = segs[i]
            if seg[0] == "var" and self.is_unbound(seg[1], env, pkg):
                break
            vals = list(self.eval(seg, env, pkg))
            if len(vals) != 1 or not isinstance(vals[0][0], str):
                break
            key, env = vals[0]
            newpath = path + (key,)
            if (path, key) in self.policy.rules:
                v = self.rule_value(path, key)
                if v is UNBOUND:
                    return
                yield from self._walk(v, segs[i + 1:], env, pkg)
                return
            if not self._is_data_prefix(newpath):
                v = self.data_static(newpath)
                if v is UNBOUND:
                    return
                yield from self._walk(v, segs[i + 1:], env, pkg)
                return
            path = newpath
            i += 1
        doc = self.data_doc(path)
        if doc is UNBOUND:
            return
        yield from self._walk(doc, segs[i:], env, pkg)

    def _walk(self, value, segs, env, pkg):
        if not segs:
            yield value, env
            return
        self.tick()
        seg = segs[0]
        if seg[0] == "var" and self.is_unbound(seg[1], env, pkg):
            for k, v in self.iter_coll(value):
                env2 = env
                if seg[1] != "_":
                    env2 = dict(env)
                    env2[seg[1]] = k
                yield from self._walk(v, segs[1:], env2, pkg)
            return
        for k, env2 in self.eval(seg, env, pkg):
            if isinstance(value, dict):
                if isinstance(k, str) and k in value:
                    yield from self._walk(value[k], segs[1:], env2, pkg)
            elif isinstance(value, list):
                if is_num(k) and float(k).is_integer() and 0 <= k < len(value):
                    yield from self._walk(value[int(k)], segs[1:], env2, pkg)
            elif isinstance(value, RSet):
                if k in value:
                    yield from self._walk(k, segs[1:], env2, pkg)
