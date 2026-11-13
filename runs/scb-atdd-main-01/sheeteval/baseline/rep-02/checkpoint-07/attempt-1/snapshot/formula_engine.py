"""Small deterministic spreadsheet formula engine used by sheeteval."""
import math
import re
from decimal import Decimal, ROUND_HALF_UP

from openpyxl.utils.cell import column_index_from_string, get_column_letter

SUPPORTED_FUNCTIONS = ("SUM", "AVERAGE", "MIN", "MAX", "COUNT", "COUNTIF",
                       "ABS", "ROUND", "INT", "MOD", "IF")


class FormulaError(Exception):
    """Evaluation failure that must yield a warning and a score of 0."""

    def __init__(self, kind, message, name=None, cell=None):
        Exception.__init__(self, message)
        self.kind = kind          # 'unsupported', 'circular', 'malformed'
        self.name = name
        self.cell = cell


class ValueErr(Exception):
    """Spreadsheet-level error value (#DIV/0!, #VALUE!, ...)."""


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

_NUM_RE = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_NAME_RE = re.compile(r"[A-Za-z_\\][A-Za-z0-9_.]*")
_REF_RE = re.compile(r"\$?([A-Za-z]{1,3})\$?([0-9]+)$")
_DOLLAR_REF_RE = re.compile(r"\$?[A-Za-z]{1,3}\$?[0-9]+")
_OPS2 = ("<>", "<=", ">=")
_OPS1 = "+-*/^&=<>(),:%!"


class Tok:
    __slots__ = ("type", "value", "text")

    def __init__(self, type_, value, text):
        self.type = type_
        self.value = value
        self.text = text

    def __repr__(self):
        return "Tok(%s,%r)" % (self.type, self.value)


def _malformed(msg):
    return FormulaError("malformed", msg)


def tokenize(formula):
    s = formula.strip()
    if s.startswith("="):
        s = s[1:]
    toks = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == '"':
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise _malformed("unterminated string literal")
                if s[j] == '"':
                    if j + 1 < n and s[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(s[j])
                j += 1
            toks.append(Tok("str", "".join(buf), s[i:j + 1]))
            i = j + 1
            continue
        if c == "'":
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise _malformed("unterminated sheet name")
                if s[j] == "'":
                    if j + 1 < n and s[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(s[j])
                j += 1
            if j + 1 >= n or s[j + 1] != "!":
                raise _malformed("quoted name without sheet reference")
            toks.append(Tok("sheet", "".join(buf), s[i:j + 2]))
            i = j + 2
            continue
        if c.isdigit() or (c == "." and i + 1 < n and s[i + 1].isdigit()):
            m = _NUM_RE.match(s, i)
            # a bare row-style token like 1:1 is not supported; plain number
            toks.append(Tok("num", float(m.group(0)), m.group(0)))
            i = m.end()
            continue
        if c == "$":
            m = _DOLLAR_REF_RE.match(s, i)
            if not m:
                raise _malformed("unexpected '$'")
            toks.append(Tok("ref", _norm_ref(m.group(0)), m.group(0)))
            i = m.end()
            continue
        if c.isalpha() or c == "_" or c == "\\":
            m = _NAME_RE.match(s, i)
            word = m.group(0)
            j = m.end()
            # allow "A$1" style mixed reference
            if j < n and s[j] == "$":
                m2 = _DOLLAR_REF_RE.match(s, i)
                if m2 and m2.end() > j:
                    toks.append(Tok("ref", _norm_ref(m2.group(0)), m2.group(0)))
                    i = m2.end()
                    continue
            k = j
            while k < n and s[k] in " \t\r\n":
                k += 1
            if k < n and s[k] == "(":
                toks.append(Tok("func", word.upper(), word))
                i = j
                continue
            if j < n and s[j] == "!":
                toks.append(Tok("sheet", word, word + "!"))
                i = j + 1
                continue
            if _REF_RE.match(word):
                toks.append(Tok("ref", _norm_ref(word), word))
                i = j
                continue
            if word.upper() in ("TRUE", "FALSE"):
                toks.append(Tok("bool", word.upper() == "TRUE", word))
                i = j
                continue
            raise _malformed("unknown name '%s'" % word)
        if s.startswith(_OPS2, i):
            op = s[i:i + 2]
            toks.append(Tok("op", op, op))
            i += 2
            continue
        if c in _OPS1:
            toks.append(Tok("op", c, c))
            i += 1
            continue
        raise _malformed("unexpected character %r" % c)
    return toks


def _norm_ref(text):
    m = _REF_RE.match(text)
    if not m:
        raise _malformed("invalid reference '%s'" % text)
    col = m.group(1).upper()
    row = int(m.group(2))
    ci = column_index_from_string(col)
    if ci > 16384 or row < 1 or row > 1048576:
        raise _malformed("invalid reference '%s'" % text)
    return (ci, row)


def normalize_formula(formula):
    """Normalize a formula for textual comparison."""
    s = formula.strip()
    if s.startswith("="):
        s = s[1:]
    try:
        toks = tokenize(s)
    except FormulaError:
        return " ".join(s.lower().split())
    parts = []
    for t in toks:
        if t.type == "num":
            parts.append(t.text.lower())
        elif t.type == "str":
            parts.append(t.text.lower())
        else:
            parts.append(t.text.replace(" ", "").lower())
    return " ".join(parts)


# --------------------------------------------------------------------------
# Parser -> AST (tuples)
# --------------------------------------------------------------------------

_COMPARE = ("=", "<>", "<", ">", "<=", ">=")


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise _malformed("unexpected end of formula")
        self.pos += 1
        return t

    def is_op(self, *ops):
        t = self.peek()
        return t is not None and t.type == "op" and t.value in ops

    def expect_op(self, op):
        t = self.next()
        if t.type != "op" or t.value != op:
            raise _malformed("expected '%s'" % op)

    def parse(self):
        if not self.toks:
            raise _malformed("empty formula")
        node = self.comparison()
        if self.peek() is not None:
            raise _malformed("unexpected token '%s'" % self.peek().text)
        return node

    def comparison(self):
        node = self.concat()
        while self.is_op(*_COMPARE):
            op = self.next().value
            node = ("bin", op, node, self.concat())
        return node

    def concat(self):
        node = self.additive()
        while self.is_op("&"):
            self.next()
            node = ("bin", "&", node, self.additive())
        return node

    def additive(self):
        node = self.term()
        while self.is_op("+", "-"):
            op = self.next().value
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.power()
        while self.is_op("*", "/"):
            op = self.next().value
            node = ("bin", op, node, self.power())
        return node

    def power(self):
        node = self.unary()
        while self.is_op("^"):
            self.next()
            node = ("bin", "^", node, self.unary())
        return node

    def unary(self):
        if self.is_op("-"):
            self.next()
            return ("neg", self.unary())
        if self.is_op("+"):
            self.next()
            return self.unary()
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while self.is_op("%"):
            self.next()
            node = ("pct", node)
        return node

    def primary(self):
        t = self.next()
        if t.type == "num":
            return ("num", t.value)
        if t.type == "str":
            return ("str", t.value)
        if t.type == "bool":
            return ("bool", t.value)
        if t.type == "op" and t.value == "(":
            node = self.comparison()
            self.expect_op(")")
            return node
        if t.type == "sheet":
            r = self.next()
            if r.type != "ref":
                raise _malformed("expected cell reference after sheet name")
            return self.ref_or_range(t.value, r)
        if t.type == "ref":
            return self.ref_or_range(None, t)
        if t.type == "func":
            return self.call(t)
        raise _malformed("unexpected token '%s'" % t.text)

    def ref_or_range(self, sheet, t):
        if self.is_op(":"):
            self.next()
            t2 = self.next()
            if t2.type == "sheet":
                t2 = self.next()
            if t2.type != "ref":
                raise _malformed("invalid range")
            (c1, r1), (c2, r2) = t.value, t2.value
            return ("range", sheet, min(c1, c2), min(r1, r2), max(c1, c2), max(r1, r2))
        return ("ref", sheet, t.value[0], t.value[1])

    def call(self, t):
        self.expect_op("(")
        args = []
        if self.is_op(")"):
            self.next()
        else:
            while True:
                if self.is_op(",", ")"):
                    args.append(("blank",))
                else:
                    args.append(self.comparison())
                if self.is_op(","):
                    self.next()
                    continue
                self.expect_op(")")
                break
        return ("call", t.value, t.text, args)


def parse_formula(formula):
    return Parser(tokenize(formula)).parse()


def find_unsupported(node):
    """Return the original-case name of the first unsupported function."""
    if not isinstance(node, tuple):
        return None
    if node[0] == "call":
        if node[1] not in SUPPORTED_FUNCTIONS:
            return node[2]
        for a in node[3]:
            r = find_unsupported(a)
            if r:
                return r
        return None
    for part in node[1:]:
        if isinstance(part, tuple):
            r = find_unsupported(part)
            if r:
                return r
    return None


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

class RangeVal:
    def __init__(self, values):
        self.values = values


def _to_number(v):
    if isinstance(v, RangeVal):
        if len(v.values) == 1:
            return _to_number(v.values[0])
        raise ValueErr("#VALUE!")
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = v.strip()
        if t == "":
            return 0.0
        try:
            return float(t)
        except ValueError:
            raise ValueErr("#VALUE!")
    raise ValueErr("#VALUE!")


def _scalar(v):
    if isinstance(v, RangeVal):
        if len(v.values) == 1:
            return v.values[0]
        raise ValueErr("#VALUE!")
    return v


def _to_text(v):
    v = _scalar(v)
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


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _compare(op, a, b):
    a = _scalar(a)
    b = _scalar(b)
    if a is None:
        a = "" if isinstance(b, str) else 0.0
    if b is None:
        b = "" if isinstance(a, str) else 0.0
    if isinstance(a, bool):
        a = 1.0 if a else 0.0
    if isinstance(b, bool):
        b = 1.0 if b else 0.0

    def key(v):
        if _is_num(v):
            return (0, float(v))
        return (1, str(v).lower())
    ka, kb = key(a), key(b)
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


def _round_half_away(x, places):
    places = int(places)
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-places)
    sign = -1 if d < 0 else 1
    r = abs(d).quantize(q, rounding=ROUND_HALF_UP) if places >= 0 else None
    if r is None:
        factor = Decimal(10) ** (-places)
        r = (abs(d) / factor).quantize(Decimal(1), rounding=ROUND_HALF_UP) * factor
    return float(r) * sign


def _wildcard_re(pattern):
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "~" and i + 1 < len(pattern) and pattern[i + 1] in "*?~":
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if c == "*":
            out.append(".*")
        elif c == "?":
            out.append(".")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE | re.DOTALL)


def _make_criteria(crit):
    crit = _scalar(crit)
    if crit is None:
        crit = ""
    if isinstance(crit, bool):
        return lambda v: isinstance(v, bool) and v == crit
    if _is_num(crit):
        c = float(crit)
        return lambda v: _is_num(v) and float(v) == c
    text = str(crit)
    op = "="
    for cand in ("<>", "<=", ">=", "=", "<", ">"):
        if text.startswith(cand):
            op = cand
            text = text[len(cand):]
            break
    num = None
    try:
        num = float(text.strip()) if text.strip() != "" else None
    except ValueError:
        num = None
    if num is not None:
        def pred(v):
            if _is_num(v):
                return bool(_compare(op, float(v), num))
            if isinstance(v, str):
                try:
                    fv = float(v.strip())
                except ValueError:
                    return op == "<>"
                if op in ("=", "<>"):
                    return bool(_compare(op, fv, num))
                return False
            return op == "<>"
        return pred
    if text.upper() in ("TRUE", "FALSE") and op in ("=", "<>"):
        b = text.upper() == "TRUE"
        return lambda v: (isinstance(v, bool) and v == b) == (op == "=")
    if op in ("=", "<>"):
        if text == "":
            if op == "=":
                return lambda v: v is None or v == ""
            return lambda v: not (v is None or v == "")
        rx = _wildcard_re(text)
        if op == "=":
            return lambda v: isinstance(v, str) and bool(rx.match(v))
        return lambda v: not (isinstance(v, str) and bool(rx.match(v)))
    low = text.lower()

    def spred(v):
        if not isinstance(v, str):
            return False
        return bool(_compare(op, v.lower(), low))
    return spred


class Evaluator:
    """Evaluates formulas against a workbook.

    formula_wb: workbook loaded with formulas (data_only=False).
    value_wb:   workbook loaded with cached values (data_only=True), optional.
    """

    def __init__(self, formula_wb, value_wb=None):
        self.formula_wb = formula_wb
        self.value_wb = value_wb
        self.cache = {}
        self.stack = []
        self.overrides = {}

    def _sheet(self, name, current):
        if name is None:
            return current
        for sn in self.formula_wb.sheetnames:
            if sn == name:
                return sn
        for sn in self.formula_wb.sheetnames:
            if sn.lower() == name.lower():
                return sn
        raise ValueErr("#REF!")

    def cell_value(self, sheet, col, row):
        key = (sheet, col, row)
        if key in self.overrides:
            return self.overrides[key]
        if key in self.cache:
            return self.cache[key]
        ws = self.formula_wb[sheet]
        if row > (ws.max_row or 0) or col > (ws.max_column or 0):
            return None
        cell = ws.cell(row=row, column=col)
        formula = formula_text(cell)
        if formula is None:
            v = cell.value
            if v is not None and not isinstance(v, (int, float, str, bool)):
                if self.value_wb is not None and sheet in self.value_wb.sheetnames:
                    v = self.value_wb[sheet].cell(row=row, column=col).value
            return v
        coord = "%s%d" % (get_column_letter(col), row)
        if key in self.stack:
            raise FormulaError("circular", "circular reference involving %s!%s"
                               % (sheet, coord), cell="%s!%s" % (sheet, coord))
        self.stack.append(key)
        try:
            v = self.evaluate(formula, sheet, coord)
        finally:
            self.stack.pop()
        self.cache[key] = v
        return v

    def evaluate(self, formula, sheet, coord):
        try:
            ast = parse_formula(formula)
        except FormulaError as exc:
            exc.cell = exc.cell or "%s!%s" % (sheet, coord)
            raise
        bad = find_unsupported(ast)
        if bad:
            raise FormulaError("unsupported", "unsupported function '%s'" % bad,
                               name=bad, cell="%s!%s" % (sheet, coord))
        return self.eval_node(ast, sheet)

    def evaluate_cell(self, sheet, coord_text):
        """Evaluate the formula stored in the given cell."""
        from openpyxl.utils.cell import coordinate_from_string
        col_l, row = coordinate_from_string(coord_text)
        col = column_index_from_string(col_l)
        self.cache.pop((sheet, col, row), None)
        return self.cell_value(sheet, col, row)

    def eval_node(self, node, sheet):
        kind = node[0]
        if kind == "num":
            return node[1]
        if kind == "str":
            return node[1]
        if kind == "bool":
            return node[1]
        if kind == "blank":
            return None
        if kind == "ref":
            sn = self._sheet(node[1], sheet)
            return self.cell_value(sn, node[2], node[3])
        if kind == "range":
            sn = self._sheet(node[1], sheet)
            _, _, c1, r1, c2, r2 = node
            ws = self.formula_wb[sn]
            r2 = min(r2, max(ws.max_row or 0, r1))
            c2 = min(c2, max(ws.max_column or 0, c1))
            vals = []
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1):
                    vals.append(self.cell_value(sn, c, r))
            return RangeVal(vals)
        if kind == "neg":
            return -_to_number(self.eval_node(node[1], sheet))
        if kind == "pct":
            return _to_number(self.eval_node(node[1], sheet)) / 100.0
        if kind == "bin":
            op = node[1]
            a = self.eval_node(node[2], sheet)
            b = self.eval_node(node[3], sheet)
            if op in _COMPARE:
                return _compare(op, a, b)
            if op == "&":
                return _to_text(a) + _to_text(b)
            x = _to_number(a)
            y = _to_number(b)
            if op == "+":
                return x + y
            if op == "-":
                return x - y
            if op == "*":
                return x * y
            if op == "/":
                if y == 0:
                    raise ValueErr("#DIV/0!")
                return x / y
            if op == "^":
                try:
                    r = x ** y
                except (OverflowError, ZeroDivisionError):
                    raise ValueErr("#NUM!")
                if isinstance(r, complex):
                    raise ValueErr("#NUM!")
                return float(r)
        if kind == "call":
            return self.call(node[1], node[3], sheet)
        raise _malformed("bad expression")

    def _numbers(self, args, sheet):
        out = []
        for a in args:
            v = self.eval_node(a, sheet)
            if isinstance(v, RangeVal):
                out.extend(float(x) for x in v.values if _is_num(x))
            elif a[0] in ("ref",):
                if _is_num(v):
                    out.append(float(v))
            elif v is None:
                continue
            else:
                out.append(_to_number(v))
        return out

    def _argc(self, name, args, lo, hi):
        if len(args) < lo or len(args) > hi:
            raise _malformed("wrong number of arguments to %s" % name)

    def call(self, name, args, sheet):
        if name in ("SUM", "AVERAGE", "MIN", "MAX", "COUNT"):
            if name == "COUNT":
                cnt = 0
                for a in args:
                    v = self.eval_node(a, sheet)
                    if isinstance(v, RangeVal):
                        cnt += sum(1 for x in v.values if _is_num(x))
                    elif a[0] == "ref":
                        cnt += 1 if _is_num(v) else 0
                    else:
                        try:
                            if v is not None:
                                _to_number(v)
                                cnt += 1
                        except ValueErr:
                            pass
                return float(cnt)
            if not args:
                raise _malformed("%s requires arguments" % name)
            nums = self._numbers(args, sheet)
            if name == "SUM":
                return float(math.fsum(nums))
            if name == "AVERAGE":
                if not nums:
                    raise ValueErr("#DIV/0!")
                return math.fsum(nums) / len(nums)
            if name == "MIN":
                return min(nums) if nums else 0.0
            return max(nums) if nums else 0.0
        if name == "COUNTIF":
            self._argc(name, args, 2, 2)
            rng = self.eval_node(args[0], sheet)
            values = rng.values if isinstance(rng, RangeVal) else [rng]
            pred = _make_criteria(self.eval_node(args[1], sheet))
            return float(sum(1 for v in values if pred(v)))
        if name == "ABS":
            self._argc(name, args, 1, 1)
            return abs(_to_number(self.eval_node(args[0], sheet)))
        if name == "ROUND":
            self._argc(name, args, 1, 2)
            x = _to_number(self.eval_node(args[0], sheet))
            p = _to_number(self.eval_node(args[1], sheet)) if len(args) > 1 else 0.0
            return _round_half_away(x, math.trunc(p))
        if name == "INT":
            self._argc(name, args, 1, 1)
            return float(math.floor(_to_number(self.eval_node(args[0], sheet))))
        if name == "MOD":
            self._argc(name, args, 2, 2)
            n = _to_number(self.eval_node(args[0], sheet))
            d = _to_number(self.eval_node(args[1], sheet))
            if d == 0:
                raise ValueErr("#DIV/0!")
            return n - d * math.floor(n / d)
        if name == "IF":
            self._argc(name, args, 1, 3)
            cond = self.eval_node(args[0], sheet)
            cond = _scalar(cond)
            if isinstance(cond, str):
                if cond.upper() in ("TRUE", "FALSE"):
                    truth = cond.upper() == "TRUE"
                else:
                    raise ValueErr("#VALUE!")
            else:
                truth = _to_number(cond) != 0
            if truth:
                v = self.eval_node(args[1], sheet) if len(args) > 1 else True
            else:
                v = self.eval_node(args[2], sheet) if len(args) > 2 else False
            if v is None:
                v = 0.0
            return _scalar(v) if isinstance(v, RangeVal) and len(v.values) == 1 else v
        raise FormulaError("unsupported", "unsupported function '%s'" % name, name=name)


def formula_text(cell):
    """Return the formula string of a cell (with leading '='), or None."""
    if cell is None:
        return None
    v = cell.value
    if getattr(cell, "data_type", None) == "f" or (isinstance(v, str) and v.startswith("=")
                                                   and len(v) > 1):
        if isinstance(v, str):
            return v if v.startswith("=") else "=" + v
        text = getattr(v, "text", None)
        if isinstance(text, str):
            return text if text.startswith("=") else "=" + text
    return None
