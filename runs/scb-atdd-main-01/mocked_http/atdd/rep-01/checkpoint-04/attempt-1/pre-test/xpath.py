"""A small pure-Python XPath 1.0 subset evaluator over a generic node tree.

Trees can be built from XML (via ElementTree) or from JSON documents (in the
style of antchfx/jsonquery: object keys become element names, array items
become unnamed elements, scalar values become text).
"""

import json
import math
import re
import xml.etree.ElementTree as ET


class XPathError(Exception):
    pass


class Node:
    __slots__ = ("kind", "name", "value", "children", "attrs", "parent", "order")

    def __init__(self, kind, name="", value="", parent=None):
        self.kind = kind  # root | elem | text | attr
        self.name = name
        self.value = value
        self.children = []
        self.attrs = []
        self.parent = parent
        self.order = 0

    def string_value(self):
        if self.kind in ("text", "attr"):
            return self.value
        out = []
        stack = [self]
        while stack:
            n = stack.pop()
            if n.kind == "text":
                out.append(n.value)
            else:
                stack.extend(reversed(n.children))
        return "".join(out)


def _number_order(root):
    i = 0
    stack = [root]
    while stack:
        n = stack.pop()
        n.order = i
        i += 1
        for a in n.attrs:
            a.order = i
            i += 1
        stack.extend(reversed(n.children))
    return root


# ---------------------------------------------------------------------------
# Tree builders
# ---------------------------------------------------------------------------

def _local(tag):
    if not isinstance(tag, str):
        return ""
    if tag.startswith("{"):
        tag = tag.split("}", 1)[1]
    if ":" in tag:
        tag = tag.split(":", 1)[1]
    return tag


def from_xml(data):
    el = ET.fromstring(data)
    root = Node("root")

    def build(e, parent):
        n = Node("elem", _local(e.tag), parent=parent)
        for k, v in e.attrib.items():
            n.attrs.append(Node("attr", _local(k), v, parent=n))
        if e.text:
            n.children.append(Node("text", value=e.text, parent=n))
        for c in e:
            if not isinstance(c.tag, str):  # comments / PIs
                if c.tail:
                    n.children.append(Node("text", value=c.tail, parent=n))
                continue
            n.children.append(build(c, n))
            if c.tail:
                n.children.append(Node("text", value=c.tail, parent=n))
        return n

    root.children.append(build(el, root))
    return _number_order(root)


class RawNum(str):
    """A JSON number kept in its source representation."""


def json_loads(data):
    return json.loads(data, parse_float=RawNum, parse_int=RawNum,
                      parse_constant=RawNum)


def json_dumps(v):
    if isinstance(v, RawNum):
        return str(v)
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (int, float)):
        return json.dumps(v)
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(str(k), ensure_ascii=False) + ":" + json_dumps(x)
                              for k, x in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "[" + ",".join(json_dumps(x) for x in v) + "]"
    return json.dumps(str(v))


def _scalar_text(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    return str(v)


def from_json(data):
    obj = json_loads(data)
    root = Node("root")

    def fill(n, v):
        if isinstance(v, dict):
            for k, x in v.items():
                c = Node("elem", str(k), parent=n)
                fill(c, x)
                n.children.append(c)
        elif isinstance(v, list):
            for x in v:
                c = Node("elem", "", parent=n)
                fill(c, x)
                n.children.append(c)
        else:
            n.children.append(Node("text", value=_scalar_text(v), parent=n))

    fill(root, obj)
    return _number_order(root)


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d*)?|\.\d+)
  | (?P<str>"[^"]*"|'[^']*')
  | (?P<op>//|::|\.\.|!=|<=|>=|[/()\[\]@,|=<>+\-*.$])
  | (?P<name>[A-Za-z_À-￿][\w.\-·À-￿]*(?::(?!:)[A-Za-z_À-￿][\w.\-À-￿]*)?)
""", re.X)


def tokenize(expr):
    toks = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise XPathError("invalid xpath expression %r at %d" % (expr, pos))
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "str":
            val = val[1:-1]
        toks.append((kind, val))
    return toks


# ---------------------------------------------------------------------------
# Parser -> AST tuples
# ---------------------------------------------------------------------------

AXES = {"child", "descendant", "descendant-or-self", "self", "parent",
        "attribute", "ancestor", "ancestor-or-self", "following-sibling",
        "preceding-sibling", "following", "preceding"}
NODE_TYPES = {"node", "text", "comment", "processing-instruction"}


class Parser:
    def __init__(self, expr):
        self.toks = tokenize(expr)
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def accept(self, val):
        if self.peek()[1] == val and self.peek()[0] == "op":
            self.i += 1
            return True
        return False

    def expect(self, val):
        if not self.accept(val):
            raise XPathError("expected %r" % val)

    def parse(self):
        e = self.or_expr()
        if self.i != len(self.toks):
            raise XPathError("unexpected token %r" % (self.peek()[1],))
        return e

    def _binary(self, sub, ops, word=False):
        left = sub()
        while True:
            k, v = self.peek()
            if v in ops and ((word and k == "name") or (not word and k == "op")):
                self.i += 1
                left = ("bin", v, left, sub())
            else:
                return left

    def or_expr(self):
        return self._binary(self.and_expr, ("or",), word=True)

    def and_expr(self):
        return self._binary(self.eq_expr, ("and",), word=True)

    def eq_expr(self):
        return self._binary(self.rel_expr, ("=", "!="))

    def rel_expr(self):
        return self._binary(self.add_expr, ("<", "<=", ">", ">="))

    def add_expr(self):
        return self._binary(self.mul_expr, ("+", "-"))

    def mul_expr(self):
        left = self.unary_expr()
        while True:
            k, v = self.peek()
            if (k == "op" and v == "*") or (k == "name" and v in ("div", "mod")):
                self.i += 1
                left = ("bin", v, left, self.unary_expr())
            else:
                return left

    def unary_expr(self):
        if self.accept("-"):
            return ("neg", self.unary_expr())
        return self.union_expr()

    def union_expr(self):
        left = self.path_expr()
        while self.accept("|"):
            left = ("union", left, self.path_expr())
        return left

    def path_expr(self):
        k, v = self.peek()
        is_filter = (k in ("num", "str") or (k == "op" and v in ("(", "$")) or
                     (k == "name" and self.peek(1) == ("op", "(") and v not in NODE_TYPES))
        if is_filter:
            prim = self.primary()
            preds = []
            while self.peek() == ("op", "["):
                preds.append(self.predicate())
            e = ("filter", prim, preds) if preds else prim
            if self.peek() in (("op", "/"), ("op", "//")):
                steps = []
                if self.take()[1] == "//":
                    steps.append(("descendant-or-self", ("type", "node"), []))
                steps.extend(self.rel_path())
                e = ("path", e, steps)
            return e
        return self.location_path()

    def primary(self):
        k, v = self.take()
        if k == "num":
            return ("num", float(v))
        if k == "str":
            return ("str", v)
        if (k, v) == ("op", "("):
            e = self.or_expr()
            self.expect(")")
            return e
        if (k, v) == ("op", "$"):
            self.take()
            return ("str", "")
        if k == "name":
            self.expect("(")
            args = []
            if not self.accept(")"):
                args.append(self.or_expr())
                while self.accept(","):
                    args.append(self.or_expr())
                self.expect(")")
            return ("call", v, args)
        raise XPathError("unexpected token %r" % (v,))

    def location_path(self):
        k, v = self.peek()
        if (k, v) == ("op", "/"):
            self.i += 1
            nk, nv = self.peek()
            if nk == "name" or (nk == "op" and nv in ("*", "@", ".", "..")):
                return ("path", ("root",), self.rel_path())
            return ("path", ("root",), [])
        if (k, v) == ("op", "//"):
            self.i += 1
            steps = [("descendant-or-self", ("type", "node"), [])] + self.rel_path()
            return ("path", ("root",), steps)
        return ("path", ("ctx",), self.rel_path())

    def rel_path(self):
        steps = [self.step()]
        while True:
            if self.accept("/"):
                steps.append(self.step())
            elif self.accept("//"):
                steps.append(("descendant-or-self", ("type", "node"), []))
                steps.append(self.step())
            else:
                return steps

    def step(self):
        if self.accept("."):
            return ("self", ("type", "node"), [])
        if self.accept(".."):
            return ("parent", ("type", "node"), [])
        axis = "child"
        if self.accept("@"):
            axis = "attribute"
        elif self.peek()[0] == "name" and self.peek(1) == ("op", "::"):
            axis = self.take()[1]
            self.i += 1
            if axis not in AXES:
                raise XPathError("unknown axis %r" % axis)
        k, v = self.take()
        if (k, v) == ("op", "*"):
            test = ("any",)
        elif k == "name":
            if v in NODE_TYPES and self.peek() == ("op", "("):
                self.i += 1
                if self.peek()[0] == "str":
                    self.i += 1
                self.expect(")")
                test = ("type", v)
            else:
                test = ("name", _local(v))
        else:
            raise XPathError("expected node test, got %r" % (v,))
        preds = []
        while self.peek() == ("op", "["):
            preds.append(self.predicate())
        return (axis, test, preds)

    def predicate(self):
        self.expect("[")
        e = self.or_expr()
        self.expect("]")
        return e


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _descendants(n):
    out = []
    stack = list(reversed(n.children))
    while stack:
        c = stack.pop()
        out.append(c)
        stack.extend(reversed(c.children))
    return out


def _axis(n, axis):
    if axis == "child":
        return list(n.children)
    if axis == "attribute":
        return list(n.attrs)
    if axis == "self":
        return [n]
    if axis == "descendant":
        return _descendants(n)
    if axis == "descendant-or-self":
        return [n] + _descendants(n)
    if axis == "parent":
        return [n.parent] if n.parent is not None else []
    if axis in ("ancestor", "ancestor-or-self"):
        out = [n] if axis == "ancestor-or-self" else []
        p = n.parent
        while p is not None:
            out.append(p)
            p = p.parent
        return out
    if axis in ("following-sibling", "preceding-sibling"):
        if n.parent is None or n.kind == "attr":
            return []
        sibs = n.parent.children
        i = next(j for j, s in enumerate(sibs) if s is n)
        return sibs[i + 1:] if axis == "following-sibling" else list(reversed(sibs[:i]))
    if axis in ("following", "preceding"):
        root = n
        while root.parent is not None:
            root = root.parent
        allnodes = _descendants(root)
        anc = set(id(a) for a in _axis(n, "ancestor"))
        desc = set(id(d) for d in _descendants(n))
        if axis == "following":
            return [x for x in allnodes if x.order > n.order and id(x) not in desc]
        return list(reversed([x for x in allnodes if x.order < n.order and id(x) not in anc]))
    raise XPathError("unsupported axis %r" % axis)


def _test(n, axis, test):
    t = test[0]
    if t == "type":
        if test[1] == "node":
            return True
        if test[1] == "text":
            return n.kind == "text"
        return False
    principal = "attr" if axis == "attribute" else "elem"
    if n.kind != principal:
        return False
    if t == "any":
        return True
    return n.name == test[1]


def _sort(nodes):
    seen = set()
    out = []
    for n in nodes:
        if id(n) not in seen:
            seen.add(id(n))
            out.append(n)
    out.sort(key=lambda x: x.order)
    return out


def to_string(v):
    if isinstance(v, list):
        return v[0].string_value() if v else ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "Infinity" if v > 0 else "-Infinity"
        if v == int(v):
            return str(int(v))
        return repr(v)
    return v


def to_number(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, float):
        return v
    s = to_string(v).strip()
    try:
        return float(s) if re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)", s) else float("nan")
    except ValueError:
        return float("nan")


def to_bool(v):
    if isinstance(v, list):
        return bool(v)
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        return v != 0 and not math.isnan(v)
    return v != ""


def _cmp(op, a, b):
    if op == "=":
        return a == b
    if op == "!=":
        return a != b
    a, b = to_number(a), to_number(b)
    return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _compare(op, a, b):
    if isinstance(a, list) and isinstance(b, list):
        sb = [y.string_value() for y in b]
        return any(_cmp(op, x.string_value(), y) for x in a for y in sb)
    if isinstance(a, list) or isinstance(b, list):
        swapped = not isinstance(a, list)
        ns, other = (b, a) if swapped else (a, b)
        for x in ns:
            if isinstance(other, bool):
                xv, ov = to_bool([x]), other
            elif isinstance(other, float):
                xv, ov = to_number(x.string_value()), other
            else:
                xv, ov = x.string_value(), other
            if _cmp(op, ov, xv) if swapped else _cmp(op, xv, ov):
                return True
        return False
    if op in ("=", "!="):
        if isinstance(a, bool) or isinstance(b, bool):
            return _cmp(op, to_bool(a), to_bool(b))
        if isinstance(a, float) or isinstance(b, float):
            return _cmp(op, to_number(a), to_number(b))
        return _cmp(op, to_string(a), to_string(b))
    return _cmp(op, a, b)


class Ctx:
    __slots__ = ("node", "pos", "size")

    def __init__(self, node, pos=1, size=1):
        self.node, self.pos, self.size = node, pos, size


def _apply_preds(nodes, preds, reverse=False):
    for p in preds:
        size = len(nodes)
        kept = []
        for i, n in enumerate(nodes):
            r = evaluate(p, Ctx(n, i + 1, size))
            if isinstance(r, float):
                ok = r == i + 1
            else:
                ok = to_bool(r)
            if ok:
                kept.append(n)
        nodes = kept
    return nodes


_REVERSE = {"ancestor", "ancestor-or-self", "preceding-sibling", "preceding"}


def _eval_steps(nodes, steps):
    for axis, test, preds in steps:
        out = []
        for n in nodes:
            cand = [c for c in _axis(n, axis) if _test(c, axis, test)]
            out.extend(_apply_preds(cand, preds))
        nodes = _sort(out)
    return nodes


def _fn(name, args, ctx):
    def s(i):
        return to_string(evaluate(args[i], ctx)) if i < len(args) else ctx.node.string_value()

    if name == "last":
        return float(ctx.size)
    if name == "position":
        return float(ctx.pos)
    if name == "count":
        v = evaluate(args[0], ctx)
        return float(len(v)) if isinstance(v, list) else 0.0
    if name in ("name", "local-name"):
        if args:
            v = evaluate(args[0], ctx)
            return v[0].name if isinstance(v, list) and v else ""
        return ctx.node.name
    if name == "string":
        return s(0)
    if name == "number":
        return to_number(evaluate(args[0], ctx)) if args else to_number(ctx.node.string_value())
    if name == "boolean":
        return to_bool(evaluate(args[0], ctx))
    if name == "not":
        return not to_bool(evaluate(args[0], ctx))
    if name == "true":
        return True
    if name == "false":
        return False
    if name == "contains":
        return s(1) in s(0)
    if name == "starts-with":
        return s(0).startswith(s(1))
    if name == "ends-with":
        return s(0).endswith(s(1))
    if name == "concat":
        return "".join(s(i) for i in range(len(args)))
    if name == "string-length":
        return float(len(s(0)))
    if name == "normalize-space":
        return " ".join(s(0).split())
    if name == "substring-before":
        a, b = s(0), s(1)
        return a.split(b, 1)[0] if b in a else ""
    if name == "substring-after":
        a, b = s(0), s(1)
        return a.split(b, 1)[1] if b in a else ""
    if name == "substring":
        st = s(0)
        start = round(to_number(evaluate(args[1], ctx)))
        if len(args) > 2:
            ln = round(to_number(evaluate(args[2], ctx)))
            return "".join(ch for i, ch in enumerate(st, 1) if start <= i < start + ln)
        return "".join(ch for i, ch in enumerate(st, 1) if i >= start)
    if name == "translate":
        a, frm, to = s(0), s(1), s(2)
        table = {}
        for i, ch in enumerate(frm):
            if ord(ch) not in table:
                table[ord(ch)] = to[i] if i < len(to) else None
        return a.translate(table)
    if name in ("upper-case", "lower-case"):
        return s(0).upper() if name == "upper-case" else s(0).lower()
    if name == "sum":
        v = evaluate(args[0], ctx)
        return float(sum(to_number(n.string_value()) for n in v)) if isinstance(v, list) else 0.0
    if name in ("floor", "ceiling", "round"):
        x = to_number(evaluate(args[0], ctx))
        if math.isnan(x) or math.isinf(x):
            return x
        return float({"floor": math.floor, "ceiling": math.ceil,
                      "round": lambda y: math.floor(y + 0.5)}[name](x))
    raise XPathError("unknown function %r" % name)


def evaluate(ast, ctx):
    k = ast[0]
    if k == "num":
        return ast[1]
    if k == "str":
        return ast[1]
    if k == "root":
        n = ctx.node
        while n.parent is not None:
            n = n.parent
        return [n]
    if k == "ctx":
        return [ctx.node]
    if k == "path":
        base = evaluate(ast[1], ctx)
        if not isinstance(base, list):
            raise XPathError("path step applied to non-node-set")
        return _eval_steps(base, ast[2])
    if k == "filter":
        base = evaluate(ast[1], ctx)
        if not isinstance(base, list):
            raise XPathError("predicate applied to non-node-set")
        return _apply_preds(base, ast[2])
    if k == "union":
        a, b = evaluate(ast[1], ctx), evaluate(ast[2], ctx)
        if not (isinstance(a, list) and isinstance(b, list)):
            raise XPathError("union of non-node-sets")
        return _sort(a + b)
    if k == "neg":
        return -to_number(evaluate(ast[1], ctx))
    if k == "call":
        return _fn(ast[1], ast[2], ctx)
    if k == "bin":
        op = ast[1]
        if op == "or":
            return to_bool(evaluate(ast[2], ctx)) or to_bool(evaluate(ast[3], ctx))
        if op == "and":
            return to_bool(evaluate(ast[2], ctx)) and to_bool(evaluate(ast[3], ctx))
        a, b = evaluate(ast[2], ctx), evaluate(ast[3], ctx)
        if op in ("=", "!=", "<", "<=", ">", ">="):
            return _compare(op, a, b)
        x, y = to_number(a), to_number(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "div":
            if y == 0:
                return float("nan") if x == 0 or math.isnan(x) else math.copysign(math.inf, x) * math.copysign(1, y)
            return x / y
        if op == "mod":
            return math.fmod(x, y) if y != 0 else float("nan")
    raise XPathError("bad expression")


_ast_cache = {}


def compile_expr(expr):
    ast = _ast_cache.get(expr)
    if ast is None:
        ast = Parser(expr).parse()
        if len(_ast_cache) < 1000:
            _ast_cache[expr] = ast
    return ast


def query_text(expr, root):
    """Evaluate expr against root and return the first match's inner text."""
    return to_string(evaluate(compile_expr(expr), Ctx(root)))
