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
  check <file> [--format auto|circ|json|bench]
                      Parse and validate a circuit file (.circ/.json/.bench)
  eval <file> [--format auto|circ|json|bench] [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit (values: 0, 1, 0b.., 0x..,
                      N'b.., N'h.., N'd..)
  stats <file> [--format ...]
                      Print circuit metrics and operator histogram
  lint <file> [--format ...] [--max-input-bits N]
                      Warn about unused inputs and constant outputs
  dot <file> -o <dot_file> [--format ...] [--cone out1,out2,...]
                      Export the circuit as a Graphviz DOT graph
  cone <file> -o <out_file> --outputs y,z [--format ...] [--out-format circ|json]
                      Extract the subcircuit needed for the given outputs
  truth-table <file> --max-input-bits N [--format ...] [--radix bin|hex|dec]
                   [-o <path>] [--out-format csv|json]
                      Exhaustively enumerate outputs (2val only)
  equiv <a> <b> --max-input-bits N [--format ...] [--trials T]
                   [--outputs y,z] [--seed S]
                      Check functional equivalence (exit 10 if different)
  opt <file> -o <out_file> [--format ...] [--out-format circ|json|bench]
                   [--pipeline default|clean|area|depth]
                   [--passes normalize,constfold,algebra,cse,dce,fanin]
                   [--max-iters K] [--fanin-limit none|2|3|4]
                   [--rename keep|compact] [--report report.json]
                   [--verify --max-input-bits N [--trials T] [--seed S]]
                      Optimize the circuit (exit 10 if --verify fails)

Every command also accepts --seed <non-negative integer>.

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


RedefinitionError = _vclass("RedefinitionError")


class UnknownInputFormatError(CircError):
    exit_code = EXIT_USAGE
    type_name = "UnknownInputFormatError"


class JsonParseError(CircError):
    exit_code = EXIT_PARSE
    type_name = "JsonParseError"


class JsonSchemaError(CircError):
    exit_code = EXIT_VALIDATION
    type_name = "JsonSchemaError"


class BenchParseError(CircError):
    exit_code = EXIT_PARSE
    type_name = "BenchParseError"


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


FORMATS = ("auto", "circ", "json", "bench")
EXTENSIONS = {".circ": "circ", ".json": "json", ".bench": "bench"}


def get_format(flags):
    fmt = "auto"
    if "--format" in flags:
        fmt = flags["--format"][-1].strip()
        if fmt not in FORMATS:
            raise CliUsageError("--format must be one of %s; got %r"
                                % ("|".join(FORMATS), fmt))
    return fmt


def resolve_format(path, fmt):
    if fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext not in EXTENSIONS:
        raise UnknownInputFormatError(
            "cannot determine input format from extension %r "
            "(use --format circ|json|bench)" % ext, path)
    return EXTENSIONS[ext]


def _read_text(path, parse_error_cls):
    if not os.path.isfile(path):
        raise CircFileNotFoundError("file not found: %s" % path, path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        raise CircFileNotFoundError("file not found: %s" % path, path)
    except UnicodeDecodeError as e:
        raise parse_error_cls("file is not valid UTF-8: %s" % e, path, 1, 1)


def load_circuit(path, fmt="auto"):
    """Load and validate a circuit; return (circuit, resolved_format)."""
    fmt = resolve_format(path, fmt)
    if fmt == "json":
        text = _read_text(path, JsonParseError)
        return validate(parse_json_circ(text, path), path), fmt
    if fmt == "bench":
        text = _read_text(path, BenchParseError)
        return load_bench(text, path), fmt
    text = _read_text(path, CircParseError)
    return validate(parse_circ(text, path), path), fmt


def load_circ(path):
    return load_circuit(path, "circ")[0]


# --------------------------------------------------------------------------
# JSON format
# --------------------------------------------------------------------------

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _valid_identifier(name):
    return (bool(name) and _is_id_start(name[0])
            and all(_is_id_char(c) for c in name) and name != "X")


def parse_json_circ(text, path):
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
    if "format_version" not in data:
        bad("missing required key 'format_version'")
    fv = data["format_version"]
    if not _is_int(fv) or fv != 1:
        bad("'format_version' must be 1, got %s" % json.dumps(fv))
    for key in ("inputs", "outputs", "wires", "assignments"):
        if key not in data:
            bad("missing required key '%s'" % key)
        if not isinstance(data[key], list):
            bad("'%s' must be a list" % key)

    circ = Circuit()
    for key, target in (("inputs", circ.inputs), ("outputs", circ.outputs),
                        ("wires", circ.wires)):
        for i, port in enumerate(data[key]):
            where = "%s[%d]" % (key, i)
            if not isinstance(port, dict):
                bad("%s must be an object" % where)
            for f in ("name", "msb", "lsb"):
                if f not in port:
                    bad("%s is missing required key '%s'" % (where, f))
            name = port["name"]
            if not isinstance(name, str):
                bad("%s.name must be a string" % where)
            if not _valid_identifier(name):
                bad("%s.name %r is not a valid identifier" % (where, name))
            msb, lsb = port["msb"], port["lsb"]
            if not _is_int(msb) or not _is_int(lsb):
                bad("%s.msb and %s.lsb must be integers" % (where, where))
            if lsb < 0:
                bad("%s.lsb must be >= 0, got %d" % (where, lsb))
            if msb < lsb:
                bad("%s has msb %d < lsb %d" % (where, msb, lsb))
            target.append(name)
            if name not in circ.ranges:
                circ.ranges[name] = (msb, lsb)

    for i, a in enumerate(data["assignments"]):
        where = "assignments[%d]" % i
        if not isinstance(a, dict):
            bad("%s must be an object" % where)
        for f in ("lhs", "rhs"):
            if f not in a:
                bad("%s is missing required key '%s'" % (where, f))
            if not isinstance(a[f], str):
                bad("%s.%s must be a string" % (where, f))
        lhs = a["lhs"]
        if not _valid_identifier(lhs):
            bad("%s.lhs %r is not a valid identifier" % (where, lhs))
        rhs = a["rhs"]
        if "\n" in rhs or "\r" in rhs:
            raise CircParseError("%s.rhs must be a single line" % where, path)
        toks = tokenize_line(rhs, None, path)
        p = LineParser(toks, rhs, None, path)
        expr = p.parse_expr()
        if not p.at_end():
            p.err("unexpected %r after expression" % p.peek().text, p.peek())
        circ.assignments.append(Assignment(lhs, expr, None, None))
    return circ


# --------------------------------------------------------------------------
# BENCH format
# --------------------------------------------------------------------------

BENCH_OPERATORS = ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR")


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
        if _is_id_start(c):
            j = i + 1
            while j < n and _is_id_char(text[j]):
                j += 1
            toks.append(Token("id", text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            raise BenchParseError("literal values are not allowed in BENCH "
                                  "files", path, lineno, i + 1)
        if c in "[]":
            raise BenchParseError("'%s' is not allowed in BENCH files "
                                  "(scalar signals only)" % c,
                                  path, lineno, i + 1)
        if c in "(),=":
            toks.append(Token("punct", c, i + 1))
            i += 1
            continue
        raise BenchParseError("unexpected character %r" % c,
                              path, lineno, i + 1)
    return toks


class _BenchLine(LineParser):
    def err(self, msg, tok=None):
        try:
            LineParser.err(self, msg, tok)
        except CircParseError as e:
            raise BenchParseError(e.message, e.file, e.line, e.col)

    def ident(self, what):
        t = self.next()
        if t is None:
            self.err("expected %s" % what)
        if t.kind != "id":
            self.err("expected %s, got %r" % (what, t.text), t)
        if t.text == "X":
            self.err("'X' is not a valid BENCH signal name", t)
        return t

    def parse_bench_expr(self):
        t = self.ident("operator or signal name")
        if self.is_punct(self.peek(), "("):
            op = t.text.upper()
            if op not in BENCH_OPERATORS:
                self.err("unknown BENCH operator %r" % t.text, t)
            self.next()
            args = [self.parse_bench_expr()]
            while True:
                s = self.next()
                if s is None:
                    self.err("expected ',' or ')'")
                if self.is_punct(s, ","):
                    args.append(self.parse_bench_expr())
                    continue
                if self.is_punct(s, ")"):
                    break
                self.err("expected ',' or ')'", s)
            return Expr("call", op, args, line=self.lineno, col=t.col)
        return Expr("id", t.text, line=self.lineno, col=t.col)


def load_bench(text, path):
    inputs = []
    outputs = []        # (name, line, col)
    assigns = []
    defined = {}        # name -> line where first defined
    redef = None
    for idx, raw in enumerate(text.split("\n")):
        lineno = idx + 1
        line = raw.rstrip("\r")
        toks = _bench_tokenize(line, lineno, path)
        if not toks:
            continue
        p = _BenchLine(toks, line, lineno, path)
        first = toks[0]
        kw = first.text.upper() if first.kind == "id" else None
        if kw in ("INPUT", "OUTPUT") and len(toks) > 1 and \
                p.is_punct(toks[1], "("):
            p.next()
            p.next()
            t = p.ident("signal name")
            p.expect_punct(")")
            if not p.at_end():
                p.err("unexpected %r after %s(...)" % (p.peek().text, kw),
                      p.peek())
            if kw == "INPUT":
                if t.text in defined and redef is None:
                    redef = RedefinitionError(
                        "signal '%s' is defined more than once (first "
                        "defined on line %d)" % (t.text, defined[t.text]),
                        path, lineno, t.col)
                defined.setdefault(t.text, lineno)
                inputs.append(t.text)
            else:
                outputs.append((t.text, lineno, t.col))
            continue
        lhs = p.ident("signal name at start of statement")
        p.expect_punct("=")
        rhs_tok = p.peek()
        expr = p.parse_bench_expr()
        if expr.kind != "call":
            p.err("right-hand side must be an operator call", rhs_tok)
        if not p.at_end():
            p.err("unexpected %r after expression" % p.peek().text, p.peek())
        if lhs.text in defined and redef is None:
            redef = RedefinitionError(
                "signal '%s' is defined more than once (first defined on "
                "line %d)" % (lhs.text, defined[lhs.text]),
                path, lineno, lhs.col)
        defined.setdefault(lhs.text, lineno)
        assigns.append(Assignment(lhs.text, expr, lineno, lhs.col))
    if redef is not None:
        raise redef

    out_names = []
    for name, lineno, col in outputs:
        if name not in defined:
            raise UndefinedNameError(
                "OUTPUT references undefined signal '%s'" % name,
                path, lineno, col)
        if name not in out_names:
            out_names.append(name)

    circ = Circuit()
    input_set = set(inputs)
    circ.inputs = list(inputs)
    circ.outputs = [n for n in out_names if n not in input_set]
    out_set = set(circ.outputs)
    circ.wires = [a.lhs for a in assigns if a.lhs not in out_set]
    circ.assignments = assigns
    validate(circ, path)
    # OUTPUT may also reference an input directly
    circ.outputs = out_names
    return circ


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
    circ, fmt = load_circuit(path, get_format(flags))
    ins, outs = circ.interface()
    result = {"format": fmt, "inputs": ins, "outputs": outs}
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
    fmt = get_format(flags)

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

    circ, _fmt = load_circuit(path, fmt)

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


# --------------------------------------------------------------------------
# Analysis: stats / lint / dot
# --------------------------------------------------------------------------

HIST_KEYS = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
             "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def op_category(expr):
    if expr.kind == "concat":
        return "CONCAT"
    if expr.kind == "call":
        return "MUX" if expr.value == "ITE" else expr.value
    return "BUF"


def _topo_order(circ):
    """Return assigned signal names in dependency order."""
    amap = circ.assign_map
    order, done = [], set()
    for root in [a.lhs for a in circ.assignments]:
        if root in done:
            continue
        stack = [(root, False)]
        while stack:
            node, expanded = stack.pop()
            if node in done:
                continue
            if expanded:
                done.add(node)
                order.append(node)
                continue
            stack.append((node, True))
            for d in _deps(amap[node]):
                if d in amap and d not in done:
                    stack.append((d, False))
    return order


def _cone(circ, roots):
    """Signals (inputs and assigned) backward-reachable from roots."""
    amap = circ.assign_map
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in amap:
            stack.extend(_deps(amap[n]))
    return seen


def _load_for(args, flags, cmd):
    if len(args) < 1:
        raise CliUsageError("%s: missing required argument <circuit_file>" % cmd)
    if len(args) > 1:
        raise CliUsageError("%s: unexpected extra arguments: %s"
                            % (cmd, " ".join(args[1:])))
    return load_circuit(args[0], get_format(flags))[0]


def cmd_stats(args, flags):
    circ = _load_for(args, flags, "stats")
    result = compute_stats(circ)
    hist = result["op_histogram"]
    lines = ["%s: %d" % (k, result[k]) for k in
             ("inputs_count", "outputs_count", "wires_count",
              "assignments_count", "edges_count", "depth")]
    lines.append("op_histogram: " + " ".join(
        "%s=%d" % (k, v) for k, v in hist.items()))
    return result, "\n".join(lines)


def _parse_nonneg_int(text, flag):
    t = text.strip()
    if not (t.isascii() and t.isdigit()):
        raise CliUsageError("%s expects a non-negative integer, got %r"
                            % (flag, text))
    return int(t)


def cmd_lint(args, flags):
    limit = 16
    if "--max-input-bits" in flags:
        limit = _parse_nonneg_int(flags["--max-input-bits"][-1],
                                  "--max-input-bits")
    circ = _load_for(args, flags, "lint")
    warnings = []

    used = _cone(circ, circ.outputs)
    for n in circ.inputs:
        if n not in used:
            warnings.append({"type": "UnusedInputWarning", "name": n,
                             "message": "input '%s' is not used by any output"
                             % n})

    total_bits = sum(circ.width(n) for n in circ.inputs)
    if total_bits > limit:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": "constant output check skipped: %d input bits "
                       "exceeds limit %d" % (total_bits, limit)})
    elif circ.outputs:
        amap = circ.assign_map
        order = [n for n in _topo_order(circ) if n in used]
        widths = [(n, circ.width(n)) for n in circ.inputs]
        outs = list(dict.fromkeys(circ.outputs))
        first = None
        candidates = set(outs)
        for combo in range(1 << total_bits):
            env = {}
            shift = 0
            for n, w in widths:
                env[n] = (combo >> shift) & ((1 << w) - 1)
                shift += w
            for n in order:
                env[n] = _eval_expr(circ, amap[n], env)
            if first is None:
                first = {o: env[o] for o in outs}
            else:
                for o in list(candidates):
                    if env[o] != first[o]:
                        candidates.discard(o)
                if not candidates:
                    break
        for o in outs:
            if o in candidates:
                warnings.append({
                    "type": "ConstantOutputWarning", "name": o,
                    "message": "output '%s' is constant" % o,
                    "value": format_value(first[o], circ.width(o), "bin")})

    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    text = "\n".join("%s: %s" % (w["type"], w["message"]) for w in warnings)
    return {"warnings": warnings}, text or "no warnings"


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def cmd_dot(args, flags):
    if "-o" not in flags:
        raise CliUsageError("dot: missing required flag -o <dot_file>")
    out_path = flags["-o"][-1]
    circ = _load_for(args, flags, "dot")
    amap = circ.assign_map
    inputs = set(circ.inputs)

    if "--cone" in flags:
        names = [s.strip() for s in flags["--cone"][-1].split(",")]
        names = [s for s in names if s]
        outset = set(circ.outputs)
        for n in names:
            if n not in outset:
                raise UndefinedNameError("unknown output: %s" % n)
        keep = _cone(circ, names)
    else:
        keep = set(circ.inputs) | set(amap)

    def label(n):
        msb, lsb = circ.ranges.get(n, (0, 0))
        if (msb, lsb) != (0, 0):
            return "%s[%d:%d]" % (n, msb, lsb)
        return n

    def node_id(n):
        return ("in:" if n in inputs else "sig:") + n

    lines = set()
    for n in keep:
        lines.add("  %s [label=%s];" % (_dot_quote(node_id(n)),
                                       _dot_quote(label(n))))
        if n in amap and n not in inputs:
            op = "op:" + n
            lines.add("  %s [label=%s];" % (_dot_quote(op),
                                           _dot_quote(op_category(amap[n]))))
            for d in _deps(amap[n]):
                lines.add("  %s -> %s;" % (_dot_quote(node_id(d)),
                                           _dot_quote(op)))
            lines.add("  %s -> %s;" % (_dot_quote(op),
                                       _dot_quote(node_id(n))))
    text = "digraph circopt {\n" + "\n".join(sorted(lines)) + "\n}\n"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise CliUsageError("cannot write %s: %s" % (out_path, e))
    return {"dot_path": out_path}, "wrote %s" % out_path


# --------------------------------------------------------------------------
# Part 7: cone / truth-table / equiv
# --------------------------------------------------------------------------

class UnknownOutputFormatError(CircError):
    exit_code = EXIT_USAGE
    type_name = "UnknownOutputFormatError"


class UnsupportedFeatureError(CircError):
    exit_code = EXIT_USAGE
    type_name = "UnsupportedFeatureError"


class InputLimitExceeded(CircError):
    exit_code = EXIT_USAGE
    type_name = "InputLimitExceeded"


PortMismatchError = _vclass("PortMismatchError")

ASSOC_OPS = ("AND", "OR", "XOR")


def format_expr(expr):
    """Canonical text for an expression (assoc ops flattened and sorted)."""
    if expr.kind == "const":
        w = expr.width or 1
        if w == 1:
            return str(expr.value)
        return "0b" + format(expr.value, "0%db" % w)
    if expr.kind == "id":
        return expr.value
    if expr.kind == "index":
        if expr.hi == expr.lo:
            return "%s[%d]" % (expr.value, expr.hi)
        return "%s[%d:%d]" % (expr.value, expr.hi, expr.lo)
    if expr.kind == "concat":
        return "{" + ", ".join(format_expr(a) for a in expr.args) + "}"
    op = expr.value
    if op in ASSOC_OPS:
        flat = []
        stack = list(reversed(expr.args))
        while stack:
            a = stack.pop()
            if a.kind == "call" and a.value == op:
                stack.extend(reversed(a.args))
            else:
                flat.append(format_expr(a))
        flat.sort()
        return "%s(%s)" % (op, ", ".join(flat))
    return "%s(%s)" % (op, ", ".join(format_expr(a) for a in expr.args))


def _canonical_order(circ, names):
    """Kahn topological order of assigned names; ties by name."""
    import heapq
    amap = circ.assign_map
    names = set(names)
    deps = {n: set(d for d in _deps(amap[n]) if d in names) for n in names}
    users = {n: [] for n in names}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    count = {n: len(ds) for n, ds in deps.items()}
    heap = [n for n in names if count[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            count[u] -= 1
            if count[u] == 0:
                heapq.heappush(heap, u)
    return order


def _decl(circ, n):
    msb, lsb = circ.ranges.get(n, (0, 0))
    if (msb, lsb) == (0, 0):
        return n
    return "%s[%d:%d]" % (n, msb, lsb)


def _parse_names(text):
    return [s.strip() for s in text.split(",") if s.strip()]


def cmd_cone(args, flags):
    if "-o" not in flags:
        raise CliUsageError("cone: missing required flag -o <out_file>")
    if "--outputs" not in flags:
        raise CliUsageError("cone: missing required flag --outputs")
    out_path = flags["-o"][-1]
    if "--out-format" in flags:
        ofmt = flags["--out-format"][-1].strip()
        if ofmt == "bench":
            raise UnsupportedFeatureError(
                "BENCH output is not supported by cone")
        if ofmt not in ("circ", "json"):
            raise CliUsageError("--out-format must be one of circ, json; "
                                "got %r" % ofmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext == ".circ":
            ofmt = "circ"
        elif ext == ".json":
            ofmt = "json"
        elif ext == ".bench":
            raise UnsupportedFeatureError(
                "BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r "
                "(use --out-format circ|json)" % ext)
    names = _parse_names(flags["--outputs"][-1])
    if not names:
        raise CliUsageError("--outputs requires at least one output name")
    circ = _load_for(args, flags, "cone")
    outset = set(circ.outputs)
    for n in names:
        if n not in outset:
            raise UndefinedNameError("unknown output: %s" % n)
    outs = sorted(set(names))
    keep = _cone(circ, outs)
    inputs = sorted(n for n in set(circ.inputs) if n in keep)
    assigned = [n for n in keep if n in circ.assign_map]
    wires = sorted(n for n in assigned if n not in set(outs))
    order = _canonical_order(circ, assigned)

    if ofmt == "circ":
        lines = []
        if inputs:
            lines.append("input " + " ".join(_decl(circ, n) for n in inputs))
        lines.append("output " + " ".join(_decl(circ, n) for n in outs))
        if wires:
            lines.append("wire " + " ".join(_decl(circ, n) for n in wires))
        lines.append("")
        for n in order:
            lines.append("%s = %s" % (n, format_expr(circ.assign_map[n])))
        text = "\n".join(lines) + "\n"
    else:
        obj = {
            "format_version": 1,
            "inputs": [circ.sig(n) for n in inputs],
            "outputs": [circ.sig(n) for n in outs],
            "wires": [circ.sig(n) for n in wires],
            "assignments": [{"lhs": n,
                             "rhs": format_expr(circ.assign_map[n])}
                            for n in order],
        }
        text = json.dumps(obj, indent=2) + "\n"
    try:
        with open(out_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        raise CliUsageError("cannot write %s: %s" % (out_path, e))
    return {"out_path": out_path}, ""


class _FastEval:
    """Evaluate a fixed set of outputs repeatedly (2val)."""

    def __init__(self, circ, outputs):
        self.circ = circ
        self.outputs = outputs
        keep = _cone(circ, outputs)
        self.order = [n for n in _topo_order(circ) if n in keep]

    def run(self, env):
        circ, amap = self.circ, self.circ.assign_map
        env = dict(env)
        for n in self.order:
            env[n] = _eval_expr(circ, amap[n], env)
        return env


def _input_widths(circ):
    return [(n, circ.width(n)) for n in sorted(circ.inputs)]


def _combo_env(widths, combo):
    env = {}
    shift = 0
    for n, w in reversed(widths):
        env[n] = (combo >> shift) & ((1 << w) - 1)
        shift += w
    return env


def _required_limit(flags, cmd):
    if "--max-input-bits" not in flags:
        raise CliUsageError("%s: missing required flag --max-input-bits" % cmd)
    return _parse_nonneg_int(flags["--max-input-bits"][-1], "--max-input-bits")


def cmd_truth_table(args, flags):
    limit = _required_limit(flags, "truth-table")
    if "--mode" in flags:
        mode = flags["--mode"][-1].strip()
        if mode == "3val":
            raise UnsupportedFeatureError(
                "truth-table supports only --mode 2val")
        if mode != "2val":
            raise CliUsageError("--mode must be one of 2val, 3val; got %r"
                                % mode)
    radix = "bin"
    if "--radix" in flags:
        radix = flags["--radix"][-1].strip()
        if radix not in ("bin", "hex", "dec"):
            raise CliUsageError("--radix must be one of bin, hex, dec; got %r"
                                % radix)
    out_path = flags["-o"][-1] if "-o" in flags else None
    ofmt = None
    if "--out-format" in flags:
        ofmt = flags["--out-format"][-1].strip()
        if ofmt not in ("csv", "json"):
            raise CliUsageError("--out-format must be one of csv, json; "
                                "got %r" % ofmt)
    circ = _load_for(args, flags, "truth-table")
    widths = _input_widths(circ)
    total = sum(w for _, w in widths)
    if total > limit:
        raise InputLimitExceeded(
            "circuit has %d input bits, exceeding --max-input-bits %d"
            % (total, limit))
    ins = sorted(circ.inputs)
    outs = sorted(set(circ.outputs))
    fe = _FastEval(circ, outs)
    header = ins + outs
    csv_lines = [",".join(header)]
    rows = []
    for combo in range(1 << total):
        env = fe.run(_combo_env(widths, combo))
        iv = {n: format_value(env[n], circ.width(n), radix) for n in ins}
        ov = {n: format_value(env[n], circ.width(n), radix) for n in outs}
        rows.append({"inputs": iv, "outputs": ov})
        csv_lines.append(",".join([iv[n] for n in ins] + [ov[n] for n in outs]))
    result = {
        "radix": radix,
        "inputs": [circ.sig(n) for n in ins],
        "outputs": [circ.sig(n) for n in outs],
        "rows": rows,
    }
    csv_text = "\n".join(csv_lines)
    if out_path is not None:
        if ofmt is None:
            ofmt = "json" if out_path.lower().endswith(".json") else "csv"
        if ofmt == "json":
            data = dict({"ok": True, "command": "truth-table"}, **result)
            file_text = json.dumps(data, separators=(",", ":")) + "\n"
        else:
            file_text = csv_text + "\n"
        try:
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(file_text)
        except OSError as e:
            raise CliUsageError("cannot write %s: %s" % (out_path, e))
        return result, ""
    if ofmt == "json":
        data = dict({"ok": True, "command": "truth-table"}, **result)
        return result, json.dumps(data, separators=(",", ":"))
    return result, csv_text


def cmd_equiv(args, flags):
    if len(args) < 2:
        raise CliUsageError("equiv: requires <circuit_a> <circuit_b>")
    if len(args) > 2:
        raise CliUsageError("equiv: unexpected extra arguments: %s"
                            % " ".join(args[2:]))
    limit = _required_limit(flags, "equiv")
    trials = 10000
    if "--trials" in flags:
        trials = _parse_nonneg_int(flags["--trials"][-1], "--trials")
    seed = _get_seed(flags)
    fmt = get_format(flags)
    ca = load_circuit(args[0], fmt)[0]
    cb = load_circuit(args[1], fmt)[0]

    ia = [(n, ca.ranges.get(n, (0, 0))) for n in sorted(set(ca.inputs))]
    ib = [(n, cb.ranges.get(n, (0, 0))) for n in sorted(set(cb.inputs))]
    if ia != ib:
        raise PortMismatchError("circuit inputs do not match")
    if "--outputs" in flags:
        outs = sorted(set(_parse_names(flags["--outputs"][-1])))
        if not outs:
            raise CliUsageError("--outputs requires at least one output name")
        for n in outs:
            if n not in set(ca.outputs) or n not in set(cb.outputs):
                raise PortMismatchError(
                    "output '%s' is not present in both circuits" % n)
            if ca.ranges.get(n, (0, 0)) != cb.ranges.get(n, (0, 0)):
                raise PortMismatchError(
                    "output '%s' has different ranges" % n)
    else:
        oa = [(n, ca.ranges.get(n, (0, 0))) for n in sorted(set(ca.outputs))]
        ob = [(n, cb.ranges.get(n, (0, 0))) for n in sorted(set(cb.outputs))]
        if oa != ob:
            raise PortMismatchError("circuit outputs do not match")
        outs = [n for n, _ in oa]

    res = _equiv_core(ca, cb, outs, limit, trials, seed)
    method, count = res["method"], res["comparisons"]
    if not res["equivalent"]:
        cx = res["counterexample"]
        text = "not equivalent (%s, %d comparisons)\ncounterexample: %s" % (
            method, count, " ".join("%s=%s" % (i["name"], i["value"])
                                    for i in cx["inputs"]))
        return res, text, EXIT_NONEQUIV
    return res, "equivalent (%s, %d comparisons)" % (method, count)


def _equiv_core(ca, cb, outs, limit, trials, seed):
    widths = _input_widths(ca)
    total = sum(w for _, w in widths)
    fa = _FastEval(ca, outs)
    fb = _FastEval(cb, outs)
    if total <= limit:
        method = "exhaustive"

        def gen():
            for combo in range(1 << total):
                yield _combo_env(widths, combo)
    else:
        method = "randomized"
        import random
        rng = random.Random(seed)

        def gen():
            for _ in range(trials):
                yield {n: rng.getrandbits(w) for n, w in widths}

    count = 0
    for env in gen():
        count += 1
        ea = fa.run(env)
        eb = fb.run(env)
        if any(ea[o] != eb[o] for o in outs):
            def vals(c, e, names):
                res = []
                for n in names:
                    s = c.sig(n)
                    s["value"] = format_value(e[n], c.width(n), "bin")
                    res.append(s)
                return res
            cx = {
                "inputs": vals(ca, env, [n for n, _ in widths]),
                "outputs_compared": outs,
                "a_outputs": vals(ca, ea, outs),
                "b_outputs": vals(cb, eb, outs),
            }
            return {"equivalent": False, "method": method,
                    "comparisons": count, "counterexample": cx}
    return {"equivalent": True, "method": method, "comparisons": count}


def _get_seed(flags):
    if "--seed" not in flags:
        return None
    return _parse_nonneg_int(flags["--seed"][-1], "--seed")


# --------------------------------------------------------------------------
# Optimizer (opt)
# --------------------------------------------------------------------------
#
# Expressions are immutable tuples:
#   ("id", w, name)  ("const", w, value)  ("index", w, name, hi, lo)
#   ("call", w, op, args)  ("concat", w, args)

class _ArgW:
    __slots__ = ("width",)

    def __init__(self, w):
        self.width = w


def _ones(w):
    return (1 << w) - 1


class _Opt:
    PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")

    def __init__(self, circ, fanin_limit):
        self.inputs = list(circ.inputs)
        self.outputs = []
        for n in circ.outputs:
            if n not in self.outputs:
                self.outputs.append(n)
        self.ranges = dict(circ.ranges)
        self.fanin_limit = fanin_limit
        self._fmt = {}
        self.assigns = {}
        for a in circ.assignments:
            self.assigns[a.lhs] = self.from_expr(a.expr)
        self.used_names = set(self.inputs) | set(self.outputs) | \
            set(circ.wires) | set(self.assigns)
        self.counter = 0

    # ---------------------------------------------------------- conversion
    def from_expr(self, e):
        if e.kind == "const":
            return ("const", e.width, e.value)
        if e.kind == "id":
            return ("id", e.width, e.value)
        if e.kind == "index":
            return self.mk_index(e.value, e.hi, e.lo)
        args = tuple(self.from_expr(a) for a in e.args)
        if e.kind == "concat":
            return ("concat", e.width, args)
        return self.mk(e.value, args, e.width)

    def fmt(self, n):
        r = self._fmt.get(n)
        if r is not None:
            return r
        k = n[0]
        if k == "const":
            if n[1] == 1:
                r = str(n[2])
            else:
                r = "%d'b%s" % (n[1], format(n[2], "0%db" % n[1]))
        elif k == "id":
            r = n[2]
        elif k == "index":
            if n[3] == n[4]:
                r = "%s[%d]" % (n[2], n[3])
            else:
                r = "%s[%d:%d]" % (n[2], n[3], n[4])
        elif k == "concat":
            r = "{" + ", ".join(self.fmt(a) for a in n[2]) + "}"
        else:
            r = "%s(%s)" % (n[2], ", ".join(self.fmt(a) for a in n[3]))
        self._fmt[n] = r
        return r

    # --------------------------------------------------------- constructors
    def mk_index(self, name, hi, lo):
        msb, lsb = self.ranges.get(name, (0, 0))
        if (hi, lo) == (msb, lsb):
            return ("id", msb - lsb + 1, name)
        return ("index", hi - lo + 1, name, hi, lo)

    def mk(self, op, args, w):
        """Build a call; associative ops are always flattened and sorted."""
        args = tuple(args)
        if op in ASSOC_OPS:
            flat = []
            for a in args:
                if a[0] == "call" and a[2] == op:
                    flat.extend(a[3])
                else:
                    flat.append(a)
            if len(flat) == 1:
                return flat[0]
            flat.sort(key=self.fmt)
            args = tuple(flat)
        return ("call", w, op, args)

    def const(self, w, v):
        return ("const", w, v & _ones(w))

    # ------------------------------------------------------------- helpers
    def rewrite_all(self, fn):
        memo = {}

        def rec(n):
            r = memo.get(n)
            if r is not None:
                return r
            k = n[0]
            if k == "call":
                args = tuple(rec(a) for a in n[3])
                r = fn(self.mk(n[2], args, n[1]) if n[2] in ASSOC_OPS
                       else ("call", n[1], n[2], args))
            elif k == "concat":
                r = fn(("concat", n[1], tuple(rec(a) for a in n[2])))
            else:
                r = fn(n)
            memo[n] = r
            return r

        self.assigns = {k: rec(v) for k, v in self.assigns.items()}

    def snapshot(self):
        return tuple(sorted((k, self.fmt(v)) for k, v in self.assigns.items()))

    def refs(self, n, out):
        k = n[0]
        if k in ("id", "index"):
            out.add(n[2])
        elif k == "call":
            for a in n[3]:
                self.refs(a, out)
        elif k == "concat":
            for a in n[2]:
                self.refs(a, out)
        return out

    def fresh(self, prefix="_f"):
        while True:
            name = "%s%d" % (prefix, self.counter)
            self.counter += 1
            if name not in self.used_names:
                self.used_names.add(name)
                return name

    # -------------------------------------------------------------- passes
    def run_pass(self, name):
        before = self.snapshot()
        getattr(self, "p_" + name)()
        return self.snapshot() != before

    def p_normalize(self):
        def fn(n):
            if n[0] != "call":
                return n
            op, args, w = n[2], n[3], n[1]
            if op == "ITE":
                return ("call", w, "MUX", args)
            if op == "BUF":
                return args[0]
            if op in ("NAND", "NOR", "XNOR"):
                return ("call", w, "NOT", (self.mk(op[1:] if op != "XNOR"
                                                   else "XOR", args, w),))
            return n
        self.rewrite_all(fn)

    def _fold(self, n):
        if n[0] == "concat":
            if all(a[0] == "const" for a in n[2]):
                v = 0
                for a in n[2]:
                    v = (v << a[1]) | a[2]
                return self.const(n[1], v)
            return n
        if n[0] != "call":
            return n
        op, args, w = n[2], n[3], n[1]
        if all(a[0] == "const" for a in args):
            v = _apply_op(op, [a[2] for a in args],
                          [_ArgW(a[1]) for a in args], w)
            return self.const(w, v)
        if op == "NOT" and args[0][0] == "const":
            return self.const(w, ~args[0][2])
        if op in ("MUX", "ITE"):
            s = args[0]
            if s[0] == "const":
                return args[1] if s[2] else args[2]
            if args[1] == args[2]:
                return args[1]
            if w == 1 and args[1][0] == "const" and args[2][0] == "const":
                if args[1][2] == 1 and args[2][2] == 0:
                    return s
                if args[1][2] == 0 and args[2][2] == 1:
                    return ("call", 1, "NOT", (s,))
            return n
        if op in ASSOC_OPS:
            consts = [a for a in args if a[0] == "const"]
            if not consts:
                return n
            rest = [a for a in args if a[0] != "const"]
            full = _ones(w)
            if op == "AND":
                c = full
                for a in consts:
                    c &= a[2]
                if c == 0:
                    return self.const(w, 0)
                if c != full:
                    rest.append(self.const(w, c))
                return self.mk(op, rest, w) if rest else self.const(w, c)
            if op == "OR":
                c = 0
                for a in consts:
                    c |= a[2]
                if c == full:
                    return self.const(w, full)
                if c != 0:
                    rest.append(self.const(w, c))
                return self.mk(op, rest, w) if rest else self.const(w, c)
            c = 0
            for a in consts:
                c ^= a[2]
            if not rest:
                return self.const(w, c)
            if c == full:
                return self._not(self.mk(op, rest, w))
            if c != 0:
                rest.append(self.const(w, c))
            return self.mk(op, rest, w)
        return n

    def _not(self, x):
        if x[0] == "const":
            return self.const(x[1], ~x[2])
        if x[0] == "call" and x[2] == "NOT":
            return x[3][0]
        return ("call", x[1], "NOT", (x,))

    def p_constfold(self):
        self.rewrite_all(self._fold)

    def _alg(self, n):
        if n[0] != "call":
            return n
        op, args, w = n[2], n[3], n[1]
        if op == "NOT":
            a = args[0]
            if a[0] == "call" and a[2] == "NOT":
                return a[3][0]
            return n
        if op == "MUX":
            s, a, b = args
            if a == b:
                return a
            if s[0] == "call" and s[2] == "NOT":
                return ("call", w, "MUX", (s[3][0], b, a))
            return n
        if op not in ASSOC_OPS:
            return n
        if op == "XOR":
            cnt = {}
            for a in args:
                cnt[a] = cnt.get(a, 0) + 1
            rest = [a for a in args if cnt[a] % 2 == 1]
            rest = list(dict.fromkeys(rest))
            if len(rest) == len(args):
                return n
            if not rest:
                return self.const(w, 0)
            return self.mk(op, rest, w)
        # AND / OR
        uniq = list(dict.fromkeys(args))
        dual = "OR" if op == "AND" else "AND"
        aset = set(uniq)
        # complement: x and NOT(x)
        for a in uniq:
            if a[0] == "call" and a[2] == "NOT" and a[3][0] in aset:
                return self.const(w, 0 if op == "AND" else _ones(w))
        # absorption: drop dual-terms that contain another term
        terms = []
        for a in uniq:
            if a[0] == "call" and a[2] == dual:
                terms.append(frozenset(a[3]))
            else:
                terms.append(None)
        keep = []
        for i, a in enumerate(uniq):
            ti = terms[i]
            absorbed = False
            if ti is not None:
                for j, b in enumerate(uniq):
                    if i == j:
                        continue
                    tj = terms[j]
                    if tj is None:
                        if b in ti:
                            absorbed = True
                    elif tj < ti or (tj == ti and j < i):
                        absorbed = True
                    if absorbed:
                        break
            if not absorbed:
                keep.append(a)
        if len(keep) == len(args):
            return n
        return self.mk(op, keep, w)

    def p_algebra(self):
        self.rewrite_all(self._alg)

    def _subst(self, sub):
        """Replace references to names in sub (name -> node)."""
        def fn(n):
            if n[0] == "id" and n[2] in sub:
                return sub[n[2]]
            if n[0] == "index" and n[2] in sub:
                r = sub[n[2]]
                lsb = self.ranges.get(n[2], (0, 0))[1]
                off, wd = n[4] - lsb, n[1]
                if r[0] == "const":
                    return self.const(wd, r[2] >> off)
                if r[0] == "id":
                    l2 = self.ranges.get(r[2], (0, 0))[1]
                    return self.mk_index(r[2], l2 + off + wd - 1, l2 + off)
                if r[0] == "index":
                    l2 = r[4]
                    return self.mk_index(r[2], l2 + off + wd - 1, l2 + off)
                return n
            return n
        self.rewrite_all(fn)

    def p_cse(self):
        outset = set(self.outputs)
        sub = {}
        # an output that merely aliases a wire takes over its expression
        for o in sorted(outset):
            v = self.assigns.get(o)
            if v is not None and v[0] == "id" and v[2] in self.assigns \
                    and v[2] not in outset and v[2] not in sub:
                self.assigns[o] = self.assigns[v[2]]
                sub[v[2]] = ("id", v[1], o)
        if sub:
            for k in sub:
                del self.assigns[k]
            self._subst(sub)
            sub = {}
        # copy propagation of wire aliases
        for k, v in self.assigns.items():
            if k not in outset and v[0] in ("id", "index", "const"):
                sub[k] = v
        # merge identical non-trivial expressions
        groups = {}
        for k, v in self.assigns.items():
            if v[0] in ("call", "concat"):
                groups.setdefault(v, []).append(k)
        for v, names in groups.items():
            if len(names) < 2:
                continue
            outs = sorted(n for n in names if n in outset)
            wires = sorted(n for n in names if n not in outset)
            rep = outs[0] if outs else wires[0]
            ref = ("id", v[1], rep)
            for n in outs:
                if n != rep:
                    self.assigns[n] = ref
            for n in wires:
                if n != rep:
                    sub[n] = ref
        if not sub:
            return
        # resolve chains (acyclic)
        for _ in range(len(sub) + 1):
            changed = False
            for k, v in list(sub.items()):
                if v[0] in ("id", "index") and v[2] in sub and v[2] != k:
                    saved = self.assigns
                    self.assigns = {"_": v}
                    self._subst({v[2]: sub[v[2]]})
                    nv = self.assigns["_"]
                    self.assigns = saved
                    if nv != v:
                        sub[k] = nv
                        changed = True
            if not changed:
                break
        # index substitution of non-simple aliases is impossible; only keep
        # aliases whose index users can be rewritten (all simple here)
        for k in sub:
            del self.assigns[k]
        self._subst(sub)

    def p_dce(self):
        live = set()
        stack = list(self.outputs)
        while stack:
            n = stack.pop()
            if n in live:
                continue
            live.add(n)
            if n in self.assigns:
                stack.extend(self.refs(self.assigns[n], set()))
        self.assigns = {k: v for k, v in self.assigns.items() if k in live}

    def p_fanin(self):
        k = self.fanin_limit
        if k is None:
            return
        new = []

        def split(n):
            if n[0] == "call":
                args = [split(a) for a in n[3]]
                op, w = n[2], n[1]
                if op in ASSOC_OPS:
                    while len(args) > k:
                        nxt = []
                        for i in range(0, len(args), k):
                            grp = args[i:i + k]
                            if len(grp) == 1:
                                nxt.append(grp[0])
                                continue
                            name = self.fresh()
                            self.ranges[name] = (w - 1, 0)
                            new.append((name, ("call", w, op, tuple(grp))))
                            nxt.append(("id", w, name))
                        args = nxt
                    args.sort(key=self.fmt)
                return ("call", n[1], n[2], tuple(args))
            if n[0] == "concat":
                return ("concat", n[1], tuple(split(a) for a in n[2]))
            return n

        for name in list(self.assigns):
            self.assigns[name] = split(self.assigns[name])
        for name, v in new:
            self.assigns[name] = v

    # -------------------------------------------------------------- output
    def order(self):
        import heapq
        names = set(self.assigns)
        deps = {n: self.refs(v, set()) & names
                for n, v in self.assigns.items()}
        users = {n: [] for n in names}
        for n, ds in deps.items():
            for d in ds:
                users[d].append(n)
        count = {n: len(ds) for n, ds in deps.items()}
        heap = [n for n in names if count[n] == 0]
        heapq.heapify(heap)
        out = []
        while heap:
            n = heapq.heappop(heap)
            out.append(n)
            for u in users[n]:
                count[u] -= 1
                if count[u] == 0:
                    heapq.heappush(heap, u)
        return out

    def rename_compact(self):
        order = self.order()
        outset = set(self.outputs)
        reserved = set(self.inputs) | outset
        mapping = {}
        i = 0
        for n in order:
            if n in outset:
                continue
            while "n%d" % i in reserved:
                i += 1
            mapping[n] = "n%d" % i
            i += 1
        ranges = dict(self.ranges)
        for old, newn in mapping.items():
            ranges[newn] = self.ranges.get(old, (0, 0))

        def fn(n):
            if n[0] == "id" and n[2] in mapping:
                return ("id", n[1], mapping[n[2]])
            if n[0] == "index" and n[2] in mapping:
                return ("index", n[1], mapping[n[2]], n[3], n[4])
            return n
        self.rewrite_all(fn)
        self.assigns = {mapping.get(k, k): v for k, v in self.assigns.items()}
        self.ranges = ranges
        return [mapping.get(n, n) for n in order]

    def decl(self, n):
        msb, lsb = self.ranges.get(n, (0, 0))
        if (msb, lsb) == (0, 0):
            return n
        return "%s[%d:%d]" % (n, msb, lsb)

    def to_circ_text(self, order):
        outset = set(self.outputs)
        wires = [n for n in order if n not in outset]
        lines = []
        if self.inputs:
            lines.append("input " + " ".join(self.decl(n)
                                             for n in sorted(self.inputs)))
        lines.append("output " + " ".join(self.decl(n)
                                          for n in sorted(self.outputs)))
        if wires:
            lines.append("wire " + " ".join(self.decl(n) for n in wires))
        lines.append("")
        for n in order:
            lines.append("%s = %s" % (n, self.fmt(self.assigns[n])))
        return "\n".join(lines) + "\n"

    def sig(self, n):
        msb, lsb = self.ranges.get(n, (0, 0))
        return {"name": n, "msb": msb, "lsb": lsb}

    def to_json_text(self, order):
        outset = set(self.outputs)
        obj = {
            "format_version": 1,
            "inputs": [self.sig(n) for n in sorted(self.inputs)],
            "outputs": [self.sig(n) for n in sorted(self.outputs)],
            "wires": [self.sig(n) for n in order if n not in outset],
            "assignments": [{"lhs": n, "rhs": self.fmt(self.assigns[n])}
                            for n in order],
        }
        return json.dumps(obj, indent=2) + "\n"

    def is_scalar(self):
        names = set(self.inputs) | set(self.outputs) | set(self.assigns)
        return all(self.ranges.get(n, (0, 0)) == (0, 0) for n in names)

    def lower_bench(self):
        """Rewrite assignments into single-gate BENCH form (scalar only)."""
        new = {}
        consts = {}

        def ref(name):
            return ("id", 1, name)

        def const_sig(v):
            if v in consts:
                return consts[v]
            if not self.inputs:
                raise UnsupportedFeatureError(
                    "BENCH format cannot express constants in a circuit "
                    "without inputs")
            i = ref(sorted(self.inputs)[0])
            name = self.fresh("_b")
            new[name] = ("call", 1, "XOR" if v == 0 else "XNOR", (i, i))
            consts[v] = ref(name)
            return consts[v]

        def sig(n):
            k = n[0]
            if k in ("id", "index"):
                return ref(n[2])
            if k == "const":
                return const_sig(n[2])
            name = self.fresh("_b")
            new[name] = gate(n)
            return ref(name)

        def call(op, args):
            return ("call", 1, op, tuple(args))

        def gate(n):
            k = n[0]
            if k in ("id", "index"):
                return ref(n[2])
            if k == "const":
                return const_sig(n[2])
            if k == "concat":
                return gate(n[2][0])
            op, args = n[2], n[3]
            if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "BUF"):
                return sig(args[0])
            if op == "EQ":
                return call("XNOR", [sig(a) for a in args])
            if op in ("MUX", "ITE"):
                s, a, b = (sig(x) for x in args)
                ns = self.fresh("_b")
                new[ns] = call("NOT", [s])
                t1 = self.fresh("_b")
                new[t1] = call("AND", sorted([a, s], key=self.fmt))
                t2 = self.fresh("_b")
                new[t2] = call("AND", sorted([b, ref(ns)], key=self.fmt))
                return call("OR", sorted([ref(t1), ref(t2)], key=self.fmt))
            return call(op, [sig(a) for a in args])

        for name in sorted(self.assigns):
            new[name] = gate(self.assigns[name])
        self.assigns = new

    def to_bench_text(self, order):
        lines = ["INPUT(%s)" % n for n in sorted(self.inputs)]
        lines += ["OUTPUT(%s)" % n for n in sorted(self.outputs)]
        for n in order:
            g = self.assigns[n]
            if g[0] == "id":
                lines.append("%s = BUF(%s)" % (n, g[2]))
            else:
                lines.append("%s = %s(%s)" % (
                    n, g[2], ",".join(a[2] for a in g[3])))
        return "\n".join(lines) + "\n"


PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce"],
    "clean": ["normalize", "constfold", "algebra", "cse", "dce"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "dce"],
}


def compute_stats(circ):
    amap = circ.assign_map
    edges = sum(len(_deps(a.expr)) for a in circ.assignments)
    depth_of = {}
    for n in _topo_order(circ):
        ds = [depth_of[d] for d in _deps(amap[n]) if d in depth_of]
        depth_of[n] = 1 + max(ds, default=0)
    depth = max((depth_of.get(o, 0) for o in circ.outputs), default=0)
    hist = {k: 0 for k in HIST_KEYS}
    for a in circ.assignments:
        cat = op_category(a.expr)
        hist[cat] = hist.get(cat, 0) + 1
    return {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len(circ.wires),
        "assignments_count": len(circ.assignments),
        "edges_count": edges,
        "depth": depth,
        "op_histogram": hist,
    }


def _write_file(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        raise CliUsageError("cannot write %s: %s" % (path, e))


def cmd_opt(args, flags):
    if "-o" not in flags:
        raise CliUsageError("opt: missing required flag -o <out_file>")
    out_path = flags["-o"][-1]
    if "--out-format" in flags:
        ofmt = flags["--out-format"][-1].strip()
        if ofmt not in ("circ", "json", "bench"):
            raise CliUsageError("--out-format must be one of circ, json, "
                                "bench; got %r" % ofmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext not in EXTENSIONS:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r "
                "(use --out-format circ|json|bench)" % ext)
        ofmt = EXTENSIONS[ext]
    if "--passes" in flags:
        passes = _parse_names(flags["--passes"][-1])
        for p in passes:
            if p not in _Opt.PASSES:
                raise CliUsageError("unknown pass %r (expected one of %s)"
                                    % (p, ", ".join(_Opt.PASSES)))
    else:
        pipeline = "default"
        if "--pipeline" in flags:
            pipeline = flags["--pipeline"][-1].strip()
        if pipeline not in PIPELINES:
            raise CliUsageError("--pipeline must be one of default, clean, "
                                "area, depth; got %r" % pipeline)
        passes = PIPELINES[pipeline]
    max_iters = 6
    if "--max-iters" in flags:
        max_iters = _parse_nonneg_int(flags["--max-iters"][-1], "--max-iters")
    fanin = None
    if "--fanin-limit" in flags:
        fl = flags["--fanin-limit"][-1].strip()
        if fl not in ("none", "2", "3", "4"):
            raise CliUsageError("--fanin-limit must be one of none, 2, 3, 4; "
                                "got %r" % fl)
        fanin = None if fl == "none" else int(fl)
    rename = "keep"
    if "--rename" in flags:
        rename = flags["--rename"][-1].strip()
        if rename not in ("keep", "compact"):
            raise CliUsageError("--rename must be one of keep, compact; "
                                "got %r" % rename)
    verify = "--verify" in flags
    limit = trials = seed = None
    if verify:
        limit = _required_limit(flags, "opt --verify")
        trials = 10000
        if "--trials" in flags:
            trials = _parse_nonneg_int(flags["--trials"][-1], "--trials")
        seed = _get_seed(flags)
    report_path = flags["--report"][-1] if "--report" in flags else None

    circ = _load_for(args, flags, "opt")
    opt = _Opt(circ, fanin)
    log = []
    for _ in range(max_iters):
        any_change = False
        for p in passes:
            ch = opt.run_pass(p)
            log.append({"name": p, "changed": ch})
            any_change = any_change or ch
        if not any_change:
            break
    if fanin is not None:
        opt.p_fanin()
    if ofmt == "bench":
        if not opt.is_scalar():
            raise UnsupportedFeatureError(
                "BENCH format requires scalar-only circuits")
        opt.lower_bench()
    if rename == "compact":
        order = opt.rename_compact()
    else:
        order = opt.order()

    if ofmt == "bench":
        text = opt.to_bench_text(order)
    elif ofmt == "json":
        text = opt.to_json_text(order)
    else:
        text = opt.to_circ_text(order)
    _write_file(out_path, text)
    out_circ = load_circuit(out_path, ofmt)[0]

    if verify:
        outs = sorted(set(circ.outputs))
        res = _equiv_core(circ, out_circ, outs, limit, trials, seed)
        if not res["equivalent"]:
            cx = res["counterexample"]
            text = "verification failed: not equivalent\ncounterexample: " + \
                " ".join("%s=%s" % (i["name"], i["value"])
                         for i in cx["inputs"])
            return ({"equivalent": False, "counterexample": cx}, text,
                    EXIT_NONEQUIV)

    result = {"out_path": out_path}
    if report_path is not None:
        rep = {
            "input_stats": compute_stats(circ),
            "output_stats": compute_stats(out_circ),
            "passes": log,
        }
        _write_file(report_path, json.dumps(rep, indent=2) + "\n")
        result["report_path"] = report_path
    return result, ""


COMMANDS = {
    "opt": cmd_opt,
    "check": cmd_check,
    "eval": cmd_eval,
    "stats": cmd_stats,
    "lint": cmd_lint,
    "dot": cmd_dot,
    "cone": cmd_cone,
    "truth-table": cmd_truth_table,
    "equiv": cmd_equiv,
}

# command -> {flag: takes_value}
COMMAND_FLAGS = {
    "check": {"--format": True},
    "eval": {"--format": True,"--set": True, "--default": True, "--allow-extra": False,
             "--radix": True, "--mode": True},
    "stats": {"--format": True},
    "lint": {"--format": True, "--max-input-bits": True},
    "dot": {"--format": True, "-o": True, "--cone": True},
    "cone": {"--format": True, "-o": True, "--outputs": True,
             "--out-format": True},
    "truth-table": {"--format": True, "--max-input-bits": True,
                    "--radix": True, "-o": True, "--out-format": True,
                    "--mode": True},
    "equiv": {"--format": True, "--max-input-bits": True, "--trials": True,
              "--outputs": True},
    "opt": {"--format": True, "-o": True, "--out-format": True,
            "--pipeline": True, "--passes": True, "--max-iters": True,
            "--fanin-limit": True, "--rename": True, "--verify": False,
            "--max-input-bits": True, "--trials": True, "--report": True},
}
for _f in COMMAND_FLAGS.values():
    _f["--seed"] = True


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
        _get_seed(flags)
        ret = COMMANDS[name](positional[1:], flags)
        code = ret[2] if len(ret) > 2 else EXIT_OK
        result, text = ret[0], ret[1]
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            emit_json(out)
        elif text:
            sys.stdout.write(text + "\n")
        return code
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
