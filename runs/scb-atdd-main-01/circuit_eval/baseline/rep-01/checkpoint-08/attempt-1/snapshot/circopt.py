#!/usr/bin/env python3
"""circopt - combinational circuit tool."""
from __future__ import annotations

import json
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4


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


def _mk(name, code):
    cls = type(name, (CircError,), {"type_name": name, "exit_code": code})
    return cls


CliUsageError = _mk("CliUsageError", EXIT_USAGE)
FileNotFoundErr = _mk("FileNotFoundError", EXIT_USAGE)
CircParseError = _mk("CircParseError", EXIT_PARSE)
DeclarationAfterAssignmentError = _mk("DeclarationAfterAssignmentError", EXIT_VALIDATION)
DuplicateNameError = _mk("DuplicateNameError", EXIT_VALIDATION)
UndefinedNameError = _mk("UndefinedNameError", EXIT_VALIDATION)
UnassignedSignalError = _mk("UnassignedSignalError", EXIT_VALIDATION)
InputAssignmentError = _mk("InputAssignmentError", EXIT_VALIDATION)
MultipleAssignmentError = _mk("MultipleAssignmentError", EXIT_VALIDATION)
ArityError = _mk("ArityError", EXIT_VALIDATION)
CycleError = _mk("CycleError", EXIT_VALIDATION)
MissingInputError = _mk("MissingInputError", EXIT_USAGE)
UnknownInputError = _mk("UnknownInputError", EXIT_USAGE)
InputValueParseError = _mk("InputValueParseError", EXIT_PARSE)
WidthMismatchError = _mk("WidthMismatchError", EXIT_VALIDATION)
IndexOutOfBoundsError = _mk("IndexOutOfBoundsError", EXIT_VALIDATION)
InputWidthMismatchError = _mk("InputWidthMismatchError", EXIT_VALIDATION)
RadixNotAllowedIn3ValError = _mk("RadixNotAllowedIn3ValError", EXIT_USAGE)
UnknownInputFormatError = _mk("UnknownInputFormatError", EXIT_USAGE)
JsonParseError = _mk("JsonParseError", EXIT_PARSE)
JsonSchemaError = _mk("JsonSchemaError", EXIT_VALIDATION)
BenchParseError = _mk("BenchParseError", EXIT_PARSE)
RedefinitionError = _mk("RedefinitionError", EXIT_VALIDATION)
UnknownOutputFormatError = _mk("UnknownOutputFormatError", EXIT_USAGE)
UnsupportedFeatureError = _mk("UnsupportedFeatureError", EXIT_USAGE)
InputLimitExceeded = _mk("InputLimitExceeded", EXIT_USAGE)
PortMismatchError = _mk("PortMismatchError", EXIT_VALIDATION)

EXIT_NOT_EQUIV = 10


# ---------------------------------------------------------------------------
# Circuit model
# ---------------------------------------------------------------------------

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

KEYWORDS = {"input", "output", "wire"}


class Expr:
    pass


class Ident(Expr):
    def __init__(self, name, line, col):
        self.name, self.line, self.col = name, line, col


class Slice(Ident):
    """Bit index / slice of a declared signal: name[hi:lo] (index has hi == lo)."""

    def __init__(self, name, hi, lo, is_index, line, col):
        Ident.__init__(self, name, line, col)
        self.hi, self.lo, self.is_index = hi, lo, is_index


class Const(Expr):
    def __init__(self, value, line, col, width=1):
        self.value, self.line, self.col = value, line, col
        self.width = width


class Concat(Expr):
    def __init__(self, args, line, col):
        self.args, self.line, self.col = args, line, col


class Call(Expr):
    def __init__(self, op, args, line, col):
        self.op, self.args, self.line, self.col = op, args, line, col


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.ranges = {}  # name -> (msb, lsb)
        self.assigns = {}  # name -> Expr
        self.assign_order = []


# ---------------------------------------------------------------------------
# Lexer / parser
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_ident_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def parse_literal(text):
    """Parse a literal token. Returns (value, width). Raises ValueError(msg)."""
    t = text
    if "'" in t:
        size_s, _, rest = t.partition("'")
        size_s = size_s.replace("_", "")
        if not size_s.isdigit():
            raise ValueError("invalid size in sized literal '%s'" % text)
        width = int(size_s)
        if width < 1:
            raise ValueError("sized literal '%s' must have width >= 1" % text)
        if not rest:
            raise ValueError("missing base in sized literal '%s'" % text)
        base_c = rest[0].lower()
        digits = rest[1:].replace("_", "")
        bases = {"b": (2, "01"), "h": (16, "0123456789abcdef"), "d": (10, "0123456789")}
        if base_c not in bases:
            raise ValueError("invalid base '%s' in sized literal '%s'" % (rest[0], text))
        base, allowed = bases[base_c]
        if not digits:
            raise ValueError("sized literal '%s' has no digits" % text)
        for ch in digits.lower():
            if ch not in allowed:
                raise ValueError("invalid digit '%s' in literal '%s'" % (ch, text))
        value = int(digits, base)
        if value >= (1 << width):
            raise ValueError("value %d of literal '%s' does not fit in width %d"
                             % (value, text, width))
        return value, width
    low = t.lower()
    if low.startswith("0b") or low.startswith("0x"):
        digits = t[2:].replace("_", "")
        if not digits:
            raise ValueError("literal '%s' has no digits after prefix" % text)
        if low.startswith("0b"):
            allowed, base, per = "01", 2, 1
        else:
            allowed, base, per = "0123456789abcdef", 16, 4
        for ch in digits.lower():
            if ch not in allowed:
                raise ValueError("invalid digit '%s' in literal '%s'" % (ch, text))
        return int(digits, base), per * len(digits)
    if t in ("0", "1"):
        return int(t), 1
    raise ValueError("invalid literal '%s'" % text)


def tokenize_line(text, lineno, path):
    """Return list of (kind, value, col). Kinds: id, num, and punctuation."""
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
        col = i + 1
        if _is_ident_start(c):
            j = i
            while j < n and _is_ident_char(text[j]):
                j += 1
            toks.append(("id", text[i:j], col))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and (_is_ident_char(text[j]) or text[j] == "'"):
                j += 1
            toks.append(("num", text[i:j], col))
            i = j
            continue
        if c in "(),=[]{}:":
            toks.append((c, c, col))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, col)
    return toks


def _parse_index_int(tok, path, lineno):
    kind, val, col = tok
    if kind != "num" or not val.isdigit():
        raise CircParseError("expected non-negative integer, found '%s'" % val,
                             path, lineno, col)
    return int(val)


class _ExprParser:
    def __init__(self, toks, pos, lineno, path, eol_col):
        self.toks = toks
        self.pos = pos
        self.lineno = lineno
        self.path = path
        self.eol_col = eol_col

    def err(self, msg, col=None):
        if col is None:
            col = self.eol_col
        raise CircParseError(msg, self.path, self.lineno, col)

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def next(self):
        t = self.peek()
        if t is None:
            self.err("unexpected end of line")
        self.pos += 1
        return t

    def expect(self, kind):
        t = self.peek()
        if t is None:
            self.err("expected '%s' but reached end of line" % kind)
        if t[0] != kind:
            self.err("expected '%s' but found '%s'" % (kind, t[1]), t[2])
        self.pos += 1
        return t

    def parse_list(self, close):
        args = []
        t2 = self.peek()
        if t2 is not None and t2[0] == close:
            self.pos += 1
            return args
        while True:
            args.append(self.parse_expr())
            t2 = self.peek()
            if t2 is None:
                self.err("expected ',' or '%s' but reached end of line" % close)
            if t2[0] == ",":
                self.pos += 1
                continue
            if t2[0] == close:
                self.pos += 1
                break
            self.err("expected ',' or '%s' but found '%s'" % (close, t2[1]), t2[2])
        return args

    def parse_expr(self):
        t = self.next()
        kind, val, col = t
        if kind == "num":
            try:
                value, width = parse_literal(val)
            except ValueError as e:
                self.err(str(e), col)
            return Const(value, self.lineno, col, width)
        if kind == "{":
            args = self.parse_list("}")
            if not args:
                self.err("empty concatenation '{}'", col)
            return Concat(args, self.lineno, col)
        if kind == "id":
            nxt = self.peek()
            if nxt is not None and nxt[0] == "(":
                op = val.upper()
                if op not in OPERATORS:
                    self.err("unknown operator '%s'" % val, col)
                self.pos += 1  # consume '('
                args = self.parse_list(")")
                return Call(op, args, self.lineno, col)
            if val == "X" or val == "x":
                self.err("literal X value is not allowed in .circ files", col)
            if val.lower() in KEYWORDS:
                self.err("keyword '%s' cannot be used in an expression" % val, col)
            if nxt is not None and nxt[0] == "[":
                self.pos += 1
                hi = _parse_index_int(self.next(), self.path, self.lineno)
                t3 = self.peek()
                if t3 is not None and t3[0] == ":":
                    self.pos += 1
                    lo = _parse_index_int(self.next(), self.path, self.lineno)
                    self.expect("]")
                    return Slice(val, hi, lo, False, self.lineno, col)
                self.expect("]")
                return Slice(val, hi, hi, True, self.lineno, col)
            return Ident(val, self.lineno, col)
        self.err("unexpected token '%s'" % val, col)


def _parse_decl(toks, kind, path, lineno):
    """Parse declaration items after the keyword. Returns [(name, col, msb, lsb)]."""
    items = []
    i = 1
    n = len(toks)
    while i < n:
        t = toks[i]
        if t[0] == ",":
            i += 1
            continue
        if t[0] != "id":
            raise CircParseError(
                "expected identifier in %s declaration, found '%s'" % (kind, t[1]),
                path, lineno, t[2])
        if t[1].lower() in KEYWORDS:
            raise CircParseError(
                "keyword '%s' cannot be used as a signal name" % t[1], path, lineno, t[2])
        i += 1
        msb = lsb = 0
        if i < n and toks[i][0] == "[":
            seq = toks[i:i + 5]
            if (len(seq) < 5 or seq[2][0] != ":" or seq[4][0] != "]"):
                bad = seq[-1] if seq else toks[i]
                raise CircParseError("malformed range in declaration of '%s' "
                                     "(expected [msb:lsb])" % t[1], path, lineno, bad[2])
            msb = _parse_index_int(seq[1], path, lineno)
            lsb = _parse_index_int(seq[3], path, lineno)
            if msb < lsb:
                raise CircParseError("invalid range [%d:%d] for '%s' (msb must be >= lsb)"
                                     % (msb, lsb, t[1]), path, lineno, seq[0][2])
            i += 5
        items.append((t[1], t[2], msb, lsb))
    return items


def parse_circ(text, path):
    circ = Circuit()
    declared = {}  # name -> kind
    deferred = []  # semantic errors in order of appearance
    seen_assignment = False

    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        line = raw.rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize_line(line, lineno, path)
        if not toks:
            continue
        eol_col = max(1, len(line.split("#", 1)[0].rstrip()))
        first = toks[0]
        if first[0] == "id" and first[1].lower() in KEYWORDS and not (
                len(toks) > 1 and toks[1][0] == "="):
            kind = first[1].lower()
            names = _parse_decl(toks, kind, path, lineno)
            if not names:
                raise CircParseError("empty %s declaration" % kind, path, lineno, eol_col)
            if seen_assignment:
                deferred.append(DeclarationAfterAssignmentError(
                    "%s declaration after assignment" % kind, path, lineno, first[2]))
            for name, col, msb, lsb in names:
                if name in declared:
                    deferred.append(DuplicateNameError(
                        "duplicate name '%s' (already declared as %s)" % (name, declared[name]),
                        path, lineno, col))
                    continue
                declared[name] = kind
                circ.ranges[name] = (msb, lsb)
                {"input": circ.inputs, "output": circ.outputs, "wire": circ.wires}[kind].append(name)
            continue

        # assignment
        if first[0] != "id":
            raise CircParseError("expected declaration or assignment, found '%s'" % first[1],
                                 path, lineno, first[2])
        if len(toks) < 2 or toks[1][0] != "=":
            if len(toks) < 2:
                raise CircParseError("expected '=' after '%s'" % first[1], path, lineno, eol_col)
            raise CircParseError("expected '=' but found '%s'" % toks[1][1],
                                 path, lineno, toks[1][2])
        if first[1].lower() in KEYWORDS:
            raise CircParseError("keyword '%s' cannot be assigned" % first[1],
                                 path, lineno, first[2])
        p = _ExprParser(toks, 2, lineno, path, eol_col)
        if p.peek() is None:
            p.err("missing expression after '='")
        expr = p.parse_expr()
        if p.peek() is not None:
            t = p.peek()
            p.err("unexpected token '%s' after expression" % t[1], t[2])
        seen_assignment = True
        lhs = first[1]
        circ.assign_order.append((lhs, expr, lineno, first[2]))

    if deferred:
        raise deferred[0]
    validate(circ, declared, path)
    return circ


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _walk(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        yield e
        if isinstance(e, (Call, Concat)):
            stack.extend(reversed(e.args))


def _postorder(expr):
    """Yield nodes in post-order (children before parent), iteratively."""
    stack = [(expr, False)]
    while stack:
        e, done = stack.pop()
        if isinstance(e, (Call, Concat)) and not done:
            stack.append((e, True))
            for a in reversed(e.args):
                stack.append((a, False))
        else:
            yield e


BITWISE_OPS = {"AND", "OR", "XOR", "NAND", "NOR", "XNOR"}


def _compute_widths(expr, circ, path):
    """Assign .width to every node of expr, checking width rules."""
    for e in _postorder(expr):
        if isinstance(e, Const):
            continue
        if isinstance(e, Slice):
            msb, lsb = circ.ranges[e.name]
            w = msb - lsb + 1
            if e.is_index:
                if not (lsb <= e.hi <= msb):
                    raise IndexOutOfBoundsError(
                        "index %d out of bounds for '%s[%d:%d]' (width %d)"
                        % (e.hi, e.name, msb, lsb, w), path, e.line, e.col)
            else:
                if e.hi < e.lo:
                    raise IndexOutOfBoundsError(
                        "invalid slice [%d:%d] of '%s[%d:%d]' (width %d): hi < lo"
                        % (e.hi, e.lo, e.name, msb, lsb, w), path, e.line, e.col)
                if not (lsb <= e.lo and e.hi <= msb):
                    raise IndexOutOfBoundsError(
                        "slice [%d:%d] out of bounds for '%s[%d:%d]' (width %d)"
                        % (e.hi, e.lo, e.name, msb, lsb, w), path, e.line, e.col)
            e.width = e.hi - e.lo + 1
            e.offset = e.lo - lsb
            continue
        if isinstance(e, Ident):
            msb, lsb = circ.ranges[e.name]
            e.width = msb - lsb + 1
            continue
        if isinstance(e, Concat):
            e.width = sum(a.width for a in e.args)
            continue
        op = e.op
        ws = [a.width for a in e.args]
        if op in ("NOT", "BUF"):
            e.width = ws[0]
        elif op in BITWISE_OPS:
            for w in ws[1:]:
                if w != ws[0]:
                    raise WidthMismatchError(
                        "%s operands must have the same width (got widths %s)"
                        % (op, ", ".join(str(x) for x in ws)), path, e.line, e.col)
            e.width = ws[0]
        elif op in ("MUX", "ITE"):
            if ws[0] != 1:
                raise WidthMismatchError(
                    "%s selector must have width 1 (got width %d)" % (op, ws[0]),
                    path, e.line, e.col)
            if ws[1] != ws[2]:
                raise WidthMismatchError(
                    "%s data operands must have the same width (got widths %d and %d)"
                    % (op, ws[1], ws[2]), path, e.line, e.col)
            e.width = ws[1]
        elif op.startswith("REDUCE_"):
            if ws[0] < 1:
                raise WidthMismatchError("%s operand must have width >= 1 (got width %d)"
                                         % (op, ws[0]), path, e.line, e.col)
            e.width = 1
        elif op == "EQ":
            if ws[0] != ws[1]:
                raise WidthMismatchError(
                    "EQ operands must have the same width (got widths %d and %d)"
                    % (ws[0], ws[1]), path, e.line, e.col)
            e.width = 1
        else:  # pragma: no cover
            raise CircError("unknown operator %s" % op)
    return expr.width


def validate(circ, declared, path):
    for lhs, expr, lineno, col in circ.assign_order:
        kind = declared.get(lhs)
        if kind is None:
            raise UndefinedNameError("assignment to undeclared signal '%s'" % lhs,
                                     path, lineno, col)
        if kind == "input":
            raise InputAssignmentError("cannot assign to input '%s'" % lhs, path, lineno, col)
        if lhs in circ.assigns:
            raise MultipleAssignmentError("signal '%s' is assigned more than once" % lhs,
                                          path, lineno, col)
        circ.assigns[lhs] = expr
        for e in _walk(expr):
            if isinstance(e, Ident) and e.name not in declared:
                raise UndefinedNameError("undefined signal '%s'" % e.name, path, e.line, e.col)
            if isinstance(e, Call):
                lo, hi = OPERATORS[e.op]
                n = len(e.args)
                if n < lo or (hi is not None and n > hi):
                    if hi == lo:
                        want = "exactly %d" % lo
                    else:
                        want = "at least %d" % lo
                    raise ArityError("%s expects %s argument(s), got %d" % (e.op, want, n),
                                     path, e.line, e.col)
        w = _compute_widths(expr, circ, path)
        msb, lsb = circ.ranges[lhs]
        lw = msb - lsb + 1
        if w != lw:
            raise WidthMismatchError(
                "width mismatch in assignment to '%s': target width %d, expression width %d"
                % (lhs, lw, w), path, lineno, col)

    inputs_set = set(circ.inputs)
    for name in circ.outputs + circ.wires:
        if name not in circ.assigns and name not in inputs_set:
            raise UnassignedSignalError("signal '%s' (%s) is never assigned"
                                        % (name, declared[name]), path, None, None)

    # cycle detection (iterative DFS)
    deps = {}
    for name, expr in circ.assigns.items():
        ds = []
        seen = set()
        for e in _walk(expr):
            if isinstance(e, Ident) and e.name in circ.assigns and e.name not in seen:
                seen.add(e.name)
                ds.append(e.name)
        deps[name] = ds

    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in [n for n, _, _, _ in circ.assign_order]:
        if color[root] != WHITE:
            continue
        path_stack = [root]
        iters = [iter(deps[root])]
        color[root] = GRAY
        while iters:
            try:
                nxt = next(iters[-1])
            except StopIteration:
                color[path_stack.pop()] = BLACK
                iters.pop()
                continue
            if color[nxt] == GRAY:
                i = path_stack.index(nxt)
                cyc = path_stack[i:] + [nxt]
                raise CycleError("combinational cycle detected: " + " -> ".join(cyc),
                                 path, None, None)
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                path_stack.append(nxt)
                iters.append(iter(deps[nxt]))


# ---------------------------------------------------------------------------
# Input formats: JSON and BENCH
# ---------------------------------------------------------------------------

FORMATS = ("auto", "circ", "json", "bench")
EXTENSIONS = {".circ": "circ", ".json": "json", ".bench": "bench"}


def _is_identifier(name):
    return (isinstance(name, str) and name != "" and _is_ident_start(name[0])
            and all(_is_ident_char(c) for c in name))


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _parse_rhs(text, path, lineno, err_cls=CircParseError):
    """Parse a standalone expression string using the .circ expression grammar."""
    try:
        if "\n" in text or "\r" in text:
            raise CircParseError("expression must be on a single line", path, lineno, 1)
        toks = tokenize_line(text, lineno, path)
        eol_col = max(1, len(text.split("#", 1)[0].rstrip()))
        p = _ExprParser(toks, 0, lineno, path, eol_col)
        if p.peek() is None:
            p.err("missing expression")
        expr = p.parse_expr()
        if p.peek() is not None:
            t = p.peek()
            p.err("unexpected token '%s' after expression" % t[1], t[2])
        return expr
    except CircParseError as e:
        if err_cls is CircParseError:
            raise
        raise err_cls(e.message, e.file, e.line, e.col)


def parse_json_circuit(text, path):
    try:
        data = json.loads(text)
    except ValueError as e:
        line = getattr(e, "lineno", None)
        col = getattr(e, "colno", None)
        msg = getattr(e, "msg", str(e))
        raise JsonParseError("invalid JSON: %s" % msg, path, line, col)

    def schema(msg):
        raise JsonSchemaError(msg, path, None, None)

    if not isinstance(data, dict):
        schema("top-level JSON value must be an object")
    for key in ("format_version", "inputs", "outputs", "wires", "assignments"):
        if key not in data:
            schema("missing required field '%s'" % key)
    fv = data["format_version"]
    if not _is_int(fv) or fv != 1:
        schema("format_version must be exactly 1, got %s" % json.dumps(fv))

    circ = Circuit()
    declared = {}
    for key, kind, target in (("inputs", "input", circ.inputs),
                              ("outputs", "output", circ.outputs),
                              ("wires", "wire", circ.wires)):
        ports = data[key]
        if not isinstance(ports, list):
            schema("field '%s' must be an array" % key)
        for i, port in enumerate(ports):
            where = "%s[%d]" % (key, i)
            if not isinstance(port, dict):
                schema("%s must be an object" % where)
            for f in ("name", "msb", "lsb"):
                if f not in port:
                    schema("%s is missing required field '%s'" % (where, f))
            name, msb, lsb = port["name"], port["msb"], port["lsb"]
            if not _is_identifier(name) or name.lower() in KEYWORDS:
                schema("%s.name must be a valid identifier, got %s" % (where, json.dumps(name)))
            if not _is_int(msb) or not _is_int(lsb):
                schema("%s msb and lsb must be integers" % where)
            if lsb < 0 or msb < lsb:
                schema("%s has invalid range [%d:%d] (need msb >= lsb >= 0)"
                       % (where, msb, lsb))
            if name in declared:
                raise DuplicateNameError("duplicate name '%s' (already declared as %s)"
                                         % (name, declared[name]), path, None, None)
            declared[name] = kind
            circ.ranges[name] = (msb, lsb)
            target.append(name)

    assigns = data["assignments"]
    if not isinstance(assigns, list):
        schema("field 'assignments' must be an array")
    for i, a in enumerate(assigns):
        where = "assignments[%d]" % i
        if not isinstance(a, dict):
            schema("%s must be an object" % where)
        for f in ("lhs", "rhs"):
            if f not in a:
                schema("%s is missing required field '%s'" % (where, f))
        lhs, rhs = a["lhs"], a["rhs"]
        if not _is_identifier(lhs):
            schema("%s.lhs must be a valid identifier, got %s" % (where, json.dumps(lhs)))
        if not isinstance(rhs, str):
            schema("%s.rhs must be a string" % where)
        expr = _parse_rhs(rhs, path, None)
        circ.assign_order.append((lhs, expr, None, None))

    validate(circ, declared, path)
    return circ


BENCH_OPS = {"NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"}


def _bench_tokens(line, lineno, path):
    try:
        return tokenize_line(line, lineno, path)
    except CircParseError as e:
        raise BenchParseError(e.message, path, lineno, e.col)


def parse_bench(text, path):
    circ = Circuit()
    declared = {}  # name -> "input" | "wire"
    outputs = []  # (name, lineno, col)
    deferred = []
    for idx, raw in enumerate(text.split("\n")):
        lineno = idx + 1
        line = raw.rstrip("\r")
        code = line.split("#", 1)[0]
        if not code.strip():
            continue
        if "[" in code or "]" in code:
            col = min(c for c in (code.find("["), code.find("]")) if c >= 0) + 1
            raise BenchParseError("'[' and ']' are not allowed in BENCH identifiers "
                                  "(BENCH is scalar-only)", path, lineno, col)
        toks = _bench_tokens(code, lineno, path)
        eol_col = max(1, len(code.rstrip()))
        first = toks[0]
        if first[0] != "id":
            raise BenchParseError("expected INPUT, OUTPUT or assignment, found '%s'"
                                  % first[1], path, lineno, first[2])
        kw = first[1].upper()
        if len(toks) > 1 and toks[1][0] == "(" and kw in ("INPUT", "OUTPUT"):
            if (len(toks) != 4 or toks[2][0] != "id" or toks[3][0] != ")"):
                bad = toks[2] if len(toks) > 2 else None
                col = bad[2] if bad is not None else eol_col
                raise BenchParseError("malformed %s statement (expected %s(name))"
                                      % (kw, kw), path, lineno, col)
            name, ncol = toks[2][1], toks[2][2]
            if kw == "INPUT":
                if name in declared:
                    deferred.append(RedefinitionError(
                        "signal '%s' is defined more than once" % name, path, lineno, ncol))
                    continue
                declared[name] = "input"
                circ.inputs.append(name)
                circ.ranges[name] = (0, 0)
            else:
                if any(o[0] == name for o in outputs):
                    deferred.append(DuplicateNameError(
                        "output '%s' is declared more than once" % name, path, lineno, ncol))
                    continue
                outputs.append((name, lineno, ncol))
            continue
        if len(toks) < 2 or toks[1][0] != "=":
            if len(toks) < 2:
                raise BenchParseError("expected '=' after '%s'" % first[1],
                                      path, lineno, eol_col)
            raise BenchParseError("expected '=' but found '%s'" % toks[1][1],
                                  path, lineno, toks[1][2])
        p = _ExprParser(toks, 2, lineno, path, eol_col)
        try:
            if p.peek() is None:
                p.err("missing expression after '='")
            expr = p.parse_expr()
            if p.peek() is not None:
                t = p.peek()
                p.err("unexpected token '%s' after expression" % t[1], t[2])
        except CircParseError as e:
            raise BenchParseError(e.message, path, e.line, e.col)
        for e in _walk(expr):
            if isinstance(e, Const):
                raise BenchParseError("literals are not allowed in BENCH files",
                                      path, lineno, e.col)
            if isinstance(e, Concat):
                raise BenchParseError("concatenation is not allowed in BENCH files",
                                      path, lineno, e.col)
            if isinstance(e, Call) and e.op not in BENCH_OPS:
                raise BenchParseError("operator '%s' is not supported in BENCH files"
                                      % e.op, path, lineno, e.col)
        lhs = first[1]
        if lhs in declared:
            deferred.append(RedefinitionError(
                "signal '%s' is defined more than once" % lhs, path, lineno, first[2]))
            continue
        declared[lhs] = "wire"
        circ.wires.append(lhs)
        circ.ranges[lhs] = (0, 0)
        circ.assign_order.append((lhs, expr, lineno, first[2]))

    if deferred:
        raise deferred[0]
    for name, lineno, col in outputs:
        if name not in declared:
            raise UndefinedNameError("OUTPUT references undefined signal '%s'" % name,
                                     path, lineno, col)
        circ.outputs.append(name)
    validate(circ, declared, path)
    return circ


def get_format(opts):
    fmt = "auto"
    for flag, val in opts:
        if flag == "--format":
            if val is None:
                raise CliUsageError("--format requires a value (auto, circ, json or bench)")
            if val not in FORMATS:
                raise CliUsageError("--format expects auto, circ, json or bench, got %r" % val)
            fmt = val
    return fmt


def detect_format(path):
    import os
    ext = os.path.splitext(path)[1].lower()
    if ext in EXTENSIONS:
        return EXTENSIONS[ext]
    raise UnknownInputFormatError(
        "cannot determine input format from extension %r of '%s' (use --format)"
        % (ext, path), path, None, None)


def load_circuit(path, fmt="auto"):
    if fmt == "auto":
        fmt = detect_format(path)
    if fmt == "json":
        return parse_json_circuit(read_file(path, JsonParseError), path), fmt
    if fmt == "bench":
        return parse_bench(read_file(path, BenchParseError), path), fmt
    return parse_circ(read_file(path), path), fmt


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt.py [--help] [--version] [--json] <command> [args]

Combinational circuit tool.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout
  --seed S     Seed for randomized behavior (non-negative integer)
  --format {auto|circ|json|bench}
               Input circuit format (default: auto, by file extension)

Commands:
  check <file.circ>   Parse and validate a .circ circuit file
  stats <file> [--format F]
                      Print circuit metrics
  lint <file> [--format F] [--max-input-bits N]
                      Report warnings about potential issues
  dot <file> -o <out.dot> [--format F] [--cone out1,out2,...]
                      Export the circuit as a Graphviz DOT graph
  cone <file> -o <out> --outputs y,z [--out-format circ|json]
                      Extract the subcircuit needed for the given outputs
  truth-table <file> --max-input-bits N [--radix R] [-o out] [--out-format csv|json]
                      Print the exhaustive truth table (2val)
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z] [--seed S]
                      Check functional equivalence of two circuits
  opt <file> -o <out> [--out-format circ|json|bench] [--pipeline P] [--passes LIST]
      [--max-iters K] [--fanin-limit none|2|3|4] [--rename keep|compact]
      [--verify --max-input-bits N [--trials T]] [--report report.json]
                      Optimize the circuit
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit with the given input values

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = {"check", "eval", "stats", "lint", "dot", "cone", "truth-table", "equiv", "opt"}
VALUE_FLAGS = {"--set", "--default", "--radix", "--mode", "--format", "-o", "--output",
               "--cone", "--max-input-bits", "--seed", "--outputs", "--out-format",
               "--trials", "--pipeline", "--passes", "--max-iters", "--fanin-limit",
               "--rename", "--report"}
COMMAND_FLAGS = {"check": {"--format"},
                 "eval": {"--set", "--default", "--allow-extra", "--radix", "--mode",
                          "--format"},
                 "stats": {"--format"},
                 "lint": {"--format", "--max-input-bits"},
                 "dot": {"--format", "-o", "--output", "--cone"},
                 "cone": {"--format", "-o", "--output", "--outputs", "--out-format"},
                 "truth-table": {"--format", "--max-input-bits", "--radix", "--mode", "-o",
                                 "--output", "--out-format"},
                 "equiv": {"--format", "--max-input-bits", "--trials", "--outputs"},
                 "opt": {"--format", "-o", "--output", "--out-format", "--pipeline", "--passes",
                         "--max-iters", "--fanin-limit", "--rename", "--verify",
                         "--max-input-bits", "--trials", "--report"}}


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
        sys.stderr.write("%serror: %s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def read_file(path, decode_err=None):
    if decode_err is None:
        decode_err = CircParseError
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        raise FileNotFoundErr("file not found: %s" % path, path, None, None)
    except IsADirectoryError:
        raise FileNotFoundErr("not a file: %s" % path, path, None, None)
    except UnicodeDecodeError as e:
        raise decode_err("file is not valid UTF-8: %s" % e, path, 1, 1)
    except OSError as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path, None, None)


def sig_list(names, ranges=None):
    ranges = ranges or {}
    return [{"name": n, "msb": ranges.get(n, (0, 0))[0], "lsb": ranges.get(n, (0, 0))[1]}
            for n in sorted(names)]


def cmd_check(args, opts, json_mode):
    if len(args) != 1:
        if not args:
            raise CliUsageError("check: missing required argument <file.circ>")
        raise CliUsageError("check: unexpected extra arguments: %s" % " ".join(args[1:]))
    path = args[0]
    circ, fmt = load_circuit(path, get_format(opts))
    if json_mode:
        emit_json({
            "ok": True,
            "command": "check",
            "format": fmt,
            "inputs": sig_list(circ.inputs, circ.ranges),
            "outputs": sig_list(circ.outputs, circ.ranges),
        })
    else:
        sys.stdout.write("OK: %s\n" % path)
        sys.stdout.write("inputs: %s\n" % " ".join(sorted(circ.inputs)))
        sys.stdout.write("outputs: %s\n" % " ".join(sorted(circ.outputs)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _apply_op(e, vals):
    op = e.op
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "EQ":
        return 1 if vals[0] == vals[1] else 0
    if op.startswith("REDUCE_"):
        w = e.args[0].width
        mask = (1 << w) - 1
        v = vals[0]
        if op == "REDUCE_AND":
            return 1 if v == mask else 0
        if op == "REDUCE_OR":
            return 1 if v else 0
        return bin(v).count("1") & 1
    mask = (1 << e.width) - 1
    if op == "NOT":
        return ~vals[0] & mask
    if op == "BUF":
        return vals[0]
    if op in ("AND", "NAND"):
        r = mask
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
    if op in ("NAND", "NOR", "XNOR"):
        r = ~r & mask
    return r


def _eval_expr(expr, values):
    """Iterative post-order evaluation of an expression tree."""
    out = []
    for e in _postorder(expr):
        if isinstance(e, Const):
            out.append(e.value)
        elif isinstance(e, Slice):
            out.append((values[e.name] >> e.offset) & ((1 << e.width) - 1))
        elif isinstance(e, Ident):
            out.append(values[e.name])
        else:
            n = len(e.args)
            args = out[len(out) - n:]
            del out[len(out) - n:]
            if isinstance(e, Concat):
                r = 0
                for a, v in zip(e.args, args):
                    r = (r << a.width) | v
                out.append(r)
            else:
                out.append(_apply_op(e, args))
    return out[0]


def evaluate(circ, input_values, eval_fn=None):
    """Evaluate all assigned signals; returns dict name -> value."""
    if eval_fn is None:
        eval_fn = _eval_expr
    values = dict(input_values)
    for root in [n for n, _, _, _ in circ.assign_order]:
        stack = [root]
        while stack:
            name = stack[-1]
            if name in values:
                stack.pop()
                continue
            expr = circ.assigns[name]
            pending = [e.name for e in _walk(expr)
                       if isinstance(e, Ident) and e.name not in values]
            if pending:
                stack.extend(pending)
                continue
            values[name] = eval_fn(expr, values)
            stack.pop()
    return values


# ---------------------------------------------------------------------------
# 3-valued evaluation: values are (ones, zeros) bitmasks; X where neither set.
# ---------------------------------------------------------------------------

def _x_not(v):
    return (v[1], v[0])


def _apply_op3(e, vals):
    op = e.op
    if op in ("MUX", "ITE"):
        s1, s0 = vals[0]
        if s1 & 1:
            return vals[1]
        if s0 & 1:
            return vals[2]
        a, b = vals[1], vals[2]
        return (a[0] & b[0], a[1] & b[1])
    if op == "EQ":
        a, b = vals
        if (a[0] & b[1]) | (a[1] & b[0]):
            return (0, 1)
        mask = (1 << e.args[0].width) - 1
        if (a[0] | a[1]) == mask and (b[0] | b[1]) == mask:
            return (1, 0)
        return (0, 0)
    if op.startswith("REDUCE_"):
        mask = (1 << e.args[0].width) - 1
        ones, zeros = vals[0]
        if op == "REDUCE_AND":
            if zeros:
                return (0, 1)
            return (1, 0) if ones == mask else (0, 0)
        if op == "REDUCE_OR":
            if ones:
                return (1, 0)
            return (0, 1) if zeros == mask else (0, 0)
        if (ones | zeros) != mask:
            return (0, 0)
        p = bin(ones).count("1") & 1
        return (p, 1 - p)
    mask = (1 << e.width) - 1
    if op == "NOT":
        return _x_not(vals[0])
    if op == "BUF":
        return vals[0]
    if op in ("AND", "NAND"):
        ones, zeros = mask, 0
        for o, z in vals:
            ones &= o
            zeros |= z
    elif op in ("OR", "NOR"):
        ones, zeros = 0, mask
        for o, z in vals:
            ones |= o
            zeros &= z
    else:  # XOR / XNOR
        x = 0
        par = 0
        for o, z in vals:
            x |= mask & ~(o | z)
            par ^= o
        ones = par & ~x & mask
        zeros = ~par & ~x & mask
    r = (ones, zeros)
    if op in ("NAND", "NOR", "XNOR"):
        r = _x_not(r)
    return r


def _eval_expr3(expr, values):
    out = []
    for e in _postorder(expr):
        if isinstance(e, Const):
            m = (1 << e.width) - 1
            out.append((e.value, ~e.value & m))
        elif isinstance(e, Slice):
            m = (1 << e.width) - 1
            o, z = values[e.name]
            out.append(((o >> e.offset) & m, (z >> e.offset) & m))
        elif isinstance(e, Ident):
            out.append(values[e.name])
        else:
            n = len(e.args)
            args = out[len(out) - n:]
            del out[len(out) - n:]
            if isinstance(e, Concat):
                ro = rz = 0
                for a, (o, z) in zip(e.args, args):
                    ro = (ro << a.width) | o
                    rz = (rz << a.width) | z
                out.append((ro, rz))
            else:
                out.append(_apply_op3(e, args))
    return out[0]


def _bin_digits3(digits, text):
    """Parse binary digits possibly containing X. Returns (ones, zeros, ndigits)."""
    ones = zeros = 0
    for ch in digits:
        c = ch.lower()
        ones <<= 1
        zeros <<= 1
        if c == "1":
            ones |= 1
        elif c == "0":
            zeros |= 1
        elif c != "x":
            raise ValueError("invalid digit '%s' in literal '%s'" % (ch, text))
    return ones, zeros, len(digits)


def parse_literal3(text):
    """Parse a 3-valued runtime literal. Returns (ones, zeros, width)."""
    t = text
    if t in ("X", "x"):
        return 0, 0, 1
    low = t.lower()
    if "'" in t:
        size_s, _, rest = t.partition("'")
        if rest[:1].lower() == "b":
            size_c = size_s.replace("_", "")
            if not size_c.isdigit():
                raise ValueError("invalid size in sized literal '%s'" % text)
            width = int(size_c)
            if width < 1:
                raise ValueError("sized literal '%s' must have width >= 1" % text)
            digits = rest[1:].replace("_", "")
            if not digits:
                raise ValueError("sized literal '%s' has no digits" % text)
            ones, zeros, n = _bin_digits3(digits, text)
            sig = digits.lstrip("0")
            if len(sig) > width:
                raise ValueError("literal '%s' does not fit in width %d" % (text, width))
            m = (1 << width) - 1
            # zero-extend: higher bits beyond digits are known 0
            zeros |= m & ~((1 << n) - 1)
            return ones & m, zeros & m, width
    elif low.startswith("0b"):
        digits = t[2:].replace("_", "")
        if not digits:
            raise ValueError("literal '%s' has no digits after prefix" % text)
        ones, zeros, n = _bin_digits3(digits, text)
        return ones, zeros, n
    value, width = parse_literal(t)
    return value, ~value & ((1 << width) - 1), width


def format_value3(v, width):
    ones, zeros = v
    chars = []
    for i in range(width - 1, -1, -1):
        if (ones >> i) & 1:
            chars.append("1")
        elif (zeros >> i) & 1:
            chars.append("0")
        else:
            chars.append("X")
    s = "".join(chars)
    return s if width == 1 else "0b" + s


def parse_input_value3(text, what):
    t = text.strip()
    try:
        return parse_literal3(t)
    except ValueError as e:
        raise InputValueParseError("invalid value %r for %s: %s" % (text, what, e))


def parse_input_value(text, what):
    t = text.strip()
    try:
        return parse_literal(t)
    except ValueError as e:
        raise InputValueParseError("invalid value %r for %s: %s" % (text, what, e))


RADIXES = ("bin", "hex", "dec")


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x%0*x" % ((width + 3) // 4, value)
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0%db" % width)


def cmd_eval(args, opts, json_mode):
    if len(args) != 1:
        if not args:
            raise CliUsageError("eval: missing required argument <file.circ>")
        raise CliUsageError("eval: unexpected extra arguments: %s" % " ".join(args[1:]))
    sets = []
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    for flag, val in opts:
        if flag == "--set":
            if val is None:
                raise CliUsageError("--set requires an argument name=value")
            if "=" not in val:
                raise CliUsageError("--set expects name=value, got %r" % val)
            name, v = val.split("=", 1)
            name = name.strip()
            if not name:
                raise CliUsageError("--set expects name=value, got %r" % val)
            sets.append((name, v))
        elif flag == "--default":
            if val is None:
                raise CliUsageError("--default requires a value (0 or 1)")
            dv = val.strip()
            if dv not in ("0", "1", "X", "x"):
                raise InputValueParseError("--default expects 0 or 1, got %r" % val)
            default = dv.upper()
        elif flag == "--radix":
            if val is None:
                raise CliUsageError("--radix requires a value (bin, hex or dec)")
            if val not in RADIXES:
                raise CliUsageError("--radix expects bin, hex or dec, got %r" % val)
            radix = val
        elif flag == "--mode":
            if val is None:
                raise CliUsageError("--mode requires a value (2val or 3val)")
            if val not in ("2val", "3val"):
                raise CliUsageError("--mode expects 2val or 3val, got %r" % val)
            mode = val
        elif flag == "--format":
            pass
        elif flag == "--allow-extra":
            if val is not None:
                raise CliUsageError("--allow-extra does not take a value")
            allow_extra = True
    three = mode == "3val"
    if three and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix)
    if default == "X" and not three:
        raise InputValueParseError("--default expects 0 or 1, got %r" % "X")
    path = args[0]
    circ, _fmt = load_circuit(path, get_format(opts))
    inputs = set(circ.inputs)
    given = {}
    for name, v in sets:
        if three:
            o, z, width = parse_input_value3(v, "input '%s'" % name)
            value = (o, z)
        else:
            value, width = parse_input_value(v, "input '%s'" % name)
        if name not in inputs:
            if allow_extra:
                continue
            raise UnknownInputError("unknown input '%s'" % name)
        msb, lsb = circ.ranges[name]
        dw = msb - lsb + 1
        if width != dw:
            raise InputWidthMismatchError(
                "value %r for input '%s' has width %d, but input is declared with width %d"
                % (v, name, width, dw))
        given[name] = value
    missing = [n for n in circ.inputs if n not in given]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): %s"
                                    % ", ".join(sorted(missing)))
        for n in missing:
            msb, lsb = circ.ranges[n]
            m = (1 << (msb - lsb + 1)) - 1
            if three:
                given[n] = {"1": (m, 0), "0": (0, m), "X": (0, 0)}[default]
            else:
                given[n] = m if default == "1" else 0
    values = evaluate(circ, given, _eval_expr3 if three else None)
    outs = sorted(circ.outputs)

    def fmt(n):
        msb, lsb = circ.ranges[n]
        if three:
            return format_value3(values[n], msb - lsb + 1)
        return format_value(values[n], msb - lsb + 1, radix)

    if json_mode:
        emit_json({
            "ok": True,
            "command": "eval",
            "mode": mode,
            "radix": radix,
            "outputs": [{"name": n, "msb": circ.ranges[n][0], "lsb": circ.ranges[n][1],
                         "value": fmt(n)} for n in outs],
        })
    else:
        for n in outs:
            sys.stdout.write("%s=%s\n" % (n, fmt(n)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Analysis: stats, lint, dot
# ---------------------------------------------------------------------------

HISTOGRAM_KEYS = ["AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
                  "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR"]
OP_ALIASES = {"ITE": "MUX"}


def op_category(expr):
    if isinstance(expr, Concat):
        return "CONCAT"
    if isinstance(expr, Call):
        return OP_ALIASES.get(expr.op, expr.op)
    return "BUF"


def expr_deps(expr):
    """Base signal names referenced by expr, in order, with duplicates."""
    return [e.name for e in _walk(expr) if isinstance(e, Ident)]


def topo_order(circ):
    """Assigned signals ordered so that dependencies come first."""
    order = []
    done = set()
    for root, _, _, _ in circ.assign_order:
        if root in done:
            continue
        stack = [(root, iter(expr_deps(circ.assigns[root])))]
        done.add(root)
        while stack:
            name, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                order.append(name)
                continue
            if nxt in circ.assigns and nxt not in done:
                done.add(nxt)
                stack.append((nxt, iter(expr_deps(circ.assigns[nxt]))))
    return order


def backward_cone(circ, roots):
    """Set of signal names (inputs and assigned signals) needed to compute roots."""
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in circ.assigns:
            stack.extend(expr_deps(circ.assigns[n]))
    return seen


def _width(circ, name):
    msb, lsb = circ.ranges[name]
    return msb - lsb + 1


def _single_file_arg(cmd, args):
    if len(args) != 1:
        if not args:
            raise CliUsageError("%s: missing required argument <circuit_file>" % cmd)
        raise CliUsageError("%s: unexpected extra arguments: %s" % (cmd, " ".join(args[1:])))
    return args[0]


def cmd_stats(args, opts, json_mode):
    path = _single_file_arg("stats", args)
    circ, _fmt = load_circuit(path, get_format(opts))
    outputs = set(circ.outputs)
    hist = {k: 0 for k in HISTOGRAM_KEYS}
    edges = 0
    for name, expr in circ.assigns.items():
        cat = op_category(expr)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(expr_deps(expr))
    depth_of = {n: 0 for n in circ.inputs}
    for name in topo_order(circ):
        ds = [depth_of.get(d, 0) for d in expr_deps(circ.assigns[name])]
        depth_of[name] = 1 + (max(ds) if ds else 0)
    depth = max([depth_of.get(o, 0) for o in circ.outputs], default=0)
    result = {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len([w for w in circ.wires if w not in outputs]),
        "assignments_count": len(circ.assign_order),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }
    if json_mode:
        out = {"ok": True, "command": "stats"}
        out.update(result)
        emit_json(out)
    else:
        for k, v in result.items():
            if k == "op_histogram":
                sys.stdout.write("op_histogram:\n")
                for op, c in v.items():
                    sys.stdout.write("  %s: %d\n" % (op, c))
            else:
                sys.stdout.write("%s: %d\n" % (k, v))
    return EXIT_OK


def _parse_nonneg_int(flag, val):
    if val is None:
        raise CliUsageError("%s requires a value" % flag)
    v = val.strip()
    if not v.isdigit():
        raise CliUsageError("%s expects a non-negative integer, got %r" % (flag, val))
    return int(v)


def constant_outputs(circ):
    """Exhaustively evaluate (2val); return {output: value} for constant outputs."""
    order = topo_order(circ)
    widths = [(n, _width(circ, n)) for n in circ.inputs]
    total = sum(w for _, w in widths)
    candidates = None  # name -> value
    for combo in range(1 << total):
        values = {}
        shift = 0
        for n, w in widths:
            values[n] = (combo >> shift) & ((1 << w) - 1)
            shift += w
        for n in order:
            values[n] = _eval_expr(circ.assigns[n], values)
        if candidates is None:
            candidates = {o: values[o] for o in circ.outputs}
        else:
            for o in list(candidates):
                if values[o] != candidates[o]:
                    del candidates[o]
            if not candidates:
                break
    return candidates or {}


def cmd_lint(args, opts, json_mode):
    path = _single_file_arg("lint", args)
    limit = 16
    for flag, val in opts:
        if flag == "--max-input-bits":
            limit = _parse_nonneg_int(flag, val)
    circ, _fmt = load_circuit(path, get_format(opts))
    warnings = []
    used = backward_cone(circ, circ.outputs)
    for n in circ.inputs:
        if n not in used:
            warnings.append({"type": "UnusedInputWarning", "name": n,
                             "message": "input '%s' is not used by any output" % n})
    total = sum(_width(circ, n) for n in circ.inputs)
    if total <= limit:
        for o, v in constant_outputs(circ).items():
            w = _width(circ, o)
            vs = str(v) if w == 1 else "0b" + format(v, "0%db" % w)
            warnings.append({"type": "ConstantOutputWarning", "name": o,
                             "message": "output '%s' is constant" % o, "value": vs})
    else:
        warnings.append({"type": "ConstantOutputCheckSkippedWarning", "name": None,
                         "message": "constant output check skipped: %d input bits "
                                    "exceeds limit %d" % (total, limit)})
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    if json_mode:
        emit_json({"ok": True, "command": "lint", "warnings": warnings})
    else:
        if not warnings:
            sys.stdout.write("no warnings\n")
        for w in warnings:
            sys.stdout.write("warning: %s: %s\n" % (w["type"], w["message"]))
    return EXIT_OK


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_dot(circ, cone=None):
    inputs = set(circ.inputs)
    if cone is None:
        keep = set(circ.inputs) | set(circ.assigns)
    else:
        keep = backward_cone(circ, cone)

    def label(n):
        msb, lsb = circ.ranges[n]
        if (msb, lsb) == (0, 0):
            return n
        return "%s[%d:%d]" % (n, msb, lsb)

    def node_id(n):
        return ("in:" if n in inputs else "sig:") + n

    lines = set()
    for n in keep:
        lines.add("  %s [label=%s];" % (_dot_quote(node_id(n)), _dot_quote(label(n))))
        if n in circ.assigns and n not in inputs:
            expr = circ.assigns[n]
            op = _dot_quote("op:" + n)
            lines.add("  %s [label=%s];" % (op, _dot_quote(op_category(expr))))
            for d in expr_deps(expr):
                lines.add("  %s -> %s;" % (_dot_quote(node_id(d)), op))
            lines.add("  %s -> %s;" % (op, _dot_quote(node_id(n))))
    return "digraph circopt {\n" + "".join(l + "\n" for l in sorted(lines)) + "}\n"


def cmd_dot(args, opts, json_mode):
    path = _single_file_arg("dot", args)
    out_path = None
    cone = None
    for flag, val in opts:
        if flag in ("-o", "--output"):
            if val is None:
                raise CliUsageError("%s requires a file path" % flag)
            out_path = val
        elif flag == "--cone":
            if val is None:
                raise CliUsageError("--cone requires a comma-separated list of outputs")
            cone = [c.strip() for c in val.split(",") if c.strip()]
    if out_path is None:
        raise CliUsageError("dot: missing required option -o <dot_file>")
    circ, _fmt = load_circuit(path, get_format(opts))
    if cone is not None:
        outs = set(circ.outputs)
        for c in cone:
            if c not in outs:
                raise UndefinedNameError("unknown output: %s" % c)
    text = build_dot(circ, cone)
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise FileNotFoundErr("cannot write file %s: %s" % (out_path, e), out_path, None, None)
    if json_mode:
        emit_json({"ok": True, "command": "dot", "dot_path": out_path})
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


# ---------------------------------------------------------------------------
# Canonical writing, cone, truth-table, equiv
# ---------------------------------------------------------------------------

ASSOC_OPS = {"AND", "OR", "XOR"}


def format_expr(expr):
    """Canonical string for an expression (flattening associative ops)."""
    out = []  # stack of (string, op, flat_args)
    for e in _postorder(expr):
        if isinstance(e, Const):
            if e.width == 1:
                out.append((str(e.value), None, None))
            else:
                out.append(("0b" + format(e.value, "0%db" % e.width), None, None))
        elif isinstance(e, Slice):
            if e.is_index:
                out.append(("%s[%d]" % (e.name, e.hi), None, None))
            else:
                out.append(("%s[%d:%d]" % (e.name, e.hi, e.lo), None, None))
        elif isinstance(e, Ident):
            out.append((e.name, None, None))
        else:
            n = len(e.args)
            kids = out[len(out) - n:]
            del out[len(out) - n:]
            if isinstance(e, Concat):
                out.append(("{" + ", ".join(k[0] for k in kids) + "}", None, None))
            elif e.op in ASSOC_OPS:
                flat = []
                for k in kids:
                    if k[1] == e.op:
                        flat.extend(k[2])
                    else:
                        flat.append(k[0])
                flat.sort()
                out.append(("%s(%s)" % (e.op, ", ".join(flat)), e.op, flat))
            else:
                out.append(("%s(%s)" % (e.op, ", ".join(k[0] for k in kids)), None, None))
    return out[0][0]


def canonical_order(circ, names):
    """Topological order of the given assigned names; ties broken by name."""
    import heapq
    names = set(names)
    deps = {n: set(d for d in expr_deps(circ.assigns[n]) if d in names and d != n)
            for n in names}
    users = {n: [] for n in names}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    indeg = {n: len(ds) for n, ds in deps.items()}
    heap = [n for n in names if indeg[n] == 0]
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


def extract_cone(circ, outputs):
    """Return (inputs, outputs, wires, ranges, [(lhs, rhs_str)])."""
    keep = backward_cone(circ, outputs)
    in_set = set(circ.inputs)
    inputs = sorted(n for n in keep if n in in_set)
    outs = sorted(set(outputs))
    assigned = [n for n in keep if n in circ.assigns]
    wires = sorted(n for n in assigned if n not in set(outs))
    order = canonical_order(circ, assigned)
    assigns = [(n, format_expr(circ.assigns[n])) for n in order]
    return inputs, outs, wires, circ.ranges, assigns


def _decl_name(n, ranges):
    msb, lsb = ranges[n]
    if (msb, lsb) == (0, 0):
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def write_canonical_circ(inputs, outputs, wires, ranges, assigns):
    lines = []
    if inputs:
        lines.append("input " + " ".join(_decl_name(n, ranges) for n in inputs))
    if outputs:
        lines.append("output " + " ".join(_decl_name(n, ranges) for n in outputs))
    if wires:
        lines.append("wire " + " ".join(_decl_name(n, ranges) for n in wires))
    lines.append("")
    for lhs, rhs in assigns:
        lines.append("%s = %s" % (lhs, rhs))
    return "\n".join(lines) + "\n"


def write_canonical_json(inputs, outputs, wires, ranges, assigns):
    def ports(ns):
        return [{"name": n, "msb": ranges[n][0], "lsb": ranges[n][1]} for n in ns]
    obj = {
        "format_version": 1,
        "inputs": ports(inputs),
        "outputs": ports(outputs),
        "wires": ports(wires),
        "assignments": [{"lhs": l, "rhs": r} for l, r in assigns],
    }
    return json.dumps(obj, indent=2) + "\n"


def _name_list(flag, val):
    if val is None:
        raise CliUsageError("%s requires a comma-separated list of names" % flag)
    names = []
    for c in val.split(","):
        c = c.strip()
        if c and c not in names:
            names.append(c)
    if not names:
        raise CliUsageError("%s requires at least one name" % flag)
    return names


def _write_text(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        raise FileNotFoundErr("cannot write file %s: %s" % (path, e), path, None, None)


def cmd_cone(args, opts, json_mode):
    import os
    path = _single_file_arg("cone", args)
    out_path = None
    outputs = None
    out_fmt = None
    for flag, val in opts:
        if flag in ("-o", "--output"):
            if val is None:
                raise CliUsageError("%s requires a file path" % flag)
            out_path = val
        elif flag == "--outputs":
            outputs = _name_list(flag, val)
        elif flag == "--out-format":
            if val is None:
                raise CliUsageError("--out-format requires a value (circ or json)")
            if val == "bench":
                raise UnsupportedFeatureError("BENCH output is not supported by cone")
            if val not in ("circ", "json"):
                raise CliUsageError("--out-format expects circ or json, got %r" % val)
            out_fmt = val
    if out_path is None:
        raise CliUsageError("cone: missing required option -o <out_file>")
    if outputs is None:
        raise CliUsageError("cone: missing required option --outputs")
    if out_fmt is None:
        ext = os.path.splitext(out_path)[1].lower()
        if ext == ".circ":
            out_fmt = "circ"
        elif ext == ".json":
            out_fmt = "json"
        else:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of '%s' "
                "(use --out-format)" % (ext, out_path), out_path, None, None)
    fmt = get_format(opts)
    circ, _fmt = load_circuit(path, fmt)
    outs = set(circ.outputs)
    for c in outputs:
        if c not in outs:
            raise UndefinedNameError("unknown output: %s" % c)
    parts = extract_cone(circ, outputs)
    if out_fmt == "circ":
        text = write_canonical_circ(*parts)
    else:
        text = write_canonical_json(*parts)
    _write_text(out_path, text)
    if json_mode:
        emit_json({"ok": True, "command": "cone", "out_path": out_path})
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


def _input_layout(circ):
    """[(name, width)] sorted by name, and total bits."""
    layout = [(n, _width(circ, n)) for n in sorted(circ.inputs)]
    return layout, sum(w for _, w in layout)


def _assign_combo(layout, combo):
    """Map an integer to input values: first input holds the most significant bits."""
    values = {}
    shift = 0
    for n, w in reversed(layout):
        values[n] = (combo >> shift) & ((1 << w) - 1)
        shift += w
    return values


def _eval_outputs(circ, order, values):
    values = dict(values)
    for n in order:
        values[n] = _eval_expr(circ.assigns[n], values)
    return values


def _require_max_bits(cmd, opts):
    limit = None
    for flag, val in opts:
        if flag == "--max-input-bits":
            limit = _parse_nonneg_int(flag, val)
    if limit is None:
        raise CliUsageError("%s: missing required option --max-input-bits N" % cmd)
    return limit


def cmd_truth_table(args, opts, json_mode):
    import os
    path = _single_file_arg("truth-table", args)
    radix = "bin"
    out_path = None
    out_fmt = None
    for flag, val in opts:
        if flag == "--radix":
            if val is None:
                raise CliUsageError("--radix requires a value (bin, hex or dec)")
            if val not in RADIXES:
                raise CliUsageError("--radix expects bin, hex or dec, got %r" % val)
            radix = val
        elif flag == "--mode":
            if val is None:
                raise CliUsageError("--mode requires a value (2val or 3val)")
            if val not in ("2val", "3val"):
                raise CliUsageError("--mode expects 2val or 3val, got %r" % val)
            if val == "3val":
                raise UnsupportedFeatureError("truth-table supports only --mode 2val")
        elif flag in ("-o", "--output"):
            if val is None:
                raise CliUsageError("%s requires a file path" % flag)
            out_path = val
        elif flag == "--out-format":
            if val is None:
                raise CliUsageError("--out-format requires a value (csv or json)")
            if val not in ("csv", "json"):
                raise CliUsageError("--out-format expects csv or json, got %r" % val)
            out_fmt = val
    limit = _require_max_bits("truth-table", opts)
    circ, _fmt = load_circuit(path, get_format(opts))
    layout, total = _input_layout(circ)
    if total > limit:
        raise InputLimitExceeded("circuit has %d input bits, exceeding --max-input-bits %d"
                                 % (total, limit))
    order = topo_order(circ)
    outs = sorted(circ.outputs)
    out_w = [(o, _width(circ, o)) for o in outs]
    rows = []
    for combo in range(1 << total):
        ins = _assign_combo(layout, combo)
        vals = _eval_outputs(circ, order, ins)
        rows.append(([format_value(ins[n], w, radix) for n, w in layout],
                     [format_value(vals[o], w, radix) for o, w in out_w]))

    def csv_text():
        lines = [",".join([n for n, _ in layout] + outs)]
        for iv, ov in rows:
            lines.append(",".join(iv + ov))
        return "\n".join(lines) + "\n"

    def json_obj():
        return {
            "ok": True,
            "command": "truth-table",
            "radix": radix,
            "inputs": sig_list(circ.inputs, circ.ranges),
            "outputs": sig_list(circ.outputs, circ.ranges),
            "rows": [{"inputs": dict(zip([n for n, _ in layout], iv)),
                      "outputs": dict(zip(outs, ov))} for iv, ov in rows],
        }

    if out_path is not None:
        fmt = out_fmt
        if fmt is None:
            fmt = "json" if os.path.splitext(out_path)[1].lower() == ".json" else "csv"
        if fmt == "json":
            _write_text(out_path, json.dumps(json_obj(), indent=2) + "\n")
        else:
            _write_text(out_path, csv_text())
    if json_mode:
        emit_json(json_obj())
    elif out_path is None:
        if out_fmt == "json":
            sys.stdout.write(json.dumps(json_obj(), indent=2) + "\n")
        else:
            sys.stdout.write(csv_text())
    return EXIT_OK


def _ports_desc(circ, names):
    return ", ".join(_decl_name(n, circ.ranges) for n in sorted(names))


def cmd_equiv(args, opts, json_mode, seed):
    import random
    if len(args) != 2:
        if len(args) < 2:
            raise CliUsageError("equiv: expected two circuit files <circuit_a> <circuit_b>")
        raise CliUsageError("equiv: unexpected extra arguments: %s" % " ".join(args[2:]))
    trials = 10000
    restrict = None
    for flag, val in opts:
        if flag == "--trials":
            trials = _parse_nonneg_int(flag, val)
        elif flag == "--outputs":
            restrict = _name_list(flag, val)
    limit = _require_max_bits("equiv", opts)
    fmt = get_format(opts)
    ca, _ = load_circuit(args[0], fmt)
    cb, _ = load_circuit(args[1], fmt)

    ia = {n: ca.ranges[n] for n in ca.inputs}
    ib = {n: cb.ranges[n] for n in cb.inputs}
    if ia != ib:
        raise PortMismatchError("input ports differ: [%s] vs [%s]"
                                % (_ports_desc(ca, ca.inputs), _ports_desc(cb, cb.inputs)))
    oa = {n: ca.ranges[n] for n in ca.outputs}
    ob = {n: cb.ranges[n] for n in cb.outputs}
    if restrict is None:
        if oa != ob:
            raise PortMismatchError(
                "output ports differ: [%s] vs [%s]"
                % (_ports_desc(ca, ca.outputs), _ports_desc(cb, cb.outputs)))
        compared = sorted(oa)
    else:
        for n in restrict:
            if n not in oa or n not in ob:
                raise PortMismatchError("output '%s' is not present in both circuits" % n)
            if oa[n] != ob[n]:
                raise PortMismatchError("output '%s' has different ranges: [%d:%d] vs [%d:%d]"
                                        % (n, oa[n][0], oa[n][1], ob[n][0], ob[n][1]))
        compared = sorted(restrict)

    layout, total = _input_layout(ca)
    order_a = topo_order(ca)
    order_b = topo_order(cb)
    if total <= limit:
        method = "exhaustive"
        combos = (_assign_combo(layout, c) for c in range(1 << total))
    else:
        method = "randomized"
        rng = random.Random(seed if seed is not None else 0)

        def gen():
            for _ in range(trials):
                yield {n: rng.getrandbits(w) for n, w in layout}
        combos = gen()

    comparisons = 0
    cex = None
    for ins in combos:
        comparisons += 1
        va = _eval_outputs(ca, order_a, ins)
        vb = _eval_outputs(cb, order_b, ins)
        if any(va[o] != vb[o] for o in compared):
            cex = (ins, va, vb)
            break

    result = {"ok": True, "command": "equiv", "equivalent": cex is None,
              "method": method, "comparisons": comparisons}
    if cex is not None:
        ins, va, vb = cex

        def ent(c, n, v):
            msb, lsb = c.ranges[n]
            return {"name": n, "msb": msb, "lsb": lsb,
                    "value": format_value(v, msb - lsb + 1, "bin")}
        result["counterexample"] = {
            "inputs": [ent(ca, n, ins[n]) for n, _ in layout],
            "outputs_compared": compared,
            "a_outputs": [ent(ca, o, va[o]) for o in compared],
            "b_outputs": [ent(cb, o, vb[o]) for o in compared],
        }
    if json_mode:
        emit_json(result)
    else:
        if cex is None:
            sys.stdout.write("equivalent (%s, %d comparisons)\n" % (method, comparisons))
        else:
            sys.stdout.write("not equivalent (%s, %d comparisons)\n" % (method, comparisons))
            c = result["counterexample"]
            sys.stdout.write("counterexample:\n")
            for e in c["inputs"]:
                sys.stdout.write("  %s=%s\n" % (e["name"], e["value"]))
            for ea, eb in zip(c["a_outputs"], c["b_outputs"]):
                sys.stdout.write("  %s: a=%s b=%s\n" % (ea["name"], ea["value"], eb["value"]))
    return EXIT_OK if cex is None else EXIT_NOT_EQUIV


# ---------------------------------------------------------------------------
# Optimizer (opt)
# ---------------------------------------------------------------------------

def compute_stats(circ):
    outputs = set(circ.outputs)
    hist = {k: 0 for k in HISTOGRAM_KEYS}
    edges = 0
    for name, expr in circ.assigns.items():
        cat = op_category(expr)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(expr_deps(expr))
    depth_of = {n: 0 for n in circ.inputs}
    for name in topo_order(circ):
        ds = [depth_of.get(d, 0) for d in expr_deps(circ.assigns[name])]
        depth_of[name] = 1 + (max(ds) if ds else 0)
    depth = max([depth_of.get(o, 0) for o in circ.outputs], default=0)
    return {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len([w for w in circ.wires if w not in outputs]),
        "assignments_count": len(circ.assign_order),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }


class N:
    """Immutable optimizer expression node with a canonical string key."""
    __slots__ = ("kind", "op", "args", "width", "name", "hi", "lo", "value", "key")

    def __init__(self, kind, width, op=None, args=(), name=None, hi=None, lo=None,
                 value=None):
        self.kind, self.width, self.op, self.args = kind, width, op, tuple(args)
        self.name, self.hi, self.lo, self.value = name, hi, lo, value
        if kind == "const":
            self.key = (str(value) if width == 1
                        else "0b" + format(value, "0%db" % width))
        elif kind == "sig":
            self.key = name
        elif kind == "slice":
            self.key = ("%s[%d]" % (name, hi) if hi == lo
                        else "%s[%d:%d]" % (name, hi, lo))
        elif kind == "concat":
            self.key = "{" + ", ".join(a.key for a in self.args) + "}"
        else:
            self.key = "%s(%s)" % (op, ", ".join(a.key for a in self.args))


def n_const(value, width):
    return N("const", width, value=value & ((1 << width) - 1))


def n_op(op, args, width):
    if op in ASSOC_OPS:
        flat = []
        for a in args:
            if a.kind == "op" and a.op == op:
                flat.extend(a.args)
            else:
                flat.append(a)
        flat.sort(key=lambda a: a.key)
        args = flat
    return N("op", width, op=op, args=args)


def n_concat(args):
    return N("concat", sum(a.width for a in args), args=args)


ALL_RULES = frozenset(("norm", "const", "alg"))
BITWISE_DISTRIB = {"NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"}
NONCANON = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}


class Optimizer:
    def __init__(self, circ):
        self.inputs = list(circ.inputs)
        self.outputs = list(circ.outputs)
        self.out_set = set(self.outputs)
        self.in_set = set(self.inputs)
        self.ranges = dict(circ.ranges)
        self.order = [n for n, _, _, _ in circ.assign_order]
        self.rhs = {n: self.from_expr(circ.assigns[n]) for n in self.order}
        self.fresh_counter = 0
        self.fanin_limit = None

    # -- construction helpers ------------------------------------------------
    def n_sig(self, name):
        msb, lsb = self.ranges[name]
        return N("sig", msb - lsb + 1, name=name)

    def n_slice(self, name, hi, lo):
        if (hi, lo) == self.ranges[name]:
            return self.n_sig(name)
        return N("slice", hi - lo + 1, name=name, hi=hi, lo=lo)

    def from_expr(self, root):
        out = []
        for e in _postorder(root):
            if isinstance(e, Const):
                out.append(n_const(e.value, e.width))
            elif isinstance(e, Slice):
                out.append(self.n_slice(e.name, e.hi, e.lo))
            elif isinstance(e, Ident):
                out.append(self.n_sig(e.name))
            else:
                k = len(e.args)
                kids = out[len(out) - k:]
                del out[len(out) - k:]
                if isinstance(e, Concat):
                    out.append(n_concat(kids))
                else:
                    out.append(n_op(e.op, kids, e.width))
        return out[0]

    def fresh(self):
        used = self.in_set | self.out_set | set(self.ranges)
        while True:
            name = "n%d" % self.fresh_counter
            self.fresh_counter += 1
            if name not in used:
                return name

    def snapshot(self):
        return tuple((n, self.rhs[n].key) for n in self.order)

    # -- simplification ------------------------------------------------------
    def simp_concat(self, args):
        flat = []
        for a in args:
            if a.kind == "concat":
                flat.extend(a.args)
            else:
                flat.append(a)
        merged = []
        for a in flat:
            if merged:
                p = merged[-1]
                if p.kind == "const" and a.kind == "const":
                    merged[-1] = n_const((p.value << a.width) | a.value, p.width + a.width)
                    continue
                if p.kind in ("sig", "slice") and a.kind in ("sig", "slice") \
                        and p.name == a.name:
                    ph, pl = (p.hi, p.lo) if p.kind == "slice" else self.ranges[p.name]
                    ah, al = (a.hi, a.lo) if a.kind == "slice" else self.ranges[a.name]
                    if pl == ah + 1:
                        merged[-1] = self.n_slice(p.name, ph, al)
                        continue
            merged.append(a)
        if len(merged) == 1:
            return merged[0]
        return n_concat(merged)

    def slice_expr(self, x, off, k, R):
        if off == 0 and k == x.width:
            return x
        if x.kind == "const":
            return n_const(x.value >> off, k)
        if x.kind == "sig":
            lsb = self.ranges[x.name][1]
            return self.n_slice(x.name, lsb + off + k - 1, lsb + off)
        if x.kind == "slice":
            return self.n_slice(x.name, x.lo + off + k - 1, x.lo + off)
        if x.kind == "concat":
            pieces = []
            pos = 0
            for a in reversed(x.args):
                lo = max(off, pos)
                hi = min(off + k, pos + a.width)
                if lo < hi:
                    pieces.append(self.slice_expr(a, lo - pos, hi - lo, R))
                pos += a.width
            pieces.reverse()
            return self.simp_concat(pieces)
        if x.op in BITWISE_DISTRIB:
            return self.simp_op(x.op, [self.slice_expr(a, off, k, R) for a in x.args], k, R)
        if x.op in ("MUX", "ITE"):
            s, a, b = x.args
            return self.simp_op(x.op, [s, self.slice_expr(a, off, k, R),
                                       self.slice_expr(b, off, k, R)], k, R)
        raise CircError("internal error: cannot slice %s" % x.key)

    def simp_op(self, op, args, w, R):
        norm = "norm" in R
        const = "const" in R
        alg = "alg" in R
        mask = (1 << w) - 1
        if norm:
            if op == "ITE":
                op = "MUX"
            if op in NONCANON:
                inner = self.simp_op(NONCANON[op], args, w, R)
                return self.simp_op("NOT", [inner], w, R)
            if op == "BUF":
                return args[0]
            if op.startswith("REDUCE_"):
                x = args[0]
                if x.width == 1:
                    return x
                bits = [self.slice_expr(x, i, 1, R) for i in range(x.width)]
                return self.simp_op(op[len("REDUCE_"):], bits, 1, R)
            if op == "EQ":
                a, b = args
                xs = [self.simp_op("XOR", [self.slice_expr(a, i, 1, R),
                                           self.slice_expr(b, i, 1, R)], 1, R)
                      for i in range(a.width)]
                orr = xs[0] if len(xs) == 1 else self.simp_op("OR", xs, 1, R)
                return self.simp_op("NOT", [orr], 1, R)
        if const and all(a.kind == "const" for a in args):
            import types
            fake = types.SimpleNamespace(
                op=op, width=w, args=[types.SimpleNamespace(width=a.width) for a in args])
            return n_const(_apply_op(fake, [a.value for a in args]), w)
        if op == "NOT":
            x = args[0]
            if (alg or norm or const) and x.kind == "op" and x.op == "NOT":
                return x.args[0]
            return n_op("NOT", [x], w)
        if op in ASSOC_OPS:
            flat = []
            for a in args:
                if a.kind == "op" and a.op == op:
                    flat.extend(a.args)
                else:
                    flat.append(a)
            neg = False
            if const:
                others = []
                cv = None
                for a in flat:
                    if a.kind == "const":
                        if cv is None:
                            cv = a.value
                        elif op == "AND":
                            cv &= a.value
                        elif op == "OR":
                            cv |= a.value
                        else:
                            cv ^= a.value
                    else:
                        others.append(a)
                if cv is not None:
                    if op == "AND":
                        if cv == 0:
                            return n_const(0, w)
                        if cv != mask:
                            others.append(n_const(cv, w))
                    elif op == "OR":
                        if cv == mask:
                            return n_const(mask, w)
                        if cv != 0:
                            others.append(n_const(cv, w))
                    else:
                        if cv == mask:
                            neg = True
                        elif cv != 0:
                            others.append(n_const(cv, w))
                flat = others
            if alg:
                if op in ("AND", "OR"):
                    seen = set()
                    uniq = []
                    for a in flat:
                        if a.key not in seen:
                            seen.add(a.key)
                            uniq.append(a)
                    flat = uniq
                    for a in flat:
                        if a.kind == "op" and a.op == "NOT" and a.args[0].key in seen:
                            return n_const(0 if op == "AND" else mask, w)
                    dual = "OR" if op == "AND" else "AND"
                    sets = [frozenset(b.key for b in a.args)
                            if a.kind == "op" and a.op == dual else frozenset((a.key,))
                            for a in flat]
                    keep = []
                    for i, a in enumerate(flat):
                        if any(j != i and sets[j] < sets[i] for j in range(len(flat))):
                            continue
                        keep.append(a)
                    flat = keep
                else:
                    counts = {}
                    first = {}
                    for a in flat:
                        counts[a.key] = counts.get(a.key, 0) + 1
                        first.setdefault(a.key, a)
                    odd = [first[k] for k in sorted(counts) if counts[k] % 2 == 1]
                    present = {a.key for a in odd}
                    removed = set()
                    for a in odd:
                        if a.kind == "op" and a.op == "NOT" and a.key not in removed:
                            inner = a.args[0].key
                            if inner in present and inner not in removed:
                                removed.add(a.key)
                                removed.add(inner)
                                neg = not neg
                    flat = [a for a in odd if a.key not in removed]
            if not flat:
                r = n_const(mask if op == "AND" else 0, w)
            elif len(flat) == 1:
                r = flat[0]
            else:
                r = n_op(op, flat, w)
            if neg:
                r = self.simp_op("NOT", [r], w, R)
            return r
        if op in ("MUX", "ITE"):
            s, a, b = args
            if const and s.kind == "const":
                return a if s.value else b
            if (const or alg) and a.key == b.key:
                return a
            if (alg or norm) and s.kind == "op" and s.op == "NOT":
                s, a, b = s.args[0], b, a
            if (const or alg) and w == 1:
                if a.kind == "const" and b.kind == "const":
                    return s if a.value else self.simp_op("NOT", [s], 1, R)
                if a.kind == "const":
                    if a.value:
                        return self.simp_op("OR", [s, b], 1, R)
                    return self.simp_op("AND", [self.simp_op("NOT", [s], 1, R), b], 1, R)
                if b.kind == "const":
                    if b.value:
                        return self.simp_op("OR", [self.simp_op("NOT", [s], 1, R), a], 1, R)
                    return self.simp_op("AND", [s, a], 1, R)
                if a.kind == "op" and a.op == "NOT" and a.args[0].key == s.key:
                    return self.simp_op("AND", [a, b], 1, R)
                if b.kind == "op" and b.op == "NOT" and b.args[0].key == s.key:
                    return self.simp_op("OR", [b, a], 1, R)
                if s.key == a.key:
                    return self.simp_op("OR", [s, b], 1, R)
                if s.key == b.key:
                    return self.simp_op("AND", [s, a], 1, R)
            return n_op(op, [s, a, b], w)
        if op == "BUF" and (const or alg):
            return args[0]
        return n_op(op, args, w)

    def simplify(self, node, R, memo):
        # iterative post-order to cope with deep expressions
        stack = [(node, False)]
        while stack:
            n, done = stack.pop()
            if n.key in memo:
                continue
            if n.kind in ("const", "sig", "slice"):
                memo[n.key] = n
                continue
            if not done:
                stack.append((n, True))
                for a in n.args:
                    if a.key not in memo:
                        stack.append((a, False))
                continue
            args = [memo[a.key] for a in n.args]
            if n.kind == "concat":
                r = self.simp_concat(args)
            else:
                r = self.simp_op(n.op, args, n.width, R)
            memo[n.key] = r
        return memo[node.key]

    def subst(self, node, mapping, memo):
        """Replace references to signals in mapping (name -> node)."""
        if node.key in memo:
            return memo[node.key]
        if node.kind == "sig":
            r = mapping.get(node.name, node)
        elif node.kind == "slice":
            if node.name in mapping:
                lsb = self.ranges[node.name][1]
                r = self.slice_expr(mapping[node.name], node.lo - lsb, node.width, ())
            else:
                r = node
        elif node.kind == "const":
            r = node
        else:
            args = [self.subst(a, mapping, memo) for a in node.args]
            if all(a is b for a, b in zip(args, node.args)):
                r = node
            elif node.kind == "concat":
                r = self.simp_concat(args)
            else:
                r = self.simp_op(node.op, args, node.width, ())
        memo[node.key] = r
        return r

    def subst_all(self, mapping, skip=()):
        memo = {}
        for n in self.order:
            if n not in skip:
                self.rhs[n] = self.subst(self.rhs[n], mapping, memo)

    def remove(self, names):
        names = set(names)
        self.order = [n for n in self.order if n not in names]
        for n in names:
            del self.rhs[n]
            del self.ranges[n]

    def rewrite_all(self, R):
        memo = {}
        for n in self.order:
            self.rhs[n] = self.simplify(self.rhs[n], R, memo)

    # -- passes --------------------------------------------------------------
    def p_normalize(self):
        self.rewrite_all(frozenset(("norm",)))

    def p_constfold(self):
        self.rewrite_all(frozenset(("const",)))
        consts = {n: self.rhs[n] for n in self.order if self.rhs[n].kind == "const"}
        if consts:
            self.subst_all(consts)
            self.rewrite_all(frozenset(("const",)))

    def p_algebra(self):
        self.rewrite_all(frozenset(("alg",)))

    def p_cse(self):
        # copy propagation for wires aliasing another signal
        copies = {}
        for n in self.order:
            r = self.rhs[n]
            if n not in self.out_set and r.kind in ("sig", "slice"):
                copies[n] = r
        if copies:
            # resolve chains
            for n in list(copies):
                memo = {}
                for _ in range(len(copies) + 1):
                    nr = self.subst(copies[n], copies, memo)
                    if nr.key == copies[n].key:
                        break
                    copies[n] = nr
                    memo = {}
            self.subst_all(copies, skip=copies)
            self.remove(copies)
        # forward wire into output if output is a plain alias of it
        for o in list(self.order):
            if o not in self.out_set or o not in self.rhs:
                continue
            r = self.rhs[o]
            if r.kind == "sig" and r.name in self.rhs and r.name not in self.out_set:
                w = r.name
                self.rhs[o] = self.rhs[w]
                self.subst_all({w: self.n_sig(o)}, skip=(w, o))
                self.remove([w])
        # merge identical right-hand sides
        groups = {}
        for n in self.order:
            r = self.rhs[n]
            if r.kind in ("op", "concat"):
                groups.setdefault(r.key, []).append(n)
        mapping = {}
        for key, names in groups.items():
            if len(names) < 2:
                continue
            outs = [n for n in names if n in self.out_set]
            rep = outs[0] if outs else names[0]
            for n in names:
                if n == rep:
                    continue
                if n in self.out_set:
                    self.rhs[n] = self.n_sig(rep)
                else:
                    mapping[n] = self.n_sig(rep)
        if mapping:
            self.subst_all(mapping, skip=mapping)
            self.remove(mapping)
        # replace sub-expressions equal to an existing assignment
        table = {}
        for n in self.order:
            r = self.rhs[n]
            if r.kind in ("op", "concat"):
                table.setdefault(r.key, n)
        if table:
            for n in self.order:
                r = self.rhs[n]
                if r.kind in ("op", "concat"):
                    memo = {}
                    args = [self.replace_sub(a, table, memo) for a in r.args]
                    if any(a is not b for a, b in zip(args, r.args)):
                        if r.kind == "concat":
                            self.rhs[n] = self.simp_concat(args)
                        else:
                            self.rhs[n] = self.simp_op(r.op, args, r.width, ())

    def replace_sub(self, node, table, memo):
        if node.kind not in ("op", "concat"):
            return node
        if node.key in memo:
            return memo[node.key]
        if node.key in table:
            r = self.n_sig(table[node.key])
        else:
            args = [self.replace_sub(a, table, memo) for a in node.args]
            if all(a is b for a, b in zip(args, node.args)):
                r = node
            elif node.kind == "concat":
                r = self.simp_concat(args)
            else:
                r = self.simp_op(node.op, args, node.width, ())
        memo[node.key] = r
        return r

    def deps(self, node):
        out = []
        stack = [node]
        while stack:
            e = stack.pop()
            if e.kind in ("sig", "slice"):
                out.append(e.name)
            else:
                stack.extend(e.args)
        return out

    def p_dce(self):
        seen = set()
        stack = list(self.outputs)
        while stack:
            n = stack.pop()
            if n in seen:
                continue
            seen.add(n)
            if n in self.rhs:
                stack.extend(self.deps(self.rhs[n]))
        dead = [n for n in self.order if n not in seen]
        if dead:
            self.remove(dead)

    def p_fanin(self):
        k = self.fanin_limit
        if k is None:
            return
        new_order = []
        for n in list(self.order):
            created = []
            memo = {}
            self.rhs[n] = self.limit_fanin(self.rhs[n], k, created, memo)
            new_order.extend(created)
            new_order.append(n)
        self.order = new_order

    def limit_fanin(self, node, k, created, memo):
        if node.kind not in ("op", "concat"):
            return node
        if node.key in memo:
            return memo[node.key]
        args = [self.limit_fanin(a, k, created, memo) for a in node.args]
        if node.kind == "concat":
            r = n_concat(args) if any(a is not b for a, b in zip(args, node.args)) else node
        elif node.op in ASSOC_OPS and len(args) > k:
            lst = sorted(args, key=lambda a: a.key)
            while len(lst) > k:
                nxt = []
                for i in range(0, len(lst), k):
                    chunk = lst[i:i + k]
                    if len(chunk) == 1:
                        nxt.append(chunk[0])
                        continue
                    name = self.fresh()
                    msb = node.width - 1
                    self.ranges[name] = (msb, 0)
                    self.rhs[name] = n_op(node.op, chunk, node.width)
                    created.append(name)
                    nxt.append(self.n_sig(name))
                lst = sorted(nxt, key=lambda a: a.key)
            r = n_op(node.op, lst, node.width)
        elif any(a is not b for a, b in zip(args, node.args)):
            r = n_op(node.op, args, node.width)
        else:
            r = node
        memo[node.key] = r
        return r

    PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")

    def run_pass(self, name):
        before = self.snapshot()
        getattr(self, "p_" + name)()
        return self.snapshot() != before

    def enforce(self):
        for _ in range(50):
            changed = False
            for p in self.PASSES:
                if self.run_pass(p):
                    changed = True
            if not changed:
                return

    # -- output --------------------------------------------------------------
    def final_order(self):
        level = {}
        assigned = set(self.order)
        for n in topo_names(self.order, {n: self.deps(self.rhs[n]) for n in self.order}):
            ds = [level[d] for d in self.deps(self.rhs[n]) if d in assigned]
            level[n] = 1 + max(ds) if ds else 1
        return sorted(self.order, key=lambda n: (level[n], n in self.out_set, _natural(n)))

    def rename_compact(self):
        order = self.final_order()
        reserved = self.in_set | self.out_set
        mapping = {}
        i = 0
        for n in order:
            if n in self.out_set:
                continue
            while "n%d" % i in reserved:
                i += 1
            mapping[n] = "n%d" % i
            i += 1
        new_ranges = {}
        for n, r in self.ranges.items():
            new_ranges[mapping.get(n, n)] = r
        old_ranges = self.ranges
        # build new nodes referring to new names
        memo = {}

        def ren(node):
            if node.key in memo:
                return memo[node.key]
            if node.kind == "sig":
                r = N("sig", node.width, name=mapping.get(node.name, node.name))
            elif node.kind == "slice":
                r = N("slice", node.width, name=mapping.get(node.name, node.name),
                      hi=node.hi, lo=node.lo)
            elif node.kind == "const":
                r = node
            elif node.kind == "concat":
                r = n_concat([ren(a) for a in node.args])
            else:
                r = n_op(node.op, [ren(a) for a in node.args], node.width)
            memo[node.key] = r
            return r
        new_rhs = {mapping.get(n, n): ren(self.rhs[n]) for n in self.order}
        self.order = [mapping.get(n, n) for n in order]
        self.rhs = new_rhs
        self.ranges = new_ranges
        del old_ranges

    def lower_bench(self):
        for n in self.inputs + self.order:
            msb, lsb = self.ranges[n]
            if msb != lsb:
                raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
        for n in self.outputs:
            msb, lsb = self.ranges[n]
            if msb != lsb:
                raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
        table = {}
        for n in self.order:
            r = self.rhs[n]
            if r.kind == "op" and all(a.kind == "sig" for a in r.args) and r.op in BENCH_OPS:
                table.setdefault(r.key, n)
        new_order = []
        first_in = sorted(self.inputs)[0] if self.inputs else None

        def gate(node, created):
            # returns a node whose args are all signals
            if node.kind == "const":
                if first_in is None:
                    raise UnsupportedFeatureError(
                        "BENCH format cannot express constant signals without inputs")
                a = self.n_sig(first_in)
                na = leaf(n_op("NOT", [a], 1), created)
                return n_op("AND" if node.value == 0 else "OR", [a, na], 1)
            if node.kind in ("sig", "slice"):
                return N("op", 1, op="BUF", args=(self.n_sig(node.name),))
            if node.kind == "concat":
                return gate(node.args[0], created)
            if node.op == "MUX":
                s, a, b = [leaf(x, created) for x in node.args]
                node = n_op("OR", [n_op("AND", [s, a], 1),
                                   n_op("AND", [n_op("NOT", [s], 1), b], 1)], 1)
            args = [leaf(a, created) for a in node.args]
            if node.op in ("AND", "OR"):
                uniq = {a.key: a for a in args}
                args = list(uniq.values())
                if len(args) == 1:
                    return N("op", 1, op="BUF", args=(args[0],))
            return n_op(node.op, args, 1)

        def leaf(node, created):
            if node.kind == "sig":
                return node
            if node.kind == "slice":
                return self.n_sig(node.name)
            g = gate(node, created)
            if g.key in table:
                return self.n_sig(table[g.key])
            name = self.fresh()
            self.ranges[name] = (0, 0)
            self.rhs[name] = g
            table[g.key] = name
            created.append(name)
            return self.n_sig(name)

        for n in list(self.order):
            created = []
            g = gate(self.rhs[n], created)
            while g.key in table and table[g.key] != n:
                g = N("op", 1, op="BUF", args=(self.n_sig(table[g.key]),))
            table.setdefault(g.key, n)
            self.rhs[n] = g
            new_order.extend(created)
            new_order.append(n)
        self.order = new_order

    def parts(self):
        order = self.final_order()
        wires = [n for n in order if n not in self.out_set]
        assigns = [(n, self.rhs[n].key) for n in order]
        return sorted(self.inputs), sorted(self.outputs), wires, self.ranges, assigns

    def write_bench(self):
        lines = ["INPUT(%s)" % n for n in sorted(self.inputs)]
        lines += ["OUTPUT(%s)" % n for n in sorted(self.outputs)]
        for n in self.final_order():
            lines.append("%s = %s" % (n, self.rhs[n].key.replace(", ", ",")))
        return "\n".join(lines) + "\n"


def _natural(name):
    import re
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p)
                 for p in re.findall(r"\d+|\D+", name))


def topo_names(order, deps):
    done = set()
    out = []
    names = set(order)
    for root in order:
        if root in done:
            continue
        done.add(root)
        stack = [(root, iter(deps[root]))]
        while stack:
            name, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                out.append(name)
                continue
            if nxt in names and nxt not in done:
                done.add(nxt)
                stack.append((nxt, iter(deps[nxt])))
    return out


PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce"],
    "clean": ["normalize", "constfold", "dce"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
}


def run_equiv(ca, cb, compared, limit, trials, seed):
    import random
    layout, total = _input_layout(ca)
    order_a = topo_order(ca)
    order_b = topo_order(cb)
    if total <= limit:
        method = "exhaustive"
        combos = (_assign_combo(layout, c) for c in range(1 << total))
    else:
        method = "randomized"
        rng = random.Random(seed if seed is not None else 0)

        def gen():
            for _ in range(trials):
                yield {n: rng.getrandbits(w) for n, w in layout}
        combos = gen()
    comparisons = 0
    for ins in combos:
        comparisons += 1
        va = _eval_outputs(ca, order_a, ins)
        vb = _eval_outputs(cb, order_b, ins)
        if any(va[o] != vb[o] for o in compared):
            def ent(c, n, v):
                msb, lsb = c.ranges[n]
                return {"name": n, "msb": msb, "lsb": lsb,
                        "value": format_value(v, msb - lsb + 1, "bin")}
            cex = {
                "inputs": [ent(ca, n, ins[n]) for n, _ in layout],
                "outputs_compared": compared,
                "a_outputs": [ent(ca, o, va[o]) for o in compared],
                "b_outputs": [ent(cb, o, vb[o]) for o in compared],
            }
            return method, comparisons, cex
    return method, comparisons, None


def cmd_opt(args, opts, json_mode, seed):
    import os
    path = _single_file_arg("opt", args)
    out_path = None
    out_fmt = None
    pipeline = "default"
    passes = None
    max_iters = 6
    fanin = None
    rename = "keep"
    verify = False
    trials = 10000
    report_path = None
    for flag, val in opts:
        if flag in ("-o", "--output"):
            if val is None:
                raise CliUsageError("%s requires a file path" % flag)
            out_path = val
        elif flag == "--out-format":
            if val not in ("circ", "json", "bench"):
                raise CliUsageError("--out-format expects circ, json or bench, got %r" % val)
            out_fmt = val
        elif flag == "--pipeline":
            if val not in PIPELINES:
                raise CliUsageError("--pipeline expects default, clean, area or depth, got %r"
                                    % val)
            pipeline = val
        elif flag == "--passes":
            if val is None:
                raise CliUsageError("--passes requires a comma-separated list of passes")
            lst = [p.strip() for p in val.split(",") if p.strip()]
            for p in lst:
                if p not in Optimizer.PASSES:
                    raise CliUsageError("unknown pass %r (expected one of %s)"
                                        % (p, ", ".join(Optimizer.PASSES)))
            passes = lst
        elif flag == "--max-iters":
            max_iters = _parse_nonneg_int(flag, val)
        elif flag == "--fanin-limit":
            if val not in ("none", "2", "3", "4"):
                raise CliUsageError("--fanin-limit expects none, 2, 3 or 4, got %r" % val)
            fanin = None if val == "none" else int(val)
        elif flag == "--rename":
            if val not in ("keep", "compact"):
                raise CliUsageError("--rename expects keep or compact, got %r" % val)
            rename = val
        elif flag == "--verify":
            if val is not None:
                raise CliUsageError("--verify does not take a value")
            verify = True
        elif flag == "--trials":
            trials = _parse_nonneg_int(flag, val)
        elif flag == "--report":
            if val is None:
                raise CliUsageError("--report requires a file path")
            report_path = val
    if out_path is None:
        raise CliUsageError("opt: missing required option -o <out_file>")
    limit = None
    if verify:
        limit = _require_max_bits("opt --verify", opts)
    else:
        for flag, val in opts:
            if flag == "--max-input-bits":
                _parse_nonneg_int(flag, val)
    if out_fmt is None:
        ext = os.path.splitext(out_path)[1].lower()
        if ext not in EXTENSIONS:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of '%s' "
                "(use --out-format)" % (ext, out_path), out_path, None, None)
        out_fmt = EXTENSIONS[ext]
    if passes is None:
        passes = PIPELINES[pipeline]

    circ, _fmt = load_circuit(path, get_format(opts))
    old_limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old_limit, 20000))
    opt = Optimizer(circ)
    opt.fanin_limit = fanin
    log = []
    for _ in range(max_iters):
        any_change = False
        for p in passes:
            ch = opt.run_pass(p)
            log.append({"name": p, "changed": ch})
            any_change = any_change or ch
        if not any_change:
            break
    opt.enforce()
    if out_fmt == "bench":
        opt.lower_bench()
    if rename == "compact":
        opt.rename_compact()
    if out_fmt == "bench":
        text = opt.write_bench()
    elif out_fmt == "json":
        text = write_canonical_json(*opt.parts())
    else:
        text = write_canonical_circ(*opt.parts())
    _write_text(out_path, text)

    # re-read the produced circuit (also validates it)
    if out_fmt == "bench":
        out_circ = parse_bench(text, out_path)
    elif out_fmt == "json":
        out_circ = parse_json_circuit(text, out_path)
    else:
        out_circ = parse_circ(text, out_path)

    if report_path is not None:
        report = {
            "input_stats": compute_stats(circ),
            "output_stats": compute_stats(out_circ),
            "passes": log,
        }
        _write_text(report_path, json.dumps(report, indent=2) + "\n")

    if verify:
        compared = sorted(circ.outputs)
        method, comparisons, cex = run_equiv(circ, out_circ, compared, limit, trials, seed)
        if cex is not None:
            if json_mode:
                emit_json({"ok": True, "command": "opt", "equivalent": False,
                           "counterexample": cex})
            else:
                sys.stdout.write("verification failed: not equivalent (%s, %d comparisons)\n"
                                 % (method, comparisons))
                for e in cex["inputs"]:
                    sys.stdout.write("  %s=%s\n" % (e["name"], e["value"]))
                for ea, eb in zip(cex["a_outputs"], cex["b_outputs"]):
                    sys.stdout.write("  %s: a=%s b=%s\n"
                                     % (ea["name"], ea["value"], eb["value"]))
            return EXIT_NOT_EQUIV

    result = {"ok": True, "command": "opt", "out_path": out_path}
    if report_path is not None:
        result["report_path"] = report_path
    if json_mode:
        emit_json(result)
    else:
        sys.stdout.write("wrote %s\n" % out_path)
    return EXIT_OK


def main(argv):
    json_mode = "--json" in argv
    want_help = False
    want_version = False
    command = None
    positional = []
    unknown_flag = None
    after_dd = False
    opts = []  # (flag, value) for command-specific flags
    i = 0
    while i < len(argv):
        a = argv[i]
        i += 1
        if not after_dd and a == "--":
            after_dd = True
            continue
        if not after_dd and a.startswith("-") and a != "-":
            flag, eq, inline = a.partition("=")
            if a == "--json":
                pass
            elif a in ("--help", "-h"):
                want_help = True
            elif a == "--version":
                want_version = True
            elif flag in VALUE_FLAGS:
                if eq:
                    opts.append((flag, inline))
                elif i < len(argv):
                    opts.append((flag, argv[i]))
                    i += 1
                else:
                    opts.append((flag, None))
            elif flag in ("--allow-extra", "--verify"):
                opts.append((flag, inline if eq else None))
            elif unknown_flag is None:
                unknown_flag = a
            continue
        if command is None:
            command = a
        else:
            positional.append(a)

    if want_help:
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK
    if want_version:
        if json_mode:
            emit_json({"ok": True, "command": "__version__", "version": VERSION})
        else:
            sys.stdout.write(VERSION + "\n")
        return EXIT_OK

    cmd_name = "__cli__"
    try:
        if command is None:
            if unknown_flag is not None:
                raise CliUsageError("unknown flag '%s'" % unknown_flag)
            raise CliUsageError("no command given (try --help)")
        if command not in COMMANDS:
            raise CliUsageError("unknown command '%s'" % command)
        cmd_name = command
        if unknown_flag is not None:
            raise CliUsageError("unknown flag '%s' for command '%s'" % (unknown_flag, command))
        allowed = COMMAND_FLAGS.get(command, set())
        seed = None
        for flag, val in opts:
            if flag == "--seed":
                seed = _parse_nonneg_int(flag, val)
                continue
            if flag not in allowed:
                raise CliUsageError("unknown flag '%s' for command '%s'" % (flag, command))
        opts = [(f, v) for f, v in opts if f != "--seed"]
        if command == "cone":
            return cmd_cone(positional, opts, json_mode)
        if command == "truth-table":
            return cmd_truth_table(positional, opts, json_mode)
        if command == "opt":
            return cmd_opt(positional, opts, json_mode, seed)
        if command == "equiv":
            return cmd_equiv(positional, opts, json_mode, seed)
        if command == "check":
            return cmd_check(positional, opts, json_mode)
        if command == "eval":
            return cmd_eval(positional, opts, json_mode)
        if command == "stats":
            return cmd_stats(positional, opts, json_mode)
        if command == "lint":
            return cmd_lint(positional, opts, json_mode)
        if command == "dot":
            return cmd_dot(positional, opts, json_mode)
        raise CliUsageError("unknown command '%s'" % command)
    except CircError as e:
        return report_error(e, cmd_name, json_mode)
    except Exception as e:  # pragma: no cover - internal failure
        err = CircError("internal error: %s: %s" % (type(e).__name__, e))
        return report_error(err, cmd_name, json_mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
