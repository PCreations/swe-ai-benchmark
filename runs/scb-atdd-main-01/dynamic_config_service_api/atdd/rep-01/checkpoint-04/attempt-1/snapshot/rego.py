"""A small, deterministic, sandboxed interpreter for a practical subset of Rego.

Supported:
  * ``package`` / ``import`` (future.keywords, rego.v1, data/input aliases)
  * complete rules (``name { body }``, ``name = term { body }``, ``name := term``),
    ``default`` rules, partial set rules (``name[x] { }``, ``name contains x if { }``),
    partial object rules (``name[k] = v { }``) and user functions (``f(x) = y { }``)
  * body statements: expressions, ``not``, ``some x, y``, ``some x in c``,
    ``some k, v in c``, ``:=``, ``=`` (unification with simple patterns), comparisons,
    membership (``in``), arithmetic and set operators, comprehensions
  * a pure built-in library (no I/O: no files, network, time or randomness).

Evaluation is bounded by a wall-clock deadline (``EvalTimeout``).
"""

import json
import math
import re
import time

# --------------------------------------------------------------------------- errors


class RegoError(Exception):
    """Parse / compile error (bundle invalid)."""

    def __init__(self, message, module=None, line=None):
        super().__init__(message)
        self.message = message
        self.module = module
        self.line = line

    def details(self):
        d = {"reason": self.message}
        if self.module is not None:
            d["module"] = self.module
        if self.line is not None:
            d["line"] = self.line
        return d


class EvalError(Exception):
    """Runtime error that aborts evaluation (e.g. conflicting complete rule)."""


class EvalTimeout(Exception):
    pass


class _Undefined(Exception):
    pass


# --------------------------------------------------------------------------- values


class RSet:
    """Immutable-ish set of JSON values keyed by canonical form."""

    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.items.setdefault(ckey(v), v)

    def __contains__(self, v):
        return ckey(v) in self.items

    def __iter__(self):
        for k in sorted(self.items):
            yield self.items[k]

    def __len__(self):
        return len(self.items)


def _plain(v):
    if isinstance(v, RSet):
        return {"$set": sorted(v.items)}
    if isinstance(v, float) and v.is_integer() and abs(v) < 2**63:
        return int(v)
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def ckey(v):
    return json.dumps(_plain(v), sort_keys=True, separators=(",", ":"))


def to_json(v):
    """Convert interpreter values into plain JSON values (sets -> sorted lists)."""
    if isinstance(v, RSet):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        return {str(k): to_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [to_json(x) for x in v]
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
    if isinstance(v, RSet):
        return "set"
    if isinstance(v, dict):
        return "object"
    return "unknown"


def equal(a, b):
    return ckey(a) == ckey(b)


# --------------------------------------------------------------------------- lexer

_OPS = [":=", "==", "!=", "<=", ">=", "<", ">", "=", "+", "-", "*", "/", "%", "|", "&",
        "{", "}", "[", "]", "(", ")", ",", ".", ":", ";"]
_NUM_RE = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def tokenize(src, module):
    toks = []
    i, line, n = 0, 1, len(src)
    while i < n:
        c = src[i]
        if c == "\n":
            toks.append(("NL", "\n", line))
            line += 1
            i += 1
        elif c in " \t\r":
            i += 1
        elif c == "#":
            while i < n and src[i] != "\n":
                i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while True:
                if j >= n or src[j] == "\n":
                    raise RegoError("unterminated string", module, line)
                ch = src[j]
                if ch == '"':
                    break
                if ch == "\\":
                    j += 1
                    if j >= n:
                        raise RegoError("unterminated string", module, line)
                    e = src[j]
                    simple = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f"}
                    if e in simple:
                        buf.append(simple[e])
                    elif e == "u" and j + 4 < n:
                        try:
                            buf.append(chr(int(src[j + 1:j + 5], 16)))
                        except ValueError:
                            raise RegoError("invalid escape", module, line)
                        j += 4
                    else:
                        raise RegoError("invalid escape", module, line)
                else:
                    buf.append(ch)
                j += 1
            toks.append(("STRING", "".join(buf), line))
            i = j + 1
        elif c == "`":
            j = src.find("`", i + 1)
            if j < 0:
                raise RegoError("unterminated raw string", module, line)
            s = src[i + 1:j]
            toks.append(("STRING", s, line))
            line += s.count("\n")
            i = j + 1
        elif c.isdigit():
            m = _NUM_RE.match(src, i)
            text = m.group(0)
            val = float(text) if ("." in text or "e" in text or "E" in text) else int(text)
            toks.append(("NUMBER", val, line))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = _IDENT_RE.match(src, i)
            toks.append(("IDENT", m.group(0), line))
            i = m.end()
        else:
            for op in _OPS:
                if src.startswith(op, i):
                    toks.append(("OP", op, line))
                    i += len(op)
                    break
            else:
                raise RegoError(f"unexpected character {c!r}", module, line)
    toks.append(("EOF", None, line))
    return toks


# --------------------------------------------------------------------------- parser

KEYWORDS = {"package", "import", "default", "not", "some", "in", "if", "contains", "else", "every",
            "with", "as", "true", "false", "null"}


class Rule:
    def __init__(self, name, kind, line):
        self.name = name
        self.kind = kind  # complete | set | object | func
        self.line = line
        self.key = None
        self.value = None
        self.args = None
        self.body = []
        self.default = False
        self.pkg = None


class Module:
    def __init__(self, name):
        self.name = name
        self.package = None
        self.imports = {}
        self.rules = []


class Parser:
    def __init__(self, src, module_name):
        self.mod_name = module_name
        self.toks = tokenize(src, module_name)
        self.pos = 0

    # -- token helpers
    def peek(self, skip_nl=False):
        p = self.pos
        if skip_nl:
            while self.toks[p][0] == "NL":
                p += 1
        return self.toks[p]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def skip_nl(self):
        while self.toks[self.pos][0] == "NL":
            self.pos += 1

    def error(self, msg, tok=None):
        tok = tok or self.toks[self.pos]
        raise RegoError(msg, self.mod_name, tok[2])

    def is_op(self, op, skip_nl=False):
        t = self.peek(skip_nl)
        return t[0] == "OP" and t[1] == op

    def is_kw(self, kw):
        t = self.peek()
        return t[0] == "IDENT" and t[1] == kw

    def expect_op(self, op, skip_nl=False):
        if skip_nl:
            self.skip_nl()
        t = self.next()
        if t[0] != "OP" or t[1] != op:
            self.error(f"expected {op!r} but found {t[1]!r}", t)
        return t

    def expect_ident(self):
        t = self.next()
        if t[0] != "IDENT" or t[1] in KEYWORDS:
            self.error(f"expected identifier but found {t[1]!r}", t)
        return t[1]

    def end_of_line(self):
        t = self.peek()
        if t[0] == "EOF":
            return
        if t[0] == "NL" or (t[0] == "OP" and t[1] == ";"):
            self.next()
            return
        self.error(f"unexpected token {t[1]!r}", t)

    # -- module
    def parse_module(self):
        mod = Module(self.mod_name)
        self.skip_nl()
        t = self.next()
        if t[0] != "IDENT" or t[1] != "package":
            self.error("module must start with a package declaration", t)
        mod.package = tuple(self.parse_dotted())
        self.end_of_line()
        while True:
            self.skip_nl()
            t = self.peek()
            if t[0] == "EOF":
                break
            if t[0] == "IDENT" and t[1] == "import":
                self.next()
                path = self.parse_dotted()
                alias = None
                if self.is_kw("as"):
                    self.next()
                    alias = self.expect_ident()
                self.end_of_line()
                if path[0] in ("future", "rego"):
                    continue
                if path[0] not in ("data", "input"):
                    self.error("imports must refer to data or input")
                alias = alias or path[-1]
                mod.imports[alias] = ("ref", ("var", path[0]), [("lit", p) for p in path[1:]])
                continue
            mod.rules.append(self.parse_rule())
        return mod

    def parse_dotted(self):
        parts = [self.next_name()]
        while self.is_op("."):
            self.next()
            parts.append(self.next_name())
        return parts

    def next_name(self):
        t = self.next()
        if t[0] != "IDENT":
            self.error(f"expected name but found {t[1]!r}", t)
        return t[1]

    # -- rules
    def parse_rule(self):
        t = self.peek()
        is_default = False
        if t[0] == "IDENT" and t[1] == "default":
            self.next()
            is_default = True
        tok = self.peek()
        name = self.expect_ident()
        rule = Rule(name, "complete", tok[2])
        if is_default:
            rule.default = True
            if not (self.is_op("=") or self.is_op(":=")):
                self.error("default rule requires a value")
            self.next()
            rule.value = self.parse_expr()
            self.end_of_line()
            return rule
        if self.is_op("("):
            self.next()
            rule.kind = "func"
            rule.args = []
            self.skip_nl()
            if not self.is_op(")"):
                while True:
                    self.skip_nl()
                    rule.args.append(self.parse_term())
                    self.skip_nl()
                    if self.is_op(","):
                        self.next()
                        continue
                    break
            self.expect_op(")", skip_nl=True)
        elif self.is_op("["):
            self.next()
            self.skip_nl()
            rule.key = self.parse_expr()
            self.expect_op("]", skip_nl=True)
            rule.kind = "set"
        elif self.is_kw("contains"):
            self.next()
            rule.key = self.parse_union_level()
            rule.kind = "set"
        if self.is_op("=") or self.is_op(":="):
            self.next()
            rule.value = self.parse_expr_no_or() if rule.kind == "func" else self.parse_expr()
            if rule.kind == "set":
                rule.kind = "object"
        has_if = False
        if self.is_kw("if"):
            self.next()
            has_if = True
        if self.is_op("{"):
            self.next()
            rule.body = self.parse_body("}")
            self.expect_op("}", skip_nl=True)
        elif has_if:
            rule.body = [self.parse_statement()]
        elif rule.value is None and rule.kind == "complete":
            self.error(f"rule {name} has no body or value")
        if self.is_kw("else"):
            self.error("else is not supported")
        self.end_of_line()
        return rule

    def parse_body(self, closer):
        stmts = []
        while True:
            self.skip_nl()
            t = self.peek()
            if t[0] == "OP" and t[1] == closer:
                break
            if t[0] == "EOF":
                self.error("unexpected end of module in rule body")
            stmts.append(self.parse_statement())
            t = self.peek()
            if t[0] == "NL" or (t[0] == "OP" and t[1] == ";"):
                self.next()
                continue
            if t[0] == "OP" and t[1] == closer:
                break
            self.error(f"unexpected token {t[1]!r}", t)
        if not stmts:
            self.error("empty rule body")
        return stmts

    def parse_statement(self):
        if self.is_kw("not"):
            self.next()
            return ("expr", self.parse_expr(), True)
        if self.is_kw("some"):
            self.next()
            terms = [self.parse_union_level()]
            while self.is_op(","):
                self.next()
                terms.append(self.parse_union_level())
            if self.is_kw("in"):
                self.next()
                coll = self.parse_union_level()
                if len(terms) == 1:
                    return ("somein", None, terms[0], coll)
                if len(terms) == 2:
                    return ("somein", terms[0], terms[1], coll)
                self.error("too many variables in some ... in")
            names = []
            for term in terms:
                if term[0] != "var":
                    self.error("some declarations must be variables")
                names.append(term[1])
            return ("some", names)
        if self.is_kw("every") or self.is_kw("with"):
            self.error(f"{self.peek()[1]} is not supported")
        stmt = ("expr", self.parse_expr(), False)
        if self.is_kw("with"):
            self.error("with is not supported")
        return stmt

    # -- expressions
    def parse_expr(self):
        left = self.parse_cmp()
        if self.is_op(":=") or self.is_op("="):
            op = self.next()[1]
            right = self.parse_cmp()
            return ("binop", op, left, right)
        return left

    def parse_expr_no_or(self):
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_union_level()
        t = self.peek()
        if t[0] == "OP" and t[1] in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.parse_union_level()
            return ("binop", t[1], left, right)
        if t[0] == "IDENT" and t[1] == "in":
            self.next()
            right = self.parse_union_level()
            return ("binop", "in", left, right)
        return left

    def parse_union_level(self):
        left = self.parse_and_level()
        while self.is_op("|"):
            self.next()
            left = ("binop", "|", left, self.parse_and_level())
        return left

    def parse_and_level(self):
        left = self.parse_add()
        while self.is_op("&"):
            self.next()
            left = ("binop", "&", left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next()[1]
            left = ("binop", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/") or self.is_op("%"):
            op = self.next()[1]
            left = ("binop", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            t = self.peek()
            if t[0] == "NUMBER":
                self.next()
                return ("lit", -t[1])
            return ("binop", "-", ("lit", 0), self.parse_unary())
        return self.parse_term()

    def parse_term(self):
        t = self.peek()
        if t[0] == "NUMBER":
            self.next()
            node = ("lit", t[1])
        elif t[0] == "STRING":
            self.next()
            node = ("lit", t[1])
        elif t[0] == "IDENT":
            if t[1] == "true":
                self.next()
                return ("lit", True)
            if t[1] == "false":
                self.next()
                return ("lit", False)
            if t[1] == "null":
                self.next()
                return ("lit", None)
            if t[1] in KEYWORDS:
                self.error(f"unexpected keyword {t[1]!r}")
            self.next()
            node = ("var", t[1])
            # dotted function call?
            names = [t[1]]
            save = self.pos
            while self.is_op(".") and self.toks[self.pos + 1][0] == "IDENT":
                self.next()
                names.append(self.next()[1])
            if self.is_op("("):
                self.next()
                args = self.parse_items(")")
                self.expect_op(")", skip_nl=True)
                node = ("call", ".".join(names), args)
            else:
                self.pos = save
        elif t[0] == "OP" and t[1] == "(":
            self.next()
            self.skip_nl()
            node = self.parse_expr()
            self.expect_op(")", skip_nl=True)
        elif t[0] == "OP" and t[1] == "[":
            self.next()
            self.skip_nl()
            if self.is_op("]"):
                self.next()
                node = ("array", [])
            else:
                first = self.parse_union_level_in_coll()
                self.skip_nl()
                if self.is_op("|"):
                    self.next()
                    body = self.parse_body("]")
                    self.expect_op("]", skip_nl=True)
                    node = ("arraycomp", first, body)
                else:
                    items = [first]
                    if self.is_op(","):
                        self.next()
                        items += self.parse_items("]")
                    self.expect_op("]", skip_nl=True)
                    node = ("array", items)
        elif t[0] == "OP" and t[1] == "{":
            self.next()
            self.skip_nl()
            if self.is_op("}"):
                self.next()
                node = ("object", [])
            else:
                first = self.parse_union_level_in_coll()
                self.skip_nl()
                if self.is_op(":"):
                    self.next()
                    self.skip_nl()
                    val = self.parse_union_level_in_coll()
                    self.skip_nl()
                    if self.is_op("|"):
                        self.next()
                        body = self.parse_body("}")
                        self.expect_op("}", skip_nl=True)
                        node = ("objcomp", first, val, body)
                    else:
                        pairs = [(first, val)]
                        while self.is_op(",", skip_nl=True):
                            self.skip_nl()
                            self.next()
                            self.skip_nl()
                            if self.is_op("}"):
                                break
                            k = self.parse_union_level_in_coll()
                            self.expect_op(":", skip_nl=True)
                            self.skip_nl()
                            pairs.append((k, self.parse_union_level_in_coll()))
                        self.expect_op("}", skip_nl=True)
                        node = ("object", pairs)
                elif self.is_op("|"):
                    self.next()
                    body = self.parse_body("}")
                    self.expect_op("}", skip_nl=True)
                    node = ("setcomp", first, body)
                else:
                    items = [first]
                    if self.is_op(","):
                        self.next()
                        items += self.parse_items("}")
                    self.expect_op("}", skip_nl=True)
                    node = ("set", items)
        else:
            self.error(f"unexpected token {t[1]!r}")
        # postfix references
        segs = []
        while True:
            if self.is_op(".") and self.toks[self.pos + 1][0] == "IDENT":
                self.next()
                segs.append(("lit", self.next()[1]))
            elif self.is_op("["):
                self.next()
                self.skip_nl()
                segs.append(self.parse_expr())
                self.expect_op("]", skip_nl=True)
            else:
                break
        if segs:
            node = ("ref", node, segs)
        return node

    def parse_union_level_in_coll(self):
        # inside collections '|' starts a comprehension body
        left = self.parse_and_level()
        t = self.peek()
        if t[0] == "OP" and t[1] in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            left = ("binop", t[1], left, self.parse_and_level())
        return left

    def parse_items(self, closer):
        items = []
        self.skip_nl()
        if self.is_op(closer):
            return items
        while True:
            self.skip_nl()
            if self.is_op(closer):
                break
            items.append(self.parse_union_level_in_coll())
            self.skip_nl()
            if self.is_op(","):
                self.next()
                continue
            break
        return items


# --------------------------------------------------------------------------- builtins


def _num(v):
    if not is_num(v):
        raise _Undefined()
    return v


def _str(v):
    if not isinstance(v, str):
        raise _Undefined()
    return v


def _coll(v):
    if isinstance(v, (list, RSet)):
        return list(v)
    if isinstance(v, dict):
        return list(v.values())
    raise _Undefined()


def _count(v):
    if isinstance(v, (str, list, dict, RSet)):
        return len(v)
    raise _Undefined()


def _sortable(values):
    if all(is_num(x) for x in values):
        return sorted(values)
    if all(isinstance(x, str) for x in values):
        return sorted(values)
    return sorted(values, key=ckey)


def _fmt(v):
    if isinstance(v, str):
        return v
    return json.dumps(to_json(_plain(v)), sort_keys=True, separators=(",", ":"))


def _sprintf(fmt, args):
    _str(fmt)
    if not isinstance(args, list):
        raise _Undefined()
    it = iter(args)

    def rep(m):
        spec = m.group(0)
        if spec == "%%":
            return "%"
        try:
            v = next(it)
        except StopIteration:
            return "%!" + spec[-1] + "(MISSING)"
        conv = spec[-1]
        if conv == "d" and is_num(v):
            return str(int(v))
        if conv == "f" and is_num(v):
            return spec % v
        return _fmt(v)

    return re.sub(r"%%|%[-+ 0#]*\d*(?:\.\d+)?[vsdfqtx]", rep, fmt)


def _object_get(obj, key, default):
    if not isinstance(obj, dict):
        raise _Undefined()
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                return default
        return cur
    return obj.get(key, default) if isinstance(key, str) else default


def _to_number(v):
    if is_num(v):
        return v
    if isinstance(v, bool) or v is None:
        return int(bool(v)) if v is not None else 0
    if isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            try:
                f = float(v)
            except ValueError:
                raise _Undefined()
            if math.isnan(f) or math.isinf(f):
                raise _Undefined()
            return f
    raise _Undefined()


def _regex_match(pattern, value):
    _str(pattern)
    _str(value)
    if len(pattern) > 1000:
        raise _Undefined()
    try:
        return re.search(pattern, value) is not None
    except re.error:
        raise _Undefined()


def _union(sets):
    out = []
    for s in _coll(sets):
        if not isinstance(s, RSet):
            raise _Undefined()
        out.extend(s)
    return RSet(out)


def _intersection(sets):
    sets = _coll(sets)
    if not sets:
        return RSet()
    first = sets[0]
    if not all(isinstance(s, RSet) for s in sets):
        raise _Undefined()
    return RSet(x for x in first if all(x in s for s in sets[1:]))


def _json_marshal(v):
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _json_unmarshal(s):
    try:
        return json.loads(_str(s))
    except ValueError:
        raise _Undefined()


BUILTINS = {
    "count": (1, _count),
    "sum": (1, lambda c: sum(_num(x) for x in _coll(c))),
    "product": (1, lambda c: math.prod(_num(x) for x in _coll(c))),
    "max": (1, lambda c: _sortable(_coll(c))[-1] if _coll(c) else (_ for _ in ()).throw(_Undefined())),
    "min": (1, lambda c: _sortable(_coll(c))[0] if _coll(c) else (_ for _ in ()).throw(_Undefined())),
    "sort": (1, lambda c: _sortable(_coll(c))),
    "abs": (1, lambda x: abs(_num(x))),
    "round": (1, lambda x: int(math.floor(_num(x) + 0.5))),
    "ceil": (1, lambda x: math.ceil(_num(x))),
    "floor": (1, lambda x: math.floor(_num(x))),
    "to_number": (1, _to_number),
    "startswith": (2, lambda s, p: _str(s).startswith(_str(p))),
    "endswith": (2, lambda s, p: _str(s).endswith(_str(p))),
    "contains": (2, lambda s, p: _str(p) in _str(s)),
    "indexof": (2, lambda s, p: _str(s).find(_str(p))),
    "lower": (1, lambda s: _str(s).lower()),
    "upper": (1, lambda s: _str(s).upper()),
    "trim": (2, lambda s, c: _str(s).strip(_str(c))),
    "trim_space": (1, lambda s: _str(s).strip()),
    "trim_prefix": (2, lambda s, p: _str(s)[len(p):] if _str(s).startswith(_str(p)) else s),
    "trim_suffix": (2, lambda s, p: _str(s)[: -len(p)] if p and _str(s).endswith(_str(p)) else s),
    "split": (2, lambda s, d: _str(s).split(_str(d)) if d else list(_str(s))),
    "replace": (3, lambda s, o, n: _str(s).replace(_str(o), _str(n))),
    "substring": (3, lambda s, a, n: _str(s)[int(_num(a)):] if _num(n) < 0 else _str(s)[int(_num(a)):int(a) + int(n)]),
    "concat": (2, lambda d, c: _str(d).join(_str(x) for x in _coll(c))),
    "sprintf": (2, _sprintf),
    "format_int": (2, lambda x, b: {2: bin, 8: oct, 10: str, 16: hex}[int(_num(b))](int(_num(x))).replace("0b", "").replace("0o", "").replace("0x", "")),
    "is_string": (1, lambda v: isinstance(v, str)),
    "is_number": (1, is_num),
    "is_boolean": (1, lambda v: isinstance(v, bool)),
    "is_array": (1, lambda v: isinstance(v, list)),
    "is_object": (1, lambda v: isinstance(v, dict)),
    "is_set": (1, lambda v: isinstance(v, RSet)),
    "is_null": (1, lambda v: v is None),
    "type_name": (1, type_name),
    "object.get": (3, _object_get),
    "object.keys": (1, lambda o: RSet(o.keys()) if isinstance(o, dict) else (_ for _ in ()).throw(_Undefined())),
    "array.concat": (2, lambda a, b: list(a) + list(b) if isinstance(a, list) and isinstance(b, list) else (_ for _ in ()).throw(_Undefined())),
    "array.slice": (3, lambda a, i, j: a[int(_num(i)):int(_num(j))] if isinstance(a, list) else (_ for _ in ()).throw(_Undefined())),
    "union": (1, _union),
    "intersection": (1, _intersection),
    "regex.match": (2, _regex_match),
    "json.marshal": (1, _json_marshal),
    "json.unmarshal": (1, _json_unmarshal),
    "print": (None, lambda *a: True),
}


# --------------------------------------------------------------------------- compiler


def _rewrite(node, pkg_rules, pkg, imports, funcs, mod_name, line):
    """Resolve rule references / imports / function names in an AST node."""
    if not isinstance(node, tuple):
        return node
    kind = node[0]
    rw = lambda n: _rewrite(n, pkg_rules, pkg, imports, funcs, mod_name, line)  # noqa: E731
    if kind == "lit":
        return node
    if kind == "var":
        name = node[1]
        if name in imports:
            return imports[name]
        if name in pkg_rules:
            return ("rule", pkg, name)
        return node
    if kind == "ref":
        return ("ref", rw(node[1]), [rw(s) for s in node[2]])
    if kind in ("array", "set"):
        return (kind, [rw(x) for x in node[1]])
    if kind == "object":
        return ("object", [(rw(k), rw(v)) for k, v in node[1]])
    if kind == "binop":
        return ("binop", node[1], rw(node[2]), rw(node[3]))
    if kind == "call":
        fname = node[1]
        args = [rw(a) for a in node[2]]
        if fname in funcs:
            return ("ucall", pkg, fname, args)
        if fname.startswith("data."):
            parts = tuple(fname.split(".")[1:])
            if parts[:-1] and (parts[:-1], parts[-1]) in funcs.get("__global__", set()):
                return ("ucall", parts[:-1], parts[-1], args)
        if fname not in BUILTINS:
            raise RegoError(f"unknown or forbidden function {fname}", mod_name, line)
        arity = BUILTINS[fname][0]
        if arity is not None and arity != len(args):
            raise RegoError(f"function {fname} expects {arity} arguments", mod_name, line)
        return ("call", fname, args)
    if kind == "arraycomp":
        return ("arraycomp", rw(node[1]), _rewrite_body(node[2], rw))
    if kind == "setcomp":
        return ("setcomp", rw(node[1]), _rewrite_body(node[2], rw))
    if kind == "objcomp":
        return ("objcomp", rw(node[1]), rw(node[2]), _rewrite_body(node[3], rw))
    raise RegoError(f"unsupported expression {kind}", mod_name, line)


def _rewrite_body(body, rw):
    out = []
    for st in body:
        if st[0] == "expr":
            out.append(("expr", rw(st[1]), st[2]))
        elif st[0] == "some":
            out.append(st)
        elif st[0] == "somein":
            out.append(("somein", rw(st[1]) if st[1] is not None else None, rw(st[2]), rw(st[3])))
    return out


class Compiled:
    def __init__(self, packages, data):
        self.packages = packages  # pkg tuple -> {name: [Rule]}
        self.data = data


def compile_bundle(modules, data):
    """Parse and compile modules (dict filename -> source). Raises RegoError."""
    parsed = []
    for fname in sorted(modules):
        parsed.append(Parser(modules[fname], fname).parse_module())
    packages = {}
    for mod in parsed:
        rules = packages.setdefault(mod.package, {})
        for r in mod.rules:
            r.pkg = mod.package
            rules.setdefault(r.name, []).append(r)
    global_funcs = set()
    for pkg, rules in packages.items():
        for name, defs in rules.items():
            kinds = {r.kind for r in defs if not r.default}
            if len(kinds) > 1:
                raise RegoError(f"rule {name} has conflicting definitions", None, defs[0].line)
            if sum(1 for r in defs if r.default) > 1:
                raise RegoError(f"multiple default rules for {name}", None, defs[0].line)
            if "func" in kinds:
                global_funcs.add((pkg, name))
    for mod in parsed:
        pkg_rules = packages[mod.package]
        funcs = {n for n, d in pkg_rules.items() if any(r.kind == "func" for r in d)}
        funcs_map = {f: True for f in funcs}
        funcs_map["__global__"] = global_funcs
        for r in mod.rules:
            rw = lambda n, r=r: _rewrite(n, pkg_rules, mod.package, mod.imports, funcs_map, mod.name, r.line)  # noqa: E731
            r.key = rw(r.key) if r.key is not None else None
            r.value = rw(r.value) if r.value is not None else None
            r.args = [rw(a) for a in r.args] if r.args is not None else None
            r.body = _rewrite_body(r.body, rw)
    return Compiled(packages, data)


# --------------------------------------------------------------------------- evaluator


_UNSET = object()


class Evaluator:
    def __init__(self, compiled, input_doc, deadline):
        self.c = compiled
        self.input = input_doc
        self.deadline = deadline
        self.memo = {}
        self.in_progress = set()
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps & 63 == 0 and time.monotonic() > self.deadline:
            raise EvalTimeout()

    # -- rules
    def rule_value(self, pkg, name):
        key = (pkg, name)
        if key in self.memo:
            return self.memo[key]
        if key in self.in_progress:
            raise EvalError(f"recursion detected in rule {name}")
        defs = self.c.packages.get(pkg, {}).get(name)
        if not defs:
            return _UNSET
        self.in_progress.add(key)
        try:
            val = self._compute_rule(defs)
        finally:
            self.in_progress.discard(key)
        self.memo[key] = val
        return val

    def _compute_rule(self, defs):
        kind = next((r.kind for r in defs if not r.default), "complete")
        if kind == "func":
            raise EvalError("functions cannot be referenced without arguments")
        if kind == "set":
            out = []
            for r in defs:
                for env in self.eval_body(r.body, 0, {}):
                    for v, _ in self.eval_term(r.key, env):
                        out.append(v)
            return RSet(out)
        if kind == "object":
            out = {}
            for r in defs:
                for env in self.eval_body(r.body, 0, {}):
                    for k, env2 in self.eval_term(r.key, env):
                        for v, _ in self.eval_term(r.value, env2):
                            kk = ckey(k)
                            if kk in out and not equal(out[kk][1], v):
                                raise EvalError(f"object rule {r.name} produced conflicting values")
                            out[kk] = (k, v)
            result = {}
            for kk in sorted(out):
                k, v = out[kk]
                result[k if isinstance(k, str) else kk] = v
            return result
        value = _UNSET
        default = _UNSET
        for r in defs:
            if r.default:
                for v, _ in self.eval_term(r.value, {}):
                    default = v
                    break
                continue
            for env in self.eval_body(r.body, 0, {}):
                if r.value is None:
                    vals = [True]
                else:
                    vals = [v for v, _ in self.eval_term(r.value, env)]
                for v in vals:
                    if value is not _UNSET and not equal(value, v):
                        raise EvalError(f"complete rule {r.name} produced conflicting values")
                    value = v
        return default if value is _UNSET else value

    def call_user(self, pkg, name, args):
        defs = self.c.packages.get(pkg, {}).get(name, [])
        key = ("call", pkg, name, ckey(args))
        if key in self.in_progress:
            raise EvalError(f"recursion detected in function {name}")
        self.in_progress.add(key)
        try:
            result = _UNSET
            for r in defs:
                if r.default or len(r.args) != len(args):
                    continue
                envs = [{}]
                for pat, val in zip(r.args, args):
                    envs = [e2 for e in envs for e2 in self.unify_pattern(pat, val, e)]
                for env in envs:
                    for env2 in self.eval_body(r.body, 0, env):
                        vals = [True] if r.value is None else [v for v, _ in self.eval_term(r.value, env2)]
                        for v in vals:
                            if result is not _UNSET and not equal(result, v):
                                raise EvalError(f"function {name} produced conflicting values")
                            result = v
            if result is _UNSET:
                for r in defs:
                    if r.default:
                        for v, _ in self.eval_term(r.value, {}):
                            result = v
            return result
        finally:
            self.in_progress.discard(key)

    # -- bodies
    def eval_body(self, body, i, env):
        self.tick()
        if i == len(body):
            yield env
            return
        st = body[i]
        if st[0] == "expr":
            if st[2]:
                found = False
                for _ in self.eval_stmt(st[1], env):
                    found = True
                    break
                if not found:
                    yield from self.eval_body(body, i + 1, env)
            else:
                for env2 in self.eval_stmt(st[1], env):
                    yield from self.eval_body(body, i + 1, env2)
        elif st[0] == "some":
            env2 = {k: v for k, v in env.items() if k not in st[1]}
            yield from self.eval_body(body, i + 1, env2)
        elif st[0] == "somein":
            _, knode, vnode, coll = st
            for cval, env2 in self.eval_term(coll, env):
                for k, v in self.iter_items(cval):
                    envs = self.unify_pattern(vnode, v, env2)
                    for e3 in envs:
                        if knode is not None:
                            for e4 in self.unify_pattern(knode, k, e3):
                                yield from self.eval_body(body, i + 1, e4)
                        else:
                            yield from self.eval_body(body, i + 1, e3)

    def iter_items(self, coll):
        if isinstance(coll, dict):
            for k in sorted(coll, key=ckey):
                yield k, coll[k]
        elif isinstance(coll, list):
            for idx, v in enumerate(coll):
                yield idx, v
        elif isinstance(coll, RSet):
            for v in coll:
                yield v, v

    def is_unbound(self, node, env):
        return node[0] == "var" and (node[1] == "_" or (node[1] not in env and node[1] not in ("input", "data")))

    def unify_pattern(self, pat, value, env):
        """Yield environments where `pat` matches `value`."""
        if pat[0] == "var":
            name = pat[1]
            if name == "_":
                return [env]
            if name in env:
                return [env] if equal(env[name], value) else []
            if name in ("input", "data"):
                return []
            e2 = dict(env)
            e2[name] = value
            return [e2]
        if pat[0] == "array" and isinstance(value, list):
            if len(pat[1]) != len(value):
                return []
            envs = [env]
            for p, v in zip(pat[1], value):
                envs = [e2 for e in envs for e2 in self.unify_pattern(p, v, e)]
            return envs
        if pat[0] == "object" and isinstance(value, dict):
            envs = [env]
            if len(pat[1]) != len(value):
                return []
            for kn, vn in pat[1]:
                out = []
                for e in envs:
                    for k, e2 in self.eval_term(kn, e):
                        if isinstance(k, str) and k in value:
                            out.extend(self.unify_pattern(vn, value[k], e2))
                envs = out
            return envs
        return [e for v, e in self.eval_term(pat, env) if equal(v, value)]

    def eval_stmt(self, expr, env):
        if expr[0] == "binop" and expr[1] in (":=", "="):
            _, op, left, right = expr
            if op == "=" and self._pattern_like(right, env) and not self._pattern_like(left, env):
                left, right = right, left
            if self._pattern_like(left, env) or op == ":=":
                for v, env2 in self.eval_term(right, env):
                    if op == ":=" and left[0] == "var" and left[1] != "_":
                        e3 = dict(env2)
                        e3[left[1]] = v
                        yield e3
                    else:
                        yield from self.unify_pattern(left, v, env2)
                return
            for lv, env2 in self.eval_term(left, env):
                for rv, env3 in self.eval_term(right, env2):
                    if equal(lv, rv):
                        yield env3
            return
        for v, env2 in self.eval_term(expr, env):
            if v is not False:
                yield env2

    def _pattern_like(self, node, env):
        if node[0] == "var":
            return self.is_unbound(node, env)
        if node[0] == "array":
            return any(self._pattern_like(x, env) for x in node[1])
        if node[0] == "object":
            return any(self._pattern_like(v, env) for _, v in node[1])
        return False

    # -- terms
    def eval_seq(self, nodes, env):
        if not nodes:
            yield [], env
            return
        for v, env2 in self.eval_term(nodes[0], env):
            for rest, env3 in self.eval_seq(nodes[1:], env2):
                yield [v] + rest, env3

    def eval_term(self, node, env):
        self.tick()
        kind = node[0]
        if kind == "lit":
            yield node[1], env
        elif kind == "var":
            name = node[1]
            if name in env:
                yield env[name], env
            elif name == "input":
                if self.input is not None:
                    yield self.input, env
            elif name == "data":
                yield self.data_root(), env
        elif kind == "rule":
            v = self.rule_value(node[1], node[2])
            if v is not _UNSET:
                yield v, env
        elif kind == "ref":
            yield from self.eval_ref(node, env)
        elif kind == "array":
            for vals, env2 in self.eval_seq(node[1], env):
                yield vals, env2
        elif kind == "set":
            for vals, env2 in self.eval_seq(node[1], env):
                yield RSet(vals), env2
        elif kind == "object":
            flat = [x for kv in node[1] for x in kv]
            for vals, env2 in self.eval_seq(flat, env):
                obj = {}
                ok = True
                for i in range(0, len(vals), 2):
                    k = vals[i]
                    if not isinstance(k, str):
                        k = ckey(k)
                    obj[k] = vals[i + 1]
                if ok:
                    yield obj, env2
        elif kind == "binop":
            yield from self.eval_binop(node, env)
        elif kind == "call":
            fname = node[1]
            fn = BUILTINS[fname][1]
            for args, env2 in self.eval_seq(node[2], env):
                try:
                    res = fn(*args)
                except (_Undefined, TypeError, ValueError, KeyError, IndexError, AttributeError,
                        ZeroDivisionError, OverflowError):
                    continue
                yield res, env2
        elif kind == "ucall":
            for args, env2 in self.eval_seq(node[3], env):
                res = self.call_user(node[1], node[2], args)
                if res is not _UNSET:
                    yield res, env2
        elif kind == "arraycomp":
            out = []
            for env2 in self.eval_body(node[2], 0, env):
                for v, _ in self.eval_term(node[1], env2):
                    out.append(v)
            yield out, env
        elif kind == "setcomp":
            out = []
            for env2 in self.eval_body(node[2], 0, env):
                for v, _ in self.eval_term(node[1], env2):
                    out.append(v)
            yield RSet(out), env
        elif kind == "objcomp":
            out = {}
            for env2 in self.eval_body(node[3], 0, env):
                for k, e3 in self.eval_term(node[1], env2):
                    for v, _ in self.eval_term(node[2], e3):
                        kk = k if isinstance(k, str) else ckey(k)
                        if kk in out and not equal(out[kk], v):
                            raise EvalError("object comprehension produced conflicting values")
                        out[kk] = v
            yield out, env

    def data_root(self):
        doc = dict(self.c.data) if isinstance(self.c.data, dict) else {}
        for pkg, rules in sorted(self.c.packages.items()):
            cur = doc
            for p in pkg:
                nxt = cur.get(p)
                if not isinstance(nxt, dict):
                    nxt = {}
                cur[p] = nxt = dict(nxt)
                cur = nxt
            for name in sorted(rules):
                if any(r.kind == "func" for r in rules[name]):
                    continue
                v = self.rule_value(pkg, name)
                if v is not _UNSET:
                    cur[name] = v
        return doc

    def eval_ref(self, node, env):
        base, segs = node[1], node[2]
        if base[0] == "var" and base[1] == "data" and "data" not in env:
            # data.<pkg>.<rule>... -> evaluate only the rule needed
            lits = []
            for s in segs:
                if s[0] != "lit" or not isinstance(s[1], str):
                    break
                lits.append(s[1])
            for k in range(len(lits) - 1, -1, -1):
                pkg = tuple(lits[:k])
                if pkg in self.c.packages and lits[k] in self.c.packages[pkg]:
                    v = self.rule_value(pkg, lits[k])
                    if v is not _UNSET:
                        yield from self.walk(v, segs[k + 1:], env)
                    return
            yield from self.walk(self.c.data if isinstance(self.c.data, dict) else {}, segs, env)
            return
        for bv, env2 in self.eval_term(base, env):
            yield from self.walk(bv, segs, env2)

    def walk(self, value, segs, env):
        self.tick()
        if not segs:
            yield value, env
            return
        seg = segs[0]
        if self.is_unbound(seg, env):
            for k, v in self.iter_items(value):
                if seg[1] == "_":
                    yield from self.walk(v, segs[1:], env)
                else:
                    e2 = dict(env)
                    e2[seg[1]] = k
                    yield from self.walk(v, segs[1:], e2)
            return
        for k, env2 in self.eval_term(seg, env):
            if isinstance(value, dict):
                if isinstance(k, str) and k in value:
                    yield from self.walk(value[k], segs[1:], env2)
            elif isinstance(value, list):
                if is_num(k) and float(k).is_integer() and 0 <= int(k) < len(value):
                    yield from self.walk(value[int(k)], segs[1:], env2)
            elif isinstance(value, RSet):
                if k in value:
                    yield from self.walk(k, segs[1:], env2)

    def eval_binop(self, node, env):
        _, op, left, right = node
        if op in (":=", "="):
            # used as a value: behaves as a boolean statement
            for env2 in self.eval_stmt(node, env):
                yield True, env2
            return
        for lv, env2 in self.eval_term(left, env):
            for rv, env3 in self.eval_term(right, env2):
                try:
                    res = self.apply(op, lv, rv)
                except (_Undefined, TypeError, ZeroDivisionError, OverflowError):
                    continue
                if res is _UNSET:
                    continue
                if op in ("==", "!=", "<", "<=", ">", ">=", "in") and res is False:
                    continue
                yield res, env3

    def apply(self, op, a, b):
        if op == "==":
            return equal(a, b)
        if op == "!=":
            return not equal(a, b)
        if op in ("<", "<=", ">", ">="):
            if is_num(a) and is_num(b) or (isinstance(a, str) and isinstance(b, str)):
                return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
            raise _Undefined()
        if op == "in":
            if isinstance(b, RSet):
                return a in b
            if isinstance(b, (list, dict)):
                vals = b if isinstance(b, list) else list(b.values())
                return any(equal(a, x) for x in vals)
            raise _Undefined()
        if op == "|":
            if isinstance(a, RSet) and isinstance(b, RSet):
                return RSet(list(a) + list(b))
            raise _Undefined()
        if op == "&":
            if isinstance(a, RSet) and isinstance(b, RSet):
                return RSet(x for x in a if x in b)
            raise _Undefined()
        if op == "-" and isinstance(a, RSet) and isinstance(b, RSet):
            return RSet(x for x in a if x not in b)
        if op == "+" and isinstance(a, str) and isinstance(b, str):
            raise _Undefined()
        _num(a)
        _num(b)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            r = a / b
            return int(r) if r.is_integer() else r
        if op == "%":
            if not (isinstance(a, int) and isinstance(b, int)):
                raise _Undefined()
            return int(math.fmod(a, b))
        raise _Undefined()


def evaluate_entrypoints(compiled, pkg, names, input_doc, deadline):
    """Evaluate `data.<pkg>.<name>` for each name; returns {name: list or None}."""
    ev = Evaluator(compiled, input_doc, deadline)
    out = {}
    for name in names:
        v = ev.rule_value(tuple(pkg), name)
        if v is _UNSET:
            out[name] = []
        elif isinstance(v, (RSet, list)):
            out[name] = [to_json(x) for x in v]
        else:
            raise EvalError(f"data.{'.'.join(pkg)}.{name} must evaluate to an array or set")
    return out
