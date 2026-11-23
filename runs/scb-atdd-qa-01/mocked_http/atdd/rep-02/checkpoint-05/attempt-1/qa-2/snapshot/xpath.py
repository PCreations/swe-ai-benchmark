"""A small XPath 1.0 subset evaluated over a generic node tree.

Used by the `jsonPath` and `xmlPath` template helpers. Supported:
absolute/relative location paths, `//`, `.`, `..`, `*`, `@attr`, `@*`,
`text()`, `node()`, predicates with positions, `last()`, `position()`,
comparisons (= != < > <= >=), `and`/`or`, `not()`, `contains()`,
`starts-with()`, `ends-with()`, `count()`, `string()`, `normalize-space()`,
and unions with `|`.
"""
import re


class XPathError(Exception):
    pass


class Node:
    __slots__ = ("name", "attrs", "children", "parent", "text", "kind")

    def __init__(self, kind, name="", text=None, attrs=None):
        self.kind = kind  # "doc", "elem", "text"
        self.name = name
        self.text = text
        self.attrs = attrs or {}
        self.children = []
        self.parent = None

    def add(self, child):
        child.parent = self
        self.children.append(child)
        return child

    def elements(self):
        return [c for c in self.children if c.kind == "elem"]


class Attr:
    __slots__ = ("name", "value", "parent")

    def __init__(self, name, value, parent):
        self.name = name
        self.value = value
        self.parent = parent


def inner_text(node):
    if isinstance(node, Attr):
        return node.value
    if isinstance(node, str):
        return node
    if node.kind == "text":
        return node.text or ""
    return "".join(inner_text(c) for c in node.children)


def _descendants(node):
    out = []
    stack = list(reversed(node.children)) if not isinstance(node, Attr) else []
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(n.children))
    return out


# --------------------------------------------------------------------- tokenizer

_FUNCS = {"contains", "starts-with", "ends-with", "not", "last", "position",
          "count", "string", "normalize-space", "true", "false", "name",
          "local-name", "string-length", "text", "node"}

_TOKEN_RE = re.compile(r"""
    \s*(?:
      (?P<str>"[^"]*"|'[^']*')
    | (?P<num>\d+(?:\.\d*)?|\.\d+)
    | (?P<op>//|/|\.\.|\.|\[|\]|\(|\)|,|\||!=|<=|>=|=|<|>|@|\*|::)
    | (?P<name>(?!\d)[\w][\w.\-]*(?::(?!:)(?!\d)\w[\w.\-]*)?)
    )""", re.X)


def _tokenize(expr):
    toks = []
    pos = 0
    expr = expr.strip()
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m or m.end() == pos:
            raise XPathError("invalid xpath expression %r" % expr)
        pos = m.end()
        for kind in ("str", "num", "op", "name"):
            v = m.group(kind)
            if v is not None:
                if kind == "str":
                    toks.append(("str", v[1:-1]))
                elif kind == "num":
                    toks.append(("num", float(v)))
                else:
                    toks.append((kind, v))
                break
        while pos < len(expr) and expr[pos].isspace():
            pos += 1
    return toks


# --------------------------------------------------------------------- parser


class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, off=0):
        j = self.i + off
        return self.toks[j] if j < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect(self, kind, val=None):
        t = self.take()
        if t[0] != kind or (val is not None and t[1] != val):
            raise XPathError("unexpected token %r" % (t[1],))
        return t

    def parse(self):
        e = self.or_expr()
        if self.i != len(self.toks):
            raise XPathError("unexpected token %r" % (self.peek()[1],))
        return e

    def or_expr(self):
        e = self.and_expr()
        while self.peek() == ("name", "or"):
            self.take()
            e = ("or", e, self.and_expr())
        return e

    def and_expr(self):
        e = self.cmp_expr()
        while self.peek() == ("name", "and"):
            self.take()
            e = ("and", e, self.cmp_expr())
        return e

    def cmp_expr(self):
        e = self.union_expr()
        while self.peek()[0] == "op" and self.peek()[1] in ("=", "!=", "<", ">", "<=", ">="):
            op = self.take()[1]
            e = ("cmp", op, e, self.union_expr())
        return e

    def union_expr(self):
        e = self.primary()
        while self.peek() == ("op", "|"):
            self.take()
            e = ("union", e, self.primary())
        return e

    def primary(self):
        kind, val = self.peek()
        if kind == "str":
            self.take()
            return ("lit", val)
        if kind == "num":
            self.take()
            return ("lit", val)
        if kind == "op" and val == "(":
            self.take()
            e = self.or_expr()
            self.expect("op", ")")
            return e
        if (kind == "name" and val in _FUNCS and val not in ("text", "node")
                and self.peek(1) == ("op", "(")):
            self.take()
            self.take()
            args = []
            if self.peek() != ("op", ")"):
                args.append(self.or_expr())
                while self.peek() == ("op", ","):
                    self.take()
                    args.append(self.or_expr())
            self.expect("op", ")")
            return ("func", val, args)
        return self.path()

    def path(self):
        absolute = False
        steps = []
        kind, val = self.peek()
        if kind == "op" and val == "/":
            self.take()
            absolute = True
            if not self._step_start():
                return ("path", True, [])
        elif kind == "op" and val == "//":
            self.take()
            absolute = True
            steps.append(("desc",))
        steps.append(self.step())
        while self.peek()[0] == "op" and self.peek()[1] in ("/", "//"):
            sep = self.take()[1]
            if sep == "//":
                steps.append(("desc",))
            steps.append(self.step())
        return ("path", absolute, steps)

    def _step_start(self):
        kind, val = self.peek()
        return kind == "name" or (kind == "op" and val in (".", "..", "@", "*"))

    def step(self):
        kind, val = self.take()
        if kind == "op" and val == ".":
            test = ("self",)
        elif kind == "op" and val == "..":
            test = ("parent",)
        elif kind == "op" and val == "@":
            k2, v2 = self.take()
            if k2 == "op" and v2 == "*":
                test = ("attr", "*")
            elif k2 == "name":
                test = ("attr", v2)
            else:
                raise XPathError("invalid attribute step")
        elif kind == "op" and val == "*":
            test = ("child", "*")
        elif kind == "name":
            if self.peek() == ("op", "::"):
                self.take()
                axis = val
                k2, v2 = self.take()
                name = v2
                if k2 == "name" and v2 in ("text", "node") and self.peek() == ("op", "("):
                    self.take()
                    self.expect("op", ")")
                    name = v2 + "()"
                test = ("axis", axis, name)
            elif val in ("text", "node") and self.peek() == ("op", "("):
                self.take()
                self.expect("op", ")")
                test = ("child", val + "()")
            else:
                test = ("child", val)
        else:
            raise XPathError("unexpected token %r" % (val,))
        preds = []
        while self.peek() == ("op", "["):
            self.take()
            preds.append(self.or_expr())
            self.expect("op", "]")
        return ("step", test, preds)


# --------------------------------------------------------------------- evaluator


def _name_match(node, name):
    if isinstance(node, Attr):
        return False
    if name == "node()":
        return True
    if name == "text()":
        return node.kind == "text"
    if node.kind != "elem":
        return False
    return name == "*" or node.name == name


def _apply_test(ctx, test):
    t = test[0]
    if t == "self":
        return [ctx]
    if t == "parent":
        return [ctx.parent] if ctx.parent is not None else []
    if t == "attr":
        if isinstance(ctx, Attr) or ctx.kind != "elem":
            return []
        return [Attr(k, v, ctx) for k, v in ctx.attrs.items() if test[1] in ("*", k)]
    if t == "child":
        if isinstance(ctx, Attr):
            return []
        return [c for c in ctx.children if _name_match(c, test[1])]
    if t == "axis":
        axis, name = test[1], test[2]
        if axis == "child":
            cands = [] if isinstance(ctx, Attr) else ctx.children
        elif axis == "descendant":
            cands = _descendants(ctx)
        elif axis == "descendant-or-self":
            cands = [ctx] + _descendants(ctx)
        elif axis == "self":
            cands = [ctx]
        elif axis == "parent":
            cands = [ctx.parent] if ctx.parent is not None else []
        elif axis == "ancestor":
            cands = []
            p = ctx.parent
            while p is not None:
                cands.append(p)
                p = p.parent
        elif axis == "attribute":
            return _apply_test(ctx, ("attr", name))
        elif axis in ("following-sibling", "preceding-sibling"):
            sib = ctx.parent.children if ctx.parent is not None else []
            idx = next((i for i, s in enumerate(sib) if s is ctx), -1)
            cands = sib[idx + 1:] if axis == "following-sibling" else list(reversed(sib[:idx]))
        else:
            raise XPathError("unsupported axis %r" % axis)
        return [c for c in cands if _name_match(c, name)]
    raise XPathError("bad step")


def _uniq(nodes):
    seen = set()
    out = []
    for n in nodes:
        if id(n) not in seen:
            seen.add(id(n))
            out.append(n)
    return out


def _eval_path(expr, ctx, root):
    _, absolute, steps = expr
    cur = [root] if absolute else [ctx]
    for st in steps:
        if st[0] == "desc":
            nxt = []
            for c in cur:
                nxt.append(c)
                nxt.extend(_descendants(c))
            cur = _uniq(nxt)
            continue
        _, test, preds = st
        nxt = []
        for c in cur:
            cands = _apply_test(c, test)
            for p in preds:
                size = len(cands)
                kept = []
                for i, n in enumerate(cands):
                    v = _eval(p, n, root, i + 1, size)
                    if isinstance(v, float) and not isinstance(v, bool):
                        if v == i + 1:
                            kept.append(n)
                    elif _to_bool(v):
                        kept.append(n)
                cands = kept
            nxt.extend(cands)
        cur = _uniq(nxt)
    return cur


def _to_bool(v):
    if isinstance(v, list):
        return bool(v)
    if isinstance(v, str):
        return v != ""
    if isinstance(v, bool):
        return v
    return v != 0


def _to_str(v):
    if isinstance(v, list):
        return inner_text(v[0]) if v else ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else repr(v)
    return v


def _to_num(v):
    try:
        return float(_to_str(v).strip())
    except ValueError:
        return float("nan")


def _cmp(op, a, b):
    if isinstance(a, list) or isinstance(b, list):
        la = [inner_text(n) for n in a] if isinstance(a, list) else [a]
        lb = [inner_text(n) for n in b] if isinstance(b, list) else [b]
        return any(_cmp(op, x, y) for x in la for y in lb)
    if op in ("=", "!="):
        if isinstance(a, bool) or isinstance(b, bool):
            r = _to_bool(a) == _to_bool(b)
        elif isinstance(a, float) or isinstance(b, float):
            r = _to_num(a) == _to_num(b)
        else:
            r = _to_str(a) == _to_str(b)
        return r if op == "=" else not r
    x, y = _to_num(a), _to_num(b)
    return {"<": x < y, ">": x > y, "<=": x <= y, ">=": x >= y}[op]


def _eval(e, ctx, root, pos=1, size=1):
    k = e[0]
    if k == "lit":
        return e[1]
    if k == "path":
        return _eval_path(e, ctx, root)
    if k == "union":
        a = _eval(e[1], ctx, root, pos, size)
        b = _eval(e[2], ctx, root, pos, size)
        return _uniq((a if isinstance(a, list) else []) + (b if isinstance(b, list) else []))
    if k == "or":
        return _to_bool(_eval(e[1], ctx, root, pos, size)) or _to_bool(_eval(e[2], ctx, root, pos, size))
    if k == "and":
        return _to_bool(_eval(e[1], ctx, root, pos, size)) and _to_bool(_eval(e[2], ctx, root, pos, size))
    if k == "cmp":
        return _cmp(e[1], _eval(e[2], ctx, root, pos, size), _eval(e[3], ctx, root, pos, size))
    if k == "func":
        name, args = e[1], [_eval(a, ctx, root, pos, size) for a in e[2]]
        if name == "last":
            return float(size)
        if name == "position":
            return float(pos)
        if name == "true":
            return True
        if name == "false":
            return False
        if name == "not":
            return not _to_bool(args[0])
        if name == "count":
            return float(len(args[0]) if isinstance(args[0], list) else 0)
        if name == "contains":
            return _to_str(args[1]) in _to_str(args[0])
        if name == "starts-with":
            return _to_str(args[0]).startswith(_to_str(args[1]))
        if name == "ends-with":
            return _to_str(args[0]).endswith(_to_str(args[1]))
        if name == "string":
            return _to_str(args[0]) if args else inner_text(ctx)
        if name == "string-length":
            return float(len(_to_str(args[0]) if args else inner_text(ctx)))
        if name == "normalize-space":
            return " ".join((_to_str(args[0]) if args else inner_text(ctx)).split())
        if name in ("name", "local-name"):
            n = args[0][0] if args and isinstance(args[0], list) and args[0] else ctx
            return getattr(n, "name", "") or ""
        raise XPathError("unsupported function %s" % name)
    raise XPathError("bad expression")


def query_first_text(expr, root):
    """Evaluate `expr` against `root`; return the first match's inner text."""
    tree = _Parser(_tokenize(expr)).parse()
    v = _eval(tree, root, root)
    if isinstance(v, list):
        return inner_text(v[0]) if v else ""
    return _to_str(v)


# --------------------------------------------------------------------- tree builders


def _json_scalar(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    return str(v)


def _json_fill(node, value):
    if isinstance(value, dict):
        for k, v in value.items():
            _json_fill(node.add(Node("elem", str(k))), v)
    elif isinstance(value, list):
        for v in value:
            _json_fill(node.add(Node("elem", "")), v)
    else:
        node.add(Node("text", text=_json_scalar(value)))


def json_tree(value):
    root = Node("doc")
    _json_fill(root, value)
    return root


def xml_tree(text):
    import xml.etree.ElementTree as ET

    def strip_ns(tag):
        if not isinstance(tag, str):
            return ""
        if tag.startswith("{"):
            tag = tag.split("}", 1)[1]
        return tag

    def build(parent, el):
        n = parent.add(Node("elem", strip_ns(el.tag),
                            attrs={strip_ns(k): v for k, v in el.attrib.items()}))
        if el.text:
            n.add(Node("text", text=el.text))
        for c in el:
            if isinstance(c.tag, str):
                build(n, c)
            if c.tail:
                n.add(Node("text", text=c.tail))
        return n

    root_el = ET.fromstring(text.strip().encode("utf-8") if text.lstrip().startswith("<?xml")
                            else text.strip())
    root = Node("doc")
    build(root, root_el)
    return root
