#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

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

    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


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
INT, FLOAT, STRING, TIMESTAMP, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
REQUIRED = {
    "timestamp": TIMESTAMP,
    "location": STRING,
    "item": STRING,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STRING,
    "category": STRING,
}


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------
NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
WORD_RE = re.compile(r"[A-Za-z0-9_]*")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
INT_RE = re.compile(r"\d+")
FLOAT_FULL_RE = re.compile(r"^(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
DURATION_RE = re.compile(r"^(\d+)([mhd])$")
OPS = ["<=", ">=", "==", "!=", "<", ">", "&", "|", "!", "(", ")", "[", "]",
       ",", "+", "-", "*", "/"]


class Tok:
    __slots__ = ("kind", "value", "line")

    def __init__(self, kind, value, line):
        self.kind = kind
        self.value = value
        self.line = line

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    line = 1
    depth = 0

    def emit_newline():
        if not toks:
            return
        last = toks[-1]
        if last.kind == "NL":
            return
        if last.kind == "OP" and last.value == ",":
            return
        if depth > 0:
            return
        # 'aggregate' alone on its line: continue to next line
        if (last.kind == "IDENT" and last.value == "aggregate"
                and (len(toks) == 1 or toks[-2].kind == "NL")):
            return
        toks.append(Tok("NL", None, line))

    while i < n:
        c = text[i]
        if c == "\n":
            emit_newline()
            line += 1
            i += 1
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == "'":
            j = i + 1
            while j < n and text[j] != "'":
                if text[j] == "\n":
                    raise DSLError("unterminated string literal on line %d" % line)
                if text[j] == "\\":
                    raise DSLError("escape sequences are not allowed in strings (line %d)" % line)
                j += 1
            if j >= n:
                raise DSLError("unterminated string literal on line %d" % line)
            toks.append(Tok("STRING", text[i + 1:j], line))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            j = m.end()
            w = WORD_RE.match(text, j)
            if w.end() > j:
                j = w.end()
            raw = text[i:j]
            if FLOAT_FULL_RE.match(raw):
                if INT_RE.fullmatch(raw):
                    toks.append(Tok("NUMBER", int(raw), line))
                else:
                    toks.append(Tok("NUMBER", float(raw), line))
            elif DURATION_RE.match(raw):
                toks.append(Tok("DURATION", raw, line))
            else:
                raise DSLError("invalid numeric literal '%s' on line %d" % (raw, line))
            i = j
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(text, i)
            toks.append(Tok("IDENT", m.group(0), line))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                if op in ("(", "["):
                    depth += 1
                elif op in (")", "]"):
                    depth = max(0, depth - 1)
                toks.append(Tok("OP", op, line))
                i += len(op)
                break
        else:
            raise DSLError("unexpected character %r on line %d" % (c, line))
    emit_newline()
    # Drop newlines directly followed by a ',' (leading-comma continuation)
    out = []
    for k, t in enumerate(toks):
        if t.kind == "NL" and k + 1 < len(toks) and toks[k + 1].kind == "OP" \
                and toks[k + 1].value == ",":
            continue
        out.append(t)
    return out


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
class Lit:
    def __init__(self, value, typ):
        self.value = value
        self.typ = typ


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, operand):
        self.op = op
        self.operand = operand


class Binary:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Call:
    def __init__(self, name, args):
        self.name = name
        self.args = args


FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1), "round": (1, 2)}
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
RESERVED = {"true", "false", "in", "as"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self, off=0):
        p = self.pos + off
        return self.toks[p] if p < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of input")
        self.pos += 1
        return t

    def is_op(self, v, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "OP" and t.value == v

    def is_ident(self, v=None, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "IDENT" and (v is None or t.value == v)

    def expect_op(self, v):
        t = self.peek()
        if t is None or t.kind != "OP" or t.value != v:
            raise DSLError("expected '%s' %s" % (v, self._where(t)))
        self.pos += 1
        return t

    def expect_ident(self, what="identifier"):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value in RESERVED:
            raise DSLError("expected %s %s" % (what, self._where(t)))
        self.pos += 1
        return t.value

    @staticmethod
    def _where(t):
        if t is None:
            return "at end of input"
        if t.kind == "NL":
            return "at end of line %d" % t.line
        return "near %r on line %d" % (t.value, t.line)

    # ---- program ----
    def parse_program(self):
        stmts = []
        while self.peek() is not None:
            if self.peek().kind == "NL":
                self.pos += 1
                continue
            stmts.append(self.parse_statement())
            t = self.peek()
            if t is not None:
                if t.kind != "NL":
                    raise DSLError("unexpected token %s" % self._where(t))
                self.pos += 1
        return stmts

    def parse_statement(self):
        t = self.peek()
        if t.kind != "IDENT":
            raise DSLError("expected statement %s" % self._where(t))
        kw = t.value
        self.pos += 1
        if kw == "filter":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(")")
            return ("filter", e, t.line)
        if kw == "apply":
            self.expect_op("(")
            e = self.parse_expr()
            self.expect_op(",")
            name = self.expect_ident("column name")
            self.expect_op(")")
            return ("apply", (e, name), t.line)
        if kw == "group_by":
            self.expect_op("(")
            cols = []
            if self.is_op("["):
                self.pos += 1
                cols.append(self.expect_ident("column name"))
                while self.is_op(","):
                    self.pos += 1
                    cols.append(self.expect_ident("column name"))
                self.expect_op("]")
            else:
                cols.append(self.expect_ident("column name"))
            self.expect_op(")")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            return ("group_by", cols, t.line)
        if kw == "window":
            self.expect_op("(")
            d = self.next()
            if d.kind != "DURATION":
                raise DSLError("expected duration literal (e.g. 10m, 1h, 7d) %s" % self._where(d))
            m = DURATION_RE.match(d.value)
            amount = int(m.group(1))
            if amount <= 0:
                raise DSLError("window duration must be positive")
            mult = {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            self.expect_op(")")
            return ("window", amount * mult, t.line)
        if kw == "aggregate":
            aggs = [self.parse_agg_item()]
            while self.is_op(","):
                self.pos += 1
                aggs.append(self.parse_agg_item())
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise DSLError("duplicate aggregate alias")
            return ("aggregate", aggs, t.line)
        raise DSLError("unknown statement '%s' on line %d" % (kw, t.line))

    def parse_agg_item(self):
        t = self.peek()
        if t is None or t.kind != "IDENT" or t.value not in AGG_FUNCS:
            raise DSLError("expected aggregate function %s" % self._where(t))
        fn = t.value
        self.pos += 1
        self.expect_op("(")
        if self.is_op("*"):
            self.pos += 1
            if fn != "count":
                raise DSLError("only count may take '*'")
            col = None
        else:
            col = self.expect_ident("column name")
        self.expect_op(")")
        if not self.is_ident("as"):
            raise DSLError("expected 'as <alias>' %s" % self._where(self.peek()))
        self.pos += 1
        alias = self.expect_ident("alias")
        return (fn, col, alias)

    # ---- expressions ----
    def parse_expr(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.pos += 1
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.pos += 1
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.pos += 1
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t is not None and t.kind == "OP" and t.value in CMP_OPS:
            self.pos += 1
            right = self.parse_add()
            node = Binary(t.value, left, right)
        elif self.is_ident("in"):
            self.pos += 1
            right = self.parse_add()
            node = Binary("in", left, right)
        else:
            return left
        t = self.peek()
        if (t is not None and t.kind == "OP" and t.value in CMP_OPS) or self.is_ident("in"):
            raise DSLError("chained comparisons are not allowed %s" % self._where(t))
        return node

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.pos += 1
            operand = self.parse_unary()
            if isinstance(operand, Lit) and operand.typ in NUMERIC:
                return Lit(-operand.value, operand.typ)
            return Unary("-", operand)
        if self.is_op("+"):
            self.pos += 1
            return Unary("+", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None or t.kind == "NL":
            raise DSLError("expected expression %s" % self._where(t))
        if t.kind == "NUMBER":
            self.pos += 1
            return Lit(t.value, INT if isinstance(t.value, int) else FLOAT)
        if t.kind == "STRING":
            self.pos += 1
            return Lit(t.value, STRING)
        if t.kind == "OP" and t.value == "(":
            self.pos += 1
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "IDENT":
            if t.value == "true":
                self.pos += 1
                return Lit(True, BOOL)
            if t.value == "false":
                self.pos += 1
                return Lit(False, BOOL)
            if t.value in RESERVED:
                raise DSLError("unexpected keyword %s" % self._where(t))
            self.pos += 1
            if self.is_op("("):
                if t.value not in FUNCS:
                    raise DSLError("unknown function '%s' on line %d" % (t.value, t.line))
                self.pos += 1
                args = []
                if not self.is_op(")"):
                    args.append(self.parse_expr())
                    while self.is_op(","):
                        self.pos += 1
                        args.append(self.parse_expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.value]
                if not (lo <= len(args) <= hi):
                    raise DSLError("wrong number of arguments to %s()" % t.value)
                return Call(t.value, args)
            return Col(t.value)
        raise DSLError("unexpected token %s" % self._where(t))


def parse_dsl(text):
    stmts = Parser(tokenize(text)).parse_program()
    counts = {}
    for kind, _, _ in stmts:
        counts[kind] = counts.get(kind, 0) + 1
    if counts.get("aggregate", 0) != 1:
        raise DSLError("exactly one aggregate statement is required (found %d)"
                       % counts.get("aggregate", 0))
    if counts.get("group_by", 0) > 1:
        raise DSLError("at most one group_by statement is allowed")
    if counts.get("window", 0) > 1:
        raise DSLError("at most one window statement is allowed")
    return stmts


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------
def typecheck(node, schema):
    if isinstance(node, Lit):
        return node.typ
    if isinstance(node, Col):
        if node.name not in schema:
            raise TypeErr("unknown column '%s'" % node.name)
        return schema[node.name]
    if isinstance(node, Unary):
        t = typecheck(node.operand, schema)
        if node.op == "!":
            if t != BOOL:
                raise TypeErr("'!' requires a boolean operand, got %s" % t)
            return BOOL
        if t not in NUMERIC:
            raise TypeErr("unary '%s' requires a numeric operand, got %s" % (node.op, t))
        return t
    if isinstance(node, Binary):
        op = node.op
        if op == "in":
            if not (isinstance(node.left, Lit) and node.left.typ == STRING):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(node.right, Col):
                raise TypeErr("right side of 'in' must be a string column")
            rt = typecheck(node.right, schema)
            if rt != STRING:
                raise TypeErr("right side of 'in' must be a string column, got %s" % rt)
            return BOOL
        lt = typecheck(node.left, schema)
        rt = typecheck(node.right, schema)
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr("'%s' requires boolean operands, got %s and %s" % (op, lt, rt))
            return BOOL
        if op in CMP_OPS:
            if lt in NUMERIC and rt in NUMERIC:
                return BOOL
            if lt == rt and lt in (STRING, TIMESTAMP):
                return BOOL
            if lt == rt == BOOL and op in ("==", "!="):
                return BOOL
            raise TypeErr("cannot compare %s with %s using '%s'" % (lt, rt, op))
        if op in ("+", "-", "*", "/"):
            if lt not in NUMERIC or rt not in NUMERIC:
                raise TypeErr("'%s' requires numeric operands, got %s and %s" % (op, lt, rt))
            if op == "/":
                return FLOAT
            return INT if (lt == INT and rt == INT) else FLOAT
        raise TypeErr("unknown operator '%s'" % op)
    if isinstance(node, Call):
        ats = [typecheck(a, schema) for a in node.args]
        if node.name == "len":
            if ats[0] != STRING:
                raise TypeErr("len() requires a string argument, got %s" % ats[0])
            return INT
        if node.name in ("day", "month", "year"):
            if ats[0] != TIMESTAMP:
                raise TypeErr("%s() requires a timestamp argument, got %s" % (node.name, ats[0]))
            return INT
        if node.name == "round":
            if ats[0] not in NUMERIC:
                raise TypeErr("round() requires a numeric argument, got %s" % ats[0])
            if len(ats) > 1 and ats[1] != INT:
                raise TypeErr("round() digits must be an integer, got %s" % ats[1])
            return FLOAT
    raise TypeErr("invalid expression")


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------
def round_half_away(x, digits):
    if x is None:
        return None
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    try:
        r = d.quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        return float(x)
    return check_finite(float(r))


def evaluate(node, row):
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Col):
        return row.get(node.name)
    if isinstance(node, Unary):
        v = evaluate(node.operand, row)
        if node.op == "!":
            return None if v is None else (not v)
        if v is None:
            return None
        return -v if node.op == "-" else v
    if isinstance(node, Binary):
        op = node.op
        if op == "&":
            l = evaluate(node.left, row)
            if not l:
                return False
            return bool(evaluate(node.right, row))
        if op == "|":
            l = evaluate(node.left, row)
            if l:
                return True
            return bool(evaluate(node.right, row))
        l = evaluate(node.left, row)
        r = evaluate(node.right, row)
        if op == "in":
            if l is None or r is None:
                return False
            return l in r
        if op in CMP_OPS:
            if l is None or r is None:
                if op == "==":
                    return l is None and r is None
                if op == "!=":
                    return not (l is None and r is None)
                return False
            if op == "<":
                return l < r
            if op == "<=":
                return l <= r
            if op == ">":
                return l > r
            if op == ">=":
                return l >= r
            if op == "==":
                return l == r
            return l != r
        if l is None or r is None:
            return None
        try:
            if op == "+":
                res = l + r
            elif op == "-":
                res = l - r
            elif op == "*":
                res = l * r
            else:
                if r == 0:
                    raise RuntimeErr("division by zero")
                res = l / r
        except OverflowError:
            raise RuntimeErr("numeric overflow")
        return check_finite(res)
    if isinstance(node, Call):
        args = [evaluate(a, row) for a in node.args]
        v = args[0]
        if v is None:
            return None
        if node.name == "len":
            return len(v)
        if node.name == "day":
            return v.astimezone(timezone.utc).day
        if node.name == "month":
            return v.astimezone(timezone.utc).month
        if node.name == "year":
            return v.astimezone(timezone.utc).year
        if node.name == "round":
            digits = args[1] if len(args) > 1 else 0
            if digits is None:
                return None
            return round_half_away(v, int(digits))
    raise RuntimeErr("cannot evaluate expression")


# --------------------------------------------------------------------------
# Timestamps
# --------------------------------------------------------------------------
ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("invalid ISO 8601 timestamp: %r" % s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    micro = 0
    if frac:
        micro = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), micro)
    if off is None:
        return attach_tz(dt, default_tz)
    if off in ("Z", "z"):
        return dt.replace(tzinfo=timezone.utc)
    sign = 1 if off[0] == "+" else -1
    body = off[1:].replace(":", "")
    oh = int(body[:2])
    om = int(body[2:4]) if len(body) > 2 else 0
    return dt.replace(tzinfo=timezone(sign * timedelta(hours=oh, minutes=om)))


def attach_tz(dt, tz):
    if tz is timezone.utc:
        return dt.replace(tzinfo=timezone.utc)
    return dt.replace(tzinfo=tz)


def make_ts_parser(fmt, tz):
    if fmt is None:
        return lambda s: parse_iso(s, tz)

    def p(s):
        dt = datetime.strptime(s.strip(), fmt)
        if dt.tzinfo is None:
            dt = attach_tz(dt, tz)
        return dt
    return p


def fmt_ts(dt):
    u = dt.astimezone(timezone.utc)
    s = u.strftime("%Y-%m-%dT%H:%M:%S")
    if u.microsecond:
        s += (".%06d" % u.microsecond).rstrip("0")
    return s + "Z"


def epoch_us(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------
INT_VAL_RE = re.compile(r"^[+-]?\d+$")


def parse_float(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite")
    return v


def infer_type(values):
    vals = [v.strip() for v in values if v.strip() != ""]
    if not vals:
        return STRING
    if all(INT_VAL_RE.match(v) for v in vals):
        return INT
    try:
        for v in vals:
            parse_float(v)
        return FLOAT
    except ValueError:
        pass
    if all(v.lower() in ("true", "false") for v in vals):
        return BOOL
    return STRING


def load_csv(path, ts_parser):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("CSV file is empty (header row required)")
            raw_rows = list(reader)
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise IOErr("cannot read CSV '%s': %s" % (path, e))
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise IOErr("CSV is missing required column(s): %s" % ", ".join(missing))
    rows_raw = []
    for lineno, r in enumerate(raw_rows, start=2):
        if not r or (len(r) == 1 and r[0].strip() == ""):
            continue
        if len(r) != len(header):
            raise IOErr("CSV row %d has %d fields, expected %d" % (lineno, len(r), len(header)))
        rows_raw.append((lineno, r))

    schema = {}
    for idx, h in enumerate(header):
        if h in REQUIRED:
            schema[h] = REQUIRED[h]
        else:
            schema[h] = infer_type([r[idx] for _, r in rows_raw])

    rows = []
    for lineno, r in rows_raw:
        row = {}
        for idx, h in enumerate(header):
            s = r[idx]
            t = schema[h]
            st = s.strip()
            try:
                if t == STRING:
                    v = s
                elif st == "":
                    if h in REQUIRED:
                        raise ValueError("empty value")
                    v = None
                elif t == TIMESTAMP:
                    v = ts_parser(st)
                elif t == FLOAT:
                    v = parse_float(st)
                elif t == INT:
                    v = int(st)
                elif t == BOOL:
                    v = st.lower() == "true"
                else:
                    v = s
            except (ValueError, OverflowError) as e:
                raise TypeErr("invalid %s value %r in column '%s' at CSV line %d"
                              % (t, s, h, lineno))
            row[h] = v
        rows.append(row)
    return schema, rows


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------
def compute_agg(fn, values, nrows):
    if fn == "count":
        return nrows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        res = sum(values)
    elif fn == "average":
        res = sum(values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = s[mid] if n % 2 else (s[mid - 1] + s[mid]) / 2
    elif fn in ("var", "std"):
        mean = sum(values) / n
        res = sum((v - mean) ** 2 for v in values) / n
        if fn == "std":
            res = math.sqrt(res)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    else:
        raise RuntimeErr("unknown aggregate %s" % fn)
    return check_finite(res)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, epoch_us(v))
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


def json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float):
        check_finite(v)
    return v


# --------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------
def run(stmts, schema, rows):
    schema = dict(schema)
    group_cols = None
    window_secs = None
    aggs = None
    row_ops = []
    for kind, payload, _ in stmts:
        if kind == "filter":
            t = typecheck(payload, schema)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % t)
            row_ops.append(("filter", payload))
        elif kind == "apply":
            expr, name = payload
            t = typecheck(expr, schema)
            schema[name] = t
            row_ops.append(("apply", (expr, name)))
        elif kind == "group_by":
            group_cols = payload
        elif kind == "window":
            window_secs = payload
        elif kind == "aggregate":
            aggs = payload

    if group_cols:
        for c in group_cols:
            if c not in schema:
                raise TypeErr("unknown group_by column '%s'" % c)
    if window_secs is not None:
        if schema.get("timestamp") != TIMESTAMP:
            raise TypeErr("window requires a 'timestamp' column of type timestamp")
    for fn, col, alias in aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr("unknown aggregate column '%s'" % col)
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr("%s() requires a numeric column, '%s' is %s" % (fn, col, schema[col]))

    # Row-level pipeline
    out_rows = []
    for row in rows:
        row = dict(row)
        keep = True
        for kind, p in row_ops:
            if kind == "filter":
                if not evaluate(p, row):
                    keep = False
                    break
            else:
                expr, name = p
                row[name] = evaluate(expr, row)
        if keep:
            out_rows.append(row)

    win_us = window_secs * 1000000 if window_secs is not None else None
    buckets = {}
    for row in out_rows:
        key = []
        if win_us is not None:
            ts = row.get("timestamp")
            if ts is None:
                continue
            key.append((epoch_us(ts) // win_us) * win_us)
        if group_cols:
            for c in group_cols:
                key.append(row.get(c))
        buckets.setdefault(tuple(key), []).append(row)

    sorted_aggs = sorted(aggs, key=lambda a: a[2])

    def agg_obj(brows):
        obj = {}
        for fn, col, alias in sorted_aggs:
            if col is None:
                vals = None
            else:
                vals = [r.get(col) for r in brows if r.get(col) is not None]
            obj[alias] = json_value(compute_agg(fn, vals, len(brows)))
        return obj

    if win_us is None and not group_cols:
        return agg_obj(out_rows)

    def bkey(k):
        return tuple(sort_key_value(v) for v in k)

    result = []
    for key in sorted(buckets, key=bkey):
        obj = {}
        rest = list(key)
        if win_us is not None:
            start_us = rest.pop(0)
            start = EPOCH + timedelta(microseconds=start_us)
            obj["window_start"] = fmt_ts(start)
            obj["window_end"] = fmt_ts(start + timedelta(microseconds=win_us))
        if group_cols:
            for c, v in zip(group_cols, rest):
                obj[c] = json_value(v)
        obj.update(agg_obj(buckets[key]))
        result.append(obj)
    return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr("invalid arguments: %s" % message)


def resolve_tz(name):
    if name in ("UTC", "Z", "utc", "Etc/UTC"):
        return timezone.utc
    if ZoneInfo is None:
        raise IOErr("timezone support unavailable")
    try:
        return ZoneInfo(name)
    except Exception:
        raise IOErr("unknown timezone '%s'" % name)


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    args = ap.parse_args(argv)

    # Read DSL
    if args.dsl == "-":
        try:
            dsl_text = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL from stdin: %s" % e)
    else:
        try:
            with open(args.dsl, "r", encoding="utf-8-sig") as f:
                dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise IOErr("cannot read DSL '%s': %s" % (args.dsl, e))

    stmts = parse_dsl(dsl_text)
    tz = resolve_tz(args.tz)
    schema, rows = load_csv(args.csv, make_ts_parser(args.timestamp_format, tz))
    result = run(stmts, schema, rows)

    try:
        text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except ValueError:
        raise RuntimeErr("non-finite numeric result")
    if args.out and args.out not in ("-", "stdout"):
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError as e:
            raise IOErr("cannot write output '%s': %s" % (args.out, e))
    else:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    return 0


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = " ".join(str(e.msg).splitlines())
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    entry()
