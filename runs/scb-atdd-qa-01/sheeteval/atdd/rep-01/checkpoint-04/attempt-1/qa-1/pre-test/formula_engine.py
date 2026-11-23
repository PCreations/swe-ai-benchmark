"""Small spreadsheet formula parser/evaluator used by sheeteval."""
import math
import re
from decimal import ROUND_HALF_UP, Decimal


class FormulaError(Exception):
    """Generic evaluation failure (malformed formula, bad argument, ...)."""


class ParseError(FormulaError):
    pass


class UnsupportedFunction(FormulaError):
    def __init__(self, name):
        FormulaError.__init__(self, "unsupported function %s" % name)
        self.name = name


class CircularReference(FormulaError):
    pass


SUPPORTED = (
    "SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
    "ABS", "ROUND", "INT", "MOD", "IF",
)


# ------------------------------------------------------------------ tokenizer

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<func>[A-Za-z_][A-Za-z0-9_.]*)(?=\s*\()
  | (?P<ref>\$?[A-Za-z]{1,3}\$?[0-9]+)(?![A-Za-z0-9_])
  | (?P<bool>(?i:TRUE|FALSE))(?![A-Za-z0-9_])
  | (?P<op><>|<=|>=|[-+*/^&=<>(),:])
    """,
    re.VERBOSE,
)


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ParseError("unexpected character %r at position %d" % (text[pos], pos))
        kind = m.lastgroup
        value = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "string":
            value = value[1:-1].replace('""', '"')
        tokens.append((kind, value))
    return tokens


def col_to_num(col):
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def num_to_col(n):
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def split_ref(ref):
    m = re.match(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$", ref)
    if not m:
        raise ParseError("bad reference %r" % ref)
    col = col_to_num(m.group(1).upper())
    row = int(m.group(2))
    if row < 1 or row > 1048576 or col > 16384:
        raise ParseError("bad reference %r" % ref)
    return col, row


# ------------------------------------------------------------------ parser
# AST nodes are tuples:
#   ("num", float) ("str", s) ("bool", b) ("ref", "A1") ("range", "A1", "C3")
#   ("neg", node) ("bin", op, left, right) ("call", name_as_written, [args])


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self):
        tok = self.peek()
        if tok[0] is None:
            raise ParseError("unexpected end of formula")
        self.i += 1
        return tok

    def expect_op(self, op):
        tok = self.take()
        if tok != ("op", op):
            raise ParseError("expected %r, got %r" % (op, tok[1]))

    def parse(self):
        if not self.tokens:
            raise ParseError("empty formula")
        node = self.comparison()
        if self.i != len(self.tokens):
            raise ParseError("unexpected token %r" % (self.peek()[1],))
        return node

    def comparison(self):
        # Concatenation is the lowest-precedence operator; comparisons bind tighter.
        return self.concat()

    def concat(self):
        left = self.compare_level()
        while self.peek() == ("op", "&"):
            self.take()
            left = ("bin", "&", left, self.compare_level())
        return left

    def compare_level(self):
        left = self.additive()
        while self.peek()[0] == "op" and self.peek()[1] in ("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            left = ("bin", op, left, self.additive())
        return left

    def additive(self):
        left = self.term()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            left = ("bin", op, left, self.term())
        return left

    def term(self):
        left = self.power()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            left = ("bin", op, left, self.power())
        return left

    def power(self):
        # Right-associative (2^3^2 = 2^(3^2)); binds looser than unary minus.
        left = self.unary()
        if self.peek() == ("op", "^"):
            self.take()
            return ("bin", "^", left, self.power())
        return left

    def unary(self):
        tok = self.peek()
        if tok == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        if tok == ("op", "+"):
            self.take()
            return self.unary()
        return self.primary()

    def primary(self):
        kind, value = self.take()
        if kind == "number":
            return ("num", float(value))
        if kind == "string":
            return ("str", value)
        if kind == "bool":
            return ("bool", value.upper() == "TRUE")
        if kind == "ref":
            split_ref(value)
            if self.peek() == ("op", ":"):
                self.take()
                k2, v2 = self.take()
                if k2 != "ref":
                    raise ParseError("bad range end %r" % (v2,))
                split_ref(v2)
                return ("range", value, v2)
            return ("ref", value)
        if kind == "func":
            self.expect_op("(")
            args = []
            if self.peek() == ("op", ")"):
                self.take()
            else:
                while True:
                    args.append(self.comparison())
                    tok = self.take()
                    if tok == ("op", ")"):
                        break
                    if tok != ("op", ","):
                        raise ParseError("expected ',' or ')' in call to %s" % value)
            return ("call", value, args)
        if (kind, value) == ("op", "("):
            node = self.comparison()
            self.expect_op(")")
            return node
        raise ParseError("unexpected token %r" % (value,))


def parse_formula(text):
    """Parse a formula string (with or without leading '=') into an AST."""
    body = text.strip()
    if body.startswith("="):
        body = body[1:]
    return _Parser(tokenize(body)).parse()


def find_unsupported(node):
    """Return the first unsupported function name (as written), or None."""
    if node[0] == "call":
        if node[1].upper() not in SUPPORTED:
            return node[1]
        for arg in node[2]:
            found = find_unsupported(arg)
            if found:
                return found
    elif node[0] == "neg":
        return find_unsupported(node[1])
    elif node[0] == "bin":
        return find_unsupported(node[2]) or find_unsupported(node[3])
    return None


# ------------------------------------------------------------------ normalization


def normalize_formula(text):
    """Case-insensitive, leading '=' ignored, insignificant whitespace removed."""
    body = str(text).strip()
    if body.startswith("="):
        body = body[1:]
    out = []
    i = 0
    n = len(body)
    word = re.compile(r"[A-Za-z0-9_.$]")
    while i < n:
        ch = body[i]
        if ch == '"':
            j = i + 1
            while j < n:
                if body[j] == '"':
                    if j + 1 < n and body[j + 1] == '"':
                        j += 2
                        continue
                    break
                j += 1
            out.append(body[i:j + 1])
            i = j + 1
            continue
        if ch.isspace():
            j = i
            while j < n and body[j].isspace():
                j += 1
            prev = out[-1][-1] if out and out[-1] else ""
            nxt = body[j] if j < n else ""
            if prev and nxt and word.match(prev) and word.match(nxt):
                out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out).upper()


# ------------------------------------------------------------------ evaluation


class Range:
    def __init__(self, values):
        self.values = values


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_number(v):
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if is_number(v):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            raise FormulaError("value %r is not a number" % v)
    if isinstance(v, Range):
        if len(v.values) == 1:
            return to_number(v.values[0])
        raise FormulaError("range used where a single value is expected")
    raise FormulaError("value %r is not a number" % (v,))


def to_scalar(v):
    if isinstance(v, Range):
        if len(v.values) == 1:
            return v.values[0]
        raise FormulaError("range used where a single value is expected")
    return v


def to_text(v):
    v = to_scalar(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if is_number(v):
        f = float(v)
        if f == int(f):
            return str(int(f))
        return repr(f)
    return str(v)


def compare(op, a, b):
    a = to_scalar(a)
    b = to_scalar(b)
    if a is None:
        a = "" if isinstance(b, str) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else 0.0
    if isinstance(a, bool):
        a = float(a)
    if isinstance(b, bool):
        b = float(b)

    def rank(v):
        return 1 if isinstance(v, str) else 0

    if rank(a) != rank(b):
        key_a, key_b = rank(a), rank(b)
    elif isinstance(a, str):
        key_a, key_b = a.lower(), b.lower()
    else:
        key_a, key_b = float(a), float(b)
    result = {
        "=": key_a == key_b,
        "<>": key_a != key_b,
        "<": key_a < key_b,
        ">": key_a > key_b,
        "<=": key_a <= key_b,
        ">=": key_a >= key_b,
    }[op]
    return 1.0 if result else 0.0


def round_half_up(value, places):
    places = int(places)
    q = Decimal(1).scaleb(-places)
    d = Decimal(repr(float(value))).quantize(q, rounding=ROUND_HALF_UP)
    return float(d)


def _numbers(args):
    nums = []
    for a in args:
        if isinstance(a, Range):
            nums.extend(float(v) for v in a.values if is_number(v))
        elif a is None:
            continue
        else:
            nums.append(to_number(a))
    return nums


_CRIT_RE = re.compile(r"^(<>|<=|>=|=|<|>)(.*)$", re.S)


def _criteria_matcher(crit):
    crit = to_scalar(crit)
    if isinstance(crit, str):
        m = _CRIT_RE.match(crit)
        if m:
            op, operand = m.group(1), m.group(2)
        else:
            op, operand = "=", crit
        try:
            target = float(operand.strip())
        except ValueError:
            target = operand
        if isinstance(target, float):
            def match(v):
                if not is_number(v):
                    return op == "<>"
                return compare(op, float(v), target) == 1.0
        else:
            def match(v):
                if v is None:
                    v = ""
                if not isinstance(v, str):
                    return op == "<>"
                return compare(op, v, target) == 1.0
        return match
    if crit is None:
        return lambda v: v is None
    target = to_number(crit)
    return lambda v: is_number(v) and float(v) == target


class Evaluator:
    """Evaluates formulas on one sheet.

    `get_cell(coord)` returns either ("formula", text) or ("value", value).
    """

    def __init__(self, get_cell):
        self.get_cell = get_cell
        self.stack = []
        self.cache = {}

    def evaluate_cell_formula(self, coord, text):
        """Evaluate formula `text` living in cell `coord`.

        Raises FormulaError subclasses; errors carry `.cell` with the location.
        """
        if coord in self.stack:
            err = CircularReference("circular reference involving %s" % coord)
            err.cell = coord
            raise err
        self.stack.append(coord)
        try:
            try:
                ast = parse_formula(text)
            except FormulaError as exc:
                exc.cell = coord
                raise
            unsupported = find_unsupported(ast)
            if unsupported:
                err = UnsupportedFunction(unsupported)
                err.cell = coord
                raise err
            try:
                result = self.eval(ast)
            except FormulaError as exc:
                if not hasattr(exc, "cell"):
                    exc.cell = coord
                raise
            except (ArithmeticError, ValueError, TypeError) as exc:
                err = FormulaError(str(exc))
                err.cell = coord
                raise err
            return to_scalar(result)
        finally:
            self.stack.pop()

    def cell_value(self, coord):
        if coord in self.cache:
            return self.cache[coord]
        kind, payload = self.get_cell(coord)
        if kind == "formula":
            value = self.evaluate_cell_formula(coord, payload)
        else:
            value = payload
        self.cache[coord] = value
        return value

    @staticmethod
    def _coord(ref):
        col, row = split_ref(ref)
        return "%s%d" % (num_to_col(col), row)

    def eval(self, node):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind in ("str", "bool"):
            return node[1]
        if kind == "ref":
            return self.cell_value(self._coord(node[1]))
        if kind == "range":
            c1, r1 = split_ref(node[1])
            c2, r2 = split_ref(node[2])
            values = []
            for r in range(min(r1, r2), max(r1, r2) + 1):
                for c in range(min(c1, c2), max(c1, c2) + 1):
                    values.append(self.cell_value("%s%d" % (num_to_col(c), r)))
            return Range(values)
        if kind == "neg":
            return -to_number(self.eval(node[1]))
        if kind == "bin":
            return self.binary(node[1], node[2], node[3])
        if kind == "call":
            return self.call(node[1].upper(), node[2])
        raise FormulaError("bad node")

    def binary(self, op, left, right):
        a = self.eval(left)
        b = self.eval(right)
        if op == "&":
            return to_text(a) + to_text(b)
        if op in ("=", "<>", "<", ">", "<=", ">="):
            return compare(op, a, b)
        x = to_number(a)
        y = to_number(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise FormulaError("division by zero")
            return x / y
        if op == "^":
            try:
                result = x ** y
            except (OverflowError, ZeroDivisionError):
                raise FormulaError("invalid exponentiation")
            if isinstance(result, complex):
                raise FormulaError("invalid exponentiation")
            return float(result)
        raise FormulaError("unknown operator %s" % op)

    def call(self, name, arg_nodes):
        def nargs(lo, hi=None):
            n = len(arg_nodes)
            if n < lo or (hi is not None and n > hi):
                raise FormulaError("wrong number of arguments to %s" % name)

        if name == "IF":
            nargs(2, 3)
            cond = to_number(self.eval(arg_nodes[0]))
            if cond != 0:
                return self.eval(arg_nodes[1])
            if len(arg_nodes) == 3:
                return self.eval(arg_nodes[2])
            return 0.0
        args = [self.eval(a) for a in arg_nodes]
        if name in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT"):
            nargs(1)
            if name == "COUNT":
                count = 0
                for a in args:
                    if isinstance(a, Range):
                        count += sum(1 for v in a.values if is_number(v))
                    elif is_number(a):
                        count += 1
                    elif isinstance(a, str):
                        try:
                            float(a)
                            count += 1
                        except ValueError:
                            pass
                return float(count)
            nums = _numbers(args)
            if name == "SUM":
                return float(math.fsum(nums))
            if name == "AVERAGE":
                if not nums:
                    raise FormulaError("AVERAGE of no numbers")
                return math.fsum(nums) / len(nums)
            if not nums:
                return 0.0
            return min(nums) if name == "MIN" else max(nums)
        if name == "COUNTIF":
            nargs(2, 2)
            rng = args[0]
            values = rng.values if isinstance(rng, Range) else [rng]
            match = _criteria_matcher(args[1])
            return float(sum(1 for v in values if match(v)))
        if name == "ABS":
            nargs(1, 1)
            return abs(to_number(args[0]))
        if name == "ROUND":
            nargs(1, 2)
            places = to_number(args[1]) if len(args) > 1 else 0
            return round_half_up(to_number(args[0]), places)
        if name == "INT":
            nargs(1, 1)
            return float(math.floor(to_number(args[0])))
        if name == "MOD":
            nargs(2, 2)
            n = to_number(args[0])
            d = to_number(args[1])
            if d == 0:
                raise FormulaError("MOD by zero")
            return n - d * math.floor(n / d)
        raise UnsupportedFunction(name)
