#!/usr/bin/env python3
"""circopt - combinational circuit checker / optimizer."""

import json
import os
import re
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4
EXIT_NONEQUIV = 10


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class CircoptError(Exception):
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
    return type(name, (CircoptError,), {"type_name": name, "exit_code": code})


CliUsageError = _err("CliUsageError", EXIT_USAGE)
FileNotFoundErr = _err("FileNotFoundError", EXIT_USAGE)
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


# --------------------------------------------------------------------------
# Circuit model
# --------------------------------------------------------------------------

# Operator name -> (min arity, max arity or None)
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

BITWISE_NARY = ("AND", "OR", "XOR", "NAND", "NOR", "XNOR")

KEYWORDS = ("input", "output", "wire")


class Ident:
    __slots__ = ("name", "line", "col")

    def __init__(self, name, line, col):
        self.name, self.line, self.col = name, line, col


class Const:
    __slots__ = ("value", "width", "line", "col")

    def __init__(self, value, line, col, width=1):
        self.value, self.line, self.col = value, line, col
        self.width = width


class Index:
    """Bit index / slice of a named signal: name[hi:lo]."""
    __slots__ = ("name", "hi", "lo", "line", "col", "width")

    def __init__(self, name, hi, lo, line, col):
        self.name, self.hi, self.lo, self.line, self.col = name, hi, lo, line, col
        self.width = None


class Concat:
    __slots__ = ("args", "line", "col", "width")

    def __init__(self, args, line, col):
        self.args, self.line, self.col = args, line, col
        self.width = None


class Call:
    __slots__ = ("op", "args", "line", "col", "width")

    def __init__(self, op, args, line, col):
        self.op, self.args, self.line, self.col = op, args, line, col
        self.width = None


class Signal:
    __slots__ = ("name", "kind", "line", "col", "msb", "lsb", "is_vector")

    def __init__(self, name, kind, line, col, msb=0, lsb=0, is_vector=False):
        self.name, self.kind, self.line, self.col = name, kind, line, col
        self.msb, self.lsb, self.is_vector = msb, lsb, is_vector

    @property
    def width(self):
        return self.msb - self.lsb + 1


class Assignment:
    __slots__ = ("lhs", "expr", "line", "col")

    def __init__(self, lhs, expr, line, col):
        self.lhs, self.expr, self.line, self.col = lhs, expr, line, col


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.signals = {}      # name -> Signal
        self.assigns = {}      # name -> Assignment (validated)
        self.assign_order = []


# --------------------------------------------------------------------------
# Lexer / parser
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"(?P<ws>[ \t\r\f\v]+)"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<num>[0-9][0-9_]*'[A-Za-z][A-Za-z0-9_]*|[0-9][A-Za-z0-9_]*)"
    r"|(?P<punct>[(),=\[\]:{}])"
)


class Tok:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind, self.text, self.col = kind, text, col

    def __repr__(self):
        return f"Tok({self.kind},{self.text!r},{self.col})"


def tokenize_line(text, lineno, path):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            ch = text[pos]
            raise CircParseError(f"unexpected character '{ch}'",
                                 path, lineno, pos + 1)
        kind = m.lastgroup
        if kind != "ws":
            toks.append(Tok(kind, m.group(), pos + 1))
        pos = m.end()
    return toks


_BASES = {"b": (2, "01"), "h": (16, "0123456789abcdef"), "d": (10, "0123456789")}


def parse_literal(text):
    """Parse a literal; return (value, width). Raise ValueError on error."""
    if text in ("0", "1"):
        return int(text), 1
    low = text.lower()
    if "'" in low:
        size_s, _, rest = low.partition("'")
        size_s = size_s.replace("_", "")
        if not size_s.isdigit() or int(size_s) < 1:
            raise ValueError(f"invalid literal size in '{text}'")
        width = int(size_s)
        if not rest or rest[0] not in _BASES:
            raise ValueError(f"invalid literal base in '{text}'")
        base, digits_ok = _BASES[rest[0]]
        digits = rest[1:].replace("_", "")
        if not digits:
            raise ValueError(f"literal '{text}' has no digits")
        if "x" in digits or "z" in digits:
            raise ValueError(f"X/Z values are not allowed in literal '{text}'")
        if any(c not in digits_ok for c in digits):
            raise ValueError(f"invalid digit in literal '{text}'")
        value = int(digits, base)
        if value >= (1 << width):
            raise ValueError(
                f"literal '{text}' value {value} does not fit in {width} bits")
        return value, width
    if low.startswith("0b") or low.startswith("0x"):
        base, digits_ok = _BASES["b" if low[1] == "b" else "h"]
        digits = low[2:].replace("_", "")
        if not digits:
            raise ValueError(f"literal '{text}' has no digits")
        if "x" in digits or "z" in digits:
            raise ValueError(f"X/Z values are not allowed in literal '{text}'")
        if any(c not in digits_ok for c in digits):
            raise ValueError(f"invalid digit in literal '{text}'")
        bits_per = 1 if base == 2 else 4
        return int(digits, base), bits_per * len(digits)
    raise ValueError(f"invalid literal '{text}'")


def _parse_uint(tok, p):
    if tok.kind != "num" or not tok.text.isdigit():
        p.fail(f"expected integer, found '{tok.text}'", tok)
    return int(tok.text)


class LineParser:
    def __init__(self, toks, text, lineno, path):
        self.toks = toks
        self.i = 0
        self.text = text
        self.lineno = lineno
        self.path = path

    def eol_col(self):
        return max(1, len(self.text.rstrip()))

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def fail(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col()
        raise CircParseError(msg, self.path, self.lineno, col)

    def next(self, what):
        t = self.peek()
        if t is None:
            self.fail(f"unexpected end of line, expected {what}")
        self.i += 1
        return t

    def expect_punct(self, p):
        t = self.peek()
        if t is None:
            self.fail(f"unexpected end of line, expected '{p}'")
        if t.kind != "punct" or t.text != p:
            self.fail(f"expected '{p}', found '{t.text}'", t)
        self.i += 1
        return t

    def is_punct(self, p):
        t = self.peek()
        return t is not None and t.kind == "punct" and t.text == p

    def parse_range(self, require_colon=False):
        """Parse '[a]' or '[a:b]' (the '[' is the current token).

        Declarations (require_colon=True) only accept '[msb:lsb]'."""
        self.expect_punct("[")
        hi = _parse_uint(self.next("integer"), self)
        lo = hi
        if require_colon and not self.is_punct(":"):
            self.expect_punct(":")
        if self.is_punct(":"):
            self.i += 1
            lo = _parse_uint(self.next("integer"), self)
        self.expect_punct("]")
        return hi, lo

    def parse_expr(self):
        t = self.next("expression")
        if t.kind == "num":
            try:
                value, width = parse_literal(t.text)
            except ValueError as e:
                self.fail(str(e), t)
            return Const(value, self.lineno, t.col, width)
        if t.kind == "punct" and t.text == "{":
            args = []
            while True:
                args.append(self.parse_expr())
                sep = self.peek()
                if sep is None:
                    self.fail("unexpected end of line, expected ',' or '}'")
                if sep.kind == "punct" and sep.text == ",":
                    self.i += 1
                    continue
                if sep.kind == "punct" and sep.text == "}":
                    self.i += 1
                    break
                self.fail(f"expected ',' or '}}', found '{sep.text}'", sep)
            return Concat(args, self.lineno, t.col)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.fail(f"unknown operator '{t.text}'", t)
                self.i += 1
                args = []
                close = self.peek()
                if close is not None and close.kind == "punct" and close.text == ")":
                    self.i += 1
                    return Call(op, args, self.lineno, t.col)
                while True:
                    args.append(self.parse_expr())
                    sep = self.peek()
                    if sep is None:
                        self.fail("unexpected end of line, expected ',' or ')'")
                    if sep.kind == "punct" and sep.text == ",":
                        self.i += 1
                        continue
                    if sep.kind == "punct" and sep.text == ")":
                        self.i += 1
                        break
                    self.fail(f"expected ',' or ')', found '{sep.text}'", sep)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                self.fail("literal X values are not allowed in .circ files", t)
            if self.is_punct("["):
                hi, lo = self.parse_range()
                return Index(t.text, hi, lo, self.lineno, t.col)
            return Ident(t.text, self.lineno, t.col)
        self.fail(f"unexpected '{t.text}', expected expression", t)

    def at_end(self):
        t = self.peek()
        if t is not None:
            self.fail(f"unexpected '{t.text}' after expression", t)


def parse_circ(text, path):
    """Parse .circ text. Raises parse errors immediately; semantic errors
    are raised after the whole file has been parsed."""
    circ = Circuit()
    deferred = []
    raw_assigns = []
    seen_assignment = False

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize_line(line, lineno, path)
        if not toks:
            continue
        p = LineParser(toks, line, lineno, path)
        first = toks[0]
        is_decl = (
            first.kind == "ident"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            kind = first.text.lower()
            if len(toks) == 1:
                p.fail(f"'{first.text}' declaration requires at least one name")
            names = []
            p.i = 1
            while p.peek() is not None:
                t = p.next("identifier")
                if t.kind != "ident":
                    p.fail(f"expected identifier in declaration, found '{t.text}'", t)
                if p.is_punct("["):
                    lbr = p.peek()
                    msb, lsb = p.parse_range(require_colon=True)
                    if msb < lsb:
                        p.fail(f"invalid range [{msb}:{lsb}]: msb must be >= lsb", lbr)
                    names.append((t, msb, lsb, True))
                else:
                    names.append((t, 0, 0, False))
            if seen_assignment:
                deferred.append(DeclarationAfterAssignmentError(
                    f"'{kind}' declaration after assignment", path, lineno, first.col))
            for t, msb, lsb, is_vec in names:
                if t.text in circ.signals:
                    deferred.append(DuplicateNameError(
                        f"duplicate name '{t.text}'", path, lineno, t.col))
                    continue
                sig = Signal(t.text, kind, lineno, t.col, msb, lsb, is_vec)
                circ.signals[t.text] = sig
                {"input": circ.inputs, "output": circ.outputs,
                 "wire": circ.wires}[kind].append(sig)
            continue

        # assignment
        lhs = p.next("identifier")
        if lhs.kind != "ident":
            p.fail(f"expected identifier, found '{lhs.text}'", lhs)
        p.expect_punct("=")
        expr = p.parse_expr()
        p.at_end()
        seen_assignment = True
        raw_assigns.append(Assignment(lhs.text, expr, lineno, lhs.col))

    if deferred:
        raise deferred[0]
    validate(circ, raw_assigns, path)
    return circ


def _walk(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        yield e
        if isinstance(e, (Call, Concat)):
            stack.extend(reversed(e.args))


def validate(circ, raw_assigns, path):
    sigs = circ.signals
    for a in raw_assigns:
        s = sigs.get(a.lhs)
        if s is None:
            raise UndefinedNameError(
                f"assignment to undeclared name '{a.lhs}'", path, a.line, a.col)
        if s.kind == "input":
            raise InputAssignmentError(
                f"cannot assign to input '{a.lhs}'", path, a.line, a.col)
        if a.lhs in circ.assigns:
            raise MultipleAssignmentError(
                f"'{a.lhs}' is assigned more than once", path, a.line, a.col)
        circ.assigns[a.lhs] = a
        circ.assign_order.append(a.lhs)
        for e in _walk(a.expr):
            if isinstance(e, (Ident, Index)) and e.name not in sigs:
                raise UndefinedNameError(
                    f"undefined name '{e.name}'", path, e.line, e.col)
            if isinstance(e, Call):
                lo, hi = OPERATORS[e.op]
                n = len(e.args)
                if n < lo or (hi is not None and n > hi):
                    want = f"exactly {lo}" if lo == hi else f"at least {lo}"
                    raise ArityError(
                        f"{e.op} expects {want} argument(s), got {n}",
                        path, e.line, e.col)
    for a in raw_assigns:
        w = expr_width(a.expr, sigs, path)
        lw = sigs[a.lhs].width
        if w != lw:
            raise WidthMismatchError(
                f"cannot assign width {w} expression to '{a.lhs}' of width {lw}",
                path, a.line, a.col)
    for s in circ.wires + circ.outputs:
        if s.name not in circ.assigns:
            raise UnassignedSignalError(
                f"'{s.name}' is never assigned", path, s.line, s.col)
    check_cycles(circ, path)


def expr_width(e, sigs, path):
    """Compute (and cache on the node) the width of an expression,
    checking width rules."""
    if isinstance(e, Const):
        return e.width
    if isinstance(e, Ident):
        return sigs[e.name].width
    if isinstance(e, Index):
        s = sigs[e.name]
        if e.hi < e.lo or e.lo < s.lsb or e.hi > s.msb:
            rng = f"[{e.hi}]" if e.hi == e.lo else f"[{e.hi}:{e.lo}]"
            raise IndexOutOfBoundsError(
                f"{e.name}{rng} is out of bounds for '{e.name}' "
                f"[{s.msb}:{s.lsb}] (width {s.width})",
                path, e.line, e.col)
        e.width = e.hi - e.lo + 1
        return e.width
    if isinstance(e, Concat):
        e.width = sum(expr_width(a, sigs, path) for a in e.args)
        return e.width
    ws = [expr_width(a, sigs, path) for a in e.args]
    op = e.op

    def mismatch(w1, w2, what="operand"):
        raise WidthMismatchError(
            f"{op}: {what} width mismatch: {w1} vs {w2}", path, e.line, e.col)

    if op in ("NOT", "BUF"):
        e.width = ws[0]
    elif op in BITWISE_NARY:
        for w in ws[1:]:
            if w != ws[0]:
                mismatch(ws[0], w)
        e.width = ws[0]
    elif op in ("MUX", "ITE"):
        if ws[0] != 1:
            raise WidthMismatchError(
                f"{op}: selector must have width 1, got width {ws[0]}",
                path, e.line, e.col)
        if ws[1] != ws[2]:
            mismatch(ws[1], ws[2])
        e.width = ws[1]
    elif op.startswith("REDUCE_"):
        e.width = 1
    elif op == "EQ":
        if ws[0] != ws[1]:
            mismatch(ws[0], ws[1])
        e.width = 1
    return e.width


def deps_of(expr):
    out = []
    for e in _walk(expr):
        if isinstance(e, (Ident, Index)) and e.name not in out:
            out.append(e.name)
    return out


def check_cycles(circ, path):
    deps = {n: [d for d in deps_of(a.expr) if d in circ.assigns]
            for n, a in circ.assigns.items()}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in circ.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        pathlist = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack.pop()
                pathlist.pop()
                continue
            if color[nxt] == GRAY:
                idx = pathlist.index(nxt)
                cyc = pathlist[idx:] + [nxt]
                a = circ.assigns[nxt]
                raise CycleError("combinational cycle: " + " -> ".join(cyc),
                                 path, a.line, a.col)
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                pathlist.append(nxt)
                stack.append((nxt, iter(deps[nxt])))


IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


# ---------------------------- JSON format ---------------------------------

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_json_circuit(text, path):
    try:
        doc = json.loads(text)
    except ValueError as e:
        line = getattr(e, "lineno", None)
        col = getattr(e, "colno", None)
        msg = getattr(e, "msg", str(e))
        raise JsonParseError(f"invalid JSON: {msg}", path, line, col)

    def bad(msg):
        raise JsonSchemaError(msg, path)

    if not isinstance(doc, dict):
        bad("top-level JSON value must be an object")
    if "format_version" not in doc:
        bad("missing 'format_version'")
    fv = doc["format_version"]
    if not _is_int(fv) or fv != 1:
        bad(f"unsupported format_version {fv!r}: expected 1")
    for key in ("inputs", "outputs", "wires", "assignments"):
        if key not in doc:
            bad(f"missing '{key}'")
        if not isinstance(doc[key], list):
            bad(f"'{key}' must be an array")

    circ = Circuit()
    deferred = []
    for key, kind in (("inputs", "input"), ("outputs", "output"), ("wires", "wire")):
        for i, port in enumerate(doc[key]):
            where = f"{key}[{i}]"
            if not isinstance(port, dict):
                bad(f"{where} must be an object")
            for f in ("name", "msb", "lsb"):
                if f not in port:
                    bad(f"{where} is missing '{f}'")
            name, msb, lsb = port["name"], port["msb"], port["lsb"]
            if not isinstance(name, str) or not IDENT_RE.match(name):
                bad(f"{where}.name must be an identifier string")
            if not _is_int(msb) or not _is_int(lsb):
                bad(f"{where}.msb and .lsb must be integers")
            if lsb < 0 or msb < lsb:
                bad(f"{where}: require msb >= lsb >= 0, got [{msb}:{lsb}]")
            if name in circ.signals:
                deferred.append(DuplicateNameError(
                    f"duplicate name '{name}'", path))
                continue
            sig = Signal(name, kind, None, None, msb, lsb,
                         not (msb == 0 and lsb == 0))
            circ.signals[name] = sig
            {"input": circ.inputs, "output": circ.outputs,
             "wire": circ.wires}[kind].append(sig)

    raw = []
    for i, a in enumerate(doc["assignments"]):
        where = f"assignments[{i}]"
        if not isinstance(a, dict):
            bad(f"{where} must be an object")
        for f in ("lhs", "rhs"):
            if f not in a:
                bad(f"{where} is missing '{f}'")
            if not isinstance(a[f], str):
                bad(f"{where}.{f} must be a string")
        raw.append(a)

    if deferred:
        raise deferred[0]

    assigns = []
    for a in raw:
        lhs = a["lhs"]
        if not IDENT_RE.match(lhs):
            raise UndefinedNameError(
                f"assignment to undeclared name '{lhs}'", path)
        rhs = a["rhs"]
        toks = tokenize_line(rhs, None, path)
        p = LineParser(toks, rhs, None, path)
        expr = p.parse_expr()
        p.at_end()
        assigns.append(Assignment(lhs, expr, None, None))
    validate(circ, assigns, path)
    return circ


# ---------------------------- BENCH format --------------------------------

BENCH_TOKEN_RE = re.compile(
    r"(?P<ws>[ \t\r\f\v]+)"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<num>[0-9][A-Za-z0-9_']*)"
    r"|(?P<punct>[(),=])"
    r"|(?P<bracket>[\[\]])"
)

BENCH_OPS = ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR")


def _bench_tokens(line, lineno, path):
    toks = []
    pos = 0
    while pos < len(line):
        m = BENCH_TOKEN_RE.match(line, pos)
        if not m:
            raise BenchParseError(f"unexpected character '{line[pos]}'",
                                  path, lineno, pos + 1)
        kind = m.lastgroup
        if kind == "bracket":
            raise BenchParseError(
                "brackets are not allowed in BENCH identifiers (scalar-only)",
                path, lineno, pos + 1)
        if kind == "num":
            raise BenchParseError(
                f"literal '{m.group()}' is not allowed in BENCH files",
                path, lineno, pos + 1)
        if kind != "ws":
            toks.append(Tok(kind, m.group(), pos + 1))
        pos = m.end()
    return toks


def parse_bench(text, path):
    circ = Circuit()
    inputs = {}         # name -> (line, col)
    outputs = []        # (name, line, col)
    assigns = []        # (lhs, op, [(arg, col)], line, col)
    defined = {}

    for lineno, line in enumerate(text.splitlines(), start=1):
        code = line.split("#", 1)[0]
        if not code.strip():
            continue
        toks = _bench_tokens(code, lineno, path)
        if not toks:
            continue

        def fail(msg, tok=None):
            col = tok.col if tok is not None else max(1, len(code.rstrip()))
            raise BenchParseError(msg, path, lineno, col)

        def at(i):
            return toks[i] if i < len(toks) else None

        def expect(i, kind, text=None, what=None):
            t = at(i)
            if t is None:
                fail(f"unexpected end of line, expected {what or text}")
            if t.kind != kind or (text is not None and t.text != text):
                fail(f"expected {what or repr(text)}, found '{t.text}'", t)
            return t

        first = toks[0]
        second = at(1)
        if (first.kind == "ident" and first.text.upper() in ("INPUT", "OUTPUT")
                and second is not None and second.text == "("):
            name = expect(2, "ident", what="identifier")
            expect(3, "punct", ")")
            if len(toks) > 4:
                fail(f"unexpected '{toks[4].text}'", toks[4])
            if first.text.upper() == "INPUT":
                if name.text in defined:
                    raise RedefinitionError(
                        f"'{name.text}' is defined more than once",
                        path, lineno, name.col)
                defined[name.text] = "input"
                inputs[name.text] = (lineno, name.col)
            else:
                outputs.append((name.text, lineno, name.col))
            continue

        lhs = expect(0, "ident", what="identifier")
        expect(1, "punct", "=")
        opt = expect(2, "ident", what="operator")
        op = opt.text.upper()
        if op not in BENCH_OPS:
            fail(f"unknown BENCH operator '{opt.text}'", opt)
        expect(3, "punct", "(")
        args = []
        i = 4
        if at(i) is not None and at(i).text == ")":
            i += 1
        else:
            while True:
                a = expect(i, "ident", what="identifier")
                args.append(a)
                sep = at(i + 1)
                if sep is None:
                    fail("unexpected end of line, expected ',' or ')'")
                if sep.text == ",":
                    i += 2
                    continue
                if sep.text == ")":
                    i += 2
                    break
                fail(f"expected ',' or ')', found '{sep.text}'", sep)
        if i < len(toks):
            fail(f"unexpected '{toks[i].text}' after expression", toks[i])
        if lhs.text in defined:
            raise RedefinitionError(
                f"'{lhs.text}' is defined more than once", path, lineno, lhs.col)
        defined[lhs.text] = "wire"
        call = Call(op, [Ident(a.text, lineno, a.col) for a in args],
                    lineno, opt.col)
        assigns.append(Assignment(lhs.text, call, lineno, lhs.col))

    out_names = set()
    input_outputs = []
    for name, lineno, col in outputs:
        if name not in defined:
            raise UndefinedNameError(
                f"OUTPUT '{name}' is neither an input nor a defined wire",
                path, lineno, col)
        if name in out_names:
            continue
        out_names.add(name)
    for name, (lineno, col) in inputs.items():
        sig = Signal(name, "input", lineno, col)
        circ.signals[name] = sig
        circ.inputs.append(sig)
        if name in out_names:
            input_outputs.append(sig)
    for a in assigns:
        kind = "output" if a.lhs in out_names else "wire"
        sig = Signal(a.lhs, kind, a.line, a.col)
        circ.signals[a.lhs] = sig
        (circ.outputs if kind == "output" else circ.wires).append(sig)
    validate(circ, assigns, path)
    circ.outputs.extend(input_outputs)
    return circ


# ---------------------------- loading -------------------------------------

FORMATS = ("auto", "circ", "json", "bench")
EXT_FORMATS = {".circ": "circ", ".json": "json", ".bench": "bench"}
PARSERS = {"circ": parse_circ, "json": parse_json_circuit, "bench": parse_bench}


def detect_format(path, fmt):
    if fmt and fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1]
    if ext not in EXT_FORMATS:
        raise UnknownInputFormatError(
            f"cannot determine input format from extension of '{path}' "
            f"(use --format circ|json|bench)", path)
    return EXT_FORMATS[ext]


def load_circuit(path, fmt="auto"):
    """Load a circuit; return (circuit, format_name)."""
    if not os.path.isfile(path):
        raise FileNotFoundErr(f"file not found: {path}", path)
    real = detect_format(path, fmt)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise FileNotFoundErr(f"cannot read file: {path}: {e}", path)
    return PARSERS[real](text, path), real


def load_circ(path):
    return load_circuit(path, "circ")[0]


# --------------------------------------------------------------------------
# Evaluation (2-valued)
# --------------------------------------------------------------------------

def _mask(w):
    return (1 << w) - 1


def _apply_op(op, vals, width, arg_widths):
    m = _mask(width)
    if op == "NOT":
        return ~vals[0] & m
    if op == "BUF":
        return vals[0] & m
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "REDUCE_AND":
        return int(vals[0] == _mask(arg_widths[0]))
    if op == "REDUCE_OR":
        return int(vals[0] != 0)
    if op == "REDUCE_XOR":
        return bin(vals[0]).count("1") & 1
    if op == "EQ":
        return int(vals[0] == vals[1])
    if op in ("AND", "NAND"):
        r = m
        for v in vals:
            r &= v
    elif op in ("OR", "NOR"):
        r = 0
        for v in vals:
            r |= v
    else:  # XOR / XNOR
        r = 0
        for v in vals:
            r ^= v
    return ~r & m if op in ("NAND", "NOR", "XNOR") else r


def eval_expr(expr, env, sigs):
    if isinstance(expr, Const):
        return expr.value
    if isinstance(expr, Ident):
        return env[expr.name]
    if isinstance(expr, Index):
        s = sigs[expr.name]
        return (env[expr.name] >> (expr.lo - s.lsb)) & _mask(expr.width)
    if isinstance(expr, Concat):
        r = 0
        for a in expr.args:
            r = (r << _node_width(a, sigs)) | eval_expr(a, env, sigs)
        return r
    vals = [eval_expr(a, env, sigs) for a in expr.args]
    widths = [_node_width(a, sigs) for a in expr.args]
    return _apply_op(expr.op, vals, expr.width, widths)


def _node_width(e, sigs):
    if isinstance(e, Ident):
        return sigs[e.name].width
    return e.width


def topo_order(circ):
    """Assigned signal names in dependency order (iterative DFS)."""
    deps = {n: [d for d in deps_of(a.expr) if d in circ.assigns]
            for n, a in circ.assigns.items()}
    order, done = [], set()
    for root in circ.assign_order:
        if root in done:
            continue
        stack = [(root, iter(deps[root]))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                order.append(node)
                stack.pop()
            elif nxt not in done:
                done.add(nxt)
                stack.append((nxt, iter(deps[nxt])))
    return order


def evaluate(circ, inputs):
    env = dict(inputs)
    for name in topo_order(circ):
        env[name] = eval_expr(circ.assigns[name].expr, env, circ.signals)
    return env


def parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(
        f"invalid value {text!r} for {what}: expected 0 or 1")


def parse_input_value(text, what):
    """Parse a runtime input literal -> (value, width)."""
    try:
        return parse_literal(text)
    except ValueError as e:
        raise InputValueParseError(f"invalid value {text!r} for {what}: {e}")


RADIXES = ("bin", "hex", "dec")
MODES = ("2val", "3val")


# --------------------------------------------------------------------------
# Evaluation (3-valued). A value is a pair (v, x): x marks unknown bits,
# v holds the known bit values (always 0 where x is set).
# --------------------------------------------------------------------------

def parse_input_value3(text, what):
    """Parse a 3-valued runtime literal -> ((v, x), width)."""
    low = text.lower()
    try:
        if low == "x":
            return (0, 1), 1
        digits = None
        width = None
        if low.startswith("0b"):
            digits = low[2:].replace("_", "")
        elif "'" in low:
            size_s, _, rest = low.partition("'")
            size_s = size_s.replace("_", "")
            if rest.startswith("b") and size_s.isdigit() and int(size_s) >= 1:
                width = int(size_s)
                digits = rest[1:].replace("_", "")
        if digits is not None and "x" in digits:
            if any(c not in "01x" for c in digits):
                raise ValueError(f"invalid digit in literal '{text}'")
            if width is None:
                width = len(digits)
            elif len(digits) > width:
                # leading digits beyond the width must be known zeros
                extra = digits[:len(digits) - width]
                if any(c != "0" for c in extra):
                    raise ValueError(
                        f"literal '{text}' does not fit in {width} bits")
                digits = digits[len(digits) - width:]
            v = x = 0
            for c in digits:
                v <<= 1
                x <<= 1
                if c == "1":
                    v |= 1
                elif c == "x":
                    x |= 1
            return (v, x), width
        val, w = parse_literal(text)
        return (val, 0), w
    except ValueError as e:
        raise InputValueParseError(f"invalid value {text!r} for {what}: {e}")


def _bits3(val, w):
    v, x = val
    m = _mask(w)
    return (v & ~x & m), (~v & ~x & m)  # (known ones, known zeros)


def _reduce3(kind, val, w):
    v, x = val
    m = _mask(w)
    ones, zeros = _bits3(val, w)
    if kind == "AND":
        if zeros:
            return (0, 0)
        return (1, 0) if ones == m else (0, 1)
    if kind == "OR":
        if ones:
            return (1, 0)
        return (0, 0) if zeros == m else (0, 1)
    if x & m:
        return (0, 1)
    return (bin(v & m).count("1") & 1, 0)


def _apply_op3(op, vals, width, arg_widths):
    m = _mask(width)
    if op in ("NOT", "BUF"):
        v, x = vals[0]
        x &= m
        if op == "NOT":
            return (~v & ~x & m, x)
        return (v & ~x & m, x)
    if op in ("MUX", "ITE"):
        (sv, sx), a, b = vals
        if not (sx & 1):
            return a if sv & 1 else b
        x = (a[1] | b[1] | (a[0] ^ b[0])) & m
        return (a[0] & ~x & m, x)
    if op.startswith("REDUCE_"):
        return _reduce3(op[7:], vals[0], arg_widths[0])
    if op == "EQ":
        (av, ax), (bv, bx) = vals
        w = arg_widths[0]
        unk = (ax | bx) & _mask(w)
        if (av ^ bv) & ~unk & _mask(w):
            return (0, 0)
        return (0, 1) if unk else (1, 0)
    if op in ("AND", "NAND"):
        ones, zeros = m, 0
        for val in vals:
            o, z = _bits3(val, width)
            ones &= o
            zeros |= z
        r = (ones, m & ~ones & ~zeros)
    elif op in ("OR", "NOR"):
        ones, zeros = 0, m
        for val in vals:
            o, z = _bits3(val, width)
            ones |= o
            zeros &= z
        r = (ones, m & ~ones & ~zeros)
    else:  # XOR / XNOR
        v = x = 0
        for val in vals:
            v ^= val[0]
            x |= val[1]
        x &= m
        r = (v & ~x & m, x)
    if op in ("NAND", "NOR", "XNOR"):
        return (~r[0] & ~r[1] & m, r[1])
    return r


def eval_expr3(expr, env, sigs):
    if isinstance(expr, Const):
        return (expr.value, 0)
    if isinstance(expr, Ident):
        return env[expr.name]
    if isinstance(expr, Index):
        s = sigs[expr.name]
        v, x = env[expr.name]
        sh = expr.lo - s.lsb
        m = _mask(expr.width)
        return ((v >> sh) & m, (x >> sh) & m)
    if isinstance(expr, Concat):
        rv = rx = 0
        for a in expr.args:
            w = _node_width(a, sigs)
            v, x = eval_expr3(a, env, sigs)
            rv = (rv << w) | v
            rx = (rx << w) | x
        return (rv, rx)
    vals = [eval_expr3(a, env, sigs) for a in expr.args]
    widths = [_node_width(a, sigs) for a in expr.args]
    return _apply_op3(expr.op, vals, expr.width, widths)


def evaluate3(circ, inputs):
    env = dict(inputs)
    for name in topo_order(circ):
        env[name] = eval_expr3(circ.assigns[name].expr, env, circ.signals)
    return env


def format_value3(sig, val):
    v, x = val
    chars = []
    for i in range(sig.width - 1, -1, -1):
        if (x >> i) & 1:
            chars.append("X")
        else:
            chars.append(str((v >> i) & 1))
    s = "".join(chars)
    return s if sig.width == 1 else "0b" + s


def format_value(sig, value, radix):
    w = sig.width
    if not sig.is_vector:
        return str(value)
    if radix == "hex":
        return "0x" + format(value, "0{}x".format((w + 3) // 4))
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0{}b".format(w))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

HELP = """usage: circopt.py [--help] [--version] [--json] <command> [args]

Commands:
  check <file>          Parse and validate a circuit file (.circ, .json, .bench)
  eval <file> [--set name=value ...] [--default 0|1] [--allow-extra]
                  [--radix bin|hex|dec] [--mode 2val|3val]
                        Evaluate the circuit
  stats <file>          Circuit metrics and operator histogram
  lint <file> [--max-input-bits N]
                        Warnings (unused inputs, constant outputs)
  dot <file> -o <dot_file> [--cone out1,out2,...]
                        Export as Graphviz DOT
  cone <file> -o <out> --outputs y,z [--out-format circ|json]
                        Extract the subcircuit needed for some outputs
  truth-table <file> --max-input-bits N [--radix bin|hex|dec] [-o <path>]
                  [--out-format csv|json]
                        Exhaustive truth table (2val)
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z]
                        Check functional equivalence (exit 10 if different)
  opt <file> -o <out> [--out-format circ|json|bench]
                  [--pipeline default|clean|area|depth] [--passes p1,p2,...]
                  [--max-iters K] [--fanin-limit none|2|3|4]
                  [--rename keep|compact] [--verify --max-input-bits N
                  [--trials T]] [--report <path>]
                        Optimize a circuit

Global flags:
  --help                Show this help and exit
  --version             Show version and exit
  --json                Emit a single JSON object on stdout
  --format auto|circ|json|bench
                        Input format (default auto: by file extension)
  --seed N              Seed for randomized behavior (equiv)

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check", "eval", "stats", "lint", "dot", "cone", "truth-table",
            "equiv", "opt")


def sig_info(sigs):
    return [{"name": s.name, "msb": s.msb, "lsb": s.lsb}
            for s in sorted(sigs, key=lambda s: s.name)]


def reject_flags(args):
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError(f"unknown flag: {a}")


def extract_format(args):
    """Pull '--format VALUE' / '--format=VALUE' out of a command's args."""
    fmt = "auto"
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--format":
            if i + 1 >= len(args):
                raise CliUsageError("--format requires a value")
            fmt = args[i + 1]
            i += 2
        elif a.startswith("--format="):
            fmt = a[len("--format="):]
            i += 1
        else:
            rest.append(a)
            i += 1
            continue
        if fmt not in FORMATS:
            raise CliUsageError(
                f"invalid --format {fmt!r}: expected auto, circ, json or bench")
    return rest, fmt


def cmd_check(args, ctx):
    reject_flags(args)
    if len(args) != 1:
        raise CliUsageError("check requires exactly one file argument")
    circ, fmt = load_circuit(args[0], ctx.get("format", "auto"))
    result = {
        "format": fmt,
        "inputs": sig_info(circ.inputs),
        "outputs": sig_info(circ.outputs),
    }
    text = (
        f"OK: {args[0]}\n"
        f"inputs: {' '.join(s['name'] for s in result['inputs'])}\n"
        f"outputs: {' '.join(s['name'] for s in result['outputs'])}"
    )
    return result, text


def cmd_eval(args, ctx):
    files = []
    sets = []
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    default_raw = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--set", "--default", "--radix", "--mode"):
            if i + 1 >= len(args):
                raise CliUsageError(f"{a} requires a value")
            val = args[i + 1]
            i += 2
            if a == "--set":
                if "=" not in val:
                    raise CliUsageError(
                        f"--set expects name=value, got {val!r}")
                name, _, v = val.partition("=")
                if not name:
                    raise CliUsageError(
                        f"--set expects name=value, got {val!r}")
                sets.append((name, v))
            elif a == "--radix":
                if val not in RADIXES:
                    raise CliUsageError(
                        f"invalid --radix {val!r}: expected bin, hex or dec")
                radix = val
            elif a == "--mode":
                if val not in MODES:
                    raise CliUsageError(
                        f"invalid --mode {val!r}: expected 2val or 3val")
                mode = val
            else:
                default_raw = val
            continue
        if a.startswith("--set="):
            args = args[:i] + ["--set", a[len("--set="):]] + args[i + 1:]
            continue
        if a.startswith("--radix="):
            args = args[:i] + ["--radix", a[len("--radix="):]] + args[i + 1:]
            continue
        if a.startswith("--mode="):
            args = args[:i] + ["--mode", a[len("--mode="):]] + args[i + 1:]
            continue
        if a.startswith("--default="):
            args = args[:i] + ["--default", a[len("--default="):]] + args[i + 1:]
            continue
        if a == "--allow-extra":
            allow_extra = True
        elif a.startswith("-") and a != "-":
            raise CliUsageError(f"unknown flag: {a}")
        else:
            files.append(a)
        i += 1
    if len(files) != 1:
        raise CliUsageError("eval requires exactly one file argument")
    if mode == "3val" and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            f"--radix {radix} is not allowed with --mode 3val (only bin)")
    three = mode == "3val"
    if default_raw is not None:
        if three and default_raw.lower() == "x":
            default = "X"
        else:
            default = parse_bit(default_raw, "--default")
    if three:
        sets = [(n, parse_input_value3(v, f"input '{n}'")) for n, v in sets]
    else:
        sets = [(n, parse_input_value(v, f"input '{n}'")) for n, v in sets]
    circ, _fmt = load_circuit(files[0], ctx.get("format", "auto"))

    input_sigs = {s.name: s for s in circ.inputs}
    input_names = set(input_sigs)
    values = {}
    for name, (v, w) in sets:
        if name not in input_names:
            if allow_extra:
                continue
            raise UnknownInputError(f"unknown input '{name}'")
        sw = input_sigs[name].width
        if w != sw:
            raise InputWidthMismatchError(
                f"input '{name}' has width {sw} but value has width {w}")
        values[name] = v
    missing = sorted(n for n in input_names if n not in values)
    if missing:
        if default is None:
            raise MissingInputError(
                "missing value for input(s): " + ", ".join(missing))
        for n in missing:
            m = _mask(input_sigs[n].width)
            if not three:
                values[n] = m if default else 0
            elif default == "X":
                values[n] = (0, m)
            else:
                values[n] = (m if default else 0, 0)

    if three:
        env = evaluate3(circ, values)
        fmt = format_value3
    else:
        env = evaluate(circ, values)
        fmt = lambda s, val: format_value(s, val, radix)  # noqa: E731
    outs = [{"name": s.name, "msb": s.msb, "lsb": s.lsb,
             "value": fmt(s, env[s.name])}
            for s in sorted(circ.outputs, key=lambda s: s.name)]
    result = {"mode": mode, "radix": radix, "outputs": outs}
    text = "\n".join(f"{o['name']}={o['value']}" for o in outs)
    return result, text


# --------------------------------------------------------------------------
# Analysis: stats / lint / dot
# --------------------------------------------------------------------------

HIST_CATEGORIES = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT",
                   "OR", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def op_category(expr):
    if isinstance(expr, Concat):
        return "CONCAT"
    if isinstance(expr, Call):
        op = expr.op.upper()
        return "MUX" if op == "ITE" else op
    return "BUF"


def dep_refs(expr):
    """All referenced base signal names, with duplicates."""
    return [e.name for e in _walk(expr) if isinstance(e, (Ident, Index))]


def split_options(args, value_opts, cmd):
    """Parse '--opt value' / '--opt=value' options; return (files, opts)."""
    files, opts = [], {}
    i = 0
    while i < len(args):
        a = args[i]
        key = None
        if a in value_opts:
            if i + 1 >= len(args):
                raise CliUsageError(f"{a} requires a value")
            key, val = a, args[i + 1]
            i += 2
        elif "=" in a and a.split("=", 1)[0] in value_opts:
            key, val = a.split("=", 1)
            i += 1
        elif a.startswith("-") and a != "-":
            raise CliUsageError(f"unknown flag: {a}")
        else:
            files.append(a)
            i += 1
            continue
        opts[key] = val
    if len(files) != 1:
        raise CliUsageError(f"{cmd} requires exactly one file argument")
    return files[0], opts


def signal_depths(circ):
    depth = {s.name: 0 for s in circ.inputs}
    for name in topo_order(circ):
        refs = dep_refs(circ.assigns[name].expr)
        depth[name] = 1 + max((depth.get(r, 0) for r in refs), default=0)
    return depth


def cmd_stats(args, ctx):
    path, _ = split_options(args, (), "stats")
    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    result = compute_stats(circ)
    hist = result["op_histogram"]
    lines = [f"{k}: {v}" for k, v in result.items() if k != "op_histogram"]
    lines += [f"op {k}: {v}" for k, v in hist.items()]
    return result, "\n".join(lines)


def compute_stats(circ):
    hist = {k: 0 for k in HIST_CATEGORIES}
    edges = 0
    for a in circ.assigns.values():
        cat = op_category(a.expr)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(dep_refs(a.expr))
    depths = signal_depths(circ)
    depth = max((depths.get(s.name, 0) for s in circ.outputs), default=0)
    result = {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len(circ.wires),
        "assignments_count": len(circ.assigns),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }
    return result


def backward_cone(circ, roots):
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        a = circ.assigns.get(n)
        if a is not None:
            stack.extend(dep_refs(a.expr))
    return seen


def _constant_outputs(circ):
    ins = list(circ.inputs)
    total = sum(s.width for s in ins)
    outs = sorted(circ.outputs, key=lambda s: s.name)
    first = None
    candidates = set(s.name for s in outs)
    for combo in range(1 << total):
        values = {}
        shift = 0
        for s in ins:
            values[s.name] = (combo >> shift) & _mask(s.width)
            shift += s.width
        env = evaluate(circ, values)
        if first is None:
            first = {s.name: env[s.name] for s in outs}
            continue
        for n in list(candidates):
            if env[n] != first[n]:
                candidates.discard(n)
        if not candidates:
            break
    res = []
    for s in outs:
        if s.name in candidates and first is not None:
            v = first[s.name]
            val = ("0b" + format(v, "0{}b".format(s.width))) if s.is_vector else str(v)
            res.append((s.name, val))
    return res


def cmd_lint(args, ctx):
    path, opts = split_options(args, ("--max-input-bits",), "lint")
    limit = 16
    if "--max-input-bits" in opts:
        raw = opts["--max-input-bits"]
        try:
            limit = int(raw)
        except ValueError:
            raise CliUsageError(f"invalid --max-input-bits {raw!r}: expected integer")
        if limit < 0:
            raise CliUsageError(f"invalid --max-input-bits {raw!r}: must be >= 0")
    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    warnings = []
    used = backward_cone(circ, [s.name for s in circ.outputs])
    for s in circ.inputs:
        if s.name not in used:
            warnings.append({"type": "UnusedInputWarning", "name": s.name,
                             "message": f"input '{s.name}' is not used by any output"})
    total = sum(s.width for s in circ.inputs)
    if total > limit:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": f"constant output check skipped: {total} input bits "
                       f"exceeds limit {limit}"})
    else:
        for name, val in _constant_outputs(circ):
            warnings.append({"type": "ConstantOutputWarning", "name": name,
                             "message": f"output '{name}' is constant",
                             "value": val})
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    text = "\n".join(
        f"{w['type']}: {w['message']}" for w in warnings) or "no warnings"
    return {"warnings": warnings}, text


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _sig_label(s):
    return f"{s.name}[{s.msb}:{s.lsb}]" if s.is_vector else s.name


def cmd_dot(args, ctx):
    path, opts = split_options(args, ("-o", "--output", "--cone"), "dot")
    out_path = opts.get("-o", opts.get("--output"))
    if not out_path:
        raise CliUsageError("dot requires -o <dot_file>")
    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    keep = None
    if "--cone" in opts:
        names = [n.strip() for n in opts["--cone"].split(",") if n.strip()]
        if not names:
            raise CliUsageError("--cone requires at least one output name")
        out_names = {s.name for s in circ.outputs}
        for n in names:
            if n not in out_names:
                raise UndefinedNameError(f"unknown output: {n}")
        keep = backward_cone(circ, names)
    input_names = {s.name for s in circ.inputs}

    def node_id(n):
        return ("in:" if n in input_names else "sig:") + n

    lines = set()
    for s in list(circ.inputs) + list(circ.wires) + list(circ.outputs):
        if keep is not None and s.name not in keep:
            continue
        lines.add(f"  {_dot_quote(node_id(s.name))} "
                  f"[label={_dot_quote(_sig_label(s))}];")
    for lhs, a in circ.assigns.items():
        if keep is not None and lhs not in keep:
            continue
        op = _dot_quote("op:" + lhs)
        lines.add(f"  {op} [label={_dot_quote(op_category(a.expr))}, shape=box];")
        for d in dep_refs(a.expr):
            lines.add(f"  {_dot_quote(node_id(d))} -> {op};")
        lines.add(f"  {op} -> {_dot_quote(node_id(lhs))};")
    content = "digraph circopt {\n" + "".join(l + "\n" for l in sorted(lines)) + "}\n"
    try:
        with open(out_path, "w") as f:
            f.write(content)
    except OSError as e:
        raise CliUsageError(f"cannot write {out_path}: {e.strerror or e}")
    return {"dot_path": out_path}, f"wrote {out_path}"


# --------------------------------------------------------------------------
# Part 7: cone / truth-table / equiv
# --------------------------------------------------------------------------

ASSOC_OPS = ("AND", "OR", "XOR")


def format_expr(e):
    """Canonical text of an expression (flattening/sorting associative ops)."""
    if isinstance(e, Const):
        if e.width == 1:
            return str(e.value)
        return "0b" + format(e.value, "0{}b".format(e.width))
    if isinstance(e, Ident):
        return e.name
    if isinstance(e, Index):
        if e.hi == e.lo:
            return f"{e.name}[{e.hi}]"
        return f"{e.name}[{e.hi}:{e.lo}]"
    if isinstance(e, Concat):
        return "{" + ", ".join(format_expr(a) for a in e.args) + "}"
    op = e.op.upper()
    if op in ASSOC_OPS:
        flat = []
        stack = list(reversed(e.args))
        while stack:
            a = stack.pop()
            if isinstance(a, Call) and a.op.upper() == op:
                stack.extend(reversed(a.args))
            else:
                flat.append(a)
        args = sorted(format_expr(a) for a in flat)
    else:
        args = [format_expr(a) for a in e.args]
    return f"{op}(" + ", ".join(args) + ")"


def canonical_order(circ, names):
    """Kahn topological order over `names`; ties broken by name."""
    import heapq
    names = set(names)
    deps = {n: set(d for d in deps_of(circ.assigns[n].expr) if d in names)
            for n in names}
    users = {n: [] for n in names}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    indeg = {n: len(ds) for n, ds in deps.items()}
    heap = [n for n, k in indeg.items() if k == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            indeg[u] -= 1
            if indeg[u] == 0:
                heapq.heappush(heap, u)
    return order


def _decl(s):
    if s.is_vector or s.msb != 0 or s.lsb != 0:
        return f"{s.name}[{s.msb}:{s.lsb}]"
    return s.name


def _port(s):
    return {"name": s.name, "msb": s.msb, "lsb": s.lsb}


def write_canonical(inputs, outputs, wires, assigns, fmt):
    inputs = sorted(inputs, key=lambda s: s.name)
    outputs = sorted(outputs, key=lambda s: s.name)
    wires = sorted(wires, key=lambda s: s.name)
    if fmt == "json":
        doc = {
            "format_version": 1,
            "inputs": [_port(s) for s in inputs],
            "outputs": [_port(s) for s in outputs],
            "wires": [_port(s) for s in wires],
            "assignments": [{"lhs": l, "rhs": r} for l, r in assigns],
        }
        return json.dumps(doc, indent=2) + "\n"
    lines = []
    if inputs:
        lines.append("input " + " ".join(_decl(s) for s in inputs))
    lines.append("output " + " ".join(_decl(s) for s in outputs))
    if wires:
        lines.append("wire " + " ".join(_decl(s) for s in wires))
    lines.append("")
    lines.extend(f"{l} = {r}" for l, r in assigns)
    return "\n".join(lines) + "\n"


def _split_names(raw, flag):
    names = [n.strip() for n in raw.split(",") if n.strip()]
    if not names:
        raise CliUsageError(f"{flag} requires at least one output name")
    return names


def _parse_nonneg(raw, flag):
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise CliUsageError(f"invalid {flag} {raw!r}: expected integer")
    if v < 0:
        raise CliUsageError(f"invalid {flag} {raw!r}: must be >= 0")
    return v


def cmd_cone(args, ctx):
    path, opts = split_options(args, ("-o", "--outputs", "--out-format"), "cone")
    out_path = opts.get("-o")
    if not out_path:
        raise CliUsageError("cone requires -o <out_file>")
    if "--outputs" not in opts:
        raise CliUsageError("cone requires --outputs name1,name2,...")
    names = _split_names(opts["--outputs"], "--outputs")
    out_fmt = opts.get("--out-format")
    if out_fmt is not None:
        if out_fmt == "bench":
            raise UnsupportedFeatureError(
                "BENCH output is not supported by cone")
        if out_fmt not in ("circ", "json"):
            raise CliUsageError(
                f"invalid --out-format {out_fmt!r}: expected circ or json")
    else:
        ext = os.path.splitext(out_path)[1]
        if ext == ".circ":
            out_fmt = "circ"
        elif ext == ".json":
            out_fmt = "json"
        elif ext == ".bench":
            raise UnsupportedFeatureError(
                "BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                f"cannot determine output format from extension of "
                f"'{out_path}' (use --out-format circ|json)", out_path)
    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    out_sigs = {s.name: s for s in circ.outputs}
    for n in names:
        if n not in out_sigs:
            raise UndefinedNameError(f"unknown output: {n}")
    wanted = set(names)
    keep = backward_cone(circ, wanted)
    inputs = [s for s in circ.inputs if s.name in keep]
    outputs = [out_sigs[n] for n in sorted(wanted)]
    wires = [s for s in circ.wires + circ.outputs
             if s.name in keep and s.name not in wanted]
    assigned = [n for n in keep if n in circ.assigns]
    order = canonical_order(circ, assigned)
    assigns = [(n, format_expr(circ.assigns[n].expr)) for n in order]
    content = write_canonical(inputs, outputs, wires, assigns, out_fmt)
    try:
        with open(out_path, "w", newline="\n") as f:
            f.write(content)
    except OSError as e:
        raise CliUsageError(f"cannot write {out_path}: {e.strerror or e}")
    return {"out_path": out_path}, f"wrote {out_path}"


class FastEval:
    """Evaluator with the topological order computed once."""

    def __init__(self, circ):
        self.circ = circ
        self.order = [(n, circ.assigns[n].expr) for n in topo_order(circ)]

    def __call__(self, values):
        env = dict(values)
        sigs = self.circ.signals
        for n, e in self.order:
            env[n] = eval_expr(e, env, sigs)
        return env


def _bin_value(s, v):
    return format_value(s, v, "bin")


def _assign_from_combo(sorted_inputs, combo, total):
    values = {}
    shift = total
    for s in sorted_inputs:
        shift -= s.width
        values[s.name] = (combo >> shift) & _mask(s.width)
    return values


def cmd_truth_table(args, ctx):
    path, opts = split_options(
        args, ("--max-input-bits", "--radix", "-o", "--out-format", "--mode"),
        "truth-table")
    if "--max-input-bits" not in opts:
        raise CliUsageError("truth-table requires --max-input-bits N")
    limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits")
    radix = opts.get("--radix", "bin")
    if radix not in RADIXES:
        raise CliUsageError(f"invalid --radix {radix!r}: expected bin, hex or dec")
    mode = opts.get("--mode", "2val")
    if mode not in MODES:
        raise CliUsageError(f"invalid --mode {mode!r}: expected 2val or 3val")
    if mode == "3val":
        raise UnsupportedFeatureError("truth-table supports only --mode 2val")
    out_fmt = opts.get("--out-format", "csv")
    if out_fmt not in ("csv", "json"):
        raise CliUsageError(f"invalid --out-format {out_fmt!r}: expected csv or json")
    out_path = opts.get("-o")
    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    ins = sorted(circ.inputs, key=lambda s: s.name)
    outs = sorted(circ.outputs, key=lambda s: s.name)
    total = sum(s.width for s in ins)
    if total > limit:
        raise InputLimitExceeded(
            f"circuit has {total} input bits, exceeding --max-input-bits {limit}")
    ev = FastEval(circ)
    rows = []
    for combo in range(1 << total):
        values = _assign_from_combo(ins, combo, total)
        env = ev(values)
        rows.append((
            {s.name: format_value(s, values[s.name], radix) for s in ins},
            {s.name: format_value(s, env[s.name], radix) for s in outs},
        ))
    result = {
        "radix": radix,
        "inputs": [_port(s) for s in ins],
        "outputs": [_port(s) for s in outs],
        "rows": [{"inputs": i, "outputs": o} for i, o in rows],
    }
    csv_lines = [",".join([s.name for s in ins] + [s.name for s in outs])]
    for i, o in rows:
        csv_lines.append(",".join([i[s.name] for s in ins] +
                                  [o[s.name] for s in outs]))
    csv_text = "\n".join(csv_lines)
    if out_fmt == "json":
        file_text = json.dumps(dict({"ok": True, "command": "truth-table"},
                                    **result), separators=(",", ":"))
    else:
        file_text = csv_text
    if out_path:
        try:
            with open(out_path, "w", newline="\n") as f:
                f.write(file_text + "\n")
        except OSError as e:
            raise CliUsageError(f"cannot write {out_path}: {e.strerror or e}")
        return result, ""
    return result, file_text


def cmd_equiv(args, ctx):
    files, opts = [], {}
    value_opts = ("--max-input-bits", "--trials", "--outputs")
    i = 0
    while i < len(args):
        a = args[i]
        if a in value_opts:
            if i + 1 >= len(args):
                raise CliUsageError(f"{a} requires a value")
            opts[a] = args[i + 1]
            i += 2
            continue
        if "=" in a and a.split("=", 1)[0] in value_opts:
            k, v = a.split("=", 1)
            opts[k] = v
        elif a.startswith("-") and a != "-":
            raise CliUsageError(f"unknown flag: {a}")
        else:
            files.append(a)
        i += 1
    if len(files) != 2:
        raise CliUsageError("equiv requires exactly two file arguments")
    if "--max-input-bits" not in opts:
        raise CliUsageError("equiv requires --max-input-bits N")
    limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits")
    trials = _parse_nonneg(opts.get("--trials", "10000"), "--trials")
    restrict = None
    if "--outputs" in opts:
        restrict = _split_names(opts["--outputs"], "--outputs")
    fmt = ctx.get("format", "auto")
    ca, _ = load_circuit(files[0], fmt)
    cb, _ = load_circuit(files[1], fmt)
    return equiv_core(ca, cb, limit, trials, ctx.get("seed", 0), restrict)


def equiv_core(ca, cb, limit, trials, seed, restrict=None):
    def ports(sigs):
        return sorted((s.name, s.msb, s.lsb) for s in sigs)

    if ports(ca.inputs) != ports(cb.inputs):
        raise PortMismatchError("circuit inputs do not match")
    oa = {s.name: s for s in ca.outputs}
    ob = {s.name: s for s in cb.outputs}
    if restrict is None:
        if ports(ca.outputs) != ports(cb.outputs):
            raise PortMismatchError("circuit outputs do not match")
        compared = sorted(oa)
    else:
        compared = sorted(set(restrict))
        for n in compared:
            if n not in oa or n not in ob:
                raise PortMismatchError(
                    f"output '{n}' is not present in both circuits")
            if (oa[n].msb, oa[n].lsb) != (ob[n].msb, ob[n].lsb):
                raise PortMismatchError(f"output '{n}' ranges differ")
    ins = sorted(ca.inputs, key=lambda s: s.name)
    total = sum(s.width for s in ins)
    eva, evb = FastEval(ca), FastEval(cb)

    if total <= limit:
        method = "exhaustive"
        gen = (_assign_from_combo(ins, c, total) for c in range(1 << total))
    else:
        import random
        method = "randomized"
        rng = random.Random(seed)

        def _rand():
            for _ in range(trials):
                yield {s.name: rng.getrandbits(s.width) for s in ins}
        gen = _rand()

    comparisons = 0
    for values in gen:
        comparisons += 1
        ea, eb = eva(values), evb(values)
        if any(ea[n] != eb[n] for n in compared):
            ce = {
                "inputs": [dict(_port(s), value=_bin_value(s, values[s.name]))
                           for s in ins],
                "outputs_compared": compared,
                "a_outputs": [dict(_port(oa[n]), value=_bin_value(oa[n], ea[n]))
                              for n in compared],
                "b_outputs": [dict(_port(ob[n]), value=_bin_value(ob[n], eb[n]))
                              for n in compared],
            }
            result = {"equivalent": False, "method": method,
                      "comparisons": comparisons, "counterexample": ce,
                      "__exit__": EXIT_NONEQUIV}
            lines = [f"not equivalent ({method}, {comparisons} comparisons)",
                     "counterexample:"]
            lines += [f"  {x['name']}={x['value']}" for x in ce["inputs"]]
            lines += [f"  a: {x['name']}={x['value']}" for x in ce["a_outputs"]]
            lines += [f"  b: {x['name']}={x['value']}" for x in ce["b_outputs"]]
            return result, "\n".join(lines)
    result = {"equivalent": True, "method": method, "comparisons": comparisons}
    return result, f"equivalent ({method}, {comparisons} comparisons)"


def extract_seed(args):
    """Pull '--seed VALUE' / '--seed=VALUE' out of args; return (rest, seed)."""
    seed = None
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--seed":
            if i + 1 >= len(args):
                raise CliUsageError("--seed requires a value")
            raw = args[i + 1]
            i += 2
        elif a.startswith("--seed="):
            raw = a[len("--seed="):]
            i += 1
        else:
            rest.append(a)
            i += 1
            continue
        if not re.fullmatch(r"[0-9]+", raw):
            raise CliUsageError(
                f"invalid --seed {raw!r}: expected a non-negative integer")
        seed = int(raw)
    return rest, seed


# --------------------------------------------------------------------------
# Part 8: opt
# --------------------------------------------------------------------------
#
# Internal expression IR (hashable tuples, width always at index 1):
#   ('C', w, value)                 literal
#   ('R', w, name, hi, lo)          whole signal (hi = lo = None) or slice
#   ('CAT', w, (args...))           concatenation (MSB first)
#   (OP, w, (args...))              operator call, OP uppercase

OPT_PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
OPT_PIPELINES = {
    "default": ("normalize", "constfold", "algebra", "cse", "dce"),
    "clean": ("normalize", "constfold", "dce"),
    "area": ("normalize", "constfold", "algebra", "cse", "dce", "fanin"),
    "depth": ("normalize", "constfold", "algebra", "cse", "dce"),
}
ALL_FLAGS = frozenset(("norm", "const", "alg"))


def C(w, v):
    return ("C", w, v & _mask(w))


def R(w, name, hi=None, lo=None):
    return ("R", w, name, hi, lo)


def is_c(e):
    return e[0] == "C"


def is_r(e):
    return e[0] == "R"


_FMT_CACHE = {}


def fmt_ir(e):
    s = _FMT_CACHE.get(e)
    if s is not None:
        return s
    k = e[0]
    if k == "C":
        s = str(e[2]) if e[1] == 1 else "0b" + format(e[2], "0{}b".format(e[1]))
    elif k == "R":
        if e[3] is None:
            s = e[2]
        elif e[3] == e[4]:
            s = f"{e[2]}[{e[3]}]"
        else:
            s = f"{e[2]}[{e[3]}:{e[4]}]"
    elif k == "CAT":
        s = "{" + ", ".join(fmt_ir(a) for a in e[2]) + "}"
    else:
        s = k + "(" + ", ".join(fmt_ir(a) for a in e[2]) + ")"
    _FMT_CACHE[e] = s
    return s


def ast_to_ir(e, sigs):
    if isinstance(e, Const):
        return C(e.width, e.value)
    if isinstance(e, Ident):
        return R(sigs[e.name].width, e.name)
    if isinstance(e, Index):
        return R(e.hi - e.lo + 1, e.name, e.hi, e.lo)
    if isinstance(e, Concat):
        return ("CAT", e.width, tuple(ast_to_ir(a, sigs) for a in e.args))
    return (e.op.upper(), e.width, tuple(ast_to_ir(a, sigs) for a in e.args))


def ir_refs(e, out):
    k = e[0]
    if k == "R":
        out.add(e[2])
    elif k != "C":
        for a in e[2]:
            ir_refs(a, out)
    return out


class OptCircuit:
    def __init__(self, circ):
        self.inputs = list(circ.inputs)
        self.outputs = list(circ.outputs)
        self.sigs = dict(circ.signals)
        self.out_names = {s.name for s in self.outputs}
        self.wires = {s.name: s for s in circ.wires}
        self.assigns = {}
        for n in circ.assign_order:
            self.assigns[n] = ast_to_ir(circ.assigns[n].expr, circ.signals)
        self.counter = 0

    def snapshot(self):
        return (tuple(self.assigns.items()), tuple(sorted(self.wires)))

    def fresh(self, prefix, width):
        while True:
            name = f"{prefix}{self.counter}"
            self.counter += 1
            if name not in self.sigs:
                break
        sig = Signal(name, "wire", 0, 0, width - 1, 0, width > 1)
        self.sigs[name] = sig
        self.wires[name] = sig
        return name

    def remove_wire(self, name):
        del self.wires[name]
        del self.assigns[name]
        del self.sigs[name]


# ---------------------------- simplifier ----------------------------------

def _bits_of(e, sigs):
    """Bit expressions of a ref/const, MSB first (or None)."""
    w = e[1]
    if is_c(e):
        return [C(1, (e[2] >> i) & 1) for i in range(w - 1, -1, -1)]
    if is_r(e):
        if e[3] is None:
            s = sigs[e[2]]
            hi, lo = s.msb, s.lsb
        else:
            hi, lo = e[3], e[4]
        return [norm_ref(R(1, e[2], i, i), sigs) for i in range(hi, lo - 1, -1)]
    return None


def norm_ref(e, sigs):
    if e[3] is not None:
        s = sigs[e[2]]
        if e[3] == s.msb and e[4] == s.lsb:
            return R(e[1], e[2])
    return e


class Simplifier:
    def __init__(self, sigs, flags, defs=None):
        self.sigs = sigs
        self.flags = flags
        self.memo = {}
        self.defs = defs if defs is not None else {}

    def _def_of(self, x):
        """Definition of a whole-signal reference to an assigned signal."""
        if x[0] == "R" and x[3] is None:
            d = self.defs.get(x[2])
            if d is not None and d[1] == x[1]:
                return d
        return None

    def _alt_keys(self, x):
        """Keys under which expression `x` is known (itself + its def)."""
        ks = {fmt_ir(x)}
        d = self._def_of(x)
        if d is not None:
            ks.add(fmt_ir(d))
        return ks

    def run(self, e):
        r = self.memo.get(e)
        if r is None:
            r = self._simp(e)
            self.memo[e] = r
        return r

    def mk(self, op, w, args):
        """Build an already-simplified-children node and simplify it."""
        return self.run((op, w, tuple(args)))

    def _simp(self, e):
        k = e[0]
        f = self.flags
        if k == "C":
            return e
        if k == "R":
            return norm_ref(e, self.sigs) if "norm" in f else e
        w = e[1]
        args = [self.run(a) for a in e[2]]
        if k == "CAT":
            if "norm" in f:
                flat = []
                for a in args:
                    flat.extend(a[2] if a[0] == "CAT" else [a])
                args = flat
                if len(args) == 1:
                    return args[0]
            if "const" in f and all(is_c(a) for a in args):
                v = 0
                for a in args:
                    v = (v << a[1]) | a[2]
                return C(w, v)
            return ("CAT", w, tuple(args))
        op = k
        if "norm" in f:
            if op == "ITE":
                return self.mk("MUX", w, args)
            if op == "BUF":
                return args[0]
            if op in ("NAND", "NOR", "XNOR"):
                inner = self.mk(op[1:] if op != "NAND" else "AND", w, args) \
                    if op != "XNOR" else self.mk("XOR", w, args)
                return self.mk("NOT", w, [inner])
            if op.startswith("REDUCE_"):
                a = args[0]
                base = op[len("REDUCE_"):]
                if a[1] == 1:
                    return a
                bits = _bits_of(a, self.sigs)
                if bits is not None:
                    return self.mk(base, 1, [self.run(b) for b in bits])
            if op == "EQ":
                a, b = args
                if a[1] == 1:
                    return self.mk("NOT", 1, [self.mk("XOR", 1, [a, b])])
                ba, bb = _bits_of(a, self.sigs), _bits_of(b, self.sigs)
                if ba is not None and bb is not None:
                    xs = [self.mk("XOR", 1, [self.run(x), self.run(y)])
                          for x, y in zip(ba, bb)]
                    return self.mk("NOT", 1, [self.mk("OR", 1, xs)])
        if op in ASSOC_OPS:
            return self._assoc(op, w, args)
        if op == "NOT":
            a = args[0]
            if "const" in f and is_c(a):
                return C(w, ~a[2])
            if "alg" in f and a[0] == "NOT":
                return a[2][0]
            return ("NOT", w, (a,))
        if op in ("MUX", "ITE"):
            s, a, b = args
            if "const" in f or "alg" in f:
                if is_c(s):
                    return a if s[2] else b
                if fmt_ir(a) == fmt_ir(b):
                    return a
            if "const" in f and w == 1 and is_c(a) and is_c(b):
                if a[2] == 1 and b[2] == 0:
                    return s
                if a[2] == 0 and b[2] == 1:
                    return self.mk("NOT", 1, [s])
            if "alg" in f and s[0] == "NOT":
                return self.mk(op, w, [s[2][0], b, a])
            return (op, w, (s, a, b))
        if "const" in f and all(is_c(a) for a in args):
            vals = [a[2] for a in args]
            return C(w, _apply_op(op, vals, w, [a[1] for a in args]))
        return (op, w, tuple(args))

    def _assoc(self, op, w, args):
        f = self.flags
        ones = _mask(w)
        if "norm" in f:
            flat = []
            for a in args:
                if a[0] == op:
                    flat.extend(a[2])
                else:
                    flat.append(a)
            args = flat
        negate = False
        if "const" in f:
            consts = [a for a in args if is_c(a)]
            rest = [a for a in args if not is_c(a)]
            if op == "AND":
                if any(c[2] == 0 for c in consts):
                    return C(w, 0)
                acc = ones
                for c in consts:
                    acc &= c[2]
                args = rest + ([C(w, acc)] if acc != ones or not rest else [])
            elif op == "OR":
                if any(c[2] == ones for c in consts):
                    return C(w, ones)
                acc = 0
                for c in consts:
                    acc |= c[2]
                args = rest + ([C(w, acc)] if acc != 0 or not rest else [])
            else:
                acc = 0
                for c in consts:
                    acc ^= c[2]
                if acc == ones and rest:
                    negate = True
                    acc = 0
                args = rest + ([C(w, acc)] if acc != 0 or not rest else [])
        if "alg" in f:
            keyed = [(fmt_ir(a), a) for a in args]
            if op == "XOR":
                counts = {}
                for k, a in keyed:
                    counts[k] = counts.get(k, 0) + 1
                seen = set()
                new = []
                for k, a in keyed:
                    if counts[k] % 2 == 1 and k not in seen:
                        seen.add(k)
                        new.append(a)
                args = new
                # x XOR NOT(x) = ones
                keys = {fmt_ir(a) for a in args}
                drop = set()
                for a in args:
                    if a[0] == "NOT" and fmt_ir(a[2][0]) in keys \
                            and fmt_ir(a) not in drop:
                        drop.add(fmt_ir(a))
                        drop.add(fmt_ir(a[2][0]))
                        negate = not negate
                if drop:
                    args = [a for a in args if fmt_ir(a) not in drop]
                if not args:
                    res = C(w, ones if negate else 0)
                    return res
            else:
                seen = set()
                new = []
                for k, a in keyed:
                    if k not in seen:
                        seen.add(k)
                        new.append(a)
                args = new
                keys = seen
                for a in args:
                    if a[0] == "NOT" and fmt_ir(a[2][0]) in keys:
                        return C(w, 0 if op == "AND" else ones)
                # absorption: X op (X dual Y) = X
                dual = "OR" if op == "AND" else "AND"

                def inner(x):
                    if x[0] == dual:
                        return list(x[2])
                    d = self._def_of(x)
                    if d is not None and d[0] == dual:
                        return list(d[2])
                    return None
                inners = [inner(a) for a in args]
                tsets = []
                for ins in inners:
                    ts = set()
                    for t in (ins or []):
                        ts |= self._alt_keys(t)
                    tsets.append(ts)
                keep = []
                for j, a in enumerate(args):
                    absorbed = False
                    if inners[j] is not None:
                        for i in range(len(args)):
                            if i == j:
                                continue
                            if inners[i] is None:
                                if self._alt_keys(args[i]) & tsets[j]:
                                    absorbed = True
                                    break
                                continue
                            # i is itself a dual term: i absorbs j when every
                            # term of i occurs in j (ties broken by index).
                            sub = all(self._alt_keys(t) & tsets[j]
                                      for t in inners[i])
                            if not sub:
                                continue
                            sup = all(self._alt_keys(t) & tsets[i]
                                      for t in inners[j])
                            if not sup or i < j:
                                absorbed = True
                                break
                    if not absorbed:
                        keep.append(a)
                args = keep
        if not args:
            res = C(w, ones if op == "AND" else 0)
        elif len(args) == 1:
            res = args[0]
        else:
            if "norm" in f or "alg" in f or "const" in f:
                args = sorted(args, key=fmt_ir)
            res = (op, w, tuple(args))
            if res != (op, w, tuple(args)):
                pass
        if res[0] == op and len(res[2]) > 1:
            # re-flatten in case simplification exposed nesting
            if any(a[0] == op for a in res[2]) and "norm" in f:
                return self._assoc(op, w, list(res[2]))
        if negate:
            return self.mk("NOT", w, [res])
        return res


def apply_simplifier(oc, flags):
    simp = Simplifier(oc.sigs, flags, oc.assigns)
    for n in list(oc.assigns):
        oc.assigns[n] = simp.run(oc.assigns[n])


# ---------------------------- passes --------------------------------------

def _slice_target(target, sig, hi, lo, sigs):
    """Bits [hi:lo] of wire `sig` where the whole wire equals `target`."""
    off = lo - sig.lsb
    width = hi - lo + 1
    if is_c(target):
        return C(width, target[2] >> off)
    name = target[2]
    if target[3] is None:
        tl = sigs[name].lsb
    else:
        tl = target[4]
    return norm_ref(R(width, name, tl + off + width - 1, tl + off), sigs)


def substitute(oc, mapping):
    """Replace references to wires in `mapping` (name -> R/C target)."""
    memo = {}

    def sub(e):
        r = memo.get(e)
        if r is not None:
            return r
        k = e[0]
        if k == "C":
            r = e
        elif k == "R":
            t = mapping.get(e[2])
            if t is None:
                r = e
            elif e[3] is None:
                r = t
            else:
                r = _slice_target(t, oc.sigs[e[2]], e[3], e[4], oc.sigs)
        else:
            r = (k, e[1], tuple(sub(a) for a in e[2]))
        memo[e] = r
        return r

    for n in list(oc.assigns):
        oc.assigns[n] = sub(oc.assigns[n])


def _resolve(mapping):
    """Resolve chains in a substitution mapping."""
    out = {}
    for n in mapping:
        t = mapping[n]
        seen = {n}
        while is_r(t) and t[2] in mapping and t[2] not in seen:
            seen.add(t[2])
            nxt = mapping[t[2]]
            if t[3] is None:
                t = nxt
            else:
                break
        out[n] = t
    return out


def pass_normalize(oc):
    apply_simplifier(oc, frozenset(("norm",)))


def pass_constfold(oc):
    apply_simplifier(oc, frozenset(("const",)))


def pass_algebra(oc):
    apply_simplifier(oc, frozenset(("alg",)))


def pass_cse(oc):
    # 1. alias / constant propagation of wires
    mapping = {}
    for n in sorted(oc.wires):
        e = oc.assigns[n]
        if (is_c(e) or is_r(e)) and not (is_r(e) and e[2] == n):
            mapping[n] = e
    # simple chain-safe approach: apply one alias at a time order-independently
    if mapping:
        for n in sorted(mapping):
            if n not in oc.assigns:
                continue
            t = oc.assigns[n]
            substitute(oc, {n: t})
            oc.remove_wire(n)
    # 2. output that is exactly a whole wire with identical range -> move
    for o in sorted(oc.out_names):
        e = oc.assigns.get(o)
        if e is None or not is_r(e) or e[3] is not None:
            continue
        wname = e[2]
        if wname not in oc.wires:
            continue
        ws, os_ = oc.sigs[wname], oc.sigs[o]
        if (ws.msb, ws.lsb) != (os_.msb, os_.lsb):
            continue
        wexpr = oc.assigns[wname]
        if wname in ir_refs(wexpr, set()):
            continue
        oc.assigns[o] = wexpr
        oc.remove_wire(wname)
        substitute(oc, {wname: R(os_.width, o)})
    # 3. merge identical non-trivial right-hand sides
    while True:
        groups = {}
        for n, e in oc.assigns.items():
            if e[0] in ("C", "R"):
                continue
            groups.setdefault(fmt_ir(e), []).append(n)
        merged = False
        for key in sorted(groups):
            names = groups[key]
            if len(names) < 2:
                continue
            outs = sorted(n for n in names if n in oc.out_names)
            wires = sorted(n for n in names if n not in oc.out_names)
            rep = outs[0] if outs else wires[0]
            rsig = oc.sigs[rep]
            for n in outs:
                if n != rep:
                    oc.assigns[n] = R(rsig.width, rep)
            mapping = {}
            for n in wires:
                if n != rep:
                    mapping[n] = R(rsig.width, rep)
            if mapping:
                substitute(oc, mapping)
                for n in mapping:
                    oc.remove_wire(n)
            merged = True
            break
        if not merged:
            break


def pass_dce(oc):
    deps = {n: ir_refs(e, set()) for n, e in oc.assigns.items()}
    live = set()
    stack = sorted(oc.out_names)
    while stack:
        n = stack.pop()
        if n in live:
            continue
        live.add(n)
        stack.extend(deps.get(n, ()))
    for n in sorted(oc.wires):
        if n not in live:
            oc.remove_wire(n)


def make_fanin_pass(limit):
    def pass_fanin(oc):
        if limit is None:
            return
        memo = {}

        def fix(e):
            if e[0] in ("C", "R"):
                return e
            r = memo.get(e)
            if r is not None:
                return r
            args = [fix(a) for a in e[2]]
            if e[0] in ASSOC_OPS:
                while len(args) > limit:
                    new = []
                    for i in range(0, len(args), limit):
                        grp = args[i:i + limit]
                        if len(grp) == 1:
                            new.append(grp[0])
                        else:
                            wn = oc.fresh("f", e[1])
                            oc.assigns[wn] = (e[0], e[1], tuple(grp))
                            new.append(R(e[1], wn))
                    args = sorted(new, key=fmt_ir)
            r = (e[0], e[1], tuple(args))
            memo[e] = r
            return r

        for n in list(oc.assigns):
            oc.assigns[n] = fix(oc.assigns[n])
    return pass_fanin


# ---------------------------- ordering / output ---------------------------

def opt_order(oc):
    import heapq
    names = set(oc.assigns)
    deps = {n: ir_refs(e, set()) & names for n, e in oc.assigns.items()}
    users = {n: [] for n in names}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    indeg = {n: len(ds) for n, ds in deps.items()}
    heap = [n for n, k in indeg.items() if k == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            indeg[u] -= 1
            if indeg[u] == 0:
                heapq.heappush(heap, u)
    return order


def rename_compact(oc):
    order = opt_order(oc)
    taken = {s.name for s in oc.inputs} | oc.out_names
    mapping = {}
    i = 0
    for n in order:
        if n not in oc.wires:
            continue
        while f"n{i}" in taken:
            i += 1
        mapping[n] = f"n{i}"
        i += 1
    if all(k == v for k, v in mapping.items()):
        return
    memo = {}

    def ren(e):
        r = memo.get(e)
        if r is not None:
            return r
        if e[0] == "C":
            r = e
        elif e[0] == "R":
            r = ("R", e[1], mapping.get(e[2], e[2]), e[3], e[4])
        else:
            r = (e[0], e[1], tuple(ren(a) for a in e[2]))
        memo[e] = r
        return r

    new_assigns = {}
    for n in order:
        new_assigns[mapping.get(n, n)] = ren(oc.assigns[n])
    new_wires = {}
    for n, s in oc.wires.items():
        nn = mapping[n]
        new_wires[nn] = Signal(nn, "wire", s.line, s.col, s.msb, s.lsb,
                               s.is_vector)
    for n in oc.wires:
        del oc.sigs[n]
    oc.sigs.update(new_wires)
    oc.wires = new_wires
    oc.assigns = new_assigns


def lower_for_bench(oc):
    """Rewrite into single-level gates over plain signal names."""
    simp = Simplifier(oc.sigs, ALL_FLAGS)
    memo = {}
    const_names = {}
    new_assigns = {}
    ins = sorted(s.name for s in oc.inputs)

    def expand_mux(e):
        if e[0] in ("C", "R"):
            return e
        args = tuple(expand_mux(a) for a in e[2])
        if e[0] == "MUX":
            s, a, b = args
            return simp.mk("OR", e[1], [
                simp.mk("AND", e[1], [s, a]),
                simp.mk("AND", e[1], [simp.mk("NOT", 1, [s]), b])])
        return simp.run((e[0], e[1], args))

    def gate_name(rhs):
        key = fmt_ir(rhs)
        n = memo.get(key)
        if n is None:
            n = oc.fresh("g", 1)
            new_assigns[n] = rhs
            memo[key] = n
        return n

    def const_name(v):
        if v in const_names:
            return const_names[v]
        if not ins:
            raise UnsupportedFeatureError(
                "BENCH format cannot express constants without inputs")
        x = R(1, ins[0])
        nx = R(1, gate_name(("NOT", 1, (x,))))
        rhs = ("AND", 1, tuple(sorted((x, nx), key=fmt_ir))) if v == 0 else \
            ("OR", 1, tuple(sorted((x, nx), key=fmt_ir)))
        const_names[v] = gate_name(rhs)
        return const_names[v]

    def leaf(e):
        if is_r(e):
            return e
        if is_c(e):
            return R(1, const_name(e[2]))
        return R(1, gate_name(gate(e)))

    def gate(e):
        return (e[0], 1, tuple(leaf(a) for a in e[2]))

    for n in list(oc.assigns):
        e = expand_mux(oc.assigns[n])
        if is_r(e):
            rhs = ("BUF", 1, (e,))
        elif is_c(e):
            rhs = ("BUF", 1, (R(1, const_name(e[2])),))
        else:
            rhs = gate(e)
        new_assigns[n] = rhs
    oc.assigns = new_assigns


def write_bench(oc):
    lines = [f"INPUT({n})" for n in sorted(s.name for s in oc.inputs)]
    lines += [f"OUTPUT({n})" for n in sorted(oc.out_names)]
    for n in opt_order(oc):
        e = oc.assigns[n]
        lines.append(f"{n} = {e[0]}(" + ",".join(fmt_ir(a) for a in e[2]) + ")")
    return "\n".join(lines) + "\n"


def write_opt(oc, fmt):
    if fmt == "bench":
        return write_bench(oc)
    order = opt_order(oc)
    assigns = [(n, fmt_ir(oc.assigns[n])) for n in order]
    return write_canonical(oc.inputs, oc.outputs, list(oc.wires.values()),
                           assigns, fmt)


def cmd_opt(args, ctx):
    args = list(args)
    verify = False
    if "--verify" in args:
        verify = True
        args = [a for a in args if a != "--verify"]
    path, opts = split_options(
        args, ("-o", "--out-format", "--pipeline", "--passes", "--max-iters",
               "--fanin-limit", "--rename", "--max-input-bits", "--trials",
               "--report"), "opt")
    out_path = opts.get("-o")
    if not out_path:
        raise CliUsageError("opt requires -o <out_file>")
    pipeline = opts.get("--pipeline", "default")
    if pipeline not in OPT_PIPELINES:
        raise CliUsageError(
            f"invalid --pipeline {pipeline!r}: expected default, clean, area "
            f"or depth")
    if "--passes" in opts:
        passes = [p.strip() for p in opts["--passes"].split(",") if p.strip()]
        if not passes:
            raise CliUsageError("--passes requires at least one pass name")
        for p in passes:
            if p not in OPT_PASSES:
                raise CliUsageError(
                    f"unknown pass {p!r}: expected one of "
                    + ", ".join(OPT_PASSES))
    else:
        passes = list(OPT_PIPELINES[pipeline])
    max_iters = _parse_nonneg(opts.get("--max-iters", "6"), "--max-iters")
    fl = opts.get("--fanin-limit", "none")
    if fl not in ("none", "2", "3", "4"):
        raise CliUsageError(
            f"invalid --fanin-limit {fl!r}: expected none, 2, 3 or 4")
    fanin_limit = None if fl == "none" else int(fl)
    if fanin_limit is not None and "fanin" not in passes:
        passes.append("fanin")
    rename = opts.get("--rename", "keep")
    if rename not in ("keep", "compact"):
        raise CliUsageError(f"invalid --rename {rename!r}: expected keep or compact")
    limit = trials = None
    if verify:
        if "--max-input-bits" not in opts:
            raise CliUsageError("--verify requires --max-input-bits N")
        limit = _parse_nonneg(opts["--max-input-bits"], "--max-input-bits")
        trials = _parse_nonneg(opts.get("--trials", "10000"), "--trials")
    out_fmt = opts.get("--out-format")
    if out_fmt is not None:
        if out_fmt not in ("circ", "json", "bench"):
            raise CliUsageError(
                f"invalid --out-format {out_fmt!r}: expected circ, json or bench")
    else:
        ext = os.path.splitext(out_path)[1]
        if ext not in EXT_FORMATS:
            raise UnknownOutputFormatError(
                f"cannot determine output format from extension of "
                f"'{out_path}' (use --out-format circ|json|bench)", out_path)
        out_fmt = EXT_FORMATS[ext]
    report_path = opts.get("--report")

    circ, _fmt = load_circuit(path, ctx.get("format", "auto"))
    oc = OptCircuit(circ)
    impl = {
        "normalize": pass_normalize, "constfold": pass_constfold,
        "algebra": pass_algebra, "cse": pass_cse, "dce": pass_dce,
        "fanin": make_fanin_pass(fanin_limit),
    }
    log = []
    for _ in range(max_iters):
        any_change = False
        for p in passes:
            before = oc.snapshot()
            impl[p](oc)
            changed = oc.snapshot() != before
            log.append({"name": p, "changed": changed})
            any_change = any_change or changed
        if not any_change:
            break
    # Final canonicalization guaranteeing the output postconditions.
    for _ in range(8):
        before = oc.snapshot()
        apply_simplifier(oc, ALL_FLAGS)
        pass_cse(oc)
        pass_dce(oc)
        if oc.snapshot() == before:
            break
    if fanin_limit is not None:
        impl["fanin"](oc)

    if out_fmt == "bench":
        sigs = list(oc.inputs) + list(oc.outputs) + list(oc.wires.values())
        if any(s.width != 1 for s in sigs):
            raise UnsupportedFeatureError(
                "BENCH format requires scalar-only circuits")
        lower_for_bench(oc)
    if rename == "compact":
        rename_compact(oc)
    content = write_opt(oc, out_fmt)
    try:
        with open(out_path, "w", newline="\n") as f:
            f.write(content)
    except OSError as e:
        raise CliUsageError(f"cannot write {out_path}: {e.strerror or e}")

    out_circ = PARSERS[out_fmt](content, out_path)
    if report_path:
        report = {
            "input_stats": compute_stats(circ),
            "output_stats": compute_stats(out_circ),
            "passes": log,
        }
        try:
            with open(report_path, "w", newline="\n") as f:
                f.write(json.dumps(report, indent=2) + "\n")
        except OSError as e:
            raise CliUsageError(f"cannot write {report_path}: {e.strerror or e}")

    if verify:
        res, _text = equiv_core(circ, out_circ, limit, trials,
                                ctx.get("seed", 0))
        if not res["equivalent"]:
            result = {"equivalent": False,
                      "counterexample": res["counterexample"],
                      "__exit__": EXIT_NONEQUIV}
            return result, "verification failed: " + _text

    result = {"out_path": out_path}
    if report_path:
        result["report_path"] = report_path
    return result, f"wrote {out_path}"


HANDLERS = {"check": cmd_check, "eval": cmd_eval, "stats": cmd_stats,
            "lint": cmd_lint, "dot": cmd_dot, "cone": cmd_cone,
            "truth-table": cmd_truth_table, "equiv": cmd_equiv,
            "opt": cmd_opt}


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def main(argv):
    json_mode = "--json" in argv
    want_help = "--help" in argv or "-h" in argv
    command = "__cli__"

    def fail(err):
        if json_mode:
            emit_json({"ok": False, "command": command,
                       "exit_code": err.exit_code, "error": err.to_dict()})
        else:
            loc = ""
            if err.file:
                loc = err.file
                if err.line is not None:
                    loc += f":{err.line}"
                    if err.col is not None:
                        loc += f":{err.col}"
                loc += ": "
            sys.stderr.write(f"{loc}{err.type_name}: {err.message}\n")
        return err.exit_code

    if want_help:
        sys.stdout.write(HELP)
        return EXIT_OK

    try:
        positional = []
        version = False
        pre_format = []
        pre_seed = []
        skip = False
        for idx, a in enumerate(argv):
            if skip:
                skip = False
                continue
            if a == "--json":
                continue
            if a == "--format":
                pre_format = argv[idx:idx + 2]
                skip = True
                continue
            if a.startswith("--format="):
                pre_format = [a]
                continue
            if a == "--seed":
                pre_seed = argv[idx:idx + 2]
                skip = True
                continue
            if a.startswith("--seed="):
                pre_seed = [a]
                continue
            if a == "--version":
                version = True
            elif a.startswith("-") and a != "-":
                raise CliUsageError(f"unknown flag: {a}")
            else:
                # command found: the rest belongs to the command
                positional.append(a)
                positional.extend(x for x in argv[idx + 1:] if x != "--json")
                if "--version" in argv[idx + 1:]:
                    version = True
                break

        if version and not positional:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK

        if not positional:
            raise CliUsageError("no command given (try --help)")
        name = positional[0]
        if name not in HANDLERS:
            raise CliUsageError(f"unknown command: {name}")
        command = name
        if version:
            raise CliUsageError("--version cannot be combined with a command")
        cmd_args, fmt = extract_format(
            pre_format + [a for a in positional[1:] if a != "--version"])
        cmd_args, seed = extract_seed(pre_seed + cmd_args)
        ctx = {"json": json_mode, "format": fmt}
        if seed is not None:
            ctx["seed"] = seed
        result, text = HANDLERS[name](cmd_args, ctx)
        code = result.pop("__exit__", EXIT_OK)
        if text == "" and not json_mode:
            return code
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            emit_json(out)
        else:
            sys.stdout.write(text + "\n")
        return code
    except CircoptError as e:
        return fail(e)
    except Exception as e:  # pragma: no cover - safety net
        err = CircoptError(f"internal error: {type(e).__name__}: {e}")
        return fail(err)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
