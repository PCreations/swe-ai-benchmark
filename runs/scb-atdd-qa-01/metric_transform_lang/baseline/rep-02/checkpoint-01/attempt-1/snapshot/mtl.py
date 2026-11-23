#!/usr/bin/env python3
"""MTL - Metric Transform Language CLI.

Reads a CSV of sales events and a DSL pipeline, emits deterministic JSON.
"""
import argparse
import csv
import io
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, Context, InvalidOperation

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class MTLError(Exception):
    kind = "runtime_error"
    code = 4

    def __init__(self, message):
        super().__init__(message)
        self.message = message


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


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

INT = "int"
FLOAT = "float"
STRING = "string"
BOOL = "bool"
TIMESTAMP = "timestamp"
NUMERIC = (INT, FLOAT)

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def is_numeric(t):
    return t in NUMERIC


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

class Tok:
    __slots__ = ("kind", "value", "line", "col", "raw")

    def __init__(self, kind, value, line, col, raw=None):
        self.kind = kind
        self.value = value
        self.line = line
        self.col = col
        self.raw = raw

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


NUM_RE = re.compile(r"(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OPS = ["<=", ">=", "==", "!=", "<", ">", "&", "|", "!", "(", ")", "[", "]",
       ",", "+", "-", "*", "/"]


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    line = 1
    line_start = 0
    while i < n:
        c = text[i]
        col = i - line_start + 1
        if c == "\n":
            toks.append(Tok("NL", None, line, col))
            i += 1
            line += 1
            line_start = i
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
            while j < n and text[j] != "'" and text[j] != "\n":
                if text[j] == "\\":
                    raise DSLError("escape sequences are not allowed in string literals (line %d)" % line)
                j += 1
            if j >= n or text[j] != "'":
                raise DSLError("unterminated string literal (line %d)" % line)
            toks.append(Tok("STR", text[i + 1:j], line, col))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                # duration literal such as 10m (or garbage)
                j = end
                while j < n and (text[j].isalnum() or text[j] == "_"):
                    j += 1
                toks.append(Tok("DUR", text[i:j], line, col))
                i = j
                continue
            raw = m.group(0)
            if m.group(2) is None and "." not in raw:
                toks.append(Tok("NUM", int(raw), line, col, raw))
            else:
                toks.append(Tok("NUM", float(raw), line, col, raw))
            i = end
            continue
        if c.isalpha() or c == "_":
            m = IDENT_RE.match(text, i)
            toks.append(Tok("ID", m.group(0), line, col))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                toks.append(Tok("OP", op, line, col))
                i += len(op)
                break
        else:
            raise DSLError("unexpected character %r at line %d col %d" % (c, line, col))
    return toks


def split_statements(toks):
    """Split token list into statements (lists of tokens)."""
    stmts = []
    cur = []
    depth = 0
    idx = 0
    n = len(toks)
    while idx < n:
        t = toks[idx]
        if t.kind == "NL":
            if depth > 0:
                idx += 1
                continue
            if cur and cur[-1].kind == "OP" and cur[-1].value == ",":
                idx += 1
                continue
            if len(cur) == 1 and cur[0].kind == "ID" and cur[0].value == "aggregate":
                idx += 1
                continue
            # look ahead: next significant token is a comma -> continuation
            j = idx + 1
            while j < n and toks[j].kind == "NL":
                j += 1
            if cur and j < n and toks[j].kind == "OP" and toks[j].value == ",":
                idx = j
                continue
            if cur:
                stmts.append(cur)
                cur = []
            idx += 1
            continue
        if t.kind == "OP" and t.value in ("(", "["):
            depth += 1
        elif t.kind == "OP" and t.value in (")", "]"):
            depth -= 1
            if depth < 0:
                raise DSLError("unbalanced closing %r at line %d" % (t.value, t.line))
        cur.append(t)
        idx += 1
    if depth != 0:
        raise DSLError("unbalanced parentheses")
    if cur:
        stmts.append(cur)
    return stmts


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

RESERVED = {"true", "false", "in"}
FUNCS = {"len": 1, "day": 1, "month": 1, "year": 1, "round": (1, 2)}
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
STATEMENTS = {"filter", "apply", "group_by", "window", "aggregate"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.pos = 0

    def peek(self, off=0):
        p = self.pos + off
        if p < len(self.toks):
            return self.toks[p]
        return None

    def at_end(self):
        return self.pos >= len(self.toks)

    def next(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of statement")
        self.pos += 1
        return t

    def is_op(self, val, off=0):
        t = self.peek(off)
        return t is not None and t.kind == "OP" and t.value == val

    def expect_op(self, val):
        t = self.peek()
        if t is None or t.kind != "OP" or t.value != val:
            raise DSLError("expected %r but found %s" % (val, self.describe(t)))
        self.pos += 1
        return t

    def expect_ident(self, what="identifier"):
        t = self.peek()
        if t is None or t.kind != "ID":
            raise DSLError("expected %s but found %s" % (what, self.describe(t)))
        self.pos += 1
        return t.value

    def expect_end(self):
        if not self.at_end():
            raise DSLError("unexpected trailing %s" % self.describe(self.peek()))

    @staticmethod
    def describe(t):
        if t is None:
            return "end of statement"
        if t.kind == "STR":
            return "'%s' at line %d" % (t.value, t.line)
        return "%r at line %d" % (t.raw or t.value, t.line)

    # expression grammar ---------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.next()
            right = self.parse_and()
            left = ("or", left, right)
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.next()
            right = self.parse_not()
            left = ("and", left, right)
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.next()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t is not None and t.kind == "OP" and t.value in CMP_OPS:
            self.next()
            right = self.parse_add()
            node = ("cmp", t.value, left, right)
        elif t is not None and t.kind == "ID" and t.value == "in":
            self.next()
            right = self.parse_add()
            node = ("in", left, right)
        else:
            return left
        t2 = self.peek()
        if t2 is not None and ((t2.kind == "OP" and t2.value in CMP_OPS) or
                               (t2.kind == "ID" and t2.value == "in")):
            raise DSLError("chained comparisons are not allowed (line %d)" % t2.line)
        return node

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            right = self.parse_mul()
            left = ("arith", op, left, right)
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            right = self.parse_unary()
            left = ("arith", op, left, right)
        return left

    def parse_unary(self):
        if self.is_op("-"):
            self.next()
            return ("neg", self.parse_unary())
        if self.is_op("+"):
            self.next()
            return ("pos", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise DSLError("unexpected end of expression")
        if t.kind == "NUM":
            self.next()
            return ("lit", t.value, INT if isinstance(t.value, int) else FLOAT)
        if t.kind == "STR":
            self.next()
            return ("lit", t.value, STRING)
        if t.kind == "DUR":
            raise DSLError("invalid literal %r at line %d" % (t.value, t.line))
        if t.kind == "ID":
            if t.value == "true":
                self.next()
                return ("lit", True, BOOL)
            if t.value == "false":
                self.next()
                return ("lit", False, BOOL)
            if t.value == "in":
                raise DSLError("unexpected 'in' at line %d" % t.line)
            self.next()
            if self.is_op("("):
                return self.parse_call(t)
            return ("col", t.value)
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        raise DSLError("unexpected %s" % self.describe(t))

    def parse_call(self, name_tok):
        name = name_tok.value
        if name not in FUNCS:
            raise DSLError("unknown function %r at line %d" % (name, name_tok.line))
        self.expect_op("(")
        args = []
        if not self.is_op(")"):
            args.append(self.parse_expr())
            while self.is_op(","):
                self.next()
                args.append(self.parse_expr())
        self.expect_op(")")
        arity = FUNCS[name]
        if isinstance(arity, tuple):
            ok = arity[0] <= len(args) <= arity[1]
        else:
            ok = len(args) == arity
        if not ok:
            raise DSLError("wrong number of arguments for %s() at line %d" % (name, name_tok.line))
        return ("call", name, args)


def parse_duration(tok):
    if tok.kind == "DUR":
        m = re.fullmatch(r"(\d+)([mhd])", tok.value)
        if m:
            amount = int(m.group(1))
            if amount <= 0:
                raise DSLError("window duration must be positive")
            mult = {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
            return amount * mult, tok.value
    raise DSLError("invalid duration literal %s" % Parser.describe(tok))


def parse_program(text):
    toks = tokenize(text)
    stmts = split_statements(toks)
    program = []
    seen = {"group_by": 0, "window": 0, "aggregate": 0}
    for st in stmts:
        p = Parser(st)
        head = p.next()
        if head.kind != "ID" or head.value not in STATEMENTS:
            raise DSLError("unknown statement %s" % Parser.describe(head))
        kw = head.value
        if kw == "filter":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(")")
            p.expect_end()
            program.append(("filter", e))
        elif kw == "apply":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(",")
            name = p.expect_ident("new column name")
            if name in RESERVED:
                raise DSLError("invalid column name %r" % name)
            p.expect_op(")")
            p.expect_end()
            program.append(("apply", e, name))
        elif kw == "group_by":
            seen["group_by"] += 1
            if seen["group_by"] > 1:
                raise DSLError("multiple group_by statements")
            p.expect_op("(")
            cols = []
            if p.is_op("["):
                p.next()
                cols.append(p.expect_ident("column name"))
                while p.is_op(","):
                    p.next()
                    cols.append(p.expect_ident("column name"))
                p.expect_op("]")
            else:
                cols.append(p.expect_ident("column name"))
            p.expect_op(")")
            p.expect_end()
            for c in cols:
                if c in RESERVED:
                    raise DSLError("invalid column name %r" % c)
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate column in group_by")
            program.append(("group_by", cols))
        elif kw == "window":
            seen["window"] += 1
            if seen["window"] > 1:
                raise DSLError("multiple window statements")
            p.expect_op("(")
            secs, raw = parse_duration(p.next())
            p.expect_op(")")
            p.expect_end()
            program.append(("window", secs))
        elif kw == "aggregate":
            seen["aggregate"] += 1
            if seen["aggregate"] > 1:
                raise DSLError("multiple aggregate statements")
            aggs = []
            aliases = set()
            while True:
                fn = p.expect_ident("aggregate function")
                if fn not in AGG_FUNCS:
                    raise DSLError("unknown aggregate function %r" % fn)
                p.expect_op("(")
                if p.is_op("*"):
                    p.next()
                    if fn != "count":
                        raise DSLError("only count(*) may use '*'")
                    col = None
                else:
                    col = p.expect_ident("column name")
                    if col in RESERVED:
                        raise DSLError("invalid column name %r" % col)
                p.expect_op(")")
                as_kw = p.expect_ident("'as'")
                if as_kw != "as":
                    raise DSLError("expected 'as' but found %r" % as_kw)
                alias = p.expect_ident("alias")
                if alias in RESERVED:
                    raise DSLError("invalid alias %r" % alias)
                if alias in aliases:
                    raise DSLError("duplicate alias %r" % alias)
                aliases.add(alias)
                aggs.append((fn, col, alias))
                if p.at_end():
                    break
                p.expect_op(",")
            program.append(("aggregate", aggs))
    if seen["aggregate"] != 1:
        raise DSLError("exactly one aggregate statement is required")
    return program


# ---------------------------------------------------------------------------
# Timestamp parsing
# ---------------------------------------------------------------------------

ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[Tt ](\d{2})(?::(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?)?"
    r"\s*(Z|z|[+-]\d{2}(?::?\d{2})?)?$"
)


def make_tz_offset(s):
    if s in ("Z", "z"):
        return UTC
    sign = 1 if s[0] == "+" else -1
    body = s[1:].replace(":", "")
    hh = int(body[:2])
    mm = int(body[2:4]) if len(body) > 2 else 0
    if hh > 23 or mm > 59:
        raise ValueError("bad offset")
    return timezone(sign * timedelta(hours=hh, minutes=mm))


def parse_iso(s, default_tz):
    m = ISO_RE.match(s.strip())
    if not m:
        raise ValueError("invalid ISO 8601 timestamp %r" % s)
    y, mo, d, hh, mi, ss, frac, off = m.groups()
    us = 0
    if frac:
        us = int((frac + "000000")[:6])
    dt = datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0), us)
    if off:
        dt = dt.replace(tzinfo=make_tz_offset(off))
    else:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def parse_with_format(s, fmt, default_tz):
    dt = datetime.strptime(s.strip(), fmt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def format_ts(dt):
    dt = dt.astimezone(UTC)
    if dt.microsecond:
        frac = ("%06d" % dt.microsecond).rstrip("0")
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + "." + frac + "Z"
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_us(dt):
    return (dt - EPOCH) // timedelta(microseconds=1)


# ---------------------------------------------------------------------------
# CSV loading
# ---------------------------------------------------------------------------

KNOWN_TYPES = {
    "timestamp": TIMESTAMP,
    "location": STRING,
    "item": STRING,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STRING,
    "category": STRING,
}

INT_RE = re.compile(r"^[+-]?\d+$")


def parse_float(s):
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("non-finite number")
    return v


def infer_type(values):
    nonempty = [v.strip() for v in values if v is not None and v.strip() != ""]
    if not nonempty:
        return STRING
    if all(INT_RE.match(v) for v in nonempty):
        return INT
    try:
        for v in nonempty:
            parse_float(v)
        return FLOAT
    except ValueError:
        pass
    if all(v.lower() in ("true", "false") for v in nonempty):
        return BOOL
    return STRING


class Dataset:
    def __init__(self, columns, types, rows, col_errors):
        self.columns = columns
        self.types = types          # col -> type
        self.rows = rows            # list of dicts
        self.col_errors = col_errors  # col -> message


def load_csv(path, default_tz, ts_format):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            data = f.read()
    except FileNotFoundError:
        raise IOErr("CSV file not found: %s" % path)
    except IsADirectoryError:
        raise IOErr("CSV path is a directory: %s" % path)
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr("cannot read CSV file %s: %s" % (path, e))
    try:
        reader = csv.reader(io.StringIO(data, newline=""))
        all_rows = list(reader)
    except csv.Error as e:
        raise IOErr("malformed CSV: %s" % e)
    # drop fully-empty rows
    all_rows = [r for r in all_rows if r and any(c != "" for c in r)]
    if not all_rows:
        raise IOErr("CSV file is empty (header row required)")
    header = [h.strip() for h in all_rows[0]]
    body = all_rows[1:]
    ncol = len(header)
    raw_cols = {}
    for i, h in enumerate(header):
        if h in raw_cols:
            continue
        raw_cols[h] = [(r[i] if i < len(r) else None) for r in body]

    types = {}
    col_errors = {}
    parsed = {}
    for h, vals in raw_cols.items():
        t = KNOWN_TYPES.get(h)
        if t is None:
            t = infer_type(vals)
        types[h] = t
        out = []
        err = None
        for rownum, v in enumerate(vals, start=2):
            if v is None:
                out.append(None)
                continue
            if t == STRING:
                out.append(v)
                continue
            sv = v.strip()
            if sv == "":
                out.append(None)
                continue
            try:
                if t == FLOAT:
                    out.append(parse_float(sv))
                elif t == INT:
                    out.append(int(sv))
                elif t == BOOL:
                    out.append(sv.lower() == "true")
                elif t == TIMESTAMP:
                    if ts_format:
                        out.append(parse_with_format(sv, ts_format, default_tz))
                    else:
                        out.append(parse_iso(sv, default_tz))
            except (ValueError, OverflowError) as e:
                if err is None:
                    err = "column '%s' row %d: cannot parse %r as %s" % (h, rownum, v, t)
                out.append(None)
        parsed[h] = out
        if err:
            col_errors[h] = err

    names = list(raw_cols.keys())
    rows = []
    for i in range(len(body)):
        rows.append({h: parsed[h][i] for h in names})
    return Dataset(names, types, rows, col_errors)


# ---------------------------------------------------------------------------
# Compilation (type checking) of expressions
# ---------------------------------------------------------------------------

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("numeric operation produced a non-finite value")
    return v


def round_half_away(x, digits):
    if x is None:
        return None
    try:
        d = Decimal(repr(float(x)))
        q = Decimal(1).scaleb(-digits)
        ctx = Context(prec=1000)
        r = d.quantize(q, rounding=ROUND_HALF_UP, context=ctx)
        return check_finite(float(r))
    except (InvalidOperation, OverflowError) as e:
        raise RuntimeErr("round failed: %s" % e)


def const_int(node):
    if node[0] == "lit" and node[2] == INT:
        return node[1]
    if node[0] == "neg":
        v = const_int(node[1])
        return None if v is None else -v
    if node[0] == "pos":
        return const_int(node[1])
    return None


class Schema:
    def __init__(self, types, col_errors):
        self.types = dict(types)
        self.col_errors = dict(col_errors)

    def lookup(self, name):
        if name not in self.types:
            raise TypeErr("unknown column '%s'" % name)
        if name in self.col_errors:
            raise TypeErr(self.col_errors[name])
        return self.types[name]


def type_name(t):
    return "number" if t in NUMERIC else t


def compile_expr(node, schema):
    kind = node[0]
    if kind == "lit":
        v = node[1]
        return node[2], (lambda row, v=v: v)
    if kind == "col":
        name = node[1]
        t = schema.lookup(name)
        return t, (lambda row, name=name: row.get(name))
    if kind in ("neg", "pos"):
        t, f = compile_expr(node[1], schema)
        if not is_numeric(t):
            raise TypeErr("unary %s requires a number, got %s" % ("-" if kind == "neg" else "+", type_name(t)))
        if kind == "pos":
            return t, f

        def neg(row, f=f):
            v = f(row)
            return None if v is None else -v
        return t, neg
    if kind == "arith":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        if not is_numeric(lt) or not is_numeric(rt):
            raise TypeErr("operator '%s' requires numbers, got %s and %s" % (op, type_name(lt), type_name(rt)))
        if op == "/":
            rtype = FLOAT
        elif lt == INT and rt == INT:
            rtype = INT
        else:
            rtype = FLOAT

        def arith(row, op=op, lf=lf, rf=rf):
            a = lf(row)
            b = rf(row)
            if a is None or b is None:
                return None
            try:
                if op == "+":
                    r = a + b
                elif op == "-":
                    r = a - b
                elif op == "*":
                    r = a * b
                else:
                    if b == 0:
                        raise RuntimeErr("division by zero")
                    r = a / b
            except OverflowError:
                raise RuntimeErr("numeric overflow")
            return check_finite(r)
        return rtype, arith
    if kind == "cmp":
        op = node[1]
        lt, lf = compile_expr(node[2], schema)
        rt, rf = compile_expr(node[3], schema)
        compatible = (is_numeric(lt) and is_numeric(rt)) or (lt == rt and lt in (STRING, TIMESTAMP, BOOL))
        if not compatible:
            raise TypeErr("cannot compare %s with %s using '%s'" % (type_name(lt), type_name(rt), op))
        if lt == BOOL and op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        cmpf = {
            "<": lambda a, b: a < b,
            "<=": lambda a, b: a <= b,
            ">": lambda a, b: a > b,
            ">=": lambda a, b: a >= b,
            "==": lambda a, b: a == b,
            "!=": lambda a, b: a != b,
        }[op]

        def cmp(row, lf=lf, rf=rf, cmpf=cmpf):
            a = lf(row)
            b = rf(row)
            if a is None or b is None:
                return None
            return cmpf(a, b)
        return BOOL, cmp
    if kind == "in":
        left, right = node[1], node[2]
        if not (left[0] == "lit" and left[2] == STRING):
            raise TypeErr("left operand of 'in' must be a string literal")
        if right[0] != "col":
            raise TypeErr("right operand of 'in' must be a string column")
        rt, rf = compile_expr(right, schema)
        if rt != STRING:
            raise TypeErr("right operand of 'in' must be a string column, got %s" % type_name(rt))
        lit = left[1]

        def inf(row, lit=lit, rf=rf):
            v = rf(row)
            if v is None:
                return None
            return lit in v
        return BOOL, inf
    if kind in ("and", "or"):
        lt, lf = compile_expr(node[1], schema)
        rt, rf = compile_expr(node[2], schema)
        if lt != BOOL or rt != BOOL:
            raise TypeErr("operator '%s' requires booleans, got %s and %s"
                          % ("&" if kind == "and" else "|", type_name(lt), type_name(rt)))
        if kind == "and":
            def andf(row, lf=lf, rf=rf):
                a = lf(row)
                if a is False:
                    return False
                b = rf(row)
                if a is None or b is None:
                    return False if b is False else None
                return bool(b)
            return BOOL, andf

        def orf(row, lf=lf, rf=rf):
            a = lf(row)
            if a is True:
                return True
            b = rf(row)
            if b is True:
                return True
            if a is None or b is None:
                return None
            return False
        return BOOL, orf
    if kind == "not":
        t, f = compile_expr(node[1], schema)
        if t != BOOL:
            raise TypeErr("operator '!' requires a boolean, got %s" % type_name(t))

        def notf(row, f=f):
            v = f(row)
            return None if v is None else (not v)
        return BOOL, notf
    if kind == "call":
        name, args = node[1], node[2]
        at, af = compile_expr(args[0], schema)
        if name == "len":
            if at != STRING:
                raise TypeErr("len() requires a string, got %s" % type_name(at))
            return INT, (lambda row, af=af: None if af(row) is None else len(af(row)))
        if name in ("day", "month", "year"):
            if at != TIMESTAMP:
                raise TypeErr("%s() requires a timestamp, got %s" % (name, type_name(at)))

            def part(row, af=af, name=name):
                v = af(row)
                if v is None:
                    return None
                return getattr(v, name)
            return INT, part
        if name == "round":
            if not is_numeric(at):
                raise TypeErr("round() requires a number, got %s" % type_name(at))
            digits = 0
            if len(args) == 2:
                dt, _ = compile_expr(args[1], schema)
                if dt != INT:
                    raise TypeErr("round() digits must be an integer, got %s" % type_name(dt))
                digits = const_int(args[1])
                if digits is None:
                    raise TypeErr("round() digits must be an integer literal")
                if abs(digits) > 400:
                    raise RuntimeErr("round() digits out of range")
            return FLOAT, (lambda row, af=af, d=digits: round_half_away(af(row), d))
    raise DSLError("unsupported expression")


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def agg_compute(fn, values, count_all):
    if fn == "count":
        return count_all if values is None else len(values)
    n = len(values)
    if n == 0:
        return None
    if fn == "sum":
        r = 0
        for v in values:
            r += v
        return r
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        s = 0
        for v in values:
            s += v
        return s / n
    if fn == "median":
        sv = sorted(values)
        mid = n // 2
        if n % 2 == 1:
            return sv[mid]
        return (sv[mid - 1] + sv[mid]) / 2
    if fn in ("var", "std"):
        s = 0
        for v in values:
            s += v
        mean = s / n
        acc = 0.0
        for v in values:
            d = v - mean
            acc += d * d
        var = acc / n
        if fn == "var":
            return var
        return math.sqrt(var)
    raise DSLError("unknown aggregate %s" % fn)


def to_json_value(v):
    if isinstance(v, datetime):
        return format_ts(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise RuntimeErr("result is not a finite number")
        return v
    return v


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def run(program, ds):
    schema = Schema(ds.types, ds.col_errors)
    rows = ds.rows
    group_cols = None
    window_secs = None
    aggs = None
    for st in program:
        kind = st[0]
        if kind == "filter":
            t, f = compile_expr(st[1], schema)
            if t != BOOL:
                raise TypeErr("filter expression must be boolean, got %s" % type_name(t))
            st_ = ("filter_c", f)
        elif kind == "apply":
            t, f = compile_expr(st[1], schema)
            schema.types[st[2]] = t
            schema.col_errors.pop(st[2], None)
            st_ = ("apply_c", f, st[2])
        elif kind == "group_by":
            group_cols = st[1]
            continue
        elif kind == "window":
            window_secs = st[1]
            continue
        else:
            aggs = st[1]
            continue
        # execute immediately (pipeline order)
        if st_[0] == "filter_c":
            f = st_[1]
            rows = [r for r in rows if f(r) is True]
        else:
            f, name = st_[1], st_[2]
            new_rows = []
            for r in rows:
                v = f(r)
                nr = dict(r)
                nr[name] = v
                new_rows.append(nr)
            rows = new_rows

    # validate group/window/aggregate against final schema
    if group_cols:
        for c in group_cols:
            schema.lookup(c)
    if window_secs is not None:
        t = schema.lookup("timestamp")
        if t != TIMESTAMP:
            raise TypeErr("window requires 'timestamp' to be a timestamp column")
    for fn, col, alias in aggs:
        if col is None:
            continue
        t = schema.lookup(col)
        if not is_numeric(t):
            raise TypeErr("%s(%s) requires a numeric column, got %s" % (fn, col, type_name(t)))

    def compute(group_rows):
        out = {}
        for fn, col, alias in sorted(aggs, key=lambda a: a[2]):
            if col is None:
                vals = None
            else:
                vals = [r.get(col) for r in group_rows]
                vals = [v for v in vals if v is not None]
            try:
                res = agg_compute(fn, vals, len(group_rows))
            except OverflowError:
                raise RuntimeErr("numeric overflow in aggregate")
            out[alias] = to_json_value(res)
        return out

    if not group_cols and window_secs is None:
        return compute(rows)

    width_us = window_secs * 1000000 if window_secs is not None else None
    buckets = {}
    for r in rows:
        if width_us is not None:
            ts = r.get("timestamp")
            if ts is None:
                continue
            ws = (epoch_us(ts) // width_us) * width_us
        else:
            ws = None
        gk = tuple(r.get(c) for c in group_cols) if group_cols else ()
        buckets.setdefault((ws, gk), []).append(r)

    def key(k):
        ws, gk = k
        return (ws if ws is not None else 0, tuple(sort_key_value(v) for v in gk))

    result = []
    for k in sorted(buckets.keys(), key=key):
        ws, gk = k
        obj = {}
        if ws is not None:
            start = EPOCH + timedelta(microseconds=ws)
            end = start + timedelta(microseconds=width_us)
            obj["window_start"] = format_ts(start)
            obj["window_end"] = format_ts(end)
        if group_cols:
            for c, v in zip(group_cols, gk):
                obj[c] = to_json_value(v)
        for a, v in compute(buckets[k]).items():
            obj[a] = v
        result.append(obj)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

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

        # read DSL
        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as e:
                raise IOErr("cannot read DSL from stdin: %s" % e)
        else:
            try:
                with open(args.dsl, "r", encoding="utf-8-sig") as f:
                    dsl_text = f.read()
            except FileNotFoundError:
                raise IOErr("DSL file not found: %s" % args.dsl)
            except (OSError, UnicodeDecodeError) as e:
                raise IOErr("cannot read DSL file %s: %s" % (args.dsl, e))

        program = parse_program(dsl_text)

        # timezone
        if args.tz.upper() in ("UTC", "Z"):
            tz = UTC
        else:
            try:
                tz = ZoneInfo(args.tz)
            except Exception:
                raise IOErr("unknown timezone: %s" % args.tz)

        ds = load_csv(args.csv, tz, args.timestamp_format)
        result = run(program, ds)

        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError as e:
            raise RuntimeErr("result is not finite: %s" % e)
        text += "\n"
        if args.out is None or args.out == "-":
            sys.stdout.write(text)
            sys.stdout.flush()
        else:
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text)
            except OSError as e:
                raise IOErr("cannot write output %s: %s" % (args.out, e))
        return 0
    except MTLError as e:
        msg = " ".join(str(e.message).splitlines())
        sys.stderr.write("ERROR:%s:%s\n" % (e.kind, msg))
        return e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nested too deeply\n")
        return 1
    except Exception as e:  # unexpected
        sys.stderr.write("ERROR:runtime_error:%s\n" % (" ".join(str(e).splitlines()) or type(e).__name__))
        return 4


if __name__ == "__main__":
    sys.exit(main())
