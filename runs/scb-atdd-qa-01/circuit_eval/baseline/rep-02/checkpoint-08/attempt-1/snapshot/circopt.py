#!/usr/bin/env python3
"""circopt - combinational circuit tool (check / analysis)."""
import heapq
import json
import os
import random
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

class CircoptError(Exception):
    type_name = "InternalError"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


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


# ---------------------------------------------------------------------------
# Circuit model
# ---------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")

# op name -> (min arity, max arity or None)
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

# internal pseudo-operators (not callable from source)
INTERNAL_OPS = {
    "CONCAT": (1, None),
    "SLICE": (1, 1),
}


class Expr(object):
    pass


class Ident(Expr):
    def __init__(self, name, line, col):
        self.name, self.line, self.col = name, line, col


class Const(Expr):
    def __init__(self, value, line, col, width=1):
        self.value, self.line, self.col = value, line, col
        self.width = width


class Call(Expr):
    def __init__(self, op, args, line, col):
        self.op, self.args, self.line, self.col = op, args, line, col


class Slice(Call):
    """base[hi:lo] (or base[i] with hi == lo)."""
    def __init__(self, base, hi, lo, line, col, is_index=False):
        Call.__init__(self, "SLICE", [base], line, col)
        self.hi, self.lo, self.is_index = hi, lo, is_index


class Assignment(object):
    def __init__(self, lhs, expr, line, col):
        self.lhs, self.expr, self.line, self.col = lhs, expr, line, col


class Circuit(object):
    def __init__(self):
        self.inputs = []   # names in declaration order
        self.outputs = []
        self.wires = []
        self.assignments = []  # list of Assignment, file order
        self.kind = {}  # name -> 'input' | 'output' | 'wire'
        self.ranges = {}  # name -> (msb, lsb)

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1

    def assign_map(self):
        return {a.lhs: a for a in self.assignments}


def expr_names(expr, out=None):
    if out is None:
        out = []
    if isinstance(expr, Ident):
        out.append(expr)
    elif isinstance(expr, Call):
        for a in expr.args:
            expr_names(a, out)
    return out


# ---------------------------------------------------------------------------
# Lexer / parser for scalar .circ
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return c.isalpha() or c == "_"


def _is_ident_char(c):
    return c.isalnum() or c == "_"


class LiteralError(Exception):
    pass


_DIGITS = {"b": (2, "01"), "h": (16, "0123456789abcdef"), "d": (10, "0123456789")}


def parse_literal(text):
    """Parse a literal; return (value, width). Raises LiteralError."""
    t = text.strip()
    if not t:
        raise LiteralError("empty literal")
    low = t.lower()
    if "'" in low:
        size_s, _, rest = low.partition("'")
        size_s = size_s.replace("_", "")
        if not size_s.isdigit():
            raise LiteralError("invalid size in literal %r" % text)
        width = int(size_s)
        if width < 1:
            raise LiteralError("literal width must be >= 1 in %r" % text)
        if not rest or rest[0] not in _DIGITS:
            raise LiteralError("invalid base in literal %r (expected b, h or d)" % text)
        base, allowed = _DIGITS[rest[0]]
        digits = rest[1:].replace("_", "")
        if not digits:
            raise LiteralError("literal %r has no digits" % text)
        if "x" in digits or "z" in digits:
            raise LiteralError("X/Z values are not allowed in literal %r" % text)
        if any(ch not in allowed for ch in digits):
            raise LiteralError("invalid digit in literal %r" % text)
        value = int(digits, base)
        if value >= (1 << width):
            raise LiteralError("value %d of literal %r does not fit in %d bits"
                               % (value, text, width))
        return value, width
    if low.startswith("0b") or low.startswith("0x"):
        base, allowed = (2, "01") if low[1] == "b" else (16, "0123456789abcdef")
        digits = low[2:].replace("_", "")
        if not digits:
            raise LiteralError("literal %r has no digits after prefix" % text)
        if "x" in digits or "z" in digits:
            raise LiteralError("X/Z values are not allowed in literal %r" % text)
        if any(ch not in allowed for ch in digits):
            raise LiteralError("invalid digit in literal %r" % text)
        per = 1 if base == 2 else 4
        return int(digits, base), per * len(digits)
    if low in ("0", "1"):
        return int(low), 1
    if low == "x":
        raise LiteralError("X values are not allowed")
    raise LiteralError("invalid literal %r" % text)


class Token(object):
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind, self.text, self.col = kind, text, col

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.text, self.col)


def tokenize_line(text, lineno, path):
    """Return list of tokens. Columns are 1-based."""
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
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
            toks.append(Token("number", text[i:j], i + 1))
            i = j
            continue
        if c in "(),=[]:{}":
            toks.append(Token(c, c, i + 1))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class LineParser(object):
    def __init__(self, toks, text, lineno, path):
        self.toks = toks
        self.pos = 0
        self.lineno = lineno
        self.path = path
        stripped = text.rstrip()
        self.eol_col = max(1, len(stripped))

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        raise CircParseError(msg, self.path, self.lineno, col)

    def next(self, what):
        t = self.peek()
        if t is None:
            self.error("unexpected end of line, expected %s" % what)
        self.pos += 1
        return t

    def expect(self, kind, what):
        t = self.next(what)
        if t.kind != kind:
            self.error("expected %s, got %r" % (what, t.text), t)
        return t

    def parse_int(self, what):
        t = self.next(what)
        if t.kind != "number" or not t.text.isdigit():
            self.error("expected %s, got %r" % (what, t.text), t)
        return int(t.text), t

    def parse_range(self):
        """After '[' consumed: parse 'i]' or 'hi:lo]'. Returns (hi, lo, is_index)."""
        hi, _ = self.parse_int("integer index")
        t = self.next("':' or ']'")
        if t.kind == "]":
            return hi, hi, True
        if t.kind != ":":
            self.error("expected ':' or ']', got %r" % t.text, t)
        lo, _ = self.parse_int("integer index")
        self.expect("]", "']'")
        return hi, lo, False

    def parse_expr(self):
        t = self.next("expression")
        if t.kind == "number":
            try:
                value, width = parse_literal(t.text)
            except LiteralError as e:
                self.error(str(e), t)
            return Const(value, self.lineno, t.col, width)
        if t.kind == "{":
            args = []
            while True:
                args.append(self.parse_expr())
                sep = self.next("',' or '}'")
                if sep.kind == "}":
                    break
                if sep.kind != ",":
                    self.error("expected ',' or '}', got %r" % sep.text, sep)
            return Call("CONCAT", args, self.lineno, t.col)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "[":
                if t.text == "X":
                    self.error("literal X values are not allowed in .circ files", t)
                self.pos += 1
                hi, lo, is_index = self.parse_range()
                return Slice(Ident(t.text, self.lineno, t.col), hi, lo,
                             self.lineno, t.col, is_index)
            nxt = self.peek()
            if nxt is not None and nxt.kind == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.error("unknown operator %r" % t.text, t)
                self.pos += 1
                args = []
                nt = self.peek()
                if nt is not None and nt.kind == ")":
                    self.pos += 1
                else:
                    while True:
                        args.append(self.parse_expr())
                        sep = self.next("',' or ')'")
                        if sep.kind == ")":
                            break
                        if sep.kind != ",":
                            self.error("expected ',' or ')', got %r" % sep.text, sep)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                self.error("literal X values are not allowed in .circ files", t)
            if t.text.upper() in OPERATORS:
                pass  # treated as identifier name
            return Ident(t.text, self.lineno, t.col)
        self.error("expected expression, got %r" % t.text, t)

    def at_end(self):
        t = self.peek()
        if t is not None:
            self.error("unexpected token %r" % t.text, t)


def parse_circ(text, path):
    circ = Circuit()
    seen_assignment = False
    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        toks = tokenize_line(raw, lineno, path)
        if not toks:
            continue
        first = toks[0]
        is_decl = (first.kind == "ident" and first.text.lower() in KEYWORDS
                   and not (len(toks) > 1 and toks[1].kind == "="))
        p = LineParser(toks, raw, lineno, path)
        if is_decl:
            kw = first.text.lower()
            if len(toks) < 2:
                p.error("declaration '%s' requires at least one name" % kw)
            names = []
            p.pos = 1
            while p.peek() is not None:
                t = p.next("identifier")
                if t.kind != "ident":
                    p.error("expected identifier in declaration, got %r" % t.text, t)
                if t.text.lower() in KEYWORDS:
                    p.error("keyword %r cannot be used as a name" % t.text, t)
                rng = (0, 0)
                nt = p.peek()
                if nt is not None and nt.kind == "[":
                    p.pos += 1
                    msb, _ = p.parse_int("msb")
                    p.expect(":", "':'")
                    lsb, lt = p.parse_int("lsb")
                    p.expect("]", "']'")
                    if msb < lsb:
                        p.error("invalid range [%d:%d] for %r: msb must be >= lsb"
                                % (msb, lsb, t.text), lt)
                    rng = (msb, lsb)
                names.append((t, rng))
            if seen_assignment:
                raise DeclarationAfterAssignmentError(
                    "declaration '%s' appears after an assignment" % kw,
                    path, lineno, first.col)
            for t, rng in names:
                if t.text in circ.kind:
                    raise DuplicateNameError(
                        "duplicate name %r (already declared as %s)"
                        % (t.text, circ.kind[t.text]), path, lineno, t.col)
                circ.kind[t.text] = kw
                circ.ranges[t.text] = rng
                {"input": circ.inputs, "output": circ.outputs,
                 "wire": circ.wires}[kw].append(t.text)
            continue
        # assignment
        lhs = p.next("identifier")
        if lhs.kind != "ident":
            p.error("expected identifier at start of assignment, got %r" % lhs.text, lhs)
        p.expect("=", "'='")
        expr = p.parse_expr()
        p.at_end()
        seen_assignment = True
        circ.assignments.append(Assignment(lhs.text, expr, lineno, lhs.col))
    return circ


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _check_arity(expr, path):
    if isinstance(expr, Call):
        lo, hi = OPERATORS.get(expr.op) or INTERNAL_OPS[expr.op]
        n = len(expr.args)
        if n < lo or (hi is not None and n > hi):
            if hi == lo:
                req = "exactly %d" % lo
            else:
                req = "at least %d" % lo
            raise ArityError("%s expects %s argument(s), got %d" % (expr.op, req, n),
                             path, expr.line, expr.col)
        for a in expr.args:
            _check_arity(a, path)


BITWISE_OPS = ("AND", "OR", "XOR", "NAND", "NOR", "XNOR")


def _expr_width(expr, circ, path):
    """Compute (and cache on node as .width) the width of expr; check rules."""
    if isinstance(expr, Const):
        return expr.width
    if isinstance(expr, Ident):
        expr.width = circ.width(expr.name)
        return expr.width
    if isinstance(expr, Slice):
        base = expr.args[0]
        msb, lsb = circ.ranges[base.name]
        _expr_width(base, circ, path)
        if expr.is_index:
            if not (lsb <= expr.hi <= msb):
                raise IndexOutOfBoundsError(
                    "index %d out of bounds for %r [%d:%d] (width %d)"
                    % (expr.hi, base.name, msb, lsb, msb - lsb + 1),
                    path, expr.line, expr.col)
        else:
            if expr.hi < expr.lo or not (lsb <= expr.lo and expr.hi <= msb):
                raise IndexOutOfBoundsError(
                    "slice [%d:%d] out of bounds for %r [%d:%d] (width %d)"
                    % (expr.hi, expr.lo, base.name, msb, lsb, msb - lsb + 1),
                    path, expr.line, expr.col)
        expr.width = expr.hi - expr.lo + 1
        return expr.width
    ws = [_expr_width(a, circ, path) for a in expr.args]
    op = expr.op
    if op == "CONCAT":
        w = sum(ws)
    elif op in ("NOT", "BUF"):
        w = ws[0]
    elif op in BITWISE_OPS:
        for x in ws[1:]:
            if x != ws[0]:
                raise WidthMismatchError(
                    "%s operand widths differ: %d vs %d" % (op, ws[0], x),
                    path, expr.line, expr.col)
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
    elif op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
        w = 1
    elif op == "EQ":
        if ws[0] != ws[1]:
            raise WidthMismatchError(
                "EQ operand widths differ: %d vs %d" % (ws[0], ws[1]),
                path, expr.line, expr.col)
        w = 1
    else:  # pragma: no cover
        raise CircoptError("unknown operator %s" % op)
    expr.width = w
    return w


def validate_circuit(circ, path):
    assigned = {}
    for a in circ.assignments:
        kind = circ.kind.get(a.lhs)
        if kind is None:
            raise UndefinedNameError("assignment to undeclared name %r" % a.lhs,
                                     path, a.line, a.col)
        if kind == "input":
            raise InputAssignmentError("cannot assign to input %r" % a.lhs,
                                       path, a.line, a.col)
        if a.lhs in assigned:
            first = assigned[a.lhs].line
            raise MultipleAssignmentError(
                "signal %r assigned more than once%s"
                % (a.lhs, "" if first is None else " (first at line %d)" % first),
                path, a.line, a.col)
        assigned[a.lhs] = a
        for ident in expr_names(a.expr):
            if ident.name not in circ.kind:
                raise UndefinedNameError("undefined name %r" % ident.name,
                                         path, ident.line, ident.col)
        _check_arity(a.expr, path)
        w = _expr_width(a.expr, circ, path)
        lw = circ.width(a.lhs)
        if w != lw:
            raise WidthMismatchError(
                "width mismatch in assignment to %r: target width %d, expression width %d"
                % (a.lhs, lw, w), path, a.line, a.col)
    for name in circ.outputs + circ.wires:
        if name not in assigned and circ.kind.get(name) != "input":
            raise UnassignedSignalError("signal %r is never assigned" % name, path)
    _check_cycles(circ, assigned, path)


def _check_cycles(circ, assigned, path):
    deps = {}
    for name, a in assigned.items():
        ds = []
        for ident in expr_names(a.expr):
            if ident.name in assigned and ident.name not in ds:
                ds.append(ident.name)
        deps[name] = ds
    WHITE, GRAY, BLACK = 0, 1, 2
    color = dict((n, WHITE) for n in deps)
    order = [a.lhs for a in circ.assignments]
    for root in order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if color[d] == GRAY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError("combinational cycle detected: %s"
                                     % " -> ".join(cyc), path,
                                     assigned[d].line, assigned[d].col)
                if color[d] == WHITE:
                    color[d] = GRAY
                    stack.append((d, iter(deps[d])))
                    trail.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                trail.pop()


FORMATS = ("auto", "circ", "json", "bench")
_EXT_FORMATS = {".circ": "circ", ".json": "json", ".bench": "bench"}


def detect_format(path, fmt="auto"):
    if fmt and fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext not in _EXT_FORMATS:
        raise UnknownInputFormatError(
            "cannot determine input format from extension %r (use --format)"
            % ext, path)
    return _EXT_FORMATS[ext]


def _read_text(path, parse_err):
    if not os.path.isfile(path):
        raise FileNotFoundErr("file not found: %s" % path, path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError as e:
        raise parse_err("file is not valid UTF-8: %s" % e, path, 1, 1)
    except (IOError, OSError) as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path)


def load_circuit(path, fmt="auto"):
    fmt = detect_format(path, fmt)
    if fmt == "json":
        text = _read_text(path, JsonParseError)
        circ = parse_json_circuit(text, path)
    elif fmt == "bench":
        text = _read_text(path, BenchParseError)
        circ = parse_bench(text, path)
    else:
        text = _read_text(path, CircParseError)
        circ = parse_circ(text, path)
    validate_circuit(circ, path)
    circ.format = fmt
    return circ


# ---------------------------------------------------------------------------
# JSON format
# ---------------------------------------------------------------------------

def _is_identifier(name):
    return (isinstance(name, str) and len(name) > 0
            and all(ord(c) < 128 for c in name)
            and _is_ident_start(name[0])
            and all(_is_ident_char(c) for c in name))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_json_circuit(text, path):
    try:
        data = json.loads(text)
    except ValueError as e:
        line = getattr(e, "lineno", None)
        col = getattr(e, "colno", None)
        msg = getattr(e, "msg", str(e))
        raise JsonParseError("invalid JSON: %s" % msg, path, line, col)

    def bad(msg):
        raise JsonSchemaError(msg, path)

    if not isinstance(data, dict):
        bad("top-level JSON value must be an object")
    required = ("format_version", "inputs", "outputs", "wires", "assignments")
    if "format_version" in data:
        fv = data["format_version"]
        if not _is_int(fv) or fv != 1:
            bad("format_version must be 1, got %s" % json.dumps(fv))
    for k in required:
        if k not in data:
            bad("missing required key %r" % k)
    for k in data:
        if k not in required:
            bad("unexpected key %r" % k)
    fv = data["format_version"]
    if not _is_int(fv) or fv != 1:
        bad("format_version must be 1, got %s" % json.dumps(fv))

    circ = Circuit()
    for kind, key in (("input", "inputs"), ("output", "outputs"), ("wire", "wires")):
        ports = data[key]
        if not isinstance(ports, list):
            bad("%r must be an array" % key)
        for i, p in enumerate(ports):
            where = "%s[%d]" % (key, i)
            if not isinstance(p, dict):
                bad("%s must be an object" % where)
            for k in ("name", "msb", "lsb"):
                if k not in p:
                    bad("%s is missing key %r" % (where, k))
            for k in p:
                if k not in ("name", "msb", "lsb"):
                    bad("%s has unexpected key %r" % (where, k))
            name, msb, lsb = p["name"], p["msb"], p["lsb"]
            if not _is_identifier(name) or name.lower() in KEYWORDS:
                bad("%s.name must be a valid identifier, got %s"
                    % (where, json.dumps(name)))
            if not _is_int(msb) or not _is_int(lsb):
                bad("%s msb/lsb must be integers" % where)
            if lsb < 0 or msb < lsb:
                bad("%s has invalid range [%d:%d] (need msb >= lsb >= 0)"
                    % (where, msb, lsb))
            if name in circ.kind:
                raise DuplicateNameError(
                    "duplicate name %r (already declared as %s)"
                    % (name, circ.kind[name]), path)
            circ.kind[name] = kind
            circ.ranges[name] = (msb, lsb)
            {"input": circ.inputs, "output": circ.outputs,
             "wire": circ.wires}[kind].append(name)

    assigns = data["assignments"]
    if not isinstance(assigns, list):
        bad("'assignments' must be an array")
    parsed = []
    for i, a in enumerate(assigns):
        where = "assignments[%d]" % i
        if not isinstance(a, dict):
            bad("%s must be an object" % where)
        for k in ("lhs", "rhs"):
            if k not in a:
                bad("%s is missing key %r" % (where, k))
        for k in a:
            if k not in ("lhs", "rhs"):
                bad("%s has unexpected key %r" % (where, k))
        lhs, rhs = a["lhs"], a["rhs"]
        if not _is_identifier(lhs):
            bad("%s.lhs must be a valid identifier, got %s" % (where, json.dumps(lhs)))
        if not isinstance(rhs, str):
            bad("%s.rhs must be a string" % where)
        parsed.append((lhs, rhs))
    for lhs, rhs in parsed:
        if "\n" in rhs or "\r" in rhs:
            raise CircParseError("expression for %r must be a single line" % lhs,
                                 path)
        toks = tokenize_line(rhs, None, path)
        if not toks:
            raise CircParseError("empty expression for %r" % lhs, path, None, 1)
        p = LineParser(toks, rhs, None, path)
        expr = p.parse_expr()
        p.at_end()
        circ.assignments.append(Assignment(lhs, expr, None, None))
    return circ


# ---------------------------------------------------------------------------
# BENCH format
# ---------------------------------------------------------------------------

BENCH_OPS = ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR")


def _bench_tokenize(text, lineno, path):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if _is_ident_char(c):
            j = i + 1
            while j < n and _is_ident_char(text[j]):
                j += 1
            word = text[i:j]
            if j < n and text[j] in "[]":
                raise BenchParseError(
                    "BENCH is scalar-only: '%s' is not allowed in identifiers"
                    % text[j], path, lineno, j + 1)
            if not _is_ident_start(c):
                raise BenchParseError(
                    "literals are not allowed in BENCH files (got %r)" % word,
                    path, lineno, i + 1)
            toks.append(Token("ident", word, i + 1))
            i = j
            continue
        if c in "[]":
            raise BenchParseError(
                "BENCH is scalar-only: '%s' is not allowed in identifiers" % c,
                path, lineno, i + 1)
        if c == "'":
            raise BenchParseError("literals are not allowed in BENCH files",
                                  path, lineno, i + 1)
        if c in "(),=":
            toks.append(Token(c, c, i + 1))
            i += 1
            continue
        raise BenchParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _BenchLineParser(LineParser):
    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        raise BenchParseError(msg, self.path, self.lineno, col)

    def parse_expr(self):
        t = self.next("expression")
        if t.kind != "ident":
            self.error("expected identifier or operator call, got %r" % t.text, t)
        nxt = self.peek()
        if nxt is not None and nxt.kind == "(":
            op = t.text.upper()
            if op not in BENCH_OPS:
                self.error("unknown BENCH operator %r" % t.text, t)
            self.pos += 1
            args = []
            nt = self.peek()
            if nt is not None and nt.kind == ")":
                self.pos += 1
            else:
                while True:
                    args.append(self.parse_expr())
                    sep = self.next("',' or ')'")
                    if sep.kind == ")":
                        break
                    if sep.kind != ",":
                        self.error("expected ',' or ')', got %r" % sep.text, sep)
            return Call(op, args, self.lineno, t.col)
        return Ident(t.text, self.lineno, t.col)


def parse_bench(text, path):
    inputs = []
    outputs = []  # (name, line, col)
    output_set = set()
    assigns = []
    defined = {}  # name -> line
    redef = None
    for idx, raw in enumerate(text.split("\n")):
        lineno = idx + 1
        toks = _bench_tokenize(raw, lineno, path)
        if not toks:
            continue
        p = _BenchLineParser(toks, raw, lineno, path)
        first = toks[0]
        if first.kind != "ident":
            p.error("expected statement, got %r" % first.text, first)
        kw = first.text.upper()
        if kw in ("INPUT", "OUTPUT") and len(toks) > 1 and toks[1].kind == "(":
            p.pos = 2
            nt = p.expect("ident", "signal name")
            p.expect(")", "')'")
            p.at_end()
            name = nt.text
            if kw == "INPUT":
                if name in defined:
                    if redef is None:
                        redef = RedefinitionError(
                            "signal %r is defined more than once (first at line %d)"
                            % (name, defined[name]), path, lineno, nt.col)
                else:
                    defined[name] = lineno
                    inputs.append(name)
            elif name not in output_set:
                output_set.add(name)
                outputs.append((name, lineno, nt.col))
            continue
        lhs = p.expect("ident", "identifier")
        p.expect("=", "'='")
        nt = p.peek()
        if nt is None:
            p.error("expected expression after '='")
        expr = p.parse_expr()
        p.at_end()
        if lhs.text in defined:
            if redef is None:
                redef = RedefinitionError(
                    "signal %r is defined more than once (first at line %d)"
                    % (lhs.text, defined[lhs.text]), path, lineno, lhs.col)
            continue
        defined[lhs.text] = lineno
        assigns.append(Assignment(lhs.text, expr, lineno, lhs.col))
    if redef is not None:
        raise redef
    for name, line, col in outputs:
        if name not in defined:
            raise UndefinedNameError("OUTPUT references undefined name %r" % name,
                                     path, line, col)
    circ = Circuit()
    for name in inputs:
        circ.inputs.append(name)
        circ.kind[name] = "input"
        circ.ranges[name] = (0, 0)
    for name, _, _ in outputs:
        circ.outputs.append(name)
        if name not in circ.kind:
            circ.kind[name] = "output"
            circ.ranges[name] = (0, 0)
    for a in assigns:
        if a.lhs not in circ.kind:
            circ.kind[a.lhs] = "wire"
            circ.ranges[a.lhs] = (0, 0)
            circ.wires.append(a.lhs)
    circ.assignments = assigns
    return circ


def port_list(circ, names):
    return [{"name": n, "msb": circ.ranges[n][0], "lsb": circ.ranges[n][1]}
            for n in sorted(names)]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Combinational circuit checker / optimizer.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout
  --format {auto|circ|json|bench}
               Input circuit format (default auto: by file extension)

Commands:
  check <file>        Parse and validate a circuit file; report its interface
  eval <file> [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit (2- or 3-valued) with the given inputs
  stats <file>        Report circuit metrics (counts, edges, depth, op histogram)
  lint <file> [--max-input-bits N]
                      Warn about unused inputs and constant outputs
  dot <file> -o <dot_file> [--cone out1,out2,...]
                      Export the circuit as a Graphviz DOT graph
  cone <file> -o <out_file> --outputs y,z [--out-format circ|json]
                      Extract the fan-in cone of outputs and write it canonically
  truth-table <file> --max-input-bits N [--radix bin|hex|dec] [-o <path>]
                   [--out-format csv|json]
                      Exhaustively enumerate the outputs (2val only)
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z]
                      Check functional equivalence (exit 10 if not equivalent)
  opt <file> -o <out_file> [--out-format circ|json|bench]
                   [--pipeline default|clean|area|depth]
                   [--passes normalize,constfold,algebra,cse,dce,fanin]
                   [--max-iters K] [--fanin-limit none|2|3|4]
                   [--rename keep|compact] [--report <path>]
                   [--verify --max-input-bits N [--trials T]]
                      Optimize the circuit (exit 10 if verification fails)

  --seed <n>   Seed for randomized behavior (non-negative integer)

Exit codes:
  0  success
  1  CLI usage error (bad flags, unknown command, missing args, missing file)
  2  parse error
  3  validation error
  4  internal error
  10 non-equivalence
"""

COMMANDS = ("check",)


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def report_error(err, command, json_mode):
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
        sys.stderr.write("error: %s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def cmd_check(args, json_mode, fmt="auto"):
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown flag: %s" % a)
    if len(args) < 1:
        raise CliUsageError("check requires a circuit file argument")
    if len(args) > 1:
        raise CliUsageError("check takes exactly one file argument")
    path = args[0]
    circ = load_circuit(path, fmt)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "check",
            "format": circ.format,
            "inputs": port_list(circ, circ.inputs),
            "outputs": port_list(circ, circ.outputs),
        })
    else:
        sys.stdout.write("OK: %s\n" % path)
        sys.stdout.write("inputs: %s\n" % " ".join(sorted(circ.inputs)))
        sys.stdout.write("outputs: %s\n" % " ".join(sorted(circ.outputs)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Evaluation (2-valued)
# ---------------------------------------------------------------------------

def _apply_op(node, vals, circ):
    op = node.op
    w = node.width
    mask = (1 << w) - 1
    if op == "NOT":
        return ~vals[0] & mask
    if op == "BUF":
        return vals[0]
    if op == "SLICE":
        lsb = circ.ranges[node.args[0].name][1]
        return (vals[0] >> (node.lo - lsb)) & mask
    if op == "CONCAT":
        r = 0
        for a, v in zip(node.args, vals):
            r = (r << a.width) | v
        return r
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "REDUCE_AND":
        aw = node.args[0].width
        return 1 if vals[0] == (1 << aw) - 1 else 0
    if op == "REDUCE_OR":
        return 1 if vals[0] else 0
    if op == "REDUCE_XOR":
        return bin(vals[0]).count("1") & 1
    if op == "EQ":
        return 1 if vals[0] == vals[1] else 0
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
    else:  # pragma: no cover
        raise CircoptError("unknown operator %s" % op)
    if op in ("NAND", "NOR", "XNOR"):
        r = ~r & mask
    return r


def _eval_expr(expr, env, circ):
    """Iterative post-order evaluation (avoids deep recursion)."""
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        if isinstance(node, Const):
            results.append(node.value)
        elif isinstance(node, Ident):
            results.append(env[node.name])
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            results.append(_apply_op(node, vals, circ))
    return results[0]


def topo_order(circ):
    amap = circ.assign_map()
    deps = {}
    for name, a in amap.items():
        deps[name] = [i.name for i in expr_names(a.expr) if i.name in amap]
    order = []
    seen = set()
    for root in [a.lhs for a in circ.assignments]:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(deps[root]))]
        while stack:
            node, it = stack[-1]
            pushed = False
            for d in it:
                if d not in seen:
                    seen.add(d)
                    stack.append((d, iter(deps[d])))
                    pushed = True
                    break
            if not pushed:
                stack.pop()
                order.append(node)
    return order


def evaluate(circ, inputs):
    env = dict(inputs)
    amap = circ.assign_map()
    for name in topo_order(circ):
        env[name] = _eval_expr(amap[name].expr, env, circ)
    return env


def parse_input_value(text, name, width):
    try:
        value, lw = parse_literal(text)
    except LiteralError as e:
        raise InputValueParseError("invalid value %r for input %r: %s" % (text, name, e))
    if lw != width:
        raise InputWidthMismatchError(
            "value %r for input %r has width %d, but input is declared with width %d"
            % (text, name, lw, width))
    return value


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x%0*x" % ((width + 3) // 4, value)
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0%db" % width)


# ---------------------------------------------------------------------------
# Evaluation (3-valued): values are (v, x) pairs; bits set in x are unknown,
# and the corresponding v bits are kept at 0.
# ---------------------------------------------------------------------------

def _not3(a, mask):
    v, x = a
    return (~v & ~x & mask, x)


def _apply_op3(node, vals, circ):
    op = node.op
    w = node.width
    mask = (1 << w) - 1
    if op == "NOT":
        return _not3(vals[0], mask)
    if op == "BUF":
        return vals[0]
    if op == "SLICE":
        lsb = circ.ranges[node.args[0].name][1]
        sh = node.lo - lsb
        return ((vals[0][0] >> sh) & mask, (vals[0][1] >> sh) & mask)
    if op == "CONCAT":
        rv = rx = 0
        for a, (v, x) in zip(node.args, vals):
            rv = (rv << a.width) | v
            rx = (rx << a.width) | x
        return (rv, rx)
    if op in ("MUX", "ITE"):
        (sv, sx), a, b = vals
        if sx:
            x = (a[1] | b[1] | (a[0] ^ b[0])) & mask
            return (a[0] & ~x & mask, x)
        return a if sv else b
    if op == "EQ":
        (av, ax), (bv, bx) = vals
        if (av ^ bv) & ~(ax | bx):
            return (0, 0)
        return (0, 1) if (ax | bx) else (1, 0)
    if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
        am = (1 << node.args[0].width) - 1
        v, x = vals[0]
        if op == "REDUCE_AND":
            if (~v & ~x) & am:
                return (0, 0)
            return (0, 1) if x else (1, 0)
        if op == "REDUCE_OR":
            if v:
                return (1, 0)
            return (0, 1) if x else (0, 0)
        if x:
            return (0, 1)
        return (bin(v).count("1") & 1, 0)
    if op in ("AND", "NAND"):
        zero = 0
        one = mask
        for v, x in vals:
            zero |= ~v & ~x
            one &= v
        zero &= mask
        r = (one, mask & ~zero & ~one)
    elif op in ("OR", "NOR"):
        one = 0
        zero = mask
        for v, x in vals:
            one |= v
            zero &= ~v & ~x
        r = (one & mask, mask & ~zero & ~one)
    elif op in ("XOR", "XNOR"):
        rv = rx = 0
        for v, x in vals:
            rv ^= v
            rx |= x
        r = (rv & ~rx & mask, rx & mask)
    else:  # pragma: no cover
        raise CircoptError("unknown operator %s" % op)
    if op in ("NAND", "NOR", "XNOR"):
        r = _not3(r, mask)
    return r


def _eval_expr3(expr, env, circ):
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        if isinstance(node, Const):
            results.append((node.value, 0))
        elif isinstance(node, Ident):
            results.append(env[node.name])
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            results.append(_apply_op3(node, vals, circ))
    return results[0]


def evaluate3(circ, inputs):
    env = dict(inputs)
    amap = circ.assign_map()
    for name in topo_order(circ):
        env[name] = _eval_expr3(amap[name].expr, env, circ)
    return env


def parse_literal3(text):
    """Parse a runtime literal allowing X in binary forms.
    Returns (value, xmask, width)."""
    t = text.strip()
    low = t.lower()
    if low == "x":
        return 0, 1, 1
    bin_digits = None
    width = None
    if "'" in low:
        size_s, _, rest = low.partition("'")
        if rest[:1] == "b":
            size_c = size_s.replace("_", "")
            if not size_c.isdigit():
                raise LiteralError("invalid size in literal %r" % text)
            width = int(size_c)
            if width < 1:
                raise LiteralError("literal width must be >= 1 in %r" % text)
            bin_digits = rest[1:].replace("_", "")
    elif low.startswith("0b"):
        bin_digits = low[2:].replace("_", "")
    if bin_digits is None or "x" not in bin_digits:
        v, w = parse_literal(text)
        return v, 0, w
    if any(ch not in "01x" for ch in bin_digits):
        raise LiteralError("invalid digit in literal %r" % text)
    v = int(bin_digits.replace("x", "0"), 2)
    x = int("".join("1" if c == "x" else "0" for c in bin_digits), 2)
    if width is None:
        width = len(bin_digits)
    elif (v >> width) or (x >> width):
        raise LiteralError("value of literal %r does not fit in %d bits"
                           % (text, width))
    return v, x, width


def parse_input_value3(text, name, width):
    try:
        value, xm, lw = parse_literal3(text)
    except LiteralError as e:
        raise InputValueParseError("invalid value %r for input %r: %s" % (text, name, e))
    if lw != width:
        raise InputWidthMismatchError(
            "value %r for input %r has width %d, but input is declared with width %d"
            % (text, name, lw, width))
    return (value, xm)


def format_value3(val, width):
    v, x = val
    digits = "".join("X" if (x >> i) & 1 else str((v >> i) & 1)
                     for i in range(width - 1, -1, -1))
    if width == 1:
        return digits
    return "0b" + digits


def _flag_value(args, i, flag):
    """Return (value, next_index) for '--flag value' or '--flag=value'."""
    a = args[i]
    if a == flag:
        if i + 1 >= len(args):
            raise CliUsageError("%s requires a value" % flag)
        return args[i + 1], i + 2
    return a[len(flag) + 1:], i + 1


def cmd_eval(args, json_mode, fmt="auto"):
    sets = []
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            val, i = _flag_value(args, i, "--set")
            name, eq, v = val.partition("=")
            name = name.strip()
            if not eq or not name:
                raise CliUsageError("--set expects name=value, got %r" % val)
            sets.append((name, v))
        elif a == "--default" or a.startswith("--default="):
            v, i = _flag_value(args, i, "--default")
            dv = v.strip().upper()
            if dv not in ("0", "1", "X"):
                raise CliUsageError("--default must be 0 or 1, got %r" % v)
            default = dv
        elif a == "--radix" or a.startswith("--radix="):
            v, i = _flag_value(args, i, "--radix")
            if v not in ("bin", "hex", "dec"):
                raise CliUsageError("--radix must be one of bin, hex, dec, got %r" % v)
            radix = v
        elif a == "--mode" or a.startswith("--mode="):
            v, i = _flag_value(args, i, "--mode")
            if v not in ("2val", "3val"):
                raise CliUsageError("--mode must be one of 2val, 3val, got %r" % v)
            mode = v
        elif a == "--allow-extra":
            allow_extra = True
            i += 1
        elif a.startswith("-") and a != "-":
            raise CliUsageError("unknown flag: %s" % a)
        else:
            positional.append(a)
            i += 1
    if len(positional) < 1:
        raise CliUsageError("eval requires a circuit file argument")
    if len(positional) > 1:
        raise CliUsageError("eval takes exactly one file argument")
    if default == "X" and mode != "3val":
        raise CliUsageError("--default X is only allowed with --mode 3val")
    if mode == "3val" and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix)
    three = mode == "3val"
    path = positional[0]
    circ = load_circuit(path, fmt)
    input_set = set(circ.inputs)
    values = {}
    for name, v in sets:
        if name not in input_set:
            if allow_extra:
                continue
            raise UnknownInputError("unknown input %r" % name)
        if three:
            values[name] = parse_input_value3(v, name, circ.width(name))
        else:
            values[name] = parse_input_value(v, name, circ.width(name))
    missing = [n for n in sorted(circ.inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): %s"
                                    % ", ".join(missing))
        for n in missing:
            full = (1 << circ.width(n)) - 1
            if default == "X":
                values[n] = (0, full)
            else:
                v = full if default == "1" else 0
                values[n] = (v, 0) if three else v
    if three:
        env = evaluate3(circ, values)
        fmt = lambda n: format_value3(env[n], circ.width(n))
    else:
        env = evaluate(circ, values)
        fmt = lambda n: format_value(env[n], circ.width(n), radix)
    outs = sorted(circ.outputs)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "eval",
            "mode": mode,
            "radix": radix,
            "outputs": [{"name": n, "msb": circ.ranges[n][0],
                         "lsb": circ.ranges[n][1],
                         "value": fmt(n)}
                        for n in outs],
        })
    else:
        for n in outs:
            sys.stdout.write("%s=%s\n" % (n, fmt(n)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Analysis: stats / lint / dot
# ---------------------------------------------------------------------------

HISTOGRAM_OPS = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
                 "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def op_category(expr):
    if isinstance(expr, (Ident, Const, Slice)):
        return "BUF"
    if expr.op == "CONCAT":
        return "CONCAT"
    if expr.op == "ITE":
        return "MUX"
    return expr.op


def _dep_names(expr):
    """Base signal names referenced by expr (with duplicates)."""
    return [i.name for i in expr_names(expr)]


def compute_depths(circ):
    amap = circ.assign_map()
    depth = dict((n, 0) for n in circ.inputs)
    for name in topo_order(circ):
        ds = _dep_names(amap[name].expr)
        depth[name] = 1 + max([depth.get(d, 0) for d in ds] or [0])
    return depth


def fanin_cone(circ, roots):
    """Set of signal names in the transitive fan-in of roots (inclusive)."""
    amap = circ.assign_map()
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in amap:
            for d in _dep_names(amap[n].expr):
                if d not in seen:
                    stack.append(d)
    return seen


def _no_flags_file(args, command, value_flags=()):
    """Parse args: returns (positional, {flag: value})."""
    positional = []
    vals = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for f in value_flags:
            if a == f or a.startswith(f + "="):
                vals[f], i = _flag_value(args, i, f)
                matched = True
                break
        if matched:
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown flag: %s" % a)
        positional.append(a)
        i += 1
    if len(positional) < 1:
        raise CliUsageError("%s requires a circuit file argument" % command)
    if len(positional) > 1:
        raise CliUsageError("%s takes exactly one file argument" % command)
    return positional[0], vals


def cmd_stats(args, json_mode, fmt="auto"):
    path, _ = _no_flags_file(args, "stats")
    circ = load_circuit(path, fmt)
    result = {"ok": True, "command": "stats"}
    result.update(circuit_stats(circ))
    hist = result["op_histogram"]
    if json_mode:
        emit_json(result)
    else:
        for k in ("inputs_count", "outputs_count", "wires_count",
                  "assignments_count", "edges_count", "depth"):
            sys.stdout.write("%s: %d\n" % (k, result[k]))
        sys.stdout.write("op_histogram:\n")
        for k in HISTOGRAM_OPS:
            sys.stdout.write("  %s: %d\n" % (k, hist[k]))
    return EXIT_OK


def circuit_stats(circ):
    hist = dict((k, 0) for k in HISTOGRAM_OPS)
    edges = 0
    for a in circ.assignments:
        cat = op_category(a.expr)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(_dep_names(a.expr))
    depths = compute_depths(circ)
    depth = max([depths.get(o, 0) for o in circ.outputs] or [0])
    return {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len(circ.wires),
        "assignments_count": len(circ.assignments),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }


# --- bit-parallel exhaustive simulation -----------------------------------

def _input_patterns(nvars):
    """Pattern ints over 2^nvars minterms; var k is bit k of the minterm index."""
    total = 1 << nvars
    pats = []
    for k in range(nvars):
        blk = 1 << k
        p = ((1 << blk) - 1) << blk
        span = blk * 2
        while span < total:
            p |= p << span
            span *= 2
        pats.append(p)
    return pats


def _sim_node(node, vals, circ, full):
    """vals: list of bit lists (LSB first). Returns bit list (LSB first)."""
    op = node.op
    if op == "BUF":
        return list(vals[0])
    if op == "NOT":
        return [full & ~b for b in vals[0]]
    if op == "SLICE":
        lsb = circ.ranges[node.args[0].name][1]
        return vals[0][node.lo - lsb:node.hi - lsb + 1]
    if op == "CONCAT":
        out = []
        for v in reversed(vals):
            out.extend(v)
        return out
    if op in ("MUX", "ITE"):
        s = vals[0][0]
        ns = full & ~s
        return [(s & a) | (ns & b) for a, b in zip(vals[1], vals[2])]
    if op == "REDUCE_AND":
        r = full
        for b in vals[0]:
            r &= b
        return [r]
    if op == "REDUCE_OR":
        r = 0
        for b in vals[0]:
            r |= b
        return [r]
    if op == "REDUCE_XOR":
        r = 0
        for b in vals[0]:
            r ^= b
        return [r]
    if op == "EQ":
        r = full
        for a, b in zip(vals[0], vals[1]):
            r &= full & ~(a ^ b)
        return [r]
    w = len(vals[0])
    out = []
    for i in range(w):
        if op in ("AND", "NAND"):
            r = full
            for v in vals:
                r &= v[i]
        elif op in ("OR", "NOR"):
            r = 0
            for v in vals:
                r |= v[i]
        elif op in ("XOR", "XNOR"):
            r = 0
            for v in vals:
                r ^= v[i]
        else:  # pragma: no cover
            raise CircoptError("unknown operator %s" % op)
        if op in ("NAND", "NOR", "XNOR"):
            r = full & ~r
        out.append(r)
    return out


def _sim_expr(expr, env, circ, full):
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        if isinstance(node, Const):
            results.append([full if (node.value >> i) & 1 else 0
                            for i in range(node.width)])
        elif isinstance(node, Ident):
            results.append(env[node.name])
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            results.append(_sim_node(node, vals, circ, full))
    return results[0]


def exhaustive_simulate(circ):
    nbits = sum(circ.width(n) for n in circ.inputs)
    full = (1 << (1 << nbits)) - 1
    pats = _input_patterns(nbits)
    env = {}
    k = 0
    for n in circ.inputs:
        w = circ.width(n)
        env[n] = pats[k:k + w]
        k += w
    amap = circ.assign_map()
    for name in topo_order(circ):
        env[name] = _sim_expr(amap[name].expr, env, circ, full)
    return env, full


def cmd_lint(args, json_mode, fmt="auto"):
    path, vals = _no_flags_file(args, "lint", ("--max-input-bits",))
    limit = 16
    if "--max-input-bits" in vals:
        v = vals["--max-input-bits"].strip()
        if not v.isdigit():
            raise CliUsageError("--max-input-bits must be a non-negative integer, got %r"
                                % vals["--max-input-bits"])
        limit = int(v)
    circ = load_circuit(path, fmt)
    warnings = []
    used = fanin_cone(circ, circ.outputs)
    for n in circ.inputs:
        if n not in used:
            warnings.append({"type": "UnusedInputWarning", "name": n,
                             "message": "input '%s' is not used by any output" % n})
    m = sum(circ.width(n) for n in circ.inputs)
    if m > limit:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": "constant output check skipped: %d input bits exceeds limit %d"
                       % (m, limit)})
    else:
        env, full = exhaustive_simulate(circ)
        for o in circ.outputs:
            bits = env[o]
            if all(b == 0 or b == full for b in bits):
                w = len(bits)
                val = sum(1 << i for i, b in enumerate(bits) if b)
                warnings.append({
                    "type": "ConstantOutputWarning", "name": o,
                    "message": "output '%s' is constant" % o,
                    "value": format_value(val, w, "bin")})
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    if json_mode:
        emit_json({"ok": True, "command": "lint", "warnings": warnings})
    else:
        if not warnings:
            sys.stdout.write("no warnings\n")
        for w in warnings:
            line = "%s: %s" % (w["type"], w["message"])
            if "value" in w:
                line += " (value %s)" % w["value"]
            sys.stdout.write(line + "\n")
    return EXIT_OK


def _dot_quote(s):
    return '"%s"' % s.replace("\\", "\\\\").replace('"', '\\"')


def _sig_label(circ, n):
    msb, lsb = circ.ranges[n]
    if (msb, lsb) == (0, 0):
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def build_dot(circ, cone=None):
    amap = circ.assign_map()
    input_set = set(circ.inputs)
    include = fanin_cone(circ, cone) if cone is not None else None

    def node_id(n):
        return ("in:" if n in input_set else "sig:") + n

    lines = set()
    for n in circ.inputs:
        if include is None or n in include:
            lines.add("  %s [label=%s];" % (_dot_quote("in:" + n),
                                            _dot_quote(_sig_label(circ, n))))
    for a in circ.assignments:
        lhs = a.lhs
        if include is not None and lhs not in include:
            continue
        opid = "op:" + lhs
        lines.add("  %s [label=%s];" % (_dot_quote(node_id(lhs)),
                                        _dot_quote(_sig_label(circ, lhs))))
        lines.add("  %s [label=%s];" % (_dot_quote(opid),
                                        _dot_quote(op_category(a.expr))))
        for d in _dep_names(a.expr):
            lines.add("  %s -> %s;" % (_dot_quote(node_id(d)), _dot_quote(opid)))
        lines.add("  %s -> %s;" % (_dot_quote(opid), _dot_quote(node_id(lhs))))
    return "digraph circopt {\n" + "".join(l + "\n" for l in sorted(lines)) + "}\n"


def cmd_dot(args, json_mode, fmt="auto"):
    path, vals = _no_flags_file(args, "dot", ("-o", "--output", "--cone"))
    out_path = vals.get("-o", vals.get("--output"))
    if not out_path:
        raise CliUsageError("dot requires an output file (-o <dot_file>)")
    circ = load_circuit(path, fmt)
    cone = None
    if "--cone" in vals:
        cone = [c.strip() for c in vals["--cone"].split(",") if c.strip()]
        outs = set(circ.outputs)
        for c in cone:
            if c not in outs:
                raise UndefinedNameError("unknown output: %s" % c)
    text = build_dot(circ, cone)
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except (IOError, OSError) as e:
        raise CliUsageError("cannot write output file %s: %s" % (out_path, e))
    if json_mode:
        emit_json({"ok": True, "command": "dot", "dot_path": out_path})
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Generic flag parsing helper
# ---------------------------------------------------------------------------

def _parse_args(args, value_flags=(), bool_flags=()):
    positional = []
    vals = {}
    i = 0
    while i < len(args):
        a = args[i]
        matched = False
        for f in value_flags:
            if a == f or a.startswith(f + "="):
                vals[f], i = _flag_value(args, i, f)
                matched = True
                break
        if matched:
            continue
        if a in bool_flags:
            vals[a] = True
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown flag: %s" % a)
        positional.append(a)
        i += 1
    return positional, vals


def _nonneg_int(v, flag):
    s = v.strip()
    if not s.isdigit() or not s.isascii():
        raise CliUsageError("%s must be a non-negative integer, got %r" % (flag, v))
    return int(s)


def _name_list(v):
    out = []
    for c in v.split(","):
        c = c.strip()
        if c and c not in out:
            out.append(c)
    return out


# ---------------------------------------------------------------------------
# Canonical writer
# ---------------------------------------------------------------------------

ASSOC_OPS = ("AND", "OR", "XOR")


def _flatten_args(expr, op, out):
    for a in expr.args:
        if type(a) is Call and a.op == op:
            _flatten_args(a, op, out)
        else:
            out.append(a)
    return out


def format_expr(expr):
    if isinstance(expr, Const):
        if expr.width == 1:
            return str(expr.value)
        return "0b" + format(expr.value, "0%db" % expr.width)
    if isinstance(expr, Ident):
        return expr.name
    if isinstance(expr, Slice):
        base = expr.args[0].name
        if expr.is_index or expr.hi == expr.lo and expr.is_index:
            return "%s[%d]" % (base, expr.hi)
        return "%s[%d:%d]" % (base, expr.hi, expr.lo)
    if expr.op == "CONCAT":
        return "{" + ", ".join(format_expr(a) for a in expr.args) + "}"
    if expr.op in ASSOC_OPS:
        parts = sorted(format_expr(a) for a in _flatten_args(expr, expr.op, []))
        return "%s(%s)" % (expr.op, ", ".join(parts))
    return "%s(%s)" % (expr.op, ", ".join(format_expr(a) for a in expr.args))


def canonical_order(assignments):
    """Dependency order (Kahn) with ties broken by LHS name."""
    amap = dict((a.lhs, a) for a in assignments)
    deps = {}
    users = dict((n, []) for n in amap)
    for n, a in amap.items():
        ds = set(i.name for i in expr_names(a.expr) if i.name in amap)
        deps[n] = len(ds)
        for d in ds:
            users[d].append(n)
    heap = [n for n, c in deps.items() if c == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            deps[u] -= 1
            if deps[u] == 0:
                heapq.heappush(heap, u)
    return [amap[n] for n in order]


def _decl_name(circ, n):
    msb, lsb = circ.ranges[n]
    if (msb, lsb) == (0, 0):
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def write_circ_text(circ, ordered=None):
    lines = []
    if circ.inputs:
        lines.append("input " + " ".join(_decl_name(circ, n) for n in sorted(circ.inputs)))
    if circ.outputs:
        lines.append("output " + " ".join(_decl_name(circ, n) for n in sorted(circ.outputs)))
    if circ.wires:
        lines.append("wire " + " ".join(_decl_name(circ, n) for n in sorted(circ.wires)))
    lines.append("")
    if ordered is None:
        ordered = canonical_order(circ.assignments)
    for a in ordered:
        lines.append("%s = %s" % (a.lhs, format_expr(a.expr)))
    return "\n".join(lines) + "\n"


def write_json_text(circ, ordered=None):
    if ordered is None:
        ordered = canonical_order(circ.assignments)
    obj = {
        "format_version": 1,
        "inputs": port_list(circ, circ.inputs),
        "outputs": port_list(circ, circ.outputs),
        "wires": port_list(circ, circ.wires),
        "assignments": [{"lhs": a.lhs, "rhs": format_expr(a.expr)}
                        for a in ordered],
    }
    return json.dumps(obj, indent=2) + "\n"


def extract_cone(circ, outputs):
    include = fanin_cone(circ, outputs)
    out_set = set(outputs)
    sub = Circuit()
    sub.inputs = [n for n in circ.inputs if n in include]
    sub.outputs = list(outputs)
    sub.wires = [n for n in circ.outputs + circ.wires
                 if n in include and n not in out_set and circ.kind[n] != "input"]
    for n in sub.inputs:
        sub.kind[n] = "input"
    for n in sub.outputs:
        sub.kind[n] = "output"
    for n in sub.wires:
        sub.kind[n] = "wire"
    for n in sub.kind:
        sub.ranges[n] = circ.ranges[n]
    sub.assignments = [a for a in circ.assignments if a.lhs in include]
    return sub


def _write_file(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    except (IOError, OSError) as e:
        raise CliUsageError("cannot write output file %s: %s" % (path, e))


def cmd_cone(args, json_mode, fmt="auto"):
    positional, vals = _parse_args(
        args, ("-o", "--output", "--outputs", "--out-format"))
    if len(positional) < 1:
        raise CliUsageError("cone requires a circuit file argument")
    if len(positional) > 1:
        raise CliUsageError("cone takes exactly one file argument")
    out_path = vals.get("-o", vals.get("--output"))
    if not out_path:
        raise CliUsageError("cone requires an output file (-o <out_file>)")
    if "--outputs" not in vals:
        raise CliUsageError("cone requires --outputs")
    outs = _name_list(vals["--outputs"])
    if not outs:
        raise CliUsageError("--outputs must list at least one output")
    ofmt = vals.get("--out-format")
    if ofmt is not None:
        if ofmt == "bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        if ofmt not in ("circ", "json"):
            raise CliUsageError("--out-format must be one of circ, json, got %r" % ofmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext == ".circ":
            ofmt = "circ"
        elif ext == ".json":
            ofmt = "json"
        elif ext == ".bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r (use --out-format)"
                % ext, out_path)
    circ = load_circuit(positional[0], fmt)
    out_set = set(circ.outputs)
    for o in outs:
        if o not in out_set:
            raise UndefinedNameError("unknown output: %s" % o)
    sub = extract_cone(circ, outs)
    text = write_circ_text(sub) if ofmt == "circ" else write_json_text(sub)
    _write_file(out_path, text)
    if json_mode:
        emit_json({"ok": True, "command": "cone", "out_path": out_path})
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Bit-parallel simulation with explicit input patterns
# ---------------------------------------------------------------------------

def simulate_patterns(circ, env_in, full):
    """env_in: name -> list of patterns (LSB first). Returns env."""
    env = dict(env_in)
    amap = circ.assign_map()
    for name in topo_order(circ):
        env[name] = _sim_expr(amap[name].expr, env, circ, full)
    return env


def input_layout(circ):
    """Sorted inputs with bit offsets: first sorted input is most significant.
    Returns (list of (name, width, offset), total_bits)."""
    names = sorted(circ.inputs)
    layout = []
    off = 0
    for n in reversed(names):
        w = circ.width(n)
        layout.append((n, w, off))
        off += w
    layout.reverse()
    return layout, off


def exhaustive_env(layout, m):
    full = (1 << (1 << m)) - 1
    pats = _input_patterns(m)
    env = {}
    for n, w, off in layout:
        env[n] = pats[off:off + w]
    return env, full


def _pattern_value(bits, r):
    v = 0
    for i, b in enumerate(bits):
        if (b >> r) & 1:
            v |= 1 << i
    return v


def _max_bits_flag(vals, command):
    if "--max-input-bits" not in vals:
        raise CliUsageError("%s requires --max-input-bits N" % command)
    return _nonneg_int(vals["--max-input-bits"], "--max-input-bits")


def cmd_truth_table(args, json_mode, fmt="auto"):
    positional, vals = _parse_args(
        args, ("--max-input-bits", "--radix", "-o", "--output", "--out-format", "--mode"))
    if len(positional) < 1:
        raise CliUsageError("truth-table requires a circuit file argument")
    if len(positional) > 1:
        raise CliUsageError("truth-table takes exactly one file argument")
    limit = _max_bits_flag(vals, "truth-table")
    radix = vals.get("--radix", "bin")
    if radix not in ("bin", "hex", "dec"):
        raise CliUsageError("--radix must be one of bin, hex, dec, got %r" % radix)
    mode = vals.get("--mode", "2val")
    if mode not in ("2val", "3val"):
        raise CliUsageError("--mode must be one of 2val, 3val, got %r" % mode)
    if mode == "3val":
        raise UnsupportedFeatureError("truth-table supports only --mode 2val")
    ofmt = vals.get("--out-format")
    if ofmt is not None and ofmt not in ("csv", "json"):
        raise CliUsageError("--out-format must be one of csv, json, got %r" % ofmt)
    out_path = vals.get("-o", vals.get("--output"))
    if out_path == "":
        raise CliUsageError("-o requires a value")
    circ = load_circuit(positional[0], fmt)
    layout, m = input_layout(circ)
    if m > limit:
        raise InputLimitExceeded(
            "circuit has %d input bits, exceeding --max-input-bits %d" % (m, limit))
    env, full = exhaustive_env(layout, m)
    env = simulate_patterns(circ, env, full)
    outs = sorted(circ.outputs)
    out_bits = [(o, env[o], circ.width(o)) for o in outs]
    rows = []
    for r in range(1 << m):
        ins = [(n, format_value((r >> off) & ((1 << w) - 1), w, radix))
               for n, w, off in layout]
        ov = [(o, format_value(_pattern_value(bits, r), w, radix))
              for o, bits, w in out_bits]
        rows.append((ins, ov))

    def json_obj():
        return {
            "ok": True,
            "command": "truth-table",
            "radix": radix,
            "inputs": port_list(circ, circ.inputs),
            "outputs": port_list(circ, circ.outputs),
            "rows": [{"inputs": dict(i), "outputs": dict(o)} for i, o in rows],
        }

    def csv_text():
        lines = [",".join([n for n, _, _ in layout] + outs)]
        for i, o in rows:
            lines.append(",".join([v for _, v in i] + [v for _, v in o]))
        return "\n".join(lines) + "\n"

    file_fmt = ofmt or "csv"
    if out_path:
        if file_fmt == "json":
            _write_file(out_path, json.dumps(json_obj(), separators=(",", ":")) + "\n")
        else:
            _write_file(out_path, csv_text())
    if json_mode:
        emit_json(json_obj())
    elif not out_path:
        if file_fmt == "json":
            emit_json(json_obj())
        else:
            sys.stdout.write(csv_text())
    return EXIT_OK


# ---------------------------------------------------------------------------
# Equivalence checking
# ---------------------------------------------------------------------------

def _ports(circ, names):
    return dict((n, circ.ranges[n]) for n in names)


def cmd_equiv(args, json_mode, fmt="auto"):
    positional, vals = _parse_args(
        args, ("--max-input-bits", "--trials", "--outputs"))
    if len(positional) < 2:
        raise CliUsageError("equiv requires two circuit file arguments")
    if len(positional) > 2:
        raise CliUsageError("equiv takes exactly two file arguments")
    limit = _max_bits_flag(vals, "equiv")
    trials = 10000
    if "--trials" in vals:
        trials = _nonneg_int(vals["--trials"], "--trials")
    sel = None
    if "--outputs" in vals:
        sel = _name_list(vals["--outputs"])
        if not sel:
            raise CliUsageError("--outputs must list at least one output")
    ca = load_circuit(positional[0], fmt)
    cb = load_circuit(positional[1], fmt)
    ia, ib = _ports(ca, ca.inputs), _ports(cb, cb.inputs)
    if ia != ib:
        diff = sorted(set(ia) ^ set(ib))
        if diff:
            msg = "input ports differ: %s" % ", ".join(diff)
        else:
            msg = "input port ranges differ: %s" % ", ".join(
                sorted(n for n in ia if ia[n] != ib[n]))
        raise PortMismatchError(msg)
    oa, ob = _ports(ca, ca.outputs), _ports(cb, cb.outputs)
    if sel is None:
        if oa != ob:
            diff = sorted(set(oa) ^ set(ob))
            if diff:
                msg = "output ports differ: %s" % ", ".join(diff)
            else:
                msg = "output port ranges differ: %s" % ", ".join(
                    sorted(n for n in oa if oa[n] != ob[n]))
            raise PortMismatchError(msg)
        compared = sorted(oa)
    else:
        for o in sel:
            if o not in oa and o not in ob:
                raise UndefinedNameError("unknown output: %s" % o)
            if o not in oa or o not in ob:
                raise PortMismatchError("output %r is not present in both circuits" % o)
            if oa[o] != ob[o]:
                raise PortMismatchError("output %r has different ranges" % o)
        compared = sorted(sel)
    res = equiv_compare(ca, cb, compared, limit, trials)
    result = {"ok": True, "command": "equiv"}
    if res["equivalent"]:
        result.update({"equivalent": True, "method": res["method"],
                       "comparisons": res["comparisons"]})
        if json_mode:
            emit_json(result)
        else:
            sys.stdout.write("equivalent (%s, %d comparisons)\n"
                             % (res["method"], res["comparisons"]))
        return EXIT_OK
    cex = res["counterexample"]
    result.update({"equivalent": False, "method": res["method"],
                   "comparisons": res["comparisons"], "counterexample": cex})
    if json_mode:
        emit_json(result)
    else:
        _print_cex(res)
    return EXIT_NONEQUIV


def _print_cex(res):
    cex = res["counterexample"]
    sys.stdout.write("not equivalent (%s, %d comparisons)\n"
                     % (res["method"], res["comparisons"]))
    sys.stdout.write("counterexample:\n")
    for p in cex["inputs"]:
        sys.stdout.write("  %s=%s\n" % (p["name"], p["value"]))
    for pa, pb in zip(cex["a_outputs"], cex["b_outputs"]):
        sys.stdout.write("  %s: a=%s b=%s\n" % (pa["name"], pa["value"], pb["value"]))


def equiv_compare(ca, cb, compared, limit, trials):
    layout, m = input_layout(ca)
    if m <= limit:
        method = "exhaustive"
        count = 1 << m
        env, full = exhaustive_env(layout, m)

        def row_inputs(r):
            return dict((n, (r >> off) & ((1 << w) - 1)) for n, w, off in layout)
    else:
        method = "randomized"
        count = trials
        rng = random.Random(SEED if SEED is not None else 0)
        full = (1 << count) - 1
        env = {}
        for n, w, _ in layout:
            msb_first = [rng.getrandbits(count) if count else 0 for _ in range(w)]
            env[n] = list(reversed(msb_first))

        def row_inputs(r):
            return dict((n, _pattern_value(env[n], r)) for n, _, _ in layout)
    if count == 0:
        ea = eb = {}
        diff = 0
    else:
        ea = simulate_patterns(ca, env, full)
        eb = simulate_patterns(cb, env, full)
        diff = 0
        for o in compared:
            for x, y in zip(ea[o], eb[o]):
                diff |= x ^ y
        diff &= full
    if not diff:
        return {"equivalent": True, "method": method, "comparisons": count}
    idx = (diff & -diff).bit_length() - 1
    ins = row_inputs(idx)

    def outs_of(env_, circ):
        return [{"name": o, "msb": circ.ranges[o][0], "lsb": circ.ranges[o][1],
                 "value": format_value(_pattern_value(env_[o], idx),
                                       circ.width(o), "bin")}
                for o in compared]

    cex = {
        "inputs": [{"name": n, "msb": ca.ranges[n][0], "lsb": ca.ranges[n][1],
                    "value": format_value(ins[n], ca.width(n), "bin")}
                   for n, _, _ in layout],
        "outputs_compared": compared,
        "a_outputs": outs_of(ea, ca),
        "b_outputs": outs_of(eb, cb),
    }
    return {"equivalent": False, "method": method, "comparisons": idx + 1,
            "counterexample": cex}


# ---------------------------------------------------------------------------
# Optimizer
# ---------------------------------------------------------------------------

OPT_PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
OPT_PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce"],
    "clean": ["normalize", "constfold", "algebra", "cse", "dce"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "dce"],
}
_TRIVIAL = (Ident, Const)


def _is_call(e):
    return isinstance(e, Call) and not isinstance(e, Slice)


def _is_trivial(e):
    return isinstance(e, (Ident, Const, Slice))


def mk_const(value, width):
    return Const(value & ((1 << width) - 1), None, None, width)


def mk_call(op, args):
    e = Call(op, list(args), None, None)
    if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "EQ"):
        e.width = 1
    elif op == "CONCAT":
        e.width = sum(a.width for a in args)
    elif op in ("MUX", "ITE"):
        e.width = args[1].width
    else:
        e.width = args[0].width
    return e


def ekey(e):
    """Canonical text of expr (identical to format_expr), cached on node."""
    k = getattr(e, "_k", None)
    if k is not None:
        return k
    if isinstance(e, (Const, Ident, Slice)):
        k = format_expr(e)
    elif e.op == "CONCAT":
        k = "{" + ", ".join(ekey(a) for a in e.args) + "}"
    elif e.op in ASSOC_OPS:
        k = "%s(%s)" % (e.op, ", ".join(
            sorted(ekey(a) for a in _flatten_args(e, e.op, []))))
    else:
        k = "%s(%s)" % (e.op, ", ".join(ekey(a) for a in e.args))
    e._k = k
    return k


def _uniq(names):
    out, seen = [], set()
    for n in names:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


class Optimizer(object):
    def __init__(self, circ, fanin_limit=None):
        c = Circuit()
        c.inputs = list(circ.inputs)
        c.outputs = list(circ.outputs)
        c.wires = list(circ.wires)
        c.kind = dict(circ.kind)
        c.ranges = dict(circ.ranges)
        c.assignments = [Assignment(a.lhs, a.expr, None, None)
                         for a in circ.assignments]
        self.c = c
        self.fanin_limit = fanin_limit
        self.fresh_i = 0
        self.pending = []
        self.defs = {}

    # -- helpers ----------------------------------------------------------
    def fresh(self, width, prefix="_n"):
        while True:
            n = "%s%d" % (prefix, self.fresh_i)
            self.fresh_i += 1
            if n not in self.c.kind:
                break
        self.c.kind[n] = "wire"
        self.c.ranges[n] = (width - 1, 0)
        self.c.wires.append(n)
        return n

    def ident(self, name):
        e = Ident(name, None, None)
        e.width = self.c.width(name)
        return e

    def slice(self, name, hi, lo):
        msb, lsb = self.c.ranges[name]
        if hi == msb and lo == lsb:
            return self.ident(name)
        e = Slice(self.ident(name), hi, lo, None, None, hi == lo)
        e.width = hi - lo + 1
        return e

    def new_wire_for(self, expr):
        t = self.fresh(expr.width)
        self.pending.append(Assignment(t, expr, None, None))
        return t

    def signature(self):
        return (tuple((a.lhs, ekey(a.expr)) for a in self.c.assignments),
                tuple(self.c.wires))

    def rewrite_all(self, fn):
        self.defs = dict((a.lhs, a.expr) for a in self.c.assignments)
        self.pending = []
        out = []
        for a in self.c.assignments:
            out.append(Assignment(a.lhs, self.rewrite(a.expr, fn), None, None))
        while self.pending:
            p, self.pending = self.pending, []
            for a in p:
                out.append(Assignment(a.lhs, self.rewrite(a.expr, fn), None, None))
        self.c.assignments = out

    def rewrite(self, e, fn):
        if _is_call(e):
            args = [self.rewrite(a, fn) for a in e.args]
            if any(x is not y for x, y in zip(args, e.args)):
                e = mk_call(e.op, args)
        return fn(e)

    def run_pass(self, name):
        before = self.signature()
        getattr(self, "pass_" + name)()
        return self.signature() != before

    def resolve(self, e):
        """Look through an identifier to its defining Call (if any)."""
        if isinstance(e, Ident):
            d = self.defs.get(e.name)
            if d is not None and _is_call(d):
                return d
        return e

    # -- bit helpers ------------------------------------------------------
    def bits(self, e):
        """MSB-first list of 1-bit expressions."""
        if isinstance(e, Const):
            return [mk_const((e.value >> i) & 1, 1) for i in range(e.width - 1, -1, -1)]
        if isinstance(e, Ident):
            msb, lsb = self.c.ranges[e.name]
            return [self.slice(e.name, i, i) for i in range(msb, lsb - 1, -1)]
        if isinstance(e, Slice):
            b = e.args[0].name
            return [self.slice(b, i, i) for i in range(e.hi, e.lo - 1, -1)]
        if e.op == "CONCAT":
            out = []
            for a in e.args:
                out.extend(self.bits(a))
            return out
        return self.bits(self.ident(self.new_wire_for(e)))

    def slice_of(self, e, hi, lo):
        """Bits [hi:lo] (offsets from LSB) of a wiring expression."""
        if hi == e.width - 1 and lo == 0:
            return e
        if isinstance(e, Const):
            return mk_const(e.value >> lo, hi - lo + 1)
        if isinstance(e, Ident):
            lsb = self.c.ranges[e.name][1]
            return self.slice(e.name, lsb + hi, lsb + lo)
        if isinstance(e, Slice):
            return self.slice(e.args[0].name, e.lo + hi, e.lo + lo)
        # CONCAT
        pieces = []
        off = 0
        for a in reversed(e.args):
            a_lo, a_hi = off, off + a.width - 1
            off += a.width
            if a_hi < lo or a_lo > hi:
                continue
            pieces.append(self.slice_of(a, min(hi, a_hi) - a_lo, max(lo, a_lo) - a_lo))
        pieces.reverse()
        if len(pieces) == 1:
            return pieces[0]
        return self.fold(mk_call("CONCAT", pieces))

    # -- normalize --------------------------------------------------------
    def norm(self, e):
        if isinstance(e, Slice):
            return self.slice(e.args[0].name, e.hi, e.lo)
        if not _is_call(e):
            return e
        op, args = e.op, e.args
        if op == "BUF":
            return args[0]
        if op == "ITE":
            return mk_call("MUX", args)
        if op in ("NAND", "NOR", "XNOR"):
            base = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}[op]
            return mk_call("NOT", [self.norm(mk_call(base, args))])
        if op in ASSOC_OPS:
            flat = _flatten_args(e, op, [])
            if len(flat) == 1:
                return flat[0]
            flat.sort(key=ekey)
            return mk_call(op, flat)
        if op == "CONCAT":
            flat = []
            for a in args:
                if _is_call(a) and a.op == "CONCAT":
                    flat.extend(a.args)
                else:
                    flat.append(a)
            if len(flat) == 1:
                return flat[0]
            return mk_call("CONCAT", flat)
        if op.startswith("REDUCE_"):
            base = op[len("REDUCE_"):]
            if args[0].width == 1:
                return args[0]
            return self.norm(mk_call(base, self.bits(args[0])))
        if op == "EQ":
            x = self.norm(mk_call("XOR", args))
            if x.width == 1:
                return mk_call("NOT", [x])
            return mk_call("NOT", [self.norm(mk_call("OR", self.bits(x)))])
        return e

    def pass_normalize(self):
        self.rewrite_all(self.norm)

    # -- constant folding -------------------------------------------------
    def _is_wiring(self, e):
        if isinstance(e, (Ident, Const, Slice)):
            return True
        return (_is_call(e) and e.op == "CONCAT"
                and all(isinstance(a, (Ident, Const, Slice)) for a in e.args))

    def subst_fn(self, smap):
        memo = {}

        def resolved(n):
            if n not in memo:
                memo[n] = self.rewrite(smap[n], sub)
            return memo[n]

        def sub(e):
            if isinstance(e, Ident) and e.name in smap:
                return resolved(e.name)
            if isinstance(e, Slice) and e.args[0].name in smap:
                n = e.args[0].name
                r = resolved(n)
                lsb = self.c.ranges[n][1]
                return self.slice_of(r, e.hi - lsb, e.lo - lsb)
            return e
        return sub

    def fold(self, e):
        if not _is_call(e):
            return e
        op, args, w = e.op, e.args, e.width
        mask = (1 << w) - 1
        if all(isinstance(a, Const) for a in args):
            return mk_const(_apply_op(e, [a.value for a in args], None), w)
        if op == "NOT":
            return e
        if op in ASSOC_OPS:
            consts = [a for a in args if isinstance(a, Const)]
            rest = [a for a in args if not isinstance(a, Const)]
            if not consts:
                return e
            if op == "AND":
                c = mask
                for x in consts:
                    c &= x.value
                if c == 0:
                    return mk_const(0, w)
                keep = c != mask
            elif op == "OR":
                c = 0
                for x in consts:
                    c |= x.value
                if c == mask:
                    return mk_const(mask, w)
                keep = c != 0
            else:
                c = 0
                for x in consts:
                    c ^= x.value
                if c == mask:
                    inner = rest[0] if len(rest) == 1 else mk_call(
                        "XOR", sorted(rest, key=ekey))
                    return self.fold(mk_call("NOT", [inner]))
                keep = c != 0
            if keep:
                rest.append(mk_const(c, w))
            if len(rest) == 1:
                return rest[0]
            return mk_call(op, sorted(rest, key=ekey))
        if op in ("MUX", "ITE"):
            s, a, b = args
            if isinstance(s, Const):
                return a if s.value else b
            if ekey(a) == ekey(b):
                return a
            if w == 1:
                if isinstance(a, Const) and isinstance(b, Const):
                    return s if a.value else mk_call("NOT", [s])
                if isinstance(b, Const):
                    return (self.norm(mk_call("OR", [mk_call("NOT", [s]), a]))
                            if b.value else self.norm(mk_call("AND", [s, a])))
                if isinstance(a, Const):
                    return (self.norm(mk_call("OR", [s, b])) if a.value
                            else self.norm(mk_call("AND", [mk_call("NOT", [s]), b])))
            return e
        if op == "CONCAT":
            merged = []
            for a in args:
                if merged:
                    p = merged[-1]
                    if isinstance(p, Const) and isinstance(a, Const):
                        merged[-1] = mk_const((p.value << a.width) | a.value,
                                              p.width + a.width)
                        continue
                    pb = self._slice_parts(p)
                    ab = self._slice_parts(a)
                    if pb and ab and pb[0] == ab[0] and pb[2] == ab[1] + 1:
                        merged[-1] = self.slice(pb[0], pb[1], ab[2])
                        continue
                merged.append(a)
            if len(merged) == 1:
                return merged[0]
            if len(merged) != len(args):
                return mk_call("CONCAT", merged)
            return e
        return e

    def _slice_parts(self, e):
        if isinstance(e, Ident):
            msb, lsb = self.c.ranges[e.name]
            return (e.name, msb, lsb)
        if isinstance(e, Slice):
            return (e.args[0].name, e.hi, e.lo)
        return None

    def copy_map(self):
        smap = {}
        for a in self.c.assignments:
            if self._is_wiring(a.expr):
                smap[a.lhs] = a.expr
        return smap

    def pass_constfold(self):
        self.coalesce_outputs()
        sub = self.subst_fn(self.copy_map())
        self.rewrite_all(lambda e: self.fold(sub(e)))

    def coalesce_outputs(self):
        """Output y = w (w an internal wire): move w's logic into y."""
        c = self.c
        amap = c.assign_map()
        moved = {}
        for a in c.assignments:
            e = a.expr
            if (c.kind[a.lhs] == "output" and isinstance(e, Ident)
                    and c.kind.get(e.name) == "wire" and e.name not in moved
                    and c.ranges[e.name] == c.ranges[a.lhs]):
                moved[e.name] = a.lhs
        if not moved:
            return
        new = []
        for a in c.assignments:
            if a.lhs in moved:
                continue
            if a.lhs in moved.values() and isinstance(a.expr, Ident) \
                    and moved.get(a.expr.name) == a.lhs:
                new.append(Assignment(a.lhs, amap[a.expr.name].expr, None, None))
            else:
                new.append(a)
        c.assignments = new
        c.wires = [w for w in c.wires if w not in moved]
        smap = dict((w, self.ident(y)) for w, y in moved.items())
        self.rewrite_all(self.subst_fn(smap))
        for w in moved:
            del c.kind[w]
            del c.ranges[w]

    # -- algebra ----------------------------------------------------------
    def _neg_inner(self, e):
        r = self.resolve(e)
        if _is_call(r) and r.op == "NOT":
            return r.args[0]
        return None

    def alg(self, e):
        if not _is_call(e):
            return e
        op = e.op
        if op == "NOT":
            inner = self._neg_inner(e.args[0])
            if inner is not None:
                return inner
            return self.fold(e)
        if op in ("MUX", "ITE"):
            s, a, b = e.args
            if ekey(a) == ekey(b):
                return a
            inner = self._neg_inner(s)
            if inner is not None and inner.width == 1:
                return self.fold(mk_call(op, [inner, b, a]))
            return self.fold(e)
        if op not in ASSOC_OPS:
            return self.fold(e)
        w = e.width
        args = _flatten_args(e, op, [])
        keys = [ekey(a) for a in args]
        if op == "XOR":
            counts = {}
            for k in keys:
                counts[k] = counts.get(k, 0) + 1
            out, seen = [], set()
            for a, k in zip(args, keys):
                if k in seen:
                    continue
                seen.add(k)
                if counts[k] % 2:
                    out.append(a)
            # x ^ NOT(x) = ones
            okeys = [ekey(a) for a in out]
            final, removed, extra = [], set(), 0
            for i, a in enumerate(out):
                if i in removed:
                    continue
                inner = self._neg_inner(a)
                j = None
                if inner is not None:
                    ik = ekey(inner)
                    for jj, k in enumerate(okeys):
                        if jj != i and jj not in removed and k == ik:
                            j = jj
                            break
                if j is not None:
                    removed.add(i)
                    removed.add(j)
                    extra ^= (1 << w) - 1
                else:
                    final.append((i, a))
            args = [a for i, a in final if i not in removed]
            if extra:
                args.append(mk_const(extra, w))
            if not args:
                return mk_const(0, w)
        else:
            uniq, seen = [], set()
            for a, k in zip(args, keys):
                if k not in seen:
                    seen.add(k)
                    uniq.append(a)
            args = uniq
            keyset = set(ekey(a) for a in args)
            for a in args:
                inner = self._neg_inner(a)
                if inner is not None and ekey(inner) in keyset:
                    return mk_const(0 if op == "AND" else (1 << w) - 1, w)
            # absorption: AND(x, OR(x, ...)) = x ; OR(x, AND(x, ...)) = x
            dual = "OR" if op == "AND" else "AND"
            kept = list(args)
            for a in list(args):
                r = self.resolve(a)
                if not (_is_call(r) and r.op == dual):
                    continue
                inner_keys = set(ekey(x) for x in _flatten_args(r, dual, []))
                others = [ekey(x) for x in kept if x is not a]
                if any(k in inner_keys for k in others):
                    kept = [x for x in kept if x is not a]
            # subsumption: AND(x, w) with w = AND(x, ...) -> AND(w)
            for a in list(args):
                if not isinstance(a, Ident):
                    continue
                r = self.resolve(a)
                if not (_is_call(r) and r.op == op):
                    continue
                inner_keys = set(ekey(x) for x in _flatten_args(r, op, []))
                kept = [x for x in kept if x is a or ekey(x) not in inner_keys
                        or not any(y is a for y in kept)]
            args = kept
        if len(args) == 1:
            return args[0]
        return self.fold(mk_call(op, sorted(args, key=ekey)))

    def pass_algebra(self):
        self.rewrite_all(self.alg)

    # -- CSE ----------------------------------------------------------------
    def pass_cse(self):
        self._cse_merge()
        self._cse_replace()
        self._cse_merge()

    def _cse_merge(self):
        c = self.c
        amap = c.assign_map()
        order = topo_order(c)
        groups = {}
        gorder = []
        for n in order:
            e = amap[n].expr
            if _is_trivial(e):
                continue
            k = ekey(e)
            if k not in groups:
                groups[k] = []
                gorder.append(k)
            groups[k].append(n)
        smap = {}
        out_copy = {}
        for k in gorder:
            members = groups[k]
            if len(members) < 2:
                continue
            outs = [m for m in members if c.kind[m] == "output"]
            rep = outs[0] if outs else members[0]
            for m in members:
                if m == rep:
                    continue
                if c.kind[m] == "output":
                    out_copy[m] = rep
                else:
                    smap[m] = self.ident(rep)
        if smap or out_copy:
            new = []
            for a in c.assignments:
                if a.lhs in smap:
                    continue
                if a.lhs in out_copy:
                    new.append(Assignment(a.lhs, self.ident(out_copy[a.lhs]), None, None))
                else:
                    new.append(a)
            c.assignments = new
            c.wires = [w for w in c.wires if w not in smap]
            sub = self.subst_fn(smap)
            self.rewrite_all(sub)

    def _cse_replace(self):
        """Replace sub-expressions equal to another assignment's RHS."""
        c = self.c
        table = {}
        for a in c.assignments:
            if not _is_trivial(a.expr):
                table.setdefault(ekey(a.expr), a.lhs)
        if not table:
            return
        new = []
        for a in c.assignments:
            new.append(Assignment(a.lhs, self._cse_sub(a.expr, table, a.lhs, True),
                                  None, None))
        c.assignments = new

    def _cse_sub(self, e, table, lhs, root):
        if not _is_call(e):
            return e
        if not root:
            n = table.get(ekey(e))
            if n is not None and n != lhs:
                return self.ident(n)
        args = [self._cse_sub(a, table, lhs, False) for a in e.args]
        if any(x is not y for x, y in zip(args, e.args)):
            return mk_call(e.op, args)
        return e

    # -- DCE ----------------------------------------------------------------
    def pass_dce(self):
        c = self.c
        live = fanin_cone(c, c.outputs)
        c.assignments = [a for a in c.assignments if a.lhs in live]
        dead = [w for w in c.wires if w not in live]
        c.wires = [w for w in c.wires if w in live]
        for w in dead:
            del c.kind[w]
            del c.ranges[w]

    # -- fanin --------------------------------------------------------------
    def fan(self, e):
        k = self.fanin_limit
        if not (_is_call(e) and e.op in ASSOC_OPS):
            return e
        args = _flatten_args(e, e.op, [])
        if len(args) <= k:
            return e
        args.sort(key=ekey)
        while len(args) > k:
            nxt = []
            for i in range(0, len(args), k):
                chunk = args[i:i + k]
                if len(chunk) == 1:
                    nxt.append(chunk[0])
                else:
                    t = self.fresh(e.width)
                    self.pending.append(
                        Assignment(t, mk_call(e.op, chunk), None, None))
                    nxt.append(self.ident(t))
            args = sorted(nxt, key=ekey)
        return mk_call(e.op, args)

    def pass_fanin(self):
        if self.fanin_limit is None:
            return
        self.rewrite_all(self.fan)

    # -- BENCH lowering -----------------------------------------------------
    def lower_bench(self):
        """Rewrite into one scalar gate per assignment using BENCH operators."""
        self.rewrite_all(self.norm)
        self.rewrite_all(self.fold)
        c = self.c
        memo = {}
        consts = {}
        out = []

        def const_gate(v):
            if not c.inputs:
                raise UnsupportedFeatureError(
                    "BENCH format cannot express constants in a circuit without inputs")
            x = self.ident(sorted(c.inputs)[0])
            nx = self.ident(arg_name(mk_call("NOT", [x])))
            return mk_call("OR" if v else "AND", sorted([x, nx], key=ekey))

        def arg_name(e):
            if isinstance(e, Ident):
                return e.name
            if isinstance(e, Slice):
                return e.args[0].name
            if isinstance(e, Const):
                if e.value not in consts:
                    g = const_gate(e.value)
                    t = self.fresh(1)
                    out.append(Assignment(t, g, None, None))
                    consts[e.value] = t
                return consts[e.value]
            g = gate(e)
            k = ekey(g)
            if k not in memo:
                t = self.fresh(1)
                out.append(Assignment(t, g, None, None))
                memo[k] = t
            return memo[k]

        def gate(e):
            if isinstance(e, (Ident, Slice)):
                return mk_call("BUF", [self.ident(arg_name(e))])
            if isinstance(e, Const):
                return const_gate(e.value)
            op = e.op
            if op in ("MUX", "ITE"):
                s, a, b = e.args
                ns = mk_call("NOT", [s])
                x = self.ident(arg_name(mk_call("AND", [s, a])))
                y = self.ident(arg_name(mk_call("AND", [ns, b])))
                return mk_call("OR", sorted([x, y], key=ekey))
            if op == "CONCAT" and len(e.args) == 1:
                return gate(e.args[0])
            if op in ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"):
                names = _uniq([arg_name(a) for a in e.args]) \
                    if op in ("AND", "OR") else [arg_name(a) for a in e.args]
                if op in ("AND", "OR") and len(names) == 1:
                    return mk_call("BUF", [self.ident(names[0])])
                args = [self.ident(n) for n in names]
                if op in ASSOC_OPS:
                    args.sort(key=ekey)
                return mk_call(op, args)
            raise UnsupportedFeatureError(
                "operator %s cannot be expressed in BENCH format" % op)

        for a in list(c.assignments):
            out.append(Assignment(a.lhs, gate(a.expr), None, None))
        c.assignments = out

    # -- renaming -------------------------------------------------------------
    def compact_rename(self, ordered):
        c = self.c
        taken = set(c.inputs) | set(c.outputs)
        rmap = {}
        i = 0
        for a in ordered:
            if c.kind[a.lhs] != "wire":
                continue
            while "n%d" % i in taken:
                i += 1
            rmap[a.lhs] = "n%d" % i
            i += 1
        ranges = dict(c.ranges)
        for old, new in rmap.items():
            del c.kind[old]
            del c.ranges[old]
        for old, new in rmap.items():
            c.kind[new] = "wire"
            c.ranges[new] = ranges[old]
        c.wires = [rmap.get(w, w) for w in c.wires]

        def ren(e):
            if isinstance(e, Slice):
                n = e.args[0].name
                if n in rmap:
                    return self.slice(rmap[n], e.hi, e.lo)
                return e
            if isinstance(e, Ident) and e.name in rmap:
                return self.ident(rmap[e.name])
            return e
        return [Assignment(rmap.get(a.lhs, a.lhs), self.rewrite(a.expr, ren), None, None)
                for a in ordered]


def write_bench_text(circ, ordered):
    lines = ["INPUT(%s)" % n for n in sorted(circ.inputs)]
    lines += ["OUTPUT(%s)" % n for n in sorted(circ.outputs)]
    for a in ordered:
        e = a.expr
        names = [x.name for x in e.args]
        if e.op in ASSOC_OPS:
            names.sort()
        lines.append("%s = %s(%s)" % (a.lhs, e.op, ",".join(names)))
    return "\n".join(lines) + "\n"


def _parse_text(text, fmt, path):
    if fmt == "json":
        circ = parse_json_circuit(text, path)
    elif fmt == "bench":
        circ = parse_bench(text, path)
    else:
        circ = parse_circ(text, path)
    validate_circuit(circ, path)
    return circ


def cmd_opt(args, json_mode, fmt="auto"):
    positional, vals = _parse_args(
        args, ("-o", "--output", "--out-format", "--pipeline", "--passes",
               "--max-iters", "--fanin-limit", "--rename", "--max-input-bits",
               "--trials", "--report"),
        ("--verify",))
    if len(positional) < 1:
        raise CliUsageError("opt requires a circuit file argument")
    if len(positional) > 1:
        raise CliUsageError("opt takes exactly one file argument")
    out_path = vals.get("-o", vals.get("--output"))
    if not out_path:
        raise CliUsageError("opt requires an output file (-o <out_file>)")
    ofmt = vals.get("--out-format")
    if ofmt is not None:
        if ofmt not in ("circ", "json", "bench"):
            raise CliUsageError("--out-format must be one of circ, json, bench, got %r"
                                % ofmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext not in _EXT_FORMATS:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r (use --out-format)"
                % ext, out_path)
        ofmt = _EXT_FORMATS[ext]
    pipeline = vals.get("--pipeline", "default")
    if pipeline not in OPT_PIPELINES:
        raise CliUsageError("--pipeline must be one of default, clean, area, depth, got %r"
                            % pipeline)
    if "--passes" in vals:
        passes = [p.strip() for p in vals["--passes"].split(",") if p.strip()]
        if not passes:
            raise CliUsageError("--passes must list at least one pass")
        for p in passes:
            if p not in OPT_PASSES:
                raise CliUsageError("unknown pass %r (expected one of %s)"
                                    % (p, ", ".join(OPT_PASSES)))
    else:
        passes = list(OPT_PIPELINES[pipeline])
    max_iters = 6
    if "--max-iters" in vals:
        max_iters = _nonneg_int(vals["--max-iters"], "--max-iters")
    fl = vals.get("--fanin-limit", "none")
    if fl not in ("none", "2", "3", "4"):
        raise CliUsageError("--fanin-limit must be one of none, 2, 3, 4, got %r" % fl)
    fanin_limit = None if fl == "none" else int(fl)
    rename = vals.get("--rename", "keep")
    if rename not in ("keep", "compact"):
        raise CliUsageError("--rename must be one of keep, compact, got %r" % rename)
    verify = vals.get("--verify", False)
    limit = trials = None
    if verify:
        limit = _max_bits_flag(vals, "opt --verify")
        trials = 10000
        if "--trials" in vals:
            trials = _nonneg_int(vals["--trials"], "--trials")
    else:
        if "--max-input-bits" in vals:
            _nonneg_int(vals["--max-input-bits"], "--max-input-bits")
        if "--trials" in vals:
            _nonneg_int(vals["--trials"], "--trials")
    report_path = vals.get("--report")
    if report_path == "":
        raise CliUsageError("--report requires a value")

    circ = load_circuit(positional[0], fmt)
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, 20000))
    opt = Optimizer(circ, fanin_limit)
    log = []
    for _ in range(max_iters):
        any_changed = False
        for p in passes:
            ch = opt.run_pass(p)
            log.append({"name": p, "changed": ch})
            any_changed = any_changed or ch
        if not any_changed:
            break
    if fanin_limit is not None:
        opt.pass_fanin()
        if "cse" in passes:
            opt.pass_cse()
        if "dce" in passes:
            opt.pass_dce()
    c = opt.c
    if ofmt == "bench":
        for n in c.inputs + c.outputs + c.wires:
            if c.width(n) != 1:
                raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
        opt.lower_bench()
        opt.pass_dce()
    ordered = canonical_order(c.assignments)
    if rename == "compact":
        ordered = opt.compact_rename(ordered)
        c.assignments = ordered
    if ofmt == "bench":
        text = write_bench_text(c, ordered)
    elif ofmt == "json":
        text = write_json_text(c, ordered)
    else:
        text = write_circ_text(c, ordered)
    try:
        out_circ = _parse_text(text, ofmt, out_path)
    except CircoptError as e:
        raise CircoptError("optimizer produced an invalid circuit: %s" % e.message)
    _write_file(out_path, text)
    if report_path:
        report = {
            "input_stats": circuit_stats(circ),
            "output_stats": circuit_stats(out_circ),
            "passes": log,
        }
        _write_file(report_path, json.dumps(report, indent=2) + "\n")
    if verify:
        res = equiv_compare(circ, out_circ, sorted(circ.outputs), limit, trials)
        if not res["equivalent"]:
            if json_mode:
                emit_json({"ok": True, "command": "opt", "equivalent": False,
                           "counterexample": res["counterexample"]})
            else:
                _print_cex(res)
            return EXIT_NONEQUIV
    result = {"ok": True, "command": "opt", "out_path": out_path}
    if report_path:
        result["report_path"] = report_path
    if json_mode:
        emit_json(result)
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


COMMAND_FUNCS = {"check": cmd_check, "eval": cmd_eval, "stats": cmd_stats,
                 "lint": cmd_lint, "dot": cmd_dot, "cone": cmd_cone,
                 "truth-table": cmd_truth_table, "equiv": cmd_equiv,
                 "opt": cmd_opt}

SEED = None


def _extract_seed(argv):
    seed = None
    out = []
    err = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--seed" or a.startswith("--seed="):
            if a == "--seed":
                if i + 1 >= len(argv):
                    err = err or CliUsageError("--seed requires a value")
                    i += 1
                    continue
                v = argv[i + 1]
                i += 2
            else:
                v = a[len("--seed="):]
                i += 1
            vs = v.strip()
            if not vs.isdigit() or not vs.isascii():
                err = err or CliUsageError(
                    "--seed must be a non-negative integer, got %r" % v)
            else:
                seed = int(vs)
            continue
        out.append(a)
        i += 1
    return seed, out, err


def _extract_format(argv):
    """Remove --format flags from argv. Returns (fmt, new_argv, error)."""
    fmt = "auto"
    out = []
    err = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--format" or a.startswith("--format="):
            if a == "--format":
                if i + 1 >= len(argv):
                    err = err or CliUsageError("--format requires a value")
                    i += 1
                    continue
                v = argv[i + 1]
                i += 2
            else:
                v = a[len("--format="):]
                i += 1
            if v not in FORMATS:
                err = err or CliUsageError(
                    "--format must be one of auto, circ, json, bench, got %r" % v)
            else:
                fmt = v
            continue
        out.append(a)
        i += 1
    return fmt, out, err


def main(argv):
    json_mode = "--json" in argv
    global SEED
    fmt, argv, fmt_err = _extract_format(argv)
    SEED, argv, seed_err = _extract_seed(argv)
    fmt_err = fmt_err or seed_err
    want_help = "--help" in argv or "-h" in argv
    want_version = "--version" in argv
    command = "__cli__"
    try:
        if want_help:
            sys.stdout.write(HELP_TEXT)
            return EXIT_OK
        if fmt_err is not None:
            for a in argv:
                if a in COMMAND_FUNCS:
                    command = a
                    break
            raise fmt_err
        positional = []
        unknown_flags = []
        for a in argv:
            if a in ("--json", "--version"):
                continue
            if a.startswith("-") and a != "-":
                unknown_flags.append(a)
            else:
                positional.append(a)
        if want_version and not positional:
            if unknown_flags:
                raise CliUsageError("unknown flag: %s" % unknown_flags[0])
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK
        if not positional:
            if unknown_flags:
                raise CliUsageError("unknown flag: %s" % unknown_flags[0])
            raise CliUsageError("no command given (try --help)")
        cmd = positional[0]
        if cmd not in COMMAND_FUNCS:
            raise CliUsageError("unknown command: %s" % cmd)
        command = cmd
        if want_version:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK
        idx = argv.index(cmd)
        rest = [a for a in argv[:idx] + argv[idx + 1:] if a != "--json"]
        return COMMAND_FUNCS[cmd](rest, json_mode, fmt)
    except CircoptError as e:
        return report_error(e, command, json_mode)
    except Exception as e:  # pragma: no cover - safety net
        err = CircoptError("internal error: %s: %s" % (type(e).__name__, e))
        return report_error(err, command, json_mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
