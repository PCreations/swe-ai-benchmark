#!/usr/bin/env python3
"""circopt - circuit checker/optimizer CLI."""
import json
import os
import sys

VERSION = "circopt 0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4

HELP_TEXT = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Commands:
  check <file>          Parse and validate a circuit file (.circ/.json/.bench)
  eval <file> [--set name=value ...] [--default 0|1] [--allow-extra]
                  [--radix bin|hex|dec] [--mode 2val|3val]
                        Evaluate the circuit (2- or 3-valued logic)
  stats <file>          Print circuit metrics (counts, depth, op histogram)
  lint <file> [--max-input-bits N]
                        Report warnings (unused inputs, constant outputs)
  dot <file> -o <dot_file> [--cone out1,out2,...]
                        Export the circuit as a Graphviz DOT graph
  cone <file> -o <out> --outputs y,z [--out-format circ|json]
                        Extract the cone of influence of some outputs
  truth-table <file> --max-input-bits N [--radix bin|hex|dec] [-o <path>]
                  [--out-format csv|json]
                        Print the exhaustive truth table (2val)
  equiv <a> <b> --max-input-bits N [--trials T] [--outputs y,z]
                        Check functional equivalence (2val)
  opt <file> -o <out> [--out-format circ|json|bench]
                  [--pipeline default|clean|area|depth] [--passes p1,p2,...]
                  [--max-iters K] [--fanin-limit none|2|3|4]
                  [--rename keep|compact] [--verify --max-input-bits N
                  [--trials T]] [--report <report.json>]
                        Optimize a circuit (equivalence-preserving)

Global flags:
  --help                Show this help and exit
  --version             Print version and exit
  --json                Emit exactly one JSON object on stdout
  --format {auto|circ|json|bench}
                        Input circuit format (default auto: by extension)
  --seed <n>            Seed for randomized behavior (non-negative integer)

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""


class CircError(Exception):
    type_name = "Error"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


def _mk(name, code):
    return type(name, (CircError,), {"type_name": name, "exit_code": code})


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
SEED = None

INPUT_FORMAT = "auto"


def parse_literal3(text):
    """Parse a 3-valued runtime literal. Returns (value, xmask, width)."""
    t = text.strip()
    low = t.lower()
    digits = None
    width = None
    if "'" in t:
        size_s, _, rest = t.partition("'")
        if rest[:1].lower() == "b":
            size_s2 = size_s.replace("_", "")
            if not size_s2.isdigit() or not size_s2.isascii():
                raise ValueError("invalid size in literal %r" % text)
            width = int(size_s2)
            if width < 1:
                raise ValueError("literal width must be >= 1 in %r" % text)
            digits = rest[1:].replace("_", "")
            if not digits:
                raise ValueError("missing digits in literal %r" % text)
    elif low.startswith("0b"):
        digits = t[2:].replace("_", "")
        if not digits:
            raise ValueError("missing digits in literal %r" % text)
    elif low == "x":
        return 0, 1, 1
    if digits is None:
        v, w = parse_literal(t)
        return v, 0, w
    if not all(ch in "01xX" for ch in digits):
        raise ValueError("invalid binary literal %r" % text)
    if width is None:
        width = len(digits)
    else:
        if len(digits) > width:
            extra = digits[:len(digits) - width]
            if any(ch != "0" for ch in extra):
                raise ValueError("value of literal %r does not fit in %d bits"
                                 % (text, width))
            digits = digits[len(digits) - width:]
        digits = digits.rjust(width, "0")
    v = int("".join("1" if ch == "1" else "0" for ch in digits), 2)
    x = int("".join("1" if ch in "xX" else "0" for ch in digits), 2)
    return v, x, width


def format_value3(value, xmask, width):
    bits = []
    for i in range(width - 1, -1, -1):
        if (xmask >> i) & 1:
            bits.append("X")
        else:
            bits.append(str((value >> i) & 1))
    s = "".join(bits)
    return s if width == 1 else "0b" + s


def parse_literal(text):
    """Parse a literal string. Returns (value, width) or raises ValueError(msg)."""
    t = text.strip()
    if not t:
        raise ValueError("empty literal")
    if "'" in t:
        size_s, _, rest = t.partition("'")
        size_s = size_s.replace("_", "")
        if not size_s.isdigit() or not size_s.isascii():
            raise ValueError("invalid size in literal %r" % text)
        width = int(size_s)
        if width < 1:
            raise ValueError("literal width must be >= 1 in %r" % text)
        if not rest:
            raise ValueError("missing base in literal %r" % text)
        base_c = rest[0].lower()
        digits = rest[1:].replace("_", "")
        bases = {"b": 2, "h": 16, "d": 10}
        if base_c not in bases:
            raise ValueError("invalid base '%s' in literal %r" % (rest[0], text))
        if not digits:
            raise ValueError("missing digits in literal %r" % text)
        if any(ch in "xXzZ" for ch in digits):
            raise ValueError("X/Z values are not allowed in literal %r" % text)
        try:
            if not digits.isascii():
                raise ValueError
            value = int(digits, bases[base_c])
        except ValueError:
            raise ValueError("invalid digits in literal %r" % text)
        if value >= (1 << width):
            raise ValueError("value %d of literal %r does not fit in %d bits"
                             % (value, text, width))
        return value, width
    low = t.lower()
    if low.startswith("0b") or low.startswith("0x"):
        digits = t[2:].replace("_", "")
        if not digits:
            raise ValueError("missing digits in literal %r" % text)
        if low.startswith("0b"):
            if not all(ch in "01" for ch in digits):
                raise ValueError("invalid binary literal %r" % text)
            return int(digits, 2), len(digits)
        if not all(ch in "0123456789abcdefABCDEF" for ch in digits):
            raise ValueError("invalid hex literal %r" % text)
        return int(digits, 16), 4 * len(digits)
    if t in ("0", "1"):
        return int(t), 1
    if t in ("x", "X"):
        raise ValueError("X values are not allowed")
    raise ValueError("invalid literal %r" % text)


def format_value(value, width, radix):
    if width == 1:
        return str(value)
    if radix == "hex":
        return "0x" + format(value, "0%dx" % ((width + 3) // 4))
    if radix == "dec":
        return str(value)
    return "0b" + format(value, "0%db" % width)


# --------------------------------------------------------------------------
# Lexer / parser
# --------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")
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


class Tok:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # IDENT, NUM, PUNCT, EOL
        self.text = text
        self.col = col  # 1-based


def _is_ident_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_ident_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def tokenize(line, lineno, path):
    toks = []
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if _is_ident_start(c):
            j = i
            while j < n and _is_ident_char(line[j]):
                j += 1
            toks.append(Tok("IDENT", line[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and _is_ident_char(line[j]):
                j += 1
            if j < n and line[j] == "'":
                j += 1
                while j < n and _is_ident_char(line[j]):
                    j += 1
            toks.append(Tok("NUM", line[i:j], i + 1))
            i = j
            continue
        if c in "(),=[]:{}":
            toks.append(Tok("PUNCT", c, i + 1))
            i += 1
            continue
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    # EOL column: point at last non-blank character (or 1 for empty).
    stripped = line.rstrip()
    toks.append(Tok("EOL", "", max(1, len(stripped))))
    return toks


class Expr:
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


class Slice(Expr):
    """v[hi:lo] or v[i] (is_index=True, hi == lo)."""
    def __init__(self, name, hi, lo, is_index, line, col):
        self.name, self.hi, self.lo, self.is_index = name, hi, lo, is_index
        self.line, self.col = line, col


class Concat(Expr):
    def __init__(self, args, line, col):
        self.args, self.line, self.col = args, line, col


class Decl:
    def __init__(self, kind, names, line):
        self.kind = kind  # input/output/wire
        self.names = names  # list of (name, col, msb, lsb, is_vector)
        self.line = line


class Assign:
    def __init__(self, lhs, lhs_col, expr, line):
        self.lhs, self.lhs_col, self.expr, self.line = lhs, lhs_col, expr, line


class LineParser:
    def __init__(self, toks, lineno, path):
        self.toks = toks
        self.pos = 0
        self.lineno = lineno
        self.path = path

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        if t.kind != "EOL":
            self.pos += 1
        return t

    def err(self, msg, tok):
        raise CircParseError(msg, self.path, self.lineno, tok.col)

    def describe(self, tok):
        if tok.kind == "EOL":
            return "end of line"
        return "'%s'" % tok.text

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "PUNCT" or t.text != p:
            self.err("expected '%s' but found %s" % (p, self.describe(t)), t)
        return t

    def is_punct(self, p):
        t = self.peek()
        return t.kind == "PUNCT" and t.text == p

    def parse_int(self):
        t = self.next()
        if t.kind != "NUM" or not t.text.isdigit():
            self.err("expected integer but found %s" % self.describe(t), t)
        return int(t.text)

    def parse_range(self):
        """After '[' consumed: parse 'i]' or 'hi:lo]'. Returns (hi, lo, is_index)."""
        hi = self.parse_int()
        if self.is_punct(":"):
            self.next()
            lo = self.parse_int()
            self.expect_punct("]")
            return hi, lo, False
        self.expect_punct("]")
        return hi, hi, True

    def parse_expr(self):
        t = self.next()
        if t.kind == "NUM":
            try:
                value, width = parse_literal(t.text)
            except ValueError as e:
                self.err(str(e), t)
            return Const(value, self.lineno, t.col, width)
        if t.kind == "PUNCT" and t.text == "{":
            args = []
            while True:
                args.append(self.parse_expr())
                s = self.next()
                if s.kind == "PUNCT" and s.text == ",":
                    continue
                if s.kind == "PUNCT" and s.text == "}":
                    break
                self.err("expected ',' or '}' but found %s" % self.describe(s), s)
            return Concat(args, self.lineno, t.col)
        if t.kind == "IDENT":
            nxt = self.peek()
            if nxt.kind == "PUNCT" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.err("unknown operator '%s'" % t.text, t)
                self.next()
                args = []
                if self.peek().kind == "PUNCT" and self.peek().text == ")":
                    self.next()
                    return Call(op, args, self.lineno, t.col)
                while True:
                    args.append(self.parse_expr())
                    s = self.next()
                    if s.kind == "PUNCT" and s.text == ",":
                        continue
                    if s.kind == "PUNCT" and s.text == ")":
                        break
                    self.err("expected ',' or ')' but found %s" % self.describe(s), s)
                return Call(op, args, self.lineno, t.col)
            if t.text in ("X", "x"):
                self.err("literal X value is not allowed in .circ files", t)
            if self.is_punct("["):
                self.next()
                hi, lo, is_index = self.parse_range()
                return Slice(t.text, hi, lo, is_index, self.lineno, t.col)
            return Ident(t.text, self.lineno, t.col)
        self.err("expected expression but found %s" % self.describe(t), t)

    def parse_line(self):
        first = self.peek()
        second = self.toks[1] if len(self.toks) > 1 else first
        if (first.kind == "IDENT" and first.text.lower() in KEYWORDS
                and not (second.kind == "PUNCT" and second.text == "=")):
            self.next()
            kind = first.text.lower()
            names = []
            while self.peek().kind != "EOL":
                t = self.next()
                if t.kind != "IDENT":
                    self.err("expected identifier in %s declaration but found %s"
                             % (kind, self.describe(t)), t)
                msb, lsb, is_vec = 0, 0, False
                if self.is_punct("["):
                    b = self.next()
                    msb = self.parse_int()
                    self.expect_punct(":")
                    lsb = self.parse_int()
                    self.expect_punct("]")
                    if msb < lsb:
                        self.err("invalid range [%d:%d] for '%s' (msb must be >= lsb)"
                                 % (msb, lsb, t.text), b)
                    is_vec = True
                names.append((t.text, t.col, msb, lsb, is_vec))
            if not names:
                self.err("empty %s declaration" % kind, self.peek())
            return Decl(kind, names, self.lineno)
        if first.kind != "IDENT":
            self.err("expected declaration or assignment but found %s"
                     % self.describe(first), first)
        self.next()
        self.expect_punct("=")
        expr = self.parse_expr()
        t = self.peek()
        if t.kind != "EOL":
            self.err("unexpected %s after expression" % self.describe(t), t)
        return Assign(first.text, first.col, expr, self.lineno)


def parse_circ(text, path):
    stmts = []
    for idx, raw in enumerate(text.splitlines()):
        lineno = idx + 1
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        toks = tokenize(raw, lineno, path)
        if toks[0].kind == "EOL":
            continue
        stmts.append(LineParser(toks, lineno, path).parse_line())
    return stmts


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.assigns = {}  # name -> Expr
        self.assign_order = []
        self.ranges = {}  # name -> (msb, lsb)
        self.vectors = set()

    def width(self, name):
        msb, lsb = self.ranges[name]
        return msb - lsb + 1


def expr_deps(expr, out):
    if isinstance(expr, (Ident, Slice)):
        out.append(expr.name)
    elif isinstance(expr, (Call, Concat)):
        for a in expr.args:
            expr_deps(a, out)
    return out


def validate(stmts, path):
    c = Circuit()
    kinds = {}
    seen_assign = False
    assign_line = {}
    for st in stmts:
        if isinstance(st, Decl):
            if seen_assign:
                raise DeclarationAfterAssignmentError(
                    "'%s' declaration appears after an assignment" % st.kind,
                    path, st.line, None)
            for name, col, msb, lsb, is_vec in st.names:
                if name in kinds:
                    raise DuplicateNameError(
                        "name '%s' is already declared as %s" % (name, kinds[name]),
                        path, st.line, col)
                kinds[name] = st.kind
                c.ranges[name] = (msb, lsb)
                if is_vec:
                    c.vectors.add(name)
                getattr(c, st.kind + "s").append(name)
            continue
        seen_assign = True
        lhs = st.lhs
        if lhs not in kinds:
            raise UndefinedNameError("assignment to undeclared name '%s'" % lhs,
                                     path, st.line, st.lhs_col)
        if kinds[lhs] == "input":
            raise InputAssignmentError("cannot assign to input '%s'" % lhs,
                                       path, st.line, st.lhs_col)
        if lhs in c.assigns:
            raise MultipleAssignmentError(
                "signal '%s' is assigned more than once (first at line %d)"
                % (lhs, assign_line[lhs]), path, st.line, st.lhs_col)
        w = _check_expr(st.expr, kinds, c, path)
        lw = c.width(lhs)
        if w != lw:
            raise WidthMismatchError(
                "width mismatch in assignment to '%s': signal width %d, expression width %d"
                % (lhs, lw, w), path, st.line, st.lhs_col)
        c.assigns[lhs] = st.expr
        assign_line[lhs] = st.line
        c.assign_order.append(lhs)

    for name in c.outputs + c.wires:
        if name not in c.assigns:
            raise UnassignedSignalError(
                "%s '%s' is never assigned" % (kinds[name], name), path, None, None)

    _check_cycles(c, path)
    return c


BITWISE = ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR")


def _check_expr(expr, kinds, c, path):
    """Validate expression; annotate and return its width."""
    if isinstance(expr, Const):
        return expr.width
    if isinstance(expr, Ident):
        if expr.name not in kinds:
            raise UndefinedNameError("undefined name '%s'" % expr.name,
                                     path, expr.line, expr.col)
        expr.width = c.width(expr.name)
        return expr.width
    if isinstance(expr, Slice):
        if expr.name not in kinds:
            raise UndefinedNameError("undefined name '%s'" % expr.name,
                                     path, expr.line, expr.col)
        msb, lsb = c.ranges[expr.name]
        w = msb - lsb + 1
        if expr.is_index:
            if not (lsb <= expr.hi <= msb):
                raise IndexOutOfBoundsError(
                    "index %d out of bounds for '%s[%d:%d]' (width %d)"
                    % (expr.hi, expr.name, msb, lsb, w), path, expr.line, expr.col)
        else:
            if expr.hi < expr.lo or expr.lo < lsb or expr.hi > msb:
                raise IndexOutOfBoundsError(
                    "slice [%d:%d] out of bounds for '%s[%d:%d]' (width %d)"
                    % (expr.hi, expr.lo, expr.name, msb, lsb, w),
                    path, expr.line, expr.col)
        expr.shift = expr.lo - lsb
        expr.width = expr.hi - expr.lo + 1
        return expr.width
    if isinstance(expr, Concat):
        expr.width = sum(_check_expr(a, kinds, c, path) for a in expr.args)
        return expr.width
    lo, hi = OPERATORS[expr.op]
    n = len(expr.args)
    if n < lo or (hi is not None and n > hi):
        if hi == lo:
            want = "exactly %d" % lo
        else:
            want = "at least %d" % lo
        raise ArityError("%s expects %s argument(s), got %d" % (expr.op, want, n),
                         path, expr.line, expr.col)
    ws = [_check_expr(a, kinds, c, path) for a in expr.args]
    op = expr.op

    def mismatch(what, w1, w2):
        raise WidthMismatchError("%s: width mismatch %s (%d vs %d)" % (op, what, w1, w2),
                                 path, expr.line, expr.col)

    if op in BITWISE:
        for w in ws[1:]:
            if w != ws[0]:
                mismatch("between operands", ws[0], w)
        expr.width = ws[0]
    elif op in ("MUX", "ITE"):
        if ws[0] != 1:
            raise WidthMismatchError(
                "%s: selector must have width 1, got width %d" % (op, ws[0]),
                path, expr.line, expr.col)
        if ws[1] != ws[2]:
            mismatch("between data operands", ws[1], ws[2])
        expr.width = ws[1]
    elif op == "EQ":
        if ws[0] != ws[1]:
            mismatch("between operands", ws[0], ws[1])
        expr.width = 1
    else:  # reductions
        expr.width = 1
    return expr.width


def _check_cycles(c, path):
    deps = {name: expr_deps(c.assigns[name], []) for name in c.assign_order}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {name: WHITE for name in deps}
    for root in c.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if d not in deps:
                    continue  # input
                if color[d] == GRAY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError("combinational cycle detected: " + " -> ".join(cyc),
                                     path, None, None)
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


def _read_text(path, parse_err):
    if not os.path.isfile(path):
        raise FileNotFoundErr("file not found: %s" % path, path, None, None)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError as e:
        raise parse_err("file is not valid UTF-8: %s" % e, path, 1, 1)
    except OSError as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path, None, None)


def load_circ(path):
    text = _read_text(path, CircParseError)
    stmts = parse_circ(text, path)
    return validate(stmts, path)


# ---------------------------- JSON format ---------------------------------

def _is_identifier(s):
    return (isinstance(s, str) and len(s) > 0 and _is_ident_start(s[0])
            and all(_is_ident_char(ch) for ch in s))


def _parse_expr_string(text, path):
    if "\n" in text or "\r" in text:
        raise CircParseError("expression must be a single line", path, None, None)
    toks = tokenize(text, None, path)
    lp = LineParser(toks, None, path)
    if toks[0].kind == "EOL":
        raise CircParseError("empty expression", path, None, 1)
    expr = lp.parse_expr()
    t = lp.peek()
    if t.kind != "EOL":
        lp.err("unexpected %s after expression" % lp.describe(t), t)
    return expr


def load_json(path):
    text = _read_text(path, JsonParseError)

    def bad(msg):
        raise JsonSchemaError(msg, path, None, None)

    def _no_const(s):
        raise ValueError("invalid JSON constant %s" % s)

    try:
        data = json.loads(text, parse_constant=_no_const)
    except (ValueError, RecursionError) as e:
        line = getattr(e, "lineno", None)
        col = getattr(e, "colno", None)
        msg = getattr(e, "msg", None) or str(e)
        raise JsonParseError("invalid JSON: %s" % msg, path, line, col)
    if not isinstance(data, dict):
        bad("top-level JSON value must be an object")
    for key in ("format_version", "inputs", "outputs", "wires", "assignments"):
        if key not in data:
            bad("missing required key '%s'" % key)
    fv = data["format_version"]
    if isinstance(fv, bool) or not isinstance(fv, int) or fv != 1:
        bad("format_version must be 1, got %s" % json.dumps(fv))

    stmts = []
    for kind, key in (("input", "inputs"), ("output", "outputs"), ("wire", "wires")):
        lst = data[key]
        if not isinstance(lst, list):
            bad("'%s' must be an array" % key)
        names = []
        for i, p in enumerate(lst):
            where = "%s[%d]" % (key, i)
            if not isinstance(p, dict):
                bad("%s must be an object" % where)
            for k in ("name", "msb", "lsb"):
                if k not in p:
                    bad("%s is missing required key '%s'" % (where, k))
            name = p["name"]
            if not isinstance(name, str):
                bad("%s.name must be a string" % where)
            if not _is_identifier(name):
                bad("%s.name %s is not a valid identifier" % (where, json.dumps(name)))
            msb, lsb = p["msb"], p["lsb"]
            for k, v in (("msb", msb), ("lsb", lsb)):
                if isinstance(v, bool) or not isinstance(v, int):
                    bad("%s.%s must be an integer" % (where, k))
                if v < 0:
                    bad("%s.%s must be >= 0" % (where, k))
            if msb < lsb:
                bad("%s: msb (%d) must be >= lsb (%d)" % (where, msb, lsb))
            names.append((name, None, msb, lsb, msb != 0 or lsb != 0))
        if names:
            stmts.append(Decl(kind, names, None))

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
                bad("%s is missing required key '%s'" % (where, k))
        lhs, rhs = a["lhs"], a["rhs"]
        if not isinstance(lhs, str):
            bad("%s.lhs must be a string" % where)
        if not _is_identifier(lhs):
            bad("%s.lhs %s is not a valid identifier" % (where, json.dumps(lhs)))
        if not isinstance(rhs, str):
            bad("%s.rhs must be a string" % where)
        parsed.append((lhs, rhs))
    for lhs, rhs in parsed:
        expr = _parse_expr_string(rhs, path)
        stmts.append(Assign(lhs, None, expr, None))
    return validate(stmts, path)


# ---------------------------- BENCH format --------------------------------

BENCH_OPS = {"NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR"}


def _bench_tokenize(line, lineno, path):
    toks = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if c in "[]":
            raise BenchParseError(
                "'%s' is not allowed in BENCH identifiers (scalar-only format)" % c,
                path, lineno, i + 1)
        if _is_ident_start(c):
            j = i
            while j < n and _is_ident_char(line[j]):
                j += 1
            if j < n and line[j] in "[]":
                raise BenchParseError(
                    "'%s' is not allowed in BENCH identifiers (scalar-only format)"
                    % line[j], path, lineno, j + 1)
            toks.append(Tok("IDENT", line[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and (_is_ident_char(line[j]) or line[j] == "'"):
                j += 1
            raise BenchParseError("literal '%s' is not allowed in BENCH files"
                                  % line[i:j], path, lineno, i + 1)
        if c in "(),=":
            toks.append(Tok("PUNCT", c, i + 1))
            i += 1
            continue
        raise BenchParseError("unexpected character %r" % c, path, lineno, i + 1)
    toks.append(Tok("EOL", "", max(1, len(line.rstrip()))))
    return toks


class _BenchLine(LineParser):
    def err(self, msg, tok):
        raise BenchParseError(msg, self.path, self.lineno, tok.col)

    def parse_bench_expr(self):
        t = self.next()
        if t.kind != "IDENT":
            self.err("expected identifier or operator call but found %s"
                     % self.describe(t), t)
        if not self.is_punct("("):
            return Ident(t.text, self.lineno, t.col)
        op = t.text.upper()
        if op not in BENCH_OPS:
            self.err("unknown BENCH operator '%s'" % t.text, t)
        self.next()
        args = []
        if self.is_punct(")"):
            self.next()
            return Call(op, args, self.lineno, t.col)
        while True:
            args.append(self.parse_bench_expr())
            s = self.next()
            if s.kind == "PUNCT" and s.text == ",":
                continue
            if s.kind == "PUNCT" and s.text == ")":
                break
            self.err("expected ',' or ')' but found %s" % self.describe(s), s)
        return Call(op, args, self.lineno, t.col)

    def expect_eol(self):
        t = self.peek()
        if t.kind != "EOL":
            self.err("unexpected %s at end of statement" % self.describe(t), t)


def _bench_define(defined, name, kind, path, line, col):
    if name in defined:
        prev = defined[name]
        what = "an input" if prev == "input" else "already assigned"
        raise RedefinitionError("signal '%s' is redefined (%s)" % (name, what),
                                path, line, col)
    defined[name] = kind


def load_bench(path):
    text = _read_text(path, BenchParseError)
    inputs = []          # (name, line, col)
    outputs = []         # (name, line, col)
    assigns = []         # (name, expr, line, col)
    defined = {}
    for idx, raw in enumerate(text.splitlines()):
        lineno = idx + 1
        toks = _bench_tokenize(raw, lineno, path)
        if toks[0].kind == "EOL":
            continue
        p = _BenchLine(toks, lineno, path)
        first = p.next()
        if first.kind != "IDENT":
            p.err("expected statement but found %s" % p.describe(first), first)
        if p.is_punct("(") and first.text.upper() in ("INPUT", "OUTPUT"):
            p.next()
            nt = p.next()
            if nt.kind != "IDENT":
                p.err("expected identifier but found %s" % p.describe(nt), nt)
            p.expect_punct(")")
            p.expect_eol()
            lst = inputs if first.text.upper() == "INPUT" else outputs
            if lst is inputs:
                _bench_define(defined, nt.text, "input", path, lineno, nt.col)
            lst.append((nt.text, lineno, nt.col))
            continue
        if not p.is_punct("="):
            t = p.peek()
            p.err("expected '=' but found %s" % p.describe(t), t)
        p.next()
        expr = p.parse_bench_expr()
        p.expect_eol()
        _bench_define(defined, first.text, "wire", path, lineno, first.col)
        assigns.append((first.text, expr, lineno, first.col))

    c = Circuit()
    kinds = {}
    for name, line, col in inputs:
        kinds[name] = "input"
        c.inputs.append(name)
        c.ranges[name] = (0, 0)
    for name, expr, line, col in assigns:
        kinds[name] = "wire"
        c.ranges[name] = (0, 0)
        c.assigns[name] = expr
        c.assign_order.append(name)
    seen_out = set()
    for name, line, col in outputs:
        if name not in kinds:
            raise UndefinedNameError(
                "OUTPUT references undefined name '%s'" % name, path, line, col)
        if name not in seen_out:
            seen_out.add(name)
            c.outputs.append(name)
    for name, expr, line, col in assigns:
        _check_expr(expr, kinds, c, path)
        if name not in seen_out:
            c.wires.append(name)
    _check_cycles(c, path)
    return c


# ---------------------------- dispatch ------------------------------------

FORMAT_BY_EXT = {".circ": "circ", ".json": "json", ".bench": "bench"}
LOADERS = {"circ": load_circ, "json": load_json, "bench": load_bench}


def detect_format(path, fmt):
    if fmt and fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext not in FORMAT_BY_EXT:
        raise UnknownInputFormatError(
            "cannot determine input format from extension %r of '%s' "
            "(use --format circ|json|bench)" % (ext, path), path, None, None)
    return FORMAT_BY_EXT[ext]


def load_circuit(path):
    fmt = detect_format(path, INPUT_FORMAT)
    return fmt, LOADERS[fmt](path)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _ports(c, names):
    return [{"name": n, "msb": c.ranges[n][0], "lsb": c.ranges[n][1]}
            for n in sorted(names)]


def cmd_check(args, json_mode):
    files = []
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option for check: %s" % a)
        files.append(a)
    if len(files) != 1:
        raise CliUsageError("check requires exactly one file argument")
    path = files[0]
    fmt, c = load_circuit(path)
    result = {
        "ok": True,
        "command": "check",
        "format": fmt,
        "inputs": _ports(c, c.inputs),
        "outputs": _ports(c, c.outputs),
    }
    if json_mode:
        emit_json(result)
    else:
        print("OK: %s" % path)
        print("inputs: %s" % ", ".join(p["name"] for p in result["inputs"]))
        print("outputs: %s" % ", ".join(p["name"] for p in result["outputs"]))
    return EXIT_OK


def _parse_bit(text, what):
    t = text.strip()
    if t in ("0", "1"):
        return int(t)
    raise InputValueParseError("invalid value %r for %s (expected 0 or 1)" % (text, what))


def _topo_order(c):
    """Return assigned signal names in dependency order (iterative DFS)."""
    order = []
    done = set()
    for root in c.assign_order:
        if root in done:
            continue
        stack = [(root, iter(expr_deps(c.assigns[root], [])))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            pushed = False
            for d in it:
                if d in c.assigns and d not in done:
                    done.add(d)
                    stack.append((d, iter(expr_deps(c.assigns[d], []))))
                    pushed = True
                    break
            if not pushed:
                order.append(node)
                stack.pop()
    return order


def _eval2(expr, env):
    if isinstance(expr, Const):
        return expr.value
    if isinstance(expr, Ident):
        return env[expr.name]
    if isinstance(expr, Slice):
        return (env[expr.name] >> expr.shift) & ((1 << expr.width) - 1)
    if isinstance(expr, Concat):
        r = 0
        for a in expr.args:
            r = (r << a.width) | _eval2(a, env)
        return r
    op = expr.op
    if op in ("MUX", "ITE"):
        sel = _eval2(expr.args[0], env)
        return _eval2(expr.args[1] if sel else expr.args[2], env)
    vals = [_eval2(a, env) for a in expr.args]
    mask = (1 << expr.args[0].width) - 1
    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return mask ^ vals[0]
    if op == "REDUCE_AND":
        return 1 if vals[0] == mask else 0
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
        return r if op == "AND" else mask ^ r
    if op in ("OR", "NOR"):
        r = 0
        for v in vals:
            r |= v
        return r if op == "OR" else mask ^ r
    if op in ("XOR", "XNOR"):
        r = 0
        for v in vals:
            r ^= v
        return r if op == "XOR" else mask ^ r
    raise CircError("unsupported operator %s" % op)


def _eval3(expr, env):
    """Evaluate in 3-valued logic. Values are (v, x) with v & x == 0."""
    if isinstance(expr, Const):
        return expr.value, 0
    if isinstance(expr, Ident):
        return env[expr.name]
    if isinstance(expr, Slice):
        v, x = env[expr.name]
        m = (1 << expr.width) - 1
        return (v >> expr.shift) & m, (x >> expr.shift) & m
    if isinstance(expr, Concat):
        rv = rx = 0
        for a in expr.args:
            v, x = _eval3(a, env)
            rv = (rv << a.width) | v
            rx = (rx << a.width) | x
        return rv, rx
    op = expr.op
    if op in ("MUX", "ITE"):
        mask = (1 << expr.args[1].width) - 1
        sv, sx = _eval3(expr.args[0], env)
        if not sx:
            return _eval3(expr.args[1] if sv else expr.args[2], env)
        av, ax = _eval3(expr.args[1], env)
        bv, bx = _eval3(expr.args[2], env)
        x = (ax | bx | (av ^ bv)) & mask
        return av & ~x & mask, x
    mask = (1 << expr.args[0].width) - 1
    vals = [_eval3(a, env) for a in expr.args]

    def inv(r):
        v, x = r
        return (~v) & ~x & mask, x

    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return inv(vals[0])
    if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
        v, x = vals[0]
        zeros = mask & ~v & ~x
        if op == "REDUCE_AND":
            if zeros:
                return 0, 0
            return (0, 1) if x else (1, 0)
        if op == "REDUCE_OR":
            if v:
                return 1, 0
            return (0, 1) if x else (0, 0)
        if x:
            return 0, 1
        return bin(v).count("1") & 1, 0
    if op == "EQ":
        (av, ax), (bv, bx) = vals
        known = mask & ~ax & ~bx
        if (av ^ bv) & known:
            return 0, 0
        if ax | bx:
            return 0, 1
        return 1, 0
    if op in ("AND", "NAND"):
        ones, zeros = mask, 0
        for v, x in vals:
            ones &= v
            zeros |= mask & ~v & ~x
        r = (ones, mask & ~ones & ~zeros)
        return r if op == "AND" else inv(r)
    if op in ("OR", "NOR"):
        ones, zeros = 0, mask
        for v, x in vals:
            ones |= v
            zeros &= mask & ~v & ~x
        r = (ones, mask & ~ones & ~zeros)
        return r if op == "OR" else inv(r)
    if op in ("XOR", "XNOR"):
        rv = rx = 0
        for v, x in vals:
            rv ^= v
            rx |= x
        r = (rv & ~rx, rx)
        return r if op == "XOR" else inv(r)
    raise CircError("unsupported operator %s" % op)


def evaluate_circuit3(c, inputs):
    env = dict(inputs)
    for name in _topo_order(c):
        env[name] = _eval3(c.assigns[name], env)
    return env


def evaluate_circuit(c, inputs):
    env = dict(inputs)
    for name in _topo_order(c):
        env[name] = _eval2(c.assigns[name], env)
    return env


def cmd_eval(args, json_mode):
    files = []
    sets = []  # (name, value)
    default = None
    allow_extra = False
    radix = "bin"
    mode = "2val"
    default_raw = None
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            if a == "--set":
                if i + 1 >= n:
                    raise CliUsageError("--set requires an argument name=value")
                spec = args[i + 1]
                i += 2
            else:
                spec = a[len("--set="):]
                i += 1
            if "=" not in spec:
                raise InputValueParseError(
                    "invalid --set argument %r (expected name=value)" % spec)
            name, val = spec.split("=", 1)
            name = name.strip()
            if not name:
                raise InputValueParseError(
                    "invalid --set argument %r (empty input name)" % spec)
            sets.append((name, val))
            continue
        if a == "--mode" or a.startswith("--mode="):
            if a == "--mode":
                if i + 1 >= n:
                    raise CliUsageError("--mode requires a value (2val or 3val)")
                val = args[i + 1]
                i += 2
            else:
                val = a[len("--mode="):]
                i += 1
            if val not in ("2val", "3val"):
                raise CliUsageError("invalid --mode %r (expected 2val or 3val)" % val)
            mode = val
            continue
        if a == "--radix" or a.startswith("--radix="):
            if a == "--radix":
                if i + 1 >= n:
                    raise CliUsageError("--radix requires a value (bin, hex or dec)")
                val = args[i + 1]
                i += 2
            else:
                val = a[len("--radix="):]
                i += 1
            if val not in ("bin", "hex", "dec"):
                raise CliUsageError("invalid --radix %r (expected bin, hex or dec)" % val)
            radix = val
            continue
        if a == "--default" or a.startswith("--default="):
            if a == "--default":
                if i + 1 >= n:
                    raise CliUsageError("--default requires a value (0 or 1)")
                val = args[i + 1]
                i += 2
            else:
                val = a[len("--default="):]
                i += 1
            default_raw = val
            continue
        if a == "--allow-extra":
            allow_extra = True
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option for eval: %s" % a)
        files.append(a)
        i += 1
    three = mode == "3val"
    if three and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            "--radix %s is not allowed with --mode 3val (only bin)" % radix)
    parsed_sets = []
    for name, val in sets:
        try:
            if three:
                parsed = parse_literal3(val)
            else:
                v, w = parse_literal(val)
                parsed = (v, 0, w)
        except ValueError as e:
            raise InputValueParseError(
                "invalid value %r for input '%s': %s" % (val, name, e))
        parsed_sets.append((name, val, parsed))
    if default_raw is not None:
        if three and default_raw.strip() in ("x", "X"):
            default = "X"
        else:
            default = _parse_bit(default_raw, "--default")
    if len(files) != 1:
        raise CliUsageError("eval requires exactly one file argument")
    path = files[0]
    _fmt, c = load_circuit(path)

    input_set = set(c.inputs)
    values = {}
    unknown = []
    for name, raw, (v, xm, w) in parsed_sets:
        if name in input_set:
            dw = c.width(name)
            if w != dw:
                raise InputWidthMismatchError(
                    "input '%s' has width %d but value %r has width %d"
                    % (name, dw, raw, w))
            values[name] = (v, xm) if three else v
        elif name not in unknown:
            unknown.append(name)
    if unknown and not allow_extra:
        raise UnknownInputError("unknown input(s): %s" % ", ".join(sorted(unknown)))
    missing = [nm for nm in c.inputs if nm not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): %s"
                                    % ", ".join(sorted(missing)))
        for nm in missing:
            full = (1 << c.width(nm)) - 1
            if three:
                if default == "X":
                    values[nm] = (0, full)
                else:
                    values[nm] = (full if default else 0, 0)
            else:
                values[nm] = full if default else 0

    if three:
        env = evaluate_circuit3(c, values)

        def fmt(o):
            return format_value3(env[o][0], env[o][1], c.width(o))
    else:
        env = evaluate_circuit(c, values)

        def fmt(o):
            return format_value(env[o], c.width(o), radix)
    outs = sorted(c.outputs)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "eval",
            "mode": mode,
            "radix": radix,
            "outputs": [{"name": o, "msb": c.ranges[o][0], "lsb": c.ranges[o][1],
                         "value": fmt(o)}
                        for o in outs],
        })
    else:
        for o in outs:
            print("%s=%s" % (o, fmt(o)))
    return EXIT_OK


# --------------------------------------------------------------------------
# Analysis commands: stats, lint, dot
# --------------------------------------------------------------------------

HIST_KEYS = ("AND", "BUF", "CONCAT", "EQ", "MUX", "NAND", "NOR", "NOT", "OR",
             "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR", "XOR", "XNOR")


def op_category(expr):
    if isinstance(expr, Concat):
        return "CONCAT"
    if isinstance(expr, Call):
        return "MUX" if expr.op == "ITE" else expr.op
    return "BUF"


def _parse_cmd_args(args, cmd, opts, nfiles=1):
    """Parse args; opts maps option name -> True if it takes a value.
    Returns (files, values)."""
    files = []
    values = {}
    i, n = 0, len(args)
    while i < n:
        a = args[i]
        if a.startswith("-") and a != "-":
            name, eq, val = a.partition("=")
            if name not in opts:
                raise CliUsageError("unknown option for %s: %s" % (cmd, a))
            if opts[name]:
                if not eq:
                    if i + 1 >= n:
                        raise CliUsageError("%s requires a value" % name)
                    val = args[i + 1]
                    i += 1
                values[name] = val
            else:
                if eq:
                    raise CliUsageError("%s does not take a value" % name)
                values[name] = True
            i += 1
            continue
        files.append(a)
        i += 1
    if nfiles != 1:
        if len(files) != nfiles:
            raise CliUsageError("%s requires exactly %d file arguments" % (cmd, nfiles))
        return files, values
    if len(files) != 1:
        raise CliUsageError("%s requires exactly one file argument" % cmd)
    return files[0], values


def _signal_depths(c):
    depth = {nm: 0 for nm in c.inputs}
    for name in _topo_order(c):
        ds = expr_deps(c.assigns[name], [])
        depth[name] = 1 + max((depth.get(d, 0) for d in ds), default=0)
    return depth


def _cone(c, roots):
    """Set of signals (inputs and assigned) transitively needed by roots."""
    seen = set()
    stack = list(roots)
    while stack:
        s = stack.pop()
        if s in seen:
            continue
        seen.add(s)
        if s in c.assigns:
            stack.extend(expr_deps(c.assigns[s], []))
    return seen


def _circuit_stats(c):
    edges = 0
    hist = {k: 0 for k in HIST_KEYS}
    for name in c.assign_order:
        expr = c.assigns[name]
        edges += len(expr_deps(expr, []))
        cat = op_category(expr)
        hist[cat] = hist.get(cat, 0) + 1
    depth = _signal_depths(c)
    result = {
        "inputs_count": len(c.inputs),
        "outputs_count": len(c.outputs),
        "wires_count": len(c.wires),
        "assignments_count": len(c.assign_order),
        "edges_count": edges,
        "depth": max((depth.get(o, 0) for o in c.outputs), default=0),
        "op_histogram": hist,
    }
    return result


def cmd_stats(args, json_mode):
    path, _ = _parse_cmd_args(args, "stats", {})
    _fmt, c = load_circuit(path)
    result = {"ok": True, "command": "stats"}
    result.update(_circuit_stats(c))
    if json_mode:
        emit_json(result)
    else:
        for k, v in result.items():
            if k in ("ok", "command"):
                continue
            if k == "op_histogram":
                print("op_histogram:")
                for op, cnt in v.items():
                    print("  %s: %d" % (op, cnt))
            else:
                print("%s: %d" % (k, v))
    return EXIT_OK


# ---- bit-sliced exhaustive simulation ------------------------------------

def _bs_eval(expr, env, full):
    """Evaluate expr; each value is a list of bit-ints, index 0 = LSB."""
    if isinstance(expr, Const):
        return [full if (expr.value >> i) & 1 else 0 for i in range(expr.width)]
    if isinstance(expr, Ident):
        return env[expr.name]
    if isinstance(expr, Slice):
        return env[expr.name][expr.shift:expr.shift + expr.width]
    if isinstance(expr, Concat):
        r = []
        for a in reversed(expr.args):
            r.extend(_bs_eval(a, env, full))
        return r
    op = expr.op
    vals = [_bs_eval(a, env, full) for a in expr.args]
    if op in ("MUX", "ITE"):
        s = vals[0][0]
        ns = full ^ s
        return [(s & a) | (ns & b) for a, b in zip(vals[1], vals[2])]
    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return [full ^ b for b in vals[0]]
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
            r &= full ^ (a ^ b)
        return [r]
    w = len(vals[0])
    out = []
    for i in range(w):
        bits = [v[i] for v in vals]
        if op in ("AND", "NAND"):
            r = full
            for b in bits:
                r &= b
        elif op in ("OR", "NOR"):
            r = 0
            for b in bits:
                r |= b
        elif op in ("XOR", "XNOR"):
            r = 0
            for b in bits:
                r ^= b
        else:
            raise CircError("unsupported operator %s" % op)
        if op in ("NAND", "NOR", "XNOR"):
            r ^= full
        out.append(r)
    return out


def _pattern(j, P):
    """Bit-int over P patterns where pattern k has value bit j of k."""
    half = 1 << j
    p = ((1 << half) - 1) << half
    length = half << 1
    while length < P:
        p |= p << length
        length <<= 1
    return p & ((1 << P) - 1)


def _constant_outputs(c, M):
    P = 1 << M
    full = (1 << P) - 1
    env = {}
    j = 0
    for nm in c.inputs:
        bits = []
        for _ in range(c.width(nm)):
            bits.append(_pattern(j, P))
            j += 1
        env[nm] = bits
    for name in _topo_order(c):
        env[name] = _bs_eval(c.assigns[name], env, full)
    res = {}
    for o in c.outputs:
        bits = env[o]
        if all(b == 0 or b == full for b in bits):
            val = 0
            for i, b in enumerate(bits):
                if b:
                    val |= 1 << i
            w = c.width(o)
            if o in c.vectors:
                res[o] = "0b" + format(val, "0%db" % w)
            else:
                res[o] = str(val)
    return res


def cmd_lint(args, json_mode):
    path, opts = _parse_cmd_args(args, "lint", {"--max-input-bits": True})
    limit = 16
    if "--max-input-bits" in opts:
        raw = opts["--max-input-bits"].strip()
        if not raw.isdigit() or not raw.isascii():
            raise CliUsageError("invalid --max-input-bits %r (expected a non-negative "
                                "integer)" % opts["--max-input-bits"])
        limit = int(raw)
    _fmt, c = load_circuit(path)
    warnings = []
    used = _cone(c, c.outputs)
    for nm in c.inputs:
        if nm not in used:
            warnings.append({"type": "UnusedInputWarning", "name": nm,
                             "message": "input '%s' is not used by any output" % nm})
    M = sum(c.width(nm) for nm in c.inputs)
    if M > limit:
        warnings.append({
            "type": "ConstantOutputCheckSkippedWarning", "name": None,
            "message": "constant output check skipped: %d input bits exceeds limit %d"
                       % (M, limit)})
    else:
        for o, val in _constant_outputs(c, M).items():
            warnings.append({"type": "ConstantOutputWarning", "name": o,
                             "message": "output '%s' is constant" % o, "value": val})
    warnings.sort(key=lambda w: (w["type"], w["name"] or ""))
    if json_mode:
        emit_json({"ok": True, "command": "lint", "warnings": warnings})
    else:
        if not warnings:
            print("no warnings")
        for w in warnings:
            line = "%s: %s" % (w["type"], w["message"])
            if "value" in w:
                line += " (value %s)" % w["value"]
            print(line)
    return EXIT_OK


def _dot_quote(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def cmd_dot(args, json_mode):
    path, opts = _parse_cmd_args(args, "dot", {"-o": True, "--output": True,
                                               "--cone": True})
    out_path = opts.get("-o", opts.get("--output"))
    if out_path is None or out_path == "":
        raise CliUsageError("dot requires an output file (-o <dot_file>)")
    cone_names = None
    if "--cone" in opts:
        cone_names = [s.strip() for s in opts["--cone"].split(",") if s.strip()]
        if not cone_names:
            raise CliUsageError("--cone requires at least one output name")
    _fmt, c = load_circuit(path)
    if cone_names is not None:
        outs = set(c.outputs)
        for nm in cone_names:
            if nm not in outs:
                raise UndefinedNameError("unknown output: %s" % nm)
        keep = _cone(c, cone_names)
    else:
        keep = set(c.inputs) | set(c.assigns)

    def label(nm):
        if nm in c.vectors:
            msb, lsb = c.ranges[nm]
            return "%s[%d:%d]" % (nm, msb, lsb)
        return nm

    input_set = set(c.inputs)
    lines = set()
    for nm in c.inputs:
        if nm in keep:
            lines.add("%s [label=%s];" % (_dot_quote("in:" + nm), _dot_quote(label(nm))))
    for nm in c.assign_order:
        if nm not in keep:
            continue
        sig = _dot_quote("sig:" + nm)
        opn = _dot_quote("op:" + nm)
        lines.add("%s [label=%s];" % (sig, _dot_quote(label(nm))))
        lines.add("%s [label=%s];" % (opn, _dot_quote(op_category(c.assigns[nm]))))
        for d in expr_deps(c.assigns[nm], []):
            src = ("in:" if d in input_set else "sig:") + d
            lines.add("%s -> %s;" % (_dot_quote(src), opn))
        lines.add("%s -> %s;" % (opn, sig))
    text = "digraph circopt {\n" + "".join("  %s\n" % ln for ln in sorted(lines)) + "}\n"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise CliUsageError("cannot write output file %s: %s" % (out_path, e))
    if json_mode:
        emit_json({"ok": True, "command": "dot", "dot_path": out_path})
    else:
        print("wrote %s" % out_path)
    return EXIT_OK


# --------------------------------------------------------------------------
# cone / truth-table / equiv
# --------------------------------------------------------------------------

ASSOC_OPS = ("AND", "OR", "XOR")


def format_expr(expr):
    """Canonical textual form of an expression (with associative flattening)."""
    if isinstance(expr, Const):
        if expr.width == 1:
            return str(expr.value)
        return "0b" + format(expr.value, "0%db" % expr.width)
    if isinstance(expr, Ident):
        return expr.name
    if isinstance(expr, Slice):
        if expr.is_index:
            return "%s[%d]" % (expr.name, expr.hi)
        return "%s[%d:%d]" % (expr.name, expr.hi, expr.lo)
    if isinstance(expr, Concat):
        return "{" + ", ".join(format_expr(a) for a in expr.args) + "}"
    op = expr.op
    if op in ASSOC_OPS:
        flat = []
        stack = list(reversed(expr.args))
        while stack:
            a = stack.pop()
            if isinstance(a, Call) and a.op == op:
                stack.extend(reversed(a.args))
            else:
                flat.append(format_expr(a))
        flat.sort()
        return "%s(%s)" % (op, ", ".join(flat))
    return "%s(%s)" % (op, ", ".join(format_expr(a) for a in expr.args))


def _canonical_order(c, names):
    """Dependency order of assigned names; ties broken by LHS name."""
    import heapq
    names = set(names)
    deps = {}
    users = {n: [] for n in names}
    for n in names:
        ds = set(d for d in expr_deps(c.assigns[n], []) if d in names)
        deps[n] = len(ds)
        for d in ds:
            users[d].append(n)
    heap = [n for n in names if deps[n] == 0]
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


def _decl_text(c, name):
    if name in c.vectors:
        msb, lsb = c.ranges[name]
        return "%s[%d:%d]" % (name, msb, lsb)
    return name


def write_canonical(c, inputs, outputs, wires, order, fmt):
    inputs, outputs, wires = sorted(inputs), sorted(outputs), sorted(wires)
    if fmt == "json":
        def ports(lst):
            return [{"name": n, "msb": c.ranges[n][0], "lsb": c.ranges[n][1]}
                    for n in lst]
        obj = {
            "format_version": 1,
            "inputs": ports(inputs),
            "outputs": ports(outputs),
            "wires": ports(wires),
            "assignments": [{"lhs": n, "rhs": format_expr(c.assigns[n])}
                            for n in order],
        }
        return json.dumps(obj, indent=2) + "\n"
    lines = []
    if inputs:
        lines.append("input " + " ".join(_decl_text(c, n) for n in inputs))
    lines.append("output " + " ".join(_decl_text(c, n) for n in outputs))
    if wires:
        lines.append("wire " + " ".join(_decl_text(c, n) for n in wires))
    lines.append("")
    for n in order:
        lines.append("%s = %s" % (n, format_expr(c.assigns[n])))
    return "\n".join(lines) + "\n"


def _split_names(raw, flag):
    names = []
    for s in raw.split(","):
        s = s.strip()
        if s and s not in names:
            names.append(s)
    if not names:
        raise CliUsageError("%s requires at least one output name" % flag)
    return names


def _write_file(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        raise CliUsageError("cannot write output file %s: %s" % (path, e))


def cmd_cone(args, json_mode):
    path, opts = _parse_cmd_args(args, "cone", {"-o": True, "--output": True,
                                                "--outputs": True,
                                                "--out-format": True})
    out_path = opts.get("-o", opts.get("--output"))
    if not out_path:
        raise CliUsageError("cone requires an output file (-o <out_file>)")
    if "--outputs" not in opts:
        raise CliUsageError("cone requires --outputs <name,...>")
    names = _split_names(opts["--outputs"], "--outputs")
    fmt = opts.get("--out-format")
    if fmt is not None:
        if fmt == "bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        if fmt not in ("circ", "json"):
            raise CliUsageError("invalid --out-format %r (expected circ or json)" % fmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext == ".circ":
            fmt = "circ"
        elif ext == ".json":
            fmt = "json"
        elif ext == ".bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of '%s' "
                "(use --out-format circ|json)" % (ext, out_path))
    _fmt, c = load_circuit(path)
    outs = set(c.outputs)
    for nm in names:
        if nm not in outs:
            raise UndefinedNameError("unknown output: %s" % nm)
    keep = _cone(c, names)
    input_set = set(c.inputs)
    inputs = [n for n in keep if n in input_set]
    assigned = [n for n in keep if n in c.assigns]
    wires = [n for n in assigned if n not in names]
    order = _canonical_order(c, assigned)
    _write_file(out_path, write_canonical(c, inputs, names, wires, order, fmt))
    if json_mode:
        emit_json({"ok": True, "command": "cone", "out_path": out_path})
    else:
        print("wrote %s" % out_path)
    return EXIT_OK


def _parse_nonneg(opts, flag, default):
    if flag not in opts:
        return default
    raw = opts[flag].strip()
    if not raw or not raw.isascii() or not raw.isdigit():
        raise CliUsageError("invalid %s %r (expected a non-negative integer)"
                            % (flag, opts[flag]))
    return int(raw)


def _check_mode(opts):
    mode = opts.get("--mode", "2val")
    if mode == "3val":
        raise UnsupportedFeatureError("--mode 3val is not supported by this command")
    if mode != "2val":
        raise CliUsageError("invalid --mode %r (expected 2val or 3val)" % mode)


def _input_bit_order(c, inputs):
    """List of (name, bit_index_from_lsb) in enumeration order (MSB of row first)."""
    bits = []
    for nm in inputs:
        for i in range(c.width(nm) - 1, -1, -1):
            bits.append((nm, i))
    return bits


def _bs_simulate(c, inputs, patterns, full):
    """patterns: list aligned with _input_bit_order giving bit-ints."""
    env = {nm: [0] * c.width(nm) for nm in inputs}
    for (nm, i), p in zip(_input_bit_order(c, inputs), patterns):
        env[nm][i] = p
    for name in _topo_order(c):
        env[name] = _bs_eval(c.assigns[name], env, full)
    return env


def _exhaustive_patterns(M):
    P = 1 << M
    # first bit in order is the MSB of the row index
    return [_pattern(M - 1 - k, P) for k in range(M)], P


def _bits_to_strings(bitlist, P):
    """For each bit-int return string s with s[k] = bit of pattern k."""
    return [format(b, "0%db" % P)[::-1] for b in bitlist]


def cmd_truth_table(args, json_mode):
    path, opts = _parse_cmd_args(args, "truth-table", {
        "--max-input-bits": True, "--radix": True, "-o": True, "--output": True,
        "--out-format": True, "--mode": True})
    limit = _parse_nonneg(opts, "--max-input-bits", 16)
    radix = opts.get("--radix", "bin")
    if radix not in ("bin", "hex", "dec"):
        raise CliUsageError("invalid --radix %r (expected bin, hex or dec)" % radix)
    _check_mode(opts)
    out_fmt = opts.get("--out-format")
    if out_fmt is not None and out_fmt not in ("csv", "json"):
        raise CliUsageError("invalid --out-format %r (expected csv or json)" % out_fmt)
    out_path = opts.get("-o", opts.get("--output"))
    if out_path == "":
        raise CliUsageError("-o requires a non-empty path")
    _fmt, c = load_circuit(path)
    inputs = sorted(c.inputs)
    outputs = sorted(c.outputs)
    M = sum(c.width(n) for n in inputs)
    if M > limit:
        raise InputLimitExceeded("circuit has %d input bits, exceeds limit %d"
                                 % (M, limit))
    pats, P = _exhaustive_patterns(M)
    full = (1 << P) - 1
    env = _bs_simulate(c, inputs, pats, full)
    out_strs = {o: _bits_to_strings(env[o], P) for o in outputs}

    in_shift = {}
    pos = M
    for nm in inputs:
        pos -= c.width(nm)
        in_shift[nm] = pos

    def fmt_bits(strs, k):
        w = len(strs)
        if w == 1:
            return strs[0][k]
        b = "".join(strs[i][k] for i in range(w - 1, -1, -1))
        if radix == "bin":
            return "0b" + b
        return format_value(int(b, 2), w, radix)

    rows = []
    for k in range(P):
        ins = [format_value((k >> in_shift[nm]) & ((1 << c.width(nm)) - 1),
                            c.width(nm), radix) for nm in inputs]
        outs = [fmt_bits(out_strs[o], k) for o in outputs]
        rows.append((ins, outs))

    def as_json():
        return {
            "ok": True,
            "command": "truth-table",
            "radix": radix,
            "inputs": _ports(c, inputs),
            "outputs": _ports(c, outputs),
            "rows": [{"inputs": dict(zip(inputs, ins)),
                      "outputs": dict(zip(outputs, outs))} for ins, outs in rows],
        }

    def as_csv():
        lines = [",".join(inputs + outputs)]
        for ins, outs in rows:
            lines.append(",".join(ins + outs))
        return "\n".join(lines) + "\n"

    if out_path:
        if out_fmt == "json":
            _write_file(out_path, json.dumps(as_json(), indent=2) + "\n")
        else:
            _write_file(out_path, as_csv())
    if json_mode:
        emit_json(as_json())
    elif not out_path:
        if out_fmt == "json":
            emit_json(as_json())
        else:
            sys.stdout.write(as_csv())
    return EXIT_OK


def _equiv_core(ca, cb, compared, limit, trials):
    import random
    inputs = sorted(ca.inputs)
    M = sum(ca.width(n) for n in inputs)
    if M <= limit:
        method = "exhaustive"
        pats, P = _exhaustive_patterns(M)
    else:
        method = "randomized"
        P = trials
        rng = random.Random(SEED if SEED is not None else 0)
        pats = [rng.getrandbits(P) if P > 0 else 0 for _ in range(M)]
    full = (1 << P) - 1
    first = None
    if P > 0:
        ea = _bs_simulate(ca, inputs, pats, full)
        eb = _bs_simulate(cb, inputs, pats, full)
        diff = 0
        for o in compared:
            for x, y in zip(ea[o], eb[o]):
                diff |= x ^ y
        if diff:
            first = (diff & -diff).bit_length() - 1
    if first is None:
        return {"equivalent": True, "method": method, "comparisons": P}

    k = first

    def val_of(bits):
        v = 0
        for i, b in enumerate(bits):
            v |= ((b >> k) & 1) << i
        return v

    in_env = {nm: [0] * ca.width(nm) for nm in inputs}
    for (nm, i), p in zip(_input_bit_order(ca, inputs), pats):
        in_env[nm][i] = p

    def port(c, n, v):
        return {"name": n, "msb": c.ranges[n][0], "lsb": c.ranges[n][1],
                "value": format_value(v, c.width(n), "bin")}

    cex = {
        "inputs": [port(ca, n, val_of(in_env[n])) for n in inputs],
        "outputs_compared": compared,
        "a_outputs": [port(ca, o, val_of(ea[o])) for o in compared],
        "b_outputs": [port(cb, o, val_of(eb[o])) for o in compared],
    }
    return {"equivalent": False, "method": method, "comparisons": k + 1,
            "counterexample": cex}


def cmd_equiv(args, json_mode):
    import random
    files, opts = _parse_cmd_args(args, "equiv", {
        "--max-input-bits": True, "--trials": True, "--outputs": True,
        "--mode": True}, nfiles=2)
    limit = _parse_nonneg(opts, "--max-input-bits", 16)
    trials = _parse_nonneg(opts, "--trials", 10000)
    _check_mode(opts)
    sel = None
    if "--outputs" in opts:
        sel = _split_names(opts["--outputs"], "--outputs")
    _fa, ca = load_circuit(files[0])
    _fb, cb = load_circuit(files[1])

    def port_desc(c, n):
        return "%s[%d:%d]" % (n, c.ranges[n][0], c.ranges[n][1])

    if (sorted(ca.inputs) != sorted(cb.inputs)
            or any(ca.ranges[n] != cb.ranges[n] for n in ca.inputs)):
        raise PortMismatchError(
            "input ports differ: %s vs %s"
            % (", ".join(port_desc(ca, n) for n in sorted(ca.inputs)) or "(none)",
               ", ".join(port_desc(cb, n) for n in sorted(cb.inputs)) or "(none)"))
    if sel is None:
        if (sorted(ca.outputs) != sorted(cb.outputs)
                or any(ca.ranges[n] != cb.ranges[n] for n in ca.outputs)):
            raise PortMismatchError(
                "output ports differ: %s vs %s"
                % (", ".join(port_desc(ca, n) for n in sorted(ca.outputs)) or "(none)",
                   ", ".join(port_desc(cb, n) for n in sorted(cb.outputs)) or "(none)"))
        compared = sorted(ca.outputs)
    else:
        oa, ob = set(ca.outputs), set(cb.outputs)
        for n in sel:
            if n not in oa and n not in ob:
                raise UndefinedNameError("unknown output: %s" % n)
            if n not in oa or n not in ob:
                raise PortMismatchError("output '%s' is missing in %s"
                                        % (n, files[0] if n not in oa else files[1]))
            if ca.ranges[n] != cb.ranges[n]:
                raise PortMismatchError("output '%s' has different ranges: %s vs %s"
                                        % (n, port_desc(ca, n), port_desc(cb, n)))
        compared = sorted(sel)

    r = _equiv_core(ca, cb, compared, limit, trials)
    if r["equivalent"]:
        res = {"ok": True, "command": "equiv", "equivalent": True,
               "method": r["method"], "comparisons": r["comparisons"]}
        if json_mode:
            emit_json(res)
        else:
            print("equivalent (%s, %d comparisons)" % (r["method"], r["comparisons"]))
        return EXIT_OK
    cex = r["counterexample"]
    method = r["method"]
    k = r["comparisons"] - 1
    res = {"ok": True, "command": "equiv", "equivalent": False, "method": method,
           "comparisons": k + 1, "counterexample": cex}
    if json_mode:
        emit_json(res)
    else:
        print("not equivalent (%s, %d comparisons)" % (method, k + 1))
        print("counterexample:")
        for p in cex["inputs"]:
            print("  %s=%s" % (p["name"], p["value"]))
        for pa, pb in zip(cex["a_outputs"], cex["b_outputs"]):
            print("  %s: a=%s b=%s" % (pa["name"], pa["value"], pb["value"]))
    return EXIT_NOT_EQUIV


# --------------------------------------------------------------------------
# opt: circuit optimizer
# --------------------------------------------------------------------------
# Expression IR (hashable tuples):
#   ('C', width, value)       literal
#   ('I', name)               full signal reference
#   ('S', name, hi, lo)       partial signal slice
#   ('CAT', a1, a2, ...)      concatenation (a1 is most significant)
#   (OP, a1, a2, ...)         operator call

OPT_PASSES = ("normalize", "constfold", "algebra", "cse", "dce", "fanin")
OPT_PIPELINES = {
    "default": ["normalize", "constfold", "algebra", "cse", "dce"],
    "clean": ["normalize", "constfold", "dce"],
    "area": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
    "depth": ["normalize", "constfold", "algebra", "cse", "dce", "fanin"],
}
_LEAVES = ("C", "I", "S")
_REDUCE_BASE = {"REDUCE_AND": "AND", "REDUCE_OR": "OR", "REDUCE_XOR": "XOR"}
_NEG_BASE = {"NAND": "AND", "NOR": "OR", "XNOR": "XOR"}
_FMT_CACHE = {}


def _tfmt(e):
    r = _FMT_CACHE.get(e)
    if r is not None:
        return r
    t = e[0]
    if t == "C":
        r = str(e[2]) if e[1] == 1 else "0b" + format(e[2], "0%db" % e[1])
    elif t == "I":
        r = e[1]
    elif t == "S":
        r = "%s[%d]" % (e[1], e[2]) if e[2] == e[3] else "%s[%d:%d]" % e[1:]
    elif t == "CAT":
        r = "{" + ", ".join(_tfmt(a) for a in e[1:]) + "}"
    else:
        r = "%s(%s)" % (t, ", ".join(_tfmt(a) for a in e[1:]))
    _FMT_CACHE[e] = r
    return r


def _tdeps(e, out):
    t = e[0]
    if t == "I" or t == "S":
        out.append(e[1])
    elif t != "C":
        for a in e[1:]:
            _tdeps(a, out)
    return out


def _const_eval(op, args, w):
    mask = (1 << w) - 1
    vals = [a[2] for a in args]
    if op in ("MUX", "ITE"):
        return vals[1] if vals[0] else vals[2]
    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return mask ^ vals[0]
    if op in ("REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
        aw = args[0][1]
        v = vals[0]
        if op == "REDUCE_AND":
            return 1 if v == (1 << aw) - 1 else 0
        if op == "REDUCE_OR":
            return 1 if v else 0
        return bin(v).count("1") & 1
    if op == "EQ":
        return 1 if vals[0] == vals[1] else 0
    base = _NEG_BASE.get(op, op)
    if base == "AND":
        r = mask
        for v in vals:
            r &= v
    elif base == "OR":
        r = 0
        for v in vals:
            r |= v
    else:
        r = 0
        for v in vals:
            r ^= v
    return mask ^ r if op in _NEG_BASE else r


class OptCircuit:
    def __init__(self, c):
        self.inputs = list(c.inputs)
        self.outputs = list(c.outputs)
        self.out_set = set(c.outputs)
        self.in_set = set(c.inputs)
        self.ranges = dict(c.ranges)
        self.vectors = set(c.vectors)
        self.order = list(c.assign_order)
        self.assigns = {n: self.conv(c.assigns[n]) for n in self.order}
        self.counter = 0
        self.fanin_limit = None

    # ---- helpers -------------------------------------------------------
    def conv(self, e):
        if isinstance(e, Const):
            return ("C", e.width, e.value)
        if isinstance(e, Ident):
            return ("I", e.name)
        if isinstance(e, Slice):
            return self.mk_slice(e.name, e.hi, e.lo)
        if isinstance(e, Concat):
            return ("CAT",) + tuple(self.conv(a) for a in e.args)
        return (e.op,) + tuple(self.conv(a) for a in e.args)

    def mk_slice(self, name, hi, lo):
        if (hi, lo) == tuple(self.ranges[name]):
            return ("I", name)
        return ("S", name, hi, lo)

    def width(self, e):
        while True:
            t = e[0]
            if t == "C":
                return e[1]
            if t == "I":
                msb, lsb = self.ranges[e[1]]
                return msb - lsb + 1
            if t == "S":
                return e[2] - e[3] + 1
            if t == "CAT":
                return sum(self.width(a) for a in e[1:])
            if t in ("EQ", "REDUCE_AND", "REDUCE_OR", "REDUCE_XOR"):
                return 1
            e = e[2] if t in ("MUX", "ITE") else e[1]

    def fresh(self, w):
        while True:
            nm = "_n%d" % self.counter
            self.counter += 1
            if nm not in self.ranges:
                break
        self.ranges[nm] = (w - 1, 0)
        if w > 1:
            self.vectors.add(nm)
        return nm

    def span(self, e):
        if e[0] == "I":
            return (e[1],) + tuple(self.ranges[e[1]])
        if e[0] == "S":
            return e[1:]
        return None

    def snapshot(self):
        return (tuple(self.order), tuple(self.assigns[n] for n in self.order))

    # ---- local rewriting ----------------------------------------------
    def node(self, op, args, R):
        N, F, A = "N" in R, "F" in R, "A" in R
        if op == "CAT":
            flat = []
            for a in args:
                if a[0] == "CAT" and N:
                    flat.extend(a[1:])
                else:
                    flat.append(a)
            merged = []
            for a in flat:
                if merged and N:
                    p = merged[-1]
                    sp, sa = self.span(p), self.span(a)
                    if sp and sa and sp[0] == sa[0] and sp[2] == sa[1] + 1:
                        merged[-1] = self.mk_slice(sp[0], sp[1], sa[2])
                        continue
                    if F and p[0] == "C" and a[0] == "C":
                        merged[-1] = ("C", p[1] + a[1], (p[2] << a[1]) | a[2])
                        continue
                merged.append(a)
            if len(merged) == 1:
                return merged[0]
            return ("CAT",) + tuple(merged)
        if N and op == "ITE":
            op = "MUX"
        if N and op in _NEG_BASE:
            return self.node("NOT", [self.node(_NEG_BASE[op], args, R)], R)
        if N and op == "BUF":
            return args[0]
        if (F or A) and op != "MUX" and all(a[0] == "C" for a in args):
            if op in ("EQ",) or op in _REDUCE_BASE:
                w = 1
            else:
                w = args[0][1]
            return ("C", w, _const_eval(op, args, w))
        if op == "EQ":
            a, b = args
            if A and a == b:
                return ("C", 1, 1)
            if N and self.width(a) == 1:
                return self.node("NOT", [self.node("XOR", [a, b], R)], R)
            if (N and a[0] == "CAT" and b[0] == "CAT" and len(a) == len(b)
                    and all(self.width(x) == self.width(y)
                            for x, y in zip(a[1:], b[1:]))):
                return self.node("AND", [self.node("EQ", [x, y], R)
                                         for x, y in zip(a[1:], b[1:])], R)
            return ("EQ", a, b)
        if op in _REDUCE_BASE:
            a = args[0]
            if N and self.width(a) == 1:
                return a
            if N and a[0] == "CAT":
                return self.node(_REDUCE_BASE[op],
                                 [self.node(op, [p], R) for p in a[1:]], R)
            return (op, a)
        if op == "NOT":
            a = args[0]
            if (F or A) and a[0] == "C":
                return ("C", a[1], ((1 << a[1]) - 1) ^ a[2])
            if A:
                x = self._neg_of(a)
                if x is not None:
                    return x
            return ("NOT", a)
        if op in ("MUX", "ITE"):
            s, a, b = args
            if (F or A) and s[0] == "C":
                return a if s[2] else b
            if (F or A) and a == b:
                return a
            if A:
                if s[0] == "NOT":
                    s, a, b = s[1], b, a
                if self.width(a) == 1:
                    one, zero = ("C", 1, 1), ("C", 1, 0)
                    ns = ("NOT", s)
                    if a == one and b == zero:
                        return s
                    if a == zero and b == one:
                        return self.node("NOT", [s], R)
                    # MUX(s, a, b) == OR(AND(s, a), AND(NOT(s), b))
                    if a == zero or a == ns:
                        return self.node("AND", [self.node("NOT", [s], R), b], R)
                    if a == one or a == s:
                        return self.node("OR", [s, b], R)
                    if b == zero or b == s:
                        return self.node("AND", [s, a], R)
                    if b == one or b == ns:
                        return self.node("OR", [self.node("NOT", [s], R), a], R)
            return (op, s, a, b)
        if op in ASSOC_OPS:
            w = self.width(args[0])
            mask = (1 << w) - 1
            lst = []
            parity = 0
            stack = list(reversed(args))
            while stack:
                a = stack.pop()
                if a[0] == op:
                    stack.extend(reversed(a[1:]))
                    continue
                if op == "XOR" and A and a[0] == "NOT":
                    parity ^= 1
                    stack.append(a[1])
                    continue
                lst.append(a)
            if F or A:
                consts = [a for a in lst if a[0] == "C"]
                if consts:
                    lst = [a for a in lst if a[0] != "C"]
                    if op == "AND":
                        cv = mask
                        for k in consts:
                            cv &= k[2]
                        if cv == 0:
                            return ("C", w, 0)
                        if cv != mask:
                            lst.append(("C", w, cv))
                    elif op == "OR":
                        cv = 0
                        for k in consts:
                            cv |= k[2]
                        if cv == mask:
                            return ("C", w, mask)
                        if cv:
                            lst.append(("C", w, cv))
                    else:
                        cv = 0
                        for k in consts:
                            cv ^= k[2]
                        if cv == mask:
                            parity ^= 1
                        elif cv:
                            lst.append(("C", w, cv))
                if op == "XOR":
                    cnt = {}
                    for a in lst:
                        cnt[a] = cnt.get(a, 0) + 1
                    lst = [a for a in cnt if cnt[a] & 1]
                else:
                    lst = list(dict.fromkeys(lst))
            if A and op in ("AND", "OR") and len(lst) > 1:
                present = set(lst)
                for a in lst:
                    x = self._neg_of(a)
                    if x is not None and x in present:
                        return ("C", w, 0 if op == "AND" else mask)
                dual = "OR" if op == "AND" else "AND"
                sets = [self._dual_set(a, dual) for a in lst]
                dropped = set()
                for i, a in enumerate(lst):
                    if len(sets[i]) <= 1:
                        continue
                    for j, sj in enumerate(sets):
                        if j == i or j in dropped:
                            continue
                        if lst[j] in sets[i] or (len(sj) > 1 and sj < sets[i]):
                            dropped.add(i)
                            break
                lst = [a for i, a in enumerate(lst) if i not in dropped]
            if not lst:
                res = ("C", w, mask if op == "AND" else 0)
            elif len(lst) == 1:
                res = lst[0]
            else:
                lst.sort(key=_tfmt)
                res = (op,) + tuple(lst)
            if parity:
                res = self.node("NOT", [res], R)
            return res
        return (op,) + tuple(args)

    def _dual_set(self, a, dual):
        if a[0] == dual:
            return frozenset(a[1:])
        if a[0] == "I":
            d = self.assigns.get(a[1])
            if d is not None and d[0] == dual:
                return frozenset(d[1:])
        return frozenset([a])

    def _neg_of(self, a):
        if a[0] == "NOT":
            return a[1]
        if a[0] == "I":
            d = self.assigns.get(a[1])
            if d is not None and d[0] == "NOT":
                return d[1]
        return None

    def simp(self, e, R, memo):
        if e[0] in _LEAVES:
            return e
        r = memo.get(e)
        if r is None:
            r = self.node(e[0], [self.simp(a, R, memo) for a in e[1:]], R)
            memo[e] = r
        return r

    def simp_fix(self, e, R, memo):
        for _ in range(20):
            e2 = self.simp(e, R, memo)
            if e2 == e:
                break
            e = e2
        return e

    def rewrite_all(self, R):
        memo = {}
        changed = False
        for n in self.order:
            e = self.assigns[n]
            e2 = self.simp_fix(e, R, memo)
            if e2 != e:
                self.assigns[n] = e2
                changed = True
        return changed

    # ---- substitution --------------------------------------------------
    def slice_of(self, rep, name, hi, lo):
        lsb = self.ranges[name][1]
        oh, ol = hi - lsb, lo - lsb
        t = rep[0]
        if t == "C":
            return ("C", hi - lo + 1, (rep[2] >> ol) & ((1 << (hi - lo + 1)) - 1))
        if t == "I":
            xl = self.ranges[rep[1]][1]
            return self.mk_slice(rep[1], xl + oh, xl + ol)
        if t == "S":
            return self.mk_slice(rep[1], rep[3] + oh, rep[3] + ol)
        raise CircError("internal error: cannot slice substituted expression")

    def subst(self, e, m, memo):
        t = e[0]
        if t == "C":
            return e
        if t == "I":
            return m.get(e[1], e)
        if t == "S":
            if e[1] in m:
                return self.slice_of(m[e[1]], e[1], e[2], e[3])
            return e
        r = memo.get(e)
        if r is None:
            r = (t,) + tuple(self.subst(a, m, memo) for a in e[1:])
            memo[e] = r
        return r

    def apply_subst(self, m, R):
        memo, smemo = {}, {}
        changed = False
        for n in self.order:
            e = self.assigns[n]
            e2 = self.subst(e, m, memo)
            if e2 != e:
                e2 = self.simp_fix(e2, R, smemo)
                if e2 != e:
                    self.assigns[n] = e2
                    changed = True
        return changed

    def remove(self, n):
        del self.assigns[n]
        self.order.remove(n)

    # ---- ordering ------------------------------------------------------
    def topo(self):
        import heapq
        idx = {n: i for i, n in enumerate(self.order)}
        users = {n: [] for n in self.order}
        indeg = {}
        for n in self.order:
            ds = set(d for d in _tdeps(self.assigns[n], []) if d in idx)
            indeg[n] = len(ds)
            for d in ds:
                users[d].append(n)
        heap = [idx[n] for n in self.order if indeg[n] == 0]
        heapq.heapify(heap)
        out = []
        while heap:
            n = self.order[heapq.heappop(heap)]
            out.append(n)
            for u in users[n]:
                indeg[u] -= 1
                if indeg[u] == 0:
                    heapq.heappush(heap, idx[u])
        if len(out) != len(self.order):
            raise CircError("internal error: optimizer produced a cycle")
        self.order = out

    # ---- passes --------------------------------------------------------
    def p_normalize(self):
        return self.rewrite_all("N")

    def p_constfold(self, R="F"):
        changed = self.rewrite_all(R)
        m = {n: self.assigns[n] for n in self.order if self.assigns[n][0] == "C"}
        if m and self.apply_subst(m, R):
            changed = True
        return changed

    def p_algebra(self, R="A"):
        return self.rewrite_all(R)

    def p_cse(self, R="N"):
        changed = False
        for _ in range(100):
            if not self._cse_round(R):
                break
            self.topo()
            changed = True
        return changed

    def _cse_round(self, R):
        ch = False
        # 1. propagate aliases (signal = leaf)
        m = {}
        for n in self.order:
            e = self.assigns[n]
            if e[0] in ("I", "S"):
                m[n] = self.subst(e, m, {})
        if m and self.apply_subst(m, R):
            ch = True
        # 2. an output that merely aliases a wire takes over its expression
        for o in self.outputs:
            e = self.assigns.get(o)
            if e is None or e[0] != "I":
                continue
            w = e[1]
            if w in self.in_set or w in self.out_set or w not in self.assigns:
                continue
            self.assigns[o] = self.assigns[w]
            self.order.remove(o)
            self.order[self.order.index(w)] = o
            del self.assigns[w]
            self.apply_subst({w: ("I", o)}, R)
            ch = True
        # 3. structural hashing of whole right-hand sides
        seen = {}
        m = {}
        memo, smemo = {}, {}
        for n in list(self.order):
            e = self.assigns[n]
            if m:
                e2 = self.subst(e, m, memo)
                if e2 != e:
                    e = self.simp_fix(e2, R, smemo)
                    self.assigns[n] = e
                    ch = True
            if e[0] in _LEAVES:
                continue
            t = seen.get(e)
            if t is None:
                seen[e] = n
                continue
            ch = True
            if n in self.out_set:
                self.assigns[n] = ("I", t)
            else:
                m[n] = ("I", t)
                del self.assigns[n]
        if len(self.order) != len(self.assigns):
            self.order = [n for n in self.order if n in self.assigns]
        # 4. nested sub-expressions equal to an existing assignment
        defs = {}
        for n in self.order:
            e = self.assigns[n]
            if e[0] not in _LEAVES and e not in defs:
                defs[e] = n
        smemo = {}
        for n in self.order:
            e = self.assigns[n]
            e2 = self._repl_nested(e, defs)
            if e2 != e:
                self.assigns[n] = self.simp_fix(e2, R, smemo)
                ch = True
        return ch

    def _repl_nested(self, e, defs):
        if e[0] in _LEAVES:
            return e
        out = []
        for a in e[1:]:
            if a[0] not in _LEAVES and a in defs:
                out.append(("I", defs[a]))
            else:
                out.append(self._repl_nested(a, defs))
        return (e[0],) + tuple(out)

    def p_dce(self):
        live = set()
        stack = list(self.outputs)
        while stack:
            s = stack.pop()
            if s in live:
                continue
            live.add(s)
            if s in self.assigns:
                stack.extend(_tdeps(self.assigns[s], []))
        dead = [n for n in self.order if n not in live]
        for n in dead:
            del self.assigns[n]
        if dead:
            self.order = [n for n in self.order if n in live]
        return bool(dead)

    def p_fanin(self):
        k = self.fanin_limit
        if k is None:
            return False
        changed = False
        new_order = []
        for n in self.order:
            pre = []
            e = self.assigns[n]
            e2 = self._split(e, k, pre)
            if e2 != e:
                changed = True
                self.assigns[n] = e2
            new_order.extend(pre)
            new_order.append(n)
        self.order = new_order
        return changed

    def _split(self, e, k, pre):
        if e[0] in _LEAVES:
            return e
        args = [self._split(a, k, pre) for a in e[1:]]
        if e[0] in ASSOC_OPS and len(args) > k:
            args = sorted(self._tree(e[0], args, k, pre), key=_tfmt)
        return (e[0],) + tuple(args)

    def _tree(self, op, args, k, pre):
        n = len(args)
        if n <= k:
            return args
        base, extra = divmod(n, k)
        out = []
        pos = 0
        for i in range(k):
            sz = base + (1 if i < extra else 0)
            chunk = args[pos:pos + sz]
            pos += sz
            if len(chunk) == 1:
                out.append(chunk[0])
                continue
            sub = sorted(self._tree(op, chunk, k, pre), key=_tfmt)
            wn = self.fresh(self.width(chunk[0]))
            self.assigns[wn] = (op,) + tuple(sub)
            pre.append(wn)
            out.append(("I", wn))
        return out

    def run_pass(self, name):
        ch = getattr(self, "p_" + name)()
        self.topo()
        return ch

    def finalize(self):
        for _ in range(50):
            ch = self.p_constfold("NFA")
            ch = self.p_algebra("NFA") or ch
            ch = self.p_cse("NFA") or ch
            ch = self.p_dce() or ch
            ch = self.p_fanin() or ch
            self.topo()
            if not ch:
                break

    # ---- BENCH lowering ------------------------------------------------
    def check_scalar(self):
        for n in self.inputs + self.order:
            msb, lsb = self.ranges[n]
            if msb != lsb:
                raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")

    def lower_bench(self):
        self.check_scalar()
        new_order = []
        for n in self.order:
            pre = []
            self.assigns[n] = self._lower_top(self.assigns[n], pre)
            new_order.extend(pre)
            new_order.append(n)
        self.order = new_order
        self.p_fanin()
        self.topo()
        self.p_cse("")
        self.p_dce()
        # constants: BENCH has no literals
        srcs = {}
        inv = None
        for n in list(self.order):
            e = self.assigns[n]
            if e[0] != "C":
                continue
            if not self.inputs:
                raise UnsupportedFeatureError(
                    "BENCH format cannot express constant signals without inputs")
            i0 = ("I", sorted(self.inputs)[0])
            if e[2] in srcs:
                self.assigns[n] = ("I", srcs[e[2]])
                continue
            if inv is None:
                inv = self.fresh(1)
                self.assigns[inv] = ("NOT", i0)
                self.order.insert(0, inv)
            srcs[e[2]] = n
            self.assigns[n] = ("OR" if e[2] else "AND",) + tuple(
                sorted([i0, ("I", inv)], key=_tfmt))
        if inv is not None:
            self.topo()
            self.p_cse("")
            self.p_dce()
        # identical BUF gates: chain duplicate aliases through the first one
        first = {}
        for n in self.order:
            e = self.assigns[n]
            if e[0] == "I":
                if e in first:
                    self.assigns[n] = ("I", first[e])
                first[e] = n
        self.topo()

    def _lower_top(self, e, pre):
        t = e[0]
        if t in ("C", "I"):
            return e
        if t == "MUX":
            s, a, b = e[1:]
            e = ("OR", self.node("AND", [s, a], "NFA"),
                 self.node("AND", [self.node("NOT", [s], "NFA"), b], "NFA"))
            e = self.node("OR", list(e[1:]), "NFA")
            return self._lower_top(e, pre)
        if t not in ("NOT", "BUF", "AND", "OR", "XOR"):
            raise UnsupportedFeatureError(
                "BENCH format cannot express operator %s" % t)
        return (t,) + tuple(self._lower_arg(a, pre) for a in e[1:])

    def _lower_arg(self, a, pre):
        if a[0] == "I":
            return a
        if a[0] == "S":
            raise UnsupportedFeatureError("BENCH format requires scalar-only circuits")
        g = self._lower_top(a, pre)
        wn = self.fresh(1)
        self.assigns[wn] = g
        pre.append(wn)
        return ("I", wn)

    # ---- renaming / output ---------------------------------------------
    def rename_compact(self):
        taken = self.in_set | self.out_set
        mp = {}
        k = 0
        for n in self.order:
            if n in self.out_set:
                continue
            while "n%d" % k in taken:
                k += 1
            mp[n] = "n%d" % k
            k += 1

        def ren(e):
            t = e[0]
            if t == "C":
                return e
            if t == "I":
                return ("I", mp.get(e[1], e[1]))
            if t == "S":
                return ("S", mp.get(e[1], e[1])) + e[2:]
            return (t,) + tuple(ren(a) for a in e[1:])

        ranges = {n: self.ranges[n] for n in self.inputs + self.outputs}
        vectors = set(n for n in self.inputs + self.outputs if n in self.vectors)
        for old, new in mp.items():
            ranges[new] = self.ranges[old]
            if old in self.vectors:
                vectors.add(new)
        self.assigns = {mp.get(n, n): ren(self.assigns[n]) for n in self.order}
        self.order = [mp.get(n, n) for n in self.order]
        self.ranges, self.vectors = ranges, vectors

    def decl(self, n):
        if n in self.vectors:
            return "%s[%d:%d]" % ((n,) + tuple(self.ranges[n]))
        return n

    def to_text(self, fmt):
        inputs = sorted(self.inputs)
        outputs = sorted(self.outputs)
        wires = sorted(n for n in self.order if n not in self.out_set)
        if fmt == "bench":
            lines = ["INPUT(%s)" % n for n in inputs]
            lines += ["OUTPUT(%s)" % n for n in outputs]
            for n in self.order:
                e = self.assigns[n]
                if e[0] == "I":
                    e = ("BUF", e)
                lines.append("%s = %s(%s)" % (n, e[0], ",".join(a[1] for a in e[1:])))
            return "\n".join(lines) + "\n"
        if fmt == "json":
            def ports(lst):
                return [{"name": n, "msb": self.ranges[n][0], "lsb": self.ranges[n][1]}
                        for n in lst]
            obj = {
                "format_version": 1,
                "inputs": ports(inputs),
                "outputs": ports(outputs),
                "wires": ports(wires),
                "assignments": [{"lhs": n, "rhs": _tfmt(self.assigns[n])}
                                for n in self.order],
            }
            return json.dumps(obj, indent=2) + "\n"
        lines = []
        if inputs:
            lines.append("input " + " ".join(self.decl(n) for n in inputs))
        lines.append("output " + " ".join(self.decl(n) for n in outputs))
        if wires:
            lines.append("wire " + " ".join(self.decl(n) for n in wires))
        lines.append("")
        for n in self.order:
            lines.append("%s = %s" % (n, _tfmt(self.assigns[n])))
        return "\n".join(lines) + "\n"


def cmd_opt(args, json_mode):
    path, opts = _parse_cmd_args(args, "opt", {
        "-o": True, "--output": True, "--out-format": True, "--pipeline": True,
        "--passes": True, "--max-iters": True, "--fanin-limit": True,
        "--rename": True, "--verify": False, "--max-input-bits": True,
        "--trials": True, "--report": True})
    out_path = opts.get("-o", opts.get("--output"))
    if not out_path:
        raise CliUsageError("opt requires an output file (-o <out_file>)")
    fmt = opts.get("--out-format")
    if fmt is not None:
        if fmt not in ("circ", "json", "bench"):
            raise UnknownOutputFormatError(
                "invalid --out-format %r (expected circ, json or bench)" % fmt)
    else:
        ext = os.path.splitext(out_path)[1].lower()
        if ext not in FORMAT_BY_EXT:
            raise UnknownOutputFormatError(
                "cannot determine output format from extension %r of '%s' "
                "(use --out-format circ|json|bench)" % (ext, out_path))
        fmt = FORMAT_BY_EXT[ext]
    if "--passes" in opts:
        passes = [p.strip() for p in opts["--passes"].split(",") if p.strip()]
        if not passes:
            raise CliUsageError("--passes requires at least one pass name")
        for p in passes:
            if p not in OPT_PASSES:
                raise CliUsageError("unknown pass %r (expected one of %s)"
                                    % (p, ", ".join(OPT_PASSES)))
    else:
        pipeline = opts.get("--pipeline", "default")
        if pipeline not in OPT_PIPELINES:
            raise CliUsageError("invalid --pipeline %r (expected default, clean, "
                                "area or depth)" % pipeline)
        passes = OPT_PIPELINES[pipeline]
    max_iters = _parse_nonneg(opts, "--max-iters", 6)
    fl = opts.get("--fanin-limit", "none")
    if fl not in ("none", "2", "3", "4"):
        raise CliUsageError("invalid --fanin-limit %r (expected none, 2, 3 or 4)" % fl)
    fanin_limit = None if fl == "none" else int(fl)
    rename = opts.get("--rename", "keep")
    if rename not in ("keep", "compact"):
        raise CliUsageError("invalid --rename %r (expected keep or compact)" % rename)
    verify = bool(opts.get("--verify"))
    limit = trials = None
    if verify:
        if "--max-input-bits" not in opts:
            raise CliUsageError("--verify requires --max-input-bits <N>")
        limit = _parse_nonneg(opts, "--max-input-bits", 16)
        trials = _parse_nonneg(opts, "--trials", 10000)
    report_path = opts.get("--report")

    _fmt, c = load_circuit(path)
    oc = OptCircuit(c)
    oc.fanin_limit = fanin_limit
    oc.topo()
    log = []
    for _ in range(max_iters):
        any_ch = False
        for p in passes:
            ch = oc.run_pass(p)
            log.append({"name": p, "changed": ch})
            any_ch = any_ch or ch
        if not any_ch:
            break
    oc.finalize()
    if fmt == "bench":
        oc.lower_bench()
    if rename == "compact":
        oc.rename_compact()
    oc.rewrite_all("")  # re-sort associative arguments after renaming/lowering
    _write_file(out_path, oc.to_text(fmt))

    try:
        out_c = LOADERS[fmt](out_path)
    except CircError as e:
        raise CircError("internal error: optimized circuit failed validation: %s"
                        % e.message)
    if report_path is not None:
        rep = {"input_stats": _circuit_stats(c), "output_stats": _circuit_stats(out_c),
               "passes": log}
        _write_file(report_path, json.dumps(rep, indent=2) + "\n")
    if verify:
        r = _equiv_core(c, out_c, sorted(c.outputs), limit, trials)
        if not r["equivalent"]:
            cex = r["counterexample"]
            if json_mode:
                emit_json({"ok": True, "command": "opt", "equivalent": False,
                           "counterexample": cex})
            else:
                print("verification failed: not equivalent")
                print("counterexample:")
                for p in cex["inputs"]:
                    print("  %s=%s" % (p["name"], p["value"]))
                for pa, pb in zip(cex["a_outputs"], cex["b_outputs"]):
                    print("  %s: a=%s b=%s" % (pa["name"], pa["value"], pb["value"]))
            return EXIT_NOT_EQUIV
    res = {"ok": True, "command": "opt", "out_path": out_path}
    if report_path is not None:
        res["report_path"] = report_path
    if json_mode:
        emit_json(res)
    else:
        print("wrote %s" % out_path)
        if report_path is not None:
            print("wrote %s" % report_path)
    return EXIT_OK


COMMANDS = {"check": cmd_check, "eval": cmd_eval, "stats": cmd_stats,
            "lint": cmd_lint, "dot": cmd_dot, "cone": cmd_cone,
            "truth-table": cmd_truth_table, "equiv": cmd_equiv,
            "opt": cmd_opt}


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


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
        sys.stderr.write("%s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def main(argv):
    json_mode = "--json" in argv
    if "--help" in argv or "-h" in argv:
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK
    command = "__cli__"
    try:
        global INPUT_FORMAT, SEED
        rest = []
        version = False
        fmt_err = None
        it = iter(argv)
        for a in it:
            if a == "--json":
                continue
            if a == "--seed" or a.startswith("--seed="):
                if a == "--seed":
                    val = next(it, None)
                    if val is None:
                        fmt_err = "--seed requires a value (non-negative integer)"
                        continue
                else:
                    val = a[len("--seed="):]
                v = val.strip()
                if not v or not v.isascii() or not v.isdigit():
                    fmt_err = ("invalid --seed %r (expected a non-negative integer)"
                               % val)
                    continue
                SEED = int(v)
                continue
            if a == "--format" or a.startswith("--format="):
                if a == "--format":
                    val = next(it, None)
                    if val is None:
                        fmt_err = "--format requires a value (auto, circ, json or bench)"
                        continue
                else:
                    val = a[len("--format="):]
                if val not in ("auto", "circ", "json", "bench"):
                    fmt_err = ("invalid --format %r (expected auto, circ, json or bench)"
                               % val)
                    continue
                INPUT_FORMAT = val
                continue
            if a == "--version":
                version = True
                continue
            rest.append(a)
        if version:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                print(VERSION)
            return EXIT_OK
        if not rest:
            raise CliUsageError("no command given (try --help)")
        cmd = rest[0]
        if cmd.startswith("-"):
            raise CliUsageError("unknown option: %s" % cmd)
        if cmd not in COMMANDS:
            raise CliUsageError("unknown command: %s" % cmd)
        command = cmd
        if fmt_err:
            raise CliUsageError(fmt_err)
        return COMMANDS[cmd](rest[1:], json_mode)
    except CircError as e:
        return report_error(e, command, json_mode)
    except RecursionError:
        e = CircError("expression nesting too deep")
        return report_error(e, command, json_mode)
    except Exception as ex:  # pragma: no cover
        e = CircError("internal error: %s: %s" % (type(ex).__name__, ex))
        e.type_name = "InternalError"
        return report_error(e, command, json_mode)


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    sys.exit(main(sys.argv[1:]))
