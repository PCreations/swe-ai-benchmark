"""Small spreadsheet formula engine used by sheeteval (expression / computed kinds)."""
import math
import re
from decimal import Decimal, ROUND_HALF_UP

SUPPORTED_FUNCTIONS = {"SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
                       "ABS", "ROUND", "INT", "MOD", "IF"}


class FormulaError(Exception):
    """Base class for evaluation failures that score the rule 0 with a warning."""


class MalformedFormula(FormulaError):
    pass


class UnsupportedFunction(FormulaError):
    def __init__(self, name, cell=None):
        self.name = name
        self.cell = cell
        super().__init__(name)


class CircularReference(FormulaError):
    def __init__(self, cell):
        self.cell = cell
        super().__init__(cell)


class XLError(object):
    """Spreadsheet error value (#DIV/0!, #VALUE!, ...)."""

    def __init__(self, code):
        self.code = code

    def __repr__(self):
        return self.code

    def __eq__(self, other):
        return isinstance(other, XLError) and other.code == self.code

    def __hash__(self):
        return hash(self.code)


DIV0 = XLError("#DIV/0!")
VALUE = XLError("#VALUE!")
NUM = XLError("#NUM!")
REF = XLError("#REF!")


class _Raise(Exception):
    def __init__(self, err):
        self.err = err


# ---------------------------------------------------------------- tokenizer
_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<number>(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)
  | (?P<qsheet>'(?:[^']|'')+'!)
  | (?P<ident>[A-Za-z_$][A-Za-z0-9_.$]*!?)
  | (?P<op><>|<=|>=|[-+*/^&=<>(),:%])
""", re.VERBOSE)

_REF_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def tokenize(text):
    pos = 0
    tokens = []
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise MalformedFormula("unexpected character %r" % text[pos])
        kind = m.lastgroup
        val = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        tokens.append((kind, val))
    return tokens


def formula_body(formula):
    s = formula.strip() if isinstance(formula, str) else ""
    if s.startswith("="):
        s = s[1:]
    return s


def normalize(formula):
    """Normalize formula text for textual comparison."""
    body = formula_body(formula)
    try:
        toks = tokenize(body)
        parts = []
        for kind, val in toks:
            parts.append(val.upper())
        return " ".join(parts)
    except MalformedFormula:
        return re.sub(r"\s+", "", body).upper()


# ---------------------------------------------------------------- parser
# AST nodes are tuples:
# ("num", v) ("str", s) ("bool", b) ("ref", sheet, col, row)
# ("range", sheet, c1, r1, c2, r2) ("neg", x) ("pct", x) ("bin", op, a, b)
# ("call", NAME, original_name, [args])


def col_to_idx(col):
    n = 0
    for ch in col.upper():
        n = n * 26 + (ord(ch) - 64)
    return n


def idx_to_col(n):
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class Parser(object):
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect_op(self, op):
        k, v = self.take()
        if k != "op" or v != op:
            raise MalformedFormula("expected %r" % op)

    def is_op(self, *ops):
        k, v = self.peek()
        return k == "op" and v in ops

    def parse(self):
        if not self.toks:
            raise MalformedFormula("empty formula")
        node = self.comparison()
        if self.i != len(self.toks):
            raise MalformedFormula("unexpected token %r" % (self.peek()[1],))
        return node

    def comparison(self):
        left = self.concat()
        while self.is_op("=", "<>", "<", ">", "<=", ">="):
            op = self.take()[1]
            left = ("bin", op, left, self.concat())
        return left

    def concat(self):
        left = self.additive()
        while self.is_op("&"):
            self.take()
            left = ("bin", "&", left, self.additive())
        return left

    def additive(self):
        left = self.term()
        while self.is_op("+", "-"):
            op = self.take()[1]
            left = ("bin", op, left, self.term())
        return left

    def term(self):
        left = self.power()
        while self.is_op("*", "/"):
            op = self.take()[1]
            left = ("bin", op, left, self.power())
        return left

    def power(self):
        # Spreadsheet convention: exponentiation is left-associative
        # (2^3^2 == (2^3)^2 == 64) and unary negation binds tighter than it
        # (-2^2 == (-2)^2 == 4); the exponent may carry a sign (2^-1).
        left = self.unary()
        while self.is_op("^"):
            self.take()
            left = ("bin", "^", left, self.unary())
        return left

    def unary(self):
        if self.is_op("-"):
            self.take()
            return ("neg", self.unary())
        if self.is_op("+"):
            self.take()
            return self.unary()
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while self.is_op("%"):
            self.take()
            node = ("pct", node)
        return node

    def primary(self):
        k, v = self.take()
        if k is None:
            raise MalformedFormula("unexpected end of formula")
        if k == "number":
            return ("num", float(v) if any(c in v for c in ".eE") else int(v))
        if k == "string":
            return ("str", v[1:-1].replace('""', '"'))
        if k == "op" and v == "(":
            node = self.comparison()
            self.expect_op(")")
            return node
        sheet = None
        if k == "qsheet":
            sheet = v[1:-2].replace("''", "'")
            k, v = self.take()
            if k != "ident" or v.endswith("!"):
                raise MalformedFormula("expected cell reference after sheet name")
        elif k == "ident" and v.endswith("!"):
            sheet = v[:-1]
            k, v = self.take()
            if k != "ident" or v.endswith("!"):
                raise MalformedFormula("expected cell reference after sheet name")
        if k == "ident":
            if sheet is None and self.is_op("("):
                self.take()
                args = []
                if not self.is_op(")"):
                    while True:
                        args.append(self.comparison())
                        if self.is_op(","):
                            self.take()
                            continue
                        break
                self.expect_op(")")
                name = v.upper()
                if name not in SUPPORTED_FUNCTIONS:
                    raise UnsupportedFunction(v)
                return ("call", name, v, args)
            m = _REF_RE.match(v)
            if m and int(m.group(2)) >= 1:
                c1, r1 = col_to_idx(m.group(1)), int(m.group(2))
                if self.is_op(":"):
                    self.take()
                    k2, v2 = self.take()
                    m2 = _REF_RE.match(v2) if k2 == "ident" else None
                    if not m2 or int(m2.group(2)) < 1:
                        raise MalformedFormula("invalid range")
                    c2, r2 = col_to_idx(m2.group(1)), int(m2.group(2))
                    return ("range", sheet, min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2))
                return ("ref", sheet, c1, r1)
            if sheet is None and v.upper() in ("TRUE", "FALSE"):
                return ("bool", v.upper() == "TRUE")
            raise MalformedFormula("unknown name %r" % v)
        raise MalformedFormula("unexpected token %r" % v)


def parse(formula):
    return Parser(tokenize(formula_body(formula))).parse()


# ---------------------------------------------------------------- evaluator
class Range(object):
    def __init__(self, values):
        self.values = values  # flat list


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_number(v):
    if isinstance(v, XLError):
        raise _Raise(v)
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if is_num(v):
        return v
    if isinstance(v, str):
        try:
            return float(v.strip()) if v.strip() else _bad()
        except ValueError:
            raise _Raise(VALUE)
    if isinstance(v, Range):
        raise _Raise(VALUE)
    raise _Raise(VALUE)


def _bad():
    raise _Raise(VALUE)


def to_text(v):
    if isinstance(v, XLError):
        raise _Raise(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if is_num(v):
        return num_text(v)
    if isinstance(v, Range):
        raise _Raise(VALUE)
    return str(v)


def num_text(v):
    if isinstance(v, float):
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        r = float("%.15g" % v)
        if r == int(r) and abs(r) < 1e15:
            return str(int(r))
        return repr(r)
    return str(v)


def clean_num(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    return v


class Evaluator(object):
    """Evaluate formulas against an openpyxl workbook loaded with formulas."""

    def __init__(self, workbook, cached_workbook=None):
        self.wb = workbook
        self.cached = cached_workbook
        self.cache = {}
        self.stack = []
        self.ast_cache = {}
        self.overrides = {}

    # ----- cells
    def cell_raw(self, sheet, col, row):
        if sheet not in self.wb.sheetnames:
            return REF
        ws = self.wb[sheet]
        return ws.cell(row=row, column=col).value

    def cell_value(self, sheet, col, row):
        key = (sheet, col, row)
        if key in self.overrides:
            return self.overrides[key]
        if key in self.cache:
            return self.cache[key]
        raw = self.cell_raw(sheet, col, row)
        f = formula_text(raw)
        if f is None:
            val = raw
        else:
            if key in self.stack:
                raise CircularReference("%s!%s%d" % (sheet, idx_to_col(col), row))
            self.stack.append(key)
            try:
                val = self._eval_formula(f, sheet, "%s%d" % (idx_to_col(col), row))
            finally:
                self.stack.pop()
        self.cache[key] = val
        return val

    def evaluate_cell(self, sheet, coord):
        m = _REF_RE.match(coord)
        return self.cell_value(sheet, col_to_idx(m.group(1)), int(m.group(2)))

    def evaluate_formula(self, formula, sheet, coord):
        m = _REF_RE.match(coord)
        key = (sheet, col_to_idx(m.group(1)), int(m.group(2)))
        self.stack.append(key)
        try:
            return self._eval_formula(formula, sheet, coord)
        finally:
            self.stack.pop()

    def _eval_formula(self, formula, sheet, coord):
        try:
            ast = parse(formula)
        except UnsupportedFunction as e:
            e.cell = "%s!%s" % (sheet, coord)
            raise
        try:
            v = self.ev(ast, sheet)
        except _Raise as r:
            return r.err
        if isinstance(v, Range):
            v = v.values[0] if len(v.values) == 1 else VALUE
            if v is None:
                v = 0
        if v is None:
            v = 0
        if is_num(v):
            if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
                return NUM
            v = clean_num(v)
        return v

    def range_values(self, sheet, c1, r1, c2, r2):
        if sheet not in self.wb.sheetnames:
            raise _Raise(REF)
        ws = self.wb[sheet]
        r2 = min(r2, max(ws.max_row, r1))
        c2 = min(c2, max(ws.max_column, c1))
        out = []
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                out.append(self.cell_value(sheet, c, r))
        return out

    # ----- nodes
    def ev(self, node, sheet):
        t = node[0]
        if t in ("num", "str", "bool"):
            return node[1]
        if t == "ref":
            s = node[1] if node[1] is not None else sheet
            return self.cell_value(s, node[2], node[3])
        if t == "range":
            s = node[1] if node[1] is not None else sheet
            return Range(self.range_values(s, *node[2:]))
        if t == "neg":
            return -to_number(self.scalar(node[1], sheet))
        if t == "pct":
            return to_number(self.scalar(node[1], sheet)) / 100.0
        if t == "bin":
            return self.binop(node[1], self.scalar(node[2], sheet), self.scalar(node[3], sheet))
        if t == "call":
            return getattr(self, "fn_" + node[1])(node[3], sheet)
        raise MalformedFormula("bad node")

    def scalar(self, node, sheet):
        v = self.ev(node, sheet)
        if isinstance(v, Range):
            if len(v.values) == 1:
                v = v.values[0]
            else:
                raise _Raise(VALUE)
        if isinstance(v, XLError):
            raise _Raise(v)
        return v

    def binop(self, op, a, b):
        if op == "&":
            return to_text(a) + to_text(b)
        if op in ("=", "<>", "<", ">", "<=", ">="):
            c = compare_values(a, b)
            res = {"=": c == 0, "<>": c != 0, "<": c < 0, ">": c > 0,
                   "<=": c <= 0, ">=": c >= 0}[op]
            return bool(res)
        x, y = to_number(a), to_number(b)
        try:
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
                if x == 0 and y == 0:
                    raise _Raise(NUM)
                r = float(x) ** float(y)
                if isinstance(r, complex):
                    raise _Raise(NUM)
                return r
        except (OverflowError, ValueError, ZeroDivisionError):
            raise _Raise(NUM)
        raise MalformedFormula("bad operator")

    # ----- function helpers
    def collect_numbers(self, args, sheet):
        nums = []
        for a in args:
            v = self.ev(a, sheet)
            if isinstance(v, Range):
                for x in v.values:
                    if isinstance(x, XLError):
                        raise _Raise(x)
                    if is_num(x):
                        nums.append(x)
            elif a[0] == "ref":
                if isinstance(v, XLError):
                    raise _Raise(v)
                if is_num(v):
                    nums.append(v)
            else:
                nums.append(to_number(v))
        return nums

    def argc(self, args, lo, hi):
        if not (lo <= len(args) <= hi):
            raise MalformedFormula("wrong number of arguments")

    def fn_SUM(self, args, sheet):
        self.argc(args, 1, 255)
        return sum(self.collect_numbers(args, sheet))

    def fn_AVERAGE(self, args, sheet):
        self.argc(args, 1, 255)
        nums = self.collect_numbers(args, sheet)
        if not nums:
            raise _Raise(DIV0)
        return sum(nums) / float(len(nums))

    def fn_MIN(self, args, sheet):
        self.argc(args, 1, 255)
        nums = self.collect_numbers(args, sheet)
        return min(nums) if nums else 0

    def fn_MAX(self, args, sheet):
        self.argc(args, 1, 255)
        nums = self.collect_numbers(args, sheet)
        return max(nums) if nums else 0

    def fn_COUNT(self, args, sheet):
        self.argc(args, 1, 255)
        n = 0
        for a in args:
            v = self.ev(a, sheet)
            vals = v.values if isinstance(v, Range) else [v]
            for x in vals:
                if is_num(x):
                    n += 1
                elif a[0] not in ("range", "ref") and not isinstance(x, XLError):
                    try:
                        to_number(x)
                        n += 1
                    except _Raise:
                        pass
        return n

    def fn_COUNTIF(self, args, sheet):
        self.argc(args, 2, 2)
        rng = self.ev(args[0], sheet)
        if isinstance(rng, Range):
            vals = rng.values
        elif args[0][0] == "ref":
            vals = [rng]
        else:
            raise _Raise(VALUE)
        crit = self.scalar(args[1], sheet)
        pred = make_criteria(crit)
        return sum(1 for v in vals if pred(v))

    def fn_ABS(self, args, sheet):
        self.argc(args, 1, 1)
        return abs(to_number(self.scalar(args[0], sheet)))

    def fn_ROUND(self, args, sheet):
        self.argc(args, 1, 2)
        x = to_number(self.scalar(args[0], sheet))
        p = int(to_number(self.scalar(args[1], sheet))) if len(args) > 1 else 0
        d = Decimal(repr(float(x)))
        q = Decimal(1).scaleb(-p)
        try:
            return float(d.quantize(q, rounding=ROUND_HALF_UP)) if p >= 0 else \
                float((d / q).quantize(Decimal(1), rounding=ROUND_HALF_UP) * q)
        except Exception:
            raise _Raise(NUM)

    def fn_INT(self, args, sheet):
        self.argc(args, 1, 1)
        return math.floor(to_number(self.scalar(args[0], sheet)))

    def fn_MOD(self, args, sheet):
        self.argc(args, 2, 2)
        n = to_number(self.scalar(args[0], sheet))
        d = to_number(self.scalar(args[1], sheet))
        if d == 0:
            raise _Raise(DIV0)
        return n - d * math.floor(n / float(d))

    def fn_IF(self, args, sheet):
        self.argc(args, 1, 3)
        c = self.scalar(args[0], sheet)
        if isinstance(c, str):
            u = c.strip().upper()
            if u == "TRUE":
                cond = True
            elif u == "FALSE":
                cond = False
            else:
                raise _Raise(VALUE)
        else:
            cond = to_number(c) != 0
        if cond:
            return self.scalar(args[1], sheet) if len(args) > 1 else True
        return self.scalar(args[2], sheet) if len(args) > 2 else False


def compare_values(a, b):
    """Spreadsheet-style ordering: numbers < text < booleans; text case-insensitive."""
    def rank(v):
        if v is None:
            return None
        if isinstance(v, bool):
            return 2
        if is_num(v):
            return 0
        return 1
    if a is None:
        a = "" if isinstance(b, str) else (False if isinstance(b, bool) else 0)
    if b is None:
        b = "" if isinstance(a, str) else (False if isinstance(a, bool) else 0)
    ra, rb = rank(a), rank(b)
    if ra != rb:
        return -1 if ra < rb else 1
    if ra == 1:
        a, b = str(a).lower(), str(b).lower()
    elif ra == 0:
        a, b = float("%.15g" % a), float("%.15g" % b)
    if a == b:
        return 0
    return -1 if a < b else 1


def make_criteria(crit):
    if isinstance(crit, bool) or is_num(crit):
        target = crit
        if isinstance(target, bool):
            return lambda v: isinstance(v, bool) and v == target
        return lambda v: is_num(v) and v == target
    s = to_text(crit)
    op = "="
    for cand in ("<>", "<=", ">=", "=", "<", ">"):
        if s.startswith(cand):
            op, s = cand, s[len(cand):]
            break
    try:
        num = float(s) if s.strip() else None
    except ValueError:
        num = None
    upper = s.upper()
    boolval = True if upper == "TRUE" else (False if upper == "FALSE" else None)

    def match(v):
        if isinstance(v, XLError):
            return False
        if num is not None:
            if is_num(v):
                c = (v > num) - (v < num)
            elif isinstance(v, str) and op in ("=", "<>"):
                try:
                    fv = float(v.strip())
                    c = (fv > num) - (fv < num)
                except ValueError:
                    return op == "<>"
            else:
                return op == "<>"
        elif boolval is not None:
            if isinstance(v, bool):
                c = 0 if v == boolval else (1 if v else -1)
            else:
                return op == "<>"
        else:
            if s == "":
                if op == "=":
                    return v is None or v == ""
                if op == "<>":
                    return not (v is None or v == "")
                return False
            if isinstance(v, str):
                a, b = v.lower(), s.lower()
                if op in ("=", "<>") and ("*" in b or "?" in b):
                    pat = "^" + "".join(
                        ".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
                        for ch in b) + "$"
                    ok = re.match(pat, a, re.S) is not None
                    return ok if op == "=" else not ok
                c = (a > b) - (a < b)
            else:
                return op == "<>"
        return {"=": c == 0, "<>": c != 0, "<": c < 0, ">": c > 0,
                "<=": c <= 0, ">=": c >= 0}[op]
    return match


def formula_text(raw):
    """Return the formula string for a raw openpyxl cell value, or None."""
    if isinstance(raw, str):
        return raw if raw.startswith("=") and len(raw) > 1 else None
    text = getattr(raw, "text", None)  # ArrayFormula
    if isinstance(text, str) and raw.__class__.__name__ == "ArrayFormula":
        return text if text.startswith("=") else "=" + text
    return None
