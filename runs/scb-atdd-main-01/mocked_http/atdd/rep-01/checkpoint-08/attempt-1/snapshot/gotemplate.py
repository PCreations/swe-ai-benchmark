"""A Python implementation of a subset of Go's text/template language,
with the Go built-in functions and a selection of Sprig functions."""

import base64
import os
import re
import urllib.parse
import uuid


class TemplateError(Exception):
    pass


class _Missing:
    def __repr__(self):
        return "<missing>"


MISSING = _Missing()


# ---------------------------------------------------------------------------
# Go value helpers
# ---------------------------------------------------------------------------

def go_type(v):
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
    if isinstance(v, Header):
        return "http.Header"
    if isinstance(v, dict):
        return "map[string]interface {}"
    if isinstance(v, (list, tuple)):
        return "[]interface {}"
    return type(v).__name__


def fmt_float(f):
    if f != f:
        return "NaN"
    if f in (float("inf"), float("-inf")):
        return "+Inf" if f > 0 else "-Inf"
    if f == int(f) and abs(f) < 1e21:
        return str(int(f))
    r = repr(f)
    if "e" in r:
        mant, exp = r.split("e")
        sign = exp[0] if exp[0] in "+-" else "+"
        digits = exp.lstrip("+-").rjust(2, "0")
        r = mant + "e" + sign + digits
    return r


def fmt_v(v, nil="<nil>"):
    """Go's fmt %v formatting."""
    if v is None:
        return nil
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return fmt_float(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return "[" + " ".join(str(b) for b in v) + "]"
    if isinstance(v, dict):
        items = sorted(v.items(), key=lambda kv: str(kv[0]))
        return "map[" + " ".join(fmt_v(k) + ":" + fmt_v(x) for k, x in items) + "]"
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(fmt_v(x) for x in v) + "]"
    return str(v)


def truth(v):
    if v is None or v is MISSING:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) > 0
    return True


def go_sprint(args):
    out = []
    for i, a in enumerate(args):
        if i > 0 and not isinstance(a, str) and not isinstance(args[i - 1], str):
            out.append(" ")
        out.append(fmt_v(a))
    return "".join(out)


def go_sprintln(args):
    return " ".join(fmt_v(a) for a in args) + "\n"


def go_quote(s):
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\a":
            out.append("\\a")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif ch == "\v":
            out.append("\\v")
        elif o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        elif not ch.isprintable() and ch != " ":
            out.append("\\u%04x" % o if o < 0x10000 else "\\U%08x" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


_FMT_RE = re.compile(r"%([-+# 0]*)(\d+|\*)?(?:\.(\d+|\*)?)?([a-zA-Z%])")


def _bad_verb(verb, a):
    if a is None:
        return "%!" + verb + "(<nil>)"
    return "%!" + verb + "(" + go_type(a) + "=" + fmt_v(a) + ")"


def _pad(s, flags, width, numeric=False):
    if width is None or len(s) >= width:
        return s
    if "-" in flags:
        return s.ljust(width)
    if "0" in flags and numeric:
        sign = ""
        if s and s[0] in "+- ":
            sign, s = s[0], s[1:]
        return sign + s.rjust(width - len(sign), "0")
    return s.rjust(width)


def go_sprintf(fmt, args):
    out = []
    pos = 0
    ai = 0
    n = len(fmt)
    while pos < n:
        i = fmt.find("%", pos)
        if i < 0:
            out.append(fmt[pos:])
            break
        out.append(fmt[pos:i])
        m = _FMT_RE.match(fmt, i)
        if not m:
            out.append("%!(NOVERB)")
            pos = i + 1
            continue
        pos = m.end()
        flags, width, prec, verb = m.group(1), m.group(2), m.group(3), m.group(4)
        if verb == "%":
            out.append("%")
            continue
        if width == "*":
            width = args[ai] if ai < len(args) and isinstance(args[ai], int) else None
            ai += 1
        elif width is not None:
            width = int(width)
        has_prec = m.group(0).find(".") >= 0
        if prec == "*":
            prec = args[ai] if ai < len(args) and isinstance(args[ai], int) else None
            ai += 1
        elif prec is not None:
            prec = int(prec)
        elif has_prec:
            prec = 0
        if ai >= len(args):
            out.append("%!" + verb + "(MISSING)")
            continue
        a = args[ai]
        ai += 1
        out.append(_format_one(verb, flags, width, prec, a))
    if ai < len(args):
        extra = ", ".join(go_type(a) + "=" + fmt_v(a) for a in args[ai:])
        out.append("%!(EXTRA " + extra + ")")
    return "".join(out)


def _format_one(verb, flags, width, prec, a):
    isint = isinstance(a, int) and not isinstance(a, bool)
    sign = "+" if "+" in flags else (" " if " " in flags else "")
    if verb == "v":
        s = fmt_v(a)
        return _pad(s, flags, width)
    if verb == "T":
        return _pad(go_type(a), flags, width)
    if verb == "s":
        if isinstance(a, (int, float, bool)) and not isinstance(a, str):
            return _bad_verb(verb, a)
        s = fmt_v(a)
        if prec is not None:
            s = s[:prec]
        return _pad(s, flags, width)
    if verb == "q":
        if isinstance(a, str):
            return _pad(go_quote(a), flags, width)
        if isint:
            return _pad("'" + chr(a) + "'", flags, width)
        return _bad_verb(verb, a)
    if verb == "t":
        if isinstance(a, bool):
            return _pad("true" if a else "false", flags, width)
        return _bad_verb(verb, a)
    if verb in "dboxXc":
        if verb in "xX" and isinstance(a, str):
            s = a.encode("utf-8").hex()
            return _pad(s.upper() if verb == "X" else s, flags, width)
        if verb in "xX" and isinstance(a, float):
            return _bad_verb(verb, a)
        if not isint:
            return _bad_verb(verb, a)
        if verb == "c":
            return _pad(chr(a), flags, width)
        base = {"d": "d", "b": "b", "o": "o", "x": "x", "X": "X"}[verb]
        s = format(abs(a), base)
        if prec is not None:
            s = s.rjust(prec, "0")
        if "#" in flags:
            s = {"b": "0b", "o": "0", "x": "0x", "X": "0X"}.get(verb, "") + s
        s = ("-" if a < 0 else sign) + s
        return _pad(s, flags, width, numeric=prec is None)
    if verb in "eEfFgG":
        if not isinstance(a, float):
            return _bad_verb(verb, a)
        if verb in "gG" and prec is None:
            s = fmt_float(a) if verb == "g" else fmt_float(a).upper()
            if a >= 0 and sign:
                s = sign + s
        else:
            p = 6 if prec is None else prec
            s = format(a, sign + "." + str(p) + verb)
        return _pad(s, flags, width, numeric=True)
    return "%!" + verb + "(" + go_type(a) + "=" + fmt_v(a) + ")"


# ---------------------------------------------------------------------------
# Data types exposed to templates
# ---------------------------------------------------------------------------

def canonical_header_key(k):
    if not k or any(c in k for c in " \t\r\n:"):
        return k
    return "-".join(p[:1].upper() + p[1:].lower() for p in k.split("-"))


class Header(dict):
    """http.Header: canonical key -> list of values, with Get/Values methods."""

    go_methods = ("Get", "Values")

    def add(self, k, v):
        self.setdefault(canonical_header_key(k), []).append(v)

    def Get(self, key):
        vals = dict.get(self, canonical_header_key(fmt_v(key)))
        return vals[0] if vals else ""

    def Values(self, key):
        return list(dict.get(self, canonical_header_key(fmt_v(key)), []))


class Context:
    """Struct-like template data; unknown fields are errors."""

    def __init__(self, **fields):
        self.fields = fields


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

class Tok:
    __slots__ = ("kind", "val", "space")

    def __init__(self, kind, val, space):
        self.kind = kind
        self.val = val
        self.space = space

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


_WS = " \t\r\n"
_NUM_RE = re.compile(
    r"[+-]?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
    r"(?:\d[\d_]*(?:\.[\d_]*)?|\.\d[\d_]*)(?:[eE][+-]?\d+)?)i?")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b",
            "f": "\f", "v": "\v", "\\": "\\", '"': '"', "'": "'"}


def _unescape(s, quote):
    out = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            raise TemplateError("bad escape")
        c = s[i]
        if c in _ESCAPES:
            if c in "'\"" and c != quote:
                raise TemplateError("unknown escape sequence")
            out.append(_ESCAPES[c])
            i += 1
        elif c == "x":
            out.append(chr(int(s[i + 1:i + 3], 16)))
            i += 3
        elif c == "u":
            out.append(chr(int(s[i + 1:i + 5], 16)))
            i += 5
        elif c == "U":
            out.append(chr(int(s[i + 1:i + 9], 16)))
            i += 9
        elif c in "01234567":
            out.append(chr(int(s[i:i + 3], 8)))
            i += 3
        else:
            raise TemplateError("unknown escape sequence: \\" + c)
    return "".join(out)


def _parse_number(s):
    t = s.replace("_", "")
    if t.endswith("i"):
        raise TemplateError("complex numbers not supported")
    neg = False
    body = t
    if body[:1] in "+-":
        neg = body[0] == "-"
        body = body[1:]
    low = body.lower()
    try:
        if low.startswith("0x"):
            v = int(body[2:], 16)
        elif low.startswith("0b"):
            v = int(body[2:], 2)
        elif low.startswith("0o"):
            v = int(body[2:], 8)
        elif re.fullmatch(r"0[0-7]+", body):
            v = int(body, 8)
        elif re.fullmatch(r"\d+", body):
            v = int(body)
        else:
            v = float(body)
    except ValueError:
        raise TemplateError("bad number syntax: " + s)
    return -v if neg else v


def _lex_action(src, j):
    """Lex tokens of an action starting at j. Returns (tokens, end_pos, trim_right)."""
    toks = []
    n = len(src)
    while True:
        k = j
        while j < n and src[j] in _WS:
            j += 1
        space = j > k
        if j >= n:
            raise TemplateError("unclosed action")
        if src.startswith("}}", j):
            return toks, j + 2, False
        if space and src.startswith("-}}", j):
            return toks, j + 3, True
        c = src[j]
        if c == '"':
            e = j + 1
            while e < n and src[e] != '"':
                if src[e] == "\\":
                    e += 1
                e += 1
            if e >= n:
                raise TemplateError("unterminated quoted string")
            toks.append(Tok("string", _unescape(src[j + 1:e], '"'), space))
            j = e + 1
        elif c == "`":
            e = src.find("`", j + 1)
            if e < 0:
                raise TemplateError("unterminated raw quoted string")
            toks.append(Tok("string", src[j + 1:e], space))
            j = e + 1
        elif c == "'":
            e = j + 1
            while e < n and src[e] != "'":
                if src[e] == "\\":
                    e += 1
                e += 1
            if e >= n:
                raise TemplateError("unterminated character constant")
            s = _unescape(src[j + 1:e], "'")
            if len(s) != 1:
                raise TemplateError("malformed character constant")
            toks.append(Tok("number", ord(s), space))
            j = e + 1
        elif c.isdigit() or (c in "+-" and j + 1 < n and (src[j + 1].isdigit() or src[j + 1] == ".")) \
                or (c == "." and j + 1 < n and src[j + 1].isdigit()):
            m = _NUM_RE.match(src, j)
            if not m:
                raise TemplateError("bad number syntax")
            toks.append(Tok("number", _parse_number(m.group(0)), space))
            j = m.end()
            if j < n and (src[j].isalnum() or src[j] == "_"):
                raise TemplateError("bad number syntax")
        elif c == ".":
            m = _IDENT_RE.match(src, j + 1)
            if m:
                toks.append(Tok("field", m.group(0), space))
                j = m.end()
            else:
                toks.append(Tok("dot", ".", space))
                j += 1
        elif c == "$":
            m = _IDENT_RE.match(src, j + 1)
            if m:
                toks.append(Tok("var", "$" + m.group(0), space))
                j = m.end()
            else:
                m2 = re.compile(r"[0-9]+").match(src, j + 1)
                if m2:
                    toks.append(Tok("var", "$" + m2.group(0), space))
                    j = m2.end()
                else:
                    toks.append(Tok("var", "$", space))
                    j += 1
        elif c.isalpha() or c == "_":
            m = _IDENT_RE.match(src, j)
            toks.append(Tok("ident", m.group(0), space))
            j = m.end()
        elif src.startswith(":=", j):
            toks.append(Tok("declare", ":=", space))
            j += 2
        elif c in "|(),=":
            toks.append(Tok(c, c, space))
            j += 1
        else:
            raise TemplateError("unexpected character %r in action" % c)


def lex(src):
    """Split template into a list of ('text', str) and ('action', tokens)."""
    items = []
    pos = 0
    n = len(src)
    trim_next = False
    while pos <= n:
        i = src.find("{{", pos)
        text = src[pos:] if i < 0 else src[pos:i]
        if trim_next:
            text = text.lstrip(_WS)
            trim_next = False
        if i < 0:
            if text:
                items.append(("text", text))
            break
        j = i + 2
        if j + 1 < n and src[j] == "-" and src[j + 1] in _WS:
            text = text.rstrip(_WS)
            j += 2
        if text:
            items.append(("text", text))
        # comment
        k = j
        while k < n and src[k] in _WS:
            k += 1
        if src.startswith("/*", k):
            e = src.find("*/", k + 2)
            if e < 0:
                raise TemplateError("unclosed comment")
            e += 2
            m = re.compile(r"[ \t\r\n]*(-?)}}").match(src, e)
            if not m:
                raise TemplateError("comment ends before closing delimiter")
            if m.group(1) == "-":
                if m.end(0) - 3 == e:  # need space before -
                    raise TemplateError("comment ends before closing delimiter")
                trim_next = True
            pos = m.end()
            continue
        toks, pos, trim = _lex_action(src, j)
        trim_next = trim
        items.append(("action", toks))
    return items


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Node:
    pass


class TextNode(Node):
    def __init__(self, text):
        self.text = text


class ActionNode(Node):
    def __init__(self, pipe):
        self.pipe = pipe


class BlockNode(Node):
    def __init__(self, kind, pipe, body, else_body):
        self.kind = kind
        self.pipe = pipe
        self.body = body
        self.else_body = else_body


class BreakNode(Node):
    pass


class TemplateNode(Node):
    def __init__(self, name, pipe):
        self.name = name
        self.pipe = pipe


class ContinueNode(Node):
    pass


class Pipe:
    def __init__(self, decls, assign, cmds):
        self.decls = decls
        self.assign = assign
        self.cmds = cmds


class Cmd:
    def __init__(self, args):
        self.args = args


# operand nodes are tuples:
# ('field', [names]) ; ('var', name, [names]) ; ('chain', node, [names])
# ('dot',) ; ('ident', name) ; ('lit', value) ; ('pipe', Pipe)


class TokStream:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise TemplateError("unexpected end of action")
        self.i += 1
        return t

    def done(self):
        return self.i >= len(self.toks)


def parse_pipeline(ts, in_paren=False, allow_decl=True):
    decls = []
    assign = False
    t = ts.peek()
    if allow_decl and t is not None and t.kind == "var":
        save = ts.i
        names = [ts.next().val]
        nt = ts.peek()
        if nt is not None and nt.kind == ",":
            ts.next()
            v2 = ts.peek()
            if v2 is not None and v2.kind == "var":
                names.append(ts.next().val)
                nt = ts.peek()
            else:
                raise TemplateError("expected variable after comma")
        if nt is not None and nt.kind in ("declare", "="):
            ts.next()
            decls = names
            assign = nt.kind == "="
        else:
            ts.i = save
    cmds = [parse_command(ts)]
    while True:
        t = ts.peek()
        if t is None:
            break
        if t.kind == "|":
            ts.next()
            cmds.append(parse_command(ts))
        elif t.kind == ")" and in_paren:
            break
        else:
            raise TemplateError("unexpected %r in pipeline" % t.val)
    return Pipe(decls, assign, cmds)


def parse_command(ts):
    args = []
    while True:
        t = ts.peek()
        if t is None or t.kind in ("|", ")"):
            break
        args.append(parse_operand(ts))
    if not args:
        raise TemplateError("missing command")
    return Cmd(args)


def _collect_fields(ts):
    names = []
    while True:
        t = ts.peek()
        if t is not None and t.kind == "field" and not t.space:
            names.append(ts.next().val)
        else:
            return names


def parse_operand(ts):
    t = ts.next()
    if t.kind == "(":
        p = parse_pipeline(ts, in_paren=True)
        c = ts.next()
        if c.kind != ")":
            raise TemplateError("unclosed left paren")
        node = ("pipe", p)
    elif t.kind == "field":
        node = ("field", [t.val] + _collect_fields(ts))
        return node
    elif t.kind == "var":
        return ("var", t.val, _collect_fields(ts))
    elif t.kind == "dot":
        node = ("dot",)
    elif t.kind == "ident":
        if t.val == "true":
            node = ("lit", True)
        elif t.val == "false":
            node = ("lit", False)
        elif t.val == "nil":
            node = ("lit", None)
        elif t.val in KEYWORDS:
            raise TemplateError("unexpected keyword %s in operand" % t.val)
        else:
            node = ("ident", t.val)
    elif t.kind in ("string", "number"):
        node = ("lit", t.val)
    else:
        raise TemplateError("unexpected %r in operand" % t.val)
    names = _collect_fields(ts)
    if names:
        node = ("chain", node, names)
    return node


KEYWORDS = {"if", "else", "end", "range", "with", "define", "template", "block",
            "break", "continue"}


class Parser:
    def __init__(self, items):
        self.items = items
        self.i = 0
        self.range_depth = 0

    def parse(self):
        nodes, stop = self.parse_list()
        if stop is not None:
            raise TemplateError("unexpected {{%s}}" % stop[0])
        return nodes

    def parse_list(self):
        """Parse until end/else or EOF. Returns (nodes, stopper) where stopper is
        None at EOF, ('end',) or ('else', TokStream)."""
        nodes = []
        while self.i < len(self.items):
            kind, val = self.items[self.i]
            self.i += 1
            if kind == "text":
                nodes.append(TextNode(val))
                continue
            toks = val
            if not toks:
                raise TemplateError("missing value for command")
            first = toks[0]
            if first.kind == "ident" and first.val in KEYWORDS:
                kw = first.val
                ts = TokStream(toks[1:])
                if kw == "end":
                    if not ts.done():
                        raise TemplateError("unexpected tokens in end")
                    return nodes, ("end",)
                if kw == "else":
                    return nodes, ("else", ts)
                if kw in ("if", "with", "range"):
                    nodes.append(self.parse_block(kw, ts))
                elif kw in ("break", "continue"):
                    if not ts.done():
                        raise TemplateError("unexpected tokens in " + kw)
                    if self.range_depth == 0:
                        raise TemplateError("{{%s}} outside {{range}}" % kw)
                    nodes.append(BreakNode() if kw == "break" else ContinueNode())
                elif kw == "template":
                    t = ts.peek()
                    if t is None or t.kind != "string":
                        raise TemplateError("template name must be a string")
                    ts.next()
                    pipe = None if ts.done() else parse_pipeline(ts, allow_decl=False)
                    nodes.append(TemplateNode(t.val, pipe))
                else:
                    raise TemplateError("unsupported action: " + kw)
                continue
            ts = TokStream(toks)
            nodes.append(ActionNode(parse_pipeline(ts)))
        return nodes, None

    def parse_block(self, kw, ts):
        pipe = parse_pipeline(ts)
        if kw == "range":
            if len(pipe.decls) > 2:
                raise TemplateError("too many declarations in range")
            self.range_depth += 1
        elif len(pipe.decls) > 1:
            raise TemplateError("too many declarations")
        body, stop = self.parse_list()
        if kw == "range":
            self.range_depth -= 1
        if stop is None:
            raise TemplateError("unexpected EOF")
        else_body = None
        if stop[0] == "else":
            ets = stop[1]
            if not ets.done():
                t = ets.peek()
                if kw in ("if", "with") and t.kind == "ident" and t.val in ("if", "with"):
                    ets.next()
                    # nested block shares the outer {{end}}
                    else_body = [self.parse_block(t.val, ets)]
                    return BlockNode(kw, pipe, body, else_body)
                raise TemplateError("unexpected tokens in else")
            else_body, stop2 = self.parse_list()
            if stop2 is None or stop2[0] != "end":
                raise TemplateError("expected end; found %s" % (stop2[0] if stop2 else "EOF"))
        return BlockNode(kw, pipe, body, else_body)


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class State:
    def __init__(self, root, funcs):
        self.vars = [["$", root]]
        self.funcs = funcs
        self.out = []

    def lookup(self, name):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                return self.vars[i][1]
        raise TemplateError("undefined variable: " + name)

    def setvar(self, name, val):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                self.vars[i][1] = val
                return
        raise TemplateError("undefined variable: " + name)


def _get_field(recv, name, args, final):
    has_args = bool(args) or final is not MISSING
    if recv is None:
        raise TemplateError("nil pointer evaluating interface {}.%s" % name)
    methods = getattr(recv, "go_methods", ())
    if name in methods:
        call_args = list(args)
        if final is not MISSING:
            call_args.append(final)
        try:
            return getattr(recv, name)(*call_args)
        except TypeError:
            raise TemplateError("wrong number of args for %s" % name)
    if has_args:
        raise TemplateError("%s has arguments but cannot be invoked as function" % name)
    if isinstance(recv, Context):
        if name in recv.fields:
            return recv.fields[name]
        raise TemplateError("can't evaluate field %s in type *Context" % name)
    if isinstance(recv, dict):
        if name in recv:
            return recv[name]
        raise TemplateError('map has no entry for key "%s"' % name)
    raise TemplateError("can't evaluate field %s in type %s" % (name, go_type(recv)))


def _field_chain(recv, names, args, final):
    for nm in names[:-1]:
        recv = _get_field(recv, nm, [], MISSING)
    return _get_field(recv, names[-1], args, final)


class Template:
    def __init__(self, src, funcs=None):
        src = src.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
        self.src = src
        self.funcs = funcs if funcs is not None else FUNCS
        self.nodes = Parser(lex(src)).parse()

    def render(self, data, depth=0):
        st = State(data, self.funcs)
        st.depth = depth
        try:
            self._walk(st, data, self.nodes)
        except (_Break, _Continue):
            raise TemplateError("break/continue outside range")
        except RecursionError:
            raise TemplateError("exceeded maximum template depth")
        return "".join(st.out)

    # -- walking --
    def _walk(self, st, dot, nodes):
        for node in nodes:
            if isinstance(node, TextNode):
                st.out.append(node.text)
            elif isinstance(node, ActionNode):
                val = self._eval_pipe(st, dot, node.pipe)
                if not node.pipe.decls:
                    st.out.append(fmt_v(val, nil="<no value>"))
            elif isinstance(node, BlockNode):
                self._block(st, dot, node)
            elif isinstance(node, TemplateNode):
                val = None if node.pipe is None else self._eval_pipe(st, dot, node.pipe)
                st.out.append(_exec_named(node.name, val, st.depth + 1))
            elif isinstance(node, BreakNode):
                raise _Break()
            elif isinstance(node, ContinueNode):
                raise _Continue()

    def _scoped(self, st, dot, nodes):
        mark = len(st.vars)
        try:
            self._walk(st, dot, nodes)
        finally:
            del st.vars[mark:]

    def _block(self, st, dot, node):
        mark = len(st.vars)
        try:
            if node.kind == "range":
                self._range(st, dot, node)
                return
            val = self._eval_pipe(st, dot, node.pipe)
            if truth(val):
                self._scoped(st, val if node.kind == "with" else dot, node.body)
            elif node.else_body is not None:
                self._scoped(st, dot, node.else_body)
        finally:
            del st.vars[mark:]

    def _range(self, st, dot, node):
        pipe = node.pipe
        val = self._eval_pipe(st, dot, Pipe([], False, pipe.cmds))
        if val is None:
            items = []
        elif isinstance(val, dict):
            items = [(k, val[k]) for k in sorted(val.keys(), key=lambda x: (str(type(x)), x))]
        elif isinstance(val, (list, tuple)):
            items = list(enumerate(val))
        elif isinstance(val, int) and not isinstance(val, bool):
            items = [(i, i) for i in range(val)]
        else:
            raise TemplateError("range can't iterate over %s" % fmt_v(val))
        if not items:
            if node.else_body is not None:
                self._scoped(st, dot, node.else_body)
            return
        mark = len(st.vars)
        for k, v in items:
            del st.vars[mark:]
            if len(pipe.decls) == 1:
                st.vars.append([pipe.decls[0], v])
            elif len(pipe.decls) == 2:
                st.vars.append([pipe.decls[0], k])
                st.vars.append([pipe.decls[1], v])
            try:
                self._scoped(st, v, node.body)
            except _Break:
                break
            except _Continue:
                continue
        del st.vars[mark:]

    def _eval_pipe(self, st, dot, pipe):
        val = MISSING
        for cmd in pipe.cmds:
            val = self._eval_cmd(st, dot, cmd, val)
        if val is MISSING:
            val = None
        for name in pipe.decls:
            if pipe.assign:
                st.setvar(name, val)
            else:
                st.vars.append([name, val])
        return val

    def _eval_arg(self, st, dot, node):
        kind = node[0]
        if kind == "lit":
            return node[1]
        if kind == "dot":
            return dot
        if kind == "field":
            return _field_chain(dot, node[1], [], MISSING)
        if kind == "var":
            v = st.lookup(node[1])
            if node[2]:
                return _field_chain(v, node[2], [], MISSING)
            return v
        if kind == "chain":
            recv = self._eval_arg(st, dot, node[1])
            return _field_chain(recv, node[2], [], MISSING)
        if kind == "pipe":
            mark = len(st.vars)
            try:
                return self._eval_pipe(st, dot, node[1])
            finally:
                del st.vars[mark:]
        if kind == "ident":
            return self._call_func(st, dot, node[1], [], MISSING)
        raise TemplateError("can't evaluate operand")

    def _call_func(self, st, dot, name, argnodes, final):
        if name in ("and", "or"):
            nodes = list(argnodes)
            vals_lazy = [(lambda n=n: self._eval_arg(st, dot, n)) for n in nodes]
            if final is not MISSING:
                vals_lazy.append(lambda: final)
            if not vals_lazy:
                raise TemplateError("wrong number of args for %s: want at least 1 got 0" % name)
            v = None
            for f in vals_lazy:
                v = f()
                if (name == "and") != truth(v):
                    return v
            return v
        fn = st.funcs.get(name)
        if fn is None:
            raise TemplateError('function "%s" not defined' % name)
        args = [self._eval_arg(st, dot, n) for n in argnodes]
        if final is not MISSING:
            args.append(final)
        try:
            return fn(*args)
        except TemplateError:
            raise
        except TypeError as e:
            raise TemplateError("error calling %s: %s" % (name, e))
        except (ValueError, ZeroDivisionError, IndexError, KeyError, OverflowError) as e:
            raise TemplateError("error calling %s: %s" % (name, e))

    def _eval_cmd(self, st, dot, cmd, final):
        first = cmd.args[0]
        rest = cmd.args[1:]
        kind = first[0]
        if kind == "ident":
            return self._call_func(st, dot, first[1], rest, final)
        if kind in ("field", "chain") or (kind == "var" and first[2]):
            if kind == "field":
                recv, names = dot, first[1]
            elif kind == "chain":
                recv, names = self._eval_arg(st, dot, first[1]), first[2]
            else:
                recv, names = st.lookup(first[1]), first[2]
            args = [self._eval_arg(st, dot, n) for n in rest]
            return _field_chain(recv, names, args, final)
        if rest or final is not MISSING:
            raise TemplateError("can't give argument to non-function %s" % kind)
        return self._eval_arg(st, dot, first)


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------

def _basic_kind(v):
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float"
    if isinstance(v, str):
        return "string"
    if v is None:
        return "nil"
    return None


def f_eq(a, *others):
    if not others:
        raise TemplateError("missing argument for comparison")
    ka = _basic_kind(a)
    for b in others:
        kb = _basic_kind(b)
        if ka is None or kb is None:
            if a == b:
                return True
            continue
        if ka != kb:
            if ka == "nil" or kb == "nil":
                continue
            raise TemplateError("incompatible types for comparison")
        if a == b:
            return True
    return False


def f_ne(a, b):
    return not f_eq(a, b)


def _ordered(a, b):
    ka, kb = _basic_kind(a), _basic_kind(b)
    if ka not in ("int", "float", "string") or kb not in ("int", "float", "string"):
        raise TemplateError("invalid type for comparison")
    if ka != kb:
        raise TemplateError("incompatible types for comparison")


def f_lt(a, b):
    _ordered(a, b)
    return a < b


def f_le(a, b):
    _ordered(a, b)
    return a <= b


def f_gt(a, b):
    _ordered(a, b)
    return a > b


def f_ge(a, b):
    _ordered(a, b)
    return a >= b


def f_not(a):
    return not truth(a)


def _eval_args_str(args):
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    return go_sprint(list(args))


def f_html(*args):
    s = _eval_args_str(args)
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&#34;").replace("'", "&#39;").replace("\x00", "�"))


def f_js(*args):
    s = _eval_args_str(args)
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "'":
            out.append("\\'")
        elif ch == '"':
            out.append('\\"')
        elif ch in "<>&=":
            out.append("\\u%04X" % ord(ch))
        elif ord(ch) < 0x20:
            out.append("\\u%04X" % ord(ch))
        elif not ch.isprintable() and ch != " ":
            out.append("\\u%04X" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def f_urlquery(*args):
    return urllib.parse.quote_plus(_eval_args_str(args), safe="")


def f_len(v):
    if isinstance(v, str):
        return len(v.encode("utf-8"))
    if isinstance(v, (list, tuple, dict, bytes)):
        return len(v)
    raise TemplateError("len of type %s" % go_type(v))


def f_index(v, *keys):
    for k in keys:
        if isinstance(v, dict):
            if k in v:
                v = v[k]
            else:
                v = None
        elif isinstance(v, (list, tuple)):
            if not isinstance(k, int) or isinstance(k, bool):
                raise TemplateError("cannot index slice/array with type %s" % go_type(k))
            if k < 0 or k >= len(v):
                raise TemplateError("index out of range: %d" % k)
            v = v[k]
        elif isinstance(v, str):
            b = v.encode("utf-8")
            if not isinstance(k, int) or k < 0 or k >= len(b):
                raise TemplateError("index out of range")
            v = b[k]
        elif v is None:
            raise TemplateError("index of untyped nil")
        else:
            raise TemplateError("can't index item of type %s" % go_type(v))
    return v


def f_call(fn, *args):
    if not callable(fn):
        raise TemplateError("non-function of type %s" % go_type(fn))
    return fn(*args)


def to_str(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if v is None:
        return ""
    return fmt_v(v)


def to_int(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        try:
            return int(s, 0) if not re.fullmatch(r"0\d+", s) else int(s, 8)
        except ValueError:
            try:
                return int(float(s))
            except ValueError:
                return 0
    return 0


def _go_div(a, b):
    if b == 0:
        raise TemplateError("integer divide by zero")
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _go_mod(a, b):
    if b == 0:
        raise TemplateError("integer divide by zero")
    return a - b * _go_div(a, b)


def _is_word_sep(ch):
    if ch.isascii():
        if ch.isalnum() or ch == "_":
            return False
        return True
    if ch.isalpha() or ch.isdigit():
        return False
    return ch.isspace()


def f_title(s):
    s = to_str(s)
    out = []
    prev = " "
    for ch in s:
        if _is_word_sep(prev):
            out.append(ch.title() if len(ch.title()) == 1 else ch.upper())
        else:
            out.append(ch)
        prev = ch
    return "".join(out)


def _go_split(s, sep):
    if sep == "":
        return list(s)
    return s.split(sep)


def f_split(sep, s):
    parts = _go_split(to_str(s), to_str(sep))
    return {"_%d" % i: p for i, p in enumerate(parts)}


def f_split_list(sep, s):
    return _go_split(to_str(s), to_str(sep))


def _strslice(v):
    if isinstance(v, (list, tuple)):
        return [to_str(x) for x in v if x is not None]
    if v is None:
        return []
    return [to_str(v)]


def f_join(sep, v):
    return to_str(sep).join(_strslice(v))


def empty(v):
    if v is None:
        return True
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) == 0
    return False


def f_default(d, *given):
    if not given or empty(given[0]):
        return d
    return given[0]


def f_coalesce(*vals):
    for v in vals:
        if not empty(v):
            return v
    return None


def f_ternary(vt, vf, cond):
    return vt if truth(cond) else vf


def f_b64dec(s):
    try:
        return base64.b64decode(to_str(s), validate=True).decode("utf-8", "replace")
    except Exception as e:  # sprig returns the error text
        return "illegal base64 data: %s" % e


def _num_args(args):
    return [to_int(a) for a in args]


def f_max(a, *rest):
    return max(_num_args((a,) + rest))


def f_min(a, *rest):
    return min(_num_args((a,) + rest))


FUNCS = {
    # builtins
    "eq": f_eq, "ne": f_ne, "lt": f_lt, "gt": f_gt, "le": f_le, "ge": f_ge,
    "not": f_not,
    "print": lambda *a: go_sprint(list(a)),
    "printf": lambda fmt, *a: go_sprintf(to_str(fmt), list(a)),
    "println": lambda *a: go_sprintln(list(a)),
    "html": f_html, "js": f_js, "urlquery": f_urlquery,
    "len": f_len, "index": f_index, "call": f_call,
    # sprig strings
    "contains": lambda sub, s: to_str(sub) in to_str(s),
    "hasPrefix": lambda p, s: to_str(s).startswith(to_str(p)),
    "hasSuffix": lambda p, s: to_str(s).endswith(to_str(p)),
    "replace": lambda old, new, s: to_str(s).replace(to_str(old), to_str(new)),
    "trim": lambda s: to_str(s).strip(" \t\n\r\v\f\u0085 "),
    "upper": lambda s: to_str(s).upper(),
    "lower": lambda s: to_str(s).lower(),
    "title": f_title,
    "split": f_split,
    "splitList": f_split_list,
    "join": f_join,
    "repeat": lambda n, s: to_str(s) * max(0, to_int(n)),
    "nospace": lambda s: "".join(ch for ch in to_str(s) if not ch.isspace()),
    "toString": to_str,
    # defaults
    "default": f_default, "empty": empty, "coalesce": f_coalesce, "ternary": f_ternary,
    # encoding
    "b64enc": lambda s: base64.b64encode(to_str(s).encode("utf-8")).decode("ascii"),
    "b64dec": f_b64dec,
    # env
    "env": lambda k: os.environ.get(to_str(k), ""),
    # math
    "add": lambda *a: sum(_num_args(a)),
    "sub": lambda a, b: to_int(a) - to_int(b),
    "mul": lambda a, *r: _product(_num_args((a,) + r)),
    "div": lambda a, b: _go_div(to_int(a), to_int(b)),
    "mod": lambda a, b: _go_mod(to_int(a), to_int(b)),
    "max": f_max, "min": f_min,
    # uuid
    "uuidv4": lambda: str(uuid.uuid4()),
}


def _product(vals):
    p = 1
    for v in vals:
        p *= v
    return p


_cache = {}

# Named templates usable via {{template "name" .}}: name -> source string.
NAMED = {}
_MAX_DEPTH = 100


def set_named_templates(mapping):
    NAMED.clear()
    NAMED.update(mapping)


def _exec_named(name, data, depth):
    if depth > _MAX_DEPTH:
        raise TemplateError("exceeded maximum template depth")
    src = NAMED.get(name)
    if src is None:
        raise TemplateError('no such template "%s"' % name)
    return _get_tpl(src).render(data, depth)


def _get_tpl(src):
    tpl = _cache.get(src)
    if tpl is None:
        try:
            tpl = Template(src)
        except RecursionError:
            raise TemplateError("template nesting too deep")
        if len(_cache) < 10000:
            _cache[src] = tpl
    return tpl


def render(src, data):
    """Parse (cached) and render a template string. Raises TemplateError."""
    if not isinstance(src, str):
        src = fmt_v(src, nil="")
    return _get_tpl(src).render(data)


from helpers import FUNCS as _HELPER_FUNCS  # noqa: E402

FUNCS.update(_HELPER_FUNCS)
