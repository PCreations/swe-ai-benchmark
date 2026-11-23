"""A Python implementation of a useful subset of Go's text/template language,
plus a selection of Sprig helper functions."""
import base64
import html as _html
import math
import os
import re
import urllib.parse
import uuid


class TemplateError(Exception):
    pass


# ---------------------------------------------------------------------------
# Value formatting / helpers
# ---------------------------------------------------------------------------

def _fmt_float(f):
    if math.isinf(f):
        return "+Inf" if f > 0 else "-Inf"
    if math.isnan(f):
        return "NaN"
    if f == int(f) and abs(f) < 1e21:
        return str(int(f))
    r = repr(f)
    if "e" in r:
        mant, exp = r.split("e")
        sign = exp[0] if exp[0] in "+-" else "+"
        exp = exp.lstrip("+-").rjust(2, "0")
        return "%se%s%s" % (mant, sign, exp)
    return r


def to_str(v):
    if v is None:
        return "<no value>"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return _fmt_float(v)
    if isinstance(v, (list, tuple)):
        return "[" + " ".join(to_str(x) for x in v) + "]"
    if isinstance(v, dict):
        return "map[" + " ".join("%s:%s" % (to_str(k), to_str(v[k])) for k in sorted(v, key=str)) + "]"
    return str(v)


def truth(v):
    if v is None or v is False:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) > 0
    return True


def to_int(v):
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        try:
            return int(v.strip())
        except ValueError:
            try:
                return int(float(v.strip()))
            except ValueError:
                return 0
    return 0


# ---------------------------------------------------------------------------
# printf
# ---------------------------------------------------------------------------

_FMT_RE = re.compile(r"%([-+# 0]*)(\d+|\*)?(?:\.(\d+|\*))?([a-zA-Z%])")


def go_sprintf(fmt, *args):
    args = list(args)
    out = []
    pos = 0
    ai = 0
    for m in _FMT_RE.finditer(fmt):
        out.append(fmt[pos:m.start()])
        pos = m.end()
        flags, width, prec, verb = m.groups()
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
            out.append("%!" + verb + "(MISSING)")
            continue
        a = args[ai]
        ai += 1
        spec = flags.replace("#", "") + (width or "")
        try:
            if verb in "vs":
                s = to_str(a)
                if prec:
                    s = s[: int(prec)]
                out.append(("%" + spec + "s") % s)
            elif verb == "d":
                if isinstance(a, (int, float)) and not isinstance(a, bool):
                    out.append(("%" + spec + "d") % int(a))
                else:
                    out.append("%!d(" + type(a).__name__ + "=" + to_str(a) + ")")
            elif verb in "fFeEgG":
                p = ("." + prec) if prec is not None else ("" if verb in "gG" else ".6")
                out.append(("%" + spec + p + verb) % float(a))
            elif verb == "t":
                out.append(("%" + spec + "s") % to_str(a))
            elif verb == "q":
                s = to_str(a)
                out.append(('"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'))
            elif verb in "xX":
                if isinstance(a, str):
                    s = a.encode().hex()
                    out.append(s.upper() if verb == "X" else s)
                else:
                    out.append(("%" + spec + verb) % int(a))
            elif verb == "o":
                out.append(("%" + spec + "o") % int(a))
            elif verb == "b":
                out.append(format(int(a), "b"))
            elif verb == "c":
                out.append(chr(int(a)))
            elif verb == "T":
                out.append(type(a).__name__)
            else:
                out.append("%!" + verb + "(" + to_str(a) + ")")
        except (TypeError, ValueError):
            out.append("%!" + verb + "(" + to_str(a) + ")")
    out.append(fmt[pos:])
    if ai < len(args):
        out.append("%!(EXTRA " + ", ".join(to_str(a) for a in args[ai:]) + ")")
    return "".join(out)


def go_sprint(*args):
    out = []
    prev_str = True
    for i, a in enumerate(args):
        is_str = isinstance(a, str)
        if i > 0 and not is_str and not prev_str:
            out.append(" ")
        out.append(to_str(a))
        prev_str = is_str
    return "".join(out)


def go_sprintln(*args):
    return " ".join(to_str(a) for a in args) + "\n"


# ---------------------------------------------------------------------------
# Builtin + sprig functions
# ---------------------------------------------------------------------------

def _eq(a, *bs):
    if not bs:
        raise TemplateError("missing argument for comparison")
    return any(_cmp_eq(a, b) for b in bs)


def _cmp_eq(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        if isinstance(a, bool) or isinstance(b, bool):
            raise TemplateError("incompatible types for comparison")
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num):
        return a == b
    if a is None or b is None:
        return a is b
    if type(a) != type(b) and not (isinstance(a, str) and isinstance(b, str)):
        raise TemplateError("incompatible types for comparison")
    return a == b


def _ordered(a, b):
    num = (int, float)
    if isinstance(a, num) and isinstance(b, num) and not isinstance(a, bool) and not isinstance(b, bool):
        return a, b
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    raise TemplateError("incompatible types for comparison")


def _lt(a, b):
    a, b = _ordered(a, b)
    return a < b


def _le(a, b):
    a, b = _ordered(a, b)
    return a <= b


def _and(*args):
    v = None
    for v in args:
        if not truth(v):
            return v
    return v


def _or(*args):
    v = None
    for v in args:
        if truth(v):
            return v
    return v


def _len(v):
    if v is None or isinstance(v, (int, float, bool)):
        raise TemplateError("len of type %s" % type(v).__name__)
    if isinstance(v, str):
        return len(v.encode("utf-8"))
    return len(v)


def _index(item, *keys):
    for k in keys:
        try:
            if isinstance(item, dict):
                item = item.get(k)
            elif isinstance(item, (list, tuple, str)):
                item = item[to_int(k)] if isinstance(item, (list, tuple)) else item.encode()[to_int(k)]
            elif hasattr(item, "template_index"):
                # Map-like context objects (e.g. HTTP headers, URL query values).
                item = item.template_index(k)
            else:
                raise TemplateError("can't index item of type %s" % type(item).__name__)
        except IndexError:
            raise TemplateError("index out of range: %s" % k)
    return item


def _call(fn, *args):
    if not callable(fn):
        raise TemplateError("non-function in call")
    return fn(*args)


def _js(s):
    s = to_str(s)
    rep = {"\\": "\\\\", "'": "\\'", '"': "\\\"", "<": "\\u003C", ">": "\\u003E",
           "&": "\\u0026", "=": "\\u003D", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return "".join(rep.get(c, c) for c in s)


def _html_escape(*args):
    s = go_sprint(*args)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;").replace("\x00", "�"))


def _title(s):
    return re.sub(r"(^|[^\w])(\w)", lambda m: m.group(1) + m.group(2).upper(), to_str(s))


def _split(sep, s):
    return {"_%d" % i: p for i, p in enumerate(to_str(s).split(sep))}


def _split_list(sep, s):
    s = to_str(s)
    if sep == "":
        return list(s)
    return s.split(sep)


def _join(sep, v):
    if isinstance(v, (list, tuple)):
        return sep.join(to_str(x) for x in v)
    return to_str(v)


def _empty(v):
    return not truth(v)


def _default(d, *given):
    if not given:
        return d
    g = given[0]
    return g if truth(g) else d


def _coalesce(*args):
    for a in args:
        if truth(a):
            return a
    return None


def _ternary(vt, vf, cond):
    return vt if truth(cond) else vf


def _b64dec(s):
    try:
        return base64.b64decode(to_str(s), validate=False).decode("utf-8", "replace")
    except Exception as e:
        return str(e)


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
    return a - _div(a, b) * b


FUNCS = {
    "eq": _eq,
    "ne": lambda a, b: not _cmp_eq(a, b),
    "lt": _lt,
    "le": _le,
    "gt": lambda a, b: not _le(a, b),
    "ge": lambda a, b: not _lt(a, b),
    "and": _and,
    "or": _or,
    "not": lambda v: not truth(v),
    "print": go_sprint,
    "printf": lambda fmt, *a: go_sprintf(to_str(fmt), *a),
    "println": go_sprintln,
    "html": _html_escape,
    "js": lambda *a: _js(go_sprint(*a)),
    "urlquery": lambda *a: urllib.parse.quote_plus(go_sprint(*a)),
    "len": _len,
    "index": _index,
    "call": _call,
    # sprig: strings
    "contains": lambda sub, s: to_str(sub) in to_str(s),
    "hasPrefix": lambda p, s: to_str(s).startswith(to_str(p)),
    "hasSuffix": lambda p, s: to_str(s).endswith(to_str(p)),
    "replace": lambda old, new, s: to_str(s).replace(to_str(old), to_str(new)),
    "trim": lambda s: to_str(s).strip(),
    "upper": lambda s: to_str(s).upper(),
    "lower": lambda s: to_str(s).lower(),
    "title": _title,
    "split": _split,
    "splitList": _split_list,
    "join": _join,
    "repeat": lambda n, s: to_str(s) * max(0, to_int(n)),
    "nospace": lambda s: re.sub(r"\s+", "", to_str(s)),
    "toString": to_str,
    # sprig: defaults
    "default": _default,
    "empty": _empty,
    "coalesce": _coalesce,
    "ternary": _ternary,
    # sprig: encoding
    "b64enc": lambda s: base64.b64encode(to_str(s).encode("utf-8")).decode("ascii"),
    "b64dec": _b64dec,
    # sprig: env
    "env": lambda name: os.environ.get(to_str(name), ""),
    # sprig: math
    "add": lambda *a: sum(to_int(x) for x in a),
    "sub": lambda a, b: to_int(a) - to_int(b),
    "mul": lambda *a: math.prod(to_int(x) for x in a),
    "div": _div,
    "mod": _mod,
    "max": lambda a, *rest: max([to_int(a)] + [to_int(x) for x in rest]),
    "min": lambda a, *rest: min([to_int(a)] + [to_int(x) for x in rest]),
    # sprig: uuid
    "uuidv4": lambda: str(uuid.uuid4()),
}


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"[+-]?(0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|(\d[\d_]*)?\.?\d[\d_]*([eE][+-]?\d+)?)")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _lex_action(src, i):
    """Lex tokens of an action starting at src[i]; return (tokens, end_index,
    trim_right). end_index points just after the closing delimiter."""
    toks = []
    n = len(src)
    while True:
        if i >= n:
            raise TemplateError("unclosed action")
        c = src[i]
        if c in " \t\r\n":
            # right trim marker " -}}"
            j = i
            while j < n and src[j] in " \t\r\n":
                j += 1
            if src.startswith("-}}", j):
                return toks, j + 3, True
            i = j
            continue
        if src.startswith("}}", i):
            return toks, i + 2, False
        if src.startswith("/*", i):
            e = src.find("*/", i + 2)
            if e < 0:
                raise TemplateError("unclosed comment")
            i = e + 2
            continue
        if c == '"':
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise TemplateError("unterminated quoted string")
                ch = src[j]
                if ch == "\\":
                    if j + 1 >= n:
                        raise TemplateError("unterminated quoted string")
                    esc = src[j + 1]
                    mapping = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'",
                               "a": "\a", "b": "\b", "f": "\f", "v": "\v", "0": "\0"}
                    if esc in mapping:
                        buf.append(mapping[esc])
                        j += 2
                    elif esc in "xuU" and re.fullmatch(
                            r"[0-9a-fA-F]{%d}" % {"x": 2, "u": 4, "U": 8}[esc],
                            src[j + 2:j + 2 + {"x": 2, "u": 4, "U": 8}[esc]]):
                        width = {"x": 2, "u": 4, "U": 8}[esc]
                        buf.append(chr(int(src[j + 2:j + 2 + width], 16)))
                        j += 2 + width
                    else:
                        # Unknown escape (typically a regex class such as
                        # \d or \w): keep it verbatim.
                        buf.append("\\" + esc)
                        j += 2
                    continue
                if ch == '"':
                    break
                buf.append(ch)
                j += 1
            toks.append(("str", "".join(buf)))
            i = j + 1
            continue
        if c == "`":
            e = src.find("`", i + 1)
            if e < 0:
                raise TemplateError("unterminated raw quoted string")
            toks.append(("str", src[i + 1:e]))
            i = e + 1
            continue
        if c == "'":
            e = src.find("'", i + 1)
            if e < 0:
                raise TemplateError("unterminated character constant")
            lit = src[i + 1:e]
            if lit.startswith("\\"):
                lit = {"n": "\n", "t": "\t", "\\": "\\", "'": "'"}.get(lit[1:], lit[1:])
            toks.append(("num", ord(lit[0]) if lit else 0))
            i = e + 1
            continue
        if src.startswith(":=", i):
            toks.append(("declare", ":="))
            i += 2
            continue
        if c in "=|(),":
            toks.append({"=": ("assign", "="), "|": ("pipe", "|"), "(": ("lparen", "("),
                         ")": ("rparen", ")"), ",": ("comma", ",")}[c])
            i += 1
            continue
        if c == "$":
            m = _IDENT_RE.match(src, i + 1)
            name = "$" + (m.group(0) if m else "")
            i = m.end() if m else i + 1
            toks.append(("var", name))
            continue
        if c == ".":
            m = _IDENT_RE.match(src, i + 1)
            if m:
                # A field directly attached to a preceding field, variable or
                # parenthesized expression continues its chain; after
                # whitespace it starts a new operand.
                attached = (i > 0 and src[i - 1] not in " \t\r\n" and toks
                            and toks[-1][0] in ("field", "chain", "var", "rparen"))
                toks.append(("chain" if attached else "field", m.group(0)))
                i = m.end()
                continue
            if i + 1 < n and src[i + 1].isdigit():
                pass  # number like .5
            else:
                toks.append(("dot", "."))
                i += 1
                continue
        if c.isdigit() or c in "+-." :
            m = _NUM_RE.match(src, i)
            if m and m.group(0) not in ("+", "-", ""):
                text = m.group(0).replace("_", "")
                try:
                    if re.fullmatch(r"[+-]?0[xXbBoO].*", text):
                        val = int(text, 0)
                    elif re.fullmatch(r"[+-]?\d+", text):
                        val = int(text)
                    else:
                        val = float(text)
                except ValueError:
                    raise TemplateError("bad number syntax: %s" % text)
                toks.append(("num", val))
                i = m.end()
                continue
            raise TemplateError("unexpected character %r in action" % c)
        m = _IDENT_RE.match(src, i)
        if m:
            word = m.group(0)
            if word in ("true", "false"):
                toks.append(("bool", word == "true"))
            elif word == "nil":
                toks.append(("nil", None))
            else:
                toks.append(("ident", word))
            i = m.end()
            continue
        raise TemplateError("unexpected character %r in action" % c)


def _lex(src):
    """Return a list of items: ("text", s) or ("action", tokens)."""
    items = []
    i = 0
    n = len(src)
    while i < n:
        j = src.find("{{", i)
        if j < 0:
            items.append(["text", src[i:]])
            break
        text = src[i:j]
        k = j + 2
        if src.startswith("- ", k) or src.startswith("-\t", k) or src.startswith("-\n", k) or src.startswith("-\r", k):
            text = text.rstrip(" \t\r\n")
            k += 1
        items.append(["text", text])
        toks, end, trim_right = _lex_action(src, k)
        items.append(["action", toks])
        i = end
        if trim_right:
            while i < n and src[i] in " \t\r\n":
                i += 1
    return [it for it in items if not (it[0] == "text" and it[1] == "")]


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class _TokStream:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, off=0):
        j = self.i + off
        return self.toks[j] if j < len(self.toks) else (None, None)

    def next(self):
        t = self.peek()
        self.i += 1
        return t

    def done(self):
        return self.i >= len(self.toks)


def _parse_pipeline(ts, allow_decl=True, stop=None):
    """Pipeline node: ("pipe", decl_vars, is_declare, commands)."""
    decl = []
    is_declare = True
    if allow_decl and ts.peek()[0] == "var":
        # look ahead for := or =
        j = 0
        names = []
        ok = False
        while True:
            t = ts.peek(j)
            if t[0] != "var":
                break
            names.append(t[1])
            nt = ts.peek(j + 1)
            if nt[0] in ("declare", "assign"):
                ok = True
                is_declare = nt[0] == "declare"
                j += 2
                break
            if nt[0] == "comma":
                j += 2
                continue
            break
        if ok:
            decl = names
            ts.i += j
    cmds = []
    while True:
        cmd = []
        while not ts.done() and ts.peek()[0] not in ("pipe", "rparen") and ts.peek()[0] != stop:
            cmd.append(_parse_operand(ts))
        if not cmd:
            raise TemplateError("missing value for command")
        cmds.append(cmd)
        if ts.peek()[0] == "pipe":
            ts.next()
            continue
        break
    return ("pipe", decl, is_declare, cmds)


def _parse_operand(ts):
    kind, val = ts.next()
    if kind == "lparen":
        inner = _parse_pipeline(ts, allow_decl=False)
        if ts.next()[0] != "rparen":
            raise TemplateError("unclosed left paren")
        node = ("paren", inner)
    elif kind in ("str", "num", "bool", "nil"):
        node = ("const", val)
    elif kind == "field":
        fields = [val]
        while ts.peek()[0] == "chain":
            fields.append(ts.next()[1])
        return ("field", None, fields)
    elif kind == "dot":
        node = ("dotv",)
    elif kind == "var":
        node = ("var", val)
    elif kind == "ident":
        node = ("ident", val)
    else:
        raise TemplateError("unexpected token %r" % (val,))
    # chained fields: (expr).Foo, $x.Foo
    if ts.peek()[0] == "chain" and kind in ("lparen", "var", "dot"):
        fields = []
        while ts.peek()[0] == "chain":
            fields.append(ts.next()[1])
        return ("field", node, fields)
    return node


def _parse(items):
    pos = [0]

    def parse_list(terminators):
        nodes = []
        while pos[0] < len(items):
            kind, payload = items[pos[0]]
            if kind == "text":
                nodes.append(("text", payload))
                pos[0] += 1
                continue
            toks = payload
            if not toks:
                pos[0] += 1  # comment only
                continue
            head = toks[0]
            if head[0] == "ident" and head[1] in ("end", "else"):
                if head[1] in terminators:
                    return nodes, head[1], toks
                raise TemplateError("unexpected {{%s}}" % head[1])
            pos[0] += 1
            if head[0] == "ident" and head[1] in ("if", "range", "with"):
                nodes.append(parse_control(head[1], toks[1:]))
            elif head[0] == "ident" and head[1] == "template":
                ts = _TokStream(toks[1:])
                kind, name = ts.next()
                if kind != "str":
                    raise TemplateError("template name must be a string")
                pipe = None
                if not ts.done():
                    pipe = _parse_pipeline(ts, allow_decl=False)
                    if not ts.done():
                        raise TemplateError("unexpected token in template")
                nodes.append(("template", name, pipe))
            elif head[0] == "ident" and head[1] in ("define", "block", "break", "continue"):
                raise TemplateError("unsupported action %s" % head[1])
            else:
                ts = _TokStream(toks)
                pipe = _parse_pipeline(ts)
                if not ts.done():
                    raise TemplateError("unexpected token in action")
                nodes.append(("action", pipe))
        if terminators:
            raise TemplateError("unexpected EOF")
        return nodes, None, None

    def parse_control(kw, toks):
        ts = _TokStream(toks)
        pipe = _parse_pipeline(ts)
        if not ts.done():
            raise TemplateError("unexpected token in %s" % kw)
        body, term, ttoks = parse_list(("end", "else"))
        else_body = None
        pos[0] += 1
        if term == "else":
            rest = ttoks[1:]
            if rest and rest[0][0] == "ident" and rest[0][1] in ("if", "with") and kw in ("if", "with"):
                else_body = [parse_control(rest[0][1], rest[1:])]
                return (kw, pipe, body, else_body)
            if rest:
                raise TemplateError("unexpected token after else")
            else_body, term2, _ = parse_list(("end",))
            pos[0] += 1
        return (kw, pipe, body, else_body)

    nodes, term, _ = parse_list(())
    return nodes


# ---------------------------------------------------------------------------
# Evaluator
# ---------------------------------------------------------------------------

class _Missing:
    pass


def _get_field(obj, name):
    if obj is None:
        raise TemplateError("nil pointer evaluating .%s" % name)
    if isinstance(obj, dict):
        # Go's default missingkey behavior: an absent key yields no value
        # (printed as "<no value>", falsy) instead of an error.
        return obj.get(name)
    if isinstance(obj, (str, int, float, bool, list, tuple)):
        raise TemplateError("can't evaluate field %s in type %s" % (name, type(obj).__name__))
    if name.startswith("_") or not hasattr(obj, name):
        raise TemplateError("can't evaluate field %s" % name)
    return getattr(obj, name)


class _State:
    def __init__(self, root, funcs):
        self.funcs = funcs
        self.depth = 0
        self.vars = [[("$", root)]]
        self.out = []

    def push(self):
        self.vars.append([])

    def pop(self):
        self.vars.pop()

    def set_var(self, name, value, declare=True):
        if declare:
            self.vars[-1].append((name, value))
            return
        for scope in reversed(self.vars):
            for idx in range(len(scope) - 1, -1, -1):
                if scope[idx][0] == name:
                    scope[idx] = (name, value)
                    return
        raise TemplateError("undefined variable: %s" % name)

    def get_var(self, name):
        for scope in reversed(self.vars):
            for n, v in reversed(scope):
                if n == name:
                    return v
        raise TemplateError("undefined variable: %s" % name)


def _eval_pipe(st, dot, pipe):
    _, decl, is_declare, cmds = pipe
    val = _Missing
    for cmd in cmds:
        val = _eval_cmd(st, dot, cmd, val)
    if decl:
        if len(decl) == 1:
            st.set_var(decl[0], val, is_declare)
    return val


def _eval_arg(st, dot, node):
    return _eval_node(st, dot, node, [], _Missing, as_arg=True)


def _eval_cmd(st, dot, cmd, piped):
    head = cmd[0]
    args = cmd[1:]
    return _eval_node(st, dot, head, args, piped)


def _invoke(st, dot, fn, name, args, piped):
    vals = [_eval_arg(st, dot, a) for a in args]
    if piped is not _Missing:
        vals.append(piped)
    try:
        return fn(*vals)
    except TemplateError:
        raise
    except TypeError as e:
        raise TemplateError("error calling %s: %s" % (name, e))
    except Exception as e:  # noqa: BLE001
        raise TemplateError("error calling %s: %s" % (name, e))


def _eval_node(st, dot, node, args, piped, as_arg=False):
    kind = node[0]
    if kind == "ident":
        fn = st.funcs.get(node[1])
        if fn is None:
            raise TemplateError('function "%s" not defined' % node[1])
        if as_arg:
            return _invoke(st, dot, fn, node[1], [], _Missing)
        return _invoke(st, dot, fn, node[1], args, piped)
    if kind == "field":
        _, base, fields = node
        if base is None:
            obj = dot
        else:
            obj = _eval_arg(st, dot, base)
        for f in fields[:-1]:
            obj = _get_field(obj, f)
            if callable(obj) and not isinstance(obj, (dict, list)):
                obj = obj()
        obj = _get_field(obj, fields[-1])
        if callable(obj) and not isinstance(obj, (dict, list, type)):
            return _invoke(st, dot, obj, fields[-1], args, piped)
        if args or piped is not _Missing:
            raise TemplateError("%s has arguments but cannot be invoked" % fields[-1])
        return obj
    if args or piped is not _Missing:
        raise TemplateError("can't give argument to non-function")
    if kind == "const":
        return node[1]
    if kind == "dotv":
        return dot
    if kind == "var":
        return st.get_var(node[1])
    if kind == "paren":
        return _eval_pipe(st, dot, node[1])
    raise TemplateError("bad node")


def _exec_list(st, dot, nodes):
    for node in nodes:
        kind = node[0]
        if kind == "text":
            st.out.append(node[1])
        elif kind == "action":
            pipe = node[1]
            val = _eval_pipe(st, dot, pipe)
            if not pipe[1]:
                st.out.append(to_str(val))
        elif kind == "if" or kind == "with":
            _, pipe, body, else_body = node
            st.push()
            try:
                val = _eval_pipe(st, dot, pipe)
                if truth(val):
                    _exec_list(st, val if kind == "with" else dot, body)
                elif else_body is not None:
                    _exec_list(st, dot, else_body)
            finally:
                st.pop()
        elif kind == "range":
            _exec_range(st, dot, node)
        elif kind == "template":
            _, name, pipe = node
            src = NAMED_TEMPLATES.get(name)
            if src is None:
                raise TemplateError('no such template "%s"' % name)
            arg = None if pipe is None else _eval_pipe(st, dot, pipe)
            if st.depth >= 100:
                raise TemplateError("template too deeply nested")
            sub = _State(arg, st.funcs)
            sub.depth = st.depth + 1
            _exec_list(sub, arg, _named_nodes(name, src))
            st.out.append("".join(sub.out))


# Named templates usable through {{template "name" .}}: name -> source.
NAMED_TEMPLATES = {}
_NAMED_CACHE = {}


def _named_nodes(name, src):
    hit = _NAMED_CACHE.get(name)
    if hit is not None and hit[0] == src:
        return hit[1]
    prepared = src.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
    nodes = _parse(_lex(prepared))
    _NAMED_CACHE[name] = (src, nodes)
    return nodes


def set_named_templates(mapping):
    NAMED_TEMPLATES.clear()
    NAMED_TEMPLATES.update(mapping)
    _NAMED_CACHE.clear()


def _exec_range(st, dot, node):
    _, pipe, body, else_body = node
    _, decl, is_declare, cmds = pipe
    st.push()
    try:
        val = _eval_pipe(st, dot, ("pipe", [], True, cmds))
        if isinstance(val, dict):
            pairs = [(k, val[k]) for k in sorted(val, key=str)]
        elif isinstance(val, (list, tuple)):
            pairs = list(enumerate(val))
        elif isinstance(val, int) and not isinstance(val, bool):
            pairs = [(i, i) for i in range(val)]
        elif val is None:
            pairs = []
        else:
            raise TemplateError("range can't iterate over %s" % to_str(val))
        if not pairs:
            if else_body is not None:
                _exec_list(st, dot, else_body)
            return
        for k, v in pairs:
            st.push()
            try:
                if len(decl) == 1:
                    st.set_var(decl[0], v)
                elif len(decl) >= 2:
                    st.set_var(decl[0], k)
                    st.set_var(decl[1], v)
                _exec_list(st, v, body)
            finally:
                st.pop()
    finally:
        st.pop()


class Template:
    def __init__(self, src, funcs=None):
        self.src = src
        self.funcs = dict(FUNCS)
        if funcs:
            self.funcs.update(funcs)
        prepared = src.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
        self.nodes = _parse(_lex(prepared))

    def render(self, data):
        st = _State(data, self.funcs)
        _exec_list(st, data, self.nodes)
        return "".join(st.out)


def render(src, data):
    """Parse and render; raises TemplateError on any failure."""
    try:
        return Template(src).render(data)
    except TemplateError:
        raise
    except RecursionError:
        raise TemplateError("template too deeply nested")
    except Exception as e:  # noqa: BLE001
        raise TemplateError(str(e))


def _register_helpers():
    from helpers import HELPERS
    from sprig import SPRIG
    for name, fn in SPRIG.items():
        FUNCS.setdefault(name, fn)
    FUNCS.update(HELPERS)


_register_helpers()
