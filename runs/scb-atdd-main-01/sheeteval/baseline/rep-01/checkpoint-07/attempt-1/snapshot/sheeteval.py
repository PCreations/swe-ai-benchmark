#!/usr/bin/env python3
"""sheeteval: grade a submission workbook against an annotated answer key."""
import argparse
import os
import re
import sys
import math
import traceback
from html import escape as html_escape
from decimal import Decimal, ROUND_HALF_UP

MANIFEST_SHEET = "EvalManifest"
CHECKLIST_SUFFIX = "_Checklist"
MANIFEST_HEADERS = ("name", "sheet", "tab")
CHECKLIST_ID_HEADERS = ("number", "cell-id", "id")
SUPPORTED_KINDS = ("literal", "expression", "computed", "reference",
                   "reference_expr", "result", "boolean", "scenario")

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")
_MAX_COL = 16384
_MAX_ROW = 1048576


# ===== Formula engine =====


class FormulaError(Exception):
    """Base class for formula problems that make a rule score 0."""


class FormulaSyntaxError(FormulaError):
    pass


class UnsupportedFunctionError(FormulaError):
    def __init__(self, name, cell=None):
        FormulaError.__init__(self, name)
        self.name = name
        self.cell = cell


class CircularReferenceError(FormulaError):
    def __init__(self, cell):
        FormulaError.__init__(self, cell)
        self.cell = cell


class ErrorValue(object):
    """Spreadsheet error value (#DIV/0!, #VALUE!, ...); propagates."""

    def __init__(self, code):
        self.code = code

    def __eq__(self, other):
        return isinstance(other, ErrorValue) and other.code == self.code

    def __hash__(self):
        return hash(self.code)

    def __repr__(self):
        return self.code


DIV0 = ErrorValue("#DIV/0!")
VALUE = ErrorValue("#VALUE!")
NUM = ErrorValue("#NUM!")


class _Propagate(Exception):
    def __init__(self, err):
        Exception.__init__(self, err.code)
        self.err = err


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>"(?:[^"]|"")*")
  | (?P<ref>(?:(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_.]*)!)?
            \$?[A-Za-z]{1,3}\$?[0-9]+
            (?::\$?[A-Za-z]{1,3}\$?[0-9]+)?)(?![A-Za-z0-9_(])
  | (?P<number>(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)
  | (?P<name>[A-Za-z_][A-Za-z0-9_.]*)
  | (?P<op><=|>=|<>|[-+*/^&=<>%(),:])
""", re.VERBOSE)


def tokenize(text):
    tokens = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise FormulaSyntaxError("unexpected character %r at position %d"
                                     % (text[pos], pos))
        kind = m.lastgroup
        val = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        tokens.append((kind, val))
    return tokens


def strip_formula(text):
    text = text.strip()
    if text.startswith("="):
        text = text[1:]
    return text


def normalize_formula(text):
    """Normalize formula text for textual comparison."""
    body = strip_formula(str(text))
    try:
        toks = tokenize(body)
    except FormulaSyntaxError:
        # Fallback: drop whitespace outside string literals.
        out = []
        in_str = False
        for ch in body:
            if ch == '"':
                in_str = not in_str
            if not in_str and ch.isspace():
                continue
            out.append(ch)
        return "".join(out).upper()
    return "".join(v for _, v in toks).upper()


# --------------------------------------------------------------------------
# Parser (Excel precedence)
#   comparison  <  &  <  + -  <  * /  <  ^  <  %  <  unary -  <  primary
# --------------------------------------------------------------------------

_COORD_RE = re.compile(r"^\$?([A-Za-z]{1,3})\$?([0-9]+)$")


def col_to_index(letters):
    col = 0
    for ch in letters.upper():
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return col


def index_to_col(idx):
    out = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _parse_coord(text):
    m = _COORD_RE.match(text)
    if not m:
        raise FormulaSyntaxError("bad cell reference %r" % text)
    col = col_to_index(m.group(1))
    row = int(m.group(2))
    if row < 1 or row > 1048576 or col < 1 or col > 16384:
        raise FormulaSyntaxError("bad cell reference %r" % text)
    return col, row


class Parser(object):
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        if self.i < len(self.toks):
            return self.toks[self.i]
        return (None, None)

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def accept_op(self, *ops):
        k, v = self.peek()
        if k == "op" and v in ops:
            self.i += 1
            return v
        return None

    def expect_op(self, op):
        if not self.accept_op(op):
            raise FormulaSyntaxError("expected %r" % op)

    def parse(self):
        if not self.toks:
            raise FormulaSyntaxError("empty formula")
        node = self.comparison()
        if self.i != len(self.toks):
            raise FormulaSyntaxError("unexpected token %r" % (self.peek()[1],))
        return node

    def comparison(self):
        node = self.concat()
        while True:
            op = self.accept_op("=", "<>", "<", ">", "<=", ">=")
            if not op:
                return node
            node = ("bin", op, node, self.concat())

    def concat(self):
        node = self.additive()
        while self.accept_op("&"):
            node = ("bin", "&", node, self.additive())
        return node

    def additive(self):
        node = self.term()
        while True:
            op = self.accept_op("+", "-")
            if not op:
                return node
            node = ("bin", op, node, self.term())

    def term(self):
        node = self.power()
        while True:
            op = self.accept_op("*", "/")
            if not op:
                return node
            node = ("bin", op, node, self.power())

    def power(self):
        node = self.percent()
        while self.accept_op("^"):
            node = ("bin", "^", node, self.percent())
        return node

    def percent(self):
        node = self.unary()
        while self.accept_op("%"):
            node = ("pct", node)
        return node

    def unary(self):
        op = self.accept_op("-", "+")
        if op:
            operand = self.unary()
            return ("neg", operand) if op == "-" else ("pos", operand)
        return self.primary()

    def primary(self):
        kind, val = self.next()
        if kind is None:
            raise FormulaSyntaxError("unexpected end of formula")
        if kind == "number":
            return ("num", float(val))
        if kind == "string":
            return ("str", val[1:-1].replace('""', '"'))
        if kind == "ref":
            return self._ref(val)
        if kind == "name":
            k2, v2 = self.peek()
            if k2 == "op" and v2 == "(":
                self.i += 1
                args = []
                if not self.accept_op(")"):
                    while True:
                        k3, v3 = self.peek()
                        if k3 == "op" and v3 in (",", ")"):
                            args.append(("empty",))
                        else:
                            args.append(self.comparison())
                        if self.accept_op(")"):
                            break
                        self.expect_op(",")
                return ("call", val, args)
            up = val.upper()
            if up == "TRUE":
                return ("bool", True)
            if up == "FALSE":
                return ("bool", False)
            raise FormulaSyntaxError("unknown name %r" % val)
        if kind == "op" and val == "(":
            node = self.comparison()
            self.expect_op(")")
            return node
        raise FormulaSyntaxError("unexpected token %r" % val)

    def _ref(self, text):
        sheet = None
        if "!" in text:
            sheet, text = text.rsplit("!", 1)
            if sheet.startswith("'"):
                sheet = sheet[1:-1].replace("''", "'")
        if ":" in text:
            a, b = text.split(":", 1)
            c1, r1 = _parse_coord(a)
            c2, r2 = _parse_coord(b)
            return ("range", sheet, min(c1, c2), min(r1, r2),
                    max(c1, c2), max(r1, r2))
        c, r = _parse_coord(text)
        return ("cell", sheet, c, r)


def parse_formula(text):
    return Parser(tokenize(strip_formula(text))).parse()


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

SUPPORTED_FUNCTIONS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
                       "ABS", "ROUND", "INT", "MOD", "IF")


def find_unsupported(node):
    """Return the first unsupported function name (original case) or None."""
    if node[0] == "call":
        if node[1].upper() not in SUPPORTED_FUNCTIONS:
            return node[1]
        for a in node[2]:
            r = find_unsupported(a)
            if r:
                return r
    elif node[0] == "bin":
        return find_unsupported(node[2]) or find_unsupported(node[3])
    elif node[0] in ("neg", "pos", "pct"):
        return find_unsupported(node[1])
    return None


def formula_text(value):
    """Return formula string if a raw cell value is a formula, else None."""
    if value is None:
        return None
    text = getattr(value, "text", None)  # ArrayFormula
    if isinstance(text, str):
        return text if text.startswith("=") else "=" + text
    if isinstance(value, str) and value.startswith("=") and len(value) > 1:
        return value
    return None


class RangeValue(object):
    def __init__(self, values):
        self.values = values


def _to_num(v):
    """Coerce a scalar for arithmetic (raises _Propagate on failure)."""
    if isinstance(v, ErrorValue):
        raise _Propagate(v)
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
            raise _Propagate(VALUE)
    raise _Propagate(VALUE)


def _to_text(v):
    if isinstance(v, ErrorValue):
        raise _Propagate(v)
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        f = float(v)
        if f == int(f) and abs(f) < 1e15:
            return str(int(f))
        return repr(f)
    return str(v)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _compare(op, a, b):
    if isinstance(a, ErrorValue):
        raise _Propagate(a)
    if isinstance(b, ErrorValue):
        raise _Propagate(b)

    def rank(v):
        if v is None:
            return None
        if isinstance(v, bool):
            return 2
        if _is_number(v):
            return 0
        return 1

    # Empty cells take the type of the other operand.
    if a is None:
        a = "" if isinstance(b, str) else (False if isinstance(b, bool) else 0.0)
    if b is None:
        b = "" if isinstance(a, str) else (False if isinstance(a, bool) else 0.0)
    ra, rb = rank(a), rank(b)
    if ra != rb:
        ka, kb = ra, rb
    elif ra == 1:
        ka, kb = a.lower(), b.lower()
    else:
        ka, kb = float(a), float(b)
    if op == "=":
        r = ka == kb
    elif op == "<>":
        r = ka != kb
    elif op == "<":
        r = ka < kb
    elif op == ">":
        r = ka > kb
    elif op == "<=":
        r = ka <= kb
    else:
        r = ka >= kb
    return 1.0 if r else 0.0


class Evaluator(object):
    """Evaluate formulas against a workbook of raw (formula) cell values."""

    def __init__(self, workbook, default_sheet, overrides=None):
        self.wb = workbook
        self.sheet = default_sheet
        self.cache = {}
        self.stack = []
        self.overrides = overrides or {}

    # -- cell access --------------------------------------------------------
    def _ws(self, sheet):
        name = sheet or self.sheet
        if self.wb is None or name not in self.wb.sheetnames:
            return None
        return self.wb[name]

    def cell_value(self, sheet, col, row):
        sheet = sheet or self.sheet
        key = (sheet, col, row)
        if key in self.overrides:
            return self.overrides[key]
        if key in self.cache:
            return self.cache[key]
        ws = self._ws(sheet)
        if ws is None:
            return None
        raw = ws.cell(row=row, column=col).value
        ftext = formula_text(raw)
        if ftext is None:
            return raw
        label = "%s!%s%d" % (sheet, index_to_col(col), row)
        if key in self.stack:
            raise CircularReferenceError(label)
        self.stack.append(key)
        try:
            result = self.evaluate_text(ftext, label)
        finally:
            self.stack.pop()
        self.cache[key] = result
        return result

    def evaluate_cell(self, coord_col, coord_row):
        return self.cell_value(self.sheet, coord_col, coord_row)

    def evaluate_text(self, text, label):
        node = parse_formula(text)
        bad = find_unsupported(node)
        if bad:
            raise UnsupportedFunctionError(bad, label)
        try:
            return self.ev(node)
        except _Propagate as p:
            return p.err
        except UnsupportedFunctionError as e:
            if e.cell is None:
                e.cell = label
            raise

    def evaluate_formula_at(self, sheet, col, row, text):
        """Evaluate `text` as if it were the formula in sheet!col row."""
        key = (sheet, col, row)
        label = "%s!%s%d" % (sheet, index_to_col(col), row)
        self.stack.append(key)
        try:
            return self.evaluate_text(text, label)
        finally:
            self.stack.pop()

    # -- node evaluation ----------------------------------------------------
    def ev(self, node):
        t = node[0]
        if t == "num":
            return node[1]
        if t == "str":
            return node[1]
        if t == "bool":
            return node[1]
        if t == "empty":
            return None
        if t == "cell":
            return self.cell_value(node[1], node[2], node[3])
        if t == "range":
            return RangeValue(self._range_values(node))
        if t == "neg":
            return -_to_num(self.scalar(node[1]))
        if t == "pos":
            return self.scalar(node[1])
        if t == "pct":
            return _to_num(self.scalar(node[1])) / 100.0
        if t == "bin":
            return self._binary(node[1], node[2], node[3])
        if t == "call":
            return self._call(node[1], node[2])
        raise FormulaSyntaxError("bad node")

    def _range_values(self, node):
        _, sheet, c1, r1, c2, r2 = node
        out = []
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                out.append(self.cell_value(sheet, c, r))
        return out

    def scalar(self, node):
        v = self.ev(node)
        if isinstance(v, RangeValue):
            if len(v.values) == 1:
                v = v.values[0]
            else:
                raise _Propagate(VALUE)
        if isinstance(v, ErrorValue):
            raise _Propagate(v)
        return v

    def _binary(self, op, ln, rn):
        a = self.scalar(ln)
        b = self.scalar(rn)
        if op in ("=", "<>", "<", ">", "<=", ">="):
            return _compare(op, a, b)
        if op == "&":
            return _to_text(a) + _to_text(b)
        x = _to_num(a)
        y = _to_num(b)
        if op == "+":
            return x + y
        if op == "-":
            return x - y
        if op == "*":
            return x * y
        if op == "/":
            if y == 0:
                raise _Propagate(DIV0)
            return x / y
        if op == "^":
            try:
                r = math.pow(x, y)
            except (ValueError, OverflowError, ZeroDivisionError):
                raise _Propagate(NUM)
            if isinstance(r, complex) or r != r:
                raise _Propagate(NUM)
            return r
        raise FormulaSyntaxError("bad operator %r" % op)

    # -- functions ----------------------------------------------------------
    def _numbers(self, args):
        """Collect numeric values for aggregate functions."""
        nums = []
        for a in args:
            v = self.ev(a)
            if isinstance(v, RangeValue):
                for item in v.values:
                    if isinstance(item, ErrorValue):
                        raise _Propagate(item)
                    if _is_number(item):
                        nums.append(float(item))
                continue
            if isinstance(v, ErrorValue):
                raise _Propagate(v)
            if a[0] == "cell":
                # Referenced cells: only true numbers count.
                if _is_number(v):
                    nums.append(float(v))
                continue
            if v is None:
                continue
            nums.append(_to_num(v))
        return nums

    def _count(self, args):
        n = 0
        for a in args:
            v = self.ev(a)
            if isinstance(v, RangeValue):
                n += sum(1 for item in v.values if _is_number(item))
                continue
            if a[0] == "cell":
                if _is_number(v):
                    n += 1
                continue
            if _is_number(v) or isinstance(v, bool):
                n += 1
            elif isinstance(v, str):
                try:
                    float(v.strip())
                    n += 1
                except ValueError:
                    pass
        return float(n)

    def _nargs(self, name, args, lo, hi):
        if len(args) < lo or len(args) > hi:
            raise FormulaSyntaxError("wrong number of arguments to %s" % name)

    def _call(self, name, args):
        up = name.upper()
        if up not in SUPPORTED_FUNCTIONS:
            raise UnsupportedFunctionError(name)
        if up == "SUM":
            self._nargs(name, args, 1, 255)
            return float(math.fsum(self._numbers(args)))
        if up == "AVERAGE":
            self._nargs(name, args, 1, 255)
            nums = self._numbers(args)
            if not nums:
                raise _Propagate(DIV0)
            return math.fsum(nums) / len(nums)
        if up == "MIN":
            self._nargs(name, args, 1, 255)
            nums = self._numbers(args)
            return min(nums) if nums else 0.0
        if up == "MAX":
            self._nargs(name, args, 1, 255)
            nums = self._numbers(args)
            return max(nums) if nums else 0.0
        if up == "COUNT":
            self._nargs(name, args, 1, 255)
            return self._count(args)
        if up == "COUNTIF":
            self._nargs(name, args, 2, 2)
            return self._countif(args[0], args[1])
        if up == "ABS":
            self._nargs(name, args, 1, 1)
            return abs(_to_num(self.scalar(args[0])))
        if up == "ROUND":
            self._nargs(name, args, 2, 2)
            x = _to_num(self.scalar(args[0]))
            places = int(math.trunc(_to_num(self.scalar(args[1]))))
            return _round_half_away(x, places)
        if up == "INT":
            self._nargs(name, args, 1, 1)
            return float(math.floor(_to_num(self.scalar(args[0]))))
        if up == "MOD":
            self._nargs(name, args, 2, 2)
            n = _to_num(self.scalar(args[0]))
            d = _to_num(self.scalar(args[1]))
            if d == 0:
                raise _Propagate(DIV0)
            return n - d * math.floor(n / d)
        if up == "IF":
            self._nargs(name, args, 2, 3)
            cond = self.scalar(args[0])
            if isinstance(cond, str):
                u = cond.strip().upper()
                if u == "TRUE":
                    truth = True
                elif u == "FALSE":
                    truth = False
                else:
                    raise _Propagate(VALUE)
            else:
                truth = _to_num(cond) != 0
            if truth:
                return self._if_branch(args[1])
            if len(args) < 3:
                return 0.0
            return self._if_branch(args[2])
        raise UnsupportedFunctionError(name)

    def _if_branch(self, node):
        if node[0] == "empty":
            return 0.0
        v = self.scalar(node)
        return 0.0 if v is None else v

    def _countif(self, range_node, crit_node):
        v = self.ev(range_node)
        if isinstance(v, RangeValue):
            values = v.values
        else:
            values = [v]
        crit = self.scalar(crit_node)
        pred = _criteria(crit)
        return float(sum(1 for item in values if pred(item)))


def _round_half_away(x, places):
    if x != x or x in (float("inf"), float("-inf")):
        return x
    d = Decimal(repr(x))
    q = Decimal(1).scaleb(-places)
    try:
        return float(d.quantize(q, rounding=ROUND_HALF_UP))
    except Exception:
        return x


def _wildcard_regex(text):
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "~" and i + 1 < len(text) and text[i + 1] in "*?~":
            out.append(re.escape(text[i + 1]))
            i += 2
            continue
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        else:
            out.append(re.escape(ch))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE | re.DOTALL)


def _criteria(crit):
    if isinstance(crit, bool):
        return lambda v: isinstance(v, bool) and v == crit
    if _is_number(crit):
        target = float(crit)
        return lambda v: _is_number(v) and float(v) == target
    if crit is None:
        crit = ""
    text = str(crit)
    op = "="
    for cand in ("<=", ">=", "<>", "<", ">", "="):
        if text.startswith(cand):
            op = cand
            text = text[len(cand):]
            break
    has_op = op != "=" or str(crit).startswith("=")
    num = None
    try:
        num = float(text.strip()) if text.strip() != "" else None
    except ValueError:
        num = None
    upper = text.upper()
    boolval = True if upper == "TRUE" else False if upper == "FALSE" else None

    if num is not None:
        def pred(v):
            if not _is_number(v):
                if op == "<>":
                    return True
                if isinstance(v, str) and op == "=":
                    try:
                        return float(v.strip()) == num
                    except ValueError:
                        return False
                return False
            x = float(v)
            return {"=": x == num, "<>": x != num, "<": x < num,
                    ">": x > num, "<=": x <= num, ">=": x >= num}[op]
        return pred

    if boolval is not None:
        def bpred(v):
            match = isinstance(v, bool) and v == boolval
            return (not match) if op == "<>" else (match if op == "=" else False)
        return bpred

    if text == "":
        if op == "=":
            if has_op:
                return lambda v: v is None
            return lambda v: v is None or v == ""
        if op == "<>":
            return lambda v: not (v is None or v == "")
        return lambda v: False

    if op in ("=", "<>"):
        rx = _wildcard_regex(text)

        def spred(v):
            m = isinstance(v, str) and rx.match(v) is not None
            return m if op == "=" else not m
        return spred

    low = text.lower()

    def cpred(v):
        if not isinstance(v, str):
            return False
        x = v.lower()
        return {"<": x < low, ">": x > low, "<=": x <= low, ">=": x >= low}[op]
    return cpred


# ===== Grading =====
formula = sys.modules[__name__]


class FatalError(Exception):
    """Expected fatal error with a user-facing message."""


class Context:
    def __init__(self, log=False, quiet=False):
        self.log_enabled = log
        self.quiet = quiet

    def warn(self, msg):
        if not self.quiet:
            sys.stderr.write("Warning: %s\n" % msg)

    def log(self, msg):
        if self.log_enabled:
            sys.stderr.write("LOG %s\n" % msg)


def format_number(value):
    value = float(value)
    rounded = round(value, 2)
    if rounded == int(rounded):
        return str(int(rounded))
    text = ("%.2f" % rounded).rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return text


def parse_coordinate(raw):
    """Validate an A1 reference; return normalized coordinate string."""
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    text = raw.strip()
    m = _COORD_RE.match(text)
    if not m:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    col_letters = m.group(1).upper()
    row = int(m.group(2))
    col = 0
    for ch in col_letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    if row < 1 or row > _MAX_ROW or col < 1 or col > _MAX_COL:
        raise ValueError("Invalid cell coordinate: %r" % (raw,))
    return "%s%d" % (col_letters, row)


def find_header_column(ws, candidates, case_sensitive=True):
    """Return 1-based column index of the leftmost header matching candidates."""
    if ws.max_row < 1:
        return None
    for row in ws.iter_rows(min_row=1, max_row=1):
        for cell in row:
            val = cell.value
            if not isinstance(val, str):
                continue
            v = val.strip()
            if case_sensitive:
                if v in candidates:
                    return cell.column
            else:
                if v.lower() in [c.lower() for c in candidates]:
                    return cell.column
    return None


def column_values(ws, col_idx):
    """Yield (row_number, value) for rows 2..max_row in a given column."""
    for r in range(2, ws.max_row + 1):
        yield r, ws.cell(row=r, column=col_idx).value


def is_blank(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def parse_annotation(text):
    """Return a dict describing the rule, or None if unusable."""
    import yaml

    if text is None or not str(text).strip():
        return None
    text = str(text)
    candidates = [text]
    # Excel notes often begin with an "Author:" line; try without it too.
    lines = text.splitlines()
    if len(lines) > 1:
        candidates.append("\n".join(lines[1:]))
    for cand in candidates:
        try:
            data = yaml.safe_load(cand)
        except Exception:
            continue
        rule = _extract_rule(data)
        if rule is not None:
            return rule
    return None


def _to_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    if value != value:  # NaN
        return None
    return value


def _extract_rule(data):
    if not isinstance(data, dict):
        return None
    rule = data.get("rule")
    if not isinstance(rule, dict):
        return None
    if "kind" not in rule or "points" not in rule:
        return None
    kind = rule.get("kind")
    if kind is None or isinstance(kind, (dict, list)):
        return None
    points = _to_number(rule.get("points"))
    if points is None:
        return None
    alternates = data.get("alternates")
    if alternates is None and "alternates" in rule:
        alternates = rule.get("alternates")
    scenarios = data.get("scenarios")
    if scenarios is None:
        scenarios = rule.get("scenarios")
    fail_template = data.get("fail-template")
    if fail_template is None:
        fail_template = rule.get("fail-template")
    return {
        "scenarios": scenarios,
        "fail_template": fail_template,
        "kind": str(kind),
        "points": points,
        "has_tolerance": "tolerance" in rule and rule.get("tolerance") is not None,
        "tolerance": rule.get("tolerance"),
        "has_mode": "mode" in rule and rule.get("mode") is not None,
        "mode": rule.get("mode"),
        "alternates": alternates,
        "has_depends": "depends" in rule and rule.get("depends") is not None,
        "depends": rule.get("depends"),
        "has_target": rule.get("target") is not None,
        "target": rule.get("target"),
    }


def _type_category(value):
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return type(value).__name__


def literal_match(expected, actual, tolerance=None):
    if _type_category(expected) != _type_category(actual):
        return False
    if tolerance is not None and _type_category(expected) == "number":
        return abs(float(expected) - float(actual)) <= tolerance
    return expected == actual


def get_sheet(wb, name):
    if name in wb.sheetnames:
        return wb[name]
    return None


def load_workbook(path, data_only):
    import openpyxl

    try:
        return openpyxl.load_workbook(path, data_only=data_only)
    except FileNotFoundError:
        raise FatalError("File not found: %s" % path)
    except Exception as exc:
        raise FatalError("Unable to read workbook %s: %s" % (path, exc))


class Reporter:
    """Collects report lines; optionally streams them to stdout."""

    def __init__(self, stream=False):
        self.stream = stream
        self.lines = []

    def emit(self, line):
        self.lines.append(line)
        if self.stream:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def text(self):
        return "".join(line + "\n" for line in self.lines)


def _resolve_tolerance(ctx, rule_id, parsed):
    if not parsed["has_tolerance"]:
        return None
    tol = _to_number(parsed["tolerance"])
    if tol is None:
        ctx.warn("Rule %s: invalid tolerance %r; ignoring tolerance"
                 % (rule_id, parsed["tolerance"]))
        return None
    if tol < 0:
        ctx.warn("Rule %s: negative tolerance %s; ignoring tolerance"
                 % (rule_id, format_number(tol)))
        return None
    return tol


def _resolve_mode(ctx, rule_id, parsed):
    if not parsed["has_mode"]:
        return "award"
    mode = parsed["mode"]
    if isinstance(mode, str) and mode.strip().lower() in ("award", "penalty"):
        return mode.strip().lower()
    ctx.warn("Rule %s: unrecognized mode %r; defaulting to 'award'"
             % (rule_id, mode))
    return "award"


def _alternate_list(ctx, rule_id, alternates):
    if alternates is None:
        return []
    if isinstance(alternates, (list, tuple)):
        return list(alternates)
    if isinstance(alternates, str):
        return [alternates]
    ctx.warn("Rule %s: 'alternates' is not a list; ignoring" % rule_id)
    return []


def _match_alternates(ctx, rule_id, key_ws, alternates, sub_value, tolerance):
    for alt in _alternate_list(ctx, rule_id, alternates):
        try:
            alt_coord = parse_coordinate(alt)
        except ValueError:
            ctx.warn("Rule %s: alternate cell reference %r could not be "
                     "found or resolved; skipping alternate" % (rule_id, alt))
            continue
        if key_ws is None:
            ctx.warn("Rule %s: alternate cell reference '%s' could not be "
                     "found or resolved (answer key sheet missing); "
                     "skipping alternate" % (rule_id, alt_coord))
            continue
        if literal_match(key_ws[alt_coord].value, sub_value, tolerance):
            return True
    return False


def _raw_formula(ws, coord):
    if ws is None:
        return None
    return formula.formula_text(ws[coord].value)


def _cell_label(sheet_name, coord):
    return "%s!%s" % (sheet_name, coord)


def _formula_warning(ctx, rule_id, sheet_name, coord, exc):
    where = _cell_label(sheet_name, coord)
    if isinstance(exc, formula.UnsupportedFunctionError):
        ctx.warn("Rule %s: unsupported function '%s' in cell %s; scoring 0"
                 % (rule_id, exc.name, exc.cell or where))
    elif isinstance(exc, formula.CircularReferenceError):
        ctx.warn("Rule %s: circular reference detected involving cell %s; "
                 "scoring 0" % (rule_id, exc.cell or where))
    else:
        ctx.warn("Rule %s: malformed formula in cell %s (%s); scoring 0"
                 % (rule_id, where, exc))


def _computed_match(expected, actual, tolerance):
    if isinstance(actual, formula.ErrorValue) or actual is None:
        return isinstance(expected, formula.ErrorValue) and expected == actual
    if isinstance(expected, bool):
        expected = 1.0 if expected else 0.0
    if isinstance(actual, bool):
        actual = 1.0 if actual else 0.0
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        diff = abs(float(expected) - float(actual))
        tol = tolerance if tolerance is not None else 0.0
        eps = 1e-9 * max(1.0, abs(float(expected)), abs(float(actual)))
        return diff <= tol + eps
    if isinstance(expected, str) and isinstance(actual, str):
        return expected == actual
    return False


def _key_cell_value(ctx, key_ws, key_fws, key_eval, sheet_name, coord):
    """Value of an answer-key cell; evaluates formulas lacking a cache."""
    value = key_ws[coord].value if key_ws is not None else None
    if value is None and key_fws is not None:
        ftext = _raw_formula(key_fws, coord)
        if ftext is not None:
            col, row = formula._parse_coord(coord)
            value = key_eval.cell_value(sheet_name, col, row)
    return value


def _grade_formula_rule(ctx, rule_id, kind, sheet_name, coord, key_ws,
                        key_fws, sub_fws, key_eval, sub_eval, key_value,
                        alternates, tolerance):
    """Return True (correct), False (incorrect) or None (error -> 0)."""
    sub_formula = _raw_formula(sub_fws, coord)
    if kind == "expression":
        key_formula = _raw_formula(key_fws, coord)
        if key_formula is None:
            ctx.warn("Rule %s: answer key cell %s has no formula for "
                     "'expression' rule; scoring 0"
                     % (rule_id, _cell_label(sheet_name, coord)))
            return None
        if sub_formula is None:
            return False
        norm_sub = formula.normalize_formula(sub_formula)
        if formula.normalize_formula(key_formula) == norm_sub:
            return True
        for alt in _alternate_list(ctx, rule_id, alternates):
            alt_coord = _resolve_alt(ctx, rule_id, alt, key_fws)
            if alt_coord is None:
                continue
            alt_formula = _raw_formula(key_fws, alt_coord)
            if alt_formula is None:
                continue
            if formula.normalize_formula(alt_formula) == norm_sub:
                return True
        return False

    # computed
    if sub_formula is None:
        return False
    col, row = formula._parse_coord(coord)
    try:
        actual = sub_eval.evaluate_formula_at(sheet_name, col, row,
                                              sub_formula)
    except formula.FormulaError as exc:
        _formula_warning(ctx, rule_id, sheet_name, coord, exc)
        return None
    except RecursionError:
        _formula_warning(ctx, rule_id, sheet_name, coord,
                         formula.FormulaSyntaxError("formula too deeply nested"))
        return None
    try:
        expected = _key_cell_value(ctx, key_ws, key_fws, key_eval,
                                   sheet_name, coord)
    except (formula.FormulaError, RecursionError):
        expected = key_value
    if _computed_match(expected, actual, tolerance):
        return True
    for alt in _alternate_list(ctx, rule_id, alternates):
        alt_coord = _resolve_alt(ctx, rule_id, alt, key_ws)
        if alt_coord is None:
            continue
        try:
            alt_val = _key_cell_value(ctx, key_ws, key_fws, key_eval,
                                      sheet_name, alt_coord)
        except (formula.FormulaError, RecursionError):
            continue
        if _computed_match(alt_val, actual, tolerance):
            return True
    return False


class _EvalFailed(Exception):
    pass


def _eval_at(ctx, rule_id, evaluator, sheet_name, coord, text):
    """Evaluate formula text at sheet!coord; warn and raise _EvalFailed."""
    col, row = formula._parse_coord(coord)
    try:
        return evaluator.evaluate_formula_at(sheet_name, col, row, text)
    except formula.FormulaError as exc:
        _formula_warning(ctx, rule_id, sheet_name, coord, exc)
    except RecursionError:
        _formula_warning(ctx, rule_id, sheet_name, coord,
                         formula.FormulaSyntaxError("formula too deeply nested"))
    raise _EvalFailed()


def _sub_display_value(ctx, rule_id, sheet_name, coord, sub_ws, sub_fws,
                       sub_eval):
    """Displayed value of a submission cell, evaluating formulas if needed."""
    value = sub_ws[coord].value if sub_ws is not None else None
    if value is None:
        ftext = _raw_formula(sub_fws, coord)
        if ftext is not None:
            value = _eval_at(ctx, rule_id, sub_eval, sheet_name, coord, ftext)
    return value


def _value_match(expected, actual, tolerance):
    """|expected - actual| <= tolerance for numbers, else exact equality."""
    if isinstance(expected, formula.ErrorValue) or \
            isinstance(actual, formula.ErrorValue):
        return expected == actual
    if formula._is_number(expected) and formula._is_number(actual):
        diff = abs(float(expected) - float(actual))
        tol = tolerance if tolerance is not None else 0.0
        eps = 1e-9 * max(1.0, abs(float(expected)), abs(float(actual)))
        return diff <= tol + eps
    if formula._is_number(expected) or formula._is_number(actual):
        return False
    return expected == actual


def _is_truthy(value):
    if isinstance(value, bool):
        return value
    if formula._is_number(value):
        return float(value) != 0
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes")
    return False


def _grade_new_rule(ctx, rule_id, kind, sheet_name, coord, key_ws, key_fws,
                    sub_ws, sub_fws, key_eval, sub_eval, parsed, tolerance):
    """Return True (correct), False (incorrect) or None (error -> 0)."""
    alternates = parsed["alternates"]

    if kind == "boolean":
        try:
            value = _sub_display_value(ctx, rule_id, sheet_name, coord,
                                       sub_ws, sub_fws, sub_eval)
        except _EvalFailed:
            return False
        return _is_truthy(value)

    if kind == "result":
        raw_target = parsed["target"]
        try:
            target = parse_coordinate(raw_target)
        except ValueError:
            ctx.warn("Rule %s: target cell %r is not a valid cell reference; "
                     "scoring 0" % (rule_id, raw_target))
            return None
        if key_ws is None or (key_ws[target].value is None
                              and _raw_formula(key_fws, target) is None):
            ctx.warn("Rule %s: target cell '%s' does not exist in the answer "
                     "key; scoring 0" % (rule_id, target))
            return None
        try:
            actual = _sub_display_value(ctx, rule_id, sheet_name, coord,
                                        sub_ws, sub_fws, sub_eval)
        except _EvalFailed:
            return None
        try:
            expected = _key_cell_value(ctx, key_ws, key_fws, key_eval,
                                       sheet_name, target)
        except (formula.FormulaError, RecursionError):
            expected = key_ws[target].value
        if _value_match(expected, actual, tolerance):
            return True
        for alt in _alternate_list(ctx, rule_id, alternates):
            alt_coord = _resolve_alt(ctx, rule_id, alt, key_ws)
            if alt_coord is None:
                continue
            try:
                alt_val = _key_cell_value(ctx, key_ws, key_fws, key_eval,
                                          sheet_name, alt_coord)
            except (formula.FormulaError, RecursionError):
                continue
            if _value_match(alt_val, actual, tolerance):
                return True
        return False

    # reference / reference_expr
    key_formula = _raw_formula(key_fws, coord)
    if key_formula is None:
        ctx.warn("Rule %s: answer key cell %s has no formula for '%s' rule; "
                 "scoring 0" % (rule_id, _cell_label(sheet_name, coord), kind))
        return None
    sub_formula = _raw_formula(sub_fws, coord)
    if kind == "reference_expr" and sub_formula is None:
        return False
    try:
        if sub_formula is not None:
            actual = _eval_at(ctx, rule_id, sub_eval, sheet_name, coord,
                              sub_formula)
        else:
            actual = sub_ws[coord].value if sub_ws is not None else None
    except _EvalFailed:
        return None

    def matches(expected):
        if expected is None:
            expected = 0.0
        a = 0.0 if actual is None and formula._is_number(expected) \
            and sub_formula is not None else actual
        return _value_match(expected, a, tolerance)

    eval_failed = False
    try:
        expected = _eval_at(ctx, rule_id, sub_eval, sheet_name, coord,
                            key_formula)
        if matches(expected):
            return True
    except _EvalFailed:
        eval_failed = True
    for alt in _alternate_list(ctx, rule_id, alternates):
        alt_coord = _resolve_alt(ctx, rule_id, alt, key_fws)
        if alt_coord is None:
            continue
        alt_formula = _raw_formula(key_fws, alt_coord)
        if alt_formula is None:
            ctx.warn("Rule %s: alternate cell %s has no formula; skipping "
                     "alternate" % (rule_id, _cell_label(sheet_name, alt_coord)))
            continue
        try:
            expected = _eval_at(ctx, rule_id, sub_eval, sheet_name, coord,
                                alt_formula)
        except _EvalFailed:
            eval_failed = True
            continue
        if matches(expected):
            return True
    return None if eval_failed else False


def _resolve_alt(ctx, rule_id, alt, ws):
    try:
        alt_coord = parse_coordinate(alt)
    except ValueError:
        ctx.warn("Rule %s: alternate cell reference %r could not be "
                 "found or resolved; skipping alternate" % (rule_id, alt))
        return None
    if ws is None:
        ctx.warn("Rule %s: alternate cell reference '%s' could not be "
                 "found or resolved (answer key sheet missing); "
                 "skipping alternate" % (rule_id, alt_coord))
        return None
    return alt_coord


def parse_flags(ctx, rule_id, raw):
    """Return the set of recognized flag letters (upper-case)."""
    if raw is None or isinstance(raw, bool):
        return set()
    text = str(raw).strip()
    if not text:
        return set()
    if text.lower() == "manual":
        return {"M"}
    found = set()
    unknown = []
    for ch in text:
        up = ch.upper()
        if up in ("F", "C", "M"):
            found.add(up)
        elif not ch.isspace():
            unknown.append(ch)
    if unknown:
        ctx.warn("Rule %s: unrecognized flag(s) '%s' in %r; ignoring"
                 % (rule_id, "".join(unknown), text))
    return found


def _unmet_dependency(ctx, rule_id, parsed, outcomes):
    """Return the first unmet dependency coordinate, or None."""
    if not parsed.get("has_depends"):
        return None
    deps = parsed["depends"]
    if isinstance(deps, (str, int, float)):
        deps = [deps]
    elif not isinstance(deps, (list, tuple)):
        ctx.warn("Rule %s: 'depends' is not a list; ignoring" % rule_id)
        return None
    for dep in deps:
        try:
            dep_coord = parse_coordinate(dep)
        except ValueError:
            ctx.warn("Rule %s: dependency %r does not reference a cell on "
                     "the current sheet; treating as unmet" % (rule_id, dep))
            return str(dep).strip()
        if outcomes.get(dep_coord) != "CORRECT":
            return dep_coord
    return None


# ===== Check mode / feedback helpers =====

_PLACEHOLDER_RE = re.compile(
    r"\$(?:(?P<word>expected|actual)"
    r"|(?:(?:'(?P<qsheet>(?:[^']|'')+)'|(?P<sheet>[A-Za-z_][A-Za-z0-9_.]*))!)?"
    r"(?P<cell>[A-Za-z]{1,3}[0-9]+))(?![A-Za-z0-9_])")


def render_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return format_number(value)
    if isinstance(value, formula.ErrorValue):
        return value.code
    return str(value)


def _quiet_display(ws, fws, wb, sheet_name, coord):
    """Displayed value of a cell without emitting warnings."""
    value = ws[coord].value if ws is not None else None
    if value is None and fws is not None:
        ftext = _raw_formula(fws, coord)
        if ftext is not None:
            col, row = formula._parse_coord(coord)
            try:
                value = formula.Evaluator(wb, sheet_name).evaluate_formula_at(
                    sheet_name, col, row, ftext)
            except (formula.FormulaError, RecursionError):
                value = None
    return value


def render_template(ctx, rule_id, template, sheet_name, sub_wb, sub_fwb,
                    expected, actual):
    """Single-pass substitution of $expected, $actual and $<CellRef>."""
    text = str(template)

    def sub(m):
        word = m.group("word")
        if word == "expected":
            return render_value(expected)
        if word == "actual":
            return render_value(actual)
        sheet = m.group("sheet")
        if m.group("qsheet") is not None:
            sheet = m.group("qsheet").replace("''", "'")
        sheet = sheet or sheet_name
        cell = m.group("cell").upper()
        try:
            col, row = formula._parse_coord(cell)
        except formula.FormulaError:
            return m.group(0)
        ws = get_sheet(sub_wb, sheet) if sub_wb is not None else None
        if ws is None:
            ctx.warn("Rule %s: placeholder '%s' references a cell that does "
                     "not exist in the submission (sheet '%s' missing); "
                     "substituting empty string"
                     % (rule_id, m.group(0), sheet))
            return ""
        fws = get_sheet(sub_fwb, sheet) if sub_fwb is not None else None
        if row > ws.max_row or col > ws.max_column:
            fmax_r = fws.max_row if fws is not None else 0
            fmax_c = fws.max_column if fws is not None else 0
            if row > fmax_r or col > fmax_c:
                ctx.warn("Rule %s: placeholder '%s' references a cell that "
                         "does not exist in the submission; substituting "
                         "empty string" % (rule_id, m.group(0)))
                return ""
        return render_value(_quiet_display(ws, fws, sub_fwb, sheet, cell))

    return _PLACEHOLDER_RE.sub(sub, text)


def _scenario_cases(ctx, rule_id, parsed):
    """Return list of valid (name, case-dict) in definition order."""
    scen = parsed.get("scenarios")
    if not isinstance(scen, dict):
        ctx.warn("Rule %s: 'scenario' rule has no valid 'scenarios' mapping; "
                 "scoring 0" % rule_id)
        return []
    cases = []
    for name, case in scen.items():
        name = render_value(name) if not isinstance(name, str) else name
        if not isinstance(case, dict) or "input" not in case \
                or "output" not in case:
            ctx.warn("Rule %s: scenario case '%s' is missing 'input' or "
                     "'output'; skipping case" % (rule_id, name))
            continue
        cases.append((name, case))
    if not cases and isinstance(scen, dict):
        ctx.warn("Rule %s: no valid scenario cases; scoring 0" % rule_id)
    return cases


def _scenario_match(expected, actual, tolerance):
    if isinstance(expected, bool):
        expected = 1.0 if expected else 0.0
    if isinstance(actual, bool):
        actual = 1.0 if actual else 0.0
    if actual is None:
        if formula._is_number(expected):
            actual = 0.0
        elif isinstance(expected, str):
            actual = ""
    if expected is None:
        expected = "" if isinstance(actual, str) else 0.0
    return _value_match(expected, actual, tolerance)


def _scenario_overrides(ctx, rule_id, case_name, inputs, sheet_name):
    overrides = {}
    if not isinstance(inputs, dict):
        ctx.warn("Rule %s: scenario case '%s' input is not a mapping; "
                 "ignoring input" % (rule_id, case_name))
        return overrides
    for ref, val in inputs.items():
        text = str(ref).strip()
        sheet = sheet_name
        if "!" in text:
            sheet, text = text.rsplit("!", 1)
            if sheet.startswith("'") and sheet.endswith("'") and len(sheet) > 1:
                sheet = sheet[1:-1].replace("''", "'")
        try:
            col, row = formula._parse_coord(text.replace("$", ""))
        except formula.FormulaError:
            ctx.warn("Rule %s: scenario case '%s' input %r is not a valid "
                     "cell reference; ignoring" % (rule_id, case_name, ref))
            continue
        overrides[(sheet, col, row)] = val
    return overrides


def grade_scenario(ctx, rule_id, sheet_name, coord, key_fws, sub_fwb, sub_fws,
                   cases, tolerance):
    """Return list of (name, correct, expected, actual, case) per case."""
    results = []
    key_formula = _raw_formula(key_fws, coord)
    if key_formula is None:
        ctx.warn("Rule %s: answer key cell %s has no formula for 'scenario' "
                 "rule; scoring 0" % (rule_id, _cell_label(sheet_name, coord)))
        for name, case in cases:
            results.append((name, False, case.get("output"), None, case))
        return results
    sub_formula = _raw_formula(sub_fws, coord)
    col, row = formula._parse_coord(coord)
    for name, case in cases:
        expected = case.get("output")
        if sub_formula is None:
            results.append((name, False, expected, None, case))
            continue
        tol = tolerance
        if case.get("tolerance") is not None:
            t = _to_number(case.get("tolerance"))
            if t is None or t < 0:
                ctx.warn("Rule %s: scenario case '%s' has invalid tolerance "
                         "%r; ignoring" % (rule_id, name, case.get("tolerance")))
            else:
                tol = t
        overrides = _scenario_overrides(ctx, rule_id, name, case.get("input"),
                                        sheet_name)
        ev = formula.Evaluator(sub_fwb, sheet_name, overrides)
        try:
            actual = ev.evaluate_formula_at(sheet_name, col, row, sub_formula)
        except formula.FormulaError as exc:
            _formula_warning(ctx, rule_id, sheet_name, coord, exc)
            results.append((name, False, expected, None, case))
            continue
        except RecursionError:
            _formula_warning(ctx, rule_id, sheet_name, coord,
                             formula.FormulaSyntaxError("formula too deeply nested"))
            results.append((name, False, expected, None, case))
            continue
        results.append((name, _scenario_match(expected, actual, tol),
                        expected, actual, case))
    return results


def _checklist_col(ws, header):
    col = find_header_column(ws, (header,))
    if col is None:
        col = find_header_column(ws, (header,), case_sensitive=False)
    return col


def _expected_outcome(ctx, rule_id, raw):
    if is_blank(raw):
        return "pass"
    text = str(raw).strip().lower()
    if text in ("pass", "fail"):
        return text
    ctx.warn("Rule %s: unrecognized expected-outcome %r; defaulting to 'pass'"
             % (rule_id, raw))
    return "pass"


def _expected_points(ctx, rule_id, raw):
    if is_blank(raw):
        return None
    val = _to_number(raw)
    if val is None:
        ctx.warn("Rule %s: non-numeric expected-points %r; ignoring"
                 % (rule_id, raw))
    return val


def _check_result(base_pass, expected_outcome, expected_points, got):
    result = base_pass if expected_outcome == "pass" else not base_pass
    if expected_points is not None and float(got) != float(expected_points):
        result = False
    return result


def _rule_values(kind, parsed, sheet_name, coord, key_ws, key_fws, key_fwb,
                 sub_ws, sub_fws, sub_fwb):
    """(expected, actual) display values used for $expected / $actual."""
    target = coord
    if kind == "result":
        try:
            target = parse_coordinate(parsed["target"])
        except ValueError:
            target = None
    expected = None
    if target is not None and key_ws is not None:
        expected = _quiet_display(key_ws, key_fws, key_fwb, sheet_name, target)
    actual = None
    if sub_ws is not None or sub_fws is not None:
        actual = _quiet_display(sub_ws, sub_fws, sub_fwb, sheet_name, coord)
    return expected, actual


def grade_sheet(ctx, key_wb, sub_wb, sheet_name, reporter, key_fwb=None,
                sub_fwb=None, min_score=None, threshold_message=None,
                check_mode=False):
    """Return dict with grading results, or None if the sheet was skipped."""
    checklist_name = sheet_name + CHECKLIST_SUFFIX
    checklist = get_sheet(key_wb, checklist_name)
    if checklist is None:
        ctx.warn("Missing checklist sheet '%s'; skipping sheet '%s'"
                 % (checklist_name, sheet_name))
        return None

    id_col = find_header_column(checklist, CHECKLIST_ID_HEADERS)
    if id_col is None:
        id_col = find_header_column(checklist, CHECKLIST_ID_HEADERS,
                                    case_sensitive=False)
    if id_col is None:
        ctx.warn("Checklist sheet '%s' has no cell-reference column; "
                 "skipping sheet '%s'" % (checklist_name, sheet_name))
        return None
    flags_col = _checklist_col(checklist, "flags")
    name_col = _checklist_col(checklist, "check-name")
    outcome_col = _checklist_col(checklist, "expected-outcome")
    msg_col = _checklist_col(checklist, "fail-message")
    points_col = _checklist_col(checklist, "expected-points")

    key_ws = get_sheet(key_wb, sheet_name)
    sub_ws = get_sheet(sub_wb, sheet_name)
    key_fws = get_sheet(key_fwb, sheet_name) if key_fwb is not None else None
    sub_fws = get_sheet(sub_fwb, sheet_name) if sub_fwb is not None else None
    sub_eval = formula.Evaluator(sub_fwb, sheet_name)
    key_eval = formula.Evaluator(key_fwb, sheet_name)
    if key_ws is None:
        ctx.warn("Answer key has no sheet '%s'" % sheet_name)
    if sub_ws is None:
        ctx.warn("Submission has no sheet '%s'" % sheet_name)

    if not check_mode:
        reporter.emit("Sheet '%s':" % sheet_name)
    earned = 0
    max_score = 0
    halted = False
    outcomes = {}
    pending = []
    checks = []  # (name, passed, feedback-or-None)
    check_cells = []  # (coord, concealed) parallel to checks
    html_rows = []  # normal-mode rows for the HTML report
    cur = {"coord": None, "concealed": False}

    def add_check(entry):
        checks.append(entry)
        check_cells.append((cur["coord"], cur["concealed"]))

    def html_row(outcome, got, possible):
        html_rows.append({"coord": cur["coord"],
                          "concealed": cur["concealed"],
                          "outcome": outcome, "earned": got,
                          "possible": possible, "feedback": []})

    def html_feedback(text):
        if html_rows:
            html_rows[-1]["feedback"].append(text)

    def emit(line):
        if check_mode:
            return
        if min_score is None:
            reporter.emit(line)
        else:
            pending.append(line)

    def cell(row_num, col):
        if col is None:
            return None
        return checklist.cell(row=row_num, column=col).value

    def render(template, expected, actual):
        return render_template(ctx, rule_id, template, sheet_name, sub_wb,
                               sub_fwb, expected, actual)

    for row_num, raw_id in column_values(checklist, id_col):
        if is_blank(raw_id):
            continue
        coord = parse_coordinate(raw_id)
        rule_id = "%s.%s" % (sheet_name, coord)

        flag_set = parse_flags(ctx, rule_id, cell(row_num, flags_col))
        if "M" in flag_set:
            continue
        concealed = "C" in flag_set
        fatal = "F" in flag_set
        label = "[concealed]" if concealed else coord
        cur["coord"] = coord
        cur["concealed"] = concealed

        comment_text = None
        key_value = None
        if key_ws is not None:
            key_cell = key_ws[coord]
            key_value = key_cell.value
            if key_cell.comment is not None:
                comment_text = key_cell.comment.text
        parsed = parse_annotation(comment_text)
        if parsed is None:
            ctx.warn("Rule %s: missing or invalid annotation; skipping"
                     % rule_id)
            continue
        kind = parsed["kind"]
        points = parsed["points"]
        kind_norm = kind.strip()
        if kind_norm not in SUPPORTED_KINDS:
            ctx.warn("Rule %s: unknown rule kind '%s'; skipping"
                     % (rule_id, kind))
            continue

        if kind_norm == "result" and not parsed["has_target"]:
            ctx.warn("Rule %s: 'result' rule has no rule.target; skipping"
                     % rule_id)
            continue

        # Check-mode configuration.
        check_name = None
        exp_outcome = "pass"
        exp_points = None
        fail_message = None
        if check_mode:
            raw_name = cell(row_num, name_col)
            if not is_blank(raw_name):
                check_name = render_value(raw_name).strip() \
                    if not isinstance(raw_name, str) else raw_name.strip()
            exp_outcome = _expected_outcome(ctx, rule_id,
                                            cell(row_num, outcome_col))
            exp_points = _expected_points(ctx, rule_id,
                                          cell(row_num, points_col))
            raw_msg = cell(row_num, msg_col)
            if not is_blank(raw_msg):
                fail_message = str(raw_msg)
        if check_name is None:
            check_name = "%s.%s" % (sheet_name, coord)
        template = parsed.get("fail_template")
        if template is not None and not isinstance(template, str):
            template = render_value(template)

        cases = None
        if kind_norm == "scenario":
            cases = _scenario_cases(ctx, rule_id, parsed)

        def add_ungraded_checks(got_value=0):
            if cases is None:
                add_check((check_name,
                               _check_result(False, exp_outcome, exp_points,
                                             got_value), None, None, None))
            else:
                for cname, case in cases:
                    add_check(("%s.%s" % (check_name, cname),
                                   _check_result(False, exp_outcome,
                                                 exp_points, got_value),
                                   None, None, None))

        if halted:
            max_score += abs(points)
            ctx.log("%s: %s SKIPPED" % (rule_id, kind_norm))
            emit("  [SKIPPED] %s %s: 0 / %s"
                 % (coord, label, format_number(abs(points))))
            html_row("SKIPPED", 0, abs(points))
            if template is not None:
                fb = render(template, None, None)
                emit("    Feedback: %s" % fb)
                html_feedback(fb)
            outcomes[coord] = "SKIPPED"
            add_ungraded_checks()
            continue

        unmet = _unmet_dependency(ctx, rule_id, parsed, outcomes)
        if unmet is not None:
            max_score += abs(points)
            ctx.log("%s: %s PREREQ (requires %s)"
                    % (rule_id, kind_norm, unmet))
            emit("  [PREREQ] %s %s: 0 / %s (requires %s)"
                 % (coord, label, format_number(abs(points)), unmet))
            html_row("PREREQ", 0, abs(points))
            if template is not None:
                fb = render(template, None, None)
                emit("    Feedback: %s" % fb)
                html_feedback(fb)
            outcomes[coord] = "PREREQ"
            add_ungraded_checks()
            continue

        tolerance = _resolve_tolerance(ctx, rule_id, parsed)
        mode = _resolve_mode(ctx, rule_id, parsed)

        if kind_norm == "scenario":
            results = grade_scenario(ctx, rule_id, sheet_name, coord, key_fws,
                                     sub_fwb, sub_fws, cases, tolerance)
            n = len(results)
            share = (abs(points) / float(n)) if n else 0
            got_total = 0
            feedback_lines = []
            for cname, ok, exp_v, act_v, case in results:
                if mode == "penalty":
                    cgot = 0 if ok else -share
                else:
                    cgot = (points / float(n)) if ok else 0
                got_total += cgot
                ctemplate = case.get("fail-template", template)
                if ctemplate is not None and not isinstance(ctemplate, str):
                    ctemplate = render_value(ctemplate)
                check_ok = _check_result(ok, exp_outcome, exp_points, cgot)
                add_check(("%s.%s" % (check_name, cname), check_ok,
                               fail_message, ctemplate, (exp_v, act_v)))
                if not ok and ctemplate is not None and not check_mode:
                    feedback_lines.append(render(ctemplate, exp_v, act_v))
            all_ok = n > 0 and all(r[1] for r in results)
            if mode == "penalty":
                possible = abs(points)
            else:
                possible = points
                max_score += points
            got = got_total
            earned += got
            outcome = "CORRECT" if all_ok else "INCORRECT"
            outcomes[coord] = outcome
            ctx.log("%s: %s %s" % (rule_id, kind_norm, outcome))
            emit("  [%s] %s %s: %s / %s"
                 % (outcome, coord, label, format_number(got),
                    format_number(possible)))
            html_row(outcome, got, possible)
            for fb in feedback_lines:
                emit("    Feedback: %s" % fb)
                html_feedback(fb)
            if fatal and outcome != "CORRECT":
                halted = True
            continue

        failed = False
        if kind_norm == "literal":
            sub_value = sub_ws[coord].value if sub_ws is not None else None
            correct = literal_match(key_value, sub_value, tolerance)
            if not correct and parsed["alternates"] is not None:
                correct = _match_alternates(ctx, rule_id, key_ws,
                                            parsed["alternates"], sub_value,
                                            tolerance)
        elif kind_norm in ("reference", "reference_expr", "result",
                           "boolean"):
            state = _grade_new_rule(
                ctx, rule_id, kind_norm, sheet_name, coord, key_ws, key_fws,
                sub_ws, sub_fws, key_eval, sub_eval, parsed, tolerance)
            correct = state is True
            failed = state is None
        else:
            state = _grade_formula_rule(
                ctx, rule_id, kind_norm, sheet_name, coord, key_ws, key_fws,
                sub_fws, key_eval, sub_eval, key_value, parsed["alternates"],
                tolerance)
            correct = state is True
            failed = state is None
        if mode == "penalty":
            possible = abs(points)
            got = 0 if (correct or failed) else -abs(points)
        else:
            possible = points
            max_score += points
            got = points if (correct and not failed) else 0
        earned += got
        outcome = "CORRECT" if (correct and not failed) else "INCORRECT"
        outcomes[coord] = outcome
        ctx.log("%s: %s %s" % (rule_id, kind_norm, outcome))
        emit("  [%s] %s %s: %s / %s"
             % (outcome, coord, label, format_number(got),
                format_number(possible)))
        html_row(outcome, got, possible)
        values = None
        if template is not None and (outcome != "CORRECT" or check_mode):
            values = _rule_values(kind_norm, parsed, sheet_name, coord,
                                  key_ws, key_fws, key_fwb, sub_ws, sub_fws,
                                  sub_fwb)
            if outcome != "CORRECT" and not check_mode:
                fb = render(template, *values)
                emit("    Feedback: %s" % fb)
                html_feedback(fb)
        add_check((check_name,
                       _check_result(outcome == "CORRECT", exp_outcome,
                                     exp_points, got),
                       fail_message, template, values))
        if fatal and outcome != "CORRECT":
            halted = True

    threshold_hit = min_score is not None and earned < min_score
    message = None
    if threshold_hit:
        earned = 0
        message = threshold_message
        if message is None or is_blank(message):
            message = "Minimum score not met."
        message = str(message).strip()

    if check_mode:
        passed = 0
        check_rows = []
        for (name, ok, fmsg, tmpl, values), (ccoord, cconc) in zip(
                checks, check_cells):
            reporter.emit("%s: %s" % ("PASS" if ok else "FAIL", name))
            row = {"coord": ccoord, "concealed": cconc, "name": name,
                   "result": "PASS" if ok else "FAIL", "message": None}
            check_rows.append(row)
            if ok:
                passed += 1
                continue
            if fmsg is not None:
                text = fmsg
            elif tmpl is not None:
                text = tmpl
            else:
                continue
            exp_v, act_v = values if values else (None, None)
            rendered = render_template(
                ctx, "%s" % name, text, sheet_name, sub_wb, sub_fwb,
                exp_v, act_v)
            row["message"] = rendered
            reporter.emit("    Feedback: %s" % rendered)
        if threshold_hit:
            passed = 0
            reporter.emit(message)
        reporter.emit("%s: %d / %d passed" % (sheet_name, passed, len(checks)))
        return {"earned": earned, "max": max_score, "passed": passed,
                "total": len(checks),
                "html": {"sheet": sheet_name, "check_mode": True,
                         "rows": check_rows,
                         "threshold": message if threshold_hit else None,
                         "passed": passed, "total": len(checks)}}

    if threshold_hit:
        reporter.emit("  %s" % message)
    else:
        for line in pending:
            reporter.emit(line)
    reporter.emit("Sheet '%s': %s / %s"
                  % (sheet_name, format_number(earned),
                     format_number(max_score)))
    reporter.emit("")
    return {"earned": earned, "max": max_score, "passed": 0,
            "total": len(checks),
            "html": {"sheet": sheet_name, "check_mode": False,
                     "rows": html_rows,
                     "threshold": message if threshold_hit else None,
                     "earned": earned, "max": max_score}}


def _h(text):
    return html_escape(str(text), quote=True)


def _html_cell_ref(coord, concealed):
    if concealed:
        return ('[concealed]<span class="hint" style="display:none">%s'
                '</span>' % _h(coord))
    return _h(coord)


def render_html(sections, check_mode, total_text):
    out = ["<!DOCTYPE html>",
           '<html lang="en">',
           "<head>",
           '<meta charset="utf-8">',
           "<title>sheeteval report</title>",
           "</head>",
           "<body>",
           "<h1>sheeteval report</h1>"]
    for sec in sections:
        out.append('<section class="sheet">')
        out.append("<h2>%s</h2>" % _h(sec["sheet"]))
        if sec["threshold"] is not None:
            out.append('<p class="threshold">%s</p>' % _h(sec["threshold"]))
        elif check_mode:
            out.append("<table>")
            out.append("<tr><th>Rule ID</th><th>Cell</th><th>Check Name</th>"
                       "<th>Result</th><th>Fail Message</th></tr>")
            for row in sec["rows"]:
                msg = row["message"]
                out.append(
                    '<tr><td>%s</td><td>%s</td><td>%s</td>'
                    '<td>%s</td><td>%s</td></tr>'
                    % (_h(row["coord"]),
                       _html_cell_ref(row["coord"], row["concealed"]),
                       _h(row["name"]), row["result"],
                       _h(msg) if msg is not None else ""))
            out.append("</table>")
        else:
            out.append("<table>")
            out.append("<tr><th>Rule ID</th><th>Cell</th><th>Outcome</th>"
                       "<th>Earned</th><th>Possible</th></tr>")
            for row in sec["rows"]:
                out.append(
                    "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
                    "<td>%s</td></tr>"
                    % (_h(row["coord"]),
                       _html_cell_ref(row["coord"], row["concealed"]),
                       row["outcome"], format_number(row["earned"]),
                       format_number(row["possible"])))
                for fb in row["feedback"]:
                    out.append('<tr class="feedback"><td colspan="5">%s'
                               '</td></tr>' % _h(fb))
            out.append("</table>")
        if check_mode:
            sub = "%s: %d / %d passed" % (sec["sheet"], sec["passed"],
                                          sec["total"])
        else:
            sub = "%s: %s / %s" % (sec["sheet"], format_number(sec["earned"]),
                                   format_number(sec["max"]))
        out.append('<p class="subtotal">%s</p>' % _h(sub))
        out.append("</section>")
    out.append('<p class="total">%s</p>' % _h(total_text))
    out.append("</body>")
    out.append("</html>")
    return "\n".join(out) + "\n"


def run(args, ctx):
    for path in (args.answer_key, args.submission):
        if not os.path.isfile(path):
            raise FatalError("File not found: %s" % path)

    key_wb = load_workbook(args.answer_key, data_only=True)
    sub_wb = load_workbook(args.submission, data_only=True)
    key_fwb = load_workbook(args.answer_key, data_only=False)
    sub_fwb = load_workbook(args.submission, data_only=False)

    manifest = get_sheet(key_wb, MANIFEST_SHEET)
    if manifest is None:
        raise FatalError("Answer key is missing the '%s' worksheet"
                         % MANIFEST_SHEET)
    name_col = find_header_column(manifest, MANIFEST_HEADERS)
    if name_col is None:
        raise FatalError("'%s' worksheet has no sheet-name column "
                         "(expected one of: %s)"
                         % (MANIFEST_SHEET, ", ".join(MANIFEST_HEADERS)))

    min_col = find_header_column(manifest, ("min-score",))
    if min_col is None:
        min_col = find_header_column(manifest, ("min-score",),
                                     case_sensitive=False)
    msg_col = find_header_column(manifest, ("threshold-message",))
    if msg_col is None:
        msg_col = find_header_column(manifest, ("threshold-message",),
                                     case_sensitive=False)

    check_mode = bool(getattr(args, "check_mode", False))
    reporter = Reporter(stream=args.detailed)
    total_earned = 0
    total_max = 0
    total_passed = 0
    total_checks = 0
    html_sections = []
    for row_num, raw_name in column_values(manifest, name_col):
        if is_blank(raw_name):
            continue
        min_score = None
        threshold_message = None
        if min_col is not None:
            raw_min = manifest.cell(row=row_num, column=min_col).value
            if not is_blank(raw_min):
                min_score = _to_number(raw_min)
                if min_score is None:
                    ctx.warn("Sheet '%s': non-numeric min-score %r; ignoring "
                             "threshold" % (str(raw_name).strip(), raw_min))
        if msg_col is not None:
            threshold_message = manifest.cell(row=row_num,
                                              column=msg_col).value
        sheet_name = str(raw_name).strip() if isinstance(raw_name, str) \
            else format_number(raw_name) if isinstance(raw_name, (int, float)) \
            else str(raw_name)
        result = grade_sheet(ctx, key_wb, sub_wb, sheet_name, reporter,
                             key_fwb, sub_fwb, min_score, threshold_message,
                             check_mode)
        if result is None:
            continue
        total_earned += result["earned"]
        total_max += result["max"]
        total_passed += result["passed"]
        total_checks += result["total"]
        html_sections.append(result["html"])

    if check_mode:
        summary = "Total: %d / %d passed" % (total_passed, total_checks)
        reporter.emit(summary)
        if not args.detailed:
            sys.stdout.write(summary + "\n")
            sys.stdout.flush()
        score_text = "%d" % total_passed
    else:
        reporter.emit("Total: %s / %s" % (format_number(total_earned),
                                          format_number(total_max)))
        sys.stdout.write("Assignment Score: %s / %s\n"
                         % (format_number(total_earned),
                            format_number(total_max)))
        sys.stdout.flush()
        score_text = format_number(total_earned)

    errors = []
    if args.report_file:
        try:
            with open(args.report_file, "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write(reporter.text())
        except OSError as exc:
            errors.append("Unable to write report file %s: %s"
                          % (args.report_file, exc))
    if args.score_file:
        try:
            with open(args.score_file, "w", encoding="utf-8") as fh:
                fh.write(score_text + "\n")
        except OSError as exc:
            errors.append("Unable to write score file %s: %s"
                          % (args.score_file, exc))
    if errors:
        for msg in errors[:-1]:
            sys.stderr.write("Error: %s\n" % msg)
        raise FatalError(errors[-1])
    html_file = getattr(args, "html_file", None)
    if html_file:
        if check_mode:
            total_text = "Total: %d / %d passed" % (total_passed, total_checks)
        else:
            total_text = "Total: %s / %s" % (format_number(total_earned),
                                             format_number(total_max))
        doc = render_html(html_sections, check_mode, total_text)
        try:
            with open(html_file, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(doc)
        except OSError as exc:
            raise FatalError("Unable to write HTML file %s: %s"
                             % (html_file, exc))
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="sheeteval",
                                description="Grade a spreadsheet submission.")
    p.add_argument("answer_key", metavar="<answer-key>")
    p.add_argument("submission", metavar="<submission>")
    p.add_argument("--score-file", dest="score_file", metavar="<path>")
    p.add_argument("--report-file", dest="report_file", metavar="<path>")
    p.add_argument("--html-file", dest="html_file", metavar="<path>")
    p.add_argument("--detailed", action="store_true")
    p.add_argument("--check-mode", "-C", dest="check_mode",
                   action="store_true")
    p.add_argument("--debug", "-d", action="store_true")
    p.add_argument("--log", "-l", action="store_true")
    p.add_argument("--quiet-warnings", dest="quiet_warnings",
                   action="store_true")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    ctx = Context(log=args.log, quiet=args.quiet_warnings)
    try:
        return run(args, ctx)
    except FatalError as exc:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        sys.stderr.write("Error: %s\n" % exc)
        return 1
    except Exception as exc:
        if args.debug:
            traceback.print_exc(file=sys.stderr)
        else:
            sys.stderr.write("Error: %s\n" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
