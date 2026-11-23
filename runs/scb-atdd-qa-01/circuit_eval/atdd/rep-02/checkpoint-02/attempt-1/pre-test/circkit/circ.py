"""Parser and validator for the scalar .circ format."""
from dataclasses import dataclass, field

from .errors import (
    ArityError, CircParseError, CycleError, DeclarationAfterAssignmentError,
    DuplicateNameError, InputAssignmentError, MultipleAssignmentError,
    UnassignedSignalError, UndefinedNameError,
)

KEYWORDS = ("input", "output", "wire")
# operator -> (min arity, max arity or None)
OPERATORS = {
    "NOT": (1, 1), "BUF": (1, 1),
    "AND": (2, None), "OR": (2, None), "XOR": (2, None),
    "NAND": (2, None), "NOR": (2, None), "XNOR": (2, None),
}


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


@dataclass
class Call:
    op: str  # upper-case canonical name
    args: list
    line: int
    col: int


@dataclass
class Decl:
    kind: str
    names: list  # list of (name, line, col)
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
            while i < n and _is_ident_char(text[i]):
                i += 1
            word = text[start:i]
            if not word.isdigit():
                raise CircParseError(f"invalid token '{word}'", path, lineno, start + 1)
            toks.append(Tok("NUM", word, start + 1))
        elif c in "(),=":
            toks.append(Tok("PUNCT", c, start + 1))
            i += 1
        elif c in "[]":
            raise CircParseError("brackets are not supported in scalar .circ files",
                                 path, lineno, start + 1)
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
                names.append((t.text, self.lineno, t.col))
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
            if t.text not in ("0", "1"):
                raise self.error(f"invalid literal '{t.text}' (only 0 and 1 allowed)", t)
            return Const(int(t.text), self.lineno, t.col)
        if t.kind == "IDENT":
            nxt = self.peek()
            if nxt.kind == "PUNCT" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self.error(f"unknown operator '{t.text}'", t)
                self.next()
                args = []
                if self.peek().kind == "PUNCT" and self.peek().text == ")":
                    self.next()
                else:
                    while True:
                        args.append(self.parse_expr())
                        sep = self.next()
                        if sep.kind == "PUNCT" and sep.text == ",":
                            continue
                        if sep.kind == "PUNCT" and sep.text == ")":
                            break
                        if sep.kind == "EOL":
                            raise self.error("expected ',' or ')' but found end of line",
                                             sep)
                        raise self.error(f"expected ',' or ')' but found '{sep.text}'", sep)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                raise self.error("literal X is not allowed in .circ files", t)
            return Ident(t.text, self.lineno, t.col)
        what = "end of line" if t.kind == "EOL" else f"'{t.text}'"
        raise self.error(f"expected expression but found {what}", t)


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
    if isinstance(expr, Ident):
        yield expr
    elif isinstance(expr, Call):
        for a in expr.args:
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


def build_circuit(stmts, path):
    circ = Circuit()
    kinds = {}
    seen_assign = False
    for s in stmts:
        if isinstance(s, Decl):
            if seen_assign:
                raise DeclarationAfterAssignmentError(
                    f"'{s.kind}' declaration after an assignment", path, s.line, 1)
            for name, line, col in s.names:
                if name in kinds:
                    raise DuplicateNameError(
                        f"duplicate name '{name}' (already declared as {kinds[name]})",
                        path, line, col)
                kinds[name] = s.kind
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
