"""Formula tokenizer, parser, normalizer and evaluator for sheeteval."""

import math
import re
from decimal import Decimal, ROUND_HALF_UP

SUPPORTED_FUNCTIONS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
                       "ABS", "ROUND", "INT", "MOD", "IF")


class FormulaError(Exception):
    """Base class for formula problems that make a rule score 0."""


class MalformedFormula(FormulaError):
    pass


class UnsupportedFunction(FormulaError):
    def __init__(self, name):
        FormulaError.__init__(self, name)
        self.name = name


class CircularReference(FormulaError):
    pass


class XLError(object):
    """A spreadsheet error value (#DIV/0!, #VALUE!, ...)."""

    def __init__(self, code):
        self.code = code

    def __repr__(self):
        return self.code


DIV0 = XLError("#DIV/0!")
VALUE = XLError("#VALUE!")
NUM = XLError("#NUM!")


class _Raise(Exception):
    def __init__(self, err):
        Exception.__init__(self, err.code)
        self.err = err


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>"(?:[^"]|"")*")
  | (?P<qsheet>'(?:[^']|'')+'!)
  | (?P<num>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>\$?[A-Za-z_][A-Za-z0-9_.]*(?:\$?\d+)?)
  | (?P<op><>|<=|>=|[-+*/^&=<>%:,()!])
""", re.VERBOSE)

_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def tokenize(text):
    """Return a list of (type, text) tokens. Raises MalformedFormula."""
    tokens = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise MalformedFormula("unexpected character %r" % text[pos])
        kind = m.lastgroup
        pos = m.end()
        if kind != "ws":
            tokens.append((kind, m.group(kind)))
    out = []
    i = 0
    while i < len(tokens):
        kind, val = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if kind == "qsheet":
            out.append(("sheet", val[1:-2].replace("''", "'")))
        elif kind == "ident":
            if nxt == ("op", "!"):
                if "$" in val:
                    raise MalformedFormula("bad sheet name %r" % val)
                out.append(("sheet", val))
                i += 1
            elif nxt == ("op", "("):
                if "$" in val:
                    raise MalformedFormula("bad function name %r" % val)
                out.append(("func", val))
            elif _REF_RE.match(val):
                out.append(("ref", val))
            elif val.upper() in ("TRUE", "FALSE"):
                out.append(("bool", val))
            else:
                raise MalformedFormula("unknown name %r" % val)
        elif kind == "op" and val == "!":
            raise MalformedFormula("unexpected '!'")
        else:
            out.append((kind, val))
        i += 1
    for j, (kind, _) in enumerate(out):
        if kind == "sheet" and (j + 1 >= len(out) or out[j + 1][0] != "ref"):
            raise MalformedFormula("sheet prefix without reference")
    return out


def strip_formula(text):
    text = str(text).strip()
    if text.startswith("="):
        text = text[1:]
    return text


def normalize_formula(text):
    """Canonical text for formula comparison."""
    body = strip_formula(text)
    try:
        toks = tokenize(body)
    except MalformedFormula:
        parts = re.split(r'("(?:[^"]|"")*")', body)
        res = []
        for idx, p in enumerate(parts):
            res.append(p.upper() if idx % 2 == 1 else re.sub(r"\s+", "", p).upper())
        return "".join(res)
    return " ".join("'%s'!" % v.upper() if k == "sheet" else v.upper() for k, v in toks)


class _Parser(object):
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        if t[0] is None:
            raise MalformedFormula("unexpected end of formula")
        self.i += 1
        return t

    def expect_op(self, op):
        if self.take() != ("op", op):
            raise MalformedFormula("expected %r" % op)

    def parse(self):
        if not self.toks:
            raise MalformedFormula("empty formula")
        node = self.comparison()
        if self.i != len(self.toks):
            raise MalformedFormula("unexpected token %r" % (self.peek()[1],))
        return node

    def _binary(self, ops, sub):
        left = sub()
        while True:
            k, v = self.peek()
            if k == "op" and v in ops:
                self.i += 1
                left = ("bin", v, left, sub())
            else:
                return left

    def comparison(self):
        return self._binary(("=", "<>", "<", ">", "<=", ">="), self.concat)

    def concat(self):
        return self._binary(("&",), self.additive)

    def additive(self):
        return self._binary(("+", "-"), self.term)

    def term(self):
        return self._binary(("*", "/"), self.unary)

    def unary(self):
        # Unary sign binds looser than exponentiation (-2^2 == -4).
        k, v = self.peek()
        if k == "op" and v in ("-", "+"):
            self.i += 1
            operand = self.unary()
            return ("neg", operand) if v == "-" else ("pos", operand)
        return self.power()

    def power(self):
        # Exponentiation is right-associative (2^3^2 == 2^(3^2) == 512) and
        # binds tighter than unary sign (-2^2 == -4); the exponent may carry
        # its own sign (2^-1 == 0.5).
        node = self.postfix()
        if self.peek() == ("op", "^"):
            self.i += 1
            node = ("bin", "^", node, self._power_rhs())
        return node

    def _power_rhs(self):
        k, v = self.peek()
        if k == "op" and v in ("-", "+"):
            self.i += 1
            operand = self._power_rhs()
            return ("neg", operand) if v == "-" else ("pos", operand)
        return self.power()

    def postfix(self):
        node = self.primary()
        while self.peek() == ("op", "%"):
            self.i += 1
            node = ("pct", node)
        return node

    def primary(self):
        k, v = self.take()
        if k == "num":
            return ("num", float(v))
        if k == "str":
            return ("str", v[1:-1].replace('""', '"'))
        if k == "bool":
            return ("bool", v.upper() == "TRUE")
        if k == "sheet":
            k2, v2 = self.take()
            return self._ref_or_range(v, v2)
        if k == "ref":
            return self._ref_or_range(None, v)
        if k == "func":
            self.expect_op("(")
            args = []
            if self.peek() == ("op", ")"):
                self.i += 1
            else:
                while True:
                    if self.peek() in (("op", ","), ("op", ")")):
                        args.append(("empty",))
                    else:
                        args.append(self.comparison())
                    t = self.take()
                    if t == ("op", ")"):
                        break
                    if t != ("op", ","):
                        raise MalformedFormula("expected ',' or ')'")
            upper = v.upper()
            if upper not in SUPPORTED_FUNCTIONS:
                raise UnsupportedFunction(v)
            return ("call", upper, v, args)
        if (k, v) == ("op", "("):
            node = self.comparison()
            self.expect_op(")")
            return node
        raise MalformedFormula("unexpected token %r" % v)

    def _ref_or_range(self, sheet, ref):
        c1 = _norm_ref(ref)
        if self.peek() == ("op", ":"):
            self.i += 1
            k, v = self.take()
            if k == "sheet":
                k, v = self.take()
            if k != "ref":
                raise MalformedFormula("bad range")
            return ("range", sheet, c1, _norm_ref(v))
        return ("ref", sheet, c1)


def _norm_ref(text):
    m = _REF_RE.match(text)
    row = int(m.group(2))
    if row < 1:
        raise MalformedFormula("bad reference %r" % text)
    return m.group(1).upper(), row


def parse_formula(text):
    toks = tokenize(strip_formula(text))
    # Unsupported functions take precedence over other syntax problems.
    for kind, val in toks:
        if kind == "func" and val.upper() not in SUPPORTED_FUNCTIONS:
            raise UnsupportedFunction(val)
    return _Parser(toks).parse()


def _col_index(col):
    n = 0
    for ch in col:
        n = n * 26 + (ord(ch) - 64)
    return n


def _col_letters(idx):
    s = ""
    while idx:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


def is_formula(v):
    if isinstance(v, str):
        return v.startswith("=") and len(v.strip()) > 1
    # openpyxl ArrayFormula / DataTableFormula objects
    return isinstance(getattr(v, "text", None), str) and v.__class__.__name__.endswith("Formula")


def formula_text(v):
    return v if isinstance(v, str) else v.text


class Evaluator(object):
    """Evaluates formulas against an openpyxl workbook loaded with formulas."""

    def __init__(self, workbook, overrides=None):
        self.wb = workbook
        self.cache = {}
        self.overrides = overrides or {}
        self.stack = []
        self.location = None  # (sheet, coord) of formula currently being parsed

    def _sheet(self, name, default):
        if name is None:
            return default
        for sn in self.wb.sheetnames:
            if sn.lower() == name.lower():
                return sn
        raise _Raise(XLError("#REF!"))

    def cell_value(self, sheet, coord):
        key = (sheet, coord)
        if key in self.cache:
            return self.cache[key]
        if key in self.overrides:
            return self.overrides[key]
        if key in self.stack:
            raise CircularReference("%s!%s" % key)
        raw = self.wb[sheet][coord].value
        if is_formula(raw):
            self.stack.append(key)
            try:
                val = self.evaluate(formula_text(raw), sheet, key)
            finally:
                self.stack.pop()
        else:
            val = _date_serial(raw)
        self.cache[key] = val
        return val

    def evaluate_cell(self, sheet, coord):
        return self.cell_value(sheet, coord)

    def evaluate(self, text, sheet, location=None):
        self.location = location
        ast = parse_formula(text)
        try:
            v = self._eval(ast, sheet)
        except _Raise as r:
            return r.err
        if isinstance(v, list):
            if len(v) != 1:
                return VALUE
            v = v[0]
        return 0 if v is None else v

    def _ref_value(self, node, sheet):
        return self.cell_value(self._sheet(node[1], sheet), "%s%d" % node[2])

    def _range_values(self, node, sheet):
        _, sname, (c1, r1), (c2, r2) = node
        sname = self._sheet(sname, sheet)
        i1, i2 = sorted((_col_index(c1), _col_index(c2)))
        r1, r2 = sorted((r1, r2))
        return [self.cell_value(sname, "%s%d" % (_col_letters(c), r))
                for r in range(r1, r2 + 1) for c in range(i1, i2 + 1)]

    def _eval(self, node, sheet):
        t = node[0]
        if t in ("num", "str", "bool"):
            return node[1]
        if t == "empty":
            return None
        if t == "ref":
            v = self._ref_value(node, sheet)
            if isinstance(v, XLError):
                raise _Raise(v)
            return v
        if t == "range":
            return self._range_values(node, sheet)
        if t == "neg":
            return -_num(self._scalar(node[1], sheet))
        if t == "pos":
            return self._scalar(node[1], sheet)
        if t == "pct":
            return _num(self._scalar(node[1], sheet)) / 100.0
        if t == "bin":
            return self._binop(node[1], node[2], node[3], sheet)
        if t == "call":
            return self._call(node[1], node[3], sheet)
        raise MalformedFormula("bad node")

    def _scalar(self, node, sheet):
        v = self._eval(node, sheet)
        if isinstance(v, list):
            if len(v) != 1:
                raise _Raise(VALUE)
            v = v[0]
        if isinstance(v, XLError):
            raise _Raise(v)
        return v

    def _binop(self, op, ln, rn, sheet):
        a = self._scalar(ln, sheet)
        b = self._scalar(rn, sheet)
        if op == "&":
            return _text(a) + _text(b)
        if op in ("=", "<>", "<", ">", "<=", ">="):
            return bool(_cmp_op(op, _cmp(a, b)))
        x, y = _num(a), _num(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise _Raise(DIV0)
            return x / y
        if op == "^":
            if x == 0 and y < 0:
                raise _Raise(DIV0)
            try:
                r = x ** y
            except (OverflowError, ZeroDivisionError):
                raise _Raise(NUM)
            if isinstance(r, complex):
                raise _Raise(NUM)
            return r
        raise MalformedFormula("bad operator %r" % op)

    def _arg_cells(self, a, sheet):
        if a[0] == "range":
            return self._range_values(a, sheet)
        return [self._ref_value(a, sheet)]

    def _collect_numbers(self, args, sheet):
        nums = []
        for a in args:
            if a[0] in ("range", "ref"):
                for v in self._arg_cells(a, sheet):
                    if isinstance(v, XLError):
                        raise _Raise(v)
                    if is_number(v):
                        nums.append(float(v))
            elif a[0] != "empty":
                nums.append(_num(self._scalar(a, sheet)))
        return nums

    def _call(self, name, args, sheet):
        def need(lo, hi):
            if not (lo <= len(args) <= hi):
                raise MalformedFormula("wrong number of arguments to %s" % name)

        if name == "IF":
            need(2, 3)
            cond = self._scalar(args[0], sheet)
            if isinstance(cond, str):
                if cond.upper() not in ("TRUE", "FALSE"):
                    raise _Raise(VALUE)
                cond = cond.upper() == "TRUE"
            branch = args[1] if _num(cond) != 0 else (args[2] if len(args) == 3 else None)
            if branch is None:
                return False
            if branch[0] == "empty":
                return 0
            return self._scalar(branch, sheet)
        if name in ("SUM", "AVERAGE", "MIN", "MAX"):
            need(1, 255)
            nums = self._collect_numbers(args, sheet)
            if name == "SUM":
                return math.fsum(nums)
            if name == "AVERAGE":
                if not nums:
                    raise _Raise(DIV0)
                return math.fsum(nums) / len(nums)
            if not nums:
                return 0
            return min(nums) if name == "MIN" else max(nums)
        if name == "COUNT":
            need(1, 255)
            count = 0
            for a in args:
                if a[0] in ("range", "ref"):
                    count += sum(1 for v in self._arg_cells(a, sheet) if is_number(v))
                elif a[0] != "empty":
                    try:
                        v = self._scalar(a, sheet)
                    except _Raise:
                        continue
                    if is_number(v) or isinstance(v, bool) or \
                            (isinstance(v, str) and _to_float(v) is not None):
                        count += 1
            return count
        if name == "COUNTIF":
            need(2, 2)
            if args[0][0] not in ("range", "ref"):
                raise _Raise(VALUE)
            vals = self._arg_cells(args[0], sheet)
            match = _criteria(self._scalar(args[1], sheet))
            return sum(1 for v in vals if match(v))
        if name in ("ABS", "INT"):
            need(1, 1)
            x = _num(self._scalar(args[0], sheet))
            return abs(x) if name == "ABS" else float(math.floor(x))
        if name == "ROUND":
            need(2, 2)
            x = _num(self._scalar(args[0], sheet))
            places = int(math.trunc(_num(self._scalar(args[1], sheet))))
            return _round(x, places)
        if name == "MOD":
            need(2, 2)
            n = _num(self._scalar(args[0], sheet))
            d = _num(self._scalar(args[1], sheet))
            if d == 0:
                raise _Raise(DIV0)
            return n - d * math.floor(n / d)
        raise UnsupportedFunction(name)


def _date_serial(v):
    import datetime
    if isinstance(v, datetime.datetime):
        delta = v - datetime.datetime(1899, 12, 30)
    elif isinstance(v, datetime.date):
        delta = datetime.datetime(v.year, v.month, v.day) - datetime.datetime(1899, 12, 30)
    else:
        return v
    return delta.days + delta.seconds / 86400.0


def _to_float(s):
    s = s.strip()
    if not re.match(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$", s):
        return None
    return float(s)


def _num(v):
    if isinstance(v, XLError):
        raise _Raise(v)
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        f = _to_float(v)
        if f is None:
            raise _Raise(VALUE)
        return f
    raise _Raise(VALUE)


def _text(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        v = float(v)
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        t = "%.15g" % v
        if "e" in t:
            mant, exp = t.split("e")
            t = "%sE%s%02d" % (mant, exp[0], int(exp[1:]))
        return t
    return str(v)


def _rank(v):
    if isinstance(v, bool):
        return 2
    if isinstance(v, str):
        return 1
    return 0


def _cmp(a, b):
    if a is None and b is None:
        return 0
    if a is None:
        a = "" if isinstance(b, str) else (False if isinstance(b, bool) else 0)
    if b is None:
        b = "" if isinstance(a, str) else (False if isinstance(a, bool) else 0)
    ra, rb = _rank(a), _rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra == 1:
        a, b = a.lower(), b.lower()
    else:
        a, b = float(a), float(b)
        if a != b and math.isclose(a, b, rel_tol=1e-15, abs_tol=0.0):
            return 0
    return (a > b) - (a < b)


def _cmp_op(op, c):
    return {"=": c == 0, "<>": c != 0, "<": c < 0, ">": c > 0,
            "<=": c <= 0, ">=": c >= 0}[op]


def _round(x, places):
    q = Decimal(1).scaleb(-places)
    d = Decimal(repr(x))
    if places >= 0:
        d = d.quantize(q, rounding=ROUND_HALF_UP)
    else:
        d = (d / q).quantize(Decimal(1), rounding=ROUND_HALF_UP) * q
    return float(d)


def _criteria(crit):
    """Build a predicate from a COUNTIF criteria value."""
    if isinstance(crit, bool):
        return lambda v: isinstance(v, bool) and v == crit
    if is_number(crit):
        target = float(crit)
        return lambda v: (is_number(v) and float(v) == target) or \
            (isinstance(v, str) and _to_float(v) == target)
    text = "" if crit is None else str(crit)
    op = "="
    for cand in ("<=", ">=", "<>", "<", ">", "="):
        if text.startswith(cand):
            op = cand
            text = text[len(cand):]
            break
    num = _to_float(text)

    def pred(v):
        if num is not None:
            if is_number(v):
                c = (float(v) > num) - (float(v) < num)
            elif isinstance(v, str) and op in ("=", "<>") and _to_float(v) == num:
                c = 0
            else:
                return op == "<>"
        elif text.upper() in ("TRUE", "FALSE") and isinstance(v, bool):
            if op not in ("=", "<>"):
                return False
            c = 0 if v == (text.upper() == "TRUE") else 1
        else:
            if text == "" and op in ("=", "<>"):
                blank = v is None or v == ""
                return blank if op == "=" else not blank
            if not isinstance(v, str):
                return op == "<>"
            if op in ("=", "<>") and ("*" in text or "?" in text):
                c = 0 if _wildcard(text).match(v) else 1
            else:
                a, b = v.lower(), text.lower()
                c = (a > b) - (a < b)
        return _cmp_op(op, c)
    return pred


def _wildcard(pattern):
    out = []
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "~" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        out.append(".*" if ch == "*" else "." if ch == "?" else re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE | re.DOTALL)


def computed_equal(expected, actual, tolerance):
    if isinstance(expected, XLError) or isinstance(actual, XLError):
        return False
    if isinstance(expected, bool):
        expected = int(expected)
    if isinstance(actual, bool):
        actual = int(actual)
    if actual is None:
        actual = 0
    if is_number(expected) and is_number(actual):
        e, a = float(expected), float(actual)
        if tolerance is not None:
            return abs(e - a) <= tolerance + 1e-12
        return e == a or math.isclose(e, a, rel_tol=1e-9, abs_tol=1e-12)
    if isinstance(expected, str) and isinstance(actual, str):
        return expected == actual
    # Numeric-looking text (e.g. result of '&' concatenation) vs a number.
    if is_number(expected) and isinstance(actual, str):
        f = _to_float(actual)
        return f is not None and computed_equal(expected, f, tolerance)
    if isinstance(expected, str) and is_number(actual):
        f = _to_float(expected)
        return f is not None and computed_equal(f, actual, tolerance)
    return False
