#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import io
import json
import math
import re
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None
    ZoneInfoNotFoundError = Exception


# ---------------------------------------------------------------- errors

class MTLError(Exception):
    kind = "runtime_error"
    code = 4


class BadDSL(MTLError):
    kind = "bad_dsl"
    code = 1


class TypeErr(MTLError):
    kind = "type_error"
    code = 2


class BadIO(MTLError):
    kind = "bad_io"
    code = 3


class RuntimeErr(MTLError):
    kind = "runtime_error"
    code = 4


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# ---------------------------------------------------------------- lexer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|\[|\]|,|\*|\+|-|/)
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value", "pos")

    def __init__(self, type_, value, pos):
        self.type, self.value, self.pos = type_, value, pos

    def __repr__(self):
        return f"{self.type}:{self.value!r}"


def tokenize(text):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                raise BadDSL(f"unterminated string literal at position {i}")
            s = text[i + 1:j]
            if "\\" in s:
                raise BadDSL("escape sequences are not allowed in string literals")
            toks.append(Tok("str", s, i))
            i = j + 1
            continue
        m = TOKEN_RE.match(text, i)
        if not m:
            raise BadDSL(f"unexpected character {c!r} at position {i}")
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "num":
            # a number immediately followed by an identifier char is malformed
            end = m.end()
            if end < n and (text[end].isalnum() or text[end] == "_"):
                raise BadDSL(f"malformed number near {text[i:end + 1]!r}")
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val), i))
            else:
                toks.append(Tok("float", float(val), i))
        elif kind == "ident":
            if val in ("true", "false"):
                toks.append(Tok("bool", val == "true", i))
            else:
                toks.append(Tok("ident", val, i))
        elif kind == "op":
            toks.append(Tok("op", val, i))
        i = m.end()
    toks.append(Tok("eof", None, n))
    return toks


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value, self.type = value, type_


class Col:
    def __init__(self, name):
        self.name = name


class Unary:
    def __init__(self, op, operand):
        self.op, self.operand = op, operand


class Binary:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Call:
    def __init__(self, name, args):
        self.name, self.args = name, args


TRANSFORMS = {"len", "day", "month", "year", "round"}
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_op(self, v, k=0):
        t = self.peek(k)
        return t.type == "op" and t.value == v

    def is_ident(self, v=None, k=0):
        t = self.peek(k)
        return t.type == "ident" and (v is None or t.value == v)

    def expect_op(self, v):
        t = self.next()
        if t.type != "op" or t.value != v:
            raise BadDSL(f"expected {v!r} but found {self._desc(t)}")
        return t

    def expect_ident(self, what="identifier"):
        t = self.next()
        if t.type != "ident":
            raise BadDSL(f"expected {what} but found {self._desc(t)}")
        return t.value

    def expect_eof(self):
        t = self.peek()
        if t.type != "eof":
            raise BadDSL(f"unexpected trailing input {self._desc(t)}")

    @staticmethod
    def _desc(t):
        if t.type == "eof":
            return "end of statement"
        return repr(t.value)

    # expression grammar: or > and > not > comparison > additive > mult > unary minus > primary
    def parse_expr(self):
        left = self.parse_and()
        while self.is_op("|"):
            self.next()
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.is_op("&"):
            self.next()
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.is_op("!"):
            self.next()
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        t = self.peek()
        if t.type == "op" and t.value in CMP_OPS:
            self.next()
            right = self.parse_add()
            left = Binary(t.value, left, right)
        elif self.is_ident("in"):
            self.next()
            right = self.parse_add()
            left = Binary("in", left, right)
        t = self.peek()
        if (t.type == "op" and t.value in CMP_OPS) or self.is_ident("in"):
            raise BadDSL("chained comparisons are not allowed")
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+") or self.is_op("-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_neg()
        while self.is_op("*") or self.is_op("/"):
            op = self.next().value
            left = Binary(op, left, self.parse_neg())
        return left

    def parse_neg(self):
        if self.is_op("-"):
            self.next()
            operand = self.parse_neg()
            if isinstance(operand, Lit) and operand.type in NUMERIC:
                return Lit(-operand.value, operand.type)
            return Unary("-", operand)
        return self.parse_primary()

    def parse_primary(self):
        t = self.next()
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "str":
            return Lit(t.value, STR)
        if t.type == "bool":
            return Lit(t.value, BOOL)
        if t.type == "op" and t.value == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.type == "ident":
            if t.value == "in":
                raise BadDSL("unexpected keyword 'in'")
            if self.is_op("("):
                if t.value not in TRANSFORMS:
                    raise BadDSL(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.is_op(")"):
                    args.append(self.parse_expr())
                    while self.is_op(","):
                        self.next()
                        args.append(self.parse_expr())
                self.expect_op(")")
                return Call(t.value, args)
            return Col(t.value)
        raise BadDSL(f"unexpected {self._desc(t)} in expression")


# ---------------------------------------------------------------- statements

STATEMENT_KEYWORDS = ("filter", "apply", "group_by", "window", "aggregate")
DURATION_RE = re.compile(r"\s*(\d+)\s*([A-Za-z]+)\s*")
UNIT_SECONDS = {"m": 60, "h": 3600, "d": 86400}


def strip_comment(line):
    """Remove a # comment that is outside of a string literal."""
    in_str = False
    for idx, ch in enumerate(line):
        if ch == "'":
            in_str = not in_str
        elif ch == "#" and not in_str:
            return line[:idx]
    return line


def paren_depth(text):
    depth = 0
    in_str = False
    for ch in text:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth, in_str


def split_statements(text):
    lines = [strip_comment(l).strip() for l in text.splitlines()]
    stmts = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line:
            continue
        stmt = line
        while True:
            depth, in_str = paren_depth(stmt)
            if in_str:
                raise BadDSL("unterminated string literal")
            if depth <= 0 and not stmt.endswith(","):
                break
            # continuation needed: find next non-empty line
            while i < len(lines) and not lines[i]:
                i += 1
            if i >= len(lines):
                break
            stmt = stmt + " " + lines[i]
            i += 1
        stmts.append(stmt)
    return stmts


def parse_program(text):
    pipeline = []  # list of ("filter", expr) | ("apply", expr, name)
    group_by = None
    window = None
    aggregate = None
    for stmt in split_statements(text):
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", stmt)
        kw = m.group(1) if m else None
        if kw not in STATEMENT_KEYWORDS:
            raise BadDSL(f"unknown statement: {stmt!r}")
        if kw == "window":
            if window is not None:
                raise BadDSL("multiple window statements")
            wm = re.fullmatch(r"window\s*\((.*)\)\s*", stmt)
            if not wm:
                raise BadDSL(f"malformed window statement: {stmt!r}")
            dm = DURATION_RE.fullmatch(wm.group(1))
            if not dm:
                raise BadDSL(f"invalid duration literal: {wm.group(1).strip()!r}")
            unit = dm.group(2)
            if unit not in UNIT_SECONDS:
                raise BadDSL(f"invalid duration unit {unit!r} (allowed: m, h, d)")
            secs = int(dm.group(1)) * UNIT_SECONDS[unit]
            if secs <= 0:
                raise BadDSL("window duration must be positive")
            window = secs
            continue
        p = Parser(stmt)
        p.next()  # keyword
        if kw == "filter":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(")")
            p.expect_eof()
            pipeline.append(("filter", e))
        elif kw == "apply":
            p.expect_op("(")
            e = p.parse_expr()
            p.expect_op(",")
            name = p.expect_ident("new column name")
            p.expect_op(")")
            p.expect_eof()
            pipeline.append(("apply", e, name))
        elif kw == "group_by":
            if group_by is not None:
                raise BadDSL("multiple group_by statements")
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
            p.expect_eof()
            if len(set(cols)) != len(cols):
                raise BadDSL("duplicate column in group_by")
            group_by = cols
        elif kw == "aggregate":
            if aggregate is not None:
                raise BadDSL("multiple aggregate statements")
            aggs = []
            while True:
                fn = p.expect_ident("aggregate function")
                if fn not in AGG_FUNCS:
                    raise BadDSL(f"unknown aggregate function {fn!r}")
                p.expect_op("(")
                if p.is_op("*"):
                    p.next()
                    col = None
                    if fn != "count":
                        raise BadDSL(f"{fn}(*) is not allowed; only count(*)")
                else:
                    col = p.expect_ident("column name")
                p.expect_op(")")
                if not p.is_ident("as"):
                    raise BadDSL(f"missing alias for {fn}(...)")
                p.next()
                alias = p.expect_ident("alias")
                aggs.append((fn, col, alias))
                if p.is_op(","):
                    p.next()
                    continue
                break
            p.expect_eof()
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise BadDSL("duplicate aggregate alias")
            aggregate = aggs
    if aggregate is None:
        raise BadDSL("missing aggregate statement")
    return pipeline, group_by, window, aggregate


# ---------------------------------------------------------------- type checking

def type_of(e, schema):
    if isinstance(e, Lit):
        return e.type
    if isinstance(e, Col):
        if e.name not in schema:
            raise TypeErr(f"unknown column {e.name!r}")
        return schema[e.name]
    if isinstance(e, Unary):
        t = type_of(e.operand, schema)
        if e.op == "!":
            if t != BOOL:
                raise TypeErr(f"'!' requires boolean operand, got {t}")
            return BOOL
        if t not in NUMERIC:
            raise TypeErr(f"unary '-' requires numeric operand, got {t}")
        return t
    if isinstance(e, Binary):
        if e.op == "in":
            if not (isinstance(e.left, Lit) and e.left.type == STR):
                raise TypeErr("'in' requires a string literal on the left")
            if isinstance(e.right, Lit):
                raise TypeErr("'in' requires a string column on the right")
            rt = type_of(e.right, schema)
            if rt != STR:
                raise TypeErr(f"'in' requires a string column on the right, got {rt}")
            return BOOL
        lt = type_of(e.left, schema)
        rt = type_of(e.right, schema)
        if e.op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"{e.op!r} requires boolean operands, got {lt} and {rt}")
            return BOOL
        if e.op in CMP_OPS:
            if kind_of(lt) != kind_of(rt):
                raise TypeErr(f"cannot compare {lt} with {rt}")
            if lt == BOOL and e.op not in ("==", "!="):
                raise TypeErr("booleans only support == and !=")
            return BOOL
        # arithmetic
        if lt not in NUMERIC or rt not in NUMERIC:
            raise TypeErr(f"arithmetic {e.op!r} requires numeric operands, got {lt} and {rt}")
        if e.op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(e, Call):
        args = [type_of(a, schema) for a in e.args]
        if e.name == "len":
            if len(args) != 1:
                raise TypeErr("len() takes exactly one argument")
            if args[0] != STR:
                raise TypeErr(f"len() requires a string argument, got {args[0]}")
            return INT
        if e.name in ("day", "month", "year"):
            if len(args) != 1:
                raise TypeErr(f"{e.name}() takes exactly one argument")
            if args[0] != TS:
                raise TypeErr(f"{e.name}() requires a timestamp argument, got {args[0]}")
            return INT
        if e.name == "round":
            if len(args) not in (1, 2):
                raise TypeErr("round() takes one or two arguments")
            if args[0] not in NUMERIC:
                raise TypeErr(f"round() requires a numeric argument, got {args[0]}")
            if len(args) == 2 and args[1] != INT:
                raise TypeErr(f"round() digits must be an integer, got {args[1]}")
            return FLOAT
    raise TypeErr("invalid expression")


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("cannot round non-finite number")
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    try:
        r = d.quantize(q, rounding=ROUND_HALF_UP)
    except Exception:
        r = d
    return float(r)


def evaluate(e, row):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row[e.name]
    if isinstance(e, Unary):
        v = evaluate(e.operand, row)
        return (not v) if e.op == "!" else -v
    if isinstance(e, Binary):
        op = e.op
        if op == "&":
            return bool(evaluate(e.left, row)) and bool(evaluate(e.right, row))
        if op == "|":
            return bool(evaluate(e.left, row)) or bool(evaluate(e.right, row))
        lv = evaluate(e.left, row)
        rv = evaluate(e.right, row)
        if op == "in":
            return lv in rv
        if op == "==":
            return lv == rv
        if op == "!=":
            return lv != rv
        if op == "<":
            return lv < rv
        if op == "<=":
            return lv <= rv
        if op == ">":
            return lv > rv
        if op == ">=":
            return lv >= rv
        if op == "+":
            r = lv + rv
        elif op == "-":
            r = lv - rv
        elif op == "*":
            r = lv * rv
        elif op == "/":
            if rv == 0:
                raise RuntimeErr("division by zero")
            r = lv / rv
        else:
            raise RuntimeErr(f"unknown operator {op}")
        if isinstance(r, float) and not math.isfinite(r):
            raise RuntimeErr("non-finite result in expression")
        return r
    if isinstance(e, Call):
        args = [evaluate(a, row) for a in e.args]
        if e.name == "len":
            return len(args[0])
        if e.name == "day":
            return args[0].day
        if e.name == "month":
            return args[0].month
        if e.name == "year":
            return args[0].year
        if e.name == "round":
            digits = args[1] if len(args) > 1 else 0
            return round_half_away(args[0], digits)
    raise RuntimeErr("invalid expression")


# ---------------------------------------------------------------- CSV loading

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
INT_RE = re.compile(r"[+-]?\d+")


def parse_float(s):
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return v


def make_ts_parser(tz, fmt):
    def parse(s):
        s = s.strip()
        try:
            if fmt:
                dt = datetime.strptime(s, fmt)
            else:
                iso = s[:-1] + "+00:00" if s[-1:] in ("Z", "z") else s
                dt = datetime.fromisoformat(iso)
        except ValueError:
            raise BadIO(f"invalid timestamp {s!r}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse


def load_csv(text, tz, fmt):
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise BadIO("CSV is empty (header row required)")
    except csv.Error as ex:
        raise BadIO(f"malformed CSV: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise BadIO("duplicate column names in CSV header")
    required = ["timestamp", "location", "item", "price", "quantity", "unit", "category"]
    missing = [c for c in required if c not in header]
    if missing:
        raise BadIO(f"CSV missing required columns: {', '.join(missing)}")
    raw = []
    try:
        for lineno, rec in enumerate(reader, start=2):
            if not rec or all(not f.strip() for f in rec):
                continue
            if len(rec) != len(header):
                raise BadIO(f"CSV line {lineno}: expected {len(header)} fields, got {len(rec)}")
            raw.append(rec)
    except csv.Error as ex:
        raise BadIO(f"malformed CSV: {ex}")

    # determine schema
    schema = {}
    for idx, name in enumerate(header):
        if name == "timestamp":
            schema[name] = TS
        elif name in ("price", "quantity"):
            schema[name] = FLOAT
        elif name in ("location", "item", "unit", "category"):
            schema[name] = STR
        else:
            vals = [r[idx].strip() for r in raw]
            if vals and all(INT_RE.fullmatch(v) for v in vals):
                schema[name] = INT
            elif vals and all(parse_float(v) is not None for v in vals):
                schema[name] = FLOAT
            else:
                schema[name] = STR

    ts_parse = make_ts_parser(tz, fmt)
    rows = []
    for rec in raw:
        row = {}
        for idx, name in enumerate(header):
            v = rec[idx]
            t = schema[name]
            if t == TS:
                row[name] = ts_parse(v)
            elif t == FLOAT:
                f = parse_float(v.strip())
                if f is None:
                    raise BadIO(f"invalid number {v!r} in column {name!r}")
                row[name] = f
            elif t == INT:
                row[name] = int(v.strip())
            else:
                row[name] = v
        rows.append(row)
    return schema, rows


# ---------------------------------------------------------------- aggregation

def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("aggregate produced a non-finite number")
    return v


def compute_agg(fn, values, n_rows):
    if fn == "count":
        return n_rows
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        return check_finite(sum(values))
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        s = check_finite(float(sum(values)))
        return check_finite(s / n)
    if fn == "median":
        sv = sorted(values)
        mid = n // 2
        if n % 2:
            return sv[mid]
        return check_finite((sv[mid - 1] + sv[mid]) / 2)
    if fn in ("var", "std"):
        mean = check_finite(float(sum(values)) / n)
        var = check_finite(sum((v - mean) ** 2 for v in values) / n)
        return var if fn == "var" else check_finite(math.sqrt(var))
    raise RuntimeErr(f"unknown aggregate {fn}")


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    return v


def run(dsl_text, csv_text, tz, fmt):
    pipeline, group_by, window, aggs = parse_program(dsl_text)
    schema, rows = load_csv(csv_text, tz, fmt)

    # static type checking through the pipeline
    schema = dict(schema)
    for st in pipeline:
        if st[0] == "filter":
            t = type_of(st[1], schema)
            if t != BOOL:
                raise TypeErr(f"filter expression must be boolean, got {t}")
        else:
            schema[st[2]] = type_of(st[1], schema)
    for col in group_by or []:
        if col not in schema:
            raise TypeErr(f"unknown group_by column {col!r}")
    if window is not None and schema.get("timestamp") != TS:
        raise TypeErr("window requires a timestamp column 'timestamp'")
    for fn, col, alias in aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}() requires a numeric column, {col!r} is {schema[col]}")

    # execute row pipeline
    out_rows = []
    for row in rows:
        keep = True
        for st in pipeline:
            if st[0] == "filter":
                if not evaluate(st[1], row):
                    keep = False
                    break
            else:
                row[st[2]] = evaluate(st[1], row)
        if keep:
            out_rows.append(row)

    def agg_record(members):
        rec = {}
        for fn, col, alias in sorted(aggs, key=lambda a: a[2]):
            values = [] if col is None else [r[col] for r in members]
            rec[alias] = compute_agg(fn, values, len(members))
        return rec

    if group_by is None and window is None:
        return agg_record(out_rows)

    width_us = window * 1_000_000 if window is not None else None
    groups = {}
    for row in out_rows:
        key = []
        if window is not None:
            delta = row["timestamp"] - EPOCH
            us = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
            key.append(us // width_us)
        for col in group_by or []:
            key.append(row[col])
        groups.setdefault(tuple(key), []).append(row)

    result = []
    for key in sorted(groups.keys()):
        rec = {}
        k = list(key)
        if window is not None:
            idx = k.pop(0)
            start = EPOCH + timedelta(microseconds=idx * width_us)
            rec["window_start"] = fmt_ts(start)
            rec["window_end"] = fmt_ts(start + timedelta(seconds=window))
        for col, val in zip(group_by or [], k):
            rec[col] = to_json_value(val)
        rec.update(agg_record(groups[key]))
        result.append(rec)
    return result


# ---------------------------------------------------------------- CLI

class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise BadIO(f"invalid arguments: {message}")


def read_text(path, what):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as ex:
        raise BadIO(f"cannot read {what} {path!r}: {ex}")


def main(argv=None):
    try:
        ap = ArgParser(prog="mtl.py", add_help=True)
        ap.add_argument("--csv", required=True)
        ap.add_argument("--dsl", required=True)
        ap.add_argument("--out")
        ap.add_argument("--tz", default="UTC")
        ap.add_argument("--timestamp-format", dest="timestamp_format")
        args = ap.parse_args(argv)

        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise BadIO(f"cannot read DSL from stdin: {ex}")
        else:
            dsl_text = read_text(args.dsl, "DSL file")
        csv_text = read_text(args.csv, "CSV file")

        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            try:
                tz = ZoneInfo(args.tz)
            except (ZoneInfoNotFoundError, ValueError, OSError) as ex:
                raise BadIO(f"unknown timezone {args.tz!r}: {ex}")

        result = run(dsl_text, csv_text, tz, args.timestamp_format)
        try:
            payload = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError:
            raise RuntimeErr("result contains non-finite numbers")

        if args.out and args.out != "-":
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(payload + "\n")
            except OSError as ex:
                raise BadIO(f"cannot write output {args.out!r}: {ex}")
        else:
            sys.stdout.write(payload + "\n")
        return 0
    except MTLError as ex:
        msg = str(ex).replace("\n", " ")
        sys.stderr.write(f"ERROR:{ex.kind}:{msg}\n")
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression nesting too deep\n")
        return 1
    except Exception as ex:  # noqa: BLE001
        msg = f"{type(ex).__name__}: {ex}".replace("\n", " ")
        sys.stderr.write(f"ERROR:runtime_error:{msg}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
