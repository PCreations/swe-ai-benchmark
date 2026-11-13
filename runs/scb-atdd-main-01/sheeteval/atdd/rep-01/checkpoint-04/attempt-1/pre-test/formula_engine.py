"""Small spreadsheet formula engine used by the `expression` and `computed` rule kinds.

Grammar (lowest to highest precedence, binary operators left-associative):
    comparison  := concat (("=" | "<>" | "<" | ">" | "<=" | ">=") concat)*
    concat      := additive ("&" additive)*
    additive    := term (("+" | "-") term)*
    term        := power (("*" | "/") power)*
    power       := unary ("^" unary)*
    unary       := ("-" | "+") unary | primary
    primary     := NUMBER | STRING | BOOL | REF | REF ":" REF | NAME "(" args ")" | "(" comparison ")"
"""
import math
import re
from decimal import ROUND_HALF_UP, Decimal

SUPPORTED_FUNCTIONS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
                       "ABS", "ROUND", "INT", "MOD", "IF")


class FormulaError(Exception):
    """Base class for formula failures (rule scores 0 with a warning)."""


class FormulaSyntaxError(FormulaError):
    pass


class UnsupportedFunction(FormulaError):
    def __init__(self, name):
        super().__init__(name)
        self.name = name


class CircularReference(FormulaError):
    def __init__(self, coord):
        super().__init__(coord)
        self.coord = coord


class EvaluationError(FormulaError):
    pass


_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<ref>\$?[A-Za-z]{1,3}\$?[0-9]+(?![A-Za-z0-9_(.]))
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><>|<=|>=|[-+*/^&=<>(),:])
""", re.VERBOSE)


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise FormulaSyntaxError("unexpected character %r at position %d" % (text[pos], pos))
        pos = m.end()
        if m.lastgroup != "ws":
            tokens.append((m.lastgroup, m.group()))
    return tokens


def strip_formula(text):
    text = str(text).strip()
    if text.startswith("="):
        text = text[1:]
    return text


def normalize_formula(formula):
    """Normalized text form of a formula: case-insensitive, no leading '=', no
    insignificant whitespace, distinct tokens kept distinct."""
    body = strip_formula(formula)
    try:
        tokens = tokenize(body)
    except FormulaSyntaxError:
        return " ".join(body.upper().split())
    return " ".join(value.upper() for _kind, value in tokens)


def col_letters(index):
    out = ""
    while index:
        index, rem = divmod(index - 1, 26)
        out = chr(65 + rem) + out
    return out


def split_ref(ref):
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?([0-9]+)", ref)
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - 64)
    return col, int(m.group(2))


def ref_name(ref):
    col, row = split_ref(ref)
    return "%s%d" % (col_letters(col), row)


class FormulaParser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else (None, None)

    def take(self):
        tok = self.peek()
        if tok[0] is None:
            raise FormulaSyntaxError("unexpected end of formula")
        self.pos += 1
        return tok

    def expect(self, value):
        kind, val = self.take()
        if not (kind == "op" and val == value):
            raise FormulaSyntaxError("expected %r but found %r" % (value, val))

    def at_op(self, *values):
        kind, val = self.peek()
        return kind == "op" and val in values

    def parse(self):
        if not self.tokens:
            raise FormulaSyntaxError("empty formula")
        node = self.comparison()
        if self.pos != len(self.tokens):
            raise FormulaSyntaxError("unexpected %r" % (self.peek()[1],))
        return node

    def _binary(self, sub, ops):
        node = sub()
        while self.at_op(*ops):
            op = self.take()[1]
            node = ("bin", op, node, sub())
        return node

    def comparison(self):
        return self._binary(self.concat, ("=", "<>", "<", ">", "<=", ">="))

    def concat(self):
        return self._binary(self.additive, ("&",))

    def additive(self):
        return self._binary(self.term, ("+", "-"))

    def term(self):
        return self._binary(self.power, ("*", "/"))

    def power(self):
        return self._binary(self.unary, ("^",))

    def unary(self):
        if self.at_op("-", "+"):
            op = self.take()[1]
            operand = self.unary()
            return ("neg", operand) if op == "-" else ("pos", operand)
        return self.primary()

    def primary(self):
        kind, val = self.take()
        if kind == "number":
            return ("num", float(val) if any(c in val for c in ".eE") else int(val))
        if kind == "string":
            return ("str", val[1:-1].replace('""', '"'))
        if kind == "ref":
            if self.at_op(":"):
                self.take()
                k2, v2 = self.take()
                if k2 != "ref":
                    raise FormulaSyntaxError("invalid range end %r" % (v2,))
                return ("range", val, v2)
            return ("ref", val)
        if kind == "name":
            if self.at_op("("):
                self.take()
                args = []
                if not self.at_op(")"):
                    args.append(self.comparison())
                    while self.at_op(","):
                        self.take()
                        args.append(self.comparison())
                self.expect(")")
                return ("call", val, args)
            if val.upper() in ("TRUE", "FALSE"):
                return ("num", 1 if val.upper() == "TRUE" else 0)
            raise FormulaSyntaxError("unknown name %r" % (val,))
        if kind == "op" and val == "(":
            node = self.comparison()
            self.expect(")")
            return node
        raise FormulaSyntaxError("unexpected %r" % (val,))


def parse_formula(formula):
    return FormulaParser(tokenize(strip_formula(formula))).parse()


def find_unsupported(node):
    """Return the first unsupported function name (original case) in the tree, or None."""
    tag = node[0]
    if tag == "call":
        if node[1].upper() not in SUPPORTED_FUNCTIONS:
            return node[1]
        for arg in node[2]:
            found = find_unsupported(arg)
            if found:
                return found
    elif tag == "bin":
        return find_unsupported(node[2]) or find_unsupported(node[3])
    elif tag in ("neg", "pos"):
        return find_unsupported(node[1])
    return None


class RangeValue:
    def __init__(self, values):
        self.values = values


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_num(value):
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        if not value.strip():
            return 0
        try:
            return float(value.strip())
        except ValueError:
            raise EvaluationError("value %r is not a number" % value)
    if isinstance(value, RangeValue):
        raise EvaluationError("range used where a single value is expected")
    raise EvaluationError("unsupported value %r" % (value,))


def to_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, RangeValue):
        raise EvaluationError("range used where a single value is expected")
    return str(value)


def compare(op, a, b):
    if a is None:
        a = "" if isinstance(b, str) else 0
    if b is None:
        b = "" if isinstance(a, str) else 0
    if isinstance(a, bool):
        a = int(a)
    if isinstance(b, bool):
        b = int(b)
    if isinstance(a, str) and isinstance(b, str):
        a, b = a.lower(), b.lower()
    elif isinstance(a, str) or isinstance(b, str):
        # spreadsheet ordering: numbers sort before text
        a, b = (0 if isinstance(a, str) else -1), (0 if isinstance(b, str) else -1)
    result = {
        "=": a == b, "<>": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b,
    }[op]
    return 1 if result else 0


def _flatten_numbers(args):
    nums = []
    for arg in args:
        if isinstance(arg, RangeValue):
            nums.extend(v for v in arg.values if _is_number(v))
        elif arg is not None:
            nums.append(to_num(arg))
    return nums


_CRITERIA_RE = re.compile(r"^(<>|<=|>=|=|<|>)?(.*)$", re.DOTALL)


def countif_matches(value, criteria):
    if isinstance(criteria, str):
        m = _CRITERIA_RE.match(criteria)
        op, operand = m.group(1), m.group(2)
        try:
            target = float(operand) if operand.strip() else None
        except ValueError:
            target = None
        if target is not None:
            if not _is_number(value):
                return op == "<>"
            return bool(compare(op or "=", value, target))
        if operand == "":
            empty = value is None or value == ""
            if op in (None, "="):
                return empty
            return not empty if op == "<>" else False
        if not isinstance(value, str):
            return op == "<>"
        return bool(compare(op or "=", value, operand))
    if _is_number(criteria) or isinstance(criteria, bool):
        return _is_number(value) and value == to_num(criteria)
    return value == criteria


def _round_half_away(x, places):
    places = int(places)
    d = Decimal(repr(float(x)))
    if places >= 0:
        result = d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    else:
        scale = Decimal(10) ** -places
        result = (d / scale).quantize(Decimal(1), rounding=ROUND_HALF_UP) * scale
    return float(result)


def _arity(name, args, n):
    if len(args) != n:
        raise EvaluationError("%s expects %d argument(s), got %d" % (name.upper(), n, len(args)))


def _truthy(cond):
    if isinstance(cond, str):
        upper = cond.strip().upper()
        if upper in ("TRUE", "FALSE"):
            return upper == "TRUE"
    return to_num(cond) != 0


def call_function(name, args):
    upper = name.upper()
    if upper == "SUM":
        return sum(_flatten_numbers(args))
    if upper == "AVERAGE":
        nums = _flatten_numbers(args)
        if not nums:
            raise EvaluationError("AVERAGE of no numeric values")
        return sum(nums) / len(nums)
    if upper == "MIN":
        nums = _flatten_numbers(args)
        return min(nums) if nums else 0
    if upper == "MAX":
        nums = _flatten_numbers(args)
        return max(nums) if nums else 0
    if upper == "COUNT":
        count = 0
        for arg in args:
            if isinstance(arg, RangeValue):
                count += sum(1 for v in arg.values if _is_number(v))
            elif _is_number(arg):
                count += 1
        return count
    if upper == "COUNTIF":
        _arity(name, args, 2)
        rng, criteria = args
        if isinstance(criteria, RangeValue):
            raise EvaluationError("COUNTIF criteria must be a single value")
        values = rng.values if isinstance(rng, RangeValue) else [rng]
        return sum(1 for v in values if countif_matches(v, criteria))
    if upper == "ABS":
        _arity(name, args, 1)
        return abs(to_num(args[0]))
    if upper == "ROUND":
        _arity(name, args, 2)
        return _round_half_away(to_num(args[0]), to_num(args[1]))
    if upper == "INT":
        _arity(name, args, 1)
        return int(math.floor(to_num(args[0])))
    if upper == "MOD":
        _arity(name, args, 2)
        n, d = to_num(args[0]), to_num(args[1])
        if d == 0:
            raise EvaluationError("MOD division by zero")
        return n - d * math.floor(n / d)
    raise UnsupportedFunction(name)


class Evaluator:
    """Evaluate formulas against one sheet.

    `get_cell(coord)` returns `(is_formula, content)` for a normalized coordinate.
    Referenced formula cells are evaluated recursively; cycles raise CircularReference.
    """

    def __init__(self, get_cell):
        self.get_cell = get_cell
        self.cache = {}
        self.stack = []

    def evaluate(self, formula, coord=None):
        tree = parse_formula(formula)
        unsupported = find_unsupported(tree)
        if unsupported:
            raise UnsupportedFunction(unsupported)
        if coord is not None:
            self.stack.append(coord)
        try:
            result = self.eval(tree)
        finally:
            if coord is not None:
                self.stack.pop()
        if isinstance(result, RangeValue):
            raise EvaluationError("formula evaluates to a range")
        return result

    def cell_value(self, coord):
        if coord in self.stack:
            raise CircularReference(coord)
        if coord in self.cache:
            return self.cache[coord]
        is_formula, content = self.get_cell(coord)
        value = self.evaluate(content, coord) if is_formula else content
        self.cache[coord] = value
        return value

    def eval(self, node):
        tag = node[0]
        if tag in ("num", "str"):
            return node[1]
        if tag == "ref":
            return self.cell_value(ref_name(node[1]))
        if tag == "range":
            c1, r1 = split_ref(node[1])
            c2, r2 = split_ref(node[2])
            values = []
            for row in range(min(r1, r2), max(r1, r2) + 1):
                for col in range(min(c1, c2), max(c1, c2) + 1):
                    values.append(self.cell_value("%s%d" % (col_letters(col), row)))
            return RangeValue(values)
        if tag == "neg":
            return -to_num(self.eval(node[1]))
        if tag == "pos":
            return self.eval(node[1])
        if tag == "call":
            name, arg_nodes = node[1], node[2]
            if name.upper() == "IF":
                if len(arg_nodes) not in (2, 3):
                    raise EvaluationError("IF expects 2 or 3 arguments")
                if _truthy(self.eval(arg_nodes[0])):
                    return self.eval(arg_nodes[1])
                return self.eval(arg_nodes[2]) if len(arg_nodes) == 3 else 0
            return call_function(name, [self.eval(a) for a in arg_nodes])
        if tag == "bin":
            op = node[1]
            left, right = self.eval(node[2]), self.eval(node[3])
            if op == "&":
                return to_text(left) + to_text(right)
            if op in ("=", "<>", "<", ">", "<=", ">="):
                if isinstance(left, RangeValue) or isinstance(right, RangeValue):
                    raise EvaluationError("range used where a single value is expected")
                return compare(op, left, right)
            a, b = to_num(left), to_num(right)
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            if op == "/":
                if b == 0:
                    raise EvaluationError("division by zero")
                return a / b
            if op == "^":
                try:
                    result = a ** b
                except (OverflowError, ZeroDivisionError) as exc:
                    raise EvaluationError(str(exc) or "invalid exponentiation")
                if isinstance(result, complex):
                    raise EvaluationError("invalid exponentiation")
                return result
        raise EvaluationError("cannot evaluate node %r" % (tag,))
