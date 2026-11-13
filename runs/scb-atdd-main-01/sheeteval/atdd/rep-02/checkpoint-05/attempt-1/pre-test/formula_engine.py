"""Formula tokenizer, parser, normalizer and evaluator for sheeteval.

Supports arithmetic (+ - * / ^, unary +/-), string concatenation (&),
comparisons (= <> < <= > >=), cell references, rectangular ranges and a
closed set of spreadsheet functions.
"""
import math
import re
from decimal import Decimal, ROUND_HALF_UP, ROUND_DOWN


class FormulaProblem(Exception):
    """Base class for problems that make a rule score 0 with a warning."""


class MalformedFormula(FormulaProblem):
    pass


class UnsupportedFunction(FormulaProblem):
    def __init__(self, name, cell):
        super().__init__(f"unsupported function '{name}' in formula at {cell}")
        self.name = name
        self.cell = cell


class CircularReference(FormulaProblem):
    pass


class SheetError:
    """A spreadsheet error value such as #DIV/0! or #VALUE!."""

    def __init__(self, code):
        self.code = code

    def __eq__(self, other):
        return isinstance(other, SheetError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return self.code


class _ErrorSignal(Exception):
    def __init__(self, err):
        super().__init__(err.code)
        self.err = err


def _err(code):
    return _ErrorSignal(SheetError(code))


# --------------------------------------------------------------------- tokens

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<range>\$?[A-Za-z]{1,3}\$?[0-9]+:\$?[A-Za-z]{1,3}\$?[0-9]+)
  | (?P<func>[A-Za-z_][A-Za-z0-9_.]*(?=\s*\())
  | (?P<ref>\$?[A-Za-z]{1,3}\$?[0-9]+(?![A-Za-z0-9_]))
  | (?P<number>(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)
  | (?P<bool>(?i:TRUE|FALSE)(?![A-Za-z0-9_]))
  | (?P<op><>|<=|>=|[-+*/^&=<>%])
  | (?P<lparen>\()
  | (?P<rparen>\))
  | (?P<comma>,)
    """,
    re.VERBOSE,
)

_REF_PARTS = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise MalformedFormula(f"unexpected character {text[pos]!r} at position {pos + 1}")
        kind = m.lastgroup
        if kind != "ws":
            tokens.append((kind, m.group(kind)))
        pos = m.end()
    return tokens


def strip_formula(formula):
    text = str(formula).strip()
    if text.startswith("="):
        text = text[1:]
    return text


def normalize(formula):
    """Case-insensitive, whitespace-insensitive canonical text of a formula."""
    text = strip_formula(formula)
    try:
        tokens = tokenize(text)
    except MalformedFormula:
        # Fall back to a plain textual normalization.
        out, in_str = [], False
        for ch in text:
            if ch == '"':
                in_str = not in_str
            if ch.isspace() and not in_str:
                continue
            out.append(ch)
        return "".join(out).upper()
    parts = []
    for kind, val in tokens:
        if kind in ("ref", "range"):
            parts.append(val.upper())
        else:
            parts.append(val.upper())
    return " ".join(parts)


# --------------------------------------------------------------------- parser

def col_to_index(letters):
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def index_to_col(n):
    out = ""
    while n:
        n, r = divmod(n - 1, 26)
        out = chr(65 + r) + out
    return out


def parse_ref(text):
    m = _REF_PARTS.match(text)
    col = col_to_index(m.group(1))
    row = int(m.group(2))
    if row < 1 or row > 1048576 or col > 16384:
        raise MalformedFormula(f"invalid cell reference {text!r}")
    return col, row


class Parser:
    """Precedence (low to high): comparison, &, + -, * /, ^, unary -, %."""

    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def expect(self, kind):
        tok = self.take()
        if tok[0] != kind:
            raise MalformedFormula(f"expected {kind}, found {tok[1]!r}")
        return tok

    def parse(self):
        if not self.tokens:
            raise MalformedFormula("empty formula")
        node = self.comparison()
        if self.i != len(self.tokens):
            raise MalformedFormula(f"unexpected token {self.peek()[1]!r}")
        return node

    def _binary(self, ops, sub):
        node = sub()
        while True:
            kind, val = self.peek()
            if kind == "op" and val in ops:
                self.take()
                node = ("bin", val, node, sub())
            else:
                return node

    def comparison(self):
        return self._binary(("=", "<>", "<", "<=", ">", ">="), self.concat)

    def concat(self):
        return self._binary(("&",), self.additive)

    def additive(self):
        return self._binary(("+", "-"), self.multiplicative)

    def multiplicative(self):
        return self._binary(("*", "/"), self.power)

    def power(self):
        # Spreadsheet convention: ^ is left-associative.
        return self._binary(("^",), self.unary)

    def unary(self):
        kind, val = self.peek()
        if kind == "op" and val in ("-", "+"):
            self.take()
            return ("neg", self.unary()) if val == "-" else ("pos", self.unary())
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while self.peek() == ("op", "%"):
            self.take()
            node = ("pct", node)
        return node

    def primary(self):
        kind, val = self.take()
        if kind == "number":
            return ("num", float(val) if any(c in val for c in ".eE") else int(val))
        if kind == "string":
            return ("str", val[1:-1].replace('""', '"'))
        if kind == "bool":
            return ("num", 1 if val.upper() == "TRUE" else 0)
        if kind == "ref":
            return ("ref", parse_ref(val))
        if kind == "range":
            a, b = val.split(":")
            (c1, r1), (c2, r2) = parse_ref(a), parse_ref(b)
            return ("range", (min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2)))
        if kind == "func":
            self.expect("lparen")
            args = []
            if self.peek()[0] != "rparen":
                while True:
                    if self.peek()[0] in ("comma", "rparen"):
                        args.append(("missing",))
                    else:
                        args.append(self.comparison())
                    if self.peek()[0] == "comma":
                        self.take()
                        continue
                    break
            self.expect("rparen")
            return ("call", val, args)
        if kind == "lparen":
            node = self.comparison()
            self.expect("rparen")
            return node
        if kind is None:
            raise MalformedFormula("unexpected end of formula")
        raise MalformedFormula(f"unexpected token {val!r}")


def parse(formula):
    return Parser(tokenize(strip_formula(formula))).parse()


# --------------------------------------------------------------------- values

class RangeValue:
    def __init__(self, values, total):
        self.values = values  # values of cells within the populated area
        self.total = total    # total number of cells in the range


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_number(v):
    if isinstance(v, SheetError):
        raise _ErrorSignal(v)
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if s == "":
            return 0
        try:
            return float(s) if any(c in s for c in ".eE") else int(s)
        except ValueError:
            pass
        try:
            return float(s)
        except ValueError:
            raise _err("#VALUE!")
    raise _err("#VALUE!")


def number_to_text(n):
    if isinstance(n, float):
        if n.is_integer() and abs(n) < 1e15:
            return str(int(n))
        return repr(n)
    return str(n)


def to_text(v):
    if isinstance(v, SheetError):
        raise _ErrorSignal(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if is_num(v):
        return number_to_text(v)
    return str(v)


def tidy(n):
    """Return an int when a float result is integral (keeps output stable)."""
    if isinstance(n, float):
        if math.isnan(n) or math.isinf(n):
            raise _err("#NUM!")
    return n


def compare(op, a, b):
    for v in (a, b):
        if isinstance(v, SheetError):
            raise _ErrorSignal(v)

    def key(v):
        if v is None:
            return None
        if isinstance(v, bool):
            return (2, int(v))
        if is_num(v):
            return (0, v)
        return (1, str(v).lower())

    ka, kb = key(a), key(b)
    # Blank cells compare as 0 against numbers and "" against strings.
    if ka is None:
        ka = (1, "") if kb is not None and kb[0] == 1 else (0, 0)
    if kb is None:
        kb = (1, "") if ka[0] == 1 else (0, 0)
    if op == "=":
        r = ka == kb
    elif op == "<>":
        r = ka != kb
    elif op == "<":
        r = ka < kb
    elif op == "<=":
        r = ka <= kb
    elif op == ">":
        r = ka > kb
    else:
        r = ka >= kb
    return 1 if r else 0


# --------------------------------------------------------------------- functions

def _flatten_numeric(args):
    """Numeric values for aggregate functions: numbers from ranges/refs;
    direct scalar arguments are coerced."""
    out = []
    for kind, val in args:
        if kind == "range":
            for v in val.values:
                if isinstance(v, SheetError):
                    raise _ErrorSignal(v)
                if is_num(v):
                    out.append(v)
        elif kind == "ref":
            if isinstance(val, SheetError):
                raise _ErrorSignal(val)
            if is_num(val):
                out.append(val)
        elif kind == "missing":
            continue
        else:
            out.append(to_number(val))
    return out


def _count(args):
    n = 0
    for kind, val in args:
        if kind == "range":
            n += sum(1 for v in val.values if is_num(v))
        elif kind == "ref":
            n += 1 if is_num(val) else 0
        elif kind == "missing":
            continue
        else:
            try:
                to_number(val)
                if val is not None:
                    n += 1
            except _ErrorSignal:
                pass
    return n


_CRIT_RE = re.compile(r"^(<=|>=|<>|<|>|=)?(.*)$", re.S)


def _criteria_matcher(crit):
    if isinstance(crit, SheetError):
        raise _ErrorSignal(crit)
    if crit is None:
        crit = 0
    if is_num(crit) or isinstance(crit, bool):
        target = to_number(crit)
        return lambda v: is_num(v) and v == target
    m = _CRIT_RE.match(str(crit))
    op = m.group(1) or "="
    operand = m.group(2)
    num = None
    try:
        num = to_number(operand) if operand.strip() != "" else None
    except _ErrorSignal:
        num = None
    if num is not None:
        def match_num(v):
            if is_num(v):
                return bool(compare(op, v, num))
            return op == "<>"
        return match_num
    text = operand.lower()

    def match_text(v):
        if op in ("=", "<>"):
            if text == "":
                eq = v is None or v == ""
            else:
                eq = isinstance(v, str) and v.lower() == text
            return eq if op == "=" else not eq
        if isinstance(v, str):
            return bool(compare(op, v.lower(), text))
        return False
    return match_text


def _arity(name, args, lo, hi):
    if not (lo <= len(args) <= hi):
        raise MalformedFormula(f"wrong number of arguments to {name}")


def _scalar(arg):
    kind, val = arg
    if kind == "range":
        if val.total == 1 and val.values:
            return val.values[0]
        if val.total == 1:
            return None
        raise _err("#VALUE!")
    if kind == "missing":
        return None
    return val


def _round_half_up(x, places):
    places = int(places)
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-places)
    sign = -1 if d < 0 else 1
    r = (abs(d) / q).quantize(Decimal(1), rounding=ROUND_HALF_UP) * q
    r = sign * r
    return int(r) if places <= 0 else float(r)


def _fn_sum(name, args):
    return sum(_flatten_numeric(args))


def _fn_average(name, args):
    vals = _flatten_numeric(args)
    if not vals:
        raise _err("#DIV/0!")
    return sum(vals) / len(vals)


def _fn_min(name, args):
    vals = _flatten_numeric(args)
    return min(vals) if vals else 0


def _fn_max(name, args):
    vals = _flatten_numeric(args)
    return max(vals) if vals else 0


def _fn_count(name, args):
    return _count(args)


def _fn_countif(name, args):
    _arity(name, args, 2, 2)
    kind, rng = args[0]
    matcher = _criteria_matcher(_scalar(args[1]))
    if kind == "range":
        n = sum(1 for v in rng.values if matcher(v))
        blanks = rng.total - len(rng.values)
        if blanks and matcher(None):
            n += blanks
        return n
    if kind == "ref":
        return 1 if matcher(rng) else 0
    raise _err("#VALUE!")


def _fn_abs(name, args):
    _arity(name, args, 1, 1)
    return abs(to_number(_scalar(args[0])))


def _fn_round(name, args):
    _arity(name, args, 1, 2)
    x = to_number(_scalar(args[0]))
    places = to_number(_scalar(args[1])) if len(args) > 1 else 0
    return _round_half_up(x, places)


def _fn_int(name, args):
    _arity(name, args, 1, 1)
    return int(math.floor(to_number(_scalar(args[0]))))


def _fn_mod(name, args):
    _arity(name, args, 2, 2)
    n = to_number(_scalar(args[0]))
    dv = to_number(_scalar(args[1]))
    if dv == 0:
        raise _err("#DIV/0!")
    r = n - dv * math.floor(n / dv)
    if isinstance(n, int) and isinstance(dv, int):
        return int(r)
    return r


FUNCTIONS = {
    "SUM": _fn_sum,
    "AVERAGE": _fn_average,
    "MIN": _fn_min,
    "MAX": _fn_max,
    "COUNT": _fn_count,
    "COUNTIF": _fn_countif,
    "ABS": _fn_abs,
    "ROUND": _fn_round,
    "INT": _fn_int,
    "MOD": _fn_mod,
    "IF": None,  # special-cased (lazy evaluation)
}


# --------------------------------------------------------------------- evaluator

class SheetEvaluator:
    """Evaluates formulas against a single worksheet (loaded with formulas)."""

    MAX_DEPTH = 200

    def __init__(self, ws, sheet_name):
        self.ws = ws
        self.sheet_name = sheet_name
        self.cache = {}
        self.visiting = []
        self.parsed = {}

    def _location(self, col, row):
        return f"{self.sheet_name}!{index_to_col(col)}{row}"

    def _raw(self, col, row):
        if col > (self.ws.max_column or 0) or row > (self.ws.max_row or 0):
            return None
        return self.ws.cell(row=row, column=col)

    def cell_value(self, col, row):
        key = (col, row)
        if key in self.cache:
            return self.cache[key]
        cell = self._raw(col, row)
        if cell is None:
            return None
        formula = formula_text(cell)
        if formula is None:
            return cell.value
        if key in self.visiting:
            chain = " -> ".join(f"{index_to_col(c)}{r}" for c, r in self.visiting + [key])
            raise CircularReference(f"circular reference detected ({chain})")
        if len(self.visiting) >= self.MAX_DEPTH:
            raise CircularReference("reference chain too deep")
        self.visiting.append(key)
        try:
            value = self.evaluate_formula(formula, col, row)
        finally:
            self.visiting.pop()
        self.cache[key] = value
        return value

    def evaluate_cell(self, col, row):
        """Evaluate the cell's formula; returns a value or SheetError."""
        return self.cell_value(col, row)

    def evaluate_formula(self, formula, col, row):
        ast = parse(formula)
        try:
            return self._eval(ast, (col, row))
        except _ErrorSignal as sig:
            return sig.err

    def _range_values(self, c1, r1, c2, r2):
        total = (c2 - c1 + 1) * (r2 - r1 + 1)
        max_c = min(c2, self.ws.max_column or 0)
        max_r = min(r2, self.ws.max_row or 0)
        values = []
        for r in range(r1, max_r + 1):
            for c in range(c1, max_c + 1):
                values.append(self.cell_value(c, r))
        return RangeValue(values, total)

    def _eval_arg(self, node, here):
        kind = node[0]
        if kind == "range":
            return ("range", self._range_values(*node[1]))
        if kind == "ref":
            return ("ref", self.cell_value(*node[1]))
        if kind == "missing":
            return ("missing", None)
        return ("value", self._eval(node, here))

    def _eval(self, node, here):
        kind = node[0]
        if kind == "num" or kind == "str":
            return node[1]
        if kind == "ref":
            v = self.cell_value(*node[1])
            if isinstance(v, SheetError):
                raise _ErrorSignal(v)
            return v
        if kind == "range":
            rv = self._range_values(*node[1])
            return _scalar(("range", rv))
        if kind == "missing":
            return None
        if kind == "neg":
            return tidy(-to_number(self._eval(node[1], here)))
        if kind == "pos":
            return self._eval(node[1], here)
        if kind == "pct":
            return tidy(to_number(self._eval(node[1], here)) / 100)
        if kind == "bin":
            op, left, right = node[1], node[2], node[3]
            a = self._eval(left, here)
            b = self._eval(right, here)
            if op == "&":
                return to_text(a) + to_text(b)
            if op in ("=", "<>", "<", "<=", ">", ">="):
                return compare(op, a, b)
            x, y = to_number(a), to_number(b)
            if op == "+":
                return tidy(x + y)
            if op == "-":
                return tidy(x - y)
            if op == "*":
                return tidy(x * y)
            if op == "/":
                if y == 0:
                    raise _err("#DIV/0!")
                return tidy(x / y)
            if op == "^":
                if x == 0 and y < 0:
                    raise _err("#DIV/0!")
                try:
                    r = x ** y
                except (OverflowError, ZeroDivisionError):
                    raise _err("#NUM!")
                if isinstance(r, complex):
                    raise _err("#NUM!")
                return tidy(r)
        if kind == "call":
            name, args = node[1], node[2]
            upper = name.upper()
            if upper not in FUNCTIONS:
                raise UnsupportedFunction(name, self._location(*here))
            if upper == "IF":
                _arity(name, args, 2, 3)
                cond = to_number(_scalar(self._eval_arg(args[0], here)))
                if cond != 0:
                    return _scalar(self._eval_arg(args[1], here))
                if len(args) == 3:
                    return _scalar(self._eval_arg(args[2], here))
                return 0
            evaluated = [self._eval_arg(a, here) for a in args]
            return tidy(FUNCTIONS[upper](name, evaluated))
        raise MalformedFormula("invalid expression")


def formula_text(cell):
    """Return the formula string of a cell (loaded with data_only=False), or None."""
    if cell is None:
        return None
    value = cell.value
    if getattr(cell, "data_type", None) == "f":
        text = getattr(value, "text", value)
        if text is None:
            return None
        text = str(text)
        return text if text.startswith("=") else "=" + text
    return None
