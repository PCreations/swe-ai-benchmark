"""A small, deterministic, pure-Python interpreter for a practical subset of
the Rego policy language (Open Policy Agent).

Supported:
  * package / import (data.*, input.*, future.keywords, rego.v1)
  * complete rules, default rules, else chains, partial sets (``r[x] {}``,
    ``r contains x if {}``), partial objects (``r[k] = v {}``), functions
  * ``if`` bodies (braced or single expression), ``not``, ``some``,
    ``some x in xs``, ``every``, comprehensions, ``:=`` / ``=`` / ``==``
  * a deterministic set of builtins (no network / file / time-of-day I/O)

Evaluation is bounded by a wall-clock deadline (EvalTimeout).
"""

import json
import math
import re
import time


class RegoError(Exception):
    """Compile/parse/load error."""

    def __init__(self, message, **details):
        super().__init__(message)
        self.message = message
        self.details = details


class RegoRuntimeError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


class EvalTimeout(Exception):
    pass


UNBOUND = object()
UNDEF = object()


class RSet(object):
    """Rego set: elements keyed by their structural sort key."""
    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.add(v)

    def add(self, v):
        self.items[skey(v)] = v

    def __contains__(self, v):
        return skey(v) in self.items

    def __iter__(self):
        for k in sorted(self.items):
            yield self.items[k]

    def __len__(self):
        return len(self.items)


# --------------------------------------------------------------------------
# Value helpers
# --------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def skey(v):
    """Total-order structural key (null < bool < number < string < array <
    set < object)."""
    if v is None:
        return (0,)
    if isinstance(v, bool):
        return (1, v)
    if is_num(v):
        return (2, v)
    if isinstance(v, str):
        return (3, v)
    if isinstance(v, list):
        return (4, tuple(skey(x) for x in v))
    if isinstance(v, RSet):
        return (5, tuple(sorted(v.items)))
    if isinstance(v, dict):
        return (6, tuple(sorted((k, skey(x)) for k, x in v.items())))
    raise RegoRuntimeError("unsupported value type")


def veq(a, b):
    return skey(a) == skey(b)


def to_json(v):
    if isinstance(v, RSet):
        return [to_json(x) for x in v]
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items()}
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e21:
        return int(v)
    return v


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
    return "object"


def fmt_value(v):
    if isinstance(v, str):
        return v
    return compact(v)


def compact(v):
    if isinstance(v, RSet):
        return "{" + ", ".join(compact(x) for x in v) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(compact(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join("%s: %s" % (json.dumps(k), compact(x))
                               for k, x in sorted(v.items())) + "}"
    return json.dumps(to_json(v))


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
    (?P<nl>\n)
  | (?P<ws>[ \t\r\f\v]+)
  | (?P<comment>\#[^\n]*)
  | (?P<str>"(?:[^"\\\n]|\\.)*")
  | (?P<raw>`[^`]*`)
  | (?P<num>[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>:=|==|!=|<=|>=|[<>=+\-*/%|&{}\[\](),.;:])
""", re.X)


class Tok(object):
    __slots__ = ("kind", "val", "line")

    def __init__(self, kind, val, line):
        self.kind = kind
        self.val = val
        self.line = line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


def lex(src, filename):
    toks = []
    pos = 0
    line = 1
    n = len(src)
    while pos < n:
        m = _TOKEN_RE.match(src, pos)
        if not m:
            raise RegoError("%s:%d: unexpected character %r"
                            % (filename, line, src[pos]),
                            file=filename, line=line)
        kind = m.lastgroup
        text = m.group(kind)
        pos = m.end()
        if kind == "nl":
            toks.append(Tok("nl", "\n", line))
            line += 1
        elif kind in ("ws", "comment"):
            continue
        elif kind == "str":
            try:
                toks.append(Tok("str", json.loads(text), line))
            except ValueError:
                raise RegoError("%s:%d: invalid string literal"
                                % (filename, line), file=filename, line=line)
        elif kind == "raw":
            toks.append(Tok("str", text[1:-1], line))
            line += text.count("\n")
        elif kind == "num":
            if re.match(r"^[0-9]+$", text):
                toks.append(Tok("num", int(text), line))
            else:
                toks.append(Tok("num", float(text), line))
        else:
            toks.append(Tok(kind, text, line))
    toks.append(Tok("eof", None, line))
    return toks


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

KEYWORDS = {"package", "import", "default", "not", "some", "every", "in",
            "if", "else", "with", "as"}
CMP_OPS = ("==", "!=", "<", "<=", ">", ">=")


class Rule(object):
    def __init__(self, kind, name, module):
        self.kind = kind  # complete | set | object | func | default
        self.name = name
        self.module = module
        self.key = None
        self.value = None
        self.params = None
        self.body = []
        self.elses = []  # [(value_term, body)]


class Module(object):
    def __init__(self, filename):
        self.filename = filename
        self.package = None
        self.imports = {}  # alias -> ("ref" root, [path strings])
        self.rules = []


class Parser(object):
    def __init__(self, src, filename):
        self.filename = filename
        self.toks = lex(src, filename)
        self.pos = 0
        self.no_bar = 0

    # -- token helpers ---------------------------------------------------
    def peek(self, off=0):
        return self.toks[min(self.pos + off, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]
        if self.pos < len(self.toks) - 1:
            self.pos += 1
        return t

    def at(self, val, kind=None, off=0):
        t = self.peek(off)
        if kind is not None and t.kind != kind:
            return False
        return t.val == val and t.kind in ("op", "ident")

    def accept(self, val):
        if self.at(val):
            return self.next()
        return None

    def expect(self, val):
        t = self.next()
        if t.val != val or t.kind not in ("op", "ident"):
            self.fail("expected %r, got %r" % (val, t.val), t)
        return t

    def fail(self, msg, tok=None):
        tok = tok or self.peek()
        raise RegoError("%s:%d: %s" % (self.filename, tok.line, msg),
                        file=self.filename, line=tok.line)

    def skip_nl(self):
        while self.peek().kind == "nl" or self.at(";"):
            self.next()

    def skip_newlines_only(self):
        while self.peek().kind == "nl":
            self.next()

    def ident(self):
        t = self.next()
        if t.kind != "ident" or t.val in KEYWORDS:
            self.fail("expected identifier, got %r" % (t.val,), t)
        return t.val

    # -- module ----------------------------------------------------------
    def parse_module(self):
        mod = Module(self.filename)
        self.skip_nl()
        if not self.at("package"):
            self.fail("module must start with a package declaration")
        self.next()
        mod.package = tuple(self.parse_path())
        self.end_stmt()
        while True:
            self.skip_nl()
            if self.peek().kind == "eof":
                break
            if self.at("import"):
                self.next()
                path = self.parse_path()
                alias = None
                if self.accept("as"):
                    alias = self.ident()
                if path[0] in ("data", "input"):
                    if alias is None:
                        alias = path[-1]
                    mod.imports[alias] = (path[0], path[1:])
                elif path[0] not in ("future", "rego"):
                    self.fail("unsupported import %s" % ".".join(path))
                self.end_stmt()
                continue
            mod.rules.extend(self.parse_rule(mod))
        return mod

    def end_stmt(self):
        t = self.peek()
        if t.kind in ("nl", "eof") or self.at(";"):
            if self.at(";"):
                self.next()
            return
        self.fail("unexpected token %r" % (t.val,))

    def parse_path(self):
        parts = [self.ident_any()]
        while True:
            if self.at("."):
                self.next()
                parts.append(self.ident_any())
            elif self.at("["):
                self.next()
                t = self.next()
                if t.kind != "str":
                    self.fail("expected string in path")
                parts.append(t.val)
                self.expect("]")
            else:
                break
        return parts

    def ident_any(self):
        t = self.next()
        if t.kind != "ident":
            self.fail("expected identifier, got %r" % (t.val,), t)
        return t.val

    def parse_rule(self, mod):
        if self.accept("default"):
            name = self.ident()
            if not (self.accept(":=") or self.accept("=")):
                self.fail("expected := or = after default rule name")
            r = Rule("default", name, mod)
            r.value = self.parse_expr()
            self.end_stmt()
            return [r]
        name = self.ident()
        if self.at("("):
            self.next()
            params = []
            self.skip_newlines_only()
            while not self.at(")"):
                params.append(self.parse_term_expr())
                self.skip_newlines_only()
                if not self.accept(","):
                    break
                self.skip_newlines_only()
            self.expect(")")
            r = Rule("func", name, mod)
            r.params = params
            r.value = ("scalar", True)
            if self.accept(":=") or self.accept("="):
                r.value = self.parse_expr()
        elif self.at("["):
            self.next()
            key = self.parse_expr()
            self.expect("]")
            if self.accept(":=") or self.accept("="):
                r = Rule("object", name, mod)
                r.key = key
                r.value = self.parse_expr()
            else:
                r = Rule("set", name, mod)
                r.key = key
        elif self.at("contains") and self.peek(1).val != "(":
            self.next()
            r = Rule("set", name, mod)
            r.key = self.parse_expr()
        else:
            r = Rule("complete", name, mod)
            r.value = ("scalar", True)
            if self.accept(":=") or self.accept("="):
                r.value = self.parse_expr()
        r.body = self.parse_rule_body()
        # else chain
        while True:
            save = self.pos
            self.skip_newlines_only()
            if self.at("else"):
                self.next()
                if r.kind not in ("complete", "func"):
                    self.fail("else is only allowed on complete rules")
                val = ("scalar", True)
                if self.accept(":=") or self.accept("="):
                    val = self.parse_expr()
                body = self.parse_rule_body()
                r.elses.append((val, body))
            else:
                self.pos = save
                break
        self.end_stmt()
        return [r]

    def parse_rule_body(self):
        had_if = bool(self.accept("if"))
        if self.at("{"):
            self.next()
            return self.parse_body("}")
        if had_if:
            return [self.parse_literal()]
        return []

    def parse_body(self, end):
        lits = []
        self.skip_nl()
        while not self.at(end):
            if self.peek().kind == "eof":
                self.fail("unexpected end of input in body")
            lits.append(self.parse_literal())
            t = self.peek()
            if t.kind == "nl" or self.at(";"):
                self.skip_nl()
            elif not self.at(end):
                self.fail("unexpected token %r" % (t.val,))
        self.expect(end)
        return lits

    def parse_literal(self):
        save_bar = self.no_bar
        self.no_bar = 0
        try:
            if self.accept("not"):
                return ("not", self.parse_expr())
            if self.accept("some"):
                terms = [self.parse_term_expr()]
                while self.accept(","):
                    terms.append(self.parse_term_expr())
                if self.accept("in"):
                    if len(terms) > 2:
                        self.fail("too many variables in some ... in")
                    coll = self.parse_cmp()
                    if len(terms) == 1:
                        return ("some_in", None, terms[0], coll)
                    return ("some_in", terms[0], terms[1], coll)
                names = []
                for t in terms:
                    if t[0] != "var":
                        self.fail("some expects variables")
                    names.append(t[1])
                return ("some_decl", names)
            if self.accept("every"):
                terms = [self.parse_term_expr()]
                if self.accept(","):
                    terms.append(self.parse_term_expr())
                self.expect("in")
                coll = self.parse_cmp()
                self.expect("{")
                body = self.parse_body("}")
                if len(terms) == 1:
                    return ("every", None, terms[0], coll, body)
                return ("every", terms[0], terms[1], coll, body)
            e = self.parse_expr()
            if self.at("with"):
                self.fail("'with' is not supported")
            return ("expr", e)
        finally:
            self.no_bar = save_bar

    # -- expressions -----------------------------------------------------
    def parse_expr(self):
        left = self.parse_in()
        if self.accept(":="):
            return ("assign", left, self.parse_in())
        if self.accept("="):
            return ("unify", left, self.parse_in())
        return left

    def parse_in(self):
        left = self.parse_cmp()
        while self.at("in"):
            self.next()
            left = ("in", left, self.parse_cmp())
        return left

    def parse_cmp(self):
        left = self.parse_or()
        t = self.peek()
        if t.kind == "op" and t.val in CMP_OPS:
            self.next()
            right = self.parse_or()
            return ("binop", t.val, left, right)
        return left

    def parse_or(self):
        left = self.parse_and()
        while not self.no_bar and self.at("|"):
            self.next()
            left = ("binop", "|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_add()
        while self.at("&"):
            self.next()
            left = ("binop", "&", left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at("+") or self.at("-"):
            op = self.next().val
            left = ("binop", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at("*") or self.at("/") or self.at("%"):
            op = self.next().val
            left = ("binop", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at("-"):
            self.next()
            t = self.parse_unary()
            if t[0] == "scalar" and is_num(t[1]):
                return ("scalar", -t[1])
            return ("binop", "-", ("scalar", 0), t)
        return self.parse_term()

    def parse_term_expr(self):
        return self.parse_add()

    def parse_term(self):
        t = self.peek()
        if t.kind == "num" or t.kind == "str":
            self.next()
            return self.parse_postfix(("scalar", t.val))
        if t.kind == "ident":
            if t.val == "true":
                self.next()
                return ("scalar", True)
            if t.val == "false":
                self.next()
                return ("scalar", False)
            if t.val == "null":
                self.next()
                return ("scalar", None)
            if t.val in KEYWORDS:
                self.fail("unexpected keyword %r" % t.val)
            if t.val == "set" and self.at("(", off=1) and self.at(")", off=2):
                self.pos += 3
                return ("set", [])
            # dotted call?
            i = 1
            while self.at(".", off=i) and self.peek(i + 1).kind == "ident":
                i += 2
            if self.at("(", off=i):
                parts = []
                for j in range(0, i, 2):
                    parts.append(self.peek(j).val)
                self.pos += i
                self.next()  # (
                args = []
                save = self.no_bar
                self.no_bar = 0
                self.skip_newlines_only()
                while not self.at(")"):
                    args.append(self.parse_expr())
                    self.skip_newlines_only()
                    if not self.accept(","):
                        break
                    self.skip_newlines_only()
                self.no_bar = save
                self.expect(")")
                return self.parse_postfix(("call", ".".join(parts), args))
            self.next()
            return self.parse_postfix(("var", t.val))
        if self.at("("):
            self.next()
            save = self.no_bar
            self.no_bar = 0
            self.skip_newlines_only()
            e = self.parse_expr()
            self.skip_newlines_only()
            self.no_bar = save
            self.expect(")")
            return self.parse_postfix(e)
        if self.at("["):
            self.next()
            return self.parse_postfix(self.parse_array())
        if self.at("{"):
            self.next()
            return self.parse_postfix(self.parse_brace())
        self.fail("unexpected token %r" % (t.val,))

    def parse_postfix(self, head):
        path = []
        while True:
            if self.at(".") and self.peek(1).kind == "ident":
                self.next()
                path.append(("scalar", self.next().val))
            elif self.at("["):
                self.next()
                save = self.no_bar
                self.no_bar = 0
                path.append(self.parse_expr())
                self.no_bar = save
                self.expect("]")
            else:
                break
        if not path:
            return head
        if head[0] == "ref":
            return ("ref", head[1], head[2] + path)
        return ("ref", head, path)

    def _elem(self):
        self.no_bar += 1
        try:
            return self.parse_cmp()
        finally:
            self.no_bar -= 1

    def parse_array(self):
        self.skip_newlines_only()
        if self.accept("]"):
            return ("array", [])
        first = self._elem()
        self.skip_newlines_only()
        if self.accept("|"):
            body = self.parse_body("]")
            return ("arraycomp", first, body)
        items = [first]
        while self.accept(","):
            self.skip_newlines_only()
            if self.at("]"):
                break
            items.append(self._elem())
            self.skip_newlines_only()
        self.expect("]")
        return ("array", items)

    def parse_brace(self):
        self.skip_newlines_only()
        if self.accept("}"):
            return ("object", [])
        first = self._elem()
        self.skip_newlines_only()
        if self.accept(":"):
            self.skip_newlines_only()
            val = self._elem()
            self.skip_newlines_only()
            if self.accept("|"):
                body = self.parse_body("}")
                return ("objcomp", first, val, body)
            items = [(first, val)]
            while self.accept(","):
                self.skip_newlines_only()
                if self.at("}"):
                    break
                k = self._elem()
                self.skip_newlines_only()
                self.expect(":")
                self.skip_newlines_only()
                v = self._elem()
                self.skip_newlines_only()
                items.append((k, v))
            self.expect("}")
            return ("object", items)
        if self.accept("|"):
            body = self.parse_body("}")
            return ("setcomp", first, body)
        items = [first]
        while self.accept(","):
            self.skip_newlines_only()
            if self.at("}"):
                break
            items.append(self._elem())
            self.skip_newlines_only()
        self.expect("}")
        return ("set", items)


# --------------------------------------------------------------------------
# Builtins
# --------------------------------------------------------------------------

FORBIDDEN_BUILTINS = {
    "http.send": "network I/O is not allowed",
    "opa.runtime": "runtime introspection is not allowed",
    "trace": "tracing is not allowed",
    "rego.parse_module": "dynamic module parsing is not allowed",
    "io.jwt.decode_verify": "key fetching is not allowed",
}
FORBIDDEN_PREFIXES = ("net.", "http.", "io.", "os.", "file.", "opa.",
                      "crypto.", "rand.", "uuid.")


def _num(v):
    if not is_num(v):
        raise RegoRuntimeError("number expected")
    return v


def _str(v):
    if not isinstance(v, str):
        raise RegoRuntimeError("string expected")
    return v


def _coll(v):
    if isinstance(v, (list, RSet)):
        return list(v)
    if isinstance(v, dict):
        return list(v.values())
    raise RegoRuntimeError("collection expected")


def _count(v):
    if isinstance(v, (list, dict, RSet)):
        return len(v)
    if isinstance(v, str):
        return len(v)
    raise RegoRuntimeError("count: invalid operand")


def _sprintf(fmt, args):
    _str(fmt)
    if not isinstance(args, list):
        raise RegoRuntimeError("sprintf: args must be an array")
    it = iter(args)

    def rep(m):
        flags, width, prec, verb = m.group(1), m.group(2), m.group(3), \
            m.group(4)
        if verb == "%":
            return "%"
        try:
            v = next(it)
        except StopIteration:
            return "%!" + verb + "(MISSING)"
        spec = flags + width + ("." + prec if prec is not None else "")
        if verb in ("v", "s"):
            out = fmt_value(v)
            return ("%" + flags + width + "s") % out if width else out
        if verb == "q":
            return json.dumps(v if isinstance(v, str) else fmt_value(v))
        if verb == "t":
            return "true" if v is True else ("false" if v is False
                                             else fmt_value(v))
        if verb == "d":
            if is_num(v):
                return ("%" + flags + width + "d") % int(v)
            return fmt_value(v)
        if verb in ("f", "e", "g"):
            if is_num(v):
                if prec is None and verb == "f":
                    spec = flags + width + ".6"
                return ("%" + spec + verb) % float(v)
            return fmt_value(v)
        if verb == "x":
            if is_num(v):
                return "%x" % int(v)
            if isinstance(v, str):
                return v.encode("utf-8").hex()
        return fmt_value(v)

    return re.sub(r"%([-+ 0#]*)([0-9]*)(?:\.([0-9]+))?([vsdfqtxeg%])",
                  rep, fmt)


def _round(x):
    _num(x)
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def _arith_int(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _object_get(obj, key, default):
    if isinstance(key, list):
        cur = obj
        for k in key:
            if isinstance(cur, dict) and isinstance(k, str) and k in cur:
                cur = cur[k]
            elif isinstance(cur, list) and is_num(k) and \
                    0 <= int(k) < len(cur) and float(k).is_integer():
                cur = cur[int(k)]
            elif isinstance(cur, RSet) and k in cur:
                cur = k
            else:
                return default
        return cur
    if isinstance(obj, dict):
        return obj.get(key, default) if isinstance(key, str) else default
    raise RegoRuntimeError("object.get: object expected")


def _union_objects(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _union_objects(a[k], v) if k in a else v
        return out
    return b


def _to_number(v):
    if is_num(v):
        return v
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, str):
        if re.match(r"^-?[0-9]+$", v):
            return int(v)
        f = float(v)
        if math.isinf(f) or math.isnan(f):
            raise RegoRuntimeError("invalid number")
        return f
    raise RegoRuntimeError("to_number: invalid operand")


def _set_union(*sets):
    out = RSet()
    for s in sets:
        if not isinstance(s, RSet):
            raise RegoRuntimeError("set expected")
        for v in s:
            out.add(v)
    return out


def _intersection(sets):
    sets = list(sets)
    if not sets:
        return RSet()
    out = RSet(sets[0])
    for s in sets[1:]:
        out = RSet(v for v in out if v in s)
    return out


def _json_marshal(v):
    return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"))


def _parse_rfc3339_ns(s):
    import datetime
    _str(s)
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})[Tt](\d{2}):(\d{2}):(\d{2})"
                 r"(?:\.(\d+))?([Zz]|[+-]\d{2}:\d{2})$", s)
    if not m:
        raise RegoRuntimeError("invalid RFC3339 timestamp")
    y, mo, d, h, mi, se = (int(m.group(i)) for i in range(1, 7))
    frac = (m.group(7) or "0")[:9].ljust(9, "0")
    tz = m.group(8)
    dt = datetime.datetime(y, mo, d, h, mi, se,
                           tzinfo=datetime.timezone.utc)
    secs = int((dt - datetime.datetime(1970, 1, 1,
                                       tzinfo=datetime.timezone.utc))
               .total_seconds())
    if tz not in ("Z", "z"):
        sign = 1 if tz[0] == "+" else -1
        secs -= sign * (int(tz[1:3]) * 3600 + int(tz[4:6]) * 60)
    return secs * 1000000000 + int(frac)


def _regex_match(pattern, value):
    _str(pattern)
    _str(value)
    if len(pattern) > 1000:
        raise RegoRuntimeError("pattern too long")
    return re.search(pattern, value) is not None


def _split(s, sep):
    _str(s)
    _str(sep)
    if sep == "":
        return list(s)
    return s.split(sep)


def _numbers_range(a, b):
    a, b = int(_num(a)), int(_num(b))
    if abs(b - a) > 100000:
        raise RegoRuntimeError("range too large")
    step = 1 if b >= a else -1
    return list(range(a, b + step, step))


def _sort(v):
    return sorted(_coll(v), key=skey)


def _concat(sep, coll):
    _str(sep)
    items = _coll(coll)
    for x in items:
        _str(x)
    return sep.join(items)


def _sum(v):
    total = 0
    for x in _coll(v):
        total += _num(x)
    return total


def _product(v):
    total = 1
    for x in _coll(v):
        total *= _num(x)
    return total


def _max(v):
    items = _coll(v)
    if not items:
        raise RegoRuntimeError("empty")
    return max(items, key=skey)


def _min(v):
    items = _coll(v)
    if not items:
        raise RegoRuntimeError("empty")
    return min(items, key=skey)


def _substring(s, start, length):
    _str(s)
    start, length = int(_num(start)), int(_num(length))
    if start < 0:
        raise RegoRuntimeError("negative offset")
    if length < 0:
        return s[start:]
    return s[start:start + length]


def _indexof(s, sub):
    return _str(s).find(_str(sub))


def _object_remove(obj, keys):
    if not isinstance(obj, dict):
        raise RegoRuntimeError("object expected")
    ks = set(k for k in _coll(keys) if isinstance(k, str)) \
        if not isinstance(keys, dict) else set(keys)
    return {k: v for k, v in obj.items() if k not in ks}


def _object_filter(obj, keys):
    if not isinstance(obj, dict):
        raise RegoRuntimeError("object expected")
    ks = set(k for k in _coll(keys) if isinstance(k, str)) \
        if not isinstance(keys, dict) else set(keys)
    return {k: v for k, v in obj.items() if k in ks}


def _array_slice(arr, a, b):
    if not isinstance(arr, list):
        raise RegoRuntimeError("array expected")
    a, b = max(0, int(_num(a))), int(_num(b))
    return arr[a:max(a, b)]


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
    raise RegoRuntimeError("invalid base")


def _json_unmarshal(s):
    return json.loads(_str(s))


def _any(v):
    return any(x is True for x in _coll(v))


def _all(v):
    return all(x is True for x in _coll(v))


def _contains(s, sub):
    return _str(sub) in _str(s)


def _is_type(t):
    def f(v):
        if type_name(v) != t:
            raise RegoRuntimeError("type mismatch")
        return True
    return f


BUILTINS = {
    "count": (1, _count),
    "sum": (1, _sum),
    "product": (1, _product),
    "max": (1, _max),
    "min": (1, _min),
    "sort": (1, _sort),
    "abs": (1, lambda x: abs(_num(x))),
    "round": (1, _round),
    "ceil": (1, lambda x: int(math.ceil(_num(x)))),
    "floor": (1, lambda x: int(math.floor(_num(x)))),
    "to_number": (1, _to_number),
    "concat": (2, _concat),
    "contains": (2, _contains),
    "strings.any_prefix_match": (2, lambda s, p: any(
        x.startswith(y) for x in ([s] if isinstance(s, str) else _coll(s))
        for y in ([p] if isinstance(p, str) else _coll(p)))),
    "startswith": (2, lambda s, p: _str(s).startswith(_str(p))),
    "endswith": (2, lambda s, p: _str(s).endswith(_str(p))),
    "lower": (1, lambda s: _str(s).lower()),
    "upper": (1, lambda s: _str(s).upper()),
    "split": (2, _split),
    "trim": (2, lambda s, c: _str(s).strip(_str(c))),
    "trim_left": (2, lambda s, c: _str(s).lstrip(_str(c))),
    "trim_right": (2, lambda s, c: _str(s).rstrip(_str(c))),
    "trim_prefix": (2, lambda s, p: _str(s)[len(p):]
                    if _str(s).startswith(_str(p)) else s),
    "trim_suffix": (2, lambda s, p: _str(s)[:-len(p)]
                    if p and _str(s).endswith(_str(p)) else s),
    "trim_space": (1, lambda s: _str(s).strip()),
    "replace": (3, lambda s, o, n: _str(s).replace(_str(o), _str(n))),
    "sprintf": (2, _sprintf),
    "format_int": (2, _format_int),
    "indexof": (2, _indexof),
    "substring": (3, _substring),
    "strings.reverse": (1, lambda s: _str(s)[::-1]),
    "is_number": (1, _is_type("number")),
    "is_string": (1, _is_type("string")),
    "is_boolean": (1, _is_type("boolean")),
    "is_array": (1, _is_type("array")),
    "is_object": (1, _is_type("object")),
    "is_set": (1, _is_type("set")),
    "is_null": (1, _is_type("null")),
    "type_name": (1, type_name),
    "object.get": (3, _object_get),
    "object.keys": (1, lambda o: RSet(o.keys()) if isinstance(o, dict)
                    else (_ for _ in ()).throw(RegoRuntimeError("object"))),
    "object.remove": (2, _object_remove),
    "object.filter": (2, _object_filter),
    "object.union": (2, _union_objects),
    "array.concat": (2, lambda a, b: list(a) + list(b)
                     if isinstance(a, list) and isinstance(b, list)
                     else (_ for _ in ()).throw(RegoRuntimeError("array"))),
    "array.slice": (3, _array_slice),
    "array.reverse": (1, lambda a: list(reversed(a))
                      if isinstance(a, list)
                      else (_ for _ in ()).throw(RegoRuntimeError("array"))),
    "union": (1, lambda s: _set_union(*list(s))),
    "intersection": (1, _intersection),
    "json.marshal": (1, _json_marshal),
    "json.unmarshal": (1, _json_unmarshal),
    "json.is_valid": (1, lambda s: _json_valid(s)),
    "regex.match": (2, _regex_match),
    "re_match": (2, _regex_match),
    "time.parse_rfc3339_ns": (1, _parse_rfc3339_ns),
    "numbers.range": (2, _numbers_range),
    "any": (1, _any),
    "all": (1, _all),
    "print": (-1, lambda *a: True),
}


def _json_valid(s):
    try:
        json.loads(_str(s))
        return True
    except ValueError:
        return False


# --------------------------------------------------------------------------
# Compiled bundle
# --------------------------------------------------------------------------

def _walk_terms(node, visit):
    if isinstance(node, tuple):
        visit(node)
        for x in node[1:]:
            _walk_terms(x, visit)
    elif isinstance(node, list):
        for x in node:
            _walk_terms(x, visit)


class Bundle(object):
    """Parsed, checked set of modules plus static data."""

    def __init__(self, modules, data):
        self.data = data if isinstance(data, dict) else {}
        self.modules = []
        self.pkgs = {}  # pkg tuple -> {name: [Rule]}
        for filename in sorted(modules):
            mod = Parser(modules[filename], filename).parse_module()
            self.modules.append(mod)
            rules = self.pkgs.setdefault(mod.package, {})
            for r in mod.rules:
                rules.setdefault(r.name, []).append(r)
        for pkg, rules in self.pkgs.items():
            for name, defs in rules.items():
                kinds = set("complete" if d.kind == "default" else d.kind
                            for d in defs)
                if len(kinds) > 1:
                    raise RegoError("rule %s.%s has conflicting kinds"
                                    % (".".join(pkg), name))
                if sum(1 for d in defs if d.kind == "default") > 1:
                    raise RegoError("multiple default rules for %s.%s"
                                    % (".".join(pkg), name))
        self._check_calls()

    def _check_calls(self):
        for mod in self.modules:
            for r in mod.rules:
                def visit(t, mod=mod):
                    if t and t[0] == "call":
                        self._check_call(t[1], len(t[2]), mod)
                _walk_terms([r.key, r.value, r.params, r.body,
                             r.elses], visit)

    def _check_call(self, fname, nargs, mod):
        if fname in FORBIDDEN_BUILTINS:
            raise RegoError("builtin %s is not allowed: %s"
                            % (fname, FORBIDDEN_BUILTINS[fname]),
                            builtin=fname, reason="forbidden_builtin")
        if self.find_func(fname, mod) is not None:
            return
        if fname in BUILTINS:
            arity = BUILTINS[fname][0]
            if arity >= 0 and arity != nargs:
                raise RegoError("builtin %s expects %d arguments"
                                % (fname, arity), builtin=fname)
            return
        if fname.startswith(FORBIDDEN_PREFIXES):
            raise RegoError("builtin %s is not allowed: external I/O is "
                            "not permitted" % fname, builtin=fname,
                            reason="forbidden_builtin")
        raise RegoError("undefined function %s" % fname, function=fname,
                        reason="undefined_function")

    def find_func(self, fname, mod):
        parts = fname.split(".")
        if len(parts) == 1:
            defs = self.pkgs.get(mod.package, {}).get(parts[0])
            if defs and defs[0].kind == "func":
                return defs
            return None
        if parts[0] in mod.imports and mod.imports[parts[0]][0] == "data":
            full = list(mod.imports[parts[0]][1]) + parts[1:]
        elif parts[0] == "data":
            full = parts[1:]
        else:
            return None
        if len(full) < 2:
            return None
        defs = self.pkgs.get(tuple(full[:-1]), {}).get(full[-1])
        if defs and defs[0].kind == "func":
            return defs
        return None

    def has_rule(self, pkg, name):
        return name in self.pkgs.get(tuple(pkg), {})


# --------------------------------------------------------------------------
# Evaluator
# --------------------------------------------------------------------------

class Evaluator(object):
    def __init__(self, bundle, input_doc, deadline):
        self.b = bundle
        self.input = input_doc
        self.deadline = deadline
        self.memo = {}
        self.active = set()
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps & 127 == 0 and time.monotonic() > self.deadline:
            raise EvalTimeout()

    # -- rules -----------------------------------------------------------
    def rule_value(self, pkg, name):
        key = (pkg, name)
        if key in self.memo:
            return self.memo[key]
        if key in self.active:
            raise RegoRuntimeError("recursion detected in rule %s"
                                   % ".".join(pkg + (name,)))
        self.active.add(key)
        try:
            defs = self.b.pkgs[pkg][name]
            val = self._eval_rule(defs)
        finally:
            self.active.discard(key)
        self.memo[key] = val
        return val

    def _eval_rule(self, defs):
        kind = defs[0].kind
        if kind == "default":
            kind = "complete"
        if kind == "set":
            out = RSet()
            for r in defs:
                for env in self.eval_body(r.body, {}, r.module):
                    for v, _ in self.eval_term(r.key, env, r.module):
                        out.add(v)
            return out
        if kind == "object":
            out = {}
            for r in defs:
                for env in self.eval_body(r.body, {}, r.module):
                    for k, e2 in self.eval_term(r.key, env, r.module):
                        for v, _ in self.eval_term(r.value, e2, r.module):
                            if not isinstance(k, str):
                                k = _json_marshal(k)
                            if k in out and not veq(out[k], v):
                                raise RegoRuntimeError(
                                    "object keys must be unique")
                            out[k] = v
            return out
        if kind == "func":
            return UNDEF
        result = UNDEF
        default = UNDEF
        for r in defs:
            if r.kind == "default":
                for v, _ in self.eval_term(r.value, {}, r.module):
                    default = v
                    break
                continue
            v = self._first_value(r.body, r.value, {}, r.module, r.elses)
            if v is UNDEF:
                continue
            if result is not UNDEF and not veq(result, v):
                raise RegoRuntimeError("complete rule %s produced "
                                       "conflicting values" % r.name)
            result = v
        return result if result is not UNDEF else default

    def _first_value(self, body, value, env0, mod, elses=()):
        chain = [(value, body)] + list(elses)
        for val_t, b in chain:
            for env in self.eval_body(b, env0, mod):
                for v, _ in self.eval_term(val_t, env, mod):
                    return v
        return UNDEF

    def call_func(self, defs, args):
        result = UNDEF
        for r in defs:
            if len(r.params) != len(args):
                continue
            envs = [{}]
            for p, a in zip(r.params, args):
                nxt = []
                for env in envs:
                    nxt.extend(self.match(p, a, env, r.module, True))
                envs = nxt
            for env in envs:
                v = self._first_value(r.body, r.value, env, r.module,
                                      r.elses)
                if v is not UNDEF:
                    if result is not UNDEF and not veq(result, v):
                        raise RegoRuntimeError("functions must not produce "
                                               "multiple outputs")
                    result = v
                    break
        return result

    # -- data tree -------------------------------------------------------
    def node_value(self, prefix):
        """Materialize data at a path prefix (static + virtual)."""
        val = self._static(prefix)
        out = dict(val) if isinstance(val, dict) else None
        n = len(prefix)
        for pkg, rules in self.b.pkgs.items():
            if pkg[:n] != prefix:
                continue
            if out is None:
                if val is not UNDEF:
                    return val
                out = {}
            cur = out
            for part in pkg[n:]:
                nxt = cur.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                else:
                    nxt = dict(nxt)
                cur[part] = nxt
                cur = nxt
            for name, defs in rules.items():
                if defs[0].kind == "func":
                    continue
                v = self.rule_value(pkg, name)
                if v is not UNDEF:
                    cur[name] = v
        if out is None:
            return val
        return out

    def _static(self, prefix):
        cur = self.b.data
        for p in prefix:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return UNDEF
        return cur

    def _is_pkg_prefix(self, prefix):
        n = len(prefix)
        return any(pkg[:n] == prefix for pkg in self.b.pkgs)

    def eval_data_ref(self, prefix, path, env, mod):
        """Walk `data` with a constant-prefix fast path."""
        i = 0
        prefix = tuple(prefix)
        while i < len(path):
            t = path[i]
            if t[0] != "scalar" or not isinstance(t[1], str):
                break
            k = t[1]
            if prefix in self.b.pkgs and k in self.b.pkgs[prefix]:
                defs = self.b.pkgs[prefix][k]
                if defs[0].kind == "func":
                    return
                v = self.rule_value(prefix, k)
                if v is UNDEF:
                    return
                for r in self.walk(v, path[i + 1:], env, mod):
                    yield r
                return
            if self._is_pkg_prefix(prefix + (k,)):
                prefix = prefix + (k,)
                i += 1
                continue
            # Purely static data below this point.
            v = self._static(prefix + (k,))
            if v is UNDEF:
                return
            for r in self.walk(v, path[i + 1:], env, mod):
                yield r
            return
        v = self.node_value(prefix)
        if v is UNDEF:
            return
        for r in self.walk(v, path[i:], env, mod):
            yield r

    # -- terms -----------------------------------------------------------
    def is_unbound(self, t, env, mod):
        if t[0] != "var":
            return False
        name = t[1]
        if name == "_":
            return True
        if name in env:
            return env[name] is UNBOUND
        if name in ("input", "data") or name in mod.imports:
            return False
        if self.b.has_rule(mod.package, name):
            return False
        return True

    def has_unbound(self, t, env, mod):
        if t[0] == "var":
            return self.is_unbound(t, env, mod)
        if t[0] == "array":
            return any(self.has_unbound(x, env, mod) for x in t[1])
        if t[0] == "object":
            return any(self.has_unbound(v, env, mod) for _, v in t[1])
        return False

    def lookup_var(self, name, env, mod):
        """Yield the value for a non-local identifier (or nothing)."""
        if name in env:
            v = env[name]
            if v is not UNBOUND:
                yield v
            return
        if name == "input":
            if self.input is not UNDEF:
                yield self.input
            return
        if name == "data":
            v = self.node_value(())
            yield v
            return
        if name in mod.imports:
            root, path = mod.imports[name]
            for v, _ in self.eval_term(
                    ("ref", ("var", root),
                     [("scalar", p) for p in path]), {}, mod):
                yield v
            return
        if self.b.has_rule(mod.package, name):
            defs = self.b.pkgs[mod.package][name]
            if defs[0].kind == "func":
                return
            v = self.rule_value(mod.package, name)
            if v is not UNDEF:
                yield v

    def eval_terms(self, terms, env, mod):
        if not terms:
            yield [], env
            return
        for v, e in self.eval_term(terms[0], env, mod):
            for rest, e2 in self.eval_terms(terms[1:], e, mod):
                yield [v] + rest, e2

    def eval_term(self, t, env, mod):
        self.tick()
        kind = t[0]
        if kind == "scalar":
            yield t[1], env
        elif kind == "var":
            if t[1] == "_":
                return
            for v in self.lookup_var(t[1], env, mod):
                yield v, env
        elif kind == "ref":
            head = t[1]
            path = t[2]
            if head[0] == "var" and head[1] not in env:
                name = head[1]
                if name == "data":
                    for r in self.eval_data_ref((), path, env, mod):
                        yield r
                    return
                if name in mod.imports and mod.imports[name][0] == "data":
                    pre = mod.imports[name][1]
                    for r in self.eval_data_ref(
                            (), [("scalar", p) for p in pre] + path,
                            env, mod):
                        yield r
                    return
            for hv, e in self.eval_term(head, env, mod):
                for r in self.walk(hv, path, e, mod):
                    yield r
        elif kind == "array":
            for vals, e in self.eval_terms(t[1], env, mod):
                yield vals, e
        elif kind == "set":
            for vals, e in self.eval_terms(t[1], env, mod):
                yield RSet(vals), e
        elif kind == "object":
            flat = []
            for k, v in t[1]:
                flat.append(k)
                flat.append(v)
            for vals, e in self.eval_terms(flat, env, mod):
                out = {}
                ok = True
                for i in range(0, len(vals), 2):
                    k = vals[i]
                    if not isinstance(k, str):
                        k = _json_marshal(k)
                    out[k] = vals[i + 1]
                if ok:
                    yield out, e
        elif kind == "arraycomp":
            out = []
            for e in self.eval_body(t[2], env, mod):
                for v, _ in self.eval_term(t[1], e, mod):
                    out.append(v)
            yield out, env
        elif kind == "setcomp":
            out = RSet()
            for e in self.eval_body(t[2], env, mod):
                for v, _ in self.eval_term(t[1], e, mod):
                    out.add(v)
            yield out, env
        elif kind == "objcomp":
            out = {}
            for e in self.eval_body(t[3], env, mod):
                for k, e2 in self.eval_term(t[1], e, mod):
                    for v, _ in self.eval_term(t[2], e2, mod):
                        if not isinstance(k, str):
                            k = _json_marshal(k)
                        if k in out and not veq(out[k], v):
                            raise RegoRuntimeError("object keys must be "
                                                   "unique")
                        out[k] = v
            yield out, env
        elif kind == "call":
            for args, e in self.eval_terms(t[2], env, mod):
                v = self.call(t[1], args, mod)
                if v is not UNDEF:
                    yield v, e
        elif kind == "binop":
            for (a, b), e in self.eval_terms([t[2], t[3]], env, mod):
                v = self.binop(t[1], a, b)
                if v is not UNDEF:
                    yield v, e
        elif kind == "in":
            for (x, coll), e in self.eval_terms([t[1], t[2]], env, mod):
                if isinstance(coll, RSet):
                    yield (x in coll), e
                elif isinstance(coll, list):
                    yield any(veq(x, c) for c in coll), e
                elif isinstance(coll, dict):
                    yield any(veq(x, c) for c in coll.values()), e
                elif isinstance(coll, str):
                    yield False, e
        elif kind in ("unify", "assign"):
            for e in self.unify(t[1], t[2], env, mod, kind == "assign"):
                yield True, e
        else:
            raise RegoRuntimeError("unknown term %s" % kind)

    def walk(self, value, path, env, mod):
        if not path:
            yield value, env
            return
        self.tick()
        t = path[0]
        rest = path[1:]
        if self.is_unbound(t, env, mod):
            name = t[1]
            for k, v in self.items(value):
                e = env
                if name != "_":
                    e = dict(env)
                    e[name] = k
                for r in self.walk(v, rest, e, mod):
                    yield r
            return
        if t[0] in ("array", "object") and self.has_unbound(t, env, mod):
            for k, v in self.items(value):
                for e in self.match(t, k, env, mod, False):
                    for r in self.walk(v, rest, e, mod):
                        yield r
            return
        for k, e in self.eval_term(t, env, mod):
            found, v = self.index(value, k)
            if found:
                for r in self.walk(v, rest, e, mod):
                    yield r

    @staticmethod
    def items(value):
        if isinstance(value, list):
            return list(enumerate(value))
        if isinstance(value, dict):
            return list(value.items())
        if isinstance(value, RSet):
            return [(v, v) for v in value]
        return []

    @staticmethod
    def index(value, k):
        if isinstance(value, dict):
            if isinstance(k, str) and k in value:
                return True, value[k]
            return False, None
        if isinstance(value, list):
            if is_num(k) and float(k).is_integer() and \
                    0 <= int(k) < len(value):
                return True, value[int(k)]
            return False, None
        if isinstance(value, RSet):
            if k in value:
                return True, k
        return False, None

    def call(self, fname, args, mod):
        defs = self.b.find_func(fname, mod)
        if defs is not None:
            return self.call_func(defs, args)
        spec = BUILTINS.get(fname)
        if spec is None:
            raise RegoRuntimeError("undefined function %s" % fname)
        try:
            return spec[1](*args)
        except (EvalTimeout, RegoRuntimeError):
            return UNDEF
        except Exception:
            return UNDEF

    def binop(self, op, a, b):
        if op == "==":
            return veq(a, b)
        if op == "!=":
            return not veq(a, b)
        if op in ("<", "<=", ">", ">="):
            ka, kb = skey(a), skey(b)
            return {"<": ka < kb, "<=": ka <= kb, ">": ka > kb,
                    ">=": ka >= kb}[op]
        if op in ("|", "&") or (op == "-" and isinstance(a, RSet)):
            if not (isinstance(a, RSet) and isinstance(b, RSet)):
                return UNDEF
            if op == "|":
                return _set_union(a, b)
            if op == "&":
                return RSet(v for v in a if v in b)
            return RSet(v for v in a if v not in b)
        if not (is_num(a) and is_num(b)):
            if op == "+" and isinstance(a, str) and isinstance(b, str):
                return UNDEF
            return UNDEF
        if op == "+":
            return _arith_int(a + b)
        if op == "-":
            return _arith_int(a - b)
        if op == "*":
            return _arith_int(a * b)
        if op == "/":
            if b == 0:
                return UNDEF
            r = a / b
            return _arith_int(r)
        if op == "%":
            if b == 0 or not float(a).is_integer() or \
                    not float(b).is_integer():
                return UNDEF
            a, b = int(a), int(b)
            r = abs(a) % abs(b)
            return -r if a < 0 else r
        return UNDEF

    # -- unification -----------------------------------------------------
    def bind(self, name, value, env):
        if name == "_":
            return env
        e = dict(env)
        e[name] = value
        return e

    def match(self, pattern, value, env, mod, force):
        """Match a pattern term against a concrete value; yield envs."""
        kind = pattern[0]
        if kind == "var":
            name = pattern[1]
            if name == "_":
                yield env
                return
            if force or self.is_unbound(pattern, env, mod):
                yield self.bind(name, value, env)
                return
        if kind == "array" and (force or self.has_unbound(pattern, env,
                                                          mod)):
            if not isinstance(value, list) or len(value) != len(pattern[1]):
                return
            envs = [env]
            for p, v in zip(pattern[1], value):
                nxt = []
                for e in envs:
                    nxt.extend(self.match(p, v, e, mod, force))
                envs = nxt
            for e in envs:
                yield e
            return
        if kind == "object" and (force or self.has_unbound(pattern, env,
                                                           mod)):
            if not isinstance(value, dict) or \
                    len(value) != len(pattern[1]):
                return
            envs = [env]
            for kt, vt in pattern[1]:
                nxt = []
                for e in envs:
                    for k, e2 in self.eval_term(kt, e, mod):
                        if isinstance(k, str) and k in value:
                            nxt.extend(self.match(vt, value[k], e2, mod,
                                                  force))
                envs = nxt
            for e in envs:
                yield e
            return
        for pv, e in self.eval_term(pattern, env, mod):
            if veq(pv, value):
                yield e

    def unify(self, a, b, env, mod, assign):
        if assign or self.has_unbound(a, env, mod):
            for vb, e in self.eval_term(b, env, mod):
                for r in self.match(a, vb, e, mod, assign):
                    yield r
            return
        if self.has_unbound(b, env, mod):
            for va, e in self.eval_term(a, env, mod):
                for r in self.match(b, va, e, mod, False):
                    yield r
            return
        for va, e in self.eval_term(a, env, mod):
            for vb, e2 in self.eval_term(b, e, mod):
                if veq(va, vb):
                    yield e2

    # -- bodies ----------------------------------------------------------
    def eval_body(self, lits, env, mod, i=0):
        if i >= len(lits):
            yield env
            return
        self.tick()
        lit = lits[i]
        kind = lit[0]
        if kind == "expr":
            for v, e in self.eval_term(lit[1], env, mod):
                if v is not False:
                    for r in self.eval_body(lits, e, mod, i + 1):
                        yield r
        elif kind == "not":
            ok = False
            for v, _ in self.eval_term(lit[1], env, mod):
                if v is not False:
                    ok = True
                    break
            if not ok:
                for r in self.eval_body(lits, env, mod, i + 1):
                    yield r
        elif kind == "some_decl":
            e = dict(env)
            for name in lit[1]:
                e[name] = UNBOUND
            for r in self.eval_body(lits, e, mod, i + 1):
                yield r
        elif kind == "some_in":
            kt, vt, ct = lit[1], lit[2], lit[3]
            for coll, e in self.eval_term(ct, env, mod):
                for k, v in self.items(coll):
                    envs = [e]
                    if kt is not None:
                        envs = list(self.match(kt, k, e, mod, True))
                    for e2 in envs:
                        for e3 in self.match(vt, v, e2, mod, True):
                            for r in self.eval_body(lits, e3, mod, i + 1):
                                yield r
        elif kind == "every":
            kt, vt, ct, body = lit[1], lit[2], lit[3], lit[4]
            for coll, e in self.eval_term(ct, env, mod):
                ok = True
                for k, v in self.items(coll):
                    envs = [e]
                    if kt is not None:
                        envs = list(self.match(kt, k, e, mod, True))
                    good = False
                    for e2 in envs:
                        for e3 in self.match(vt, v, e2, mod, True):
                            for _ in self.eval_body(body, e3, mod):
                                good = True
                                break
                            if good:
                                break
                        if good:
                            break
                    if not good:
                        ok = False
                        break
                if ok:
                    for r in self.eval_body(lits, e, mod, i + 1):
                        yield r
        else:
            raise RegoRuntimeError("unknown literal %s" % kind)


def compile_bundle(modules, data):
    return Bundle(modules, data)


def query(ev, query_path):
    """Evaluate data.<query_path> with an Evaluator.  Returns
    (json_value_or_None, is_collection)."""
    path = [("scalar", p) for p in query_path]
    for v, _ in ev.eval_data_ref((), path, {}, Module("<query>")):
        return to_json(v), isinstance(v, (list, RSet))
    return None, False


def evaluate(bundle, input_doc, query_path, deadline):
    """Evaluate data.<query_path>; returns JSON value or None if undefined.
    May raise EvalTimeout or RegoRuntimeError."""
    return query(Evaluator(bundle, input_doc, deadline), query_path)
