#!/usr/bin/env python3
"""circopt - combinational circuit checker / optimizer CLI."""

import json
import os
import re
import sys

VERSION = "circopt 0.1.0"

HELP_TEXT = """usage: circopt.py [--help] [--version] [--json] <command> [args]

Commands:
  check <file> [--format auto|circ|json|bench]
                        Parse and validate a circuit file
  eval <file> [--set name=value ...] [--default 0|1] [--allow-extra]
                [--radix bin|hex|dec] [--mode 2val|3val]
                [--format auto|circ|json|bench]
                        Evaluate the circuit (2- or 3-valued) for the given inputs
  stats <file> [--format ...]
                        Print structural metrics and an operator histogram
  lint <file> [--format ...] [--max-input-bits N]
                        Warn about unused inputs and constant outputs
  dot <file> -o <dot_file> [--format ...] [--cone out1,out2,...]
                        Export the circuit as a Graphviz DOT graph
  cone <file> -o <out_file> --outputs y,z [--out-format circ|json]
                        Extract the cone of the given outputs (canonical form)
  truth-table <file> --max-input-bits N [--radix bin|hex|dec]
                [-o <path>] [--out-format csv|json]
                        Print an exhaustive 2val truth table
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z]
                        Check functional equivalence (exit 10 if different)
  opt <file> -o <out_file> [--out-format circ|json|bench]
                [--pipeline default|clean|area|depth]
                [--passes normalize,constfold,algebra,cse,dce,fanin]
                [--max-iters K] [--fanin-limit none|2|3|4]
                [--rename keep|compact] [--report report.json]
                [--verify --max-input-bits N [--trials T]]
                        Optimize the circuit (verify: exit 10 if not equivalent)

Formats (auto-detected by extension): .circ, .json, .bench

Global flags:
  --help                Show this help and exit
  --version             Show version and exit
  --json                Emit exactly one JSON object on stdout
  --seed S              Seed for randomized checks (non-negative integer)

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CircError(Exception):
    type_name = "CircError"
    exit_code = 4

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


class CliUsageError(CircError):
    type_name = "CliUsageError"
    exit_code = 1


class CircFileNotFoundError(CircError):
    type_name = "FileNotFoundError"
    exit_code = 1


class CircParseError(CircError):
    type_name = "CircParseError"
    exit_code = 2


class MissingInputError(CircError):
    type_name = "MissingInputError"
    exit_code = 1


class UnknownInputError(CircError):
    type_name = "UnknownInputError"
    exit_code = 1


class InputValueParseError(CircError):
    type_name = "InputValueParseError"
    exit_code = 2


class RadixNotAllowedIn3ValError(CircError):
    type_name = "RadixNotAllowedIn3ValError"
    exit_code = 1


class UnknownInputFormatError(CircError):
    type_name = "UnknownInputFormatError"
    exit_code = 1


class JsonParseError(CircError):
    type_name = "JsonParseError"
    exit_code = 2


class BenchParseError(CircError):
    type_name = "BenchParseError"
    exit_code = 2


class ValidationError(CircError):
    exit_code = 3


def _verr(name):
    return type(name, (ValidationError,), {"type_name": name})


DeclarationAfterAssignmentError = _verr("DeclarationAfterAssignmentError")
DuplicateNameError = _verr("DuplicateNameError")
UndefinedNameError = _verr("UndefinedNameError")
UnassignedSignalError = _verr("UnassignedSignalError")
InputAssignmentError = _verr("InputAssignmentError")
MultipleAssignmentError = _verr("MultipleAssignmentError")
ArityError = _verr("ArityError")
CycleError = _verr("CycleError")
WidthMismatchError = _verr("WidthMismatchError")
IndexOutOfBoundsError = _verr("IndexOutOfBoundsError")
InputWidthMismatchError = _verr("InputWidthMismatchError")
JsonSchemaError = _verr("JsonSchemaError")
RedefinitionError = _verr("RedefinitionError")


# ---------------------------------------------------------------------------
# .circ parsing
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


class Tok:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # 'id', 'num', 'punct'
        self.text = text
        self.col = col  # 1-based


_HEX = "0123456789abcdefABCDEF"


def parse_literal(text):
    """Parse a literal; return (value, width). Raise ValueError on bad input."""
    if text in ("0", "1"):
        return int(text), 1
    if "'" in text:
        size_s, rest = text.split("'", 1)
        if not size_s.isdigit() or not rest:
            raise ValueError("malformed sized literal %r" % text)
        width = int(size_s)
        if width < 1:
            raise ValueError("literal width must be >= 1 in %r" % text)
        base = rest[0].lower()
        digits = rest[1:].replace("_", "")
        if not digits:
            raise ValueError("literal %r has no digits" % text)
        if base == "b":
            if any(c not in "01" for c in digits):
                raise ValueError("invalid binary digits in %r" % text)
            value = int(digits, 2)
        elif base == "h":
            if any(c not in _HEX for c in digits):
                raise ValueError("invalid hex digits in %r" % text)
            value = int(digits, 16)
        elif base == "d":
            if not digits.isdigit() or not digits.isascii():
                raise ValueError("invalid decimal digits in %r" % text)
            value = int(digits, 10)
        else:
            raise ValueError("unknown literal base %r in %r" % (rest[0], text))
        if value >= (1 << width):
            raise ValueError(
                "literal %r value %d does not fit in %d bit(s)" % (text, value, width)
            )
        return value, width
    if len(text) >= 2 and text[0] == "0" and text[1] in "bB":
        digits = text[2:].replace("_", "")
        if not digits or any(c not in "01" for c in digits):
            raise ValueError("invalid binary literal %r" % text)
        return int(digits, 2), len(digits)
    if len(text) >= 2 and text[0] == "0" and text[1] in "xX":
        digits = text[2:].replace("_", "")
        if not digits or any(c not in _HEX for c in digits):
            raise ValueError("invalid hex literal %r" % text)
        return int(digits, 16), 4 * len(digits)
    raise ValueError("invalid literal %r" % text)


# Raw expression AST nodes:
#   ("lit", value, line, col, width)
#   ("id", name, line, col)
#   ("index", name, idx, line, col)
#   ("slice", name, hi, lo, line, col)
#   ("concat", [args], line, col)
#   ("call", OPNAME, [args], line, col)


def _tokenize(line_text, lineno, path):
    toks = []
    i = 0
    n = len(line_text)
    while i < n:
        c = line_text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (line_text[j].isalnum() or line_text[j] == "_"):
                j += 1
            toks.append(Tok("id", line_text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and line_text[j].isdigit():
                j += 1
            if j < n and line_text[j] == "'":
                j += 1
            while j < n and (line_text[j].isalnum() or line_text[j] == "_"):
                j += 1
            toks.append(Tok("num", line_text[i:j], i + 1))
            i = j
            continue
        if c in "(),=[]:{}":
            toks.append(Tok("punct", c, i + 1))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _ExprParser:
    def __init__(self, toks, start, line_text, lineno, path):
        self.toks = toks
        self.pos = start
        self.lineno = lineno
        self.path = path
        self.eol_col = max(1, len(line_text.rstrip()))

    def _err(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        return CircParseError(msg, self.path, self.lineno, col)

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is not None:
            self.pos += 1
        return t

    def _is(self, tok, text):
        return tok is not None and tok.kind == "punct" and tok.text == text

    def expect(self, text):
        t = self.next()
        if not self._is(t, text):
            if t is None:
                raise self._err("unexpected end of line, expected %r" % text)
            raise self._err("expected %r, got %r" % (text, t.text), t)
        return t

    def parse_int(self):
        t = self.next()
        if t is None:
            raise self._err("unexpected end of line, expected integer")
        if t.kind != "num" or not t.text.isdigit() or not t.text.isascii():
            raise self._err("expected integer, got %r" % t.text, t)
        return int(t.text)

    def parse_list(self, close):
        args = []
        if self._is(self.peek(), close):
            self.next()
            return args
        while True:
            args.append(self.parse_expr())
            sep = self.next()
            if sep is None:
                raise self._err("unexpected end of line, expected ',' or %r" % close)
            if self._is(sep, ","):
                continue
            if self._is(sep, close):
                return args
            raise self._err("expected ',' or %r, got %r" % (close, sep.text), sep)

    def parse_expr(self):
        t = self.next()
        if t is None:
            raise self._err("unexpected end of line, expected expression")
        if t.kind == "num":
            try:
                value, width = parse_literal(t.text)
            except ValueError as ex:
                raise self._err(str(ex), t)
            return ("lit", value, self.lineno, t.col, width)
        if self._is(t, "{"):
            args = self.parse_list("}")
            if not args:
                raise self._err("empty concatenation", t)
            return ("concat", args, self.lineno, t.col)
        if t.kind == "id":
            nxt = self.peek()
            if self._is(nxt, "("):
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self._err("unknown operator %r" % t.text, t)
                self.next()
                args = self.parse_list(")")
                return ("call", op, args, self.lineno, t.col)
            if t.text == "X":
                raise self._err("literal X is not allowed in .circ files", t)
            if self._is(nxt, "["):
                self.next()
                hi = self.parse_int()
                if self._is(self.peek(), ":"):
                    self.next()
                    lo = self.parse_int()
                    self.expect("]")
                    return ("slice", t.text, hi, lo, self.lineno, t.col)
                self.expect("]")
                return ("index", t.text, hi, self.lineno, t.col)
            return ("id", t.text, self.lineno, t.col)
        raise self._err("unexpected token %r, expected expression" % t.text, t)


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.ranges = {}  # name -> (msb, lsb)
        self.assignments = []  # (lhs, typed_expr, line, col)

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1


def _parse_decl_names(toks, raw, lineno, path):
    names = []  # (name, col, msb, lsb)
    p = _ExprParser(toks, 1, raw, lineno, path)
    while p.peek() is not None:
        t = p.next()
        if t.kind != "id":
            raise CircParseError(
                "expected identifier in declaration, got %r" % t.text, path, lineno, t.col
            )
        if t.text == "X":
            raise CircParseError(
                "'X' is reserved and cannot be used as a signal name", path, lineno, t.col
            )
        msb, lsb = 0, 0
        if p._is(p.peek(), "["):
            br = p.next()
            msb = p.parse_int()
            p.expect(":")
            lsb = p.parse_int()
            p.expect("]")
            if msb < lsb:
                raise CircParseError(
                    "invalid range [%d:%d] for %r (msb must be >= lsb)" % (msb, lsb, t.text),
                    path, lineno, br.col,
                )
        names.append((t.text, t.col, msb, lsb))
    return names


def parse_circ(text, path):
    """Parse .circ text into a raw structure (syntax only)."""
    decls = []  # (kind, [(name, col, msb, lsb)], line)
    assigns = []  # (lhs, lhs_col, expr, line)
    order = []  # ("decl"|"assign", index)
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = _tokenize(raw, lineno, path)
        if not toks:
            continue
        first = toks[0]
        is_decl = (
            first.kind == "id"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            names = _parse_decl_names(toks, raw, lineno, path)
            if not names:
                raise CircParseError(
                    "declaration requires at least one name",
                    path, lineno, max(1, len(raw.rstrip())),
                )
            order.append(("decl", len(decls)))
            decls.append((first.text.lower(), names, lineno))
            continue
        # assignment
        if first.kind != "id":
            raise CircParseError(
                "expected declaration or assignment, got %r" % first.text,
                path, lineno, first.col,
            )
        if first.text == "X":
            raise CircParseError("literal X is not allowed", path, lineno, first.col)
        if len(toks) < 2 or toks[1].kind != "punct" or toks[1].text != "=":
            bad = toks[1] if len(toks) > 1 else None
            col = bad.col if bad else max(1, len(raw.rstrip()))
            raise CircParseError("expected '='", path, lineno, col)
        ep = _ExprParser(toks, 2, raw, lineno, path)
        expr = ep.parse_expr()
        extra = ep.peek()
        if extra is not None:
            raise CircParseError(
                "unexpected trailing token %r" % extra.text, path, lineno, extra.col
            )
        order.append(("assign", len(assigns)))
        assigns.append((first.text, first.col, expr, lineno))
    return decls, assigns, order


def validate_circ(decls, assigns, order, path):
    # Declarations must precede assignments.
    seen_assign = False
    for kind, idx in order:
        if kind == "assign":
            seen_assign = True
        elif seen_assign:
            _, names, line = decls[idx]
            raise DeclarationAfterAssignmentError(
                "declaration after assignment", path, line, names[0][1] if names else None
            )

    circ = Circuit()
    kinds = {}
    for kind, names, line in decls:
        for name, col, msb, lsb in names:
            if name in kinds:
                raise DuplicateNameError(
                    "duplicate name %r (already declared as %s)" % (name, kinds[name]),
                    path, line, col,
                )
            kinds[name] = kind
            circ.ranges[name] = (msb, lsb)
            {"input": circ.inputs, "output": circ.outputs, "wire": circ.wires}[kind].append(name)

    def check_names(e):
        tag = e[0]
        if tag in ("id", "index", "slice"):
            if e[1] not in kinds:
                raise UndefinedNameError("undefined name %r" % e[1], path, e[-2], e[-1])
        elif tag == "concat":
            for a in e[1]:
                check_names(a)
        elif tag == "call":
            op, args = e[1], e[2]
            lo, hi = OPERATORS[op]
            if len(args) < lo or (hi is not None and len(args) > hi):
                want = ("exactly %d" % lo) if hi == lo else ("at least %d" % lo)
                raise ArityError(
                    "%s expects %s argument(s), got %d" % (op, want, len(args)),
                    path, e[3], e[4],
                )
            for a in args:
                check_names(a)

    assigned = {}
    for lhs, lcol, expr, line in assigns:
        if lhs not in kinds:
            raise UndefinedNameError("assignment to undeclared name %r" % lhs, path, line, lcol)
        if kinds[lhs] == "input":
            raise InputAssignmentError("cannot assign to input %r" % lhs, path, line, lcol)
        if lhs in assigned:
            first = assigned[lhs]
            raise MultipleAssignmentError(
                "%r assigned multiple times" % lhs
                + ("" if first is None else " (first at line %d)" % first),
                path, line, lcol,
            )
        assigned[lhs] = line
        check_names(expr)

    for name in circ.outputs + circ.wires:
        if name not in assigned:
            raise UnassignedSignalError(
                "%s %r is never assigned" % (kinds[name], name), path
            )

    def typed(e):
        """Width-check a raw expression; return a typed node (tag, ..., width)."""
        tag = e[0]
        if tag == "lit":
            return ("lit", e[1], e[4])
        if tag == "id":
            return ("ref", e[1], circ.width(e[1]))
        if tag in ("index", "slice"):
            name = e[1]
            msb, lsb = circ.ranges[name]
            if tag == "index":
                hi = lo = e[2]
                desc = "index [%d]" % hi
            else:
                hi, lo = e[2], e[3]
                desc = "slice [%d:%d]" % (hi, lo)
            line, col = e[-2], e[-1]
            if hi < lo:
                raise IndexOutOfBoundsError(
                    "%s of %r has msb < lsb" % (desc, name), path, line, col
                )
            if hi > msb or lo < lsb:
                raise IndexOutOfBoundsError(
                    "%s out of bounds for %r[%d:%d] (width %d)"
                    % (desc, name, msb, lsb, msb - lsb + 1),
                    path, line, col,
                )
            return ("bits", name, lo - lsb, hi - lo + 1)
        if tag == "concat":
            parts = [typed(a) for a in e[1]]
            return ("concat", parts, sum(p[-1] for p in parts))
        op, line, col = e[1], e[3], e[4]
        args = [typed(a) for a in e[2]]
        widths = [a[-1] for a in args]
        if op in ("NOT", "BUF"):
            w = widths[0]
        elif op in BITWISE_OPS or op == "EQ":
            for k, wk in enumerate(widths[1:], start=2):
                if wk != widths[0]:
                    raise WidthMismatchError(
                        "%s operand widths differ: operand 1 has width %d, operand %d has width %d"
                        % (op, widths[0], k, wk),
                        path, line, col,
                    )
            w = 1 if op == "EQ" else widths[0]
        elif op in ("MUX", "ITE"):
            if widths[0] != 1:
                raise WidthMismatchError(
                    "%s selector must have width 1, got width %d" % (op, widths[0]),
                    path, line, col,
                )
            if widths[1] != widths[2]:
                raise WidthMismatchError(
                    "%s data operand widths differ: %d vs %d" % (op, widths[1], widths[2]),
                    path, line, col,
                )
            w = widths[1]
        else:  # reductions
            w = 1
        return ("op", op, args, w)

    for lhs, lcol, expr, line in assigns:
        t = typed(expr)
        lw = circ.width(lhs)
        if t[-1] != lw:
            raise WidthMismatchError(
                "width mismatch in assignment to %r: declared width %d, expression width %d"
                % (lhs, lw, t[-1]),
                path, line, lcol,
            )
        circ.assignments.append((lhs, t, line, lcol))

    _check_cycles(circ, path)
    return circ


def _expr_deps(e, out):
    tag = e[0]
    if tag in ("ref", "bits"):
        out.append(e[1])
    elif tag == "concat":
        for a in e[1]:
            _expr_deps(a, out)
    elif tag == "op":
        for a in e[2]:
            _expr_deps(a, out)
    return out


def _check_cycles(circ, path):
    deps = {}
    lines = {}
    for lhs, expr, line, _ in circ.assignments:
        seen = []
        for d in _expr_deps(expr, []):
            if d not in seen:
                seen.append(d)
        deps[lhs] = seen
        lines[lhs] = line
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in deps:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        pathlist = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if d not in deps:
                    continue  # input
                if color[d] == GRAY:
                    i = pathlist.index(d)
                    cyc = pathlist[i:] + [d]
                    raise CycleError(
                        "combinational cycle detected: " + " -> ".join(cyc),
                        path, lines.get(d),
                    )
                if color[d] == WHITE:
                    color[d] = GRAY
                    stack.append((d, iter(deps[d])))
                    pathlist.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                pathlist.pop()


def _read_text(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise CircFileNotFoundError("file not found: %s" % path, path)
    except IsADirectoryError:
        raise CircFileNotFoundError("not a file: %s" % path, path)
    except UnicodeDecodeError as ex:
        raise CircParseError("file is not valid UTF-8: %s" % ex, path, 1, 1)
    except OSError as ex:
        raise CircFileNotFoundError("cannot read %s: %s" % (path, ex), path)
    return text


def load_circ(path):
    text = _read_text(path)
    decls, assigns, order = parse_circ(text, path)
    return validate_circ(decls, assigns, order, path)


# ---------------------------------------------------------------------------
# Input formats: auto-detection, JSON, BENCH
# ---------------------------------------------------------------------------

FORMATS = ("auto", "circ", "json", "bench")
_EXT_FORMATS = {".circ": "circ", ".json": "json", ".bench": "bench"}
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def detect_format(path, fmt):
    if fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext not in _EXT_FORMATS:
        raise UnknownInputFormatError(
            "cannot determine input format from extension %r of %s "
            "(use --format circ|json|bench)" % (ext, path),
            path,
        )
    return _EXT_FORMATS[ext]


def load_circuit(path, fmt="auto"):
    """Load a circuit in the given (or auto-detected) format; return (circ, fmt)."""
    fmt = detect_format(path, fmt)
    text = _read_text(path)
    if fmt == "json":
        return parse_json_circuit(text, path), fmt
    if fmt == "bench":
        return parse_bench(text, path), fmt
    decls, assigns, order = parse_circ(text, path)
    return validate_circ(decls, assigns, order, path), fmt


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def parse_json_circuit(text, path):
    try:
        doc = json.loads(text)
    except ValueError as ex:
        line = getattr(ex, "lineno", None)
        col = getattr(ex, "colno", None)
        msg = getattr(ex, "msg", None) or str(ex)
        raise JsonParseError("invalid JSON: %s" % msg, path, line, col)

    def bad(msg):
        return JsonSchemaError(msg, path)

    if not isinstance(doc, dict):
        raise bad("top-level JSON value must be an object")
    if "format_version" not in doc:
        raise bad("missing required key 'format_version'")
    fv = doc["format_version"]
    if not _is_int(fv) or fv != 1:
        raise bad("unsupported format_version %s (expected 1)" % json.dumps(fv))
    for key in ("inputs", "outputs", "assignments"):
        if key not in doc:
            raise bad("missing required key %r" % key)
    for key in ("inputs", "outputs", "wires", "assignments"):
        if key in doc and not isinstance(doc[key], list):
            raise bad("%r must be an array" % key)

    decls = []
    for key, kind in (("inputs", "input"), ("outputs", "output"), ("wires", "wire")):
        names = []
        for i, port in enumerate(doc.get(key, [])):
            where = "%s[%d]" % (key, i)
            if not isinstance(port, dict):
                raise bad("%s must be an object" % where)
            for f in ("name", "msb", "lsb"):
                if f not in port:
                    raise bad("%s is missing required key %r" % (where, f))
            name, msb, lsb = port["name"], port["msb"], port["lsb"]
            if not isinstance(name, str) or not _IDENT_RE.match(name):
                raise bad("%s.name must be an identifier string" % where)
            if name == "X":
                raise bad("%s: 'X' is reserved and cannot be used as a signal name" % where)
            if not _is_int(msb) or not _is_int(lsb):
                raise bad("%s.msb and .lsb must be integers" % where)
            if lsb < 0 or msb < lsb:
                raise bad("%s: invalid range [%d:%d] (need msb >= lsb >= 0)" % (where, msb, lsb))
            names.append((name, None, msb, lsb))
        if names:
            decls.append((kind, names, None))

    assigns = []
    for i, a in enumerate(doc["assignments"]):
        where = "assignments[%d]" % i
        if not isinstance(a, dict):
            raise bad("%s must be an object" % where)
        for f in ("lhs", "rhs"):
            if f not in a:
                raise bad("%s is missing required key %r" % (where, f))
            if not isinstance(a[f], str):
                raise bad("%s.%s must be a string" % (where, f))
        lhs, rhs = a["lhs"], a["rhs"]
        if not _IDENT_RE.match(lhs):
            raise bad("%s.lhs must be an identifier" % where)
        try:
            toks = _tokenize(rhs, None, path)
            ep = _ExprParser(toks, 0, rhs, None, path)
            expr = ep.parse_expr()
            extra = ep.peek()
            if extra is not None:
                raise CircParseError(
                    "unexpected trailing token %r" % extra.text, path, None, extra.col
                )
        except CircParseError as ex:
            ex.message = "%s.rhs: %s" % (where, ex.message)
            ex.line = None
            ex.col = None
            raise
        assigns.append((lhs, None, expr, None))

    order = [("decl", k) for k in range(len(decls))] + [
        ("assign", k) for k in range(len(assigns))
    ]
    return validate_circ(decls, assigns, order, path)


BENCH_OPERATORS = {
    "NOT": (1, 1),
    "BUF": (1, 1),
    "AND": (2, None),
    "OR": (2, None),
    "XOR": (2, None),
    "NAND": (2, None),
    "NOR": (2, None),
    "XNOR": (2, None),
}

_BENCH_TOKEN_RE = re.compile(r"\s*(?:([A-Za-z_][A-Za-z0-9_]*)|([0-9][A-Za-z0-9_']*)|(\S))")


def _bench_tokenize(line, lineno, path):
    toks = []
    pos = 0
    while True:
        m = _BENCH_TOKEN_RE.match(line, pos)
        if m is None:
            break
        if m.group(1):
            toks.append(Tok("id", m.group(1), m.start(1) + 1))
        elif m.group(2):
            raise BenchParseError(
                "literals are not allowed in BENCH files: %r" % m.group(2),
                path, lineno, m.start(2) + 1,
            )
        else:
            c = m.group(3)
            col = m.start(3) + 1
            if c in "[]":
                raise BenchParseError(
                    "'%s' is not allowed in BENCH identifiers (scalar-only format)" % c,
                    path, lineno, col,
                )
            if c not in "(),=":
                raise BenchParseError("unexpected character %r" % c, path, lineno, col)
            toks.append(Tok("punct", c, col))
        pos = m.end()
    return toks


def parse_bench(text, path):
    inputs = []  # (name, line, col)
    outputs = []
    assigns = []  # (lhs, expr, line, col)

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0]
        if not line.strip():
            continue
        toks = _bench_tokenize(line, lineno, path)
        eol = max(1, len(line.rstrip()))

        def err(msg, tok=None):
            return BenchParseError(msg, path, lineno, tok.col if tok else eol)

        pos = [0]

        def peek():
            return toks[pos[0]] if pos[0] < len(toks) else None

        def nxt():
            t = peek()
            if t is not None:
                pos[0] += 1
            return t

        def is_p(t, c):
            return t is not None and t.kind == "punct" and t.text == c

        def expect(c):
            t = nxt()
            if not is_p(t, c):
                if t is None:
                    raise err("unexpected end of line, expected %r" % c)
                raise err("expected %r, got %r" % (c, t.text), t)

        def parse_call():
            t = nxt()
            if t is None:
                raise err("unexpected end of line, expected operator call")
            if t.kind != "id":
                raise err("expected operator call, got %r" % t.text, t)
            if not is_p(peek(), "("):
                raise err("expected '(' after operator %r" % t.text, peek() or None)
            op = t.text.upper()
            if op not in BENCH_OPERATORS:
                raise err("unknown BENCH operator %r" % t.text, t)
            nxt()
            args = []
            if is_p(peek(), ")"):
                nxt()
            else:
                while True:
                    args.append(parse_arg())
                    sep = nxt()
                    if sep is None:
                        raise err("unexpected end of line, expected ',' or ')'")
                    if is_p(sep, ","):
                        continue
                    if is_p(sep, ")"):
                        break
                    raise err("expected ',' or ')', got %r" % sep.text, sep)
            return ("call", op, args, lineno, t.col)

        def parse_arg():
            t = peek()
            if t is None:
                raise err("unexpected end of line, expected argument")
            if t.kind != "id":
                raise err("expected identifier, got %r" % t.text, t)
            if pos[0] + 1 < len(toks) and is_p(toks[pos[0] + 1], "("):
                return parse_call()
            nxt()
            return ("id", t.text, lineno, t.col)

        first = toks[0]
        if first.kind != "id":
            raise err("expected INPUT, OUTPUT or assignment, got %r" % first.text, first)
        kw = first.text.upper()
        if kw in ("INPUT", "OUTPUT") and len(toks) > 1 and is_p(toks[1], "("):
            pos[0] = 2
            t = nxt()
            if t is None or t.kind != "id":
                raise err("expected signal name in %s(...)" % kw, t)
            expect(")")
            if peek() is not None:
                raise err("unexpected trailing token %r" % peek().text, peek())
            (inputs if kw == "INPUT" else outputs).append((t.text, lineno, t.col))
            continue
        pos[0] = 1
        expect("=")
        expr = parse_call()
        if peek() is not None:
            raise err("unexpected trailing token %r" % peek().text, peek())
        assigns.append((first.text, expr, lineno, first.col))

    # ---- semantic validation ----
    circ = Circuit()
    defined = {}  # name -> line where defined
    for name, line, col in inputs:
        if name in defined:
            raise RedefinitionError(
                "signal %r redefined (first defined at line %d)" % (name, defined[name]),
                path, line, col,
            )
        defined[name] = line
        circ.inputs.append(name)
        circ.ranges[name] = (0, 0)
    for lhs, _, line, col in assigns:
        if lhs in defined:
            raise RedefinitionError(
                "signal %r redefined (first defined at line %d)" % (lhs, defined[lhs]),
                path, line, col,
            )
        defined[lhs] = line
        circ.ranges[lhs] = (0, 0)

    seen_out = set()
    for name, line, col in outputs:
        if name not in defined:
            raise UndefinedNameError(
                "OUTPUT references undefined signal %r" % name, path, line, col
            )
        if name not in seen_out:
            seen_out.add(name)
            circ.outputs.append(name)
    circ.wires = [lhs for lhs, _, _, _ in assigns if lhs not in seen_out]

    def typed(e):
        if e[0] == "id":
            if e[1] not in defined:
                raise UndefinedNameError("undefined name %r" % e[1], path, e[2], e[3])
            return ("ref", e[1], 1)
        op, args = e[1], e[2]
        lo, hi = BENCH_OPERATORS[op]
        if len(args) < lo or (hi is not None and len(args) > hi):
            want = ("exactly %d" % lo) if hi == lo else ("at least %d" % lo)
            raise ArityError(
                "%s expects %s argument(s), got %d" % (op, want, len(args)),
                path, e[3], e[4],
            )
        return ("op", op, [typed(a) for a in args], 1)

    for lhs, expr, line, col in assigns:
        circ.assignments.append((lhs, typed(expr), line, col))
    _check_cycles(circ, path)
    return circ


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _sig(circ, name):
    msb, lsb = circ.ranges[name]
    return {"name": name, "msb": msb, "lsb": lsb}


def _take_format(args):
    """Strip --format options from args; return (fmt, remaining_args)."""
    fmt = "auto"
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--format" or a.startswith("--format="):
            if a == "--format":
                if i + 1 >= len(args):
                    raise CliUsageError("--format requires a value")
                fmt = args[i + 1]
                i += 2
            else:
                fmt = a[len("--format="):]
                i += 1
            if fmt not in FORMATS:
                raise CliUsageError(
                    "invalid --format %r (expected one of: %s)" % (fmt, ", ".join(FORMATS))
                )
            continue
        rest.append(a)
        i += 1
    return fmt, rest


def cmd_check(args):
    fmt, args = _take_format(args)
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
    if len(args) != 1:
        raise CliUsageError("check requires exactly one <file> argument")
    circ, fmt = load_circuit(args[0], fmt)
    result = {
        "format": fmt,
        "inputs": [_sig(circ, n) for n in sorted(circ.inputs)],
        "outputs": [_sig(circ, n) for n in sorted(circ.outputs)],
    }

    def plain():
        lines = ["OK: %s" % args[0]]
        lines.append("inputs: " + " ".join(s["name"] for s in result["inputs"]))
        lines.append("outputs: " + " ".join(s["name"] for s in result["outputs"]))
        return "\n".join(lines)

    return result, plain


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

RADIXES = ("bin", "hex", "dec")


def _parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(
        "invalid value %r for %s (expected 0 or 1)" % (text, what)
    )


def _parse_input_value(text, name, three=False):
    try:
        return parse_literal3(text) if three else parse_literal(text)
    except ValueError as ex:
        raise InputValueParseError(
            "invalid value %r for input %r (%s)" % (text, name, ex)
        )


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x" + format(value, "0%dx" % ((width + 3) // 4))
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0%db" % width)


def _eval_op(op, vals, width):
    mask = (1 << width) - 1
    if op == "NOT":
        return ~vals[0] & mask
    if op == "BUF":
        return vals[0]
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "EQ":
        return 1 if vals[0] == vals[1] else 0
    if op == "REDUCE_OR":
        return 1 if vals[0] else 0
    if op == "REDUCE_XOR":
        return bin(vals[0]).count("1") & 1
    r = vals[0]
    if op in ("AND", "NAND"):
        for v in vals[1:]:
            r &= v
    elif op in ("OR", "NOR"):
        for v in vals[1:]:
            r |= v
    else:  # XOR / XNOR
        for v in vals[1:]:
            r ^= v
    if op in ("NAND", "NOR", "XNOR"):
        r = ~r & mask
    return r


def _eval_expr(e, env):
    tag = e[0]
    if tag == "lit":
        return e[1]
    if tag == "ref":
        return env[e[1]]
    if tag == "bits":
        return (env[e[1]] >> e[2]) & ((1 << e[3]) - 1)
    if tag == "concat":
        r = 0
        for part in e[1]:
            r = (r << part[-1]) | _eval_expr(part, env)
        return r
    op, args, width = e[1], e[2], e[3]
    vals = [_eval_expr(a, env) for a in args]
    if op == "REDUCE_AND":
        return 1 if vals[0] == (1 << args[0][-1]) - 1 else 0
    return _eval_op(op, vals, width)


def _topo_order(circ):
    exprs = {lhs: expr for lhs, expr, _, _ in circ.assignments}
    order = []
    done = set()
    for root in sorted(exprs):
        if root in done:
            continue
        stack = [(root, iter(_expr_deps(exprs[root], [])))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            for d in it:
                if d in exprs and d not in done:
                    done.add(d)
                    stack.append((d, iter(_expr_deps(exprs[d], []))))
                    break
            else:
                stack.pop()
                order.append(node)
    return order, exprs


def evaluate(circ, env):
    env = dict(env)
    order, exprs = _topo_order(circ)
    for name in order:
        env[name] = _eval_expr(exprs[name], env)
    return env


# ---------------------------------------------------------------------------
# 3-valued evaluation: values are (val, xmask) pairs; val bits are 0 where X
# ---------------------------------------------------------------------------

MODES = ("2val", "3val")


def parse_literal3(text):
    """Parse a 3val runtime literal; return ((val, xmask), width)."""
    if text in ("X", "x"):
        return (0, 1), 1
    bin_digits = None
    width = None
    if "'" in text:
        size_s, rest = text.split("'", 1)
        if rest[:1] in ("b", "B"):
            if not size_s.isdigit() or int(size_s) < 1:
                raise ValueError("malformed sized literal %r" % text)
            bin_digits = rest[1:].replace("_", "")
            width = int(size_s)
            if not bin_digits:
                raise ValueError("literal %r has no digits" % text)
    elif len(text) >= 2 and text[0] == "0" and text[1] in "bB":
        bin_digits = text[2:].replace("_", "")
        if not bin_digits:
            raise ValueError("invalid binary literal %r" % text)
        width = len(bin_digits)
    if bin_digits is None:
        value, w = parse_literal(text)
        return (value, 0), w
    if any(c not in "01xX" for c in bin_digits):
        raise ValueError("invalid binary digits in %r" % text)
    val = int(bin_digits.replace("x", "0").replace("X", "0"), 2)
    xm = int("".join("1" if c in "xX" else "0" for c in bin_digits), 2)
    if (val | xm) >= (1 << width):
        raise ValueError("literal %r does not fit in %d bit(s)" % (text, width))
    return (val, xm), width


def format_value3(v, width):
    val, xm = v
    digits = "".join(
        "X" if (xm >> i) & 1 else str((val >> i) & 1)
        for i in range(width - 1, -1, -1)
    )
    return digits if width == 1 else "0b" + digits


def _not3(a, mask):
    return (~a[0] & ~a[1] & mask, a[1])


def _and3(a, b, mask):
    one = a[0] & b[0]
    zero = (~a[0] & ~a[1]) | (~b[0] & ~b[1])
    return (one, mask & ~zero & ~one)


def _or3(a, b, mask):
    one = a[0] | b[0]
    zero = (~a[0] & ~a[1]) & (~b[0] & ~b[1])
    return (one & mask, mask & ~zero & ~one)


def _xor3(a, b, mask):
    x = (a[1] | b[1]) & mask
    return ((a[0] ^ b[0]) & ~x & mask, x)


_BIN3 = {"AND": _and3, "NAND": _and3, "OR": _or3, "NOR": _or3,
         "XOR": _xor3, "XNOR": _xor3}


def _eval_op3(op, vals, width, in_width):
    mask = (1 << width) - 1
    if op == "NOT":
        return _not3(vals[0], mask)
    if op == "BUF":
        return vals[0]
    if op in ("MUX", "ITE"):
        s, a, b = vals
        if s[1] & 1:
            x = (a[1] | b[1] | (a[0] ^ b[0])) & mask
            return (a[0] & ~x & mask, x)
        return a if s[0] & 1 else b
    if op == "EQ":
        a, b = vals
        known = ~a[1] & ~b[1]
        if (a[0] ^ b[0]) & known:
            return (0, 0)
        return (0, 1) if (a[1] | b[1]) else (1, 0)
    if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
        imask = (1 << in_width) - 1
        val, xm = vals[0]
        if op == "REDUCE_AND":
            if ~val & ~xm & imask:
                return (0, 0)
            return (0, 1) if xm else (1, 0)
        if op == "REDUCE_OR":
            if val:
                return (1, 0)
            return (0, 1) if xm else (0, 0)
        if xm:
            return (0, 1)
        return (bin(val).count("1") & 1, 0)
    f = _BIN3[op]
    r = vals[0]
    for v in vals[1:]:
        r = f(r, v, mask)
    if op in ("NAND", "NOR", "XNOR"):
        r = _not3(r, mask)
    return r


def _eval_expr3(e, env):
    tag = e[0]
    if tag == "lit":
        return (e[1], 0)
    if tag == "ref":
        return env[e[1]]
    if tag == "bits":
        m = (1 << e[3]) - 1
        v = env[e[1]]
        return ((v[0] >> e[2]) & m, (v[1] >> e[2]) & m)
    if tag == "concat":
        rv = rx = 0
        for part in e[1]:
            pv, px = _eval_expr3(part, env)
            rv = (rv << part[-1]) | pv
            rx = (rx << part[-1]) | px
        return (rv, rx)
    op, args, width = e[1], e[2], e[3]
    vals = [_eval_expr3(a, env) for a in args]
    return _eval_op3(op, vals, width, args[0][-1])


def evaluate3(circ, env):
    env = dict(env)
    order, exprs = _topo_order(circ)
    for name in order:
        env[name] = _eval_expr3(exprs[name], env)
    return env


def cmd_eval(args):
    path = None
    sets = {}
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    fmt = "auto"
    i = 0
    n = len(args)

    def need_value(opt):
        if i + 1 >= n:
            raise CliUsageError("%s requires a value" % opt)
        return args[i + 1]

    while i < n:
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            if a == "--set":
                spec = need_value(a)
                i += 2
            else:
                spec = a[len("--set="):]
                i += 1
            if "=" not in spec or spec.startswith("="):
                raise CliUsageError("--set expects name=value, got %r" % spec)
            name, value = spec.split("=", 1)
            sets[name] = value
            continue
        if a == "--default" or a.startswith("--default="):
            if a == "--default":
                default = need_value(a)
                i += 2
            else:
                default = a[len("--default="):]
                i += 1
            continue
        if a == "--radix" or a.startswith("--radix="):
            if a == "--radix":
                radix = need_value(a)
                i += 2
            else:
                radix = a[len("--radix="):]
                i += 1
            if radix not in RADIXES:
                raise CliUsageError(
                    "invalid --radix %r (expected one of: %s)" % (radix, ", ".join(RADIXES))
                )
            continue
        if a == "--mode" or a.startswith("--mode="):
            if a == "--mode":
                mode = need_value(a)
                i += 2
            else:
                mode = a[len("--mode="):]
                i += 1
            if mode not in MODES:
                raise CliUsageError(
                    "invalid --mode %r (expected one of: %s)" % (mode, ", ".join(MODES))
                )
            continue
        if a == "--format" or a.startswith("--format="):
            if a == "--format":
                fmt = need_value(a)
                i += 2
            else:
                fmt = a[len("--format="):]
                i += 1
            if fmt not in FORMATS:
                raise CliUsageError(
                    "invalid --format %r (expected one of: %s)" % (fmt, ", ".join(FORMATS))
                )
            continue
        if a == "--allow-extra":
            allow_extra = True
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        if path is not None:
            raise CliUsageError("eval accepts exactly one <file.circ> argument")
        path = a
        i += 1
    if path is None:
        raise CliUsageError("eval requires a <file.circ> argument")

    three = mode == "3val"
    if three and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix
        )

    values = {name: _parse_input_value(v, name, three) for name, v in sets.items()}
    if default is None:
        default_bit = None
    elif three and default in ("X", "x"):
        default_bit = "X"
    else:
        default_bit = _parse_bit(default, "--default")

    circ, _fmt = load_circuit(path, fmt)
    inputs = set(circ.inputs)
    if not allow_extra:
        extra = sorted(k for k in values if k not in inputs)
        if extra:
            raise UnknownInputError("unknown input(s): " + ", ".join(extra))
    env = {}
    missing = []
    for name in circ.inputs:
        width = circ.width(name)
        if name in values:
            value, vw = values[name]
            if vw != width:
                raise InputWidthMismatchError(
                    "input %r has declared width %d but value %r has width %d"
                    % (name, width, sets[name], vw)
                )
            env[name] = value
        elif default_bit is not None:
            full = (1 << width) - 1
            if three:
                env[name] = (0, full) if default_bit == "X" else (
                    (full if default_bit else 0), 0)
            else:
                env[name] = full if default_bit else 0
        else:
            missing.append(name)
    if missing:
        raise MissingInputError(
            "missing value for input(s): " + ", ".join(sorted(missing))
        )

    outs = sorted(circ.outputs)
    if three:
        env = evaluate3(circ, env)
        shown = {o: format_value3(env[o], circ.width(o)) for o in outs}
    else:
        env = evaluate(circ, env)
        shown = {o: format_value(env[o], circ.width(o), radix) for o in outs}
    result = {
        "mode": mode,
        "radix": radix,
        "outputs": [dict(_sig(circ, o), value=shown[o]) for o in outs],
    }

    def plain():
        return "\n".join("%s=%s" % (o, shown[o]) for o in outs)

    return result, plain


# ---------------------------------------------------------------------------
# Analysis: stats, lint, dot
# ---------------------------------------------------------------------------

HIST_CATEGORIES = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT",
                   "OR", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def _op_category(expr):
    tag = expr[0]
    if tag in ("lit", "ref", "bits"):
        return "BUF"
    if tag == "concat":
        return "CONCAT"
    return expr[1].upper()


def _parse_opts(args, cmd, opts):
    """Parse '--opt value' / '--opt=value' options (plus --format).

    Returns (fmt, values dict, single positional)."""
    fmt, args = _take_format(args)
    values = {}
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        key = a.split("=", 1)[0] if a.startswith("--") else a
        if key in opts:
            if a.startswith("--") and "=" in a:
                values[opts[key]] = a.split("=", 1)[1]
                i += 1
            else:
                if i + 1 >= len(args):
                    raise CliUsageError("%s requires a value" % a)
                values[opts[key]] = args[i + 1]
                i += 2
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        pos.append(a)
        i += 1
    if len(pos) != 1:
        raise CliUsageError("%s requires exactly one <file> argument" % cmd)
    return fmt, values, pos[0]


def _deps_map(circ):
    return {lhs: _expr_deps(expr, []) for lhs, expr, _, _ in circ.assignments}


def _depths(circ):
    order, _ = _topo_order(circ)
    deps = _deps_map(circ)
    depth = {n: 0 for n in circ.inputs}
    for name in order:
        depth[name] = 1 + max([depth[d] for d in deps[name]] or [0])
    return depth


def _cone(circ, roots):
    """Signals (assigned signals and inputs) transitively needed by roots."""
    deps = _deps_map(circ)
    seen = set()
    stack = list(roots)
    while stack:
        n = stack.pop()
        if n in seen:
            continue
        seen.add(n)
        stack.extend(deps.get(n, ()))
    return seen


def cmd_stats(args):
    fmt, _, path = _parse_opts(args, "stats", {})
    circ, fmt = load_circuit(path, fmt)
    result = _stats_of(circ)
    hist = result["op_histogram"]

    def plain():
        lines = ["%s: %s" % (k, result[k]) for k in (
            "inputs_count", "outputs_count", "wires_count",
            "assignments_count", "edges_count", "depth")]
        lines.append("op_histogram:")
        for k in sorted(hist):
            lines.append("  %s: %d" % (k, hist[k]))
        return "\n".join(lines)

    return result, plain


def _stats_of(circ):
    hist = {k: 0 for k in HIST_CATEGORIES}
    edges = 0
    for _, expr, _, _ in circ.assignments:
        cat = _op_category(expr)
        hist[cat] = hist.get(cat, 0) + 1
        edges += len(_expr_deps(expr, []))
    depth = _depths(circ)
    result = {
        "inputs_count": len(circ.inputs),
        "outputs_count": len(circ.outputs),
        "wires_count": len(circ.wires),
        "assignments_count": len(circ.assignments),
        "edges_count": edges,
        "depth": max([depth[o] for o in circ.outputs] or [0]),
        "op_histogram": hist,
    }
    return result


def _constant_outputs(circ):
    """Exhaustive 2val evaluation; return {output: value} for constant outputs."""
    order, exprs = _topo_order(circ)
    ins = list(circ.inputs)
    widths = [circ.width(n) for n in ins]
    total = sum(widths)
    outs = list(circ.outputs)
    first = None
    candidates = set(outs)
    for combo in range(1 << total):
        env = {}
        shift = 0
        for n, w in zip(ins, widths):
            env[n] = (combo >> shift) & ((1 << w) - 1)
            shift += w
        for name in order:
            env[name] = _eval_expr(exprs[name], env)
        if first is None:
            first = {o: env[o] for o in outs}
        else:
            for o in list(candidates):
                if env[o] != first[o]:
                    candidates.discard(o)
            if not candidates:
                break
    return {o: first[o] for o in candidates}


def cmd_lint(args):
    fmt, vals, path = _parse_opts(args, "lint", {"--max-input-bits": "max"})
    limit = 16
    if "max" in vals:
        try:
            limit = int(vals["max"])
        except ValueError:
            raise CliUsageError(
                "--max-input-bits expects an integer, got %r" % vals["max"])
        if limit < 0:
            raise CliUsageError("--max-input-bits must be non-negative")
    circ, fmt = load_circuit(path, fmt)
    warnings = []
    used = _cone(circ, circ.outputs)
    for n in circ.inputs:
        if n not in used:
            warnings.append({
                "type": "UnusedInputWarning", "name": n,
                "message": "input '%s' is not used by any output" % n,
            })
    total = sum(circ.width(n) for n in circ.inputs)
    if total > limit:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": "constant output check skipped: %d input bits exceeds limit %d"
            % (total, limit),
        })
    else:
        for o, v in _constant_outputs(circ).items():
            w = circ.width(o)
            value = str(v) if w == 1 else "0b" + format(v, "0%db" % w)
            warnings.append({
                "type": "ConstantOutputWarning", "name": o,
                "message": "output '%s' is constant" % o, "value": value,
            })
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    result = {"warnings": warnings}

    def plain():
        if not warnings:
            return "no warnings"
        return "\n".join("%s: %s" % (w["type"], w["message"]) for w in warnings)

    return result, plain


def _dot_label(circ, name):
    msb, lsb = circ.ranges[name]
    if msb == 0 and lsb == 0:
        return name
    return "%s[%d:%d]" % (name, msb, lsb)


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def cmd_dot(args):
    fmt, vals, path = _parse_opts(
        args, "dot", {"-o": "out", "--output": "out", "--cone": "cone"})
    if "out" not in vals:
        raise CliUsageError("dot requires -o <dot_file>")
    out_path = vals["out"]
    circ, fmt = load_circuit(path, fmt)
    inputs = set(circ.inputs)
    if "cone" in vals:
        roots = [r.strip() for r in vals["cone"].split(",") if r.strip()]
        outset = set(circ.outputs)
        for r in roots:
            if r not in outset:
                raise UndefinedNameError("unknown output: %s" % r)
        keep = _cone(circ, roots)
    else:
        keep = set(circ.inputs) | {lhs for lhs, _, _, _ in circ.assignments}

    def nid(n):
        return _dot_quote(("in:" if n in inputs else "sig:") + n)

    lines = set()
    for n in circ.inputs:
        if n in keep:
            lines.add("  %s [label=%s];" % (nid(n), _dot_quote(_dot_label(circ, n))))
    for lhs, expr, _, _ in circ.assignments:
        if lhs not in keep:
            continue
        op = _dot_quote("op:" + lhs)
        lines.add("  %s [label=%s, shape=box];" % (op, _dot_quote(_op_category(expr))))
        lines.add("  %s [label=%s];" % (nid(lhs), _dot_quote(_dot_label(circ, lhs))))
        for d in _expr_deps(expr, []):
            lines.add("  %s -> %s;" % (nid(d), op))
        lines.add("  %s -> %s;" % (op, nid(lhs)))
    text = "digraph circopt {\n" + "".join(l + "\n" for l in sorted(lines)) + "}\n"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as ex:
        raise CircFileNotFoundError("cannot write %s: %s" % (out_path, ex), out_path)
    result = {"dot_path": out_path}

    def plain():
        return "wrote %s" % out_path

    return result, plain


# ---------------------------------------------------------------------------
# Part 7: cone, truth-table, equiv
# ---------------------------------------------------------------------------


class UnknownOutputFormatError(CircError):
    type_name = "UnknownOutputFormatError"
    exit_code = 1


class UnsupportedFeatureError(CircError):
    type_name = "UnsupportedFeatureError"
    exit_code = 1


class InputLimitExceeded(CircError):
    type_name = "InputLimitExceeded"
    exit_code = 1


PortMismatchError = _verr("PortMismatchError")

ASSOC_OPS = ("AND", "OR", "XOR")


def _fmt_expr(circ, e):
    tag = e[0]
    if tag == "lit":
        w = e[2]
        return str(e[1]) if w == 1 else "0b" + format(e[1], "0%db" % w)
    if tag == "ref":
        return e[1]
    if tag == "bits":
        name, shift, w = e[1], e[2], e[3]
        lo = circ.ranges[name][1] + shift
        hi = lo + w - 1
        return "%s[%d]" % (name, lo) if w == 1 else "%s[%d:%d]" % (name, hi, lo)
    if tag == "concat":
        return "{" + ", ".join(_fmt_expr(circ, a) for a in e[1]) + "}"
    op, args = e[1], e[2]
    if op in ASSOC_OPS:
        flat = []
        stack = list(reversed(args))
        while stack:
            a = stack.pop()
            if a[0] == "op" and a[1] == op:
                stack.extend(reversed(a[2]))
            else:
                flat.append(a)
        parts = sorted(_fmt_expr(circ, a) for a in flat)
    else:
        parts = [_fmt_expr(circ, a) for a in args]
    return "%s(%s)" % (op, ", ".join(parts))


def _canonical_order(circ, names):
    """Assignments (by LHS) in dependency order, ties broken by name."""
    import heapq
    exprs = {lhs: expr for lhs, expr, _, _ in circ.assignments}
    names = set(names)
    deps = {n: set(d for d in _expr_deps(exprs[n], []) if d in names) for n in names}
    users = {n: [] for n in names}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    pending = {n: len(ds) for n, ds in deps.items()}
    heap = [n for n, c in pending.items() if c == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        n = heapq.heappop(heap)
        order.append(n)
        for u in users[n]:
            pending[u] -= 1
            if pending[u] == 0:
                heapq.heappush(heap, u)
    return order, exprs


def _decl_name(circ, n):
    msb, lsb = circ.ranges[n]
    return n if (msb, lsb) == (0, 0) else "%s[%d:%d]" % (n, msb, lsb)


def write_canonical(circ, inputs, outputs, wires, assigns, fmt, order=None):
    inputs, outputs, wires = sorted(inputs), sorted(outputs), sorted(wires)
    if order is None:
        order, exprs = _canonical_order(circ, assigns)
    else:
        exprs = {lhs: expr for lhs, expr, _, _ in circ.assignments}
    rhs = [(n, _fmt_expr(circ, exprs[n])) for n in order]
    if fmt == "json":
        doc = {
            "format_version": 1,
            "inputs": [_sig(circ, n) for n in inputs],
            "outputs": [_sig(circ, n) for n in outputs],
            "wires": [_sig(circ, n) for n in wires],
            "assignments": [{"lhs": n, "rhs": r} for n, r in rhs],
        }
        return json.dumps(doc, indent=2) + "\n"
    lines = []
    if inputs:
        lines.append("input " + " ".join(_decl_name(circ, n) for n in inputs))
    if outputs:
        lines.append("output " + " ".join(_decl_name(circ, n) for n in outputs))
    if wires:
        lines.append("wire " + " ".join(_decl_name(circ, n) for n in wires))
    lines.append("")
    lines.extend("%s = %s" % (n, r) for n, r in rhs)
    return "\n".join(lines) + "\n"


def _split_names(text):
    return [r.strip() for r in text.split(",") if r.strip()]


def _write_file(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as ex:
        raise CircFileNotFoundError("cannot write %s: %s" % (path, ex), path)


def cmd_cone(args):
    fmt, vals, path = _parse_opts(args, "cone", {
        "-o": "out", "--output": "out", "--outputs": "outputs",
        "--out-format": "out_format"})
    if "out" not in vals:
        raise CliUsageError("cone requires -o <out_file>")
    if "outputs" not in vals:
        raise CliUsageError("cone requires --outputs name,...")
    out_path = vals["out"]
    out_fmt = vals.get("out_format")
    if out_fmt is not None:
        if out_fmt == "bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        if out_fmt not in ("circ", "json"):
            raise CliUsageError("invalid --out-format %r (expected circ or json)" % out_fmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext == ".circ":
            out_fmt = "circ"
        elif ext == ".json":
            out_fmt = "json"
        elif ext == ".bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of %s "
                "(use --out-format circ|json)" % (ext, out_path), out_path)
    roots = _split_names(vals["outputs"])
    if not roots:
        raise CliUsageError("--outputs requires at least one output name")
    circ, fmt = load_circuit(path, fmt)
    outset = set(circ.outputs)
    for r in roots:
        if r not in outset:
            raise UndefinedNameError("unknown output: %s" % r)
    roots = sorted(set(roots))
    keep = _cone(circ, roots)
    inputs = [n for n in circ.inputs if n in keep]
    assigned = [lhs for lhs, _, _, _ in circ.assignments if lhs in keep]
    wires = [n for n in assigned if n not in roots]
    text = write_canonical(circ, inputs, roots, wires, assigned, out_fmt)
    _write_file(out_path, text)
    result = {"out_path": out_path}

    def plain():
        return "wrote %s" % out_path

    return result, plain


def _parse_nonneg(text, opt):
    try:
        v = int(text)
    except (TypeError, ValueError):
        raise CliUsageError("%s expects a non-negative integer, got %r" % (opt, text))
    if v < 0 or not text.strip().lstrip("+").isdigit():
        raise CliUsageError("%s expects a non-negative integer, got %r" % (opt, text))
    return v


def _input_layout(circ):
    ins = sorted(circ.inputs)
    return ins, [circ.width(n) for n in ins]


def _assign_from_combo(ins, widths, combo):
    """First input (by name) is most significant; bits within MSB->LSB."""
    env = {}
    shift = sum(widths)
    for n, w in zip(ins, widths):
        shift -= w
        env[n] = (combo >> shift) & ((1 << w) - 1)
    return env


def cmd_truth_table(args):
    fmt, vals, path = _parse_opts(args, "truth-table", {
        "--max-input-bits": "max", "--radix": "radix", "-o": "out",
        "--output": "out", "--out-format": "out_format", "--mode": "mode"})
    if "max" not in vals:
        raise CliUsageError("truth-table requires --max-input-bits N")
    limit = _parse_nonneg(vals["max"], "--max-input-bits")
    radix = vals.get("radix", "bin")
    if radix not in RADIXES:
        raise CliUsageError(
            "invalid --radix %r (expected one of: %s)" % (radix, ", ".join(RADIXES)))
    mode = vals.get("mode", "2val")
    if mode not in MODES:
        raise CliUsageError(
            "invalid --mode %r (expected one of: %s)" % (mode, ", ".join(MODES)))
    if mode == "3val":
        raise UnsupportedFeatureError("truth-table supports only --mode 2val")
    out_fmt = vals.get("out_format", "csv")
    if out_fmt not in ("csv", "json"):
        raise CliUsageError("invalid --out-format %r (expected csv or json)" % out_fmt)
    circ, fmt = load_circuit(path, fmt)
    ins, widths = _input_layout(circ)
    outs = sorted(circ.outputs)
    total = sum(widths)
    if total > limit:
        raise InputLimitExceeded(
            "circuit has %d input bits, exceeds --max-input-bits %d" % (total, limit))
    order, exprs = _topo_order(circ)
    rows = []
    for combo in range(1 << total):
        env = _assign_from_combo(ins, widths, combo)
        for name in order:
            env[name] = _eval_expr(exprs[name], env)
        rows.append((
            [format_value(env[n], circ.width(n), radix) for n in ins],
            [format_value(env[n], circ.width(n), radix) for n in outs]))
    result = {
        "radix": radix,
        "inputs": [_sig(circ, n) for n in ins],
        "outputs": [_sig(circ, n) for n in outs],
        "rows": [{"inputs": dict(zip(ins, iv)), "outputs": dict(zip(outs, ov))}
                 for iv, ov in rows],
    }

    def csv_text():
        lines = [",".join(ins + outs)]
        lines.extend(",".join(iv + ov) for iv, ov in rows)
        return "\n".join(lines) + "\n"

    out_path = vals.get("out")
    if out_path is not None:
        if out_fmt == "json":
            doc = {"ok": True, "command": "truth-table"}
            doc.update(result)
            _write_file(out_path, json.dumps(doc, separators=(",", ":")) + "\n")
        else:
            _write_file(out_path, csv_text())

    def plain():
        if out_path is not None:
            return None
        if out_fmt == "json":
            doc = {"ok": True, "command": "truth-table"}
            doc.update(result)
            return json.dumps(doc, separators=(",", ":"))
        return csv_text().rstrip("\n")

    return result, plain


def cmd_equiv(args, seed=None):
    fmt, args = _take_format(args)
    opts = {"--max-input-bits": "max", "--trials": "trials", "--outputs": "outputs"}
    vals = {}
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        key = a.split("=", 1)[0] if a.startswith("--") else a
        if key in opts:
            if a.startswith("--") and "=" in a:
                vals[opts[key]] = a.split("=", 1)[1]
                i += 1
            else:
                if i + 1 >= len(args):
                    raise CliUsageError("%s requires a value" % a)
                vals[opts[key]] = args[i + 1]
                i += 2
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        pos.append(a)
        i += 1
    if len(pos) != 2:
        raise CliUsageError("equiv requires exactly two <circuit> arguments")
    if "max" not in vals:
        raise CliUsageError("equiv requires --max-input-bits N")
    limit = _parse_nonneg(vals["max"], "--max-input-bits")
    trials = _parse_nonneg(vals.get("trials", "10000"), "--trials")
    ca, _ = load_circuit(pos[0], fmt)
    cb, _ = load_circuit(pos[1], fmt)

    def ports(c, names):
        return sorted((n, c.ranges[n]) for n in names)

    if ports(ca, ca.inputs) != ports(cb, cb.inputs):
        raise PortMismatchError(
            "input ports differ between %s and %s" % (pos[0], pos[1]))
    if "outputs" in vals:
        compared = sorted(set(_split_names(vals["outputs"])))
        if not compared:
            raise CliUsageError("--outputs requires at least one output name")
        for n in compared:
            if n not in ca.outputs or n not in cb.outputs:
                raise PortMismatchError(
                    "output %r is not an output of both circuits" % n)
            if ca.ranges[n] != cb.ranges[n]:
                raise PortMismatchError("output %r has different ranges" % n)
    else:
        if ports(ca, ca.outputs) != ports(cb, cb.outputs):
            raise PortMismatchError(
                "output ports differ between %s and %s" % (pos[0], pos[1]))
        compared = sorted(ca.outputs)

    method, comparisons, ce = _equiv_core(ca, cb, compared, limit, trials, seed)
    result = {"equivalent": ce is None, "method": method, "comparisons": comparisons}
    if ce is not None:
        result["counterexample"] = ce
        result["__exit__"] = 10

    def plain():
        if ce is None:
            return "equivalent (%s, %d comparisons)" % (method, comparisons)
        return "not equivalent (%s, %d comparisons)\n%s" % (
            method, comparisons, _ce_text(ce))

    return result, plain


def _ce_text(ce):
    lines = ["counterexample:"]
    lines += ["  %s=%s" % (x["name"], x["value"]) for x in ce["inputs"]]
    for label, key in (("a", "a_outputs"), ("b", "b_outputs")):
        lines.append("%s outputs:" % label)
        lines += ["  %s=%s" % (x["name"], x["value"]) for x in ce[key]]
    return "\n".join(lines)


def _equiv_core(ca, cb, compared, limit, trials, seed):
    ins, widths = _input_layout(ca)
    total = sum(widths)
    oa, ea = _topo_order(ca)
    ob, eb = _topo_order(cb)

    def run_one(env):
        va = dict(env)
        for name in oa:
            va[name] = _eval_expr(ea[name], va)
        vb = dict(env)
        for name in ob:
            vb[name] = _eval_expr(eb[name], vb)
        return va, vb

    if total <= limit:
        method = "exhaustive"
        combos = range(1 << total)
    else:
        import random
        method = "randomized"
        rng = random.Random(seed if seed is not None else 0)
        combos = (rng.getrandbits(total) for _ in range(trials))
    comparisons = 0
    ce = None
    for combo in combos:
        comparisons += 1
        env = _assign_from_combo(ins, widths, combo)
        va, vb = run_one(env)
        if any(va[o] != vb[o] for o in compared):
            def vals_of(c, v, names):
                return [dict(_sig(c, n), value=format_value(v[n], c.width(n), "bin"))
                        for n in names]
            ce = {
                "inputs": vals_of(ca, env, ins),
                "outputs_compared": compared,
                "a_outputs": vals_of(ca, va, compared),
                "b_outputs": vals_of(cb, vb, compared),
            }
            break
    return method, comparisons, ce


# ---------------------------------------------------------------------------
# Part 8: opt
# ---------------------------------------------------------------------------

OPT_PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "clean": ["normalize", "constfold", "dce", "fanin"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
}
_NEG_OPS = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}
_REDUCE_OPS = ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR")


def _mask(w):
    return (1 << w) - 1


def _ekey(e):
    return repr(e)


def _ckey(e):
    """Structural key, insensitive to the argument order of AND/OR/XOR."""
    if e[0] == "op":
        ks = [_ckey(a) for a in e[2]]
        if e[1] in ASSOC_OPS:
            ks.sort()
        return "%s(%s)/%d" % (e[1], ",".join(ks), e[3])
    if e[0] == "concat":
        return "{%s}" % ",".join(_ckey(a) for a in e[1])
    return repr(e)


def _NOT(e):
    return ("op", "NOT", [e], e[-1])


def _mk_assoc(op, args, w):
    if not args:
        return ("lit", _mask(w) if op == "AND" else 0, w)
    if len(args) == 1:
        return args[0]
    return ("op", op, sorted(args, key=_ekey), w)


def _flatten_assoc(op, args):
    flat = []
    stack = list(reversed(args))
    while stack:
        a = stack.pop()
        if a[0] == "op" and a[1] == op:
            stack.extend(reversed(a[2]))
        else:
            flat.append(a)
    return flat


def _map_leaves(e, f):
    tag = e[0]
    if tag in ("ref", "bits"):
        return f(e)
    if tag == "concat":
        return ("concat", [_map_leaves(a, f) for a in e[1]], e[2])
    if tag == "op":
        return ("op", e[1], [_map_leaves(a, f) for a in e[2]], e[3])
    return e


def _topo_names(exprs):
    order = []
    done = set()
    for root in sorted(exprs):
        if root in done:
            continue
        stack = [(root, iter(_expr_deps(exprs[root], [])))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            for d in it:
                if d in exprs and d not in done:
                    done.add(d)
                    stack.append((d, iter(_expr_deps(exprs[d], []))))
                    break
            else:
                stack.pop()
                order.append(node)
    return order


def _has_cycle(exprs):
    deps = {n: set(d for d in _expr_deps(e, []) if d in exprs) for n, e in exprs.items()}
    users = {n: [] for n in exprs}
    for n, ds in deps.items():
        for d in ds:
            users[d].append(n)
    pending = {n: len(ds) for n, ds in deps.items()}
    ready = [n for n, c in pending.items() if c == 0]
    seen = 0
    while ready:
        n = ready.pop()
        seen += 1
        for u in users[n]:
            pending[u] -= 1
            if pending[u] == 0:
                ready.append(u)
    return seen != len(exprs)


class _OptCirc:
    def __init__(self, circ):
        self.inputs = list(circ.inputs)
        self.outputs = list(circ.outputs)
        self.outset = set(circ.outputs)
        self.ranges = dict(circ.ranges)
        exprs = {lhs: e for lhs, e, _, _ in circ.assignments}
        self.exprs = {n: exprs[n] for n in _topo_names(exprs)}
        self.counter = 0

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1

    def fresh(self, w):
        while True:
            name = "_t%d" % self.counter
            self.counter += 1
            if name not in self.ranges:
                break
        self.ranges[name] = (w - 1, 0)
        return name

    def bits(self, name, shift, w):
        if shift == 0 and w == self.width(name):
            return ("ref", name, w)
        return ("bits", name, shift, w)

    def to_circuit(self):
        c = Circuit()
        c.inputs = list(self.inputs)
        c.outputs = list(self.outputs)
        c.wires = [n for n in self.exprs if n not in self.outset]
        names = set(c.inputs) | set(self.exprs)
        c.ranges = {n: r for n, r in self.ranges.items() if n in names}
        c.assignments = [(n, e, None, None) for n, e in self.exprs.items()]
        return c


# ---- local rewriting -------------------------------------------------------


def _rewrite(oc, e, rules):
    tag = e[0]
    if tag == "op":
        e = ("op", e[1], [_rewrite(oc, a, rules) for a in e[2]], e[3])
    elif tag == "concat":
        e = ("concat", [_rewrite(oc, a, rules) for a in e[1]], e[2])
    new = _apply_rules(oc, e, rules)
    if new is not None and new != e:
        return _rewrite(oc, new, rules)
    return e


def _as_bits(oc, p):
    if p[0] == "ref":
        return p[1], 0, p[2]
    if p[0] == "bits":
        return p[1], p[2], p[3]
    return None


def _concat_rules(oc, e, N, C):
    parts = e[1]
    if N:
        if len(parts) == 1:
            return parts[0]
        if any(p[0] == "concat" for p in parts):
            flat = []
            for p in parts:
                flat.extend(p[1] if p[0] == "concat" else [p])
            return ("concat", flat, e[2])
        merged = []
        for p in parts:
            if merged:
                bq, bp = _as_bits(oc, merged[-1]), _as_bits(oc, p)
                if bq and bp and bq[0] == bp[0] and bq[1] == bp[1] + bp[2]:
                    merged[-1] = oc.bits(bp[0], bp[1], bq[2] + bp[2])
                    continue
            merged.append(p)
        if len(merged) != len(parts):
            return ("concat", merged, e[2]) if len(merged) > 1 else merged[0]
    if C:
        if all(p[0] == "lit" for p in parts):
            return ("lit", _eval_expr(e, {}), e[2])
        merged = []
        for p in parts:
            if merged and p[0] == "lit" and merged[-1][0] == "lit":
                q = merged[-1]
                merged[-1] = ("lit", (q[1] << p[2]) | p[1], q[2] + p[2])
                continue
            merged.append(p)
        if len(merged) != len(parts):
            return ("concat", merged, e[2]) if len(merged) > 1 else merged[0]
    return None


def _apply_rules(oc, e, R):
    tag = e[0]
    N, C, A = "normalize" in R, "constfold" in R, "algebra" in R
    if tag == "bits":
        if N and e[2] == 0 and e[3] == oc.width(e[1]):
            return ("ref", e[1], e[3])
        return None
    if tag == "concat":
        return _concat_rules(oc, e, N, C)
    if tag != "op":
        return None
    op, args, w = e[1], e[2], e[3]
    if N:
        if op == "BUF":
            return args[0]
        if op == "ITE":
            return ("op", "MUX", args, w)
        if op in _NEG_OPS:
            return _NOT(("op", _NEG_OPS[op], args, w))
        if op in _REDUCE_OPS and args[0][-1] == 1:
            return args[0]
        if op == "EQ" and args[0][-1] == 1:
            return _NOT(("op", "XOR", args, 1))
        if op in ASSOC_OPS:
            flat = _flatten_assoc(op, args)
            new = _mk_assoc(op, flat, w)
            if new != e:
                return new
    if C:
        if all(a[0] == "lit" for a in args):
            return ("lit", _eval_expr(e, {}) & _mask(w), w)
        if op in ASSOC_OPS:
            lits = [a for a in args if a[0] == "lit"]
            rest = [a for a in args if a[0] != "lit"]
            if lits:
                v = lits[0][1]
                for x in lits[1:]:
                    v = (v & x[1]) if op == "AND" else (v | x[1]) if op == "OR" else (v ^ x[1])
                if op == "AND" and v == 0:
                    return ("lit", 0, w)
                if op == "OR" and v == _mask(w):
                    return ("lit", _mask(w), w)
                ident = _mask(w) if op == "AND" else 0
                if v == ident:
                    return _mk_assoc(op, rest, w)
                if op == "XOR" and v == _mask(w):
                    return _NOT(_mk_assoc(op, rest, w))
                if len(lits) > 1:
                    return _mk_assoc(op, rest + [("lit", v, w)], w)
        if op == "MUX":
            s, a, b = args
            if s[0] == "lit":
                return a if s[1] else b
            if a == b:
                return a
            if w == 1:
                if a[0] == "lit" and b[0] == "lit":
                    return s if a[1] else _NOT(s)
                if a[0] == "lit":
                    return _mk_assoc("OR", [s, b], 1) if a[1] else \
                        _mk_assoc("AND", [_NOT(s), b], 1)
                if b[0] == "lit":
                    return _mk_assoc("OR", [_NOT(s), a], 1) if b[1] else \
                        _mk_assoc("AND", [s, a], 1)
    if A:
        if op == "NOT" and args[0][0] == "op" and args[0][1] == "NOT":
            return args[0][2][0]
        if op == "MUX":
            s, a, b = args
            if a == b:
                return a
            if s[0] == "op" and s[1] == "NOT":
                return ("op", "MUX", [s[2][0], b, a], w)
        if op in ("AND", "OR"):
            keys = []
            uniq = []
            for a in args:
                k = _ekey(a)
                if k not in keys:
                    keys.append(k)
                    uniq.append(a)
            if len(uniq) != len(args):
                return _mk_assoc(op, uniq, w)
            kset = set(keys)
            for a in args:
                if a[0] == "op" and a[1] == "NOT" and _ekey(a[2][0]) in kset:
                    return ("lit", 0 if op == "AND" else _mask(w), w)
            dual = "OR" if op == "AND" else "AND"
            def term_set(a):
                d = a
                if a[0] == "ref" and a[1] in oc.exprs:
                    d = oc.exprs[a[1]]  # look through a wire/output reference
                if d[0] == "op" and d[1] == dual:
                    return frozenset(_ekey(x) for x in d[2])
                return frozenset([_ekey(a)])

            sets = [term_set(a) for a in args]
            kept = [a for i, a in enumerate(args)
                    if not any(j != i and (sets[j] < sets[i] or (sets[j] == sets[i] and j < i))
                               for j in range(len(args)))]
            if len(kept) != len(args):
                return _mk_assoc(op, kept, w)
        if op == "XOR":
            counts = {}
            first = {}
            for a in args:
                k = _ekey(a)
                counts[k] = counts.get(k, 0) + 1
                first.setdefault(k, a)
            if any(c > 1 for c in counts.values()):
                return _mk_assoc(op, [first[k] for k in counts if counts[k] % 2], w)
            nots = [a for a in args if a[0] == "op" and a[1] == "NOT"]
            if nots:
                inner = [a[2][0] if a[0] == "op" and a[1] == "NOT" else a for a in args]
                r = _mk_assoc(op, inner, w)
                return _NOT(r) if len(nots) % 2 else r
    return None


def _rewrite_all(oc, rules):
    oc.exprs = {n: _rewrite(oc, e, rules) for n, e in oc.exprs.items()}


# ---- passes ----------------------------------------------------------------


def _pass_normalize(oc, opts):
    _rewrite_all(oc, ("normalize",))


def _pass_constfold(oc, opts):
    subst = {n: e for n, e in oc.exprs.items() if e[0] in ("lit", "ref", "bits")}

    def leaf(x):
        while x[0] in ("ref", "bits") and x[1] in subst:
            t = subst[x[1]]
            shift, w = (0, x[2]) if x[0] == "ref" else (x[2], x[3])
            if t[0] == "lit":
                return ("lit", (t[1] >> shift) & _mask(w), w)
            if t[0] == "ref":
                x = oc.bits(t[1], shift, w)
            else:
                x = oc.bits(t[1], t[2] + shift, w)
        return x

    oc.exprs = {n: _map_leaves(e, leaf) for n, e in oc.exprs.items()}
    _rewrite_all(oc, ("constfold",))


def _pass_algebra(oc, opts):
    _rewrite_all(oc, ("algebra",))


def _pass_cse(oc, opts):
    saved = dict(oc.exprs)
    order = _topo_names(oc.exprs)
    groups = {}
    for n in order:
        e = oc.exprs[n]
        if e[0] in ("op", "concat"):
            groups.setdefault(_ckey(e), []).append(n)
    rep = {}
    for k, names in groups.items():
        r = sorted(names, key=lambda x: (x not in oc.outset, x))[0]
        rep[k] = r
        for n in names:
            if n != r:
                oc.exprs[n] = ("ref", r, oc.exprs[n][-1])
    # shared sub-expressions -> reference the signal computing them
    order = _topo_names(oc.exprs)
    pos = {n: i for i, n in enumerate(order)}

    def sub(e, lhs):
        if e[0] in ("op", "concat"):
            r = rep.get(_ckey(e))
            if r is not None and r != lhs and r in pos and pos[r] < pos[lhs]:
                return ("ref", r, e[-1])
            if e[0] == "op":
                return ("op", e[1], [sub(a, lhs) for a in e[2]], e[3])
            return ("concat", [sub(a, lhs) for a in e[1]], e[2])
        return e

    for n in order:
        e = oc.exprs[n]
        if e[0] == "op":
            oc.exprs[n] = ("op", e[1], [sub(a, n) for a in e[2]], e[3])
        elif e[0] == "concat":
            oc.exprs[n] = ("concat", [sub(a, n) for a in e[1]], e[2])
    # outputs that merely alias an internal wire take over its expression
    for o in sorted(oc.outputs):
        e = oc.exprs[o]
        if e[0] == "ref" and e[1] in oc.exprs and e[1] not in oc.outset:
            t = e[1]
            oc.exprs[o] = oc.exprs[t]
            oc.exprs[t] = ("ref", o, e[2])
    if _has_cycle(oc.exprs):  # defensive; should not happen
        oc.exprs = saved


def _pass_dce(oc, opts):
    keep = set()
    stack = list(oc.outputs)
    while stack:
        n = stack.pop()
        if n in keep:
            continue
        keep.add(n)
        if n in oc.exprs:
            stack.extend(_expr_deps(oc.exprs[n], []))
    oc.exprs = {n: e for n, e in oc.exprs.items() if n in keep}


def _pass_fanin(oc, opts):
    k = opts.get("fanin")
    if k is None:
        return

    def split(e):
        if e[0] == "concat":
            return ("concat", [split(a) for a in e[1]], e[2])
        if e[0] != "op":
            return e
        op, w = e[1], e[3]
        args = [split(a) for a in e[2]]
        if op in ASSOC_OPS:
            args = _flatten_assoc(op, args)
            while len(args) > k:
                new = []
                for i in range(0, len(args), k):
                    g = args[i:i + k]
                    if len(g) == 1:
                        new.append(g[0])
                    else:
                        nm = oc.fresh(w)
                        oc.exprs[nm] = ("op", op, sorted(g, key=_ekey), w)
                        new.append(("ref", nm, w))
                args = new
            return _mk_assoc(op, args, w)
        return ("op", op, args, w)

    for n in list(oc.exprs):
        e = oc.exprs[n]
        new = split(e)
        if new != e:
            oc.exprs[n] = new


_PASS_FUNCS = {"normalize": _pass_normalize, "constfold": _pass_constfold,
               "algebra": _pass_algebra, "cse": _pass_cse, "dce": _pass_dce,
               "fanin": _pass_fanin}


def optimize(circ, passes, max_iters, opts):
    oc = _OptCirc(circ)
    log = []
    for _ in range(max_iters):
        any_changed = False
        for p in passes:
            before = dict(oc.exprs)
            _PASS_FUNCS[p](oc, opts)
            changed = oc.exprs != before
            any_changed = any_changed or changed
            log.append({"name": p, "changed": changed})
        if not any_changed:
            break
    return oc, log


# ---- export helpers --------------------------------------------------------


def _bench_lower(oc):
    """Rewrite into one BENCH gate per assignment over plain signal names."""
    names = list(oc.inputs) + list(oc.exprs)
    if any(oc.width(n) != 1 for n in names):
        raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
    _rewrite_all(oc, ("normalize",))
    consts = {}

    def const(v):
        if v not in consts:
            if not oc.inputs:
                raise UnsupportedFeatureError(
                    "BENCH format cannot express constants in a circuit without inputs")
            i = ("ref", sorted(oc.inputs)[0], 1)
            if "n" not in consts:
                consts["n"] = oc.fresh(1)
                oc.exprs[consts["n"]] = ("op", "NOT", [i], 1)
            ni = ("ref", consts["n"], 1)
            consts[v] = oc.fresh(1)
            oc.exprs[consts[v]] = ("op", "OR" if v else "AND", [i, ni], 1)
        return ("ref", consts[v], 1)

    def as_ref(e):
        if e[0] == "ref":
            return e
        if e[0] == "bits":
            return ("ref", e[1], 1)
        if e[0] == "lit":
            return const(e[1])
        if e[0] == "concat":
            return as_ref(e[1][0])
        nm = oc.fresh(1)
        oc.exprs[nm] = None
        oc.exprs[nm] = top(e)
        return ("ref", nm, 1)

    def top(e):
        if e[0] == "concat":
            return top(e[1][0])
        if e[0] != "op":
            return ("op", "BUF", [as_ref(e)], 1)
        op, args = e[1], e[2]
        if op == "MUX":
            s, a, b = args
            return top(("op", "OR", [("op", "AND", [s, a], 1),
                                     ("op", "AND", [_NOT(s), b], 1)], 1))
        if op in _REDUCE_OPS:
            return top(args[0])
        if op == "EQ":
            op = "XNOR"
        return ("op", op, [as_ref(a) for a in args], 1)

    for n in _topo_names(oc.exprs):
        oc.exprs[n] = top(oc.exprs[n])


def _rename_compact(oc, order):
    used = set(oc.inputs) | oc.outset
    mapping = {}
    i = 0
    for n in order:
        if n in oc.outset:
            continue
        while "n%d" % i in used:
            i += 1
        mapping[n] = "n%d" % i
        i += 1

    def leaf(x):
        if x[1] in mapping:
            return (x[0], mapping[x[1]]) + tuple(x[2:])
        return x

    oc.exprs = {mapping.get(n, n): _map_leaves(e, leaf) for n, e in oc.exprs.items()}
    for old, new in mapping.items():
        oc.ranges[new] = oc.ranges[old]
    return [mapping.get(n, n) for n in order]


def write_bench(circ, order):
    exprs = {lhs: e for lhs, e, _, _ in circ.assignments}
    lines = ["INPUT(%s)" % n for n in sorted(circ.inputs)]
    lines += ["OUTPUT(%s)" % n for n in sorted(circ.outputs)]
    for n in order:
        e = exprs[n]
        args = [a[1] for a in e[2]]
        if e[1] in ASSOC_OPS or e[1] in _NEG_OPS:
            args.sort()
        lines.append("%s = %s(%s)" % (n, e[1], ",".join(args)))
    return "\n".join(lines) + "\n"


def cmd_opt(args, seed=None):
    verify = False
    rest = []
    for a in args:
        if a == "--verify":
            verify = True
        else:
            rest.append(a)
    fmt, vals, path = _parse_opts(rest, "opt", {
        "-o": "out", "--output": "out", "--out-format": "out_format",
        "--pipeline": "pipeline", "--passes": "passes", "--max-iters": "max_iters",
        "--fanin-limit": "fanin", "--rename": "rename", "--max-input-bits": "max",
        "--trials": "trials", "--report": "report"})
    if "out" not in vals:
        raise CliUsageError("opt requires -o <out_file>")
    out_path = vals["out"]
    pipeline = vals.get("pipeline", "default")
    if pipeline not in PIPELINES:
        raise CliUsageError("invalid --pipeline %r (expected one of: %s)"
                            % (pipeline, ", ".join(PIPELINES)))
    if "passes" in vals:
        passes = _split_names(vals["passes"])
        if not passes:
            raise CliUsageError("--passes requires at least one pass name")
        for p in passes:
            if p not in OPT_PASSES:
                raise CliUsageError("unknown pass %r (expected one of: %s)"
                                    % (p, ", ".join(OPT_PASSES)))
    else:
        passes = list(PIPELINES[pipeline])
    max_iters = _parse_nonneg(vals.get("max_iters", "6"), "--max-iters")
    fanin_s = vals.get("fanin", "none")
    if fanin_s not in ("none", "2", "3", "4"):
        raise CliUsageError("invalid --fanin-limit %r (expected none, 2, 3 or 4)" % fanin_s)
    fanin = None if fanin_s == "none" else int(fanin_s)
    if fanin is not None and "fanin" not in passes:
        passes.append("fanin")
    rename = vals.get("rename", "keep")
    if rename not in ("keep", "compact"):
        raise CliUsageError("invalid --rename %r (expected keep or compact)" % rename)
    out_fmt = vals.get("out_format")
    if out_fmt is not None:
        if out_fmt not in ("circ", "json", "bench"):
            raise CliUsageError(
                "invalid --out-format %r (expected circ, json or bench)" % out_fmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext not in _EXT_FORMATS:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of %s "
                "(use --out-format circ|json|bench)" % (ext, out_path), out_path)
        out_fmt = _EXT_FORMATS[ext]
    limit = trials = None
    if verify:
        if "max" not in vals:
            raise CliUsageError("--verify requires --max-input-bits N")
        limit = _parse_nonneg(vals["max"], "--max-input-bits")
        trials = _parse_nonneg(vals.get("trials", "10000"), "--trials")

    circ, _ = load_circuit(path, fmt)
    oc, log = optimize(circ, passes, max_iters, {"fanin": fanin})
    if out_fmt == "bench":
        _bench_lower(oc)
    order, _ = _canonical_order(oc.to_circuit(), list(oc.exprs))
    if rename == "compact":
        order = _rename_compact(oc, order)
    res = oc.to_circuit()
    if out_fmt == "bench":
        text = write_bench(res, order)
    else:
        text = write_canonical(res, res.inputs, res.outputs, res.wires,
                               list(oc.exprs), out_fmt, order=order)
    _write_file(out_path, text)
    written, _ = load_circuit(out_path, out_fmt)

    result = {"out_path": out_path}
    report_path = vals.get("report")
    if report_path is not None:
        doc = {"input_stats": _stats_of(circ), "output_stats": _stats_of(written),
               "passes": log}
        _write_file(report_path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
        result["report_path"] = report_path

    ce = None
    if verify:
        method, comparisons, ce = _equiv_core(
            circ, written, sorted(circ.outputs), limit, trials, seed)
        if ce is not None:
            result = {"equivalent": False, "counterexample": ce, "__exit__": 10}

    def plain():
        if ce is not None:
            return "not equivalent after optimization\n" + _ce_text(ce)
        return "wrote %s" % out_path

    return result, plain


COMMANDS = {"check": cmd_check, "eval": cmd_eval, "stats": cmd_stats,
            "lint": cmd_lint, "dot": cmd_dot, "cone": cmd_cone,
            "truth-table": cmd_truth_table, "equiv": cmd_equiv, "opt": cmd_opt}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def _emit_error(err, command, json_mode):
    if json_mode:
        _emit_json({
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
    want_help = "--help" in argv or "-h" in argv
    if want_help:
        sys.stdout.write(HELP_TEXT)
        return 0

    command = "__cli__"
    try:
        positionals = []
        want_version = False
        rest = []
        seed_vals = []
        k = 0
        while k < len(argv):
            a = argv[k]
            if a == "--json":
                k += 1
                continue
            if a == "--seed":
                if k + 1 >= len(argv):
                    seed_vals.append(None)
                    k += 1
                else:
                    seed_vals.append(argv[k + 1])
                    k += 2
                continue
            if a.startswith("--seed="):
                seed_vals.append(a[len("--seed="):])
                k += 1
                continue
            rest.append(a)
            k += 1
        for idx, a in enumerate(rest):
            if a == "--version":
                want_version = True
                continue
            if a.startswith("-") and a != "-":
                raise CliUsageError("unknown option: %s" % a)
            # first positional is the command; the rest belongs to it
            positionals = rest[idx:]
            break
        if want_version:
            if json_mode:
                _emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return 0
        if not positionals:
            raise CliUsageError("no command given (try --help)")
        name = positionals[0]
        if name not in COMMANDS:
            raise CliUsageError("unknown command: %s" % name)
        command = name
        seed = None
        for sv in seed_vals:
            if sv is None:
                raise CliUsageError("--seed requires a value")
            if not (sv.isascii() and sv.isdigit()):
                raise CliUsageError(
                    "--seed expects a non-negative integer, got %r" % sv)
            seed = int(sv)
        if name in ("equiv", "opt"):
            result, plain = COMMANDS[name](positionals[1:], seed)
        else:
            result, plain = COMMANDS[name](positionals[1:])
        code = result.pop("__exit__", 0)
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            _emit_json(out)
        else:
            text = plain()
            if text is not None:
                sys.stdout.write(text + "\n")
        return code
    except CircError as err:
        return _emit_error(err, command, json_mode)
    except Exception as ex:  # pragma: no cover - internal failure
        err = CircError("internal error: %s: %s" % (type(ex).__name__, ex))
        err.type_name = "InternalError"
        err.exit_code = 4
        return _emit_error(err, command, json_mode)


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
    sys.exit(main(sys.argv[1:]))
