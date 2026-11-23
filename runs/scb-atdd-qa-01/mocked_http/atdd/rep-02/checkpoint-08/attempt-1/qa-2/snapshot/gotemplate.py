"""A small implementation of Go's text/template language (with a subset of
Sprig functions), sufficient for hmock templates.

Usage:
    render(source, data, funcs=None) -> str   (raises TemplateError)
"""
import base64
import json
import math
import os
import re
import urllib.parse
import uuid


class TemplateError(Exception):
    pass


class _Break(Exception):
    pass


class _Continue(Exception):
    pass


_MISSING = object()
_WS = " \t\r\n"

# --------------------------------------------------------------------- lexer


class Tok:
    __slots__ = ("kind", "val", "sp")

    def __init__(self, kind, val=None, sp=False):
        self.kind = kind
        self.val = val
        self.sp = sp  # preceded by whitespace

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.val)


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_NUM_RE = re.compile(
    r"[+-]?(0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+|"
    r"(\d[\d_]*\.?[\d_]*|\.\d[\d_]*)([eE][+-]?\d+)?)"
)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'",
            "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}


def _unquote(src, i, quote):
    """Parse a quoted string starting at src[i] == quote. Returns (value, end)."""
    out = []
    j = i + 1
    while j < len(src):
        c = src[j]
        if c == quote:
            return "".join(out), j + 1
        if c == "\n":
            break
        if c == "\\":
            j += 1
            if j >= len(src):
                break
            e = src[j]
            if e in _ESCAPES:
                out.append(_ESCAPES[e])
                j += 1
            elif e == "x":
                out.append(chr(int(src[j + 1:j + 3], 16)))
                j += 3
            elif e == "u":
                out.append(chr(int(src[j + 1:j + 5], 16)))
                j += 5
            elif e == "U":
                out.append(chr(int(src[j + 1:j + 9], 16)))
                j += 9
            else:
                raise TemplateError("unknown escape sequence \\%s" % e)
            continue
        out.append(c)
        j += 1
    raise TemplateError("unterminated quoted string")


def _parse_number(text):
    t = text.replace("_", "")
    neg = t.startswith("-")
    body = t.lstrip("+-")
    low = body.lower()
    try:
        if low.startswith("0x"):
            v = int(body, 16)
        elif low.startswith("0o"):
            v = int(body[2:], 8)
        elif low.startswith("0b"):
            v = int(body[2:], 2)
        elif re.fullmatch(r"\d+", body):
            v = int(body, 8) if len(body) > 1 and body.startswith("0") else int(body)
        else:
            v = float(body)
    except ValueError:
        raise TemplateError("bad number syntax: %r" % text)
    return -v if neg else v


def _lex(src):
    """Split template source into items: ('text', str) and ('action', [Tok])."""
    items = []
    pos = 0
    n = len(src)
    trim_next = False
    while pos < n:
        start = src.find("{{", pos)
        if start < 0:
            text = src[pos:]
            if trim_next:
                text = text.lstrip(_WS)
            items.append(("text", text))
            break
        text = src[pos:start]
        if trim_next:
            text = text.lstrip(_WS)
            trim_next = False
        i = start + 2
        if i + 1 < n and src[i] == "-" and src[i + 1] in _WS:
            text = text.rstrip(_WS)
            i += 2
        if text:
            items.append(("text", text))
        # comment
        j = i
        while j < n and src[j] in _WS:
            j += 1
        if src.startswith("/*", j):
            end = src.find("*/", j + 2)
            if end < 0:
                raise TemplateError("unclosed comment")
            k = end + 2
            while k < n and src[k] in _WS:
                k += 1
            if src.startswith("-}}", k) and k > end + 2:
                trim_next = True
                pos = k + 3
            elif src.startswith("}}", k):
                pos = k + 2
            else:
                raise TemplateError("comment ends before closing delimiter")
            continue
        toks, pos, trim_next = _lex_action(src, i)
        items.append(("action", toks))
    return items


def _lex_action(src, i):
    n = len(src)
    toks = []
    while True:
        sp = False
        while i < n and src[i] in _WS:
            i += 1
            sp = True
        if i >= n:
            raise TemplateError("unclosed action")
        if src.startswith("}}", i):
            return toks, i + 2, False
        if sp and src.startswith("-}}", i):
            return toks, i + 3, True
        c = src[i]
        if c == '"':
            val, i = _unquote(src, i, '"')
            toks.append(Tok("lit", val, sp))
        elif c == "`":
            end = src.find("`", i + 1)
            if end < 0:
                raise TemplateError("unterminated raw quoted string")
            toks.append(Tok("lit", src[i + 1:end], sp))
            i = end + 1
        elif c == "'":
            val, i = _unquote(src, i, "'")
            if len(val) != 1:
                raise TemplateError("malformed character constant")
            toks.append(Tok("lit", ord(val), sp))
        elif c == "|":
            toks.append(Tok("pipe", None, sp))
            i += 1
        elif c == "(":
            toks.append(Tok("lparen", None, sp))
            i += 1
        elif c == ")":
            toks.append(Tok("rparen", None, sp))
            i += 1
        elif c == ",":
            toks.append(Tok("comma", None, sp))
            i += 1
        elif src.startswith(":=", i):
            toks.append(Tok("declare", None, sp))
            i += 2
        elif c == "=":
            toks.append(Tok("assign", None, sp))
            i += 1
        elif c == "$":
            m = _IDENT_RE.match(src, i + 1)
            name = "$" + (m.group(0) if m else "")
            toks.append(Tok("var", name, sp))
            i += len(name)
        elif c == "." and (i + 1 >= n or not src[i + 1].isdigit()):
            m = _IDENT_RE.match(src, i + 1)
            if m:
                toks.append(Tok("field", m.group(0), sp))
                i = m.end()
            else:
                toks.append(Tok("dot", None, sp))
                i += 1
        elif c.isdigit() or (c in "+-." and i + 1 < n and (src[i + 1].isdigit() or src[i + 1] == ".")):
            m = _NUM_RE.match(src, i)
            if not m or not m.group(0).strip("+-"):
                raise TemplateError("bad number syntax")
            toks.append(Tok("lit", _parse_number(m.group(0)), sp))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = _IDENT_RE.match(src, i)
            word = m.group(0)
            if word == "true":
                toks.append(Tok("lit", True, sp))
            elif word == "false":
                toks.append(Tok("lit", False, sp))
            elif word == "nil":
                toks.append(Tok("nil", None, sp))
            else:
                toks.append(Tok("ident", word, sp))
            i = m.end()
        else:
            raise TemplateError("unexpected %r in action" % c)


# --------------------------------------------------------------------- parser

_KEYWORDS = {"if", "else", "end", "range", "with", "break", "continue",
             "define", "template", "block"}


class _PipeParser:
    def __init__(self, toks, funcs):
        self.toks = toks
        self.i = 0
        self.funcs = funcs

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        t = self.peek()
        self.i += 1
        return t

    def parse_pipeline(self, allow_decl=True, context="command"):
        decl = []
        op = None
        if allow_decl:
            t = self.toks
            k = self.i
            if (k + 1 < len(t) and t[k].kind == "var" and t[k + 1].kind in ("declare", "assign")):
                decl = [t[k].val]
                op = t[k + 1].kind
                self.i += 2
            elif (k + 3 < len(t) and t[k].kind == "var" and t[k + 1].kind == "comma"
                  and t[k + 2].kind == "var" and t[k + 3].kind in ("declare", "assign")):
                decl = [t[k].val, t[k + 2].val]
                op = t[k + 3].kind
                self.i += 4
        cmds = []
        while True:
            cmd = self.parse_command()
            if not cmd:
                raise TemplateError("missing value for %s" % context)
            cmds.append(cmd)
            t = self.peek()
            if t is not None and t.kind == "pipe":
                self.next()
                continue
            break
        return ("pipeline", decl, op, cmds)

    def parse_command(self):
        operands = []
        while True:
            t = self.peek()
            if t is None or t.kind in ("pipe", "rparen"):
                break
            if operands and not t.sp and t.kind != "lparen":
                pass
            operands.append(self.parse_operand())
        return operands

    def parse_operand(self):
        t = self.next()
        if t.kind == "field":
            names = [t.val]
            node = ("field", names)
        elif t.kind == "dot":
            node = ("dot",)
        elif t.kind == "var":
            node = ("var", t.val)
        elif t.kind == "lit":
            node = ("lit", t.val)
        elif t.kind == "nil":
            node = ("lit", None)
        elif t.kind == "ident":
            if t.val in _KEYWORDS:
                raise TemplateError("unexpected keyword %s in command" % t.val)
            if t.val not in self.funcs:
                raise TemplateError('function "%s" not defined' % t.val)
            node = ("ident", t.val)
        elif t.kind == "lparen":
            pipe = self.parse_pipeline(allow_decl=True, context="parenthesized pipeline")
            r = self.next()
            if r is None or r.kind != "rparen":
                raise TemplateError("unclosed left paren")
            node = ("paren", pipe)
        else:
            raise TemplateError("unexpected token %r in operand" % (t.kind,))
        # field chain
        chain = []
        while True:
            nt = self.peek()
            if nt is not None and nt.kind == "field" and not nt.sp:
                chain.append(self.next().val)
            else:
                break
        if chain:
            if node[0] == "field":
                node = ("field", node[1] + chain)
            elif node[0] in ("lit", "ident") and node[1] is not None and node[0] == "lit":
                raise TemplateError("unexpected . after term")
            else:
                node = ("chain", node, chain)
        return node


def _parse_pipe_tokens(toks, funcs, context, allow_decl=True):
    p = _PipeParser(toks, funcs)
    pipe = p.parse_pipeline(allow_decl=allow_decl, context=context)
    if p.peek() is not None:
        raise TemplateError("unexpected %s in %s" % (p.peek().kind, context))
    return pipe


def _parse(src, funcs):
    items = _lex(src)
    pos = [0]

    def parse_list(stop_words):
        nodes = []
        while pos[0] < len(items):
            kind, val = items[pos[0]]
            pos[0] += 1
            if kind == "text":
                nodes.append(("text", val))
                continue
            toks = val
            if not toks:
                raise TemplateError("missing value for command")
            first = toks[0]
            word = first.val if first.kind == "ident" else None
            if word in ("end", "else"):
                if word not in stop_words:
                    raise TemplateError("unexpected {{%s}}" % word)
                return nodes, word, toks[1:]
            if word in ("if", "with", "range"):
                nodes.append(parse_control(word, toks[1:]))
            elif word in ("break", "continue"):
                if len(toks) != 1:
                    raise TemplateError("unexpected tokens after %s" % word)
                nodes.append((word,))
            elif word == "template":
                if len(toks) < 2 or toks[1].kind != "lit" or not isinstance(toks[1].val, str):
                    raise TemplateError("template: expected template name string")
                pipe = None
                if len(toks) > 2:
                    pipe = _parse_pipe_tokens(toks[2:], funcs, "template clause")
                nodes.append(("template", toks[1].val, pipe))
            elif word in ("define", "block"):
                raise TemplateError("%s is not supported" % word)
            else:
                nodes.append(("action", _parse_pipe_tokens(toks, funcs, "command")))
        if stop_words:
            raise TemplateError("unexpected EOF")
        return nodes, None, None

    def parse_control(word, toks):
        pipe = _parse_pipe_tokens(toks, funcs, word)
        body, term, rest = parse_list(("end", "else"))
        else_body = None
        if term == "else":
            if rest:
                if rest[0].kind == "ident" and rest[0].val in ("if", "with"):
                    # "else if" / "else with": nested control shares our {{end}}
                    else_body = [parse_control(rest[0].val, rest[1:])]
                    return (word, pipe, body, else_body)
                raise TemplateError("unexpected tokens after else")
            else_body, term2, rest2 = parse_list(("end",))
            if rest2:
                raise TemplateError("unexpected tokens after end")
        elif rest:
            raise TemplateError("unexpected tokens after end")
        return (word, pipe, body, else_body)

    nodes, _, _ = parse_list(())
    return nodes


# --------------------------------------------------------------------- values


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict, set)):
        return len(v) > 0
    return True


def fmt_value(v):
    if v is None:
        return "<no value>"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isinf(v):
            return "+Inf" if v > 0 else "-Inf"
        if math.isnan(v):
            return "NaN"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        r = repr(v)
        if "e" in r:
            mant, exp = r.split("e")
            sign = exp[0] if exp[0] in "+-" else "+"
            digits = exp.lstrip("+-").rjust(2, "0")
            r = "%se%s%s" % (mant, sign, digits)
        return r
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(fmt_value(x) if x is not None else "<nil>" for x in v) + "]"
    if isinstance(v, dict):
        parts = []
        for k in sorted(v, key=lambda x: fmt_value(x)):
            val = v[k]
            parts.append("%s:%s" % (fmt_value(k), fmt_value(val) if val is not None else "<nil>"))
        return "map[" + " ".join(parts) + "]"
    if hasattr(v, "__gostr__"):
        return v.__gostr__()
    return str(v)


def _sprint(args):
    out = []
    prev_str = True
    for i, a in enumerate(args):
        is_str = isinstance(a, str)
        if i > 0 and not is_str and not prev_str:
            out.append(" ")
        out.append(fmt_value(a) if a is not None else "<nil>")
        prev_str = is_str
    return "".join(out)


def _sprintln(args):
    return " ".join(fmt_value(a) if a is not None else "<nil>" for a in args) + "\n"


_VERB_RE = re.compile(r"%([-+# 0]*)(\*|\d+)?(?:\.(\*|\d+)?)?([a-zA-Z%])")


def _go_quote(s):
    return json.dumps(s, ensure_ascii=False)


def sprintf(fmt, *args):
    out = []
    ai = 0
    pos = 0
    for m in _VERB_RE.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        flags, width, prec, verb = m.group(1), m.group(2), m.group(3), m.group(4)
        if verb == "%":
            out.append("%")
            continue
        if width == "*":
            width = str(args[ai]) if ai < len(args) else ""
            ai += 1
        if prec == "*":
            prec = str(args[ai]) if ai < len(args) else ""
            ai += 1
        if ai >= len(args):
            out.append("%!" + verb + "(MISSING)")
            continue
        a = args[ai]
        ai += 1
        spec = flags.replace("#", "") + (width or "")
        try:
            if verb in "vs":
                s = fmt_value(a) if a is not None else "<nil>"
                if prec:
                    s = s[:int(prec)]
                out.append(format(s, (">" if "-" not in spec else "<") + (width or "")) if width else s)
            elif verb == "d":
                if isinstance(a, bool) or not isinstance(a, (int, float)) or isinstance(a, float):
                    out.append("%!d(" + _typename(a) + "=" + fmt_value(a) + ")")
                else:
                    out.append(("%" + spec + "d") % a)
            elif verb == "q":
                if isinstance(a, int) and not isinstance(a, bool):
                    out.append("'" + chr(a) + "'")
                elif isinstance(a, (list, tuple)):
                    def _q(x):
                        if isinstance(x, str):
                            return _go_quote(x)
                        if isinstance(x, (list, tuple)):
                            return "[" + " ".join(_q(y) for y in x) + "]"
                        return fmt_value(x)
                    out.append(_q(a))
                else:
                    out.append(_go_quote(fmt_value(a)))
            elif verb == "t":
                out.append(fmt_value(a))
            elif verb in "feEgG":
                p = "." + prec if prec is not None else ("" if verb in "gG" else ".6")
                out.append(("%" + spec + p + verb) % float(a))
            elif verb in "xXo":
                if isinstance(a, str):
                    h = a.encode("utf-8").hex()
                    out.append(h.upper() if verb == "X" else h)
                else:
                    out.append(("%" + spec + verb) % int(a))
            elif verb == "b":
                out.append(format(int(a), "b"))
            elif verb == "c":
                out.append(chr(int(a)))
            elif verb == "T":
                out.append(_typename(a))
            else:
                out.append("%!" + verb + "(" + fmt_value(a) + ")")
        except (TypeError, ValueError):
            out.append("%!" + verb + "(" + _typename(a) + "=" + fmt_value(a) + ")")
    out.append(fmt[pos:])
    if ai < len(args):
        out.append("%!(EXTRA " + ", ".join(_typename(a) + "=" + fmt_value(a) for a in args[ai:]) + ")")
    return "".join(out)


def _typename(a):
    if a is None:
        return "<nil>"
    if isinstance(a, bool):
        return "bool"
    if isinstance(a, int):
        return "int"
    if isinstance(a, float):
        return "float64"
    if isinstance(a, str):
        return "string"
    if isinstance(a, (list, tuple)):
        return getattr(a, "go_type", "[]interface {}")
    if isinstance(a, dict):
        return "map[string]interface {}"
    return type(a).__name__


# --------------------------------------------------------------------- builtins


def _basic(v):
    return v is None or isinstance(v, (bool, int, float, str))


def _eq(a, *bs):
    if not bs:
        raise TemplateError("missing argument for comparison")
    for b in bs:
        if not (_basic(a) and _basic(b)):
            if a == b:
                return True
            continue
        if isinstance(a, bool) != isinstance(b, bool):
            if a is None or b is None:
                continue
            raise TemplateError("incompatible types for comparison")
        if isinstance(a, str) != isinstance(b, str):
            if a is None or b is None:
                continue
            raise TemplateError("incompatible types for comparison")
        if a == b:
            return True
    return False


def _ne(a, b):
    return not _eq(a, b)


def _ordered(a, b):
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        raise TemplateError("invalid type for comparison")
    if isinstance(a, str) != isinstance(b, str):
        raise TemplateError("incompatible types for comparison")
    if not isinstance(a, (str, int, float)):
        raise TemplateError("invalid type for comparison")


def _lt(a, b):
    _ordered(a, b)
    return a < b


def _le(a, b):
    _ordered(a, b)
    return a <= b


def _gt(a, b):
    _ordered(a, b)
    return a > b


def _ge(a, b):
    _ordered(a, b)
    return a >= b


def _and(*args):
    if not args:
        raise TemplateError("and: missing arguments")
    for a in args:
        if not truthy(a):
            return a
    return args[-1]


def _or(*args):
    if not args:
        raise TemplateError("or: missing arguments")
    for a in args:
        if truthy(a):
            return a
    return args[-1]


def _not(a):
    return not truthy(a)


def _len(v):
    if v is None:
        raise TemplateError("len of nil pointer")
    if isinstance(v, (str, bytes)):
        return len(v.encode("utf-8") if isinstance(v, str) else v)
    try:
        return len(v)
    except TypeError:
        raise TemplateError("len of type %s" % _typename(v))


def _index(item, *idx):
    v = item
    for i in idx:
        if v is None:
            raise TemplateError("index of untyped nil")
        if isinstance(v, dict):
            v = v.get(i)
        elif isinstance(v, (list, tuple, str, bytes)):
            if isinstance(i, bool) or not isinstance(i, int):
                raise TemplateError("cannot index slice/array with type %s" % _typename(i))
            if i < 0 or i >= len(v):
                raise TemplateError("index out of range: %d" % i)
            v = v[i]
            if isinstance(v, str) and isinstance(item, str):
                v = ord(v)
        elif hasattr(v, "__goindex__"):
            v = v.__goindex__(i)
        else:
            raise TemplateError("can't index item of type %s" % _typename(v))
    return v


def _call(fn, *args):
    if not callable(fn):
        raise TemplateError("non-function of type %s" % _typename(fn))
    return fn(*args)


def _html(*args):
    s = _sprint(args)
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&#34;").replace("'", "&#39;").replace("\0", "�"))


def _js(*args):
    s = _sprint(args)
    out = []
    for c in s:
        if c == "\\":
            out.append("\\\\")
        elif c == "'":
            out.append("\\'")
        elif c == '"':
            out.append('\\"')
        elif c == "<":
            out.append("\\u003C")
        elif c == ">":
            out.append("\\u003E")
        elif c == "&":
            out.append("\\u0026")
        elif c == "=":
            out.append("\\u003D")
        elif c == "\n":
            out.append("\\n")
        elif c == "\r":
            out.append("\\r")
        elif c == "\t":
            out.append("\\t")
        elif ord(c) < 0x20:
            out.append("\\u%04X" % ord(c))
        else:
            out.append(c)
    return "".join(out)


def _urlquery(*args):
    return urllib.parse.quote_plus(_sprint(args), safe="")


# --------------------------------------------------------------------- sprig subset


def _strval(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if v is None:
        return "<nil>"
    return fmt_value(v)


def _toint(v):
    if v is None:
        return 0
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
            return 0
    return 0


def _tofloat(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except ValueError:
        return 0.0


def _empty(v):
    return not truthy(v)


def _default(d, *given):
    if not given or _empty(given[0]):
        return d
    return given[0]


def _coalesce(*args):
    for a in args:
        if not _empty(a):
            return a
    return None


def _ternary(vt, vf, cond):
    return vt if truthy(cond) else vf


def _strslice(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [_strval(x) for x in v if x is not None]
    if isinstance(v, str):
        return [v]
    return [_strval(v)]


def _title(s):
    s = _strval(s)
    return re.sub(r"(?<![\w'])(\w)", lambda m: m.group(1).upper(), s)


def _split(sep, s):
    parts = _strval(s).split(sep) if sep else list(_strval(s))
    return {"_%d" % i: p for i, p in enumerate(parts)}


def _splitlist(sep, s):
    return _strval(s).split(sep) if sep else list(_strval(s))


def _b64dec(s):
    try:
        return base64.b64decode(_strval(s).encode(), validate=True).decode("utf-8", "replace")
    except Exception as e:  # sprig returns the error text
        return "illegal base64 data: %s" % e


def _idiv(a, b):
    a, b = _toint(a), _toint(b)
    if b == 0:
        raise TemplateError("integer divide by zero")
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _imod(a, b):
    a, b = _toint(a), _toint(b)
    if b == 0:
        raise TemplateError("integer divide by zero")
    return a - _idiv(a, b) * b


def _regex_match(regex, s):
    try:
        return re.search(regex, _strval(s)) is not None
    except re.error as e:
        raise TemplateError(str(e))


def _dict(*args):
    d = {}
    for i in range(0, len(args), 2):
        d[_strval(args[i])] = args[i + 1] if i + 1 < len(args) else ""
    return d


def _to_json(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, default=str,
                      sort_keys=_sortable(v))


def _sortable(v):
    """Go marshals maps with sorted keys; only sort when all keys are strings."""
    if isinstance(v, dict):
        return all(isinstance(k, str) for k in v) and all(_sortable(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return all(_sortable(x) for x in v)
    return True


def _from_json(s):
    try:
        return json.loads(_strval(s))
    except ValueError:
        return {}


BUILTINS = {
    # go text/template
    "eq": _eq, "ne": _ne, "lt": _lt, "gt": _gt, "le": _le, "ge": _ge,
    "and": _and, "or": _or, "not": _not,
    "print": lambda *a: _sprint(a),
    "printf": lambda fmt, *a: sprintf(_strval(fmt), *a),
    "println": lambda *a: _sprintln(a),
    "html": _html, "js": _js, "urlquery": _urlquery,
    "len": _len, "index": _index, "call": _call,
    "slice": lambda v, *i: v[i[0] if i else 0:(i[1] if len(i) > 1 else None)],
    # sprig strings
    "contains": lambda sub, s: _strval(sub) in _strval(s),
    "hasPrefix": lambda p, s: _strval(s).startswith(_strval(p)),
    "hasSuffix": lambda p, s: _strval(s).endswith(_strval(p)),
    "replace": lambda old, new, s: _strval(s).replace(_strval(old), _strval(new)),
    "trim": lambda s: _strval(s).strip(" \t\r\n\v\f"),
    "trimAll": lambda c, s: _strval(s).strip(_strval(c)),
    "trimPrefix": lambda p, s: _strval(s)[len(p):] if _strval(s).startswith(p) else _strval(s),
    "trimSuffix": lambda p, s: _strval(s)[:-len(p)] if p and _strval(s).endswith(p) else _strval(s),
    "upper": lambda s: _strval(s).upper(),
    "lower": lambda s: _strval(s).lower(),
    "title": _title,
    "split": _split,
    "splitList": _splitlist,
    "join": lambda sep, v: _strval(sep).join(_strslice(v)),
    "repeat": lambda n, s: _strval(s) * max(_toint(n), 0),
    "nospace": lambda s: re.sub(r"\s+", "", _strval(s)),
    "toString": _strval,
    "quote": lambda *a: " ".join(_go_quote(_strval(x)) for x in a if x is not None),
    "squote": lambda *a: " ".join("'" + _strval(x) + "'" for x in a if x is not None),
    "substr": lambda start, end, s: _strval(s)[_toint(start):(_toint(end) if _toint(end) >= 0 else None)],
    "trunc": lambda n, s: _strval(s)[:_toint(n)] if _toint(n) >= 0 else _strval(s)[_toint(n):],
    "regexMatch": _regex_match,
    # sprig defaults
    "default": _default, "empty": _empty, "coalesce": _coalesce, "ternary": _ternary,
    # encoding
    "b64enc": lambda s: base64.b64encode(_strval(s).encode("utf-8")).decode("ascii"),
    "b64dec": _b64dec,
    "toJson": _to_json, "fromJson": _from_json,
    # env
    "env": lambda name: os.environ.get(_strval(name), ""),
    # math
    "add": lambda *a: sum(_toint(x) for x in a),
    "add1": lambda a: _toint(a) + 1,
    "sub": lambda a, b: _toint(a) - _toint(b),
    "mul": lambda a, *v: _mul(a, v),
    "div": _idiv,
    "mod": _imod,
    "max": lambda a, *v: max([_toint(a)] + [_toint(x) for x in v]),
    "min": lambda a, *v: min([_toint(a)] + [_toint(x) for x in v]),
    "int": _toint, "int64": _toint, "atoi": _toint, "float64": _tofloat,
    # collections
    "list": lambda *a: list(a), "dict": _dict,
    # uuid
    "uuidv4": lambda: str(uuid.uuid4()),
}


def _mul(a, v):
    r = _toint(a)
    for x in v:
        r *= _toint(x)
    return r


# --------------------------------------------------------------------- evaluator


# Named templates usable with {{template "name" pipeline}} (registered by hmock).
TEMPLATES = {}
_MAX_TEMPLATE_DEPTH = 100


def set_templates(mapping):
    TEMPLATES.clear()
    TEMPLATES.update(mapping)


class _State:
    def __init__(self, data, funcs):
        self.funcs = funcs
        self.vars = [("$", data)]
        self.out = []
        self.depth = 0

    def lookup(self, name):
        for n, v in reversed(self.vars):
            if n == name:
                return v
        raise TemplateError("undefined variable: %s" % name)

    def set(self, name, value):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                self.vars[i] = (name, value)
                return
        raise TemplateError("undefined variable: %s" % name)


def _get_field(recv, name, args, final, is_last):
    """Resolve recv.name; call it if it is a method."""
    if recv is None:
        raise TemplateError("nil pointer evaluating .%s" % name)
    has_args = bool(args) or final is not _MISSING
    if isinstance(recv, dict):
        if name not in recv:
            raise TemplateError('map has no entry for key "%s"' % name)
        v = recv[name]
        if has_args and is_last:
            raise TemplateError("%s is not a method but has arguments" % name)
        return v
    if name.startswith("_") or not hasattr(recv, name):
        raise TemplateError("can't evaluate field %s in type %s" % (name, _typename(recv)))
    v = getattr(recv, name)
    if callable(v):
        call_args = list(args) if is_last else []
        if is_last and final is not _MISSING:
            call_args.append(final)
        try:
            return v(*call_args)
        except TypeError as e:
            raise TemplateError("error calling %s: %s" % (name, e))
    if has_args and is_last:
        raise TemplateError("%s is not a method but has arguments" % name)
    return v


def _eval_chain(st, recv, names, args, final):
    for i, n in enumerate(names):
        last = i == len(names) - 1
        recv = _get_field(recv, n, args if last else [], final if last else _MISSING, last)
    return recv


def _eval_arg(st, dot, node):
    return _eval_operand(st, dot, node, [], _MISSING)


def _eval_operand(st, dot, node, args, final):
    kind = node[0]
    if kind == "field":
        return _eval_chain(st, dot, node[1], args, final)
    if kind == "chain":
        base = _eval_operand(st, dot, node[1], [], _MISSING)
        return _eval_chain(st, base, node[2], args, final)
    if kind == "var":
        v = st.lookup(node[1])
        if args or final is not _MISSING:
            raise TemplateError("can't give argument to non-function %s" % node[1])
        return v
    if kind == "ident":
        fn = st.funcs.get(node[1])
        if fn is None:
            raise TemplateError('function "%s" not defined' % node[1])
        call_args = list(args)
        if final is not _MISSING:
            call_args.append(final)
        try:
            return fn(*call_args)
        except TemplateError:
            raise
        except (TypeError, ValueError, KeyError, IndexError, AttributeError, ZeroDivisionError) as e:
            raise TemplateError("error calling %s: %s" % (node[1], e))
    if args or final is not _MISSING:
        raise TemplateError("can't give argument to non-function")
    if kind == "dot":
        return dot
    if kind == "lit":
        return node[1]
    if kind == "paren":
        return _eval_pipeline(st, dot, node[1])
    raise TemplateError("unknown node %s" % kind)


def _eval_command(st, dot, cmd, final):
    first = cmd[0]
    args = [_eval_arg(st, dot, a) for a in cmd[1:]]
    if first[0] in ("lit", "dot", "paren", "var") and (args or final is not _MISSING):
        raise TemplateError("can't give argument to non-function")
    return _eval_operand(st, dot, first, args, final)


def _eval_pipeline(st, dot, pipe, declare_in_scope=True):
    _, decl, op, cmds = pipe
    val = _MISSING
    for cmd in cmds:
        val = _eval_command(st, dot, cmd, val)
    if decl:
        if op == "declare":
            st.vars.append((decl[0], val))
        else:
            st.set(decl[0], val)
    return val


def _iter_range(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(enumerate(v))
    if isinstance(v, dict):
        return [(k, v[k]) for k in sorted(v, key=lambda x: (str(type(x)), x))]
    if isinstance(v, bool):
        raise TemplateError("range can't iterate over %s" % fmt_value(v))
    if isinstance(v, int):
        return [(i, i) for i in range(v)]
    if isinstance(v, str):
        raise TemplateError("range can't iterate over %s" % v)
    raise TemplateError("range can't iterate over %s" % fmt_value(v))


def _exec_list(st, dot, nodes):
    for node in nodes:
        kind = node[0]
        if kind == "text":
            st.out.append(node[1])
        elif kind == "action":
            pipe = node[1]
            val = _eval_pipeline(st, dot, pipe)
            if not pipe[1]:
                st.out.append(fmt_value(val))
        elif kind == "if" or kind == "with":
            _, pipe, body, else_body = node
            mark = len(st.vars)
            val = _eval_pipeline(st, dot, pipe)
            if truthy(val):
                _exec_list(st, val if kind == "with" else dot, body)
            elif else_body is not None:
                _exec_list(st, dot, else_body)
            del st.vars[mark:]
        elif kind == "range":
            _, pipe, body, else_body = node
            mark = len(st.vars)
            _, decl, op, cmds = pipe
            val = _MISSING
            for cmd in cmds:
                val = _eval_command(st, dot, cmd, val)
            pairs = _iter_range(val)
            if not pairs:
                if else_body is not None:
                    _exec_list(st, dot, else_body)
            else:
                for k, v in pairs:
                    inner = len(st.vars)
                    if len(decl) == 1:
                        st.vars.append((decl[0], v))
                    elif len(decl) == 2:
                        st.vars.append((decl[0], k))
                        st.vars.append((decl[1], v))
                    try:
                        _exec_list(st, v, body)
                    except _Continue:
                        pass
                    except _Break:
                        del st.vars[inner:]
                        break
                    del st.vars[inner:]
            del st.vars[mark:]
        elif kind == "template":
            _, name, pipe = node
            src = TEMPLATES.get(name)
            if src is None:
                raise TemplateError('no such template "%s"' % name)
            val = None if pipe is None else _eval_pipeline(st, dot, pipe)
            if st.depth >= _MAX_TEMPLATE_DEPTH:
                raise TemplateError("template %s: exceeded maximum template depth" % name)
            sub_nodes = _parse(prepare(src), st.funcs)
            sub = _State(val, st.funcs)
            sub.depth = st.depth + 1
            try:
                _exec_list(sub, val, sub_nodes)
            except (_Break, _Continue):
                raise TemplateError("break/continue outside range")
            st.out.append("".join(sub.out))
        elif kind == "break":
            raise _Break()
        elif kind == "continue":
            raise _Continue()


def prepare(source):
    """Apply hmock's whitespace normalisation."""
    return source.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")


def render(source, data, funcs=None):
    allf = dict(BUILTINS)
    if funcs:
        allf.update(funcs)
    try:
        nodes = _parse(prepare(source), allf)
        st = _State(data, allf)
        _exec_list(st, data, nodes)
    except (_Break, _Continue):
        raise TemplateError("break/continue outside range")
    except RecursionError:
        raise TemplateError("template too deeply nested")
    return "".join(st.out)
