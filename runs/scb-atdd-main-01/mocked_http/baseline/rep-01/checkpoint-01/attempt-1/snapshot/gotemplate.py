"""A Python implementation of a large subset of Go's text/template language,
plus a selection of Sprig helper functions.

Behaves like Go's text/template with Option("missingkey=error").
"""
import base64
import math
import os
import re
import sys
import json
import uuid
from decimal import Decimal
from urllib.parse import quote_plus

sys.setrecursionlimit(max(sys.getrecursionlimit(), 10000))


class TemplateError(Exception):
    pass


# ---------------------------------------------------------------------------
# Go-like value objects
# ---------------------------------------------------------------------------

def canonical_header_key(k):
    for ch in k:
        if not (ch.isalnum() or ch in "!#$%&'*+-.^_`|~"):
            return k
    return "-".join(p[:1].upper() + p[1:].lower() for p in k.split("-"))


class GoValues(dict):
    """map[string][]string with Get/Values methods (http.Header, url.Values)."""

    def __init__(self, canonical=True, typename="http.Header"):
        super().__init__()
        self._canonical = canonical
        self._typename = typename

    def _key(self, k):
        return canonical_header_key(k) if self._canonical else k

    def add(self, k, v):
        self.setdefault(self._key(k), []).append(v)

    def go_type(self):
        return self._typename

    def go_methods(self):
        return {
            "Get": (self._get, 1),
            "Values": (self._values, 1),
            "Has": (self._has, 1),
        }

    def _get(self, k):
        k = _need_str(k, "Get")
        vs = dict.get(self, self._key(k))
        return vs[0] if vs else ""

    def _values(self, k):
        k = _need_str(k, "Values")
        return list(dict.get(self, self._key(k)) or [])

    def _has(self, k):
        k = _need_str(k, "Has")
        return self._key(k) in self


class GoStruct(object):
    def __init__(self, typename, fields=None, methods=None):
        self.typename = typename
        self.fields = fields or {}
        self.methods = methods or {}

    def go_type(self):
        return self.typename

    def go_methods(self):
        return self.methods


# ---------------------------------------------------------------------------
# Formatting helpers (fmt package emulation)
# ---------------------------------------------------------------------------

def type_name(v):
    if v is None:
        return "<nil>"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float64"
    if isinstance(v, str):
        return "string"
    if hasattr(v, "go_type"):
        return v.go_type()
    if isinstance(v, (list, tuple)):
        return "[]interface {}"
    if isinstance(v, dict):
        return "map[string]interface {}"
    if callable(v):
        return "func"
    return type(v).__name__


def _float_digits(v):
    """Shortest decimal digits and decimal-point position for v (v > 0)."""
    d = Decimal(repr(v))
    sign, digits, exp = d.as_tuple()
    digits = list(digits)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    nd = len(digits)
    dp = nd + exp
    return "".join(str(x) for x in digits), dp


def go_float(v, verb="g", prec=-1):
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    if prec >= 0:
        return ("%." + str(prec) + verb) % v
    if v == 0:
        return "-0" if math.copysign(1, v) < 0 else "0"
    neg = v < 0
    digs, dp = _float_digits(abs(v))
    exp = dp - 1
    # strconv 'g' with shortest precision uses eprec = 6:
    # %e when exp < -4 || exp >= 6  (Go: fmt.Sprint(1e6) == "1e+06")
    if exp < -4 or exp >= 6:
        mant = digs[0] + ("." + digs[1:] if len(digs) > 1 else "")
        s = "%se%s%02d" % (mant, "-" if exp < 0 else "+", abs(exp))
    elif dp <= 0:
        s = "0." + "0" * (-dp) + digs
    elif dp >= len(digs):
        s = digs + "0" * (dp - len(digs))
    else:
        s = digs[:dp] + "." + digs[dp:]
    if verb == "G":
        s = s.upper()
    return ("-" if neg else "") + s


def go_fmt_v(v, top=False):
    if v is None:
        return "<nil>"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return go_float(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return "[" + " ".join(str(b) for b in v) + "]"
    if isinstance(v, GoStruct):
        return "{" + " ".join(go_fmt_v(x) for x in v.fields.values()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(go_fmt_v(x) for x in v) + "]"
    if isinstance(v, dict):
        keys = _sorted_keys(v)
        return "map[" + " ".join("%s:%s" % (go_fmt_v(k), go_fmt_v(v[k])) for k in keys) + "]"
    if callable(v):
        return "0x0"
    return str(v)


def _sorted_keys(d):
    try:
        return sorted(d.keys())
    except TypeError:
        return sorted(d.keys(), key=lambda k: str(k))


def go_quote(s, quote='"'):
    out = [quote]
    for ch in s:
        o = ord(ch)
        if ch == quote:
            out.append("\\" + ch)
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\a":
            out.append("\\a")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\v":
            out.append("\\v")
        elif o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        elif o >= 0x80 and not ch.isprintable():
            out.append("\\u%04x" % o if o < 0x10000 else "\\U%08x" % o)
        else:
            out.append(ch)
    out.append(quote)
    return "".join(out)


def go_sprint(args):
    out = []
    prev_str = False
    for i, a in enumerate(args):
        is_str = isinstance(a, str)
        if i > 0 and not is_str and not prev_str:
            out.append(" ")
        out.append(go_fmt_v(a))
        prev_str = is_str
    return "".join(out)


def go_sprintln(args):
    return " ".join(go_fmt_v(a) for a in args) + "\n"


def _pad(s, width, flags, zero_ok=True):
    if width is None or len(s) >= width:
        return s
    if "-" in flags:
        return s + " " * (width - len(s))
    if "0" in flags and zero_ok:
        if s[:1] in "+-":
            return s[0] + "0" * (width - len(s)) + s[1:]
        return "0" * (width - len(s)) + s
    return " " * (width - len(s)) + s


def _fmt_one(verb, flags, width, prec, a):
    def bad():
        if a is None:
            return "%!" + verb + "(<nil>)"
        return "%!" + verb + "(" + type_name(a) + "=" + go_fmt_v(a) + ")"

    if verb == "T":
        return _pad(type_name(a), width, flags)
    if verb == "v":
        if isinstance(a, float) and prec is not None:
            s = go_float(a, "g", prec)
        elif "#" in flags:
            s = _sharp_v(a)
        else:
            s = go_fmt_v(a)
        return _pad(s, width, flags, isinstance(a, (int, float)) and not isinstance(a, bool))
    if isinstance(a, (list, tuple)) and not isinstance(a, str):
        if verb in "sxXq" and all(isinstance(x, int) and not isinstance(x, bool) for x in a) and False:
            pass
        return "[" + " ".join(_fmt_one(verb, flags, width, prec, x) for x in a) + "]"
    if isinstance(a, bool):
        if verb == "t":
            return _pad("true" if a else "false", width, flags)
        return bad()
    if isinstance(a, int):
        if verb == "c":
            try:
                return _pad(chr(a), width, flags)
            except (ValueError, OverflowError):
                return _pad("�", width, flags)
        if verb == "q":
            try:
                return _pad(go_quote(chr(a), "'"), width, flags)
            except (ValueError, OverflowError):
                return bad()
        if verb == "U":
            return _pad("U+%04X" % a, width, flags)
        if verb in "dxXo":
            spec = "%" + flags.replace("#", "" if verb in "o" else "#") + \
                   ("" if width is None else str(width)) + \
                   ("" if prec is None else "." + str(prec)) + verb
            s = spec % a
            if verb == "o" and "#" in flags:
                s = s.replace(oct(abs(a))[2:], "0" + oct(abs(a))[2:], 1) if a != 0 else s
            return s
        if verb in "bO":
            body = format(abs(a), "b") if verb == "b" else "0o" + format(abs(a), "o")
            s = ("-" if a < 0 else ("+" if "+" in flags else "")) + body
            return _pad(s, width, flags)
        return bad()
    if isinstance(a, float):
        if verb in "eEfFgG":
            if verb in "gG" and prec is None:
                s = go_float(a, verb)
                if "+" in flags and a >= 0:
                    s = "+" + s
                return _pad(s, width, flags)
            p = 6 if prec is None else prec
            spec = "%" + flags + ("" if width is None else str(width)) + "." + str(p) + verb
            return spec % a
        return bad()
    if isinstance(a, str):
        if verb == "s":
            s = a if prec is None else a[:prec]
            return _pad(s, width, flags)
        if verb == "q":
            if "#" in flags and "`" not in a:
                return _pad("`" + a + "`", width, flags)
            return _pad(go_quote(a), width, flags)
        if verb in "xX":
            b = a.encode("utf-8")
            if prec is not None:
                b = b[:prec]
            sep = " " if " " in flags else ""
            s = sep.join(("%02" + verb) % x for x in b)
            return _pad(s, width, flags)
        return bad()
    if a is None:
        return "%!" + verb + "(<nil>)"
    if isinstance(a, dict):
        keys = _sorted_keys(a)
        return "map[" + " ".join("%s:%s" % (_fmt_one(verb, flags, width, prec, k),
                                            _fmt_one(verb, flags, width, prec, a[k])) for k in keys) + "]"
    if verb == "s":
        return _pad(go_fmt_v(a), width, flags)
    return bad()


def _sharp_v(a):
    if a is None:
        return "<nil>"
    if isinstance(a, str):
        return go_quote(a)
    if isinstance(a, (bool, int, float)):
        return go_fmt_v(a)
    if isinstance(a, (list, tuple)):
        return "[]interface {}{" + ", ".join(_sharp_v(x) for x in a) + "}"
    if isinstance(a, dict):
        return type_name(a) + "{" + ", ".join(
            "%s:%s" % (_sharp_v(k), _sharp_v(a[k])) for k in _sorted_keys(a)) + "}"
    return go_fmt_v(a)


def go_sprintf(fmt, args):
    out = []
    i = 0
    n = len(fmt)
    argi = 0
    while i < n:
        c = fmt[i]
        if c != "%":
            j = fmt.find("%", i)
            if j < 0:
                j = n
            out.append(fmt[i:j])
            i = j
            continue
        i += 1
        flags = ""
        while i < n and fmt[i] in "+-# 0":
            flags += fmt[i]
            i += 1
        width = None
        if i < n and fmt[i] == "*":
            i += 1
            if argi < len(args) and isinstance(args[argi], int):
                width = args[argi]
                if width < 0:
                    flags += "-"
                    width = -width
            else:
                out.append("%!(BADWIDTH)")
            argi += 1
        else:
            j = i
            while i < n and fmt[i].isdigit():
                i += 1
            if i > j:
                width = int(fmt[j:i])
        prec = None
        if i < n and fmt[i] == ".":
            i += 1
            if i < n and fmt[i] == "*":
                i += 1
                if argi < len(args) and isinstance(args[argi], int):
                    prec = max(args[argi], 0)
                else:
                    out.append("%!(BADPREC)")
                argi += 1
            else:
                j = i
                while i < n and fmt[i].isdigit():
                    i += 1
                prec = int(fmt[j:i]) if i > j else 0
        if i >= n:
            out.append("%!(NOVERB)")
            break
        verb = fmt[i]
        i += 1
        if verb == "%":
            out.append("%")
            continue
        if argi >= len(args):
            out.append("%!" + verb + "(MISSING)")
            continue
        a = args[argi]
        argi += 1
        out.append(_fmt_one(verb, flags, width, prec, a))
    if argi < len(args):
        out.append("%!(EXTRA " + ", ".join(
            (type_name(a) + "=" + go_fmt_v(a)) if a is not None else "<nil>"
            for a in args[argi:]) + ")")
    return "".join(out)


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

KEYWORDS = {"if", "else", "end", "range", "with", "define", "template",
            "block", "break", "continue"}


class Tok(object):
    __slots__ = ("kind", "val", "space")

    def __init__(self, kind, val, space):
        self.kind = kind
        self.val = val
        self.space = space

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


NUM_RE = re.compile(
    r"[+-]?(?:0[xX][0-9a-fA-F_]+(?:\.[0-9a-fA-F_]*)?(?:[pP][+-]?[0-9_]+)?"
    r"|0[bB][01_]+|0[oO][0-7_]+"
    r"|(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9][0-9_]*)(?:[eE][+-]?[0-9_]+)?)")

WS = " \t\r\n"


def _is_id_start(c):
    return c == "_" or c.isalpha()


def _is_id_char(c):
    return c == "_" or c.isalnum()


def _conv_num(s):
    t = s.replace("_", "")
    sign = 1
    if t[0] in "+-":
        sign = -1 if t[0] == "-" else 1
        t = t[1:]
    low = t.lower()
    try:
        if low.startswith("0x"):
            if "." in low or "p" in low:
                return sign * float.fromhex(t)
            return sign * int(t[2:], 16)
        if low.startswith("0b"):
            return sign * int(t[2:], 2)
        if low.startswith("0o"):
            return sign * int(t[2:], 8)
        if "." in t or "e" in low:
            return sign * float(t)
        if len(t) > 1 and t[0] == "0":
            return sign * int(t, 8)
        return sign * int(t)
    except ValueError:
        raise TemplateError("bad number syntax: %q" % s if False else "bad number syntax: " + s)


_ESC = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f",
        "v": "\v", "\\": "\\", '"': '"', "'": "'"}


def _lex_quoted(src, p, n, q):
    """p points at the opening quote. Returns (value, new_pos)."""
    out = []
    i = p + 1
    while True:
        if i >= n:
            raise TemplateError("unterminated quoted string")
        c = src[i]
        if c == q:
            return "".join(out), i + 1
        if c == "\\":
            i += 1
            if i >= n:
                raise TemplateError("unterminated quoted string")
            e = src[i]
            if e in _ESC:
                if (e == "'" and q == '"') or (e == '"' and q == "'"):
                    raise TemplateError("invalid syntax: unknown escape sequence")
                out.append(_ESC[e])
                i += 1
            elif e == "x":
                h = src[i + 1:i + 3]
                if len(h) != 2 or not all(ch in "0123456789abcdefABCDEF" for ch in h):
                    raise TemplateError("invalid syntax")
                out.append(chr(int(h, 16)))
                i += 3
            elif e in "uU":
                ln = 4 if e == "u" else 8
                h = src[i + 1:i + 1 + ln]
                if len(h) != ln or not all(ch in "0123456789abcdefABCDEF" for ch in h):
                    raise TemplateError("invalid syntax")
                out.append(chr(int(h, 16)))
                i += 1 + ln
            elif e in "01234567":
                h = src[i:i + 3]
                if len(h) != 3 or not all(ch in "01234567" for ch in h):
                    raise TemplateError("invalid syntax")
                out.append(chr(int(h, 8)))
                i += 3
            else:
                raise TemplateError("invalid syntax: unknown escape sequence")
            continue
        if c == "\n":
            raise TemplateError("unterminated quoted string")
        out.append(c)
        i += 1


def _lex_action(src, p, n):
    toks = []
    space = False
    while True:
        if p >= n:
            raise TemplateError("unclosed action")
        c = src[p]
        if c in WS:
            while p < n and src[p] in WS:
                p += 1
            space = True
            if src.startswith("-}}", p):
                return toks, p + 3, True
            continue
        if src.startswith("}}", p):
            return toks, p + 2, False
        sp = space
        space = False
        if c == '"':
            val, p = _lex_quoted(src, p, n, '"')
            toks.append(Tok("str", val, sp))
        elif c == "`":
            e = src.find("`", p + 1)
            if e < 0:
                raise TemplateError("unterminated raw quoted string")
            toks.append(Tok("str", src[p + 1:e], sp))
            p = e + 1
        elif c == "'":
            val, p = _lex_quoted(src, p, n, "'")
            if len(val) != 1:
                raise TemplateError("malformed character constant")
            toks.append(Tok("num", ord(val), sp))
        elif c == "$":
            j = p + 1
            while j < n and _is_id_char(src[j]):
                j += 1
            toks.append(Tok("var", src[p:j], sp))
            p = j
        elif c == "." and not (p + 1 < n and src[p + 1].isdigit()):
            if p + 1 < n and _is_id_start(src[p + 1]):
                j = p + 1
                while j < n and _is_id_char(src[j]):
                    j += 1
                toks.append(Tok("field", src[p + 1:j], sp))
                p = j
            else:
                toks.append(Tok("dot", ".", sp))
                p += 1
        elif c.isdigit() or c == "." or (c in "+-" and p + 1 < n and (src[p + 1].isdigit() or src[p + 1] == ".")):
            m = NUM_RE.match(src, p)
            if not m or m.end() == p:
                raise TemplateError("bad number syntax")
            j = m.end()
            if j < n and (_is_id_char(src[j]) or src[j] == "."):
                raise TemplateError("bad number syntax: " + src[p:j + 1])
            toks.append(Tok("num", _conv_num(m.group(0)), sp))
            p = j
        elif _is_id_start(c):
            j = p
            while j < n and _is_id_char(src[j]):
                j += 1
            word = src[p:j]
            if word in KEYWORDS:
                toks.append(Tok("kw", word, sp))
            elif word in ("true", "false"):
                toks.append(Tok("bool", word == "true", sp))
            elif word == "nil":
                toks.append(Tok("nil", None, sp))
            else:
                toks.append(Tok("ident", word, sp))
            p = j
        elif c == "|":
            toks.append(Tok("pipe", c, sp))
            p += 1
        elif c == "(":
            toks.append(Tok("lparen", c, sp))
            p += 1
        elif c == ")":
            toks.append(Tok("rparen", c, sp))
            p += 1
        elif c == ",":
            toks.append(Tok("comma", c, sp))
            p += 1
        elif c == ":" and src.startswith(":=", p):
            toks.append(Tok("decl", ":=", sp))
            p += 2
        elif c == "=":
            toks.append(Tok("assign", "=", sp))
            p += 1
        else:
            raise TemplateError("unexpected %s in command" % go_quote(c))


def lex(src):
    items = []
    i = 0
    n = len(src)
    trim_next = False
    while True:
        j = src.find("{{", i)
        text = src[i:] if j < 0 else src[i:j]
        if trim_next:
            text = text.lstrip(WS)
            trim_next = False
        if j < 0:
            items.append(("text", text))
            break
        k = j + 2
        if k + 1 < n and src[k] == "-" and src[k + 1] in WS:
            text = text.rstrip(WS)
            k += 2
            while k < n and src[k] in WS:
                k += 1
        items.append(("text", text))
        if src.startswith("/*", k):
            e = src.find("*/", k + 2)
            if e < 0:
                raise TemplateError("unclosed comment")
            a = e + 2
            if src.startswith("}}", a):
                i = a + 2
            elif src.startswith(" -}}", a):
                i = a + 4
                trim_next = True
            else:
                raise TemplateError("comment ends before closing delimiter")
            continue
        toks, i, trim_next = _lex_action(src, k, n)
        items.append(("action", toks))
    return items


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node(object):
    pass


class TextNode(Node):
    def __init__(self, text):
        self.text = text


class ActionNode(Node):
    def __init__(self, pipe):
        self.pipe = pipe


class ControlNode(Node):
    def __init__(self, kind, pipe, body, else_body):
        self.kind = kind
        self.pipe = pipe
        self.body = body
        self.else_body = else_body


class TemplateNode(Node):
    def __init__(self, name, pipe):
        self.name = name
        self.pipe = pipe


class BreakNode(Node):
    pass


class ContinueNode(Node):
    pass


class PipeNode(Node):
    def __init__(self, decl, is_assign, cmds):
        self.decl = decl
        self.is_assign = is_assign
        self.cmds = cmds


class CmdNode(Node):
    def __init__(self, args):
        self.args = args


class FieldNode(Node):
    def __init__(self, names):
        self.names = names


class VarNode(Node):
    def __init__(self, name, fields):
        self.name = name
        self.fields = fields


class ChainNode(Node):
    def __init__(self, node, fields):
        self.node = node
        self.fields = fields


class DotNode(Node):
    pass


class IdentNode(Node):
    def __init__(self, name):
        self.name = name


class LiteralNode(Node):
    def __init__(self, value):
        self.value = value


class NilNode(Node):
    pass


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser(object):
    def __init__(self, items, funcs):
        self.items = items
        self.pos = 0
        self.funcs = funcs
        self.vars = ["$"]
        self.defs = {}
        self.loop_depth = 0

    def parse(self):
        nodes, _ = self.parse_list(top=True)
        return nodes

    def parse_list(self, top=False):
        nodes = []
        while self.pos < len(self.items):
            kind, val = self.items[self.pos]
            self.pos += 1
            if kind == "text":
                if val:
                    nodes.append(TextNode(val))
                continue
            toks = val
            if not toks:
                raise TemplateError("missing value for command")
            t0 = toks[0]
            if t0.kind == "kw":
                kw = t0.val
                if kw in ("end", "else"):
                    if top:
                        raise TemplateError("unexpected {{%s}}" % kw)
                    if kw == "end" and len(toks) > 1:
                        raise TemplateError("unexpected token in end")
                    return nodes, (kw, toks)
                if kw in ("if", "with", "range"):
                    nodes.append(self.parse_control(toks))
                elif kw == "define":
                    if not top:
                        raise TemplateError("unexpected {{define}}")
                    if len(toks) != 2 or toks[1].kind != "str":
                        raise TemplateError("bad define syntax")
                    saved = self.vars
                    self.vars = ["$"]
                    body, end = self.parse_list()
                    self.vars = saved
                    if end[0] != "end":
                        raise TemplateError("unexpected {{else}} in define")
                    self.defs[toks[1].val] = body
                elif kw in ("template", "block"):
                    if len(toks) < 2 or toks[1].kind != "str":
                        raise TemplateError("bad name in template clause")
                    name = toks[1].val
                    pipe = None
                    if len(toks) > 2:
                        pipe = self.parse_pipeline(toks[2:], "template")
                    elif kw == "block":
                        raise TemplateError("missing pipeline in block clause")
                    if kw == "block":
                        saved = self.vars
                        self.vars = ["$"]
                        body, end = self.parse_list()
                        self.vars = saved
                        if end[0] != "end":
                            raise TemplateError("unexpected {{else}} in block")
                        self.defs[name] = body
                    nodes.append(TemplateNode(name, pipe))
                elif kw in ("break", "continue"):
                    if self.loop_depth <= 0:
                        raise TemplateError("{{%s}} outside {{range}}" % kw)
                    if len(toks) != 1:
                        raise TemplateError("unexpected token in {{%s}}" % kw)
                    nodes.append(BreakNode() if kw == "break" else ContinueNode())
                continue
            nodes.append(ActionNode(self.parse_pipeline(toks, "command")))
        if not top:
            raise TemplateError("unexpected EOF")
        return nodes, None

    def parse_control(self, toks):
        kw = toks[0].val
        mark = len(self.vars)
        pipe = self.parse_pipeline(toks[1:], kw)
        if kw == "range":
            self.loop_depth += 1
        body, end = self.parse_list()
        if kw == "range":
            self.loop_depth -= 1
        else_body = None
        endkw, etoks = end
        if endkw == "else":
            if len(etoks) > 1:
                nxt = etoks[1]
                if nxt.kind == "kw" and nxt.val in ("if", "with"):
                    else_body = [self.parse_control(etoks[1:])]
                else:
                    raise TemplateError("unexpected token in else")
            else:
                else_body, end2 = self.parse_list()
                if end2[0] != "end":
                    raise TemplateError("expected end; found else")
        del self.vars[mark:]
        return ControlNode(kw, pipe, body, else_body)

    def parse_pipeline(self, toks, ctx):
        i = 0
        decl = []
        is_assign = False
        if toks and toks[0].kind == "var":
            if len(toks) > 1 and toks[1].kind in ("decl", "assign"):
                decl = [toks[0].val]
                is_assign = toks[1].kind == "assign"
                i = 2
            elif (len(toks) > 3 and toks[1].kind == "comma" and toks[2].kind == "var"
                  and toks[3].kind in ("decl", "assign")):
                if ctx != "range":
                    raise TemplateError("too many declarations in %s" % ctx)
                decl = [toks[0].val, toks[2].val]
                is_assign = toks[3].kind == "assign"
                i = 4
        if is_assign:
            for d in decl:
                if d not in self.vars:
                    raise TemplateError("undefined variable %s" % go_quote(d))
        if i >= len(toks):
            raise TemplateError("missing value for %s" % ctx)
        cmds, i = self.parse_cmds(toks, i, False)
        if not is_assign:
            self.vars.extend(decl)
        return PipeNode(decl, is_assign, cmds)

    def parse_cmds(self, toks, i, in_paren):
        cmds = []
        while True:
            args = []
            while i < len(toks) and toks[i].kind not in ("pipe", "rparen"):
                node, i = self.parse_operand(toks, i)
                args.append(node)
            if not args:
                raise TemplateError("missing value for command")
            if isinstance(args[0], NilNode):
                raise TemplateError("nil is not a command")
            cmds.append(CmdNode(args))
            if i >= len(toks):
                if in_paren:
                    raise TemplateError("unclosed left paren")
                return cmds, i
            t = toks[i]
            if t.kind == "rparen":
                if not in_paren:
                    raise TemplateError("unexpected right paren")
                return cmds, i + 1
            i += 1
            if i >= len(toks) or toks[i].kind in ("pipe", "rparen"):
                raise TemplateError("missing command after pipe")

    def _chain(self, toks, i):
        fields = []
        while i < len(toks) and toks[i].kind == "field" and not toks[i].space:
            fields.append(toks[i].val)
            i += 1
        return fields, i

    def parse_operand(self, toks, i):
        t = toks[i]
        i += 1
        k = t.kind
        if k == "field":
            more, i = self._chain(toks, i)
            return FieldNode([t.val] + more), i
        if k == "var":
            if t.val not in self.vars:
                raise TemplateError("undefined variable %s" % go_quote(t.val))
            fields, i = self._chain(toks, i)
            return VarNode(t.val, fields), i
        if k == "dot":
            node = DotNode()
        elif k == "ident":
            if t.val not in self.funcs:
                raise TemplateError("function %s not defined" % go_quote(t.val))
            node = IdentNode(t.val)
        elif k == "lparen":
            cmds, i = self.parse_cmds(toks, i, True)
            node = PipeNode([], False, cmds)
        elif k in ("str", "num", "bool"):
            node = LiteralNode(t.val)
        elif k == "nil":
            node = NilNode()
        elif k == "kw":
            raise TemplateError("unexpected keyword %s in operand" % t.val)
        else:
            raise TemplateError("unexpected %s in operand" % go_quote(str(t.val)))
        fields, i = self._chain(toks, i)
        if fields:
            if k in ("str", "num", "bool", "nil", "dot", "ident"):
                raise TemplateError("unexpected . after term")
            node = ChainNode(node, fields)
        return node, i


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class _NoFinal(object):
    pass


NOFINAL = _NoFinal()


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def is_true(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) > 0
    return True


class Executor(object):
    def __init__(self, defs, funcs, data):
        self.defs = defs
        self.funcs = funcs
        self.vars = [["$", data]]
        self.out = []

    def walk_list(self, dot, nodes):
        for node in nodes:
            self.walk(dot, node)

    def walk(self, dot, node):
        t = type(node)
        if t is TextNode:
            self.out.append(node.text)
        elif t is ActionNode:
            val = self.eval_pipe(dot, node.pipe)
            if not node.pipe.decl:
                self.out.append("<no value>" if val is None else go_fmt_v(val))
        elif t is ControlNode:
            if node.kind == "range":
                self.walk_range(dot, node)
                return
            mark = len(self.vars)
            val = self.eval_pipe(dot, node.pipe)
            if is_true(val):
                self.walk_list(val if node.kind == "with" else dot, node.body)
            elif node.else_body is not None:
                self.walk_list(dot, node.else_body)
            del self.vars[mark:]
        elif t is TemplateNode:
            body = self.defs.get(node.name)
            if body is None:
                raise TemplateError("no such template %s" % go_quote(node.name))
            if callable(body):
                body = body()
            newdot = self.eval_pipe(dot, node.pipe) if node.pipe is not None else None
            saved = self.vars
            self.vars = [["$", newdot]]
            try:
                self.walk_list(newdot, body)
            finally:
                self.vars = saved
        elif t is BreakNode:
            raise _Break()
        elif t is ContinueNode:
            raise _Continue()

    def walk_range(self, dot, node):
        mark = len(self.vars)
        pipe = node.pipe
        val = self.eval_cmds(dot, pipe.cmds)
        if val is None:
            items = []
        elif isinstance(val, (list, tuple)):
            items = list(enumerate(val))
        elif isinstance(val, dict):
            items = [(k, val[k]) for k in _sorted_keys(val)]
        elif isinstance(val, int) and not isinstance(val, bool):
            if len(pipe.decl) > 1:
                raise TemplateError("can't use %d to iterate over more than one variable" % val)
            items = [(i, i) for i in range(val)]
        else:
            raise TemplateError("range can't iterate over %s" % go_fmt_v(val))
        if not items:
            if node.else_body is not None:
                self.walk_list(dot, node.else_body)
            del self.vars[mark:]
            return
        for k, v in items:
            if len(pipe.decl) == 1:
                self._bind(pipe, 0, v)
            elif len(pipe.decl) == 2:
                self._bind(pipe, 0, k)
                self._bind(pipe, 1, v)
            try:
                self.walk_list(v, node.body)
            except _Break:
                del self.vars[mark:]
                break
            except _Continue:
                pass
            del self.vars[mark:]
        del self.vars[mark:]

    def _bind(self, pipe, idx, val):
        name = pipe.decl[idx]
        if pipe.is_assign:
            self.set_var(name, val)
        else:
            self.vars.append([name, val])

    def set_var(self, name, val):
        for ent in reversed(self.vars):
            if ent[0] == name:
                ent[1] = val
                return
        raise TemplateError("undefined variable: %s" % name)

    def get_var(self, name):
        for ent in reversed(self.vars):
            if ent[0] == name:
                return ent[1]
        raise TemplateError("undefined variable: %s" % name)

    def eval_cmds(self, dot, cmds):
        val = NOFINAL
        for cmd in cmds:
            val = self.eval_cmd(dot, cmd, val)
        return val

    def eval_pipe(self, dot, pipe):
        val = self.eval_cmds(dot, pipe.cmds)
        for name in pipe.decl:
            if pipe.is_assign:
                self.set_var(name, val)
            else:
                self.vars.append([name, val])
        return val

    @staticmethod
    def _not_func(rest, final):
        if rest or final is not NOFINAL:
            raise TemplateError("can't give argument to non-function")

    def eval_cmd(self, dot, cmd, final):
        first = cmd.args[0]
        rest = cmd.args[1:]
        t = type(first)
        if t is FieldNode:
            return self.eval_fields(dot, dot, first.names, rest, final)
        if t is ChainNode:
            recv = self.eval_arg(dot, first.node)
            return self.eval_fields(dot, recv, first.fields, rest, final)
        if t is VarNode:
            recv = self.get_var(first.name)
            if first.fields:
                return self.eval_fields(dot, recv, first.fields, rest, final)
            self._not_func(rest, final)
            return recv
        if t is IdentNode:
            return self.eval_func(dot, first.name, rest, final)
        if t is PipeNode:
            self._not_func(rest, final)
            return self.eval_cmds(dot, first.cmds)
        if t is DotNode:
            self._not_func(rest, final)
            return dot
        if t is LiteralNode:
            self._not_func(rest, final)
            return first.value
        if t is NilNode:
            raise TemplateError("nil is not a command")
        raise TemplateError("can't evaluate command")

    def eval_arg(self, dot, node):
        t = type(node)
        if t is DotNode:
            return dot
        if t is LiteralNode:
            return node.value
        if t is NilNode:
            return None
        if t is FieldNode:
            return self.eval_fields(dot, dot, node.names, [], NOFINAL)
        if t is VarNode:
            recv = self.get_var(node.name)
            if node.fields:
                return self.eval_fields(dot, recv, node.fields, [], NOFINAL)
            return recv
        if t is ChainNode:
            recv = self.eval_arg(dot, node.node)
            return self.eval_fields(dot, recv, node.fields, [], NOFINAL)
        if t is PipeNode:
            return self.eval_cmds(dot, node.cmds)
        if t is IdentNode:
            return self.eval_func(dot, node.name, [], NOFINAL)
        raise TemplateError("can't handle argument")

    def eval_fields(self, dot, recv, names, args, final):
        last = len(names) - 1
        for idx, name in enumerate(names):
            if idx == last:
                recv = self.eval_field(dot, recv, name, args, final)
            else:
                recv = self.eval_field(dot, recv, name, [], NOFINAL)
        return recv

    def eval_field(self, dot, recv, name, args, final):
        has_args = bool(args) or final is not NOFINAL
        if recv is None:
            raise TemplateError("nil pointer evaluating interface {}.%s" % name)
        methods = recv.go_methods() if hasattr(recv, "go_methods") else None
        if methods and name in methods:
            fn, nparams = methods[name]
            argv = [self.eval_arg(dot, a) for a in args]
            if final is not NOFINAL:
                argv.append(final)
            if nparams is not None and len(argv) != nparams:
                raise TemplateError("wrong number of args for %s: want %d got %d"
                                    % (name, nparams, len(argv)))
            try:
                return fn(*argv)
            except TemplateError:
                raise
            except Exception as e:
                raise TemplateError("error calling %s: %s" % (name, e))
        if isinstance(recv, GoStruct):
            if name in recv.fields:
                if has_args:
                    raise TemplateError("%s has arguments but cannot be invoked as function" % name)
                return recv.fields[name]
            raise TemplateError("can't evaluate field %s in type %s" % (name, recv.typename))
        if isinstance(recv, dict):
            if has_args:
                raise TemplateError("%s is not a method but has arguments" % name)
            if name in recv:
                return recv[name]
            raise TemplateError("map has no entry for key %s" % go_quote(name))
        raise TemplateError("can't evaluate field %s in type %s" % (name, type_name(recv)))

    def eval_func(self, dot, name, args, final):
        if name in ("and", "or"):
            nodes = list(args)
            if not nodes and final is NOFINAL:
                raise TemplateError("wrong number of args for %s: want at least 1 got 0" % name)
            val = None
            seq = [("node", n) for n in nodes]
            if final is not NOFINAL:
                seq.append(("val", final))
            for kind, x in seq:
                val = self.eval_arg(dot, x) if kind == "node" else x
                truth = is_true(val)
                if name == "and" and not truth:
                    return val
                if name == "or" and truth:
                    return val
            return val
        fn = self.funcs.get(name)
        if fn is None:
            raise TemplateError("function %s not defined" % go_quote(name))
        argv = [self.eval_arg(dot, a) for a in args]
        if final is not NOFINAL:
            argv.append(final)
        try:
            return fn(*argv)
        except TemplateError as e:
            raise TemplateError("error calling %s: %s" % (name, e))
        except RecursionError:
            raise TemplateError("exceeded maximum template depth")
        except Exception as e:
            raise TemplateError("error calling %s: %s" % (name, e))


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------

def _need_str(v, fname=""):
    if not isinstance(v, str):
        raise TemplateError("wrong type for value; expected string; got %s" % type_name(v))
    return v


def _need_int(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise TemplateError("wrong type for value; expected int; got %s" % type_name(v))
    if isinstance(v, float):
        if not v.is_integer():
            raise TemplateError("wrong type for value; expected int; got float64")
        return int(v)
    return v


def _basic_kind(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    return None


def fn_eq(a, *bs):
    if not bs:
        raise TemplateError("missing argument for comparison")
    ka = _basic_kind(a)
    for b in bs:
        kb = _basic_kind(b)
        truth = False
        if ka != kb:
            if a is not None and b is not None:
                raise TemplateError("incompatible types for comparison")
        elif ka is not None:
            truth = a == b
        else:
            if a is None or b is None:
                truth = (a is None) == (b is None)
            elif isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
                raise TemplateError("non-comparable type %s" % type_name(a))
            else:
                truth = a == b
        if truth:
            return True
    return False


def fn_ne(a, b):
    return not fn_eq(a, b)


def fn_lt(a, b):
    ka = _basic_kind(a)
    kb = _basic_kind(b)
    if ka is None or kb is None:
        raise TemplateError("invalid type for comparison")
    if ka != kb:
        raise TemplateError("incompatible types for comparison")
    if ka == "bool":
        raise TemplateError("invalid type for comparison")
    return a < b


def fn_le(a, b):
    return fn_lt(a, b) or fn_eq(a, b)


def fn_gt(a, b):
    return not fn_le(a, b)


def fn_ge(a, b):
    return not fn_lt(a, b)


def fn_not(a):
    return not is_true(a)


def _eval_args_str(args):
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    return go_sprint(args)


def fn_html(*args):
    s = _eval_args_str(args)
    out = []
    for ch in s:
        if ch == "&":
            out.append("&amp;")
        elif ch == "'":
            out.append("&#39;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == '"':
            out.append("&#34;")
        elif ch == "\0":
            out.append("�")
        else:
            out.append(ch)
    return "".join(out)


def fn_js(*args):
    s = _eval_args_str(args)
    out = []
    table = {"\\": "\\\\", "'": "\\'", '"': '\\"', "<": "\\u003C",
             ">": "\\u003E", "&": "\\u0026", "=": "\\u003D"}
    for ch in s:
        o = ord(ch)
        if ch in table:
            out.append(table[ch])
        elif o < 0x20:
            out.append("\\u%04X" % o)
        elif o >= 0x80 and not ch.isprintable():
            out.append("\\u%04X" % o)
        else:
            out.append(ch)
    return "".join(out)


def fn_urlquery(*args):
    return quote_plus(_eval_args_str(args), safe="")


def fn_len(v):
    if isinstance(v, str):
        return len(v.encode("utf-8"))
    if isinstance(v, (list, tuple, dict, bytes)):
        return len(v)
    raise TemplateError("len of type %s" % type_name(v))


def fn_index(item, *idx):
    v = item
    for k in idx:
        if v is None:
            raise TemplateError("index of untyped nil")
        if isinstance(v, (list, tuple, str)):
            if isinstance(k, bool) or not isinstance(k, int):
                raise TemplateError("cannot index slice/array with type %s" % type_name(k))
            seq = v.encode("utf-8") if isinstance(v, str) else v
            if k < 0 or k >= len(seq):
                raise TemplateError("index out of range: %d" % k)
            v = seq[k]
        elif isinstance(v, dict):
            if isinstance(v, GoValues):
                v = dict.get(v, k, [])
            else:
                v = v.get(k)
        else:
            raise TemplateError("can't index item of type %s" % type_name(v))
    return v


def fn_slice(item, *idx):
    if len(idx) > 3:
        raise TemplateError("too many slice indexes: %d" % len(idx))
    if not isinstance(item, (list, tuple, str)):
        raise TemplateError("can't slice item of type %s" % type_name(item))
    seq = item.encode("utf-8") if isinstance(item, str) else item
    ix = [_need_int(i) for i in idx]
    lo = ix[0] if ix else 0
    hi = ix[1] if len(ix) > 1 else len(seq)
    if lo < 0 or hi < lo or hi > len(seq):
        raise TemplateError("index out of range")
    r = seq[lo:hi]
    return r.decode("utf-8", "replace") if isinstance(item, str) else list(r)


def fn_call(fn, *args):
    if fn is None or not callable(fn):
        raise TemplateError("non-function of type %s" % type_name(fn))
    return fn(*args)


def fn_printf(fmt, *args):
    return go_sprintf(_need_str(fmt), list(args))


# --- sprig ---------------------------------------------------------------

def strval(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return go_fmt_v(v)


def _strslice(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [strval(x) for x in v if x is not None]
    return [strval(v)]


def _empty(v):
    if v is None:
        return True
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) == 0
    return False


def _go_title(s):
    out = []
    prev = " "
    for ch in s:
        if _is_sep(prev):
            out.append(ch.upper())
        else:
            out.append(ch)
        prev = ch
    return "".join(out)


def _is_sep(c):
    o = ord(c)
    if o <= 0x7F:
        if c.isalnum() or c == "_":
            return False
        return True
    if c.isalpha() or c.isdigit():
        return False
    return c.isspace()


def _parse_int_go(s):
    s = s.strip() if False else s
    # trimZeroDecimal
    if "." in s:
        a, _, b = s.partition(".")
        if b and all(ch == "0" for ch in b):
            s = a
    t = s.replace("_", "")
    sign = 1
    if t[:1] in "+-":
        sign = -1 if t[0] == "-" else 1
        t = t[1:]
    low = t.lower()
    if low.startswith("0x"):
        return sign * int(t[2:], 16)
    if low.startswith("0b"):
        return sign * int(t[2:], 2)
    if low.startswith("0o"):
        return sign * int(t[2:], 8)
    if len(t) > 1 and t[0] == "0":
        return sign * int(t, 8)
    if not t.isdigit():
        raise ValueError(s)
    return sign * int(t)


def to_int64(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return 0
        return int(v)
    if isinstance(v, str):
        try:
            return _parse_int_go(v)
        except (ValueError, IndexError):
            return 0
    return 0


def to_float64(v):
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return 0.0
    return 0.0


def _go_div(a, b):
    if b == 0:
        raise TemplateError("runtime error: integer divide by zero")
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _go_mod(a, b):
    if b == 0:
        raise TemplateError("runtime error: integer divide by zero")
    return a - _go_div(a, b) * b


def _b64dec(s):
    s = _need_str(s)
    clean = s.replace("\r", "").replace("\n", "")
    alphabet = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")
    for i, ch in enumerate(clean):
        if ch not in alphabet:
            if ch == "=":
                break
            return "illegal base64 data at input byte %d" % i
    try:
        return base64.b64decode(clean, validate=True).decode("utf-8", "replace")
    except Exception:
        idx = len(clean.rstrip("="))
        return "illegal base64 data at input byte %d" % idx


def _repeat(count, s):
    count = _need_int(count)
    s = _need_str(s)
    if count < 0:
        raise TemplateError("strings: negative Repeat count")
    return s * count


def _split(sep, orig):
    sep = _need_str(sep)
    orig = _need_str(orig)
    parts = list(orig) if sep == "" else orig.split(sep)
    return {"_%d" % i: p for i, p in enumerate(parts)}


def _split_list(sep, orig):
    sep = _need_str(sep)
    orig = _need_str(orig)
    return list(orig) if sep == "" else orig.split(sep)


def _join(sep, v):
    return _need_str(sep).join(_strslice(v))


def _default(d, *given):
    if not given or _empty(given[0]):
        return d
    return given[0]


def _coalesce(*v):
    for x in v:
        if not _empty(x):
            return x
    return None


def _ternary(vt, vf, cond):
    if not isinstance(cond, bool):
        raise TemplateError("wrong type for value; expected bool; got %s" % type_name(cond))
    return vt if cond else vf


def _max(a, *rest):
    m = to_int64(a)
    for x in rest:
        m = max(m, to_int64(x))
    return m


def _min(a, *rest):
    m = to_int64(a)
    for x in rest:
        m = min(m, to_int64(x))
    return m


def _mul(a, *rest):
    v = to_int64(a)
    for x in rest:
        v *= to_int64(x)
    return v


def _quote(*args):
    return " ".join(go_quote(strval(a)) for a in args if a is not None)


def _squote(*args):
    return " ".join("'" + strval(a) + "'" for a in args if a is not None)


def _dict(*args):
    d = {}
    for i in range(0, len(args), 2):
        k = strval(args[i])
        d[k] = args[i + 1] if i + 1 < len(args) else ""
    return d


def _to_go_json(v):
    if isinstance(v, GoStruct):
        return {k: _to_go_json(x) for k, x in v.fields.items()}
    if isinstance(v, dict):
        return {strval(k): _to_go_json(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_to_go_json(x) for x in v]
    return v


def _to_json(v):
    try:
        return json.dumps(_to_go_json(v), separators=(",", ":"), ensure_ascii=False)
    except Exception:
        return ""


def _atoi(s):
    try:
        return int(_need_str(s).strip())
    except ValueError:
        return 0


def _substr(start, end, s):
    start = to_int64(start)
    end = to_int64(end)
    s = _need_str(s)
    if start < 0:
        return s[:end]
    if end < 0 or end > len(s):
        return s[start:]
    return s[start:end]


def _trunc(c, s):
    c = to_int64(c)
    s = _need_str(s)
    if c < 0 and len(s) + c > 0:
        return s[len(s) + c:]
    if c >= 0 and len(s) > c:
        return s[:c]
    return s


def build_funcs():
    S = _need_str
    f = {
        # builtins
        "and": None, "or": None,  # handled specially
        "not": fn_not,
        "eq": fn_eq, "ne": fn_ne, "lt": fn_lt, "le": fn_le, "gt": fn_gt, "ge": fn_ge,
        "print": lambda *a: go_sprint(a),
        "println": lambda *a: go_sprintln(a),
        "printf": fn_printf,
        "html": fn_html, "js": fn_js, "urlquery": fn_urlquery,
        "len": fn_len, "index": fn_index, "slice": fn_slice, "call": fn_call,
        # sprig strings
        "contains": lambda sub, s: S(s) .find(S(sub)) >= 0,
        "hasPrefix": lambda p, s: S(s).startswith(S(p)),
        "hasSuffix": lambda p, s: S(s).endswith(S(p)),
        "replace": lambda old, new, src: S(src).replace(S(old), S(new)) if S(old) != "" else _replace_empty(S(src), S(new)),
        "trim": lambda s: S(s).strip(" \t\n\r\v\f\u0085 "),
        "trimPrefix": lambda p, s: S(s)[len(S(p)):] if S(s).startswith(S(p)) else s,
        "trimSuffix": lambda p, s: S(s)[:len(S(s)) - len(S(p))] if S(p) and S(s).endswith(S(p)) else s,
        "trimAll": lambda c, s: S(s).strip(S(c)),
        "upper": lambda s: S(s).upper(),
        "lower": lambda s: S(s).lower(),
        "title": lambda s: _go_title(S(s)),
        "split": _split,
        "splitList": _split_list,
        "join": _join,
        "repeat": _repeat,
        "nospace": lambda s: "".join(ch for ch in S(s) if not ch.isspace()),
        "toString": strval,
        "quote": _quote,
        "squote": _squote,
        "substr": _substr,
        "trunc": _trunc,
        # defaults
        "default": _default,
        "empty": _empty,
        "coalesce": _coalesce,
        "ternary": _ternary,
        # encoding
        "b64enc": lambda s: base64.b64encode(S(s).encode("utf-8")).decode("ascii"),
        "b64dec": _b64dec,
        "toJson": _to_json,
        # env
        "env": lambda k: os.environ.get(S(k), ""),
        # math
        "add": lambda *a: sum(to_int64(x) for x in a),
        "add1": lambda a: to_int64(a) + 1,
        "sub": lambda a, b: to_int64(a) - to_int64(b),
        "mul": _mul,
        "div": lambda a, b: _go_div(to_int64(a), to_int64(b)),
        "mod": lambda a, b: _go_mod(to_int64(a), to_int64(b)),
        "max": _max,
        "min": _min,
        "atoi": _atoi,
        "int": to_int64,
        "int64": to_int64,
        "float64": to_float64,
        # collections
        "list": lambda *a: list(a),
        "dict": _dict,
        # uuid
        "uuidv4": lambda: str(uuid.uuid4()),
    }
    return f


def _replace_empty(src, new):
    # Go strings.Replace with empty old inserts new around every rune
    return new + new.join(src) + new if src else new


FUNCS = build_funcs()

_parse_cache = {}


def preprocess(src):
    return src.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")


def parse(src):
    cached = _parse_cache.get(src)
    if cached is not None:
        if isinstance(cached, TemplateError):
            raise cached
        return cached
    try:
        p = Parser(lex(src), FUNCS)
        root = p.parse()
        res = (root, p.defs)
    except TemplateError as e:
        if len(_parse_cache) < 10000:
            _parse_cache[src] = e
        raise
    except RecursionError:
        raise TemplateError("template too deeply nested")
    if len(_parse_cache) < 10000:
        _parse_cache[src] = res
    return res


def render(src, data, named=None):
    """Render template source `src` with `data`.

    `named` maps template names to template source strings available via
    {{template "name" .}}.
    """
    src = preprocess(src)
    root, defs = parse(src)
    alldefs = {}
    if named:
        for name, tsrc in named.items():
            alldefs[name] = _lazy_def(tsrc)
    alldefs.update(defs)
    ex = Executor(alldefs, FUNCS, data)
    try:
        ex.walk_list(data, root)
    except RecursionError:
        raise TemplateError("exceeded maximum template depth")
    return "".join(ex.out)


def _lazy_def(tsrc):
    def load():
        root, _ = parse(preprocess(tsrc))
        return root
    return load
