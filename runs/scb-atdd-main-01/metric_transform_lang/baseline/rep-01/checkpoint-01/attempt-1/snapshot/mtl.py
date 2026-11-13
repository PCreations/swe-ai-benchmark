#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class MTLError(Exception):
    kind = "runtime_error"
    code = 4


class DSLError(MTLError):
    kind = "bad_dsl"
    code = 1


class TypeErr(MTLError):
    kind = "type_error"
    code = 2


class IOErr(MTLError):
    kind = "bad_io"
    code = 3


class RuntimeErr(MTLError):
    kind = "runtime_error"
    code = 4


# --------------------------------------------------------------------------
# Types
# --------------------------------------------------------------------------

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def is_num(t):
    return t in NUMERIC


def same_kind(a, b):
    if is_num(a) and is_num(b):
        return True
    return a == b


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# --------------------------------------------------------------------------
# Timestamp parsing
# --------------------------------------------------------------------------

ISO_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})"
    r"(?:[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?\s*$"
)


def get_tz(name):
    if name.upper() in ("UTC", "Z"):
        return timezone.utc
    if ZoneInfo is None:
        raise IOErr("timezone support unavailable for %r" % name)
    try:
        return ZoneInfo(name)
    except Exception:
        raise IOErr("unknown timezone %r" % name)


def parse_offset(s):
    if s in ("Z", "z"):
        return timezone.utc
    sign = -1 if s[0] == "-" else 1
    body = s[1:].replace(":", "")
    hh = int(body[:2])
    mm = int(body[2:4]) if len(body) > 2 else 0
    return timezone(sign * timedelta(hours=hh, minutes=mm))


def parse_iso(s, tz):
    m = ISO_RE.match(s)
    if not m:
        raise ValueError(s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0),
                  int(ss or 0), micro)
    if off:
        dt = dt.replace(tzinfo=parse_offset(off))
    else:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def parse_ts(s, tz, fmt):
    if fmt:
        dt = datetime.strptime(s.strip(), fmt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse_iso(s, tz)


def fmt_ts(dt):
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<str>'[^'\\]*')
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>==|!=|<=|>=|<|>|&|\||!|\(|\)|\[|\]|,|\+|-|\*|/|%)
""", re.VERBOSE)


class Tok:
    __slots__ = ("kind", "val", "pos")

    def __init__(self, kind, val, pos):
        self.kind, self.val, self.pos = kind, val, pos

    def __repr__(self):
        return "%s(%r)" % (self.kind, self.val)


def tokenize(text):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            ch = text[pos]
            if ch == "'":
                raise DSLError("unterminated or invalid string literal at position %d" % pos)
            raise DSLError("unexpected character %r at position %d" % (ch, pos))
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "num":
            # a number immediately followed by identifier chars is invalid (e.g. 10m outside window)
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                raise DSLError("invalid numeric literal at position %d" % pos)
        if kind != "ws":
            toks.append(Tok(kind, val, pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Lit:
    def __init__(self, value, typ):
        self.value, self.typ = value, typ


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, expr):
        self.op, self.expr = op, expr


class Bin:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args


FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1),
         "round": (1, 2)}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def accept(self, kind, val=None):
        t = self.peek()
        if t.kind == kind and (val is None or t.val == val):
            self.i += 1
            return t
        return None

    def expect(self, kind, val=None):
        t = self.accept(kind, val)
        if t is None:
            got = self.peek()
            raise DSLError("expected %s but found %s" % (
                val or kind, "end of input" if got.kind == "eof" else repr(got.val)))
        return t

    def at_op(self, val):
        t = self.peek()
        return t.kind == "op" and t.val == val

    # expr := or
    def expr(self):
        return self.or_()

    def or_(self):
        left = self.and_()
        while self.accept("op", "|"):
            left = Bin("|", left, self.and_())
        return left

    def and_(self):
        left = self.not_()
        while self.accept("op", "&"):
            left = Bin("&", left, self.not_())
        return left

    def not_(self):
        if self.accept("op", "!"):
            return Unary("!", self.not_())
        return self.cmp()

    def cmp(self):
        left = self.add()
        t = self.peek()
        if t.kind == "op" and t.val in ("==", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.add()
            return Bin(t.val, left, right)
        if t.kind == "ident" and t.val == "in":
            self.next()
            right = self.add()
            return Bin("in", left, right)
        return left

    def add(self):
        left = self.mul()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("+", "-"):
                self.next()
                left = Bin(t.val, left, self.mul())
            else:
                return left

    def mul(self):
        left = self.unary()
        while True:
            t = self.peek()
            if t.kind == "op" and t.val in ("*", "/", "%"):
                self.next()
                left = Bin(t.val, left, self.unary())
            else:
                return left

    def unary(self):
        if self.accept("op", "-"):
            e = self.unary()
            if isinstance(e, Lit) and e.typ in NUMERIC:
                return Lit(-e.value, e.typ)
            return Unary("-", e)
        if self.accept("op", "+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.next()
        if t.kind == "num":
            v = t.val
            if re.fullmatch(r"\d+", v):
                return Lit(int(v), INT)
            return Lit(float(v), FLOAT)
        if t.kind == "str":
            return Lit(t.val[1:-1], STR)
        if t.kind == "ident":
            if t.val == "true":
                return Lit(True, BOOL)
            if t.val == "false":
                return Lit(False, BOOL)
            if t.val == "in":
                raise DSLError("unexpected keyword 'in'")
            if self.at_op("("):
                self.next()
                if t.val not in FUNCS:
                    raise DSLError("unknown function %r" % t.val)
                args = []
                if not self.at_op(")"):
                    args.append(self.expr())
                    while self.accept("op", ","):
                        args.append(self.expr())
                self.expect("op", ")")
                lo, hi = FUNCS[t.val]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments to %s()" % t.val)
                return Call(t.val, args)
            return Col(t.val)
        if t.kind == "op" and t.val == "(":
            e = self.expr()
            self.expect("op", ")")
            return e
        if t.kind == "eof":
            raise DSLError("unexpected end of expression")
        raise DSLError("unexpected token %r" % t.val)


def parse_expr_tokens(p):
    return p.expr()


# --------------------------------------------------------------------------
# Statements
# --------------------------------------------------------------------------

AGG_FUNCS = ("average", "median", "sum", "count", "std", "var", "min", "max")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DUR_RE = re.compile(r"^\s*(\d+)\s*([mhd])\s*$")


def strip_comment(line):
    in_str = False
    for i, ch in enumerate(line):
        if ch == "'":
            in_str = not in_str
        elif ch == "#" and not in_str:
            return line[:i]
    return line


def paren_depth(s):
    depth = 0
    in_str = False
    for ch in s:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth


def logical_lines(text):
    raw = [strip_comment(l).strip() for l in text.splitlines()]
    out = []
    buf = None
    for line in raw:
        if not line:
            continue
        if buf is None and line.startswith(",") and out:
            buf = out.pop() + " " + line
        elif buf is None:
            buf = line
        else:
            buf = buf + " " + line
        if paren_depth(buf) > 0 or buf.endswith(",") or \
                (re.fullmatch(r"aggregate", buf)):
            continue
        out.append(buf)
        buf = None
    if buf is not None:
        out.append(buf)
    return out


class Program:
    def __init__(self):
        self.steps = []          # ('filter', expr) | ('apply', expr, name)
        self.group_by = None     # list of names
        self.window = None       # seconds
        self.aggs = None         # list of (fn, col or None, alias)


def parse_call_stmt(line, name):
    """Parse `name(<...>)` returning token parser positioned inside parens."""
    toks = tokenize(line)
    p = Parser(toks)
    p.expect("ident", name)
    p.expect("op", "(")
    return p


def parse_program(text):
    prog = Program()
    for line in logical_lines(text):
        m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)", line)
        if not m:
            raise DSLError("invalid statement: %s" % line)
        kw = m.group(1)
        if kw == "filter":
            p = parse_call_stmt(line, "filter")
            e = p.expr()
            p.expect("op", ")")
            p.expect("eof")
            prog.steps.append(("filter", e))
        elif kw == "apply":
            p = parse_call_stmt(line, "apply")
            e = p.expr()
            p.expect("op", ",")
            name = p.expect("ident").val
            if name in ("true", "false", "in"):
                raise DSLError("invalid column name %r" % name)
            p.expect("op", ")")
            p.expect("eof")
            prog.steps.append(("apply", e, name))
        elif kw == "group_by":
            if prog.group_by is not None:
                raise DSLError("multiple group_by statements")
            p = parse_call_stmt(line, "group_by")
            cols = []
            if p.accept("op", "["):
                cols.append(p.expect("ident").val)
                while p.accept("op", ","):
                    cols.append(p.expect("ident").val)
                p.expect("op", "]")
            else:
                cols.append(p.expect("ident").val)
            p.expect("op", ")")
            p.expect("eof")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            prog.group_by = cols
        elif kw == "window":
            if prog.window is not None:
                raise DSLError("multiple window statements")
            m2 = re.fullmatch(r"window\s*\(\s*(\d+)\s*([A-Za-z]+)\s*\)", line)
            if not m2:
                raise DSLError("invalid window statement: %s" % line)
            n, unit = int(m2.group(1)), m2.group(2)
            if unit not in ("m", "h", "d"):
                raise DSLError("invalid duration unit %r" % unit)
            if n <= 0:
                raise DSLError("window duration must be positive")
            prog.window = n * {"m": 60, "h": 3600, "d": 86400}[unit]
        elif kw == "aggregate":
            if prog.aggs is not None:
                raise DSLError("multiple aggregate statements")
            prog.aggs = parse_aggs(line)
        else:
            raise DSLError("unknown statement %r" % kw)
    if prog.aggs is None:
        raise DSLError("missing aggregate statement")
    reserved = set(prog.group_by or [])
    if prog.window is not None:
        reserved |= {"window_start", "window_end"}
    for _, _, alias in prog.aggs:
        if alias in reserved:
            raise DSLError("aggregate alias %r conflicts with output key" % alias)
    return prog


def parse_aggs(line):
    toks = tokenize(line)
    p = Parser(toks)
    p.expect("ident", "aggregate")
    aggs = []
    seen = set()
    while True:
        fn = p.expect("ident").val
        if fn not in AGG_FUNCS:
            raise DSLError("unknown aggregate function %r" % fn)
        p.expect("op", "(")
        if p.accept("op", "*"):
            col = None
        else:
            col = p.expect("ident").val
        p.expect("op", ")")
        p.expect("ident", "as")
        alias = p.expect("ident").val
        if alias in seen:
            raise DSLError("duplicate aggregate alias %r" % alias)
        seen.add(alias)
        aggs.append((fn, col, alias))
        if p.accept("op", ","):
            continue
        p.expect("eof")
        break
    return aggs


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------

def typecheck(e, schema):
    if isinstance(e, Lit):
        return e.typ
    if isinstance(e, Col):
        if e.name not in schema:
            raise TypeErr("unknown column %r" % e.name)
        return schema[e.name]
    if isinstance(e, Unary):
        t = typecheck(e.expr, schema)
        if e.op == "!":
            if t != BOOL:
                raise TypeErr("operator ! requires boolean, got %s" % t)
            return BOOL
        if not is_num(t):
            raise TypeErr("unary - requires numeric, got %s" % t)
        return t
    if isinstance(e, Bin):
        if e.op == "in":
            if not (isinstance(e.left, Lit) and e.left.typ == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(e.right, Col):
                raise TypeErr("right side of 'in' must be a string column")
            rt = typecheck(e.right, schema)
            if rt != STR:
                raise TypeErr("right side of 'in' must be a string column, got %s" % rt)
            return BOOL
        lt = typecheck(e.left, schema)
        rt = typecheck(e.right, schema)
        if e.op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr("operator %s requires booleans, got %s and %s" % (e.op, lt, rt))
            return BOOL
        if e.op in ("==", "!=", "<", "<=", ">", ">="):
            if not same_kind(lt, rt):
                raise TypeErr("cannot compare %s with %s" % (lt, rt))
            if lt == BOOL and e.op not in ("==", "!="):
                raise TypeErr("cannot order booleans with %s" % e.op)
            return BOOL
        # arithmetic
        if not (is_num(lt) and is_num(rt)):
            raise TypeErr("operator %s requires numeric operands, got %s and %s" % (e.op, lt, rt))
        if e.op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(e, Call):
        ts = [typecheck(a, schema) for a in e.args]
        if e.fn == "len":
            if ts[0] != STR:
                raise TypeErr("len() requires a string, got %s" % ts[0])
            return INT
        if e.fn in ("day", "month", "year"):
            if ts[0] != TS:
                raise TypeErr("%s() requires a timestamp, got %s" % (e.fn, ts[0]))
            return INT
        if e.fn == "round":
            if not is_num(ts[0]):
                raise TypeErr("round() requires a number, got %s" % ts[0])
            if len(ts) > 1 and ts[1] != INT:
                raise TypeErr("round() digits must be an integer, got %s" % ts[1])
            return FLOAT
    raise TypeErr("invalid expression")


def check_program(prog, schema):
    schema = dict(schema)
    for step in prog.steps:
        if step[0] == "filter":
            t = typecheck(step[1], schema)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
        else:
            schema[step[2]] = typecheck(step[1], schema)
    for c in prog.group_by or []:
        if c not in schema:
            raise TypeErr("unknown group_by column %r" % c)
    if prog.window is not None:
        if schema.get("timestamp") != TS:
            raise TypeErr("window requires a timestamp column 'timestamp'")
    for fn, col, alias in prog.aggs:
        if col is None:
            if fn != "count":
                raise TypeErr("%s(*) is not allowed; only count(*)" % fn)
            continue
        if col not in schema:
            raise TypeErr("unknown column %r in aggregate" % col)
        if not is_num(schema[col]):
            raise TypeErr("aggregate %s() requires numeric column, %r is %s" % (fn, col, schema[col]))
    return schema


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def round_half_away(x, digits):
    if x is None or digits is None:
        return None
    try:
        d = Decimal(repr(float(x)))
        q = Decimal(1).scaleb(-int(digits))
        r = d.quantize(q, rounding=ROUND_HALF_UP)
        return check_finite(float(r))
    except (InvalidOperation, OverflowError, ValueError):
        if int(digits) < 0:
            return 0.0
        return float(x)


def evaluate(e, row):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row.get(e.name)
    if isinstance(e, Unary):
        v = evaluate(e.expr, row)
        if e.op == "!":
            return None if v is None else (not v)
        return None if v is None else -v
    if isinstance(e, Bin):
        op = e.op
        if op == "&":
            l = evaluate(e.left, row)
            if l is False:
                return False
            r = evaluate(e.right, row)
            if l is None or r is None:
                return False if r is False else None
            return l and r
        if op == "|":
            l = evaluate(e.left, row)
            if l is True:
                return True
            r = evaluate(e.right, row)
            if r is True:
                return True
            if l is None or r is None:
                return None
            return False
        l = evaluate(e.left, row)
        r = evaluate(e.right, row)
        if l is None or r is None:
            return None
        if op == "in":
            return l in r
        if op == "==":
            return l == r
        if op == "!=":
            return l != r
        if op == "<":
            return l < r
        if op == "<=":
            return l <= r
        if op == ">":
            return l > r
        if op == ">=":
            return l >= r
        try:
            if op == "+":
                res = l + r
            elif op == "-":
                res = l - r
            elif op == "*":
                res = l * r
            elif op == "/":
                res = l / r
            elif op == "%":
                res = l % r
        except ZeroDivisionError:
            raise RuntimeErr("division by zero")
        except OverflowError:
            raise RuntimeErr("numeric overflow")
        return check_finite(res)
    if isinstance(e, Call):
        args = [evaluate(a, row) for a in e.args]
        v = args[0]
        if v is None:
            return None
        if e.fn == "len":
            return len(v)
        if e.fn == "day":
            return v.day
        if e.fn == "month":
            return v.month
        if e.fn == "year":
            return v.year
        if e.fn == "round":
            digits = args[1] if len(args) > 1 else 0
            return round_half_away(v, digits)
    raise RuntimeErr("invalid expression")


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------

REQUIRED = {"timestamp": TS, "location": STR, "item": STR, "price": FLOAT,
            "quantity": FLOAT, "unit": STR, "category": STR}

INT_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$")
TSLIKE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def parse_float(s):
    s = s.strip()
    if not FLOAT_RE.match(s):
        raise ValueError(s)
    v = float(s)
    if not math.isfinite(v):
        raise ValueError(s)
    return v


def infer_type(values, tz, fmt):
    vals = [v.strip() for v in values if v.strip() != ""]
    if not vals:
        return STR
    if all(INT_RE.match(v) for v in vals):
        return INT
    if all(FLOAT_RE.match(v) for v in vals):
        return FLOAT
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    if all(TSLIKE_RE.match(v) for v in vals):
        try:
            for v in vals:
                parse_ts(v, tz, fmt)
            return TS
        except Exception:
            pass
    return STR


def convert(value, typ, col, lineno, tz, fmt):
    s = value.strip() if typ != STR else value
    if typ != STR and s == "":
        return None
    try:
        if typ == STR:
            return value
        if typ == FLOAT:
            return parse_float(s)
        if typ == INT:
            return int(s)
        if typ == BOOL:
            return s.lower() == "true"
        if typ == TS:
            return parse_ts(s, tz, fmt)
    except (ValueError, OverflowError):
        raise TypeErr("invalid %s value %r in column %r (line %d)" % (typ, value, col, lineno))
    return value


def load_csv(path, tz, fmt):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as ex:
        raise IOErr("cannot read CSV %r: %s" % (path, ex))
    if not rows:
        raise IOErr("CSV file is empty (missing header)")
    header = [h.strip() for h in rows[0]]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise IOErr("CSV missing required column(s): %s" % ", ".join(missing))
    data = []
    for i, r in enumerate(rows[1:], start=2):
        if not r or (len(r) == 1 and r[0].strip() == "" and len(header) > 1):
            continue
        if len(r) != len(header):
            raise IOErr("CSV line %d has %d fields, expected %d" % (i, len(r), len(header)))
        data.append((i, r))
    schema = {}
    for idx, h in enumerate(header):
        if h in REQUIRED:
            schema[h] = REQUIRED[h]
        else:
            schema[h] = infer_type([r[idx] for _, r in data], tz, fmt)
    out = []
    for lineno, r in data:
        out.append({h: convert(r[idx], schema[h], h, lineno, tz, fmt)
                    for idx, h in enumerate(header)})
    return schema, out


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------

def compute_agg(fn, col, rows):
    if col is None:
        return len(rows)
    vals = [r.get(col) for r in rows]
    vals = [v for v in vals if v is not None]
    if fn == "count":
        return len(vals)
    if not vals:
        return None
    n = len(vals)
    try:
        if fn == "sum":
            res = sum(vals)
        elif fn == "average":
            res = sum(vals) / n
        elif fn == "min":
            res = min(vals)
        elif fn == "max":
            res = max(vals)
        elif fn == "median":
            s = sorted(vals)
            mid = n // 2
            if n % 2:
                res = s[mid]
            else:
                res = (s[mid - 1] + s[mid]) / 2
        elif fn in ("var", "std"):
            mean = sum(vals) / n
            var = sum((v - mean) ** 2 for v in vals) / n
            res = math.sqrt(var) if fn == "std" else var
        else:
            raise RuntimeErr("unknown aggregate %s" % fn)
    except OverflowError:
        raise RuntimeErr("numeric overflow in aggregate")
    return check_finite(res)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (2, v)
    if isinstance(v, datetime):
        return (3, v.timestamp())
    return (4, v)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    return v


def run(prog, schema, rows):
    check_program(prog, schema)
    for step in prog.steps:
        if step[0] == "filter":
            e = step[1]
            rows = [r for r in rows if evaluate(e, r) is True]
        else:
            e, name = step[1], step[2]
            new = []
            for r in rows:
                r = dict(r)
                r[name] = evaluate(e, r)
                new.append(r)
            rows = new

    aggs_sorted = sorted(prog.aggs, key=lambda a: a[2])

    def agg_obj(group_rows):
        return [(alias, compute_agg(fn, col, group_rows)) for fn, col, alias in aggs_sorted]

    gb = prog.group_by or []
    if not gb and prog.window is None:
        return dict(agg_obj(rows))

    buckets = {}
    width = prog.window
    for r in rows:
        key = []
        if width is not None:
            ts = r.get("timestamp")
            if ts is None:
                continue
            secs = (ts - EPOCH) // timedelta(seconds=1)
            key.append(secs - (secs % width))
        for c in gb:
            key.append(r.get(c))
        key = tuple(key)
        buckets.setdefault(key, []).append(r)

    def bkey(k):
        return tuple(sort_key_value(v) for v in k)

    result = []
    for key in sorted(buckets, key=bkey):
        obj = []
        i = 0
        if width is not None:
            start = EPOCH + timedelta(seconds=key[0])
            obj.append(("window_start", fmt_ts(start)))
            obj.append(("window_end", fmt_ts(start + timedelta(seconds=width))))
            i = 1
        for c, v in zip(gb, key[i:]):
            obj.append((c, json_value(v)))
        obj.extend(agg_obj(buckets[key]))
        result.append(dict(obj))
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    try:
        args = ap.parse_args(argv)
        # DSL
        try:
            if args.dsl == "-":
                dsl_text = sys.stdin.read()
            else:
                with open(args.dsl, "r", encoding="utf-8-sig") as f:
                    dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as ex:
            raise IOErr("cannot read DSL %r: %s" % (args.dsl, ex))
        prog = parse_program(dsl_text)
        tz = get_tz(args.tz)
        schema, rows = load_csv(args.csv, tz, args.timestamp_format)
        result = run(prog, schema, rows)
        try:
            text = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        except ValueError:
            raise RuntimeErr("non-finite numeric result")
        if args.out and args.out not in ("-", "stdout"):
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError as ex:
                raise IOErr("cannot write output %r: %s" % (args.out, ex))
        else:
            sys.stdout.write(text + "\n")
        return 0
    except MTLError as ex:
        msg = str(ex).replace("\n", " ")
        sys.stderr.write("ERROR:%s:%s\n" % (ex.kind, msg))
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        return 1
    except Exception as ex:  # last-resort safety net
        sys.stderr.write("ERROR:runtime_error:%s\n" % str(ex).replace("\n", " "))
        return 4


if __name__ == "__main__":
    sys.exit(main())
