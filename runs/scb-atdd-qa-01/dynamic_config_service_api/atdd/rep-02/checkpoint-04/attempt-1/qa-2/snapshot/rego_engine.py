"""A small, deterministic, sandboxed interpreter for a practical subset of Rego.

Supported:
  * ``package`` / ``import`` (imports are accepted and ignored)
  * complete rules  ``p { ... }``, ``p = v { ... }``, ``p := v``, ``default p = v``,
    ``p if { ... }`` / ``p if expr``
  * partial set rules ``deny[v] { ... }`` and ``deny contains v if { ... }``
  * partial object rules ``p[k] = v { ... }``
  * functions ``f(x, y) = z { ... }`` / ``f(x) { ... }``
  * bodies with ``:=``, ``=`` (unification), comparisons, ``not``, ``some``,
    ``some x in xs`` / ``some k, v in xs``, ``x in xs``, iteration through
    references (``xs[_]``, ``xs[i]``), comprehensions, arithmetic, and a set of
    pure builtins.

There is no file, network or environment access: unknown functions (including
``http.send``, ``opa.runtime`` ...) are rejected when the bundle is compiled.
"""

import json
import math
import re
import time


class RegoError(Exception):
    pass


class EvalTimeout(Exception):
    pass


class _Undefined(Exception):
    """Raised by builtins to signal an undefined result."""


# ------------------------------------------------------------------ values


class RSet:
    """A Rego set; keeps insertion order but compares as a set."""

    __slots__ = ("items", "keys")

    def __init__(self, items=()):
        self.items = []
        self.keys = set()
        for it in items:
            self.add(it)

    def add(self, v):
        k = vkey(v)
        if k not in self.keys:
            self.keys.add(k)
            self.items.append(v)

    def __contains__(self, v):
        return vkey(v) in self.keys

    def __len__(self):
        return len(self.items)

    def __iter__(self):
        return iter(self.items)


def vkey(v):
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def to_json(v):
    if isinstance(v, RSet):
        return sorted((to_json(x) for x in v.items), key=_sort_key)
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _type_rank(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1
    if isinstance(v, (int, float)):
        return 2
    if isinstance(v, str):
        return 3
    if isinstance(v, list):
        return 4
    if isinstance(v, dict):
        return 5
    return 6


def _sort_key(v):
    return (_type_rank(v), json.dumps(v, sort_keys=True) if _type_rank(v) >= 4 else v if v is not None else 0)


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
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


def r_eq(a, b):
    ta, tb = type_name(a), type_name(b)
    if ta != tb:
        return False
    if ta in ("array", "object", "set"):
        return vkey(a) == vkey(b)
    return a == b


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _num_out(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    return v


# ------------------------------------------------------------------ lexer

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>[ \t\r]+)
  | (?P<comment>\#[^\n]*)
  | (?P<nl>\n)
  | (?P<number>\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)
  | (?P<string>"(?:[^"\\\n]|\\.)*")
  | (?P<raw>`[^`]*`)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>:=|==|!=|<=|>=|[<>=+\-*/%|&\[\]{}(),.;:])
    """,
    re.VERBOSE,
)

KEYWORDS = {"package", "import", "default", "not", "some", "if", "contains", "in", "else",
            "with", "as", "every", "true", "false", "null"}


def tokenize(src):
    toks = []
    pos = 0
    line = 1
    n = len(src)
    while pos < n:
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise RegoError("unexpected character %r at line %d" % (src[pos], line))
        kind = m.lastgroup
        text = m.group(kind)
        pos = m.end()
        if kind in ("ws", "comment"):
            continue
        if kind == "nl":
            line += 1
            toks.append(("nl", "\n", line - 1))
            continue
        if kind == "string":
            try:
                text = json.loads(text)
            except ValueError:
                raise RegoError("invalid string literal at line %d" % line)
            toks.append(("str", text, line))
        elif kind == "raw":
            line += text.count("\n")
            toks.append(("str", text[1:-1], line))
        elif kind == "number":
            v = float(text) if any(c in text for c in ".eE") else int(text)
            toks.append(("num", v, line))
        elif kind == "ident":
            toks.append(("kw" if text in KEYWORDS else "id", text, line))
        else:
            toks.append(("op", text, line))
    toks.append(("eof", None, line))
    return toks


# ------------------------------------------------------------------ parser


class Rule:
    __slots__ = ("name", "kind", "key", "value", "body", "args", "is_default")

    def __init__(self, name, kind, key=None, value=None, body=None, args=None, is_default=False):
        self.name = name
        self.kind = kind  # complete | set | object | func
        self.key = key
        self.value = value
        self.body = body or []
        self.args = args
        self.is_default = is_default


class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.i = 0
        self.depth = 0  # >0 when newlines are insignificant

    # token helpers
    def _skip(self):
        if self.depth > 0:
            while self.toks[self.i][0] == "nl":
                self.i += 1

    def peek(self, k=0):
        self._skip()
        j = self.i
        seen = 0
        while True:
            t = self.toks[j]
            if self.depth > 0 and t[0] == "nl":
                j += 1
                continue
            if seen == k:
                return t
            seen += 1
            j += 1

    def next(self):
        self._skip()
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, kind, text=None):
        t = self.peek()
        return t[0] == kind and (text is None or t[1] == text)

    def at_op(self, text):
        return self.at("op", text)

    def expect(self, kind, text=None):
        t = self.next()
        if t[0] != kind or (text is not None and t[1] != text):
            raise RegoError("expected %s at line %d, got %r" % (text or kind, t[2], t[1]))
        return t

    def skip_nl(self):
        while self.toks[self.i][0] == "nl" or (self.toks[self.i][0] == "op" and self.toks[self.i][1] == ";"):
            self.i += 1

    # module
    def parse_module(self):
        self.skip_nl()
        self.expect("kw", "package")
        pkg = [self.expect("id")[1]]
        while self.at_op("."):
            self.next()
            pkg.append(self.expect("id")[1])
        rules = []
        self.skip_nl()
        while self.at("kw", "import"):
            self.next()
            while not self.at("nl") and not self.at("eof"):
                self.next()
            self.skip_nl()
        while not self.at("eof"):
            rules.extend(self.parse_rule())
            self.skip_nl()
        return ".".join(pkg), rules

    def parse_rule(self):
        is_default = False
        if self.at("kw", "default"):
            self.next()
            is_default = True
        t = self.expect("id")
        name = t[1]
        if is_default:
            if not (self.at_op("=") or self.at_op(":=")):
                raise RegoError("default rule needs a value at line %d" % t[2])
            self.next()
            value = self.parse_expr()
            return [Rule(name, "complete", value=value, is_default=True)]
        kind, key, value, args = "complete", None, None, None
        if self.at_op("("):
            self.next()
            self.depth += 1
            args = []
            while not self.at_op(")"):
                args.append(self.parse_expr())
                if self.at_op(","):
                    self.next()
            self.depth -= 1
            self.expect("op", ")")
            kind = "func"
        elif self.at_op("["):
            self.next()
            self.depth += 1
            key = self.parse_expr()
            self.depth -= 1
            self.expect("op", "]")
            kind = "set"
        elif self.at("kw", "contains"):
            self.next()
            key = self.parse_expr()
            kind = "set"
        if self.at_op("=") or self.at_op(":="):
            self.next()
            value = self.parse_expr()
            if kind == "set":
                kind = "object"
        if value is None:
            value = ("lit", True)
        bodies = []
        has_if = False
        if self.at("kw", "if"):
            self.next()
            has_if = True
        if self.at_op("{"):
            bodies.append(self.parse_body_block())
        elif has_if:
            bodies.append([self.parse_stmt()])
        else:
            bodies.append([])
        rules = [Rule(name, kind, key=key, value=value, body=b, args=args) for b in bodies]
        # `else` chains are not supported, but multiple bodies `p { } { }` are
        while self.at_op("{"):
            rules.append(Rule(name, kind, key=key, value=value, body=self.parse_body_block(), args=args))
        if self.at("kw", "else"):
            raise RegoError("else is not supported (line %d)" % self.peek()[2])
        return rules

    def parse_body_block(self):
        self.expect("op", "{")
        saved = self.depth
        self.depth = 0
        stmts = self.parse_stmts("}")
        self.depth = saved
        self.expect("op", "}")
        return stmts

    def parse_stmts(self, closer):
        stmts = []
        self.skip_nl()
        while not (self.toks[self.i][0] == "op" and self.toks[self.i][1] == closer):
            if self.toks[self.i][0] == "eof":
                raise RegoError("unexpected end of module")
            stmts.append(self.parse_stmt())
            t = self.toks[self.i]
            if t[0] == "nl" or (t[0] == "op" and t[1] == ";"):
                self.skip_nl()
            elif not (t[0] == "op" and t[1] == closer):
                raise RegoError("unexpected %r at line %d" % (t[1], t[2]))
        return stmts

    def parse_stmt(self):
        if self.at("kw", "not"):
            self.next()
            return ("not", self.parse_stmt())
        if self.at("kw", "some"):
            self.next()
            names = [self.parse_expr_noin()]
            while self.at_op(","):
                self.next()
                names.append(self.parse_expr_noin())
            if self.at("kw", "in"):
                self.next()
                coll = self.parse_expr()
                if len(names) == 1:
                    return ("some_in", None, names[0], coll)
                if len(names) == 2:
                    return ("some_in", names[0], names[1], coll)
                raise RegoError("invalid some ... in")
            for n in names:
                if n[0] != "var":
                    raise RegoError("some expects variable names")
            return ("some", [n[1] for n in names])
        if self.at("kw", "every"):
            raise RegoError("every is not supported (line %d)" % self.peek()[2])
        left = self.parse_expr()
        if self.at_op(":="):
            self.next()
            return ("assign", left, self.parse_expr())
        if self.at_op("="):
            self.next()
            return ("unify", left, self.parse_expr())
        if self.at("kw", "with"):
            raise RegoError("with is not supported (line %d)" % self.peek()[2])
        return ("expr", left)

    # expressions
    def parse_expr(self):
        return self._parse_cmp(True)

    def parse_expr_noin(self):
        return self._parse_cmp(False)

    def _parse_cmp(self, allow_in):
        left = self.parse_arith()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("==", "!=", "<", "<=", ">", ">="):
                self.next()
                left = ("bin", t[1], left, self.parse_arith())
            elif allow_in and t[0] == "kw" and t[1] == "in":
                self.next()
                left = ("bin", "in", left, self.parse_arith())
            else:
                return left

    def parse_arith(self):
        left = self.parse_mul()
        while True:
            t = self.peek()
            if t[0] == "op" and t[1] in ("+", "-"):
                self.next()
                left = ("bin", t[1], left, self.parse_mul())
            elif t[0] == "op" and t[1] == "&":
                self.next()
                left = ("bin", "&", left, self.parse_mul())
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
        if self.at_op("-"):
            self.next()
            inner = self.parse_unary()
            if inner[0] == "lit" and is_num(inner[1]):
                return ("lit", -inner[1])
            return ("neg", inner)
        return self.parse_postfix()

    def parse_postfix(self):
        t = self.peek()
        if t[0] == "id":
            self.next()
            node = ("var", t[1])
            segs = []
            dotted = [t[1]]
            while True:
                if self.toks[self.i][0] == "op" and self.toks[self.i][1] == "." :
                    self.i += 1
                    seg = self.next()
                    if seg[0] not in ("id", "kw"):
                        raise RegoError("invalid reference at line %d" % seg[2])
                    segs.append(("lit", seg[1]))
                    if dotted is not None:
                        dotted.append(seg[1])
                elif self.toks[self.i][0] == "op" and self.toks[self.i][1] == "[":
                    self.i += 1
                    self.depth += 1
                    segs.append(self.parse_expr())
                    self.depth -= 1
                    self.expect("op", "]")
                    dotted = None
                elif self.toks[self.i][0] == "op" and self.toks[self.i][1] == "(" and dotted is not None:
                    self.i += 1
                    self.depth += 1
                    args = []
                    while not self.at_op(")"):
                        args.append(self.parse_expr())
                        if self.at_op(","):
                            self.next()
                        elif not self.at_op(")"):
                            raise RegoError("expected , or ) at line %d" % self.peek()[2])
                    self.depth -= 1
                    self.expect("op", ")")
                    call = ("call", ".".join(dotted), args)
                    dotted = None
                    node, segs = call, []
                    # allow indexing call results: f(x)[0]
                    continue
                else:
                    break
            if segs:
                return ("ref", node, segs)
            return node
        return self.parse_primary()

    def parse_primary(self):
        t = self.next()
        kind, val = t[0], t[1]
        if kind == "num" or kind == "str":
            return self._index_literal(("lit", val))
        if kind == "kw" and val in ("true", "false", "null"):
            return ("lit", {"true": True, "false": False, "null": None}[val])
        if kind == "op" and val == "(":
            self.depth += 1
            e = self.parse_expr()
            self.depth -= 1
            self.expect("op", ")")
            return self._index_literal(e)
        if kind == "op" and val == "[":
            self.depth += 1
            if self.at_op("]"):
                self.depth -= 1
                self.next()
                return self._index_literal(("arr", []))
            first = self.parse_expr()
            if self.at_op("|"):
                self.next()
                body = self._comp_body("]")
                self.depth -= 1
                self.expect("op", "]")
                return self._index_literal(("arrc", first, body))
            items = [first]
            while self.at_op(","):
                self.next()
                if self.at_op("]"):
                    break
                items.append(self.parse_expr())
            self.depth -= 1
            self.expect("op", "]")
            return self._index_literal(("arr", items))
        if kind == "op" and val == "{":
            self.depth += 1
            if self.at_op("}"):
                self.depth -= 1
                self.next()
                return self._index_literal(("obj", []))
            first = self.parse_expr()
            if self.at_op(":"):
                self.next()
                fval = self.parse_expr()
                if self.at_op("|"):
                    self.next()
                    body = self._comp_body("}")
                    self.depth -= 1
                    self.expect("op", "}")
                    return ("objc", first, fval, body)
                pairs = [(first, fval)]
                while self.at_op(","):
                    self.next()
                    if self.at_op("}"):
                        break
                    k = self.parse_expr()
                    self.expect("op", ":")
                    pairs.append((k, self.parse_expr()))
                self.depth -= 1
                self.expect("op", "}")
                return self._index_literal(("obj", pairs))
            if self.at_op("|"):
                self.next()
                body = self._comp_body("}")
                self.depth -= 1
                self.expect("op", "}")
                return ("setc", first, body)
            items = [first]
            while self.at_op(","):
                self.next()
                if self.at_op("}"):
                    break
                items.append(self.parse_expr())
            self.depth -= 1
            self.expect("op", "}")
            return ("set", items)
        raise RegoError("unexpected %r at line %d" % (val, t[2]))

    def _index_literal(self, node):
        segs = []
        while self.toks[self.i][0] == "op" and self.toks[self.i][1] in ("[", "."):
            if self.toks[self.i][1] == ".":
                self.i += 1
                segs.append(("lit", self.expect("id")[1]))
            else:
                self.i += 1
                self.depth += 1
                segs.append(self.parse_expr())
                self.depth -= 1
                self.expect("op", "]")
        return ("ref", node, segs) if segs else node

    def _comp_body(self, closer):
        saved = self.depth
        self.depth = 0
        stmts = self.parse_stmts(closer)
        self.depth = saved
        return stmts


# ------------------------------------------------------------------ builtins


def _need(cond):
    if not cond:
        raise _Undefined()


def _fmt_value(v):
    if isinstance(v, str):
        return v
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


_FMT_RE = re.compile(r"%(-?\d*(?:\.\d+)?)([vsdfqgetxX%])")


def b_sprintf(fmt, args):
    _need(isinstance(fmt, str) and isinstance(args, list))
    it = iter(args)

    def rep(m):
        flags, verb = m.group(1), m.group(2)
        if verb == "%":
            return "%"
        try:
            v = next(it)
        except StopIteration:
            return "%!" + verb + "(MISSING)"
        if verb in ("v", "s"):
            s = _fmt_value(v)
        elif verb == "q":
            s = json.dumps(v, ensure_ascii=False) if isinstance(v, str) else _fmt_value(v)
        elif verb == "d":
            s = str(int(v)) if is_num(v) else _fmt_value(v)
        elif verb in ("f", "g", "e"):
            if not is_num(v):
                s = _fmt_value(v)
            else:
                prec = flags.split(".")[1] if "." in flags else ("6" if verb != "g" else "")
                s = ("%." + prec + verb) % v if prec else ("%" + verb) % v
                flags = flags.split(".")[0]
        elif verb in ("x", "X"):
            s = ("%" + verb) % int(v) if is_num(v) else _fmt_value(v)
        else:
            s = _fmt_value(v)
        width = flags.split(".")[0] if flags else ""
        if width and width not in ("-",):
            w = int(width)
            s = s.ljust(-w) if w < 0 else s.rjust(w)
        return s

    return _FMT_RE.sub(rep, fmt)


def _coll_values(c):
    if isinstance(c, dict):
        return list(c.values())
    if isinstance(c, (list, RSet)):
        return list(c)
    raise _Undefined()


def b_count(c):
    _need(isinstance(c, (list, dict, RSet, str)))
    return len(c)


def b_sum(c):
    vals = _coll_values(c)
    _need(all(is_num(x) for x in vals))
    return _num_out(sum(vals))


def b_max(c):
    vals = _coll_values(c)
    _need(vals)
    return max(vals, key=_sort_key)


def b_min(c):
    vals = _coll_values(c)
    _need(vals)
    return min(vals, key=_sort_key)


def b_sort(c):
    vals = _coll_values(c)
    return sorted(vals, key=lambda v: _sort_key(to_json(v)))


def b_object_get(obj, key, default):
    _need(isinstance(obj, dict))
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and isinstance(k, str) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and is_num(k) and 0 <= int(k) < len(cur):
                cur = cur[int(k)]
            else:
                return default
        return cur
    return obj.get(key, default) if isinstance(key, str) else default


def b_to_number(v):
    if is_num(v):
        return v
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    _need(isinstance(v, str))
    try:
        f = float(v)
    except ValueError:
        raise _Undefined()
    _need(math.isfinite(f))
    return _num_out(f) if "." in v or "e" in v.lower() else int(f)


def _s(*vals):
    _need(all(isinstance(v, str) for v in vals))


def _str_fn(fn, n):
    def wrapper(*args):
        _s(*args[:n])
        return fn(*args)
    return wrapper


def b_concat(sep, coll):
    vals = _coll_values(coll)
    _need(isinstance(sep, str) and all(isinstance(v, str) for v in vals))
    return sep.join(vals)


def b_substring(s, start, length):
    _need(isinstance(s, str) and is_num(start) and is_num(length))
    start = int(start)
    if length < 0:
        return s[start:]
    return s[start:start + int(length)]


def b_regex_match(pattern, value):
    _s(pattern, value)
    try:
        return re.search(pattern, value) is not None
    except re.error:
        raise _Undefined()


def b_union(sets):
    out = RSet()
    for s in _coll_values(sets):
        _need(isinstance(s, RSet))
        for x in s:
            out.add(x)
    return out


def b_json_marshal(v):
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def b_round(v):
    _need(is_num(v))
    return int(math.floor(v + 0.5)) if v >= 0 else -int(math.floor(-v + 0.5))


BUILTINS = {
    "count": (1, b_count),
    "sum": (1, b_sum),
    "max": (1, b_max),
    "min": (1, b_min),
    "sort": (1, b_sort),
    "abs": (1, lambda v: (_need(is_num(v)), abs(v))[1]),
    "round": (1, b_round),
    "ceil": (1, lambda v: (_need(is_num(v)), math.ceil(v))[1]),
    "floor": (1, lambda v: (_need(is_num(v)), math.floor(v))[1]),
    "sprintf": (2, b_sprintf),
    "format_int": (2, lambda v, b: (_need(is_num(v) and b in (2, 8, 10, 16)),
                                    {2: "{:b}", 8: "{:o}", 10: "{:d}", 16: "{:x}"}[b].format(int(v)))[1]),
    "concat": (2, b_concat),
    "contains": (2, _str_fn(lambda a, b: b in a, 2)),
    "startswith": (2, _str_fn(lambda a, b: a.startswith(b), 2)),
    "endswith": (2, _str_fn(lambda a, b: a.endswith(b), 2)),
    "indexof": (2, _str_fn(lambda a, b: a.find(b), 2)),
    "lower": (1, _str_fn(lambda a: a.lower(), 1)),
    "upper": (1, _str_fn(lambda a: a.upper(), 1)),
    "trim_space": (1, _str_fn(lambda a: a.strip(), 1)),
    "trim": (2, _str_fn(lambda a, c: a.strip(c), 2)),
    "trim_prefix": (2, _str_fn(lambda a, p: a[len(p):] if a.startswith(p) else a, 2)),
    "trim_suffix": (2, _str_fn(lambda a, p: a[: -len(p)] if p and a.endswith(p) else a, 2)),
    "split": (2, _str_fn(lambda a, s: a.split(s), 2)),
    "replace": (3, _str_fn(lambda a, o, n: a.replace(o, n), 3)),
    "substring": (3, b_substring),
    "regex.match": (2, b_regex_match),
    "to_number": (1, b_to_number),
    "type_name": (1, type_name),
    "is_string": (1, lambda v: isinstance(v, str)),
    "is_number": (1, is_num),
    "is_boolean": (1, lambda v: isinstance(v, bool)),
    "is_array": (1, lambda v: isinstance(v, list)),
    "is_object": (1, lambda v: isinstance(v, dict)),
    "is_set": (1, lambda v: isinstance(v, RSet)),
    "is_null": (1, lambda v: v is None),
    "object.get": (3, b_object_get),
    "object.keys": (1, lambda o: (_need(isinstance(o, dict)), RSet(o.keys()))[1]),
    "array.concat": (2, lambda a, b: (_need(isinstance(a, list) and isinstance(b, list)), a + b)[1]),
    "array.slice": (3, lambda a, s, e: (_need(isinstance(a, list) and is_num(s) and is_num(e)),
                                       a[max(0, int(s)):max(0, int(e))])[1]),
    "union": (1, b_union),
    "json.marshal": (1, b_json_marshal),
}

FORBIDDEN_PREFIXES = ("http.", "net.", "opa.", "io.", "os.", "file.", "rego.", "time.", "rand.",
                      "uuid.", "crypto.", "trace", "print")


# ------------------------------------------------------------------ compiler


class Bundle:
    """Compiled set of modules for the ``guardrails`` package."""

    def __init__(self, modules, data):
        self.rules = {}
        self.data = data if isinstance(data, dict) else {}
        packages = set()
        for fname in sorted(modules):
            src = modules[fname]
            if not isinstance(src, str):
                raise RegoError("module %s must be a string" % fname)
            try:
                pkg, rules = Parser(src).parse_module()
            except RecursionError:
                raise RegoError("module %s is too deeply nested" % fname)
            except RegoError as e:
                raise RegoError("%s: %s" % (fname, e))
            packages.add(pkg)
            if pkg != "guardrails":
                continue
            for r in rules:
                self.rules.setdefault(r.name, []).append(r)
        if "guardrails" not in packages:
            raise RegoError("no module declares package guardrails")
        for name, defs in self.rules.items():
            kinds = {r.kind for r in defs}
            if len(kinds) > 1:
                raise RegoError("rule %s has conflicting definitions" % name)
        for ep in ("deny", "warn"):
            if ep in self.rules and self.rules[ep][0].kind not in ("set", "complete"):
                raise RegoError("%s must be a set of violations" % ep)
            if ep in self.rules and self.rules[ep][0].kind == "complete":
                for r in self.rules[ep]:
                    if r.value[0] in ("lit", "obj", "objc") and not (r.value[0] == "lit" and isinstance(r.value[1], list)):
                        raise RegoError("%s must evaluate to an array" % ep)
        if "deny" not in self.rules and "warn" not in self.rules:
            raise RegoError("bundle must define data.guardrails.deny and data.guardrails.warn")
        for defs in self.rules.values():
            for r in defs:
                self._check_calls(r)

    def _check_calls(self, rule):
        def walk(node):
            if isinstance(node, tuple):
                if node and node[0] == "call":
                    fn = node[1]
                    local = fn[len("data.guardrails."):] if fn.startswith("data.guardrails.") else fn
                    if fn.startswith(FORBIDDEN_PREFIXES):
                        raise RegoError("builtin %s is not allowed (no I/O or nondeterminism)" % fn)
                    if fn not in BUILTINS and not (local in self.rules and self.rules[local][0].kind == "func"):
                        raise RegoError("unknown function %s" % fn)
                for x in node:
                    walk(x)
            elif isinstance(node, list):
                for x in node:
                    walk(x)
        walk([rule.key, rule.value, rule.body, rule.args])

    def evaluate(self, input_doc, deadline):
        ev = Evaluator(self, input_doc, deadline)
        out = {}
        for ep in ("deny", "warn"):
            if ep not in self.rules:
                out[ep] = []
                continue
            val = ev.rule_value(ep)
            if val is _UNDEF:
                out[ep] = []
            elif isinstance(val, RSet):
                out[ep] = [to_json(x) for x in val.items]
            elif isinstance(val, list):
                out[ep] = [to_json(x) for x in val]
            else:
                raise RegoError("%s did not evaluate to an array" % ep)
        return out


_UNDEF = object()
_STEP_CHECK = 256


class Evaluator:
    def __init__(self, bundle, input_doc, deadline):
        self.bundle = bundle
        self.input = input_doc
        self.deadline = deadline
        self.cache = {}
        self.active = set()
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps % _STEP_CHECK == 0 and time.monotonic() > self.deadline:
            raise EvalTimeout()

    # rules
    def rule_value(self, name):
        if name in self.cache:
            return self.cache[name]
        if name in self.active:
            raise RegoError("recursion in rule %s" % name)
        defs = self.bundle.rules[name]
        self.active.add(name)
        try:
            kind = defs[0].kind
            if kind == "set":
                out = RSet()
                for r in defs:
                    for env in self.eval_body(r.body, 0, {}):
                        for v, _ in self.eval_term(r.key, env):
                            out.add(v)
                result = out
            elif kind == "object":
                out = {}
                for r in defs:
                    for env in self.eval_body(r.body, 0, {}):
                        for k, env2 in self.eval_term(r.key, env):
                            for v, _ in self.eval_term(r.value, env2):
                                if isinstance(k, str):
                                    out[k] = v
                result = out
            else:
                result = _UNDEF
                default = _UNDEF
                for r in defs:
                    if r.is_default:
                        for v, _ in self.eval_term(r.value, {}):
                            default = v
                        continue
                    for env in self.eval_body(r.body, 0, {}):
                        for v, _ in self.eval_term(r.value, env):
                            if result is _UNDEF:
                                result = v
                            elif not r_eq(result, v):
                                raise RegoError("complete rule %s produced conflicting values" % name)
                        if result is not _UNDEF and r.value[0] == "lit":
                            break
                if result is _UNDEF:
                    result = default
        finally:
            self.active.discard(name)
        self.cache[name] = result
        return result

    def call_function(self, name, args):
        defs = self.bundle.rules[name]
        key = (name, vkey(args))
        if key in self.active:
            raise RegoError("recursion in function %s" % name)
        self.active.add(key)
        try:
            result = _UNDEF
            for r in defs:
                if len(r.args) != len(args):
                    continue
                env = {}
                ok = True
                for pat, val in zip(r.args, args):
                    env = self.unify(pat, val, env)
                    if env is None:
                        ok = False
                        break
                if not ok:
                    continue
                for env2 in self.eval_body(r.body, 0, env):
                    for v, _ in self.eval_term(r.value, env2):
                        if result is _UNDEF:
                            result = v
                        elif not r_eq(result, v):
                            raise RegoError("function %s produced conflicting values" % name)
                    break
                if result is not _UNDEF:
                    break
            return result
        finally:
            self.active.discard(key)

    # bodies
    def eval_body(self, stmts, i, env):
        self.tick()
        if i == len(stmts):
            yield env
            return
        for env2 in self.eval_stmt(stmts[i], env):
            yield from self.eval_body(stmts, i + 1, env2)

    def eval_stmt(self, st, env):
        kind = st[0]
        if kind == "expr":
            node = st[1]
            for v, env2 in self.eval_term(node, env):
                if v is not False:
                    yield env2
        elif kind == "not":
            for _ in self.eval_stmt(st[1], env):
                return
            yield env
        elif kind == "assign" or kind == "unify":
            lhs, rhs = st[1], st[2]
            if kind == "unify" and self._has_unbound(rhs, env) and not self._has_unbound(lhs, env):
                lhs, rhs = rhs, lhs
            if kind == "assign" or self._has_unbound(lhs, env):
                for v, env2 in self.eval_term(rhs, env):
                    env3 = self.unify(lhs, v, env2, fresh=(kind == "assign"))
                    if env3 is not None:
                        yield env3
            else:
                for a, env2 in self.eval_term(lhs, env):
                    for b, env3 in self.eval_term(rhs, env2):
                        if r_eq(a, b):
                            yield env3
        elif kind == "some":
            env2 = dict(env)
            for n in st[1]:
                env2.pop(n, None)
            yield env2
        elif kind == "some_in":
            keyp, valp, coll = st[1], st[2], st[3]
            for c, env2 in self.eval_term(coll, env):
                for k, v in self._items(c):
                    e = self.unify(valp, v, env2, fresh=True)
                    if e is None:
                        continue
                    if keyp is not None:
                        e = self.unify(keyp, k, e, fresh=True)
                        if e is None:
                            continue
                    yield e
        else:
            raise RegoError("unknown statement")

    def _has_unbound(self, node, env):
        if node[0] == "var":
            n = node[1]
            return n == "_" or (n not in env and n not in ("input", "data") and n not in self.bundle.rules)
        if node[0] in ("arr",):
            return any(self._has_unbound(x, env) for x in node[1])
        if node[0] == "obj":
            return any(self._has_unbound(v, env) for _, v in node[1])
        return False

    @staticmethod
    def _items(c):
        if isinstance(c, dict):
            return list(c.items())
        if isinstance(c, list):
            return list(enumerate(c))
        if isinstance(c, RSet):
            return [(x, x) for x in c.items]
        return []

    def unify(self, pat, val, env, fresh=False):
        kind = pat[0]
        if kind == "var":
            n = pat[1]
            if n == "_":
                return env
            if n in env and not fresh:
                return env if r_eq(env[n], val) else None
            if not fresh and (n in ("input", "data") or n in self.bundle.rules):
                for v, _ in self.eval_term(pat, env):
                    return env if r_eq(v, val) else None
                return None
            env2 = dict(env)
            env2[n] = val
            return env2
        if kind == "arr":
            if not isinstance(val, list) or len(val) != len(pat[1]):
                return None
            for p, v in zip(pat[1], val):
                env = self.unify(p, v, env, fresh)
                if env is None:
                    return None
            return env
        if kind == "obj":
            if not isinstance(val, dict) or len(val) != len(pat[1]):
                return None
            for kp, vp in pat[1]:
                ks = list(self.eval_term(kp, env))
                if not ks or ks[0][0] not in val:
                    return None
                env = self.unify(vp, val[ks[0][0]], env, fresh)
                if env is None:
                    return None
            return env
        for v, env2 in self.eval_term(pat, env):
            if r_eq(v, val):
                return env2
        return None

    # terms
    def eval_term(self, node, env):
        self.tick()
        kind = node[0]
        if kind == "lit":
            yield node[1], env
        elif kind == "var":
            n = node[1]
            if n in env:
                yield env[n], env
            elif n == "input":
                yield self.input, env
            elif n == "data":
                yield self._data_root(), env
            elif n in self.bundle.rules and self.bundle.rules[n][0].kind != "func":
                v = self.rule_value(n)
                if v is not _UNDEF:
                    yield v, env
            # unbound variable -> undefined
        elif kind == "ref":
            yield from self.eval_ref(node, env)
        elif kind == "arr":
            yield from self._eval_list(node[1], 0, [], env, list)
        elif kind == "set":
            yield from self._eval_list(node[1], 0, [], env, RSet)
        elif kind == "obj":
            yield from self._eval_obj(node[1], 0, {}, env)
        elif kind == "arrc":
            out = []
            for e in self.eval_body(node[2], 0, env):
                for v, _ in self.eval_term(node[1], e):
                    out.append(v)
            yield out, env
        elif kind == "setc":
            out = RSet()
            for e in self.eval_body(node[2], 0, env):
                for v, _ in self.eval_term(node[1], e):
                    out.add(v)
            yield out, env
        elif kind == "objc":
            out = {}
            for e in self.eval_body(node[3], 0, env):
                for k, e2 in self.eval_term(node[1], e):
                    for v, _ in self.eval_term(node[2], e2):
                        if isinstance(k, str):
                            out[k] = v
            yield out, env
        elif kind == "call":
            yield from self.eval_call(node, env)
        elif kind == "neg":
            for v, e in self.eval_term(node[1], env):
                if is_num(v):
                    yield -v, e
        elif kind == "bin":
            yield from self.eval_bin(node, env)
        else:
            raise RegoError("unknown term")

    def _eval_list(self, items, i, acc, env, ctor):
        if i == len(items):
            yield (ctor(acc) if ctor is RSet else list(acc)), env
            return
        for v, e in self.eval_term(items[i], env):
            yield from self._eval_list(items, i + 1, acc + [v], e, ctor)

    def _eval_obj(self, pairs, i, acc, env):
        if i == len(pairs):
            yield dict(acc), env
            return
        kn, vn = pairs[i]
        for k, e in self.eval_term(kn, env):
            if not isinstance(k, str):
                k = _fmt_value(k)
            for v, e2 in self.eval_term(vn, e):
                acc2 = dict(acc)
                acc2[k] = v
                yield from self._eval_obj(pairs, i + 1, acc2, e2)

    def _data_root(self):
        root = dict(self.bundle.data)
        g = {}
        for name, defs in self.bundle.rules.items():
            if defs[0].kind != "func":
                v = self.rule_value(name)
                if v is not _UNDEF:
                    g[name] = v
        root["guardrails"] = g
        return root

    def eval_ref(self, node, env):
        head, segs = node[1], node[2]
        if head == ("var", "data") and "data" not in env:
            # data.guardrails.<rule> resolves lazily; everything else is bundle data
            if (len(segs) >= 2 and segs[0] == ("lit", "guardrails") and segs[1][0] == "lit"
                    and segs[1][1] in self.bundle.rules):
                v = self.rule_value(segs[1][1])
                if v is _UNDEF:
                    return
                yield from self._walk(v, segs, 2, env)
                return
            if segs and segs[0] == ("lit", "guardrails"):
                for v, e in self.eval_term(("var", "data"), env):
                    yield from self._walk(v, segs, 0, e)
                return
            yield from self._walk(self.bundle.data, segs, 0, env)
            return
        for base, e in self.eval_term(head, env):
            yield from self._walk(base, segs, 0, e)

    def _walk(self, cur, segs, i, env):
        self.tick()
        if i == len(segs):
            yield cur, env
            return
        seg = segs[i]
        if seg[0] == "var" and (seg[1] == "_" or (seg[1] not in env and seg[1] not in ("input", "data")
                                                  and seg[1] not in self.bundle.rules)):
            for k, v in self._items(cur):
                e = env if seg[1] == "_" else dict(env, **{seg[1]: k})
                yield from self._walk(v, segs, i + 1, e)
            return
        for k, e in self.eval_term(seg, env):
            found, v = self._index(cur, k)
            if found:
                yield from self._walk(v, segs, i + 1, e)

    @staticmethod
    def _index(cur, k):
        if isinstance(cur, dict):
            if isinstance(k, str) and k in cur:
                return True, cur[k]
            return False, None
        if isinstance(cur, list):
            if is_num(k) and float(k).is_integer() and 0 <= int(k) < len(cur):
                return True, cur[int(k)]
            return False, None
        if isinstance(cur, RSet):
            if k in cur:
                return True, k if not isinstance(k, (dict, list)) else k
            return False, None
        return False, None

    def eval_call(self, node, env):
        fname, args = node[1], node[2]
        local = fname[len("data.guardrails."):] if fname.startswith("data.guardrails.") else fname
        for vals, e in self._eval_list(args, 0, [], env, list):
            if local in self.bundle.rules and self.bundle.rules[local][0].kind == "func":
                v = self.call_function(local, vals)
                if v is not _UNDEF:
                    yield v, e
                continue
            arity, fn = BUILTINS[fname]
            if len(vals) != arity:
                continue
            try:
                v = fn(*vals)
            except (_Undefined, TypeError, ValueError, KeyError, IndexError, OverflowError, ZeroDivisionError):
                continue
            yield v, e

    def eval_bin(self, node, env):
        op, l, r = node[1], node[2], node[3]
        for a, e in self.eval_term(l, env):
            for b, e2 in self.eval_term(r, e):
                res = _binop(op, a, b)
                if res is not _UNDEF:
                    yield res, e2


def _binop(op, a, b):
    if op == "==":
        return r_eq(a, b)
    if op == "!=":
        return not r_eq(a, b)
    if op == "in":
        if isinstance(b, dict):
            return any(r_eq(a, v) for v in b.values())
        if isinstance(b, list):
            return any(r_eq(a, v) for v in b)
        if isinstance(b, RSet):
            return a in b
        return False
    if op in ("<", "<=", ">", ">="):
        if is_num(a) and is_num(b) or (isinstance(a, str) and isinstance(b, str)):
            return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
        return _UNDEF
    if op == "-" and isinstance(a, RSet) and isinstance(b, RSet):
        return RSet(x for x in a if x not in b)
    if op == "&" and isinstance(a, RSet) and isinstance(b, RSet):
        return RSet(x for x in a if x in b)
    if op in ("+", "-", "*", "/", "%"):
        if not (is_num(a) and is_num(b)):
            return _UNDEF
        if op == "+":
            return _num_out(a + b)
        if op == "-":
            return _num_out(a - b)
        if op == "*":
            return _num_out(a * b)
        if b == 0:
            return _UNDEF
        if op == "/":
            if isinstance(a, int) and isinstance(b, int) and a % b == 0:
                return a // b
            return _num_out(a / b)
        if isinstance(a, int) and isinstance(b, int):
            return int(math.fmod(a, b))
        return _UNDEF
    return _UNDEF


def compile_bundle(modules, data):
    """Compile and validate; raises RegoError with a human readable message."""
    return Bundle(modules, data)
