#!/usr/bin/env python3
"""circopt - combinational circuit tool (checker / optimizer)."""

import json
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4
EXIT_NONEQUIV = 10


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class CircError(Exception):
    type_name = "InternalError"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col

    def to_dict(self):
        return {
            "type": self.type_name,
            "message": self.message,
            "file": self.file,
            "line": self.line,
            "col": self.col,
        }


def _err(name, code):
    cls = type(name, (CircError,), {"type_name": name, "exit_code": code})
    return cls


CliUsageError = _err("CliUsageError", EXIT_USAGE)
CircFileNotFoundError = _err("FileNotFoundError", EXIT_USAGE)
CircParseError = _err("CircParseError", EXIT_PARSE)
DeclarationAfterAssignmentError = _err("DeclarationAfterAssignmentError", EXIT_VALIDATION)
DuplicateNameError = _err("DuplicateNameError", EXIT_VALIDATION)
UndefinedNameError = _err("UndefinedNameError", EXIT_VALIDATION)
UnassignedSignalError = _err("UnassignedSignalError", EXIT_VALIDATION)
InputAssignmentError = _err("InputAssignmentError", EXIT_VALIDATION)
MultipleAssignmentError = _err("MultipleAssignmentError", EXIT_VALIDATION)
ArityError = _err("ArityError", EXIT_VALIDATION)
CycleError = _err("CycleError", EXIT_VALIDATION)
MissingInputError = _err("MissingInputError", EXIT_USAGE)
UnknownInputError = _err("UnknownInputError", EXIT_USAGE)
InputValueParseError = _err("InputValueParseError", EXIT_PARSE)
InternalError = _err("InternalError", EXIT_INTERNAL)
WidthMismatchError = _err("WidthMismatchError", EXIT_VALIDATION)
IndexOutOfBoundsError = _err("IndexOutOfBoundsError", EXIT_VALIDATION)
InputWidthMismatchError = _err("InputWidthMismatchError", EXIT_VALIDATION)
RadixNotAllowedIn3ValError = _err("RadixNotAllowedIn3ValError", EXIT_USAGE)
UnknownInputFormatError = _err("UnknownInputFormatError", EXIT_USAGE)
JsonParseError = _err("JsonParseError", EXIT_PARSE)
JsonSchemaError = _err("JsonSchemaError", EXIT_VALIDATION)
BenchParseError = _err("BenchParseError", EXIT_PARSE)
RedefinitionError = _err("RedefinitionError", EXIT_VALIDATION)
UnknownOutputFormatError = _err("UnknownOutputFormatError", EXIT_USAGE)
UnsupportedFeatureError = _err("UnsupportedFeatureError", EXIT_USAGE)
InputLimitExceeded = _err("InputLimitExceeded", EXIT_USAGE)
PortMismatchError = _err("PortMismatchError", EXIT_VALIDATION)


# ---------------------------------------------------------------------------
# Circuit model
# ---------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")

# operator -> (min arity, max arity or None)
OPERATORS = {
    "NOT": (1, 1),
    "BUF": (1, 1),
    "AND": (2, None),
    "OR": (2, None),
    "XOR": (2, None),
    "NAND": (2, None),
    "NOR": (2, None),
    "XNOR": (2, None),
    "MUX": (3, 3),
    "ITE": (3, 3),
    "REDUCE_AND": (1, 1),
    "REDUCE_OR": (1, 1),
    "REDUCE_XOR": (1, 1),
    "EQ": (2, 2),
}

BITWISE_OPS = ("AND", "OR", "XOR", "NAND", "NOR", "XNOR")


class Expr(object):
    """Expression node.

    kind: 'ref' (value=name), 'const' (value=int, width), 'call' (op, args),
          'index' (value=name, hi=lo=bit), 'slice' (value=name, hi, lo),
          'concat' (args)
    """

    __slots__ = ("kind", "value", "op", "args", "line", "col", "width", "hi", "lo")

    def __init__(self, kind, value=None, op=None, args=None, line=None, col=None,
                 width=None, hi=None, lo=None):
        self.kind = kind
        self.value = value
        self.op = op
        self.args = args or []
        self.line = line
        self.col = col
        self.width = width
        self.hi = hi
        self.lo = lo

    def refs(self, out=None):
        """All signal-referencing nodes (ref, index, slice)."""
        if out is None:
            out = []
        if self.kind in ("ref", "index", "slice"):
            out.append(self)
        else:
            for a in self.args:
                a.refs(out)
        return out

    def calls(self, out=None):
        if out is None:
            out = []
        if self.kind == "call":
            out.append(self)
        for a in self.args:
            a.calls(out)
        return out


class Circuit(object):
    def __init__(self):
        self.inputs = []   # names, in declaration order
        self.outputs = []
        self.wires = []
        self.ranges = {}   # name -> (msb, lsb)
        self.assigns = {}  # name -> Expr
        self.assign_order = []

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1

    def interface(self):
        def info(n):
            msb, lsb = self.ranges[n]
            return {"name": n, "msb": msb, "lsb": lsb}
        ins = [info(n) for n in sorted(self.inputs)]
        outs = [info(n) for n in sorted(self.outputs)]
        return ins, outs


def parse_literal(text):
    """Parse a literal string. Returns (value, width) or raises ValueError."""
    t = text.strip()
    if t in ("0", "1"):
        return int(t), 1
    tl = t.lower()
    if "'" in tl:
        size_s, rest = tl.split("'", 1)
        size_s = size_s.replace("_", "")
        if not size_s.isdigit():
            raise ValueError("invalid literal size")
        width = int(size_s)
        if width < 1:
            raise ValueError("literal width must be at least 1")
        if not rest or rest[0] not in "bhd":
            raise ValueError("invalid literal base")
        base = {"b": 2, "h": 16, "d": 10}[rest[0]]
        body = rest[1:].replace("_", "")
        if not body:
            raise ValueError("literal has no digits")
        digits = {2: "01", 16: "0123456789abcdef", 10: "0123456789"}[base]
        if any(ch not in digits for ch in body):
            raise ValueError("invalid digit in literal")
        value = int(body, base)
        if value >= (1 << width):
            raise ValueError("value %d does not fit in %d bits" % (value, width))
        return value, width
    if tl.startswith("0b") or tl.startswith("0x"):
        body = tl[2:].replace("_", "")
        if not body:
            raise ValueError("literal has no digits")
        if tl[1] == "b":
            if any(ch not in "01" for ch in body):
                raise ValueError("invalid binary digit")
            return int(body, 2), len(body)
        if any(ch not in "0123456789abcdef" for ch in body):
            raise ValueError("invalid hex digit")
        return int(body, 16), 4 * len(body)
    raise ValueError("unsupported literal")


# ---------------------------------------------------------------------------
# Lexer / parser for scalar .circ
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return (c.isalpha() and c.isascii()) or c == "_"


def _is_ident_char(c):
    return (c.isalnum() and c.isascii()) or c == "_"


class Token(object):
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # 'ident', 'num', 'punct'
        self.text = text
        self.col = col  # 1-based

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.text, self.col)


def tokenize_line(text, path, lineno):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break  # rest of line is a comment
        if _is_ident_start(c):
            j = i + 1
            while j < n and _is_ident_char(text[j]):
                j += 1
            toks.append(Token("ident", text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and _is_ident_char(text[j]):
                j += 1
            if j < n and text[j] == "'":
                j += 1
                while j < n and _is_ident_char(text[j]):
                    j += 1
            toks.append(Token("num", text[i:j], i + 1))
            i = j
            continue
        if c in "(),=[]{}:":
            toks.append(Token("punct", c, i + 1))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _LineParser(object):
    def __init__(self, toks, text, path, lineno):
        self.toks = toks
        self.pos = 0
        self.path = path
        self.lineno = lineno
        stripped = text.rstrip()
        self.eol_col = max(1, len(stripped))

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def next(self):
        t = self.peek()
        if t is not None:
            self.pos += 1
        return t

    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        if tok is None:
            msg = msg + " (unexpected end of line)"
        return CircParseError(msg, self.path, self.lineno, col)

    def expect_punct(self, ch):
        t = self.next()
        if t is None or t.kind != "punct" or t.text != ch:
            raise self.error("expected '%s'" % ch, t)
        return t

    def parse_expr(self):
        t = self.next()
        if t is None:
            raise self.error("expected expression")
        if t.kind == "num":
            try:
                value, width = parse_literal(t.text)
            except ValueError as e:
                raise self.error("invalid literal %r: %s" % (t.text, e), t)
            return Expr("const", value=value, width=width, line=self.lineno, col=t.col)
        if t.kind == "punct" and t.text == "{":
            args = []
            while True:
                args.append(self.parse_expr())
                p = self.next()
                if p is not None and p.kind == "punct" and p.text == ",":
                    continue
                if p is not None and p.kind == "punct" and p.text == "}":
                    break
                raise self.error("expected ',' or '}'", p)
            return Expr("concat", args=args, line=self.lineno, col=t.col)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self.error("unknown operator %r" % t.text, t)
                self.next()  # '('
                args = []
                p = self.peek()
                if p is not None and p.kind == "punct" and p.text == ")":
                    self.next()
                else:
                    while True:
                        args.append(self.parse_expr())
                        p = self.next()
                        if p is not None and p.kind == "punct" and p.text == ",":
                            continue
                        if p is not None and p.kind == "punct" and p.text == ")":
                            break
                        raise self.error("expected ',' or ')'", p)
                return Expr("call", op=op, args=args, line=self.lineno, col=t.col)
            if t.text in ("X", "x"):
                raise self.error("literal X values are not allowed in .circ files", t)
            p = self.peek()
            if p is not None and p.kind == "punct" and p.text == "[":
                self.next()
                hi = self.parse_int()
                p = self.next()
                if p is not None and p.kind == "punct" and p.text == "]":
                    return Expr("index", value=t.text, hi=hi, lo=hi,
                                line=self.lineno, col=t.col)
                if p is None or p.kind != "punct" or p.text != ":":
                    raise self.error("expected ']' or ':'", p)
                lo = self.parse_int()
                self.expect_punct("]")
                return Expr("slice", value=t.text, hi=hi, lo=lo,
                            line=self.lineno, col=t.col)
            return Expr("ref", value=t.text, line=self.lineno, col=t.col)
        raise self.error("unexpected %r, expected expression" % t.text, t)

    def parse_int(self):
        t = self.next()
        if t is None or t.kind != "num" or not t.text.isdigit():
            raise self.error("expected non-negative integer", t)
        return int(t.text)

    def parse_range(self):
        """Parse optional [msb:lsb] after a declared name."""
        p = self.peek()
        if p is None or p.kind != "punct" or p.text != "[":
            return 0, 0
        self.next()
        msb = self.parse_int()
        self.expect_punct(":")
        lsb_tok = self.peek()
        lsb = self.parse_int()
        self.expect_punct("]")
        if msb < lsb:
            raise self.error("invalid range [%d:%d]: msb must be >= lsb" % (msb, lsb),
                             lsb_tok)
        return msb, lsb


class Statement(object):
    __slots__ = ("kind", "names", "lhs", "expr", "line", "col")

    def __init__(self, kind, line, col, names=None, lhs=None, expr=None):
        self.kind = kind  # 'input' | 'output' | 'wire' | 'assign'
        self.line = line
        self.col = col
        self.names = names or []  # list of (name, col)
        self.lhs = lhs
        self.expr = expr


def parse_statements(text, path):
    stmts = []
    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        if raw.endswith("\r"):
            raw = raw[:-1]
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        toks = tokenize_line(raw, path, lineno)
        if not toks:
            continue
        lp = _LineParser(toks, raw, path, lineno)
        first = toks[0]
        is_decl = (
            first.kind == "ident"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            kind = first.text.lower()
            names = []
            lp.next()
            while lp.peek() is not None:
                t = lp.next()
                if t.kind == "punct" and t.text == ",":
                    continue
                if t.kind != "ident":
                    raise lp.error("expected identifier in %s declaration" % kind, t)
                if t.text.lower() in KEYWORDS:
                    raise lp.error("keyword %r cannot be used as a name" % t.text, t)
                if t.text in ("X", "x"):
                    raise lp.error("'X' is reserved for the unknown literal", t)
                msb, lsb = lp.parse_range()
                names.append((t.text, t.col, msb, lsb))
            if not names:
                raise lp.error("%s declaration requires at least one name" % kind)
            stmts.append(Statement(kind, lineno, first.col, names=names))
            continue
        # assignment
        lhs = lp.next()
        if lhs.kind != "ident":
            raise lp.error("expected declaration or assignment", lhs)
        lp.expect_punct("=")
        expr = lp.parse_expr()
        extra = lp.peek()
        if extra is not None:
            raise lp.error("unexpected %r after expression" % extra.text, extra)
        stmts.append(Statement("assign", lineno, lhs.col, lhs=lhs.text, expr=expr))
    return stmts


def build_circuit(stmts, path):
    c = Circuit()
    kinds = {}  # name -> kind
    seen_assign = False

    # declarations
    for st in stmts:
        if st.kind == "assign":
            seen_assign = True
            continue
        if seen_assign:
            raise DeclarationAfterAssignmentError(
                "%s declaration appears after an assignment" % st.kind,
                path, st.line, st.col)
        for name, col, msb, lsb in st.names:
            if name in kinds:
                raise DuplicateNameError(
                    "name %r is already declared as %s" % (name, kinds[name]),
                    path, st.line, col)
            kinds[name] = st.kind
            c.ranges[name] = (msb, lsb)
            getattr(c, st.kind + "s").append(name)

    # assignments
    assign_line = {}
    for st in stmts:
        if st.kind != "assign":
            continue
        name = st.lhs
        if name not in kinds:
            raise UndefinedNameError(
                "assignment to undeclared signal %r" % name, path, st.line, st.col)
        if kinds[name] == "input":
            raise InputAssignmentError(
                "cannot assign to input %r" % name, path, st.line, st.col)
        if name in c.assigns:
            raise MultipleAssignmentError(
                "signal %r is assigned more than once (first at line %d)"
                % (name, assign_line[name]), path, st.line, st.col)
        for ref in st.expr.refs():
            if ref.value not in kinds:
                raise UndefinedNameError(
                    "undefined name %r" % ref.value, path, ref.line, ref.col)
        for call in st.expr.calls():
            lo, hi = OPERATORS[call.op]
            n = len(call.args)
            if n < lo or (hi is not None and n > hi):
                if hi == lo:
                    want = "exactly %d" % lo
                else:
                    want = "at least %d" % lo
                raise ArityError(
                    "%s expects %s argument(s), got %d" % (call.op, want, n),
                    path, call.line, call.col)
        w = expr_width(st.expr, c, path)
        if w != c.width(name):
            raise WidthMismatchError(
                "width mismatch in assignment to %r: declared width %d, expression width %d"
                % (name, c.width(name), w), path, st.line, st.col)
        c.assigns[name] = st.expr
        c.assign_order.append(name)
        assign_line[name] = st.line

    for name in c.outputs + c.wires:
        if name not in c.assigns:
            raise UnassignedSignalError(
                "%s %r is never assigned" % (kinds[name], name), path)

    check_acyclic(c, path)
    return c


def expr_width(expr, c, path):
    """Compute (and cache) the width of expr, checking width/bounds rules."""
    k = expr.kind
    if k == "const":
        return expr.width
    if k == "ref":
        expr.width = c.width(expr.value)
        return expr.width
    if k in ("index", "slice"):
        msb, lsb = c.ranges[expr.value]
        hi, lo = expr.hi, expr.lo
        if k == "index":
            if not (lsb <= hi <= msb):
                raise IndexOutOfBoundsError(
                    "index %d out of bounds for %r [%d:%d] (width %d)"
                    % (hi, expr.value, msb, lsb, msb - lsb + 1),
                    path, expr.line, expr.col)
        else:
            if hi < lo or not (lsb <= lo and hi <= msb):
                raise IndexOutOfBoundsError(
                    "slice [%d:%d] out of bounds for %r [%d:%d] (width %d)"
                    % (hi, lo, expr.value, msb, lsb, msb - lsb + 1),
                    path, expr.line, expr.col)
        expr.width = hi - lo + 1
        return expr.width
    if k == "concat":
        expr.width = sum(expr_width(a, c, path) for a in expr.args)
        return expr.width
    # call
    ws = [expr_width(a, c, path) for a in expr.args]
    op = expr.op
    if op in ("NOT", "BUF"):
        w = ws[0]
    elif op in BITWISE_OPS:
        for i, wi in enumerate(ws[1:], 1):
            if wi != ws[0]:
                raise WidthMismatchError(
                    "%s operand widths differ: operand 1 has width %d, operand %d has width %d"
                    % (op, ws[0], i + 1, wi), path, expr.line, expr.col)
        w = ws[0]
    elif op in ("MUX", "ITE"):
        if ws[0] != 1:
            raise WidthMismatchError(
                "%s selector must have width 1, got width %d" % (op, ws[0]),
                path, expr.line, expr.col)
        if ws[1] != ws[2]:
            raise WidthMismatchError(
                "%s data operand widths differ: %d vs %d" % (op, ws[1], ws[2]),
                path, expr.line, expr.col)
        w = ws[1]
    elif op.startswith("REDUCE_"):
        w = 1
    elif op == "EQ":
        if ws[0] != ws[1]:
            raise WidthMismatchError(
                "EQ operand widths differ: %d vs %d" % (ws[0], ws[1]),
                path, expr.line, expr.col)
        w = 1
    else:  # pragma: no cover
        raise InternalError("unknown operator %s" % op)
    expr.width = w
    return w


def check_acyclic(c, path):
    deps = {}
    for name, expr in c.assigns.items():
        ds = []
        for r in expr.refs():
            if r.value in c.assigns and r.value not in ds:
                ds.append(r.value)
        deps[name] = ds

    WHITE, GREY, BLACK = 0, 1, 2
    color = dict((n, WHITE) for n in deps)
    for root in c.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GREY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if color[d] == GREY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError(
                        "combinational cycle detected: %s" % " -> ".join(cyc), path)
                if color[d] == WHITE:
                    color[d] = GREY
                    stack.append((d, iter(deps[d])))
                    trail.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                trail.pop()


def read_text(path, parse_err=CircParseError):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except (IOError, OSError) as e:
        raise CircFileNotFoundError(
            "cannot read file %r: %s" % (path, getattr(e, "strerror", None) or e), path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise parse_err("file is not valid UTF-8: %s" % e, path, 1, 1)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def load_circ(path):
    text = read_text(path)
    stmts = parse_statements(text, path)
    return build_circuit(stmts, path)


# ---------------------------------------------------------------------------
# JSON format
# ---------------------------------------------------------------------------

def _is_identifier(s):
    return (isinstance(s, str) and len(s) > 0 and _is_ident_start(s[0])
            and all(_is_ident_char(ch) for ch in s))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_expr_string(text, path, lineno=None):
    """Parse a standalone expression string with the .circ grammar."""
    if "\n" in text or "\r" in text:
        raise CircParseError("expression must be a single line", path, lineno, None)
    toks = tokenize_line(text, path, lineno)
    lp = _LineParser(toks, text, path, lineno)
    expr = lp.parse_expr()
    extra = lp.peek()
    if extra is not None:
        raise lp.error("unexpected %r after expression" % extra.text, extra)
    return expr


def load_json(path):
    text = read_text(path, JsonParseError)
    try:
        doc = json.loads(text)
    except ValueError as e:
        line = getattr(e, "lineno", None)
        col = getattr(e, "colno", None)
        msg = getattr(e, "msg", None) or str(e)
        raise JsonParseError("invalid JSON: %s" % msg, path, line, col)

    def schema(msg):
        return JsonSchemaError(msg, path)

    if not isinstance(doc, dict):
        raise schema("top-level JSON value must be an object")
    for key in ("format_version", "inputs", "outputs", "wires", "assignments"):
        if key not in doc:
            raise schema("missing required field %r" % key)
    fv = doc["format_version"]
    if not _is_int(fv) or fv != 1:
        raise schema("format_version must be exactly 1, got %s" % json.dumps(fv))

    stmts = []
    for kind, key in (("input", "inputs"), ("output", "outputs"), ("wire", "wires")):
        ports = doc[key]
        if not isinstance(ports, list):
            raise schema("%r must be an array" % key)
        names = []
        for i, p in enumerate(ports):
            where = "%s[%d]" % (key, i)
            if not isinstance(p, dict):
                raise schema("%s must be an object" % where)
            for f in ("name", "msb", "lsb"):
                if f not in p:
                    raise schema("%s is missing required field %r" % (where, f))
            name = p["name"]
            if not isinstance(name, str):
                raise schema("%s.name must be a string" % where)
            if not _is_identifier(name):
                raise schema("%s.name %r is not a valid identifier" % (where, name))
            if name.lower() in KEYWORDS or name in ("X", "x"):
                raise schema("%s.name %r is a reserved word" % (where, name))
            msb, lsb = p["msb"], p["lsb"]
            if not _is_int(msb) or not _is_int(lsb):
                raise schema("%s.msb and %s.lsb must be integers" % (where, where))
            if lsb < 0 or msb < lsb:
                raise schema("%s has invalid range [%d:%d]: need msb >= lsb >= 0"
                             % (where, msb, lsb))
            names.append((name, None, msb, lsb))
        if names:
            stmts.append(Statement(kind, None, None, names=names))

    assigns = doc["assignments"]
    if not isinstance(assigns, list):
        raise schema("'assignments' must be an array")
    parsed = []
    for i, a in enumerate(assigns):
        where = "assignments[%d]" % i
        if not isinstance(a, dict):
            raise schema("%s must be an object" % where)
        for f in ("lhs", "rhs"):
            if f not in a:
                raise schema("%s is missing required field %r" % (where, f))
        lhs, rhs = a["lhs"], a["rhs"]
        if not isinstance(lhs, str):
            raise schema("%s.lhs must be a string" % where)
        if not _is_identifier(lhs):
            raise schema("%s.lhs %r is not a valid identifier" % (where, lhs))
        if not isinstance(rhs, str):
            raise schema("%s.rhs must be a string" % where)
        parsed.append((lhs, rhs))
    # Parse all expressions first so syntax errors (exit 2) take precedence.
    for lhs, rhs in parsed:
        expr = parse_expr_string(rhs, path)
        stmts.append(Statement("assign", None, None, lhs=lhs, expr=expr))
    return build_circuit(stmts, path)


# ---------------------------------------------------------------------------
# BENCH format
# ---------------------------------------------------------------------------

BENCH_OPS = {
    "NOT": (1, 1), "BUF": (1, 1),
    "AND": (2, None), "OR": (2, None), "XOR": (2, None),
    "NAND": (2, None), "NOR": (2, None), "XNOR": (2, None),
}


def _bench_tokenize(text, path, lineno):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if c in "()=,":
            toks.append(Token("punct", c, i + 1))
            i += 1
            continue
        if c in "[]":
            raise BenchParseError(
                "bracketed (vector) names are not allowed in BENCH files",
                path, lineno, i + 1)
        if _is_ident_char(c) or c in "'.$":
            j = i
            while j < n and (_is_ident_char(text[j]) or text[j] in "'.$"):
                j += 1
            word = text[i:j]
            if j < n and text[j] in "[]":
                raise BenchParseError(
                    "bracketed (vector) names are not allowed in BENCH files",
                    path, lineno, j + 1)
            if not _is_identifier(word):
                raise BenchParseError(
                    "literals are not allowed in BENCH files (got %r)" % word
                    if word[0].isdigit() or "'" in word else
                    "invalid identifier %r" % word, path, lineno, i + 1)
            toks.append(Token("ident", word, i + 1))
            i = j
            continue
        raise BenchParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _BenchLineParser(_LineParser):
    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        if tok is None:
            msg = msg + " (unexpected end of line)"
        return BenchParseError(msg, self.path, self.lineno, col)

    def parse_expr(self):
        t = self.next()
        if t is None:
            raise self.error("expected expression")
        if t.kind != "ident":
            raise self.error("unexpected %r, expected expression" % t.text, t)
        nxt = self.peek()
        if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
            op = t.text.upper()
            if op not in BENCH_OPS:
                raise self.error("unknown BENCH operator %r" % t.text, t)
            self.next()
            args = []
            p = self.peek()
            if p is not None and p.kind == "punct" and p.text == ")":
                self.next()
            else:
                while True:
                    args.append(self.parse_expr())
                    p = self.next()
                    if p is not None and p.kind == "punct" and p.text == ",":
                        continue
                    if p is not None and p.kind == "punct" and p.text == ")":
                        break
                    raise self.error("expected ',' or ')'", p)
            return Expr("call", op=op, args=args, line=self.lineno, col=t.col)
        return Expr("ref", value=t.text, line=self.lineno, col=t.col)


def load_bench(path):
    text = read_text(path, BenchParseError)
    inputs = []      # (name, line, col)
    outputs = []     # (name, line, col)
    assigns = []     # (lhs, expr, line, col)
    for idx, raw in enumerate(text.split("\n")):
        lineno = idx + 1
        toks = _bench_tokenize(raw, path, lineno)
        if not toks:
            continue
        lp = _BenchLineParser(toks, raw, path, lineno)
        first = lp.next()
        if first.kind != "ident":
            raise lp.error("expected INPUT, OUTPUT or assignment", first)
        nxt = lp.peek()
        kw = first.text.upper()
        if kw in ("INPUT", "OUTPUT") and nxt is not None and nxt.text == "(":
            lp.next()
            nt = lp.next()
            if nt is None or nt.kind != "ident":
                raise lp.error("expected signal name in %s(...)" % kw, nt)
            lp.expect_punct(")")
            extra = lp.peek()
            if extra is not None:
                raise lp.error("unexpected %r after %s(...)" % (extra.text, kw), extra)
            (inputs if kw == "INPUT" else outputs).append((nt.text, lineno, nt.col))
            continue
        if nxt is None or nxt.kind != "punct" or nxt.text != "=":
            raise lp.error("expected INPUT(...), OUTPUT(...) or 'name = OP(...)'", nxt)
        lp.next()
        expr = lp.parse_expr()
        extra = lp.peek()
        if extra is not None:
            raise lp.error("unexpected %r after expression" % extra.text, extra)
        assigns.append((first.text, expr, lineno, first.col))

    c = Circuit()
    defined = {}  # name -> line where defined
    for name, line, col in inputs:
        if name in defined:
            raise RedefinitionError(
                "signal %r is already defined (line %d)" % (name, defined[name]),
                path, line, col)
        defined[name] = line
        c.inputs.append(name)
        c.ranges[name] = (0, 0)
    for lhs, expr, line, col in assigns:
        if lhs in defined:
            raise RedefinitionError(
                "signal %r is already defined (line %d)" % (lhs, defined[lhs]),
                path, line, col)
        defined[lhs] = line
        c.ranges[lhs] = (0, 0)
        c.assigns[lhs] = expr
        c.assign_order.append(lhs)
    out_seen = {}
    for name, line, col in outputs:
        if name not in defined:
            raise UndefinedNameError(
                "OUTPUT references undefined signal %r" % name, path, line, col)
        if name in out_seen:
            raise DuplicateNameError(
                "output %r is declared more than once (line %d)" % (name, out_seen[name]),
                path, line, col)
        out_seen[name] = line
        c.outputs.append(name)
    c.wires = [n for n in c.assign_order if n not in out_seen]
    for lhs, expr, line, col in assigns:
        for ref in expr.refs():
            if ref.value not in defined:
                raise UndefinedNameError(
                    "undefined name %r" % ref.value, path, ref.line, ref.col)
        for call in expr.calls():
            lo, hi = BENCH_OPS[call.op]
            n = len(call.args)
            if n < lo or (hi is not None and n > hi):
                want = ("exactly %d" % lo) if hi == lo else ("at least %d" % lo)
                raise ArityError(
                    "%s expects %s argument(s), got %d" % (call.op, want, n),
                    path, call.line, call.col)
        expr_width(expr, c, path)
    check_acyclic(c, path)
    return c


# ---------------------------------------------------------------------------
# Format dispatch
# ---------------------------------------------------------------------------

FORMATS = ("auto", "circ", "json", "bench")
LOADERS = {"circ": load_circ, "json": load_json, "bench": load_bench}


def detect_format(path, fmt):
    if fmt != "auto":
        return fmt
    lower = path.lower()
    for ext, f in ((".circ", "circ"), (".json", "json"), (".bench", "bench")):
        if lower.endswith(ext):
            return f
    raise UnknownInputFormatError(
        "cannot determine input format from extension of %r "
        "(expected .circ, .json or .bench; use --format)" % path, path)


def load_circuit(path, fmt="auto"):
    """Load a circuit; returns (circuit, resolved_format)."""
    f = detect_format(path, fmt)
    return LOADERS[f](path), f


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt.py [--help] [--version] [--json] [--format auto|circ|json|bench]
                  <command> [args...]

Combinational circuit checker / optimizer.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout
  --format F   Input format: auto (by extension, default), circ, json, bench
  --seed S     Seed (non-negative integer) for randomized checks

Commands:
  check <file>        Parse and validate a circuit file; report its interface
  eval <file> [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit with the given input values
  stats <file>        Report circuit metrics and operator histogram
  lint <file> [--max-input-bits N]
                      Report warnings (unused inputs, constant outputs)
  dot <file> -o <dot_file> [--cone out1,out2,...]
                      Export the circuit as a Graphviz DOT graph
  cone <file> -o <out_file> --outputs y,z [--out-format circ|json]
                      Extract the subcircuit needed for the given outputs
  truth-table <file> --max-input-bits N [--radix bin|hex|dec] [-o <path>]
                   [--out-format csv|json]
                      Print the exhaustive truth table (2val)
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z]
                      Check functional equivalence (exit 10 if different)
  opt <file> -o <out_file> [--out-format circ|json|bench]
                   [--pipeline default|clean|area|depth] [--passes p1,p2,...]
                   [--max-iters K] [--fanin-limit none|2|3|4]
                   [--rename keep|compact] [--report report.json]
                   [--verify --max-input-bits N [--trials T]]
                      Optimize the circuit (passes: normalize, constfold,
                      algebra, cse, dce, fanin)

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check", "eval", "stats", "lint", "dot", "cone", "truth-table", "equiv",
            "opt")


class Output(object):
    def __init__(self, json_mode):
        self.json_mode = json_mode
        self.fmt = "auto"
        self.seed = None

    def emit_json(self, obj):
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def success(self, command, payload, text):
        if self.json_mode:
            obj = {"ok": True, "command": command}
            obj.update(payload)
            self.emit_json(obj)
        else:
            if text:
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return EXIT_OK

    def error(self, command, err):
        if self.json_mode:
            self.emit_json({
                "ok": False,
                "command": command,
                "exit_code": err.exit_code,
                "error": err.to_dict(),
            })
        else:
            loc = ""
            if err.file is not None:
                loc = err.file
                if err.line is not None:
                    loc += ":%d" % err.line
                    if err.col is not None:
                        loc += ":%d" % err.col
                loc += ": "
            sys.stderr.write("%serror: %s: %s\n" % (loc, err.type_name, err.message))
        return err.exit_code


def cmd_check(args, out):
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
    if len(args) < 1:
        raise CliUsageError("check: missing required argument <file.circ>")
    if len(args) > 1:
        raise CliUsageError("check: unexpected extra arguments: %s" % " ".join(args[1:]))
    path = args[0]
    c, fmt = load_circuit(path, out.fmt)
    ins, outs = c.interface()
    text = "OK: %s\ninputs: %s\noutputs: %s" % (
        path,
        " ".join(i["name"] for i in ins),
        " ".join(o["name"] for o in outs),
    )
    return out.success("check", {"format": fmt, "inputs": ins, "outputs": outs}, text)


def parse_bit(text, what):
    t = text.strip()
    if t in ("0", "1"):
        return int(t)
    tl = t.lower().replace("_", "")
    for pre in ("0b", "0x", "0d", "1'b", "1'h", "1'd"):
        if tl.startswith(pre) and len(tl) > len(pre):
            body = tl[len(pre):]
            if all(ch == "0" for ch in body[:-1]) and body[-1] in "01":
                return int(body[-1])
            break
    raise InputValueParseError(
        "invalid value %r for %s (expected 0 or 1)" % (text, what))


def _fold(fn, v):
    acc = v[0]
    for x in v[1:]:
        acc = fn(acc, x)
    return acc


def _and(v, m):
    return _fold(lambda a, b: a & b, v)


def _or(v, m):
    return _fold(lambda a, b: a | b, v)


def _xor(v, m):
    return _fold(lambda a, b: a ^ b, v)


def _parity(x):
    return bin(x).count("1") & 1


# Each takes (values, mask of first operand) -> int result
OP_FUNCS = {
    "NOT": lambda v, m: ~v[0] & m,
    "BUF": lambda v, m: v[0],
    "AND": _and,
    "OR": _or,
    "XOR": _xor,
    "NAND": lambda v, m: ~_and(v, m) & m,
    "NOR": lambda v, m: ~_or(v, m) & m,
    "XNOR": lambda v, m: ~_xor(v, m) & m,
    "MUX": lambda v, m: v[1] if v[0] else v[2],
    "ITE": lambda v, m: v[1] if v[0] else v[2],
    "REDUCE_AND": lambda v, m: int(v[0] == m),
    "REDUCE_OR": lambda v, m: int(v[0] != 0),
    "REDUCE_XOR": lambda v, m: _parity(v[0]),
    "EQ": lambda v, m: int(v[0] == v[1]),
}


def topo_order(c):
    order = []
    state = set()
    for root in c.assign_order:
        if root in state:
            continue
        state.add(root)
        stack = [(root, iter([r.value for r in c.assigns[root].refs()]))]
        while stack:
            node, it = stack[-1]
            pushed = False
            for d in it:
                if d in c.assigns and d not in state:
                    state.add(d)
                    stack.append((d, iter([r.value for r in c.assigns[d].refs()])))
                    pushed = True
                    break
            if not pushed:
                stack.pop()
                order.append(node)
    return order


def eval_expr(expr, values, c):
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        k = node.kind
        if k == "const":
            results.append(node.value)
        elif k == "ref":
            results.append(values[node.value])
        elif k in ("index", "slice"):
            lsb = c.ranges[node.value][1]
            v = values[node.value] >> (node.lo - lsb)
            results.append(v & ((1 << (node.hi - node.lo + 1)) - 1))
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        elif k == "concat":
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            acc = 0
            for a, v in zip(node.args, vals):
                acc = (acc << a.width) | v
            results.append(acc)
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            idx = 1 if node.op in ("MUX", "ITE") else 0
            mask = (1 << node.args[idx].width) - 1
            results.append(OP_FUNCS[node.op](vals, mask))
    return results[0]


def evaluate(c, inputs):
    """Evaluate all signals of circuit c given dict input name -> 0/1."""
    values = dict(inputs)
    for name in topo_order(c):
        values[name] = eval_expr(c.assigns[name], values, c)
    return values


def _opt_value(args, i, opt):
    a = args[i]
    if a == opt:
        if i + 1 >= len(args):
            raise CliUsageError("%s requires a value" % opt)
        return args[i + 1], i + 2
    return a[len(opt) + 1:], i + 1


def cmd_eval(args, out):
    path = None
    sets = []
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    default_raw = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            val, i = _opt_value(args, i, "--set")
            if "=" not in val or not val.split("=", 1)[0].strip():
                raise CliUsageError("eval: --set expects name=value, got %r" % val)
            name, v = val.split("=", 1)
            sets.append((name.strip(), v))
        elif a == "--default" or a.startswith("--default="):
            val, i = _opt_value(args, i, "--default")
            default_raw = val
        elif a == "--radix" or a.startswith("--radix="):
            val, i = _opt_value(args, i, "--radix")
            radix = val.strip().lower()
            if radix not in ("bin", "hex", "dec"):
                raise CliUsageError("eval: --radix must be one of bin, hex, dec (got %r)" % val)
        elif a == "--mode" or a.startswith("--mode="):
            val, i = _opt_value(args, i, "--mode")
            mode = val.strip().lower()
            if mode not in ("2val", "3val"):
                raise CliUsageError("eval: --mode must be one of 2val, 3val (got %r)" % val)
        elif a == "--allow-extra":
            allow_extra = True
            i += 1
        elif a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        else:
            if path is not None:
                raise CliUsageError("eval: unexpected extra argument: %s" % a)
            path = a
            i += 1
    if path is None:
        raise CliUsageError("eval: missing required argument <file.circ>")
    if mode == "3val" and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix)
    if default_raw is not None:
        if mode == "3val" and default_raw.strip().lower() == "x":
            default = "X"
        else:
            default = parse_bit(default_raw, "--default")
    if mode == "3val":
        return eval_3val(path, sets, default, allow_extra, out)

    c, _fmt = load_circuit(path, out.fmt)
    inset = set(c.inputs)
    values = {}
    unknown = []
    for name, v in sets:
        try:
            val, width = parse_literal(v)
        except ValueError as e:
            raise InputValueParseError(
                "invalid value %r for input %r: %s" % (v, name, e))
        if name not in inset:
            if name not in unknown:
                unknown.append(name)
            continue
        want = c.width(name)
        if width != want:
            raise InputWidthMismatchError(
                "input %r has width %d but value %r has width %d"
                % (name, want, v, width))
        values[name] = val
    if unknown and not allow_extra:
        raise UnknownInputError(
            "unknown input%s: %s" % ("s" if len(unknown) > 1 else "", ", ".join(unknown)))
    missing = [n for n in sorted(c.inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError(
                "missing value for input%s: %s" % ("s" if len(missing) > 1 else "",
                                                   ", ".join(missing)))
        for n in missing:
            values[n] = ((1 << c.width(n)) - 1) if default else 0

    result = evaluate(c, values)
    outs = []
    for n in sorted(c.outputs):
        msb, lsb = c.ranges[n]
        outs.append({"name": n, "msb": msb, "lsb": lsb,
                     "value": format_value(result[n], msb - lsb + 1, radix)})
    text = "\n".join("%s=%s" % (o["name"], o["value"]) for o in outs)
    return out.success("eval", {"mode": "2val", "radix": radix, "outputs": outs}, text)


def parse_literal3(text):
    """Parse a 3-valued runtime literal. Returns (value, xmask, width)."""
    t = text.strip()
    tl = t.lower()
    if tl == "x":
        return 0, 1, 1
    body = None
    width = None
    if "'" in tl:
        size_s, rest = tl.split("'", 1)
        if rest.startswith("b"):
            size_s = size_s.replace("_", "")
            if not size_s.isdigit():
                raise ValueError("invalid literal size")
            width = int(size_s)
            if width < 1:
                raise ValueError("literal width must be at least 1")
            body = rest[1:]
    elif tl.startswith("0b"):
        body = tl[2:]
    if body is None or "x" not in body:
        v, w = parse_literal(t)
        return v, 0, w
    body = body.replace("_", "")
    if not body:
        raise ValueError("literal has no digits")
    if any(ch not in "01x" for ch in body):
        raise ValueError("invalid binary digit")
    v = int(body.replace("x", "0"), 2)
    x = int(body.replace("1", "0").replace("x", "1"), 2)
    if width is None:
        width = len(body)
    elif (v | x) >= (1 << width):
        raise ValueError("value does not fit in %d bits" % width)
    return v, x, width


# 3-valued values are (value_bits, x_mask) pairs; value bits are 0 where X.

def _t_not(a, m):
    v, x = a
    return (~v & ~x & m, x)


def _t_and(a, b, m):
    k0 = (~a[0] & ~a[1] & m) | (~b[0] & ~b[1] & m)
    one = a[0] & b[0]
    return (one, m & ~k0 & ~one)


def _t_or(a, b, m):
    one = (a[0] | b[0]) & m
    k0 = (~a[0] & ~a[1]) & (~b[0] & ~b[1]) & m
    return (one, m & ~k0 & ~one)


def _t_xor(a, b, m):
    x = (a[1] | b[1]) & m
    return ((a[0] ^ b[0]) & ~x & m, x)


def _t_fold(fn, vals, m):
    acc = vals[0]
    for b in vals[1:]:
        acc = fn(acc, b, m)
    return acc


def _t_mux(vals, m):
    s, a, b = vals
    if s[1]:
        diff = ((a[0] ^ b[0]) | a[1] | b[1]) & m
        return (a[0] & ~diff, diff)
    return a if s[0] else b


def _t_reduce_and(a, m):
    if ~a[0] & ~a[1] & m:
        return (0, 0)
    return (0, 1) if a[1] else (1, 0)


def _t_reduce_or(a, m):
    if a[0]:
        return (1, 0)
    return (0, 1) if a[1] else (0, 0)


def _t_reduce_xor(a, m):
    if a[1]:
        return (0, 1)
    return (_parity(a[0]), 0)


def _t_eq(a, b, m):
    if (a[0] ^ b[0]) & ~a[1] & ~b[1] & m:
        return (0, 0)
    return (0, 1) if (a[1] | b[1]) else (1, 0)


OP_FUNCS3 = {
    "NOT": lambda v, m: _t_not(v[0], m),
    "BUF": lambda v, m: v[0],
    "AND": lambda v, m: _t_fold(_t_and, v, m),
    "OR": lambda v, m: _t_fold(_t_or, v, m),
    "XOR": lambda v, m: _t_fold(_t_xor, v, m),
    "NAND": lambda v, m: _t_not(_t_fold(_t_and, v, m), m),
    "NOR": lambda v, m: _t_not(_t_fold(_t_or, v, m), m),
    "XNOR": lambda v, m: _t_not(_t_fold(_t_xor, v, m), m),
    "MUX": _t_mux,
    "ITE": _t_mux,
    "REDUCE_AND": lambda v, m: _t_reduce_and(v[0], m),
    "REDUCE_OR": lambda v, m: _t_reduce_or(v[0], m),
    "REDUCE_XOR": lambda v, m: _t_reduce_xor(v[0], m),
    "EQ": lambda v, m: _t_eq(v[0], v[1], m),
}


def eval_expr3(expr, values, c):
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        k = node.kind
        if k == "const":
            results.append((node.value, 0))
        elif k == "ref":
            results.append(values[node.value])
        elif k in ("index", "slice"):
            lsb = c.ranges[node.value][1]
            sh = node.lo - lsb
            mk = (1 << (node.hi - node.lo + 1)) - 1
            v, x = values[node.value]
            results.append(((v >> sh) & mk, (x >> sh) & mk))
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        elif k == "concat":
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            av = ax = 0
            for a, (v, x) in zip(node.args, vals):
                av = (av << a.width) | v
                ax = (ax << a.width) | x
            results.append((av, ax))
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            idx = 1 if node.op in ("MUX", "ITE") else 0
            mask = (1 << node.args[idx].width) - 1
            results.append(OP_FUNCS3[node.op](vals, mask))
    return results[0]


def evaluate3(c, inputs):
    values = dict(inputs)
    for name in topo_order(c):
        values[name] = eval_expr3(c.assigns[name], values, c)
    return values


def format_value3(v, x, width):
    digits = []
    for i in range(width - 1, -1, -1):
        if (x >> i) & 1:
            digits.append("X")
        else:
            digits.append(str((v >> i) & 1))
    s = "".join(digits)
    return s if width == 1 else "0b" + s


def eval_3val(path, sets, default, allow_extra, out):
    c, _fmt = load_circuit(path, out.fmt)
    inset = set(c.inputs)
    values = {}
    unknown = []
    for name, v in sets:
        try:
            val, xm, width = parse_literal3(v)
        except ValueError as e:
            raise InputValueParseError(
                "invalid value %r for input %r: %s" % (v, name, e))
        if name not in inset:
            if name not in unknown:
                unknown.append(name)
            continue
        want = c.width(name)
        if width != want:
            raise InputWidthMismatchError(
                "input %r has width %d but value %r has width %d"
                % (name, want, v, width))
        values[name] = (val, xm)
    if unknown and not allow_extra:
        raise UnknownInputError(
            "unknown input%s: %s" % ("s" if len(unknown) > 1 else "", ", ".join(unknown)))
    missing = [n for n in sorted(c.inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError(
                "missing value for input%s: %s" % ("s" if len(missing) > 1 else "",
                                                   ", ".join(missing)))
        for n in missing:
            full = (1 << c.width(n)) - 1
            if default == "X":
                values[n] = (0, full)
            else:
                values[n] = (full if default else 0, 0)

    result = evaluate3(c, values)
    outs = []
    for n in sorted(c.outputs):
        msb, lsb = c.ranges[n]
        v, x = result[n]
        outs.append({"name": n, "msb": msb, "lsb": lsb,
                     "value": format_value3(v, x, msb - lsb + 1)})
    text = "\n".join("%s=%s" % (o["name"], o["value"]) for o in outs)
    return out.success("eval", {"mode": "3val", "radix": "bin", "outputs": outs}, text)


def format_value(value, width, radix):
    if width == 1:
        return str(value & 1)
    if radix == "dec":
        return str(value)
    if radix == "hex":
        return "0x" + format(value, "0%dx" % ((width + 3) // 4))
    return "0b" + format(value, "0%db" % width)


# ---------------------------------------------------------------------------
# Analysis: stats / lint / dot
# ---------------------------------------------------------------------------

HIST_CATEGORIES = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT",
                   "OR", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def op_category(expr):
    if expr.kind == "concat":
        return "CONCAT"
    if expr.kind == "call":
        return "MUX" if expr.op == "ITE" else expr.op
    return "BUF"


def expr_deps(expr):
    """Base signal names referenced by expr, with duplicates, in order."""
    return [r.value for r in expr.refs()]


def _parse_file_args(args, cmd, value_opts=()):
    """Parse '<file>' plus options taking a value. Returns (path, {opt: val})."""
    path = None
    opts = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = None
        for opt in value_opts:
            if a == opt or a.startswith(opt + "="):
                matched = opt
                break
        if matched:
            val, i = _opt_value(args, i, matched)
            opts[matched] = val
        elif a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        else:
            if path is not None:
                raise CliUsageError("%s: unexpected extra argument: %s" % (cmd, a))
            path = a
            i += 1
    if path is None:
        raise CliUsageError("%s: missing required argument <circuit_file>" % cmd)
    return path, opts


def compute_depths(c):
    depth = {}
    for n in c.inputs:
        depth[n] = 0
    for name in topo_order(c):
        ds = [depth[d] for d in expr_deps(c.assigns[name])]
        depth[name] = 1 + (max(ds) if ds else 0)
    return depth


def cmd_stats(args, out):
    path, _ = _parse_file_args(args, "stats")
    c, _fmt = load_circuit(path, out.fmt)
    payload = circuit_stats(c)
    hist = payload["op_histogram"]
    lines = ["%s: %d" % (k, payload[k]) for k in
             ("inputs_count", "outputs_count", "wires_count", "assignments_count",
              "edges_count", "depth")]
    lines.append("op_histogram:")
    lines.extend("  %s: %d" % (k, v) for k, v in hist.items())
    return out.success("stats", payload, "\n".join(lines))


def backward_cone(c, roots):
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in c.assigns:
            stack.extend(expr_deps(c.assigns[n]))
    return seen


# --- bit-parallel exhaustive evaluation (truth tables as Python ints) ---

def _tt_eval(expr, vals, c, full):
    """Evaluate expr to a list of per-bit truth tables (index 0 = LSB)."""
    k = expr.kind
    if k == "const":
        return [full if (expr.value >> i) & 1 else 0 for i in range(expr.width)]
    if k == "ref":
        return vals[expr.value]
    if k in ("index", "slice"):
        lsb = c.ranges[expr.value][1]
        return vals[expr.value][expr.lo - lsb:expr.hi - lsb + 1]
    args = [_tt_eval(a, vals, c, full) for a in expr.args]
    if k == "concat":
        res = []
        for a in reversed(args):
            res.extend(a)
        return res
    op = expr.op
    if op == "BUF":
        return args[0]
    if op == "NOT":
        return [full ^ b for b in args[0]]
    if op in BITWISE_OPS:
        base = op[1:] if op in ("NAND", "NOR", "XNOR") else op
        res = list(args[0])
        for a in args[1:]:
            if base == "AND":
                res = [x & y for x, y in zip(res, a)]
            elif base == "OR":
                res = [x | y for x, y in zip(res, a)]
            else:
                res = [x ^ y for x, y in zip(res, a)]
        if op != base:
            res = [full ^ x for x in res]
        return res
    if op in ("MUX", "ITE"):
        s = args[0][0]
        ns = full ^ s
        return [(s & x) | (ns & y) for x, y in zip(args[1], args[2])]
    if op == "REDUCE_AND":
        acc = full
        for b in args[0]:
            acc &= b
        return [acc]
    if op == "REDUCE_OR":
        acc = 0
        for b in args[0]:
            acc |= b
        return [acc]
    if op == "REDUCE_XOR":
        acc = 0
        for b in args[0]:
            acc ^= b
        return [acc]
    if op == "EQ":
        acc = full
        for x, y in zip(args[0], args[1]):
            acc &= full ^ (x ^ y)
        return [acc]
    raise InternalError("unknown operator %s" % op)  # pragma: no cover


def constant_outputs(c, total_bits):
    rows = 1 << total_bits
    full = (1 << rows) - 1
    vals = {}
    var = 0
    for n in c.inputs:
        bits = []
        for _ in range(c.width(n)):
            half = 1 << var
            period = half << 1
            block = ((1 << half) - 1) << half
            bits.append((full // ((1 << period) - 1)) * block)
            var += 1
        vals[n] = bits
    for name in topo_order(c):
        vals[name] = _tt_eval(c.assigns[name], vals, c, full)
    result = {}
    for o in c.outputs:
        bits = vals[o]
        if all(b == 0 or b == full for b in bits):
            v = 0
            for i, b in enumerate(bits):
                if b:
                    v |= 1 << i
            result[o] = v
    return result


def cmd_lint(args, out):
    path, opts = _parse_file_args(args, "lint", ("--max-input-bits",))
    limit = 16
    if "--max-input-bits" in opts:
        raw = opts["--max-input-bits"].strip()
        if not raw.isdigit():
            raise CliUsageError(
                "lint: --max-input-bits must be a non-negative integer (got %r)"
                % opts["--max-input-bits"])
        limit = int(raw)
    c, _fmt = load_circuit(path, out.fmt)
    warnings = []
    used = backward_cone(c, c.outputs)
    for n in c.inputs:
        if n not in used:
            warnings.append({"type": "UnusedInputWarning", "name": n,
                             "message": "input '%s' is not used by any output" % n})
    total = sum(c.width(n) for n in c.inputs)
    if total <= limit:
        for o, v in constant_outputs(c, total).items():
            w = c.width(o)
            vs = str(v) if w == 1 else "0b" + format(v, "0%db" % w)
            warnings.append({"type": "ConstantOutputWarning", "name": o,
                             "message": "output '%s' is constant" % o, "value": vs})
    else:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": "constant output check skipped: %d input bits exceeds limit %d"
                       % (total, limit)})
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    lines = []
    for w in warnings:
        line = "warning: %s: %s" % (w["type"], w["message"])
        if "value" in w:
            line += " (value %s)" % w["value"]
        lines.append(line)
    if not lines:
        lines.append("no warnings")
    return out.success("lint", {"warnings": warnings}, "\n".join(lines))


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _sig_label(c, n):
    msb, lsb = c.ranges[n]
    if msb == 0 and lsb == 0:
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def build_dot(c, cone=None):
    keep = backward_cone(c, cone) if cone is not None else None
    inputs = set(c.inputs)
    lines = set()

    def node_id(n):
        return ("in:" if n in inputs else "sig:") + n

    for n in c.inputs:
        if keep is None or n in keep:
            lines.add("  %s [label=%s];" % (_dot_quote("in:" + n),
                                            _dot_quote(_sig_label(c, n))))
    for name in c.assign_order:
        if keep is not None and name not in keep:
            continue
        e = c.assigns[name]
        op = _dot_quote("op:" + name)
        sig = _dot_quote("sig:" + name)
        lines.add("  %s [label=%s];" % (sig, _dot_quote(_sig_label(c, name))))
        lines.add("  %s [label=%s];" % (op, _dot_quote(op_category(e))))
        for d in expr_deps(e):
            lines.add("  %s -> %s;" % (_dot_quote(node_id(d)), op))
        lines.add("  %s -> %s;" % (op, sig))
    return "digraph circopt {\n" + "".join(l + "\n" for l in sorted(lines)) + "}\n"


def cmd_dot(args, out):
    path, opts = _parse_file_args(args, "dot", ("-o", "--output", "--cone"))
    dot_path = opts.get("-o", opts.get("--output"))
    if dot_path is None or dot_path == "":
        raise CliUsageError("dot: missing required option -o <dot_file>")
    c, _fmt = load_circuit(path, out.fmt)
    cone = None
    if "--cone" in opts:
        cone = [n.strip() for n in opts["--cone"].split(",") if n.strip()]
        outset = set(c.outputs)
        bad = [n for n in cone if n not in outset]
        if bad:
            raise UndefinedNameError("unknown output: %s" % ", ".join(bad))
    text = build_dot(c, cone)
    try:
        with open(dot_path, "w") as f:
            f.write(text)
    except (IOError, OSError) as e:
        raise CliUsageError("cannot write file %r: %s"
                            % (dot_path, getattr(e, "strerror", None) or e))
    return out.success("dot", {"dot_path": dot_path}, "wrote %s" % dot_path)


# ---------------------------------------------------------------------------
# Canonical writing / cone extraction
# ---------------------------------------------------------------------------

ASSOC_OPS = ("AND", "OR", "XOR")


def format_expr(e):
    """Format an expression canonically (flattening/sorting associative ops)."""
    k = e.kind
    if k == "const":
        if e.width == 1:
            return str(e.value & 1)
        return "0b" + format(e.value, "0%db" % e.width)
    if k == "ref":
        return e.value
    if k == "index":
        return "%s[%d]" % (e.value, e.hi)
    if k == "slice":
        return "%s[%d:%d]" % (e.value, e.hi, e.lo)
    if k == "concat":
        return "{" + ", ".join(format_expr(a) for a in e.args) + "}"
    op = e.op.upper()
    if op in ASSOC_OPS:
        flat = []
        stack = list(reversed(e.args))
        while stack:
            a = stack.pop()
            if a.kind == "call" and a.op.upper() == op:
                stack.extend(reversed(a.args))
            else:
                flat.append(format_expr(a))
        flat.sort()
        return "%s(%s)" % (op, ", ".join(flat))
    return "%s(%s)" % (op, ", ".join(format_expr(a) for a in e.args))


def canonical_assign_order(c, names):
    """Dependency order over `names`; ties broken by LHS name."""
    import heapq
    nameset = set(names)
    deps = {}
    users = dict((n, []) for n in nameset)
    for n in nameset:
        ds = set(d for d in expr_deps(c.assigns[n]) if d in nameset)
        deps[n] = len(ds)
        for d in ds:
            users[d].append(n)
    heap = [n for n in nameset if deps[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            deps[u] -= 1
            if deps[u] == 0:
                heapq.heappush(heap, u)
    return order


def _decl(c, n):
    msb, lsb = c.ranges[n]
    if msb == 0 and lsb == 0:
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def write_circ_text(c, order=None):
    lines = []
    if c.inputs:
        lines.append("input " + " ".join(_decl(c, n) for n in sorted(c.inputs)))
    lines.append("output " + " ".join(_decl(c, n) for n in sorted(c.outputs)))
    if c.wires:
        lines.append("wire " + " ".join(_decl(c, n) for n in sorted(c.wires)))
    lines.append("")
    if order is None:
        order = canonical_assign_order(c, list(c.assigns))
    for n in order:
        lines.append("%s = %s" % (n, format_expr(c.assigns[n])))
    return "\n".join(lines) + "\n"


def write_json_text(c, order=None):
    if order is None:
        order = canonical_assign_order(c, list(c.assigns))

    def ports(names):
        return [{"name": n, "msb": c.ranges[n][0], "lsb": c.ranges[n][1]}
                for n in sorted(names)]
    doc = {
        "format_version": 1,
        "inputs": ports(c.inputs),
        "outputs": ports(c.outputs),
        "wires": ports(c.wires),
        "assignments": [{"lhs": n, "rhs": format_expr(c.assigns[n])}
                        for n in order],
    }
    return json.dumps(doc, indent=2) + "\n"


def extract_cone(c, outs):
    keep = backward_cone(c, outs)
    nc = Circuit()
    outset = set(outs)
    nc.inputs = [n for n in c.inputs if n in keep]
    nc.outputs = list(outs)
    nc.wires = [n for n in c.assign_order if n in keep and n not in outset]
    for n in nc.inputs + nc.outputs + nc.wires:
        nc.ranges[n] = c.ranges[n]
    for n in c.assign_order:
        if n in keep:
            nc.assigns[n] = c.assigns[n]
            nc.assign_order.append(n)
    return nc


def _parse_name_list(raw, opt):
    names = []
    for n in raw.split(","):
        n = n.strip()
        if n and n not in names:
            names.append(n)
    if not names:
        raise CliUsageError("%s requires at least one name" % opt)
    return names


def _write_file(path, text):
    try:
        with open(path, "w", newline="\n") as f:
            f.write(text)
    except (IOError, OSError) as e:
        raise CliUsageError("cannot write file %r: %s"
                            % (path, getattr(e, "strerror", None) or e))


def cmd_cone(args, out):
    path, opts = _parse_file_args(args, "cone",
                                  ("-o", "--output", "--outputs", "--out-format"))
    out_path = opts.get("-o", opts.get("--output"))
    if not out_path:
        raise CliUsageError("cone: missing required option -o <out_file>")
    if "--outputs" not in opts:
        raise CliUsageError("cone: missing required option --outputs")
    names = _parse_name_list(opts["--outputs"], "--outputs")
    ofmt = opts.get("--out-format")
    if ofmt is not None:
        ofmt = ofmt.strip().lower()
        if ofmt == "bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        if ofmt not in ("circ", "json"):
            raise CliUsageError("cone: --out-format must be circ or json (got %r)"
                                % opts["--out-format"])
    else:
        lower = out_path.lower()
        if lower.endswith(".circ"):
            ofmt = "circ"
        elif lower.endswith(".json"):
            ofmt = "json"
        else:
            raise UnknownOutputFormatError(
                "cannot infer output format from extension of %r "
                "(expected .circ or .json; use --out-format)" % out_path, out_path)
    c, _fmt = load_circuit(path, out.fmt)
    outset = set(c.outputs)
    bad = [n for n in names if n not in outset]
    if bad:
        raise UndefinedNameError("unknown output: %s" % ", ".join(bad), path)
    nc = extract_cone(c, names)
    text = write_circ_text(nc) if ofmt == "circ" else write_json_text(nc)
    _write_file(out_path, text)
    return out.success("cone", {"out_path": out_path}, "wrote %s" % out_path)


# ---------------------------------------------------------------------------
# Exhaustive / randomized evaluation helpers
# ---------------------------------------------------------------------------

def _parse_nonneg(raw, opt, cmd, positive=False):
    r = raw.strip()
    if not r.isdigit() or (positive and int(r) == 0):
        raise CliUsageError("%s: %s must be a %s integer (got %r)"
                            % (cmd, opt, "positive" if positive else "non-negative", raw))
    return int(r)


def input_layout(c):
    """Sorted inputs with their shift in the global row index (MSB first)."""
    names = sorted(c.inputs)
    layout = []
    shift = sum(c.width(n) for n in names)
    for n in names:
        shift -= c.width(n)
        layout.append((n, shift, c.width(n)))
    return layout


def exhaustive_input_tts(c, layout, total):
    rows = 1 << total
    full = (1 << rows) - 1
    vals = {}
    for n, shift, w in layout:
        bits = []
        for i in range(w):
            v = shift + i
            half = 1 << v
            period = half << 1
            block = ((1 << half) - 1) << half
            bits.append((full // ((1 << period) - 1)) * block)
        vals[n] = bits
    return vals, full


def eval_tts(c, vals, full, names):
    vals = dict(vals)
    for n in topo_order(c):
        vals[n] = _tt_eval(c.assigns[n], vals, c, full)
    return dict((n, vals[n]) for n in names)


def _value_at(bits, r):
    v = 0
    for i, b in enumerate(bits):
        if (b >> r) & 1:
            v |= 1 << i
    return v


def cmd_truth_table(args, out):
    path, opts = _parse_file_args(args, "truth-table",
                                  ("--max-input-bits", "--radix", "-o", "--output",
                                   "--out-format", "--mode"))
    if "--max-input-bits" not in opts:
        raise CliUsageError("truth-table: missing required option --max-input-bits N")
    limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits", "truth-table")
    radix = opts.get("--radix", "bin").strip().lower()
    if radix not in ("bin", "hex", "dec"):
        raise CliUsageError("truth-table: --radix must be one of bin, hex, dec (got %r)"
                            % opts["--radix"])
    mode = opts.get("--mode", "2val").strip().lower()
    if mode == "3val":
        raise UnsupportedFeatureError("truth-table supports only --mode 2val")
    if mode != "2val":
        raise CliUsageError("truth-table: --mode must be one of 2val, 3val (got %r)"
                            % opts["--mode"])
    out_path = opts.get("-o", opts.get("--output"))
    if out_path == "":
        raise CliUsageError("truth-table: -o requires a value")
    ofmt = opts.get("--out-format")
    if ofmt is not None:
        ofmt = ofmt.strip().lower()
        if ofmt not in ("csv", "json"):
            raise CliUsageError("truth-table: --out-format must be csv or json (got %r)"
                                % opts["--out-format"])
    elif out_path is not None and out_path.lower().endswith(".json"):
        ofmt = "json"
    else:
        ofmt = "csv"

    c, _fmt = load_circuit(path, out.fmt)
    layout = input_layout(c)
    total = sum(w for _n, _s, w in layout)
    if total > limit:
        raise InputLimitExceeded(
            "circuit has %d input bits, exceeding --max-input-bits %d" % (total, limit),
            path)
    outs = sorted(c.outputs)
    vals, full = exhaustive_input_tts(c, layout, total)
    tts = eval_tts(c, vals, full, outs)
    rows = 1 << total
    # Per output bit, a string of row bits indexed by row number.
    strs = {}
    for o in outs:
        strs[o] = [format(b, "0%db" % rows)[::-1] for b in tts[o]]

    ins_info, outs_info = c.interface()
    header = [n for n, _s, _w in layout] + outs
    csv_lines = [",".join(header)]
    json_rows = []
    for r in range(rows):
        iv = []
        for n, shift, w in layout:
            iv.append(format_value((r >> shift) & ((1 << w) - 1), w, radix))
        ov = []
        for o in outs:
            v = 0
            for i, s in enumerate(strs[o]):
                if s[r] == "1":
                    v |= 1 << i
            ov.append(format_value(v, c.width(o), radix))
        if out.json_mode or ofmt == "json":
            json_rows.append({
                "inputs": dict(zip([n for n, _s, _w in layout], iv)),
                "outputs": dict(zip(outs, ov)),
            })
        if not out.json_mode or ofmt == "csv":
            csv_lines.append(",".join(iv + ov))
    csv_text = "\n".join(csv_lines) + "\n"
    doc = {"ok": True, "command": "truth-table", "radix": radix,
           "inputs": ins_info, "outputs": outs_info, "rows": json_rows}
    if out_path is not None:
        if ofmt == "json":
            _write_file(out_path, json.dumps(doc, separators=(",", ":")) + "\n")
        else:
            _write_file(out_path, csv_text)
    if out.json_mode:
        out.emit_json(doc)
    elif out_path is None:
        if ofmt == "json":
            out.emit_json(doc)
        else:
            sys.stdout.write(csv_text)
    return EXIT_OK


def _ports(c, names):
    return dict((n, c.ranges[n]) for n in names)


def run_equiv(ca, cb, compared, limit, trials, seed):
    layout = input_layout(ca)
    total = sum(w for _n, _s, w in layout)
    if total <= limit:
        method = "exhaustive"
        vals, full = exhaustive_input_tts(ca, layout, total)
        count = 1 << total
    else:
        import random
        method = "randomized"
        rng = random.Random(seed)
        count = trials
        full = (1 << trials) - 1
        # vals[n][i]: bit i of input n across all trials (bit t = trial t)
        per_trial = []
        for _t in range(trials):
            per_trial.append([rng.getrandbits(w) for _n, _s, w in layout])
        vals = {}
        for k, (n, _s, w) in enumerate(layout):
            bits = [0] * w
            for t in range(trials):
                v = per_trial[t][k]
                b = 0
                while v:
                    if v & 1:
                        bits[b] |= 1 << t
                    v >>= 1
                    b += 1
            vals[n] = bits
    ta = eval_tts(ca, vals, full, compared)
    tb = eval_tts(cb, vals, full, compared)
    diff = 0
    for o in compared:
        for x, y in zip(ta[o], tb[o]):
            diff |= x ^ y
    if diff == 0:
        return {"equivalent": True, "method": method, "comparisons": count}
    r = (diff & -diff).bit_length() - 1

    def port(c, n, v):
        msb, lsb = c.ranges[n]
        return {"name": n, "msb": msb, "lsb": lsb,
                "value": format_value(v, msb - lsb + 1, "bin")}

    cex_in = [port(ca, n, _value_at(vals[n], r)) for n, _s, _w in layout]
    a_outs = [port(ca, o, _value_at(ta[o], r)) for o in compared]
    b_outs = [port(cb, o, _value_at(tb[o], r)) for o in compared]
    payload = {
        "equivalent": False, "method": method, "comparisons": r + 1,
        "counterexample": {
            "inputs": cex_in,
            "outputs_compared": compared,
            "a_outputs": a_outs,
            "b_outputs": b_outs,
        },
    }
    return payload


def cmd_equiv(args, out):
    paths = []
    opts = {}
    value_opts = ("--max-input-bits", "--trials", "--outputs")
    i = 0
    while i < len(args):
        a = args[i]
        matched = None
        for opt in value_opts:
            if a == opt or a.startswith(opt + "="):
                matched = opt
                break
        if matched:
            val, i = _opt_value(args, i, matched)
            opts[matched] = val
        elif a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        else:
            paths.append(a)
            i += 1
    if len(paths) < 2:
        raise CliUsageError("equiv: requires two arguments <circuit_a> <circuit_b>")
    if len(paths) > 2:
        raise CliUsageError("equiv: unexpected extra argument: %s" % paths[2])
    if "--max-input-bits" not in opts:
        raise CliUsageError("equiv: missing required option --max-input-bits N")
    limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits", "equiv")
    trials = 10000
    if "--trials" in opts:
        trials = _parse_nonneg(opts["--trials"], "--trials", "equiv", positive=True)
    sel = None
    if "--outputs" in opts:
        sel = _parse_name_list(opts["--outputs"], "--outputs")

    ca, _ = load_circuit(paths[0], out.fmt)
    cb, _ = load_circuit(paths[1], out.fmt)
    ia, ib = _ports(ca, ca.inputs), _ports(cb, cb.inputs)
    if ia != ib:
        diff = sorted(set(ia) ^ set(ib)) or sorted(n for n in ia if ia[n] != ib[n])
        raise PortMismatchError("input ports do not match: %s" % ", ".join(diff))
    oa, ob = _ports(ca, ca.outputs), _ports(cb, cb.outputs)
    if sel is None:
        if oa != ob:
            diff = sorted(set(oa) ^ set(ob)) or sorted(n for n in oa if oa[n] != ob[n])
            raise PortMismatchError("output ports do not match: %s" % ", ".join(diff))
        compared = sorted(oa)
    else:
        for n in sel:
            if n not in oa or n not in ob:
                raise PortMismatchError("output %r is not present in both circuits" % n)
            if oa[n] != ob[n]:
                raise PortMismatchError("output %r has different ranges" % n)
        compared = sorted(sel)

    res = run_equiv(ca, cb, compared, limit, trials, out.seed)
    if res["equivalent"]:
        text = "equivalent (%s, %d comparisons)" % (res["method"], res["comparisons"])
        return out.success("equiv", res, text)
    payload = res
    method, r = res["method"], res["comparisons"] - 1
    cex = res["counterexample"]
    cex_in, a_outs, b_outs = cex["inputs"], cex["a_outputs"], cex["b_outputs"]
    lines = ["not equivalent (%s, %d comparisons)" % (method, r + 1),
             "counterexample:"]
    lines += ["  %s=%s" % (p["name"], p["value"]) for p in cex_in]
    for pa, pb in zip(a_outs, b_outs):
        lines.append("  %s: a=%s b=%s" % (pa["name"], pa["value"], pb["value"]))
    out.success("equiv", payload, "\n".join(lines))
    return EXIT_NONEQUIV


# ---------------------------------------------------------------------------
# Optimizer (opt)
# ---------------------------------------------------------------------------
#
# Expressions are represented as hashable tuples:
#   ("C", w, value)            literal
#   ("R", w, name)             full signal reference
#   ("S", w, name, hi, lo)     index (hi == lo) / slice of a signal
#   ("CAT", w, (args...))      concatenation (MSB first)
#   (OP, w, (args...))         operator call

ALL_PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce"],
    "clean": ["normalize", "constfold", "dce"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "fanin", "dce"],
}
_NEG_OPS = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}
_LEAVES = ("C", "R", "S")


def _mask(w):
    return (1 << w) - 1


_FMT_CACHE = {}


def nfmt(n):
    s = _FMT_CACHE.get(n)
    if s is not None:
        return s
    k = n[0]
    if k == "C":
        s = str(n[2]) if n[1] == 1 else "0b" + format(n[2], "0%db" % n[1])
    elif k == "R":
        s = n[2]
    elif k == "S":
        s = ("%s[%d]" % (n[2], n[3])) if n[3] == n[4] else "%s[%d:%d]" % (n[2], n[3], n[4])
    elif k == "CAT":
        s = "{" + ", ".join(nfmt(a) for a in n[2]) + "}"
    else:
        s = "%s(%s)" % (k, ", ".join(nfmt(a) for a in n[2]))
    _FMT_CACHE[n] = s
    return s


def _node_refs(n, out):
    k = n[0]
    if k in ("R", "S"):
        out.append(n[2])
    elif k != "C":
        for a in n[2]:
            _node_refs(a, out)
    return out


class Optimizer(object):
    def __init__(self, c):
        self.inputs = list(c.inputs)
        self.outputs = list(c.outputs)
        self.outset = set(c.outputs)
        self.ranges = dict(c.ranges)
        self.names = list(c.assign_order)  # assigned signals, stable order
        self.assigns = {}
        for n in c.assign_order:
            self.assigns[n] = self.from_expr(c.assigns[n])
        self.used = set(c.ranges)
        self.counter = 0
        self.fanin = None

    # ----- conversion -----
    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1

    def mk_slice(self, name, hi, lo):
        msb, lsb = self.ranges[name]
        if hi == msb and lo == lsb:
            return ("R", msb - lsb + 1, name)
        return ("S", hi - lo + 1, name, hi, lo)

    def sl(self, n):
        if n[0] == "R":
            msb, lsb = self.ranges[n[2]]
            return n[2], msb, lsb
        return n[2], n[3], n[4]

    def from_expr(self, e):
        k = e.kind
        if k == "const":
            return ("C", e.width, e.value & _mask(e.width))
        if k == "ref":
            return ("R", self.width(e.value), e.value)
        if k in ("index", "slice"):
            return self.mk_slice(e.value, e.hi, e.lo)
        args = tuple(self.from_expr(a) for a in e.args)
        if k == "concat":
            return ("CAT", sum(a[1] for a in args), args)
        op = e.op.upper()
        if op in ("MUX", "ITE"):
            w = args[1][1]
        elif op.startswith("REDUCE_") or op == "EQ":
            w = 1
        else:
            w = args[0][1]
        return (op, w, args)

    def to_expr(self, n):
        k = n[0]
        if k == "C":
            return Expr("const", value=n[2], width=n[1])
        if k == "R":
            return Expr("ref", value=n[2], width=n[1])
        if k == "S":
            kind = "index" if n[3] == n[4] else "slice"
            return Expr(kind, value=n[2], hi=n[3], lo=n[4], width=n[1])
        args = [self.to_expr(a) for a in n[2]]
        if k == "CAT":
            return Expr("concat", args=args, width=n[1])
        return Expr("call", op=k, args=args, width=n[1])

    def fresh(self, w):
        while True:
            name = "_t%d" % self.counter
            self.counter += 1
            if name not in self.used:
                break
        self.used.add(name)
        self.ranges[name] = (w - 1, 0)
        self.names.append(name)
        return name

    def wires(self):
        return [n for n in self.names if n not in self.outset]

    def to_circuit(self, order=None):
        c = Circuit()
        c.inputs = list(self.inputs)
        c.outputs = list(self.outputs)
        c.wires = self.wires()
        for n in c.inputs + c.outputs + c.wires:
            c.ranges[n] = self.ranges[n]
        for n in self.names:
            c.assigns[n] = self.to_expr(self.assigns[n])
        c.assign_order = list(order) if order is not None else list(self.names)
        return c

    def canonical_order(self):
        c = Circuit()
        c.assigns = dict((n, self.to_expr(self.assigns[n])) for n in self.names)
        return canonical_assign_order(c, list(self.names))

    # ----- expression construction / simplification -----
    def bit(self, n, i, F):
        k = n[0]
        if k == "C":
            return ("C", 1, (n[2] >> i) & 1)
        if k in ("R", "S"):
            name, _hi, lo = self.sl(n)
            return self.mk_slice(name, lo + i, lo + i)
        if k == "CAT":
            for a in reversed(n[2]):
                if i < a[1]:
                    return self.bit(a, i, F)
                i -= a[1]
            raise InternalError("bit index out of range")
        if k in ("MUX", "ITE"):
            s, a, b = n[2]
            return self.mk(k, 1, [s, self.bit(a, i, F), self.bit(b, i, F)], F)
        if k in ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"):
            return self.mk(k, 1, [self.bit(a, i, F) for a in n[2]], F)
        return n  # width-1 operators

    def mk_cat(self, args, F):
        N = "N" in F
        if N:
            flat = []
            for a in args:
                if a[0] == "CAT":
                    flat.extend(a[2])
                else:
                    flat.append(a)
            args = flat
        if N or "C" in F:
            merged = []
            for a in args:
                if merged:
                    p = merged[-1]
                    if p[0] == "C" and a[0] == "C":
                        merged[-1] = ("C", p[1] + a[1], (p[2] << a[1]) | a[2])
                        continue
                    if N and p[0] in ("R", "S") and a[0] in ("R", "S"):
                        pn, ph, pl = self.sl(p)
                        an, ah, al = self.sl(a)
                        if pn == an and pl == ah + 1:
                            merged[-1] = self.mk_slice(pn, ph, al)
                            continue
                merged.append(a)
            args = merged
        if len(args) == 1:
            return args[0]
        return ("CAT", sum(a[1] for a in args), tuple(args))

    def mk(self, op, w, args, F):
        N = "N" in F
        Cf = "C" in F
        A = "A" in F
        args = list(args)
        full = _mask(w)
        if N or A:
            if op == "BUF":
                return args[0]
        if N:
            if op == "ITE":
                op = "MUX"
            if op in _NEG_OPS:
                return self.mk("NOT", w, [self.mk(_NEG_OPS[op], w, args, F)], F)
            if op.startswith("REDUCE_"):
                x = args[0]
                bits = [self.bit(x, i, F) for i in range(x[1])]
                if len(bits) == 1:
                    return bits[0]
                return self.mk(op[7:], 1, bits, F)
            if op == "EQ":
                a, b = args
                xs = [self.mk("XOR", 1, [self.bit(a, i, F), self.bit(b, i, F)], F)
                      for i in range(a[1])]
                o = xs[0] if len(xs) == 1 else self.mk("OR", 1, xs, F)
                return self.mk("NOT", 1, [o], F)
        assoc = op in ASSOC_OPS
        if assoc and (N or A):
            flat = []
            for a in args:
                if a[0] == op:
                    flat.extend(a[2])
                else:
                    flat.append(a)
            args = flat
        if Cf:
            if args and all(a[0] == "C" for a in args):
                idx = 1 if op in ("MUX", "ITE") else 0
                v = OP_FUNCS[op]([a[2] for a in args], _mask(args[idx][1]))
                return ("C", w, v & full)
            if op in ("MUX", "ITE") and args[0][0] == "C":
                return args[1] if args[0][2] else args[2]
            if assoc:
                consts = [a for a in args if a[0] == "C"]
                if consts:
                    rest = [a for a in args if a[0] != "C"]
                    cv = OP_FUNCS[op]([a[2] for a in consts], full) if len(consts) > 1 \
                        else consts[0][2]
                    if op == "AND":
                        if cv == 0:
                            return ("C", w, 0)
                        if cv != full:
                            rest.append(("C", w, cv))
                    elif op == "OR":
                        if cv == full:
                            return ("C", w, full)
                        if cv != 0:
                            rest.append(("C", w, cv))
                    else:
                        if cv == full:
                            return self.mk("NOT", w, [self.mk("XOR", w, rest, F)], F)
                        if cv != 0:
                            rest.append(("C", w, cv))
                    args = rest
        if A:
            if op == "NOT" and args[0][0] == "NOT":
                return args[0][2][0]
            if op in ("AND", "OR"):
                seen = set()
                ded = []
                for a in args:
                    if a not in seen:
                        seen.add(a)
                        ded.append(a)
                args = ded
                for a in args:
                    if a[0] == "NOT" and a[2][0] in seen:
                        return ("C", w, 0 if op == "AND" else full)
                other = "OR" if op == "AND" else "AND"
                def absorbed(a):
                    if a[0] == "R":
                        a = self.assigns.get(a[2], a)
                    return a[0] == other and any(b in seen for b in a[2])
                args = [a for a in args if not absorbed(a)]
            elif op == "XOR":
                flip = False
                counts = {}
                stripped = False
                for a in args:
                    if a[0] == "NOT":
                        flip = not flip
                        a = a[2][0]
                        stripped = True
                    counts[a] = counts.get(a, 0) + 1
                odd = [a for a, cnt in counts.items() if cnt % 2]
                if stripped or len(odd) != len(args):
                    inner = self.mk("XOR", w, odd, F)
                    return self.mk("NOT", w, [inner], F) if flip else inner
            elif op == "MUX":
                s, a, b = args
                if a == b:
                    return a
                if s[0] == "NOT":
                    return self.mk("MUX", w, [s[2][0], b, a], F)
                if w == 1:
                    one, zero = ("C", 1, 1), ("C", 1, 0)
                    if a == one and b == zero or a == s and b == zero:
                        return s
                    if a == zero and b == one:
                        return self.mk("NOT", 1, [s], F)
                    if a == one or a == s:
                        return self.mk("OR", 1, [s, b], F)
                    if a == zero:
                        return self.mk("AND", 1, [self.mk("NOT", 1, [s], F), b], F)
                    if b == zero or b == s:
                        return self.mk("AND", 1, [s, a], F)
                    if b == one:
                        return self.mk("OR", 1, [self.mk("NOT", 1, [s], F), a], F)
        if assoc:
            if not args:
                return ("C", w, full if op == "AND" else 0)
            if len(args) == 1:
                return args[0]
            args.sort(key=nfmt)
        return (op, w, tuple(args))

    def simp(self, n, F, memo):
        r = memo.get(n)
        if r is not None:
            return r
        k = n[0]
        if k in _LEAVES:
            r = n
        elif k == "CAT":
            r = self.mk_cat([self.simp(a, F, memo) for a in n[2]], F)
        else:
            r = self.mk(k, n[1], [self.simp(a, F, memo) for a in n[2]], F)
        memo[n] = r
        return r

    def subst(self, n, mapping, memo):
        """Replace references to mapped signals (mapping: name -> leaf node)."""
        r = memo.get(n)
        if r is not None:
            return r
        k = n[0]
        if k == "C":
            r = n
        elif k in ("R", "S"):
            rep = mapping.get(n[2])
            if rep is None:
                r = n
            elif k == "R":
                r = rep
            else:
                lsb = self.ranges[n[2]][1]
                ohi, olo = n[3] - lsb, n[4] - lsb
                if rep[0] == "C":
                    r = ("C", n[1], (rep[2] >> olo) & _mask(n[1]))
                else:
                    rn, _rh, rl = self.sl(rep)
                    r = self.mk_slice(rn, rl + ohi, rl + olo)
        else:
            r = (k, n[1], tuple(self.subst(a, mapping, memo) for a in n[2]))
        memo[n] = r
        return r

    def map_rhs(self, fn):
        changed = False
        for n in self.names:
            old = self.assigns[n]
            new = fn(n, old)
            if new != old:
                self.assigns[n] = new
                changed = True
        return changed

    def simp_all(self, F):
        memo = {}
        return self.map_rhs(lambda _n, e: self.simp(e, F, memo))

    def propagate(self, kinds):
        """Substitute signals whose RHS is a leaf of the given kinds."""
        mapping = {}
        for n in self.names:
            e = self.assigns[n]
            if e[0] in kinds:
                mapping[n] = e
        if not mapping:
            return False
        for _ in range(len(mapping) + 1):
            memo = {}
            again = False
            for n in list(mapping):
                v = self.subst(mapping[n], mapping, memo)
                if v != mapping[n]:
                    mapping[n] = v
                    again = True
            if not again:
                break
        memo = {}
        return self.map_rhs(lambda n, e: e if n in mapping
                            else self.subst(e, mapping, memo))

    # ----- passes -----
    def pass_normalize(self):
        return self.simp_all("N")

    def pass_constfold(self):
        ch = self.simp_all("C")
        if self.propagate(("C",)):
            self.simp_all("C")
            ch = True
        return ch

    def pass_algebra(self):
        ch = self.simp_all("A")
        if self.inline_single_use():
            self.simp_all("NCA")
            ch = True
        return ch

    def inline_single_use(self):
        """Inline wires referenced exactly once (as a full reference)."""
        uses = {}
        sliced = set()
        parent_ops = {}

        def scan(node, parent):
            k = node[0]
            if k == "R":
                uses[node[2]] = uses.get(node[2], 0) + 1
                parent_ops[node[2]] = parent
            elif k == "S":
                sliced.add(node[2])
            elif k != "C":
                for a in node[2]:
                    scan(a, k)

        for n in self.names:
            scan(self.assigns[n], None)
        cand = {}
        for n in self.names:
            if n in self.outset or uses.get(n) != 1 or n in sliced:
                continue
            e = self.assigns[n]
            if e[0] in _LEAVES:
                continue
            if self.fanin is not None and e[0] in ASSOC_OPS and parent_ops.get(n) == e[0]:
                continue
            cand[n] = e
        if not cand:
            return False

        def sub(node):
            k = node[0]
            if k == "R" and node[2] in cand:
                return sub(cand[node[2]])
            if k in _LEAVES:
                return node
            return (k, node[1], tuple(sub(a) for a in node[2]))

        for n in self.names:
            if n not in cand:
                self.assigns[n] = sub(self.assigns[n])
        for n in cand:
            del self.assigns[n]
        self.names = [n for n in self.names if n not in cand]
        return True

    def pass_cse(self):
        changed = False
        # outputs that are plain copies of a wire take over the wire's logic
        for y in sorted(self.outputs):
            e = self.assigns[y]
            if e[0] == "R" and e[2] in self.assigns and e[2] not in self.outset:
                w = e[2]
                self.assigns[y] = self.assigns[w]
                self.assigns[w] = ("R", e[1], y)
                changed = True
        # identical right-hand sides
        table = {}
        mapping = {}
        for n in sorted(self.names, key=lambda x: (x not in self.outset, x)):
            e = self.assigns[n]
            if e[0] in _LEAVES:
                continue
            rep = table.get(e)
            if rep is None:
                table[e] = n
                continue
            if n in self.outset:
                self.assigns[n] = ("R", e[1], rep)
            else:
                self.assigns[n] = ("R", e[1], rep)
                mapping[n] = ("R", e[1], rep)
            changed = True
        # copy propagation
        if self.propagate(("R", "S")):
            changed = True
        # replace subexpressions equal to an existing signal's RHS
        table = {}
        for n in sorted(self.names, key=lambda x: (x not in self.outset, x)):
            e = self.assigns[n]
            if e[0] not in _LEAVES and e not in table:
                table[e] = n

        def repl(node, owner, top):
            if node[0] in _LEAVES:
                return node
            if not top:
                t = table.get(node)
                if t is not None and t != owner:
                    return ("R", node[1], t)
            return (node[0], node[1], tuple(repl(a, owner, False) for a in node[2]))

        if table and self.map_rhs(lambda n, e: repl(e, n, True)):
            changed = True
        return changed

    def pass_dce(self):
        keep = set()
        stack = list(self.outputs)
        while stack:
            n = stack.pop()
            if n in keep:
                continue
            keep.add(n)
            if n in self.assigns:
                stack.extend(_node_refs(self.assigns[n], []))
        dead = [n for n in self.names if n not in keep]
        for n in dead:
            del self.assigns[n]
        self.names = [n for n in self.names if n in keep]
        return bool(dead)

    def pass_fanin(self, k):
        if k is None:
            return False
        table = {}
        for n in self.names:
            table.setdefault(self.assigns[n], n)

        def wire_for(node):
            t = table.get(node)
            if t is None:
                t = self.fresh(node[1])
                self.assigns[t] = node
                table[node] = t
            return ("R", node[1], t)

        def split(op, w, args):
            if len(args) <= k:
                return args
            size = len(args)
            groups = []
            start = 0
            for g in range(k):
                cnt = size // k + (1 if g < size % k else 0)
                groups.append(args[start:start + cnt])
                start += cnt
            out = []
            for grp in groups:
                if len(grp) == 1:
                    out.append(grp[0])
                else:
                    out.append(wire_for((op, w, tuple(split(op, w, grp)))))
            out.sort(key=nfmt)
            return out

        def walk(node):
            if node[0] in _LEAVES:
                return node
            args = [walk(a) for a in node[2]]
            if node[0] in ASSOC_OPS and len(args) > k:
                args = split(node[0], node[1], args)
            return (node[0], node[1], tuple(args))

        changed = False
        for n in list(self.names):
            old = self.assigns[n]
            new = walk(old)
            if new != old:
                self.assigns[n] = new
                changed = True
        return changed

    def run_pass(self, name, fanin):
        if name == "fanin":
            return self.pass_fanin(fanin)
        return getattr(self, "pass_" + name)()

    def finalize(self, fanin):
        passes = ["normalize", "constfold", "algebra", "cse", "dce"]
        if fanin is not None:
            passes.append("fanin")
        for _ in range(100):
            ch = False
            for p in passes:
                if self.run_pass(p, fanin):
                    ch = True
            if not ch:
                return
        raise InternalError("optimizer did not converge")

    # ----- BENCH lowering -----
    def lower_mux(self):
        F = "NCA"

        def low(n):
            if n[0] in _LEAVES:
                return n
            args = [low(a) for a in n[2]]
            if n[0] == "MUX":
                s, a, b = args
                return self.mk("OR", 1, [self.mk("AND", 1, [s, a], F),
                                         self.mk("AND", 1, [self.mk("NOT", 1, [s], F), b], F)], F)
            return self.mk(n[0], n[1], args, F)
        return self.map_rhs(lambda _n, e: low(e))

    def hoist(self):
        table = {}
        for n in self.names:
            table.setdefault(self.assigns[n], n)

        def gate(node):
            if node[0] in _LEAVES:
                return self.leaf(node, table)
            t = table.get(node)
            if t is None:
                h = (node[0], node[1], tuple(sorted((gate(a) for a in node[2]), key=nfmt)))
                t = table.get(h)
                if t is None:
                    t = self.fresh(1)
                    self.assigns[t] = h
                    table[h] = t
                table[node] = t
            return ("R", 1, t)

        for n in list(self.names):
            e = self.assigns[n]
            if e[0] in _LEAVES:
                continue
            self.assigns[n] = (e[0], 1, tuple(sorted((gate(a) for a in e[2]), key=nfmt)))

    def leaf(self, node, table):
        if node[0] == "R":
            return node
        if node[0] == "C":
            if not self.inputs:
                raise UnsupportedFeatureError(
                    "BENCH format cannot represent constants in a circuit without inputs")
            a = ("R", 1, sorted(self.inputs)[0])
            na = ("NOT", 1, (a,))
            t = table.get(na)
            if t is None:
                t = self.fresh(1)
                self.assigns[t] = na
                table[na] = t
            g = ("AND" if node[2] == 0 else "OR", 1, tuple(sorted([a, ("R", 1, t)], key=nfmt)))
            t2 = table.get(g)
            if t2 is None:
                t2 = self.fresh(1)
                self.assigns[t2] = g
                table[g] = t2
            return ("R", 1, t2)
        raise InternalError("unexpected node in BENCH lowering")

    def bench_top(self):
        """Turn leaf right-hand sides (copies / constants) into gates."""
        table = {}
        for n in self.names:
            table.setdefault(self.assigns[n], n)
        for n in list(self.names):
            e = self.assigns[n]
            if e[0] == "C":
                before = set(self.names)
                ref = self.leaf(e, table)
                t = ref[2]
                if t not in before:
                    # freshly created gate: use it directly for this signal
                    g = self.assigns.pop(t)
                    self.names.remove(t)
                    self.assigns[n] = g
                    table[g] = n
                    continue
                e = ref
            if e[0] == "R":
                g = ("BUF", 1, (e,))
                while g in table and table[g] != n:
                    g = ("BUF", 1, (("R", 1, table[g]),))
                self.assigns[n] = g
                table[g] = n

    # ----- renaming -----
    def rename_compact(self, order):
        reserved = set(self.inputs) | self.outset
        mapping = {}
        i = 0
        for n in order:
            if n in self.outset:
                continue
            while "n%d" % i in reserved:
                i += 1
            mapping[n] = "n%d" % i
            i += 1

        def ren(node):
            k = node[0]
            if k == "C":
                return node
            if k == "R":
                return ("R", node[1], mapping.get(node[2], node[2]))
            if k == "S":
                return ("S", node[1], mapping.get(node[2], node[2]), node[3], node[4])
            return (k, node[1], tuple(ren(a) for a in node[2]))

        new_assigns = {}
        new_ranges = dict((n, self.ranges[n]) for n in self.inputs + self.outputs)
        for n in self.names:
            m = mapping.get(n, n)
            new_assigns[m] = ren(self.assigns[n])
            new_ranges[m] = self.ranges[n]
        self.assigns = new_assigns
        self.ranges = new_ranges
        self.names = [mapping.get(n, n) for n in self.names]
        return [mapping.get(n, n) for n in order]


def write_bench_text(c, order):
    lines = ["INPUT(%s)" % n for n in sorted(c.inputs)]
    lines += ["OUTPUT(%s)" % n for n in sorted(c.outputs)]
    for n in order:
        e = c.assigns[n]
        if e.kind != "call" or any(a.kind != "ref" for a in e.args):
            raise InternalError("BENCH writer: non-gate assignment for %r" % n)
        args = [a.value for a in e.args]
        if e.op in ASSOC_OPS:
            args.sort()
        lines.append("%s = %s(%s)" % (n, e.op, ",".join(args)))
    return "\n".join(lines) + "\n"


def circuit_stats(c):
    hist = dict((k, 0) for k in HIST_CATEGORIES)
    edges = 0
    for name in c.assign_order:
        e = c.assigns[name]
        cat = op_category(e)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(expr_deps(e))
    depths = compute_depths(c)
    depth = max([depths[o] for o in c.outputs] or [0])
    return {
        "inputs_count": len(c.inputs),
        "outputs_count": len(c.outputs),
        "wires_count": len(c.wires),
        "assignments_count": len(c.assign_order),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }


def cmd_opt(args, out):
    verify = False
    rest = []
    for a in args:
        if a == "--verify":
            verify = True
        else:
            rest.append(a)
    path, opts = _parse_file_args(
        rest, "opt", ("-o", "--output", "--out-format", "--pipeline", "--passes",
                      "--max-iters", "--fanin-limit", "--rename", "--max-input-bits",
                      "--trials", "--report"))
    out_path = opts.get("-o", opts.get("--output"))
    if not out_path:
        raise CliUsageError("opt: missing required option -o <out_file>")
    ofmt = opts.get("--out-format")
    if ofmt is not None:
        ofmt = ofmt.strip().lower()
        if ofmt not in ("circ", "json", "bench"):
            raise CliUsageError("opt: --out-format must be circ, json or bench (got %r)"
                                % opts["--out-format"])
    else:
        lower = out_path.lower()
        for ext, f in ((".circ", "circ"), (".json", "json"), (".bench", "bench")):
            if lower.endswith(ext):
                ofmt = f
                break
        else:
            raise UnknownOutputFormatError(
                "cannot infer output format from extension of %r "
                "(expected .circ, .json or .bench; use --out-format)" % out_path, out_path)
    if "--passes" in opts:
        passes = [p.strip().lower() for p in opts["--passes"].split(",") if p.strip()]
        if not passes:
            raise CliUsageError("opt: --passes requires at least one pass")
        for p in passes:
            if p not in ALL_PASSES:
                raise CliUsageError("opt: unknown pass %r (expected one of %s)"
                                    % (p, ", ".join(ALL_PASSES)))
    else:
        pipeline = opts.get("--pipeline", "default").strip().lower()
        if pipeline not in PIPELINES:
            raise CliUsageError("opt: --pipeline must be one of default, clean, area, depth "
                                "(got %r)" % opts["--pipeline"])
        passes = list(PIPELINES[pipeline])
    if "--pipeline" in opts and opts["--pipeline"].strip().lower() not in PIPELINES:
        raise CliUsageError("opt: --pipeline must be one of default, clean, area, depth "
                            "(got %r)" % opts["--pipeline"])
    max_iters = 6
    if "--max-iters" in opts:
        max_iters = _parse_nonneg(opts["--max-iters"], "--max-iters", "opt")
    fanin = None
    if "--fanin-limit" in opts:
        fl = opts["--fanin-limit"].strip().lower()
        if fl not in ("none", "2", "3", "4"):
            raise CliUsageError("opt: --fanin-limit must be one of none, 2, 3, 4 (got %r)"
                                % opts["--fanin-limit"])
        fanin = None if fl == "none" else int(fl)
    rename = opts.get("--rename", "keep").strip().lower()
    if rename not in ("keep", "compact"):
        raise CliUsageError("opt: --rename must be keep or compact (got %r)" % opts["--rename"])
    limit = None
    trials = 10000
    if verify:
        if "--max-input-bits" not in opts:
            raise CliUsageError("opt: --verify requires --max-input-bits N")
        limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits", "opt")
        if "--trials" in opts:
            trials = _parse_nonneg(opts["--trials"], "--trials", "opt", positive=True)
    report_path = opts.get("--report")
    if report_path == "":
        raise CliUsageError("opt: --report requires a value")

    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
    c, _fmt = load_circuit(path, out.fmt)
    if ofmt == "bench" and any(c.width(n) != 1 for n in c.inputs + c.outputs):
        raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")

    o = Optimizer(c)
    o.fanin = fanin
    log = []
    for _it in range(max_iters):
        any_change = False
        for p in passes:
            ch = bool(o.run_pass(p, fanin))
            log.append({"name": p, "changed": ch})
            any_change = any_change or ch
        if not any_change:
            break
    o.finalize(fanin)

    if ofmt == "bench":
        if any(o.width(n) != 1 for n in o.names):
            raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
        o.lower_mux()
        o.finalize(fanin)
        o.hoist()
        for _ in range(100):
            ch = o.pass_cse()
            ch = o.pass_dce() or ch
            if not ch:
                break
        o.bench_top()

    order = o.canonical_order()
    if rename == "compact":
        order = o.rename_compact(order)
    oc = o.to_circuit(order)
    if ofmt == "circ":
        text = write_circ_text(oc, order)
    elif ofmt == "json":
        text = write_json_text(oc, order)
    else:
        text = write_bench_text(oc, order)
    _write_file(out_path, text)

    try:
        rc = LOADERS[ofmt](out_path)
    except CircError as e:
        raise InternalError("optimized circuit failed validation: %s" % e.message, out_path)

    if report_path is not None:
        rep = {"input_stats": circuit_stats(c), "output_stats": circuit_stats(rc),
               "passes": log}
        _write_file(report_path, json.dumps(rep, indent=2, sort_keys=True) + "\n")

    payload = {"out_path": out_path}
    if report_path is not None:
        payload["report_path"] = report_path
    if verify:
        res = run_equiv(c, rc, sorted(c.outputs), limit, trials, out.seed)
        if not res["equivalent"]:
            lines = ["not equivalent: optimized circuit differs from input",
                     "counterexample:"]
            cex = res["counterexample"]
            lines += ["  %s=%s" % (p["name"], p["value"]) for p in cex["inputs"]]
            for pa, pb in zip(cex["a_outputs"], cex["b_outputs"]):
                lines.append("  %s: a=%s b=%s" % (pa["name"], pa["value"], pb["value"]))
            out.success("opt", {"equivalent": False, "counterexample": cex},
                        "\n".join(lines))
            return EXIT_NONEQUIV
    return out.success("opt", payload, "wrote %s" % out_path)


HANDLERS = {"check": cmd_check, "eval": cmd_eval, "stats": cmd_stats,
            "lint": cmd_lint, "dot": cmd_dot, "cone": cmd_cone,
            "truth-table": cmd_truth_table, "equiv": cmd_equiv,
            "opt": cmd_opt}


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    json_mode = "--json" in argv
    out = Output(json_mode)
    command = "__cli__"
    try:
        if "--help" in argv or "-h" in argv:
            sys.stdout.write(HELP_TEXT)
            return EXIT_OK

        rest = []
        fmt = None
        seed_raw = None
        i = 0
        while i < len(argv):
            a = argv[i]
            if a == "--json":
                i += 1
                continue
            if a == "--format" or a.startswith("--format="):
                fmt, i = _opt_value(argv, i, "--format")
                fmt = fmt.strip().lower()
                continue
            if a == "--seed" or a.startswith("--seed="):
                seed_raw, i = _opt_value(argv, i, "--seed")
                continue
            rest.append(a)
            i += 1
        command_idx = None
        for idx, a in enumerate(rest):
            if not (a.startswith("-") and a != "-"):
                command_idx = idx
                break
        pre = rest[:command_idx] if command_idx is not None else rest
        sub = rest[command_idx + 1:] if command_idx is not None else []
        if command_idx is not None and rest[command_idx] in COMMANDS:
            command = rest[command_idx]

        unknown = [f for f in pre if f != "--version"]

        if ("--version" in pre or "--version" in sub) and not unknown:
            if json_mode:
                out.emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK

        if unknown:
            raise CliUsageError("unknown option: %s" % unknown[0])
        if command_idx is None:
            raise CliUsageError("no command given (try --help)")
        if command == "__cli__":
            raise CliUsageError("unknown command: %r" % rest[command_idx])
        if fmt is not None:
            if fmt not in FORMATS:
                raise CliUsageError(
                    "--format must be one of %s (got %r)" % ("|".join(FORMATS), fmt))
            out.fmt = fmt
        if seed_raw is not None:
            if not seed_raw.strip().isdigit():
                raise CliUsageError(
                    "--seed must be a non-negative integer (got %r)" % seed_raw)
            out.seed = int(seed_raw.strip())
        return HANDLERS[command](sub, out)
    except CircError as e:
        return out.error(command, e)
    except Exception as e:  # pragma: no cover - safety net
        return out.error(command, InternalError("internal error: %s: %s" % (type(e).__name__, e)))


if __name__ == "__main__":
    sys.exit(main())
