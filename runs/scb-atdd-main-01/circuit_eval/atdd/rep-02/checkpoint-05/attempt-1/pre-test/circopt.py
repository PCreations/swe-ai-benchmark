#!/usr/bin/env python3
"""circopt - combinational circuit checker/optimizer CLI."""

import json
import os
import sys

VERSION = "circopt 0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4
EXIT_NONEQUIV = 10

HELP_TEXT = """\
usage: python circopt.py [--help] [--version] [--json] <command> [args]

Global flags:
  --help       Show this help and exit
  --version    Print version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file.circ>   Parse and validate a .circ circuit file
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit (values: 0, 1, 0b.., 0x..,
                      N'b.., N'h.., N'd..)

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class CircError(Exception):
    exit_code = EXIT_INTERNAL
    type_name = "InternalError"

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


class CliUsageError(CircError):
    exit_code = EXIT_USAGE
    type_name = "CliUsageError"


class CircFileNotFoundError(CircError):
    exit_code = EXIT_USAGE
    type_name = "FileNotFoundError"


class CircParseError(CircError):
    exit_code = EXIT_PARSE
    type_name = "CircParseError"


class ValidationError(CircError):
    exit_code = EXIT_VALIDATION
    type_name = "ValidationError"


def _vclass(name):
    return type(name, (ValidationError,), {"type_name": name})


DeclarationAfterAssignmentError = _vclass("DeclarationAfterAssignmentError")
DuplicateNameError = _vclass("DuplicateNameError")
UndefinedNameError = _vclass("UndefinedNameError")
UnassignedSignalError = _vclass("UnassignedSignalError")
InputAssignmentError = _vclass("InputAssignmentError")
MultipleAssignmentError = _vclass("MultipleAssignmentError")
ArityError = _vclass("ArityError")
CycleError = _vclass("CycleError")
WidthMismatchError = _vclass("WidthMismatchError")
IndexOutOfBoundsError = _vclass("IndexOutOfBoundsError")
InputWidthMismatchError = _vclass("InputWidthMismatchError")


class RadixNotAllowedIn3ValError(CircError):
    exit_code = EXIT_USAGE
    type_name = "RadixNotAllowedIn3ValError"


class MissingInputError(CircError):
    exit_code = EXIT_USAGE
    type_name = "MissingInputError"


class UnknownInputError(CircError):
    exit_code = EXIT_USAGE
    type_name = "UnknownInputError"


class InputValueParseError(CircError):
    exit_code = EXIT_PARSE
    type_name = "InputValueParseError"


# --------------------------------------------------------------------------
# Circuit model
# --------------------------------------------------------------------------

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

KEYWORDS = ("input", "output", "wire")


class Expr:
    __slots__ = ("kind", "value", "args", "line", "col", "width", "hi", "lo")

    def __init__(self, kind, value, args=(), line=None, col=None,
                 width=None, hi=None, lo=None):
        self.kind = kind      # "id", "const", "call", "index", "concat"
        self.value = value    # name, int value, or operator name (upper)
        self.args = list(args)
        self.line = line
        self.col = col
        self.width = width    # result width (set by parser for consts)
        self.hi = hi          # for "index": declared bit positions
        self.lo = lo


class Assignment:
    __slots__ = ("lhs", "expr", "line", "col")

    def __init__(self, lhs, expr, line, col):
        self.lhs = lhs
        self.expr = expr
        self.line = line
        self.col = col


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.assignments = []   # list of Assignment
        self.assign_map = {}    # name -> Expr
        self.ranges = {}        # name -> (msb, lsb)

    def width(self, n):
        msb, lsb = self.ranges.get(n, (0, 0))
        return msb - lsb + 1

    def sig(self, n):
        msb, lsb = self.ranges.get(n, (0, 0))
        return {"name": n, "msb": msb, "lsb": lsb}

    def interface(self):
        sig = self.sig
        return (
            [sig(n) for n in sorted(self.inputs)],
            [sig(n) for n in sorted(self.outputs)],
        )


# --------------------------------------------------------------------------
# Lexer / parser
# --------------------------------------------------------------------------

class Token:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # "id", "num", "punct"
        self.text = text
        self.col = col    # 1-based

    @property
    def end_col(self):
        return self.col + len(self.text) - 1


PUNCT = set("()=,[]:{}")


def parse_literal(text):
    """Parse a literal; return (value, width). Raise ValueError on error."""
    t = text
    if "'" in t:
        size_s, _, rest = t.partition("'")
        size_s = size_s.replace("_", "")
        if not (size_s.isascii() and size_s.isdigit()):
            raise ValueError("invalid literal size in %r" % text)
        width = int(size_s)
        if width < 1:
            raise ValueError("literal width must be >= 1 in %r" % text)
        if not rest:
            raise ValueError("missing base in literal %r" % text)
        base_c = rest[0].lower()
        digits = rest[1:].replace("_", "")
        bases = {"b": (2, "01"), "h": (16, "0123456789abcdef"),
                 "d": (10, "0123456789")}
        if base_c not in bases:
            raise ValueError("invalid base %r in literal %r" % (rest[0], text))
        base, allowed = bases[base_c]
        if not digits:
            raise ValueError("literal %r has no digits" % text)
        if any(c.lower() not in allowed for c in digits):
            raise ValueError("invalid digit in literal %r" % text)
        value = int(digits, base)
        if value >= (1 << width):
            raise ValueError("literal %r value %d does not fit in %d bits"
                             % (text, value, width))
        return value, width
    low = t.lower()
    if low.startswith("0b") or low.startswith("0x"):
        digits = t[2:].replace("_", "")
        allowed = "01" if low[1] == "b" else "0123456789abcdef"
        if not digits:
            raise ValueError("literal %r has no digits after prefix" % text)
        if any(c.lower() not in allowed for c in digits):
            raise ValueError("invalid digit in literal %r" % text)
        if low[1] == "b":
            return int(digits, 2), len(digits)
        return int(digits, 16), 4 * len(digits)
    if t in ("0", "1"):
        return int(t), 1
    raise ValueError("invalid literal %r" % text)


def _is_id_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_id_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def tokenize_line(text, lineno, path):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break  # trailing comment
        if _is_id_start(c):
            j = i + 1
            while j < n and _is_id_char(text[j]):
                j += 1
            toks.append(Token("id", text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and _is_id_char(text[j]):
                j += 1
            if j < n and text[j] == "'":
                j += 1
                while j < n and _is_id_char(text[j]):
                    j += 1
            toks.append(Token("num", text[i:j], i + 1))
            i = j
            continue
        if c in PUNCT:
            toks.append(Token("punct", c, i + 1))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class LineParser:
    def __init__(self, toks, text, lineno, path):
        self.toks = toks
        self.pos = 0
        self.text = text
        self.lineno = lineno
        self.path = path

    def err(self, msg, tok=None):
        if tok is None:
            # end of line: point at the last character of the last token
            if self.toks:
                col = self.toks[-1].end_col
            else:
                col = max(1, len(self.text.rstrip()))
            msg = msg + " (unexpected end of line)"
        else:
            col = tok.col
        raise CircParseError(msg, self.path, self.lineno, col)

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is not None:
            self.pos += 1
        return t

    def is_punct(self, tok, ch):
        return tok is not None and tok.kind == "punct" and tok.text == ch

    def expect_punct(self, ch):
        t = self.next()
        if not self.is_punct(t, ch):
            self.err("expected '%s'" % ch, t)
        return t

    def at_end(self):
        return self.pos >= len(self.toks)

    def parse_int(self):
        t = self.next()
        if t is None:
            self.err("expected integer")
        if t.kind != "num" or not (t.text.isascii() and t.text.isdigit()):
            self.err("expected non-negative integer, got %r" % t.text, t)
        return int(t.text)

    def parse_range(self, allow_single):
        """Parse '[a]' or '[a:b]'; return (hi, lo)."""
        self.expect_punct("[")
        hi = self.parse_int()
        t = self.next()
        if self.is_punct(t, "]"):
            if not allow_single:
                self.err("vector declaration requires '[msb:lsb]'", t)
            return hi, hi
        if not self.is_punct(t, ":"):
            self.err("expected ':' or ']'", t)
        lo = self.parse_int()
        self.expect_punct("]")
        return hi, lo

    def parse_expr(self):
        t = self.next()
        if t is None:
            self.err("expected expression")
        if t.kind == "num":
            try:
                value, width = parse_literal(t.text)
            except ValueError as ex:
                self.err(str(ex), t)
            return Expr("const", value, line=self.lineno, col=t.col,
                        width=width)
        if self.is_punct(t, "{"):
            args = [self.parse_expr()]
            while True:
                s = self.next()
                if s is None:
                    self.err("expected ',' or '}'")
                if self.is_punct(s, ","):
                    args.append(self.parse_expr())
                    continue
                if self.is_punct(s, "}"):
                    break
                self.err("expected ',' or '}'", s)
            return Expr("concat", None, args, line=self.lineno, col=t.col)
        if t.kind == "id":
            nxt = self.peek()
            if self.is_punct(nxt, "("):
                op = t.text.upper()
                if op not in OPERATORS:
                    self.err("unknown operator %r" % t.text, t)
                self.next()
                args = [self.parse_expr()]
                while True:
                    s = self.next()
                    if s is None:
                        self.err("expected ',' or ')'")
                    if self.is_punct(s, ","):
                        args.append(self.parse_expr())
                        continue
                    if self.is_punct(s, ")"):
                        break
                    self.err("expected ',' or ')'", s)
                return Expr("call", op, args, line=self.lineno, col=t.col)
            if t.text == "X":
                self.err("literal X values are not allowed in .circ files", t)
            if self.is_punct(nxt, "["):
                hi, lo = self.parse_range(allow_single=True)
                return Expr("index", t.text, line=self.lineno, col=t.col,
                            hi=hi, lo=lo)
            return Expr("id", t.text, line=self.lineno, col=t.col)
        self.err("unexpected %r" % t.text, t)


def parse_circ(text, path):
    circ = Circuit()
    decl_after_assign = None
    for idx, raw in enumerate(text.split("\n")):
        lineno = idx + 1
        line = raw.rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize_line(line, lineno, path)
        if not toks:
            continue
        p = LineParser(toks, line, lineno, path)
        first = toks[0]
        if first.kind == "id" and first.text.lower() in KEYWORDS:
            kw = first.text.lower()
            p.next()
            if p.at_end():
                p.err("expected at least one name after '%s'" % kw)
            names = []
            while not p.at_end():
                t = p.next()
                if t.kind != "id":
                    p.err("expected identifier, got %r" % t.text, t)
                if t.text == "X":
                    p.err("'X' is reserved as a literal value", t)
                rng = (0, 0)
                if p.is_punct(p.peek(), "["):
                    br = p.peek()
                    msb, lsb = p.parse_range(allow_single=False)
                    if msb < lsb:
                        p.err("vector range [%d:%d] must have msb >= lsb"
                              % (msb, lsb), br)
                    rng = (msb, lsb)
                names.append(t.text)
                if t.text not in circ.ranges:
                    circ.ranges[t.text] = rng
            if circ.assignments and decl_after_assign is None:
                decl_after_assign = DeclarationAfterAssignmentError(
                    "'%s' declaration on line %d appears after an assignment"
                    % (kw, lineno), path, lineno, first.col)
            {"input": circ.inputs, "output": circ.outputs,
             "wire": circ.wires}[kw].extend(names)
            continue
        # assignment
        lhs = p.next()
        if lhs.kind != "id":
            p.err("expected identifier at start of assignment", lhs)
        if p.is_punct(p.peek(), "["):
            p.err("bit indexing '[...]' is not supported", p.peek())
        p.expect_punct("=")
        expr = p.parse_expr()
        if not p.at_end():
            p.err("unexpected %r after expression" % p.peek().text, p.peek())
        circ.assignments.append(Assignment(lhs.text, expr, lineno, lhs.col))
    if decl_after_assign is not None:
        raise decl_after_assign
    return circ


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _iter_exprs(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        yield e
        if e.kind in ("call", "concat"):
            stack.extend(reversed(e.args))


def validate(circ, path):
    seen = {}
    for kind, names in (("input", circ.inputs), ("output", circ.outputs),
                        ("wire", circ.wires)):
        for n in names:
            if n in seen:
                raise DuplicateNameError(
                    "name '%s' declared more than once (as %s and %s)"
                    % (n, seen[n], kind), path)
            seen[n] = kind

    inputs = set(circ.inputs)
    assignable = set(circ.outputs) | set(circ.wires)

    assign_map = {}
    for a in circ.assignments:
        if a.lhs in inputs:
            raise InputAssignmentError(
                "cannot assign to input '%s'" % a.lhs, path, a.line, a.col)
        if a.lhs not in assignable:
            raise UndefinedNameError(
                "assignment to undeclared signal '%s'" % a.lhs, path, a.line, a.col)
        if a.lhs in assign_map:
            raise MultipleAssignmentError(
                "signal '%s' assigned more than once" % a.lhs, path, a.line, a.col)
        assign_map[a.lhs] = a.expr

    for a in circ.assignments:
        for e in _iter_exprs(a.expr):
            if e.kind in ("id", "index") and e.value not in seen:
                raise UndefinedNameError(
                    "undefined signal '%s'" % e.value, path, e.line, e.col)
            if e.kind == "call":
                lo, hi = OPERATORS[e.value]
                n = len(e.args)
                if n < lo or (hi is not None and n > hi):
                    want = ("exactly %d" % lo) if hi == lo else ("at least %d" % lo)
                    raise ArityError(
                        "%s expects %s argument(s), got %d" % (e.value, want, n),
                        path, e.line, e.col)

    for n in circ.outputs + circ.wires:
        if n not in assign_map:
            raise UnassignedSignalError("signal '%s' is never assigned" % n, path)

    for a in circ.assignments:
        w = _check_widths(circ, a.expr, path)
        lw = circ.width(a.lhs)
        if w != lw:
            raise WidthMismatchError(
                "assignment to '%s' (width %d) from expression of width %d"
                % (a.lhs, lw, w), path, a.line, a.col)

    circ.assign_map = assign_map
    _check_cycles(circ, path)
    return circ


def _check_widths(circ, expr, path):
    """Compute and store widths bottom-up; raise on width/bounds errors."""
    stack = [(expr, False)]
    while stack:
        e, done = stack.pop()
        if e.kind == "const":
            continue
        if e.kind == "id":
            e.width = circ.width(e.value)
            continue
        if e.kind == "index":
            msb, lsb = circ.ranges.get(e.value, (0, 0))
            sel = ("[%d]" % e.hi) if e.hi == e.lo else ("[%d:%d]" % (e.hi, e.lo))
            if e.hi < e.lo:
                raise IndexOutOfBoundsError(
                    "slice %s%s has hi < lo" % (e.value, sel),
                    path, e.line, e.col)
            if e.hi > msb or e.lo < lsb:
                raise IndexOutOfBoundsError(
                    "%s%s is out of bounds for signal declared [%d:%d] "
                    "(width %d)" % (e.value, sel, msb, lsb, msb - lsb + 1),
                    path, e.line, e.col)
            e.width = e.hi - e.lo + 1
            continue
        if not done:
            stack.append((e, True))
            for a in e.args:
                stack.append((a, False))
            continue
        ws = [a.width for a in e.args]
        if e.kind == "concat":
            e.width = sum(ws)
            continue
        op = e.value
        loc = (path, e.line, e.col)
        if op in ("MUX", "ITE"):
            if ws[0] != 1:
                raise WidthMismatchError(
                    "%s selector must have width 1, got width %d" % (op, ws[0]),
                    *loc)
            if ws[1] != ws[2]:
                raise WidthMismatchError(
                    "%s data operands must have equal widths, got %d and %d"
                    % (op, ws[1], ws[2]), *loc)
            e.width = ws[1]
        elif op.startswith("REDUCE_"):
            e.width = 1
        elif op == "EQ":
            if ws[0] != ws[1]:
                raise WidthMismatchError(
                    "EQ operands must have equal widths, got %d and %d"
                    % (ws[0], ws[1]), *loc)
            e.width = 1
        else:
            for w in ws[1:]:
                if w != ws[0]:
                    raise WidthMismatchError(
                        "%s operands must have equal widths, got %d and %d"
                        % (op, ws[0], w), *loc)
            e.width = ws[0]
    return expr.width


def _deps(expr):
    return [e.value for e in _iter_exprs(expr) if e.kind in ("id", "index")]


def _check_cycles(circ, path):
    amap = circ.assign_map
    deps = {n: [d for d in _deps(e) if d in amap] for n, e in amap.items()}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in amap}
    for a in circ.assignments:
        root = a.lhs
        if color[root] != WHITE:
            continue
        color[root] = GRAY
        stack = [(root, iter(deps[root]))]
        onpath = [root]
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if color[d] == WHITE:
                    color[d] = GRAY
                    stack.append((d, iter(deps[d])))
                    onpath.append(d)
                    advanced = True
                    break
                if color[d] == GRAY:
                    cyc = onpath[onpath.index(d):] + [d]
                    raise CycleError("combinational cycle detected: "
                                     + " -> ".join(cyc), path)
            if not advanced:
                color[node] = BLACK
                stack.pop()
                onpath.pop()


def load_circ(path):
    if not os.path.isfile(path):
        raise CircFileNotFoundError("file not found: %s" % path, path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise CircFileNotFoundError("file not found: %s" % path, path)
    except UnicodeDecodeError as e:
        raise CircParseError("file is not valid UTF-8: %s" % e, path, 1, 1)
    return validate(parse_circ(text, path), path)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_check(args, flags):
    if len(args) < 1:
        raise CliUsageError("check: missing required argument <file.circ>")
    if len(args) > 1:
        raise CliUsageError("check: unexpected extra arguments: %s"
                            % " ".join(args[1:]))
    path = args[0]
    circ = load_circ(path)
    ins, outs = circ.interface()
    result = {"format": "circ", "inputs": ins, "outputs": outs}
    text = "OK: %s\ninputs: %s\noutputs: %s" % (
        path,
        " ".join(s["name"] for s in ins),
        " ".join(s["name"] for s in outs),
    )
    return result, text


# --------------------------------------------------------------------------
# Evaluation (2-valued)
# --------------------------------------------------------------------------

def _apply_op(op, vals, args, width):
    mask = (1 << width) - 1
    if op == "NOT":
        return ~vals[0] & mask
    if op == "BUF":
        return vals[0]
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "EQ":
        return 1 if vals[0] == vals[1] else 0
    if op == "REDUCE_AND":
        return 1 if vals[0] == (1 << args[0].width) - 1 else 0
    if op == "REDUCE_OR":
        return 1 if vals[0] else 0
    if op == "REDUCE_XOR":
        return bin(vals[0]).count("1") & 1
    if op in ("AND", "NAND"):
        r = mask
        for v in vals:
            r &= v
    elif op in ("OR", "NOR"):
        r = 0
        for v in vals:
            r |= v
    elif op in ("XOR", "XNOR"):
        r = 0
        for v in vals:
            r ^= v
    else:
        raise CircError("unknown operator %s" % op)
    if op in ("NAND", "NOR", "XNOR"):
        r = ~r & mask
    return r


def _parse_literal3(text):
    """Parse a 3-valued runtime literal; return (value, xmask, width)."""
    t = text
    low = t.lower()
    if low == "x":
        return 0, 1, 1
    digits = None
    width = None
    if low.startswith("0b"):
        digits = t[2:].replace("_", "")
    elif "'" in t:
        size_s, _, rest = t.partition("'")
        size_s = size_s.replace("_", "")
        if (size_s.isascii() and size_s.isdigit() and rest
                and rest[0].lower() == "b"):
            width = int(size_s)
            digits = rest[1:].replace("_", "")
    if digits is None or not any(c in "xX" for c in digits):
        value, w = parse_literal(t)
        return value, 0, w
    if any(c not in "01xX" for c in digits):
        raise ValueError("invalid digit in literal %r" % text)
    if width is None:
        width = len(digits)
    elif width < 1:
        raise ValueError("literal width must be >= 1 in %r" % text)
    elif len(digits) > width:
        extra = digits[:len(digits) - width]
        if any(c != "0" for c in extra):
            raise ValueError("literal %r does not fit in %d bits"
                             % (text, width))
        digits = digits[len(digits) - width:]
    value = 0
    xmask = 0
    for c in digits:
        value <<= 1
        xmask <<= 1
        if c in "xX":
            xmask |= 1
        elif c == "1":
            value |= 1
    return value, xmask, width


def _apply_op3(op, vals, args, width):
    """3-valued op on (value, xmask) pairs; value bits are 0 where X."""
    mask = (1 << width) - 1

    def ones(v):
        return v[0] & ~v[1]

    def zeros(v, m):
        return ~v[0] & ~v[1] & m

    if op == "NOT":
        v, x = vals[0]
        return (~v & ~x & mask, x)
    if op == "BUF":
        return vals[0]
    if op in ("MUX", "ITE"):
        (sv, sx), a, b = vals
        if not sx:
            return a if sv else b
        x = (a[1] | b[1] | (a[0] ^ b[0])) & mask
        return (a[0] & ~x, x)
    if op == "EQ":
        (av, ax), (bv, bx) = vals
        if (av ^ bv) & ~ax & ~bx:
            return (0, 0)
        if ax | bx:
            return (0, 1)
        return (1, 0)
    if op.startswith("REDUCE_"):
        aw = args[0].width
        am = (1 << aw) - 1
        v, x = vals[0]
        if op == "REDUCE_AND":
            if zeros(vals[0], am):
                return (0, 0)
            return (0, 1) if x else (1, 0)
        if op == "REDUCE_OR":
            if ones(vals[0]):
                return (1, 0)
            return (0, 1) if x else (0, 0)
        if x:
            return (0, 1)
        return (bin(v).count("1") & 1, 0)
    if op in ("AND", "NAND"):
        o, z = mask, 0
        for v in vals:
            o &= ones(v)
            z |= zeros(v, mask)
        r = (o, mask & ~o & ~z)
    elif op in ("OR", "NOR"):
        o, z = 0, mask
        for v in vals:
            o |= ones(v)
            z &= zeros(v, mask)
        r = (o, mask & ~o & ~z)
    elif op in ("XOR", "XNOR"):
        v_, x_ = 0, 0
        for v in vals:
            v_ ^= v[0]
            x_ |= v[1]
        r = (v_ & ~x_, x_)
    else:
        raise CircError("unknown operator %s" % op)
    if op in ("NAND", "NOR", "XNOR"):
        r = (~r[0] & ~r[1] & mask, r[1])
    return r


def _eval_expr3(circ, expr, env):
    stack = [(expr, False)]
    results = []
    while stack:
        e, done = stack.pop()
        if e.kind == "const":
            results.append((e.value, 0))
        elif e.kind == "id":
            results.append(env[e.value])
        elif e.kind == "index":
            lsb = circ.ranges.get(e.value, (0, 0))[1]
            m = (1 << e.width) - 1
            v, x = env[e.value]
            sh = e.lo - lsb
            results.append(((v >> sh) & m, (x >> sh) & m))
        elif not done:
            stack.append((e, True))
            for a in reversed(e.args):
                stack.append((a, False))
        else:
            n = len(e.args)
            vals = results[-n:]
            del results[-n:]
            if e.kind == "concat":
                rv, rx = 0, 0
                for a, (v, x) in zip(e.args, vals):
                    rv = (rv << a.width) | v
                    rx = (rx << a.width) | x
                results.append((rv, rx))
            else:
                results.append(_apply_op3(e.value, vals, e.args, e.width))
    return results[0]


def format_value3(val, width):
    v, x = val
    digits = []
    for i in range(width - 1, -1, -1):
        if (x >> i) & 1:
            digits.append("X")
        else:
            digits.append(str((v >> i) & 1))
    s = "".join(digits)
    return s if width == 1 else "0b" + s


def _eval_expr(circ, expr, env):
    # iterative post-order evaluation
    stack = [(expr, False)]
    results = []
    while stack:
        e, done = stack.pop()
        if e.kind == "const":
            results.append(e.value)
        elif e.kind == "id":
            results.append(env[e.value])
        elif e.kind == "index":
            lsb = circ.ranges.get(e.value, (0, 0))[1]
            v = env[e.value] >> (e.lo - lsb)
            results.append(v & ((1 << e.width) - 1))
        elif not done:
            stack.append((e, True))
            for a in reversed(e.args):
                stack.append((a, False))
        else:
            n = len(e.args)
            vals = results[-n:]
            del results[-n:]
            if e.kind == "concat":
                r = 0
                for a, v in zip(e.args, vals):
                    r = (r << a.width) | v
                results.append(r)
            else:
                results.append(_apply_op(e.value, vals, e.args, e.width))
    return results[0]


def evaluate(circ, input_values, mode="2val"):
    ev = _eval_expr3 if mode == "3val" else _eval_expr
    env = dict(input_values)
    amap = circ.assign_map
    for root in sorted(amap):
        if root in env:
            continue
        stack = [root]
        while stack:
            node = stack[-1]
            if node in env:
                stack.pop()
                continue
            pending = [d for d in _deps(amap[node])
                       if d not in env and d in amap]
            if pending:
                stack.extend(pending)
                continue
            env[node] = ev(circ, amap[node], env)
            stack.pop()
    return env


def _parse_value(text, what, width=None, mode="2val"):
    try:
        if mode == "3val":
            v, x, w = _parse_literal3(text)
            value = (v, x)
        else:
            value, w = parse_literal(text)
    except ValueError as ex:
        raise InputValueParseError("invalid value for %s: %s" % (what, ex))
    if width is not None and w != width:
        raise InputWidthMismatchError(
            "value %r for %s has width %d, but declared width is %d"
            % (text, what, w, width))
    return value


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x%0*x" % ((width + 3) // 4, value)
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0%db" % width)


def _parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(
        "invalid value %r for %s (expected 0 or 1)" % (text, what))


def cmd_eval(args, flags):
    if len(args) < 1:
        raise CliUsageError("eval: missing required argument <file.circ>")
    if len(args) > 1:
        raise CliUsageError("eval: unexpected extra arguments: %s"
                            % " ".join(args[1:]))
    path = args[0]

    mode = "2val"
    if "--mode" in flags:
        mode = flags["--mode"][-1].strip()
        if mode not in ("2val", "3val"):
            raise CliUsageError("--mode must be one of 2val, 3val; got %r"
                                % mode)
    radix = "bin"
    if "--radix" in flags:
        radix = flags["--radix"][-1].strip()
        if radix not in ("bin", "hex", "dec"):
            raise CliUsageError("--radix must be one of bin, hex, dec; got %r"
                                % radix)
    if mode == "3val" and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix)

    circ = load_circ(path)

    given = {}
    for item in flags.get("--set", []):
        if "=" not in item:
            raise CliUsageError("--set expects name=value, got %r" % item)
        name, val = item.split("=", 1)
        name = name.strip()
        if not name:
            raise CliUsageError("--set expects name=value, got %r" % item)
        given[name] = val.strip()

    default = None
    if "--default" in flags:
        default = _parse_bit(flags["--default"][-1].strip(), "--default")

    inputs = set(circ.inputs)
    for n in list(given):
        what = "input '%s'" % n
        if n in inputs:
            given[n] = _parse_value(given[n], what, circ.width(n), mode)
        else:
            given[n] = _parse_value(given[n], what, None, mode)
    unknown = sorted(n for n in given if n not in inputs)
    if unknown and "--allow-extra" not in flags:
        raise UnknownInputError("unknown input(s): %s" % ", ".join(unknown))

    values = {}
    missing = []
    for n in circ.inputs:
        if n in given:
            values[n] = given[n]
        elif default is not None:
            dv = ((1 << circ.width(n)) - 1) if default else 0
            values[n] = (dv, 0) if mode == "3val" else dv
        else:
            missing.append(n)
    if missing:
        raise MissingInputError("missing value for input(s): %s"
                                % ", ".join(sorted(missing)))

    env = evaluate(circ, values, mode)
    outs = []
    for n in sorted(circ.outputs):
        o = circ.sig(n)
        if mode == "3val":
            o["value"] = format_value3(env[n], circ.width(n))
        else:
            o["value"] = format_value(env[n], circ.width(n), radix)
        outs.append(o)
    result = {"mode": mode, "radix": radix, "outputs": outs}
    text = "\n".join("%s=%s" % (o["name"], o["value"]) for o in outs)
    return result, text


COMMANDS = {
    "check": cmd_check,
    "eval": cmd_eval,
}

# command -> {flag: takes_value}
COMMAND_FLAGS = {
    "check": {},
    "eval": {"--set": True, "--default": True, "--allow-extra": False,
             "--radix": True, "--mode": True},
}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def emit_error(err, command, json_mode):
    if json_mode:
        emit_json({
            "ok": False,
            "command": command,
            "exit_code": err.exit_code,
            "error": {
                "type": err.type_name,
                "message": err.message,
                "file": err.file,
                "line": err.line,
                "col": err.col,
            },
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
        sys.stderr.write("%s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def main(argv):
    json_mode = "--json" in argv
    if any(a in ("--help", "-h") for a in argv):
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK

    command = "__cli__"
    try:
        flags = {}
        positional = []
        after_dd = False
        i = 0
        while i < len(argv):
            a = argv[i]
            i += 1
            if after_dd:
                positional.append(a)
            elif a == "--":
                after_dd = True
            elif a.startswith("-") and a != "-":
                if a in ("--json", "--version"):
                    flags.setdefault(a, []).append(None)
                    continue
                cmd = positional[0] if positional else None
                cflags = COMMAND_FLAGS.get(cmd, {})
                if cmd in COMMANDS:
                    command = cmd
                fname, eq, inline = a.partition("=")
                if fname not in cflags:
                    raise CliUsageError("unknown flag: %s" % a)
                if cflags[fname]:
                    if eq:
                        val = inline
                    else:
                        if i >= len(argv):
                            raise CliUsageError("flag %s requires a value"
                                                % fname)
                        val = argv[i]
                        i += 1
                    flags.setdefault(fname, []).append(val)
                else:
                    if eq:
                        raise CliUsageError("flag %s takes no value" % fname)
                    flags.setdefault(fname, []).append(None)
            else:
                positional.append(a)

        if "--version" in flags:
            if json_mode:
                emit_json({"ok": True, "command": "__version__",
                           "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK

        if not positional:
            raise CliUsageError("no command given (see --help)")
        name = positional[0]
        if name not in COMMANDS:
            raise CliUsageError("unknown command: %s" % name)
        command = name
        result, text = COMMANDS[name](positional[1:], flags)
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            emit_json(out)
        elif text:
            sys.stdout.write(text + "\n")
        return EXIT_OK
    except CircError as e:
        return emit_error(e, command, json_mode)
    except RecursionError:
        return emit_error(CircError("expression nesting too deep"), command, json_mode)
    except Exception as e:  # internal failure
        return emit_error(CircError("internal error: %s: %s" % (type(e).__name__, e)),
                          command, json_mode)


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    sys.exit(main(sys.argv[1:]))
