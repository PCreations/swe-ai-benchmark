"""Small spreadsheet formula engine: tokenizer, parser, normalizer and evaluator."""
from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .xlsx import InvalidCoordinate, parse_coordinate


class FormulaError(Exception):
    """Base class for formula problems that make a rule score 0 with a warning."""


class FormulaSyntaxError(FormulaError):
    pass


class UnsupportedFunction(FormulaError):
    def __init__(self, name: str):
        super().__init__(name)
        self.name = name


class CircularReference(FormulaError):
    pass


class EvalError(Exception):
    """A spreadsheet runtime error value (#DIV/0!, #VALUE!, ...): the result is simply wrong."""


SUPPORTED_FUNCTIONS = (
    "SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
    "ABS", "ROUND", "INT", "MOD", "IF",
)

# ---------------------------------------------------------------- tokenizer

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>\$?[A-Za-z_][A-Za-z0-9_.]*\$?\d*)
  | (?P<op><>|<=|>=|[-+*/^&=<>(),:%])
    """,
    re.VERBOSE,
)

_CELL_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def tokenize(text: str) -> list[tuple[str, str, bool]]:
    """Return a list of (type, text, preceded_by_whitespace)."""
    tokens = []
    pos = 0
    space = False
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise FormulaSyntaxError(f"unexpected character {text[pos]!r}")
        kind = m.lastgroup
        if kind == "ws":
            space = True
        else:
            tokens.append((kind, m.group(), space))
            space = False
        pos = m.end()
    return tokens


def strip_formula(text: str) -> str:
    text = text.strip()
    if text.startswith("="):
        text = text[1:]
    return text


def normalize(text: str) -> str:
    """Canonical text form of a formula for `expression` comparison."""
    body = strip_formula(text)
    try:
        tokens = tokenize(body)
    except FormulaSyntaxError:
        return re.sub(r"\s+", " ", body).strip().upper()
    out = []
    prev = None
    for kind, tok, space in tokens:
        if prev is not None and space and prev in ("ident", "number", "string") and kind in (
            "ident", "number", "string"
        ):
            out.append(" ")
        out.append(tok.upper())
        prev = kind
    return "".join(out)


# ---------------------------------------------------------------- parser
# AST nodes are tuples:
#   ("num", float) ("str", s) ("bool", b) ("ref", row, col)
#   ("range", r1, c1, r2, c2) ("neg", x) ("pct", x) ("bin", op, a, b)
#   ("call", NAME_UPPER, original_name, [args])

_COMPARISONS = ("=", "<>", "<", ">", "<=", ">=")


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def peek_op(self, *ops):
        tok = self.peek()
        return tok is not None and tok[0] == "op" and tok[1] in ops

    def next(self):
        tok = self.peek()
        if tok is None:
            raise FormulaSyntaxError("unexpected end of formula")
        self.pos += 1
        return tok

    def expect(self, op):
        tok = self.next()
        if tok[0] != "op" or tok[1] != op:
            raise FormulaSyntaxError(f"expected {op!r}, found {tok[1]!r}")

    def parse(self):
        if not self.tokens:
            raise FormulaSyntaxError("empty formula")
        node = self.comparison()
        if self.peek() is not None:
            raise FormulaSyntaxError(f"unexpected token {self.peek()[1]!r}")
        return node

    def comparison(self):
        node = self.concat()
        while self.peek_op(*_COMPARISONS):
            op = self.next()[1]
            node = ("bin", op, node, self.concat())
        return node

    def concat(self):
        node = self.additive()
        while self.peek_op("&"):
            self.next()
            node = ("bin", "&", node, self.additive())
        return node

    def additive(self):
        node = self.term()
        while self.peek_op("+", "-"):
            op = self.next()[1]
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.peek_op("*", "/"):
            op = self.next()[1]
            node = ("bin", op, node, self.unary())
        return node

    def power(self):
        # Exponentiation is right-associative (2^3^2 == 2^(3^2) == 512) and
        # binds tighter than unary minus (-2^2 == -(2^2) == -4).  The
        # exponent may carry a sign (2^-1 == 0.5, 2^-2^2 == 2^-(2^2)).
        node = self.postfix()
        if self.peek_op("^"):
            self.next()
            node = ("bin", "^", node, self.unary())
        return node

    def unary(self):
        if self.peek_op("-"):
            self.next()
            return ("neg", self.unary())
        if self.peek_op("+"):
            self.next()
            return self.unary()
        return self.power()

    def postfix(self):
        node = self.primary()
        while self.peek_op("%"):
            self.next()
            node = ("pct", node)
        return node

    def primary(self):
        kind, text, _ = self.next()
        if kind == "number":
            return ("num", float(text))
        if kind == "string":
            return ("str", text[1:-1].replace('""', '"'))
        if kind == "op":
            if text == "(":
                node = self.comparison()
                self.expect(")")
                return node
            raise FormulaSyntaxError(f"unexpected token {text!r}")
        # identifier
        if self.peek_op("("):
            self.next()
            args = []
            if self.peek_op(")"):
                self.next()
            else:
                while True:
                    args.append(self.comparison())
                    if self.peek_op(","):
                        self.next()
                        continue
                    self.expect(")")
                    break
            return ("call", text.upper(), text, args)
        cell = self._cell(text)
        if cell is not None:
            if self.peek_op(":"):
                self.next()
                kind2, text2, _ = self.next()
                cell2 = self._cell(text2) if kind2 == "ident" else None
                if cell2 is None:
                    raise FormulaSyntaxError(f"invalid range end {text2!r}")
                r1, r2 = sorted((cell[0], cell2[0]))
                c1, c2 = sorted((cell[1], cell2[1]))
                return ("range", r1, c1, r2, c2)
            return ("ref", cell[0], cell[1])
        upper = text.upper()
        if upper in ("TRUE", "FALSE"):
            return ("bool", upper == "TRUE")
        raise FormulaSyntaxError(f"unknown name {text!r}")

    @staticmethod
    def _cell(text):
        if not _CELL_RE.match(text):
            return None
        try:
            return parse_coordinate(text)
        except InvalidCoordinate:
            return None


def parse(text: str):
    ast = _Parser(tokenize(strip_formula(text))).parse()
    _check_functions(ast)
    return ast


def _check_functions(node):
    if node[0] == "call":
        if node[1] not in SUPPORTED_FUNCTIONS:
            raise UnsupportedFunction(node[2])
        for arg in node[3]:
            _check_functions(arg)
    elif node[0] == "bin":
        _check_functions(node[2])
        _check_functions(node[3])
    elif node[0] in ("neg", "pct"):
        _check_functions(node[1])


# ---------------------------------------------------------------- evaluator


class _Range:
    def __init__(self, values):
        self.values = values


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _to_number(v):
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            raise EvalError("#VALUE!")
    if isinstance(v, _Range):
        if len(v.values) == 1:
            return _to_number(v.values[0])
        raise EvalError("#VALUE!")
    raise EvalError("#VALUE!")


def _to_text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return repr(v)
        if v == 0:
            return "0"
        text = f"{v:.15g}"
        if "e" in text:
            return text.upper()
        return text
    if isinstance(v, int):
        return str(v)
    if isinstance(v, _Range):
        if len(v.values) == 1:
            return _to_text(v.values[0])
        raise EvalError("#VALUE!")
    return str(v)


def scalar(v):
    if isinstance(v, _Range):
        if len(v.values) == 1:
            return v.values[0]
        raise EvalError("#VALUE!")
    return v


def _is_comparison(node) -> bool:
    return node[0] == "bin" and node[1] in _COMPARISONS


def _sig15(x: float) -> float:
    """Round to 15 significant digits, as spreadsheets do for comparisons."""
    if x != x or x in (float("inf"), float("-inf")):
        return x
    return float(f"{x:.15g}")


def _compare(op, a, b):
    a, b = scalar(a), scalar(b)
    if a is None:
        a = "" if isinstance(b, str) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else 0.0

    def rank(v):
        if isinstance(v, bool):
            return 2
        if isinstance(v, str):
            return 1
        return 0

    ra, rb = rank(a), rank(b)
    if ra != rb:
        ka, kb = ra, rb
    elif ra == 1:
        ka, kb = a.lower(), b.lower()
    else:
        ka, kb = _sig15(float(a)), _sig15(float(b))
    result = {
        "=": ka == kb, "<>": ka != kb, "<": ka < kb,
        ">": ka > kb, "<=": ka <= kb, ">=": ka >= kb,
    }[op]
    return bool(result)


def _round_half_up(x: float, places: int) -> float:
    try:
        d = Decimal(repr(x))
        q = Decimal(1).scaleb(-places)
        return float(d.quantize(q, rounding=ROUND_HALF_UP)) if places >= 0 else float(
            (d / q).quantize(Decimal(1), rounding=ROUND_HALF_UP) * q
        )
    except (InvalidOperation, ValueError, OverflowError):
        raise EvalError("#NUM!")


_CRITERIA_RE = re.compile(r"^(<>|<=|>=|<|>|=)(.*)$", re.S)


def _criteria_matcher(crit):
    crit = scalar(crit)
    op = "="
    operand = crit
    if isinstance(crit, str):
        m = _CRITERIA_RE.match(crit)
        if m:
            op, operand = m.group(1), m.group(2)
        try:
            operand = float(operand.strip()) if isinstance(operand, str) and operand.strip() else operand
        except ValueError:
            pass
    if isinstance(operand, bool):
        operand = 1.0 if operand else 0.0
    if _is_num(operand):
        target = float(operand)

        def match(v):
            if not _is_num(v):
                return op == "<>"
            return _compare(op, float(v), target) == 1.0
        return match
    text = "" if operand is None else str(operand).lower()

    def match_text(v):
        if op in ("=", "<>"):
            if text == "":
                eq = v is None or v == ""
            else:
                eq = isinstance(v, str) and v.lower() == text
            return eq if op == "=" else not eq
        if not isinstance(v, str):
            return False
        return _compare(op, v.lower(), text) == 1.0
    return match_text


class Evaluator:
    """Evaluates formulas against a sheet, resolving formula cells recursively."""

    def __init__(self, sheet):
        self.sheet = sheet
        self.active: set = set()
        self.cache: dict = {}

    def cell_value(self, row, col):
        if self.sheet is None:
            return None
        key = (row, col)
        formula = self.sheet.formula(row, col)
        if formula is None:
            return self.sheet.value(row, col)
        if key in self.cache:
            return self.cache[key]
        if key in self.active:
            raise CircularReference(key)
        self.active.add(key)
        try:
            try:
                value = self.eval(parse(formula))
            except EvalError:
                value = EvalError
        finally:
            self.active.discard(key)
        self.cache[key] = value
        return value

    def evaluate_cell(self, row, col, formula):
        """Evaluate `formula` as the content of (row, col). Raises FormulaError/EvalError."""
        ast = parse(formula)
        key = (row, col)
        self.active.add(key)
        try:
            return self.eval(ast)
        finally:
            self.active.discard(key)

    def _resolve(self, row, col):
        v = self.cell_value(row, col)
        if v is EvalError:
            raise EvalError("#REF")
        return v

    def eval(self, node):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "str":
            return node[1]
        if kind == "bool":
            return node[1]
        if kind == "ref":
            return self._resolve(node[1], node[2])
        if kind == "range":
            _, r1, c1, r2, c2 = node
            vals = [self._resolve(r, c) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)]
            return _Range(vals)
        if kind == "neg":
            return -_to_number(self.eval(node[1]))
        if kind == "pct":
            return _to_number(self.eval(node[1])) / 100.0
        if kind == "bin":
            op, left, right = node[1], self.eval(node[2]), self.eval(node[3])
            if op in _COMPARISONS:
                # A comparison result feeding another comparison counts as the
                # number 1 / 0 when compared with a number:
                # A1<A2<A3 == (1<2)<3 == 1<3.
                if _is_comparison(node[2]) and isinstance(left, bool) and _is_num(scalar(right)):
                    left = 1.0 if left else 0.0
                if _is_comparison(node[3]) and isinstance(right, bool) and _is_num(scalar(left)):
                    right = 1.0 if right else 0.0
            return self._binary(op, left, right)
        if kind == "call":
            return self._call(node[1], node[3])
        raise FormulaSyntaxError("bad node")

    def _binary(self, op, a, b):
        if op == "&":
            return _to_text(a) + _to_text(b)
        if op in _COMPARISONS:
            return _compare(op, a, b)
        x, y = _to_number(a), _to_number(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise EvalError("#DIV/0!")
            return x / y
        if op == "^":
            try:
                r = x ** y
            except (OverflowError, ZeroDivisionError):
                raise EvalError("#NUM!")
            if isinstance(r, complex):
                raise EvalError("#NUM!")
            return float(r)
        raise FormulaSyntaxError(op)

    def _numbers(self, args):
        """Numeric values for aggregate functions (text/empty in references ignored)."""
        out = []
        for arg in args:
            if arg[0] in ("ref", "range"):
                v = self.eval(arg)
                vals = v.values if isinstance(v, _Range) else [v]
                out.extend(float(x) for x in vals if _is_num(x))
            else:
                v = self.eval(arg)
                if isinstance(v, _Range):
                    out.extend(float(x) for x in v.values if _is_num(x))
                else:
                    out.append(_to_number(v))
        return out

    def _call(self, name, args):
        def need(lo, hi):
            if not (lo <= len(args) <= hi):
                raise FormulaSyntaxError(f"wrong number of arguments to {name}")

        if name == "SUM":
            need(1, 255)
            return float(math.fsum(self._numbers(args)))
        if name == "AVERAGE":
            need(1, 255)
            nums = self._numbers(args)
            if not nums:
                raise EvalError("#DIV/0!")
            return math.fsum(nums) / len(nums)
        if name == "MIN":
            need(1, 255)
            nums = self._numbers(args)
            return min(nums) if nums else 0.0
        if name == "MAX":
            need(1, 255)
            nums = self._numbers(args)
            return max(nums) if nums else 0.0
        if name == "COUNT":
            need(1, 255)
            count = 0
            for arg in args:
                v = self.eval(arg)
                vals = v.values if isinstance(v, _Range) else [v]
                count += sum(1 for x in vals if _is_num(x))
            return float(count)
        if name == "COUNTIF":
            need(2, 2)
            rng = self.eval(args[0])
            vals = rng.values if isinstance(rng, _Range) else [rng]
            match = _criteria_matcher(self.eval(args[1]))
            return float(sum(1 for v in vals if match(v)))
        if name == "ABS":
            need(1, 1)
            return abs(_to_number(self.eval(args[0])))
        if name == "ROUND":
            need(2, 2)
            x = _to_number(self.eval(args[0]))
            places = int(_to_number(self.eval(args[1])))
            return _round_half_up(x, places)
        if name == "INT":
            need(1, 1)
            return float(math.floor(_to_number(self.eval(args[0]))))
        if name == "MOD":
            need(2, 2)
            n = _to_number(self.eval(args[0]))
            d = _to_number(self.eval(args[1]))
            if d == 0:
                raise EvalError("#DIV/0!")
            return n - d * math.floor(n / d)
        if name == "IF":
            need(2, 3)
            cond = scalar(self.eval(args[0]))
            if isinstance(cond, str):
                raise EvalError("#VALUE!")
            if _to_number(cond) != 0:
                return self.eval(args[1])
            return self.eval(args[2]) if len(args) == 3 else 0.0
        raise UnsupportedFunction(name)
