"""Parser and validator for the .circ format (scalars and vectors)."""
from dataclasses import dataclass, field

from .errors import (
    ArityError, CircParseError, CycleError, DeclarationAfterAssignmentError,
    DuplicateNameError, InputAssignmentError, MultipleAssignmentError,
    IndexOutOfBoundsError, UnassignedSignalError, UndefinedNameError,
    WidthMismatchError,
)
from .literals import parse_literal

KEYWORDS = ("input", "output", "wire")
# operator -> (min arity, max arity or None)
OPERATORS = {
    "NOT": (1, 1), "BUF": (1, 1),
    "AND": (2, None), "OR": (2, None), "XOR": (2, None),
    "NAND": (2, None), "NOR": (2, None), "XNOR": (2, None),
    "MUX": (3, 3), "ITE": (3, 3),
    "REDUCE_AND": (1, 1), "REDUCE_OR": (1, 1), "REDUCE_XOR": (1, 1),
    "EQ": (2, 2),
}
BITWISE = ("AND", "OR", "XOR", "NAND", "NOR", "XNOR")


# ---------------------------------------------------------------- AST

@dataclass
class Ident:
    name: str
    line: int
    col: int


@dataclass
class Const:
    value: int
    line: int
    col: int
    width: int = 1


@dataclass
class Index:
    name: str
    hi: int
    lo: int
    line: int
    col: int
    is_bit: bool = False


@dataclass
class Concat:
    items: list
    line: int
    col: int


@dataclass
class Call:
    op: str  # upper-case canonical name
    args: list
    line: int
    col: int


@dataclass
class Decl:
    kind: str
    names: list  # list of (name, line, col, msb, lsb)
    line: int


@dataclass
class Assign:
    lhs: str
    expr: object
    line: int
    col: int


@dataclass
class Circuit:
    inputs: list = field(default_factory=list)
    outputs: list = field(default_factory=list)
    wires: list = field(default_factory=list)
    assigns: dict = field(default_factory=dict)  # name -> Assign (ordered)
    ranges: dict = field(default_factory=dict)  # name -> (msb, lsb)

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1


# ---------------------------------------------------------------- lexer

@dataclass
class Tok:
    kind: str  # IDENT, NUM, PUNCT, EOL
    text: str
    col: int


def _is_ident_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_ident_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def tokenize(text, lineno, path):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        start = i
        if _is_ident_start(c):
            while i < n and _is_ident_char(text[i]):
                i += 1
            toks.append(Tok("IDENT", text[start:i], start + 1))
        elif c.isascii() and c.isdigit():
            while i < n and (_is_ident_char(text[i]) or text[i] == "'"):
                i += 1
            toks.append(Tok("NUM", text[start:i], start + 1))
        elif c in "(),=[]:{}":
            toks.append(Tok("PUNCT", c, start + 1))
            i += 1
        else:
            raise CircParseError(f"unexpected character '{c}'", path, lineno, start + 1)
    eol_col = max(len(text.rstrip()), 1)
    toks.append(Tok("EOL", "", eol_col))
    return toks


# ---------------------------------------------------------------- parser

class _LineParser:
    def __init__(self, toks, lineno, path):
        self.toks = toks
        self.pos = 0
        self.lineno = lineno
        self.path = path

    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self):
        t = self.peek()
        self.pos += 1
        return t

    def error(self, msg, tok):
        return CircParseError(msg, self.path, self.lineno, tok.col)

    def expect_punct(self, ch):
        t = self.next()
        if t.kind != "PUNCT" or t.text != ch:
            what = "end of line" if t.kind == "EOL" else f"'{t.text}'"
            raise self.error(f"expected '{ch}' but found {what}", t)
        return t

    def expect_eol(self):
        t = self.peek()
        if t.kind != "EOL":
            raise self.error(f"unexpected token '{t.text}'", t)

    def is_punct(self, ch, k=0):
        t = self.peek(k)
        return t.kind == "PUNCT" and t.text == ch

    def expect_int(self):
        t = self.next()
        if t.kind != "NUM" or not t.text.isdigit():
            what = "end of line" if t.kind == "EOL" else f"'{t.text}'"
            raise self.error(f"expected a non-negative integer but found {what}", t)
        return int(t.text)

    def check_name(self, t):
        if t.text == "X":
            raise self.error("literal X is not allowed in .circ files", t)
        if t.text.lower() in KEYWORDS:
            raise self.error(f"keyword '{t.text}' cannot be used as a name", t)

    def parse_line(self):
        first = self.peek()
        second = self.peek(1)
        if (first.kind == "IDENT" and first.text.lower() in KEYWORDS
                and not (second.kind == "PUNCT" and second.text == "=")):
            self.next()
            names = []
            while self.peek().kind != "EOL":
                t = self.next()
                if t.kind != "IDENT":
                    raise self.error(f"expected identifier but found '{t.text}'", t)
                self.check_name(t)
                msb = lsb = 0
                if self.is_punct("["):
                    self.next()
                    msb = self.expect_int()
                    self.expect_punct(":")
                    lsb = self.expect_int()
                    close = self.expect_punct("]")
                    if msb < lsb:
                        raise self.error(f"invalid range [{msb}:{lsb}] (msb must be >= lsb)",
                                         close)
                names.append((t.text, self.lineno, t.col, msb, lsb))
            if not names:
                raise self.error(f"'{first.text}' declaration requires at least one name",
                                 self.peek())
            return Decl(first.text.lower(), names, self.lineno)
        if first.kind != "IDENT":
            what = "end of line" if first.kind == "EOL" else f"'{first.text}'"
            raise self.error(f"expected declaration or assignment, found {what}", first)
        self.next()
        self.check_name(first)
        self.expect_punct("=")
        expr = self.parse_expr()
        self.expect_eol()
        return Assign(first.text, expr, self.lineno, first.col)

    def parse_expr(self):
        t = self.next()
        if t.kind == "NUM":
            try:
                width, value = parse_literal(t.text)
            except ValueError as e:
                raise self.error(str(e), t)
            return Const(value, self.lineno, t.col, width)
        if t.kind == "PUNCT" and t.text == "{":
            items = self.parse_args("}")
            if not items:
                raise self.error("empty concatenation", t)
            return Concat(items, self.lineno, t.col)
        if t.kind == "IDENT":
            nxt = self.peek()
            if nxt.kind == "PUNCT" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self.error(f"unknown operator '{t.text}'", t)
                self.next()
                args = self.parse_args(")")
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                raise self.error("literal X is not allowed in .circ files", t)
            if self.is_punct("["):
                self.next()
                hi = self.expect_int()
                if self.is_punct(":"):
                    self.next()
                    lo = self.expect_int()
                    self.expect_punct("]")
                    return Index(t.text, hi, lo, self.lineno, t.col, False)
                self.expect_punct("]")
                return Index(t.text, hi, hi, self.lineno, t.col, True)
            return Ident(t.text, self.lineno, t.col)
        what = "end of line" if t.kind == "EOL" else f"'{t.text}'"
        raise self.error(f"expected expression but found {what}", t)


    def parse_args(self, close):
        """Parse a comma-separated expression list after an opening bracket."""
        args = []
        if self.is_punct(close):
            self.next()
            return args
        while True:
            args.append(self.parse_expr())
            sep = self.next()
            if sep.kind == "PUNCT" and sep.text == ",":
                continue
            if sep.kind == "PUNCT" and sep.text == close:
                return args
            what = "end of line" if sep.kind == "EOL" else f"'{sep.text}'"
            raise self.error(f"expected ',' or '{close}' but found {what}", sep)


def parse_statements(text, path):
    stmts = []
    for idx, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize(raw, idx, path)
        stmts.append(_LineParser(toks, idx, path).parse_line())
    return stmts


# ---------------------------------------------------------------- validation

def _iter_idents(expr):
    if isinstance(expr, (Ident, Index)):
        yield expr
    elif isinstance(expr, Call):
        for a in expr.args:
            yield from _iter_idents(a)
    elif isinstance(expr, Concat):
        for a in expr.items:
            yield from _iter_idents(a)


def _check_arity(expr, path):
    if isinstance(expr, Call):
        lo, hi = OPERATORS[expr.op]
        n = len(expr.args)
        if n < lo or (hi is not None and n > hi):
            want = f"exactly {lo}" if lo == hi else f"at least {lo}"
            raise ArityError(f"{expr.op} expects {want} argument(s), got {n}",
                             path, expr.line, expr.col)
        for a in expr.args:
            _check_arity(a, path)
    elif isinstance(expr, Concat):
        for a in expr.items:
            _check_arity(a, path)


def _width(expr, circ, path):
    """Compute (and validate) the width of an expression; annotates expr.width."""
    if isinstance(expr, Const):
        return expr.width
    if isinstance(expr, Ident):
        w = circ.width(expr.name)
    elif isinstance(expr, Index):
        msb, lsb = circ.ranges[expr.name]
        if expr.is_bit:
            if not (lsb <= expr.hi <= msb):
                raise IndexOutOfBoundsError(
                    f"index {expr.hi} out of bounds for '{expr.name}[{msb}:{lsb}]' "
                    f"(width {msb - lsb + 1})", path, expr.line, expr.col)
        elif expr.hi < expr.lo or expr.hi > msb or expr.lo < lsb:
            raise IndexOutOfBoundsError(
                f"slice [{expr.hi}:{expr.lo}] out of bounds for '{expr.name}[{msb}:{lsb}]' "
                f"(width {msb - lsb + 1})", path, expr.line, expr.col)
        w = expr.hi - expr.lo + 1
    elif isinstance(expr, Concat):
        w = sum(_width(a, circ, path) for a in expr.items)
    else:
        ws = [_width(a, circ, path) for a in expr.args]
        op = expr.op

        def mismatch(msg):
            return WidthMismatchError(msg, path, expr.line, expr.col)

        if op in ("NOT", "BUF"):
            w = ws[0]
        elif op in BITWISE:
            for x in ws[1:]:
                if x != ws[0]:
                    raise mismatch(f"{op} operands must have the same width "
                                   f"(got widths {ws[0]} and {x})")
            w = ws[0]
        elif op in ("MUX", "ITE"):
            if ws[0] != 1:
                raise mismatch(f"{op} selector must have width 1 (got width {ws[0]})")
            if ws[1] != ws[2]:
                raise mismatch(f"{op} data operands must have the same width "
                               f"(got widths {ws[1]} and {ws[2]})")
            w = ws[1]
        elif op == "EQ":
            if ws[0] != ws[1]:
                raise mismatch(f"EQ operands must have the same width "
                               f"(got widths {ws[0]} and {ws[1]})")
            w = 1
        else:  # reductions
            w = 1
    expr.width = w
    return w


def build_circuit(stmts, path):
    circ = Circuit()
    kinds = {}
    seen_assign = False
    for s in stmts:
        if isinstance(s, Decl):
            if seen_assign:
                raise DeclarationAfterAssignmentError(
                    f"'{s.kind}' declaration after an assignment", path, s.line, 1)
            for name, line, col, msb, lsb in s.names:
                if name in kinds:
                    raise DuplicateNameError(
                        f"duplicate name '{name}' (already declared as {kinds[name]})",
                        path, line, col)
                kinds[name] = s.kind
                circ.ranges[name] = (msb, lsb)
                getattr(circ, s.kind + "s").append(name)
        else:
            seen_assign = True

    for s in stmts:
        if not isinstance(s, Assign):
            continue
        kind = kinds.get(s.lhs)
        if kind is None:
            raise UndefinedNameError(f"assignment to undeclared name '{s.lhs}'",
                                     path, s.line, s.col)
        if kind == "input":
            raise InputAssignmentError(f"cannot assign to input '{s.lhs}'",
                                       path, s.line, s.col)
        if s.lhs in circ.assigns:
            raise MultipleAssignmentError(
                f"'{s.lhs}' is assigned more than once (first at line "
                f"{circ.assigns[s.lhs].line})", path, s.line, s.col)
        for ident in _iter_idents(s.expr):
            if ident.name not in kinds:
                raise UndefinedNameError(f"undefined name '{ident.name}'",
                                         path, ident.line, ident.col)
        _check_arity(s.expr, path)
        w = _width(s.expr, circ, path)
        if w != circ.width(s.lhs):
            raise WidthMismatchError(
                f"cannot assign expression of width {w} to '{s.lhs}' of width "
                f"{circ.width(s.lhs)}", path, s.line, s.col)
        circ.assigns[s.lhs] = s

    for name in circ.outputs + circ.wires:
        if name not in circ.assigns:
            raise UnassignedSignalError(f"{kinds[name]} '{name}' is never assigned", path)

    _check_cycles(circ, path)
    return circ


def _check_cycles(circ, path):
    deps = {}
    for name, a in circ.assigns.items():
        seen = []
        for ident in _iter_idents(a.expr):
            if ident.name in circ.assigns and ident.name not in seen:
                seen.append(ident.name)
        deps[name] = seen

    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in deps:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GREY
        while stack:
            node, it = stack[-1]
            child = next(it, None)
            if child is None:
                color[node] = BLACK
                stack.pop()
                trail.pop()
                continue
            if color[child] == GREY:
                # trail follows "depends on" edges; report in signal-flow
                # order (driver -> consumer).
                cycle = list(reversed(trail[trail.index(child):] + [child]))
                a = circ.assigns[cycle[0]]
                raise CycleError("combinational cycle: " + " -> ".join(cycle),
                                 path, a.line, a.col)
            if color[child] == WHITE:
                color[child] = GREY
                stack.append((child, iter(deps[child])))
                trail.append(child)


def load_circ(path):
    from .errors import FileNotFoundErr
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        raise FileNotFoundErr(f"file not found: {path}", path)
    except IsADirectoryError:
        raise FileNotFoundErr(f"not a file: {path}", path)
    except OSError as e:
        raise FileNotFoundErr(f"cannot read {path}: {e.strerror}", path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise CircParseError("file is not valid UTF-8 text", path, 1, 1)
    if text.startswith("﻿"):
        text = text[1:]
    return build_circuit(parse_statements(text, path), path)
