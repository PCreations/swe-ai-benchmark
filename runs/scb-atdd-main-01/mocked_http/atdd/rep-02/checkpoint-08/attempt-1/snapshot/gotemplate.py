"""A Python implementation of a subset of Go's text/template plus sprig-like functions."""

import base64
import html as _html
import json
import math
import os
import re
import urllib.parse
import uuid


class TemplateError(Exception):
    pass


_NOVAL = object()


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------

def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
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
        return fmt_float(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(fmt_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "map[" + " ".join(f"{fmt_value(k)}:{fmt_value(v[k])}" for k in sorted(v, key=str)) + "]"
    if hasattr(v, "go_string"):
        return v.go_string()
    return str(v)


def fmt_float(f):
    if math.isinf(f):
        return "+Inf" if f > 0 else "-Inf"
    if math.isnan(f):
        return "NaN"
    if f == int(f) and abs(f) < 1e21:
        return str(int(f))
    r = repr(f)
    if "e" in r:
        mant, exp = r.split("e")
        sign = "-" if exp.startswith("-") else "+"
        exp = exp.lstrip("+-").rjust(2, "0")
        return f"{mant}e{sign}{exp}"
    return r


def to_int(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        try:
            return int(v.strip(), 0)
        except ValueError:
            try:
                return int(float(v))
            except ValueError:
                return 0
    return 0


def to_number(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, (int, float)):
        return v
    return to_int(v)


def go_quote(s):
    return json.dumps(s, ensure_ascii=False)


# ---------------------------------------------------------------------------
# printf
# ---------------------------------------------------------------------------

_FMT_RE = re.compile(r"%([-+# 0]*)(\*|\d+)?(?:\.(\*|\d+)?)?([a-zA-Z%])")


def go_sprintf(fmt, *args):
    fmt = fmt_value(fmt)
    out = []
    pos = 0
    ai = 0
    args = list(args)
    for m in _FMT_RE.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        flags, width, prec, verb = m.group(1), m.group(2), m.group(3), m.group(4)
        if verb == "%":
            out.append("%")
            continue
        if width == "*":
            width = str(to_int(args[ai])) if ai < len(args) else ""
            ai += 1
        if prec == "*":
            prec = str(to_int(args[ai])) if ai < len(args) else ""
            ai += 1
        if ai >= len(args):
            out.append(f"%!{verb}(MISSING)")
            continue
        a = args[ai]
        ai += 1
        spec = flags + (width or "") + ("." + prec if prec is not None and m.group(0).find(".") >= 0 else "")
        out.append(_fmt_one(spec, verb, a))
    out.append(fmt[pos:])
    if ai < len(args):
        out.append("%!(EXTRA " + ", ".join(f"{type(a).__name__}={fmt_value(a)}" for a in args[ai:]) + ")")
    return "".join(out)


def _fmt_one(spec, verb, a):
    try:
        if verb in "vs":
            s = fmt_value(a)
            if verb == "v" and isinstance(a, str) and "#" in spec:
                s = go_quote(a)
            return ("%" + spec.replace("#", "").replace("0", "", 1 if spec.startswith("0") else 0) + "s") % s if spec else s
        if verb == "q":
            return ("%" + spec + "s") % go_quote(fmt_value(a))
        if verb == "t":
            return ("%" + spec + "s") % fmt_value(bool(a) if not isinstance(a, bool) else a)
        if verb == "d":
            if isinstance(a, (int, float)) and not isinstance(a, bool):
                return ("%" + spec + "d") % int(a)
            return f"%!d({type(a).__name__}={fmt_value(a)})"
        if verb in "xXob":
            if isinstance(a, str):
                h = a.encode().hex()
                return h.upper() if verb == "X" else h
            if verb == "b":
                return format(int(a), "b")
            return ("%" + spec + verb) % int(a)
        if verb in "feEgG":
            return ("%" + spec + verb) % float(a)
        if verb == "c":
            return chr(int(a))
        if verb == "T":
            return type(a).__name__
    except (TypeError, ValueError):
        pass
    return f"%!{verb}({fmt_value(a)})"


def go_sprint(*args):
    out = []
    for i, a in enumerate(args):
        if i > 0 and not isinstance(a, str) and not isinstance(args[i - 1], str):
            out.append(" ")
        out.append(fmt_value(a))
    return "".join(out)


def go_sprintln(*args):
    return " ".join(fmt_value(a) for a in args) + "\n"


# ---------------------------------------------------------------------------
# Functions
# ---------------------------------------------------------------------------

def _eq(a, *bs):
    if not bs:
        raise TemplateError("missing argument for comparison")
    for b in bs:
        if _basic_eq(a, b):
            return True
    return False


def _basic_eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if a is None or b is None:
        return a is b
    if type(a) is not type(b) and not (isinstance(a, str) and isinstance(b, str)):
        raise TemplateError("incompatible types for comparison")
    return a == b


def _cmp(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return (a > b) - (a < b)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    raise TemplateError("incompatible types for comparison")


def _and(*args):
    if not args:
        raise TemplateError("wrong number of args for and")
    for a in args:
        if not truthy(a):
            return a
    return args[-1]


def _or(*args):
    if not args:
        raise TemplateError("wrong number of args for or")
    for a in args:
        if truthy(a):
            return a
    return args[-1]


def _html_escape(*args):
    s = go_sprint(*args)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;").replace("\x00", "�"))


def _js_escape(*args):
    s = go_sprint(*args)
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "'":
            out.append("\\'")
        elif ch == '"':
            out.append("\\\"")
        elif ch == "<":
            out.append("\\u003C")
        elif ch == ">":
            out.append("\\u003E")
        elif ch == "&":
            out.append("\\u0026")
        elif ch == "=":
            out.append("\\u003D")
        elif ord(ch) < 0x20:
            out.append("\\u%04X" % ord(ch))
        else:
            out.append(ch)
    return "".join(out)


def _urlquery(*args):
    return urllib.parse.quote_plus(go_sprint(*args), safe="")


def _len(v):
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v.encode() if isinstance(v, str) else v)
    raise TemplateError(f"len of type {type(v).__name__}")


def _index(v, *keys):
    for k in keys:
        if isinstance(v, (list, tuple, str)):
            i = to_int(k)
            if i < 0 or i >= len(v):
                raise TemplateError(f"index out of range: {i}")
            v = v[i]
        elif isinstance(v, dict):
            v = v.get(k)
        elif v is None:
            raise TemplateError("index of untyped nil")
        else:
            raise TemplateError(f"can't index item of type {type(v).__name__}")
    return v


def _call(fn, *args):
    if not callable(fn):
        raise TemplateError("call of non-function")
    return fn(*args)


def _title(s):
    s = fmt_value(s)
    out = []
    prev_sep = True
    for ch in s:
        if prev_sep and ch.isalpha():
            out.append(ch.upper())
        else:
            out.append(ch)
        prev_sep = not (ch.isalnum() or ch == "_")
    return "".join(out)


def _empty(v):
    return not truthy(v)


def _default(d, *given):
    if not given or _empty(given[0]):
        return d
    return given[0]


def _coalesce(*vals):
    for v in vals:
        if not _empty(v):
            return v
    return None


def _ternary(t, f, cond):
    return t if truthy(cond) else f


def _b64dec(s):
    try:
        return base64.b64decode(fmt_value(s).encode(), validate=False).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        return str(e)


def _join(sep, v):
    if isinstance(v, (list, tuple)):
        return fmt_value(sep).join(fmt_value(x) for x in v)
    if isinstance(v, str):
        return v
    return fmt_value(v)


def _split(sep, s):
    parts = fmt_value(s).split(fmt_value(sep)) if sep != "" else list(fmt_value(s))
    return {f"_{i}": p for i, p in enumerate(parts)}


def _split_list(sep, s):
    sep = fmt_value(sep)
    s = fmt_value(s)
    return s.split(sep) if sep != "" else list(s)


def _div(a, b):
    a, b = to_int(a), to_int(b)
    if b == 0:
        raise TemplateError("integer divide by zero")
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _mod(a, b):
    a, b = to_int(a), to_int(b)
    if b == 0:
        raise TemplateError("integer divide by zero")
    return int(math.fmod(a, b))


FUNCS = {
    # builtins
    "eq": _eq,
    "ne": lambda a, b: not _basic_eq(a, b),
    "lt": lambda a, b: _cmp(a, b) < 0,
    "le": lambda a, b: _cmp(a, b) <= 0,
    "gt": lambda a, b: _cmp(a, b) > 0,
    "ge": lambda a, b: _cmp(a, b) >= 0,
    "and": _and,
    "or": _or,
    "not": lambda a: not truthy(a),
    "print": go_sprint,
    "printf": go_sprintf,
    "println": go_sprintln,
    "html": _html_escape,
    "js": _js_escape,
    "urlquery": _urlquery,
    "len": _len,
    "index": _index,
    "call": _call,
    # strings
    "contains": lambda sub, s: fmt_value(sub) in fmt_value(s),
    "hasPrefix": lambda p, s: fmt_value(s).startswith(fmt_value(p)),
    "hasSuffix": lambda p, s: fmt_value(s).endswith(fmt_value(p)),
    "replace": lambda old, new, s: fmt_value(s).replace(fmt_value(old), fmt_value(new)),
    "trim": lambda s: fmt_value(s).strip(),
    "upper": lambda s: fmt_value(s).upper(),
    "lower": lambda s: fmt_value(s).lower(),
    "title": _title,
    "split": _split,
    "splitList": _split_list,
    "join": _join,
    "repeat": lambda n, s: fmt_value(s) * max(0, to_int(n)),
    "nospace": lambda s: re.sub(r"\s+", "", fmt_value(s)),
    "toString": fmt_value,
    # defaults
    "default": _default,
    "empty": _empty,
    "coalesce": _coalesce,
    "ternary": _ternary,
    # encoding
    "b64enc": lambda s: base64.b64encode(fmt_value(s).encode()).decode(),
    "b64dec": _b64dec,
    # env
    "env": lambda name: os.environ.get(fmt_value(name), ""),
    # math
    "add": lambda *a: sum(to_int(x) for x in a),
    "add1": lambda a: to_int(a) + 1,
    "sub": lambda a, b: to_int(a) - to_int(b),
    "mul": lambda a, *b: math.prod([to_int(a)] + [to_int(x) for x in b]),
    "div": _div,
    "mod": _mod,
    "max": lambda a, *b: max([to_int(a)] + [to_int(x) for x in b]),
    "min": lambda a, *b: min([to_int(a)] + [to_int(x) for x in b]),
    # uuid
    "uuidv4": lambda: str(uuid.uuid4()),
}


# ---------------------------------------------------------------------------
# Lexer for action contents
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>"(?:[^"\\]|\\.)*")
  | (?P<raw>`[^`]*`)
  | (?P<char>'(?:[^'\\]|\\.)+')
  | (?P<decl>:=)
  | (?P<assign>=)
  | (?P<pipe>\|)
  | (?P<lparen>\()
  | (?P<rparen>\))
  | (?P<comma>,)
  | (?P<num>[-+]?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][-+]?\d+)?))
  | (?P<field>\.[A-Za-z_][A-Za-z0-9_]*)
  | (?P<dot>\.)
  | (?P<var>\$[A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
""", re.VERBOSE)


class Tok:
    __slots__ = ("kind", "val", "space_before")

    def __init__(self, kind, val, space_before):
        self.kind = kind
        self.val = val
        self.space_before = space_before

    def __repr__(self):
        return f"Tok({self.kind},{self.val!r})"


def lex_action(s):
    toks = []
    pos = 0
    space = True
    while pos < len(s):
        m = _TOKEN_RE.match(s, pos)
        if not m:
            raise TemplateError(f"unexpected character {s[pos]!r} in action")
        kind = m.lastgroup
        val = m.group(kind)
        pos = m.end()
        if kind == "ws":
            space = True
            continue
        toks.append(Tok(kind, val, space))
        space = False
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Text:
    def __init__(self, s):
        self.s = s


class Action:
    def __init__(self, pipe):
        self.pipe = pipe


class If:
    def __init__(self, pipe, body, else_body):
        self.pipe, self.body, self.else_body = pipe, body, else_body


class With(If):
    pass


class Range:
    def __init__(self, pipe, body, else_body):
        self.pipe, self.body, self.else_body = pipe, body, else_body


class Break:
    pass


class Continue:
    pass


class Pipeline:
    def __init__(self, decls, is_assign, cmds):
        self.decls, self.is_assign, self.cmds = decls, is_assign, cmds


class Command:
    def __init__(self, args):
        self.args = args


# operand nodes
class Lit:
    def __init__(self, v):
        self.v = v


class Ident:
    def __init__(self, name):
        self.name = name


class DotNode:
    pass


class FieldChain:
    """base (node or None meaning dot) followed by field names."""

    def __init__(self, base, names):
        self.base, self.names = base, names


class VarNode:
    def __init__(self, name):
        self.name = name


class ParenNode:
    def __init__(self, pipe):
        self.pipe = pipe


class TemplateCall:
    def __init__(self, name, pipe):
        self.name, self.pipe = name, pipe


# Registry of named templates usable via {{template "name" pipeline}}.
TEMPLATES = {}
MAX_TEMPLATE_DEPTH = 100


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

def _split_template(src):
    """Yield ('text', s) and ('action', s) items honoring trim markers."""
    items = []
    pos = 0
    n = len(src)
    while True:
        start = src.find("{{", pos)
        if start < 0:
            items.append(["text", src[pos:]])
            break
        text = src[pos:start]
        i = start + 2
        if i + 1 < n + 1 and src.startswith("-", i) and (i + 1 < n and src[i + 1] in " \t\r\n"):
            text = text.rstrip(" \t\r\n")
            i += 1
        items.append(["text", text])
        # scan to closing }}
        j = i
        quote = None
        while j < n:
            c = src[j]
            if quote:
                if quote == '"' and c == "\\":
                    j += 2
                    continue
                if quote == "'" and c == "\\":
                    j += 2
                    continue
                if c == quote:
                    quote = None
                j += 1
                continue
            if c in "\"`'":
                quote = c
                j += 1
                continue
            if src.startswith("/*", j):
                k = src.find("*/", j + 2)
                if k < 0:
                    raise TemplateError("unclosed comment")
                j = k + 2
                continue
            if src.startswith("}}", j):
                break
            j += 1
        else:
            raise TemplateError("unclosed action")
        body = src[i:j]
        pos = j + 2
        trim_right = False
        if body.endswith("-") and len(body) >= 2 and body[-2] in " \t\r\n":
            body = body[:-1]
            trim_right = True
        items.append(["action", body])
        if trim_right:
            # strip leading whitespace of following text
            while pos < n and src[pos] in " \t\r\n":
                pos += 1
    return items


class _Parser:
    def __init__(self, src):
        self.items = _split_template(src)
        self.i = 0

    def parse(self):
        nodes, term = self.parse_list()
        if term is not None:
            raise TemplateError(f"unexpected {{{{{term[0]}}}}}")
        return nodes

    def parse_list(self):
        """Parse until end/else; returns (nodes, terminator) where terminator is
        None at EOF or (keyword, toks)."""
        nodes = []
        while self.i < len(self.items):
            kind, val = self.items[self.i]
            self.i += 1
            if kind == "text":
                if val:
                    nodes.append(Text(val))
                continue
            stripped = val.strip()
            if stripped.startswith("/*"):
                continue
            toks = lex_action(val)
            if not toks:
                raise TemplateError("missing value for command")
            t0 = toks[0]
            if t0.kind == "ident":
                kw = t0.val
                if kw in ("end", "else"):
                    return nodes, (kw, toks[1:])
                if kw in ("if", "with"):
                    nodes.append(self.parse_if(toks[1:], With if kw == "with" else If))
                    continue
                if kw == "range":
                    nodes.append(self.parse_range(toks[1:]))
                    continue
                if kw == "break":
                    nodes.append(Break())
                    continue
                if kw == "continue":
                    nodes.append(Continue())
                    continue
                if kw == "template":
                    nodes.append(self.parse_template_call(toks[1:]))
                    continue
                if kw in ("define", "block"):
                    raise TemplateError(f"{kw} is not supported")
            nodes.append(Action(_PipeParser(toks).parse_pipeline(allow_decl=True)))
        return nodes, None

    def parse_if(self, toks, cls):
        pipe = _PipeParser(toks).parse_pipeline(allow_decl=True)
        body, term = self.parse_list()
        if term is None:
            raise TemplateError("unexpected EOF")
        else_body = []
        if term[0] == "else":
            rest = term[1]
            if rest and rest[0].kind == "ident" and rest[0].val in ("if", "with"):
                sub_cls = With if rest[0].val == "with" else If
                else_body = [self.parse_if(rest[1:], sub_cls)]
                return cls(pipe, body, else_body)
            if rest:
                raise TemplateError("unexpected tokens after else")
            else_body, term = self.parse_list()
            if term is None or term[0] != "end":
                raise TemplateError("expected end")
        return cls(pipe, body, else_body)

    def parse_template_call(self, toks):
        if not toks or toks[0].kind not in ("str", "raw"):
            raise TemplateError("template: expected template name string")
        t = toks[0]
        name = _unquote(t.val) if t.kind == "str" else t.val[1:-1]
        pipe = None
        if len(toks) > 1:
            pipe = _PipeParser(toks[1:]).parse_pipeline(allow_decl=False)
        return TemplateCall(name, pipe)

    def parse_range(self, toks):
        pipe = _PipeParser(toks).parse_pipeline(allow_decl=True, allow_two=True)
        body, term = self.parse_list()
        if term is None:
            raise TemplateError("unexpected EOF")
        else_body = []
        if term[0] == "else":
            if term[1]:
                raise TemplateError("unexpected tokens after else")
            else_body, term = self.parse_list()
            if term is None or term[0] != "end":
                raise TemplateError("expected end")
        return Range(pipe, body, else_body)


class _PipeParser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, off=0):
        j = self.i + off
        return self.toks[j] if j < len(self.toks) else None

    def next(self):
        t = self.peek()
        self.i += 1
        return t

    def parse_pipeline(self, allow_decl=False, allow_two=False, end_kind=None):
        decls = []
        is_assign = False
        if allow_decl:
            t0, t1 = self.peek(), self.peek(1)
            if t0 and t0.kind == "var" and t1 is not None:
                if t1.kind in ("decl", "assign"):
                    decls = [t0.val]
                    is_assign = t1.kind == "assign"
                    self.i += 2
                elif allow_two and t1.kind == "comma":
                    t2, t3 = self.peek(2), self.peek(3)
                    if t2 and t2.kind == "var" and t3 and t3.kind in ("decl", "assign"):
                        decls = [t0.val, t2.val]
                        is_assign = t3.kind == "assign"
                        self.i += 4
        cmds = []
        while True:
            args = []
            while True:
                t = self.peek()
                if t is None or t.kind == "pipe" or (end_kind and t.kind == end_kind):
                    break
                args.append(self.parse_operand())
            if not args:
                raise TemplateError("missing value for command")
            cmds.append(Command(args))
            t = self.peek()
            if t is not None and t.kind == "pipe":
                self.i += 1
                continue
            break
        if end_kind:
            t = self.next()
            if t is None or t.kind != end_kind:
                raise TemplateError("unclosed left paren")
        elif self.peek() is not None:
            raise TemplateError(f"unexpected {self.peek().val!r}")
        return Pipeline(decls, is_assign, cmds)

    def parse_operand(self):
        t = self.next()
        k = t.kind
        if k == "str":
            node = Lit(_unquote(t.val))
        elif k == "raw":
            node = Lit(t.val[1:-1])
        elif k == "char":
            node = Lit(ord(_unquote('"' + t.val[1:-1] + '"')))
        elif k == "num":
            node = Lit(_parse_num(t.val))
        elif k == "field":
            names = [t.val[1:]]
            while self._adjacent_field():
                names.append(self.next().val[1:])
            return FieldChain(None, names)
        elif k == "dot":
            node = DotNode()
        elif k == "var":
            node = VarNode(t.val)
        elif k == "lparen":
            node = ParenNode(self.parse_pipeline(end_kind="rparen"))
        elif k == "ident":
            if t.val == "true":
                node = Lit(True)
            elif t.val == "false":
                node = Lit(False)
            elif t.val == "nil":
                node = Lit(None)
            else:
                if t.val not in FUNCS:
                    raise TemplateError(f'function "{t.val}" not defined')
                return Ident(t.val)
        else:
            raise TemplateError(f"unexpected {t.val!r} in operand")
        if self._adjacent_field():
            names = []
            while self._adjacent_field():
                names.append(self.next().val[1:])
            return FieldChain(node, names)
        return node

    def _adjacent_field(self):
        t = self.peek()
        return t is not None and t.kind == "field" and not t.space_before


def _unquote(s):
    try:
        return json.loads(s)
    except ValueError:
        body = s[1:-1]
        return body.encode("utf-8").decode("unicode_escape")


def _parse_num(s):
    s2 = s.replace("_", "")
    try:
        return int(s2, 0)
    except ValueError:
        pass
    try:
        return float(s2)
    except ValueError:
        raise TemplateError(f"bad number syntax: {s}")


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class _BreakEx(Exception):
    pass


class _ContinueEx(Exception):
    pass


class _State:
    def __init__(self, root):
        self.vars = [{"$": root}]
        self.out = []
        self.depth = 0

    def push(self):
        self.vars.append({})

    def pop(self):
        self.vars.pop()

    def lookup(self, name):
        for scope in reversed(self.vars):
            if name in scope:
                return scope[name]
        raise TemplateError(f"undefined variable: {name}")

    def declare(self, name, v):
        self.vars[-1][name] = v

    def assign(self, name, v):
        for scope in reversed(self.vars):
            if name in scope:
                scope[name] = v
                return
        raise TemplateError(f"undefined variable: {name}")


def get_field(obj, name, args, has_args):
    if isinstance(obj, dict):
        if name in obj:
            v = obj[name]
            if has_args:
                if callable(v):
                    return v(*args)
                raise TemplateError(f"{name} is not a method but has arguments")
            return v
        raise TemplateError(f"map has no entry for key {name!r}")
    if obj is None:
        raise TemplateError(f"nil pointer evaluating .{name}")
    exposed = getattr(obj, "template_fields", None)
    if exposed is not None and name in exposed:
        attr = getattr(obj, name)
        if callable(attr):
            return attr(*args)
        if has_args:
            raise TemplateError(f"{name} is not a method but has arguments")
        return attr
    raise TemplateError(f"can't evaluate field {name} in type {type(obj).__name__}")


class Template:
    def __init__(self, src, normalize_whitespace=True):
        self.src = src
        if normalize_whitespace:
            src = src.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
        self.nodes = _Parser(src).parse()

    def render(self, data):
        st = _State(data)
        self._exec_list(self.nodes, data, st)
        return "".join(st.out)

    # -- execution
    def _exec_list(self, nodes, dot, st):
        for n in nodes:
            self._exec(n, dot, st)

    def _exec(self, n, dot, st):
        if isinstance(n, Text):
            st.out.append(n.s)
        elif isinstance(n, Action):
            v = self._eval_pipe(n.pipe, dot, st)
            if not n.pipe.decls:
                st.out.append(fmt_value(v))
        elif isinstance(n, If):
            st.push()
            try:
                v = self._eval_pipe(n.pipe, dot, st)
                if truthy(v):
                    self._exec_list(n.body, v if isinstance(n, With) else dot, st)
                else:
                    self._exec_list(n.else_body, dot, st)
            finally:
                st.pop()
        elif isinstance(n, Range):
            self._exec_range(n, dot, st)
        elif isinstance(n, TemplateCall):
            tpl = TEMPLATES.get(n.name)
            if tpl is None:
                raise TemplateError(f"no such template {n.name!r}")
            data = None if n.pipe is None else self._eval_pipe(n.pipe, dot, st)
            if st.depth >= MAX_TEMPLATE_DEPTH:
                raise TemplateError(f"template {n.name!r}: exceeded maximum template depth")
            sub = _State(data)
            sub.out = st.out
            sub.depth = st.depth + 1
            tpl._exec_list(tpl.nodes, data, sub)
        elif isinstance(n, Break):
            raise _BreakEx()
        elif isinstance(n, Continue):
            raise _ContinueEx()

    def _exec_range(self, n, dot, st):
        st.push()
        try:
            pipe = n.pipe
            v = self._eval_pipe(Pipeline([], False, pipe.cmds), dot, st)
            if isinstance(v, dict):
                items = [(k, v[k]) for k in sorted(v, key=str)]
            elif isinstance(v, (list, tuple)):
                items = list(enumerate(v))
            elif isinstance(v, str):
                items = list(enumerate(v))
            elif isinstance(v, int) and not isinstance(v, bool):
                items = [(i, i) for i in range(v)]
            elif v is None:
                items = []
            else:
                raise TemplateError(f"range can't iterate over {fmt_value(v)}")
            if not items:
                self._exec_list(n.else_body, dot, st)
                return
            for k, elem in items:
                st.push()
                try:
                    if len(pipe.decls) == 1:
                        self._set_var(st, pipe.decls[0], elem, pipe.is_assign)
                    elif len(pipe.decls) == 2:
                        self._set_var(st, pipe.decls[0], k, pipe.is_assign)
                        self._set_var(st, pipe.decls[1], elem, pipe.is_assign)
                    try:
                        self._exec_list(n.body, elem, st)
                    except _ContinueEx:
                        pass
                except _BreakEx:
                    break
                finally:
                    st.pop()
        finally:
            st.pop()

    @staticmethod
    def _set_var(st, name, v, is_assign):
        if is_assign:
            st.assign(name, v)
        else:
            st.declare(name, v)

    def _eval_pipe(self, pipe, dot, st):
        val = _NOVAL
        for cmd in pipe.cmds:
            val = self._eval_cmd(cmd, dot, st, val)
        for name in pipe.decls:
            self._set_var(st, name, val, pipe.is_assign)
        return val

    def _eval_cmd(self, cmd, dot, st, final):
        first = cmd.args[0]
        rest = cmd.args[1:]
        if isinstance(first, Ident):
            fn = FUNCS[first.name]
            args = [self._eval_arg(a, dot, st) for a in rest]
            if final is not _NOVAL:
                args.append(final)
            try:
                return fn(*args)
            except TemplateError:
                raise
            except TypeError as e:
                raise TemplateError(f"error calling {first.name}: {e}")
            except Exception as e:  # noqa: BLE001
                raise TemplateError(f"error calling {first.name}: {e}")
        if isinstance(first, FieldChain):
            args = [self._eval_arg(a, dot, st) for a in rest]
            if final is not _NOVAL:
                args.append(final)
            return self._eval_chain(first, dot, st, args, bool(rest) or final is not _NOVAL)
        if rest or final is not _NOVAL:
            raise TemplateError("can't give argument to non-function")
        return self._eval_arg(first, dot, st)

    def _eval_chain(self, node, dot, st, args, has_args):
        base = dot if node.base is None else self._eval_arg(node.base, dot, st)
        names = node.names
        for nm in names[:-1]:
            base = get_field(base, nm, [], False)
        return get_field(base, names[-1], args, has_args)

    def _eval_arg(self, a, dot, st):
        if isinstance(a, Lit):
            return a.v
        if isinstance(a, DotNode):
            return dot
        if isinstance(a, VarNode):
            return st.lookup(a.name)
        if isinstance(a, ParenNode):
            return self._eval_pipe(a.pipe, dot, st)
        if isinstance(a, FieldChain):
            return self._eval_chain(a, dot, st, [], False)
        if isinstance(a, Ident):
            fn = FUNCS[a.name]
            try:
                return fn()
            except TypeError as e:
                raise TemplateError(f"error calling {a.name}: {e}")
        raise TemplateError("bad operand")


def render(src, data):
    return Template(src).render(data)
