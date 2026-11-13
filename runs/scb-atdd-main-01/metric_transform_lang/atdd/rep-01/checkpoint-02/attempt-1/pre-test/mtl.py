#!/usr/bin/env python3
"""MTL: a small file-based metric transformation language CLI."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone, timedelta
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

    def __init__(self, message):
        super().__init__(message)
        self.message = message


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


class _ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise BadIO("invalid arguments: " + message)


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# ---------------------------------------------------------------- tokenizer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>'[^'\\]*')
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|,|\+|-|\*|/|\[|\])
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"Tok({self.type},{self.value!r})"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise BadDSL(f"unexpected character {text[pos]!r} in {text!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "string":
            toks.append(Tok("string", val[1:-1]))
        elif kind == "number":
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val)))
            else:
                toks.append(Tok("float", float(val)))
        elif kind == "ident":
            toks.append(Tok("ident", val))
        else:
            toks.append(Tok("op", val))
    toks.append(Tok("eof", None))
    return toks


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value = value
        self.type = type_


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


TRANSFORMS = {"len", "day", "month", "year", "round"}
AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
CMP_OPS = {"<", "<=", ">", ">=", "==", "!="}


class Parser:
    def __init__(self, text):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_op(self, *ops):
        t = self.peek()
        return t.type == "op" and t.value in ops

    def at_ident(self, name):
        t = self.peek()
        return t.type == "ident" and t.value == name

    def expect_op(self, op):
        t = self.next()
        if t.type != "op" or t.value != op:
            raise BadDSL(f"expected {op!r} in {self.text!r}")
        return t

    def expect_ident(self):
        t = self.next()
        if t.type != "ident":
            raise BadDSL(f"expected identifier in {self.text!r}")
        return t.value

    def expect_eof(self):
        if self.peek().type != "eof":
            raise BadDSL(f"unexpected trailing input in {self.text!r}")

    # expression grammar: or > and > not > comparison > additive > multiplicative > unary > primary
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.at_op("|"):
            self.next()
            left = Binary("|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.at_op("&"):
            self.next()
            left = Binary("&", left, self.parse_not())
        return left

    def parse_not(self):
        if self.at_op("!"):
            self.next()
            return Unary("!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        if self.at_op(*CMP_OPS):
            op = self.next().value
            right = self.parse_add()
            if self.at_op(*CMP_OPS):
                raise BadDSL(f"chained comparison not allowed in {self.text!r}")
            return Binary(op, left, right)
        if self.at_ident("in"):
            self.next()
            right = self.parse_add()
            return Binary("in", left, right)
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at_op("+", "-"):
            op = self.next().value
            left = Binary(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at_op("*", "/"):
            op = self.next().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            operand = self.parse_unary()
            if isinstance(operand, Lit) and operand.type in NUMERIC:
                return Lit(-operand.value, operand.type)
            return Unary("-", operand)
        if self.at_op("!"):
            self.next()
            return Unary("!", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.next()
        if t.type == "string":
            return Lit(t.value, STR)
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "ident":
            if t.value == "true":
                return Lit(True, BOOL)
            if t.value == "false":
                return Lit(False, BOOL)
            if t.value == "in":
                raise BadDSL(f"unexpected 'in' in {self.text!r}")
            if self.at_op("("):
                if t.value not in TRANSFORMS:
                    raise BadDSL(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.at_op(")"):
                    args.append(self.parse_expr())
                    while self.at_op(","):
                        self.next()
                        args.append(self.parse_expr())
                self.expect_op(")")
                return Call(t.value, args)
            return Col(t.value)
        if t.type == "op" and t.value == "(":
            e = self.parse_expr()
            self.expect_op(")")
            return e
        raise BadDSL(f"unexpected token in {self.text!r}")


# ---------------------------------------------------------------- statements

class FilterStmt:
    def __init__(self, expr):
        self.expr = expr


class ApplyStmt:
    def __init__(self, expr, name):
        self.expr = expr
        self.name = name


def strip_comment(line):
    in_str = False
    for i, ch in enumerate(line):
        if ch == "'":
            in_str = not in_str
        elif ch == "#" and not in_str:
            return line[:i]
    return line


def logical_lines(text):
    raw = [strip_comment(l).strip() for l in text.splitlines()]
    lines = [l for l in raw if l]
    out = []
    i = 0
    while i < len(lines):
        cur = lines[i]
        i += 1
        if re.match(r"aggregate\b", cur):
            while cur.rstrip().endswith(",") and i < len(lines):
                cur = cur + " " + lines[i]
                i += 1
        out.append(cur)
    return out


DURATION_UNITS = {"m": 60, "h": 3600, "d": 86400}


def parse_program(text):
    ops = []
    group_by = None
    window = None
    aggregate = None
    for line in logical_lines(text):
        m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)", line)
        if not m:
            raise BadDSL(f"cannot parse statement {line!r}")
        kw = m.group(1)
        if kw == "filter":
            p = Parser(line[m.end():])
            p.expect_op("(")
            expr = p.parse_expr()
            p.expect_op(")")
            p.expect_eof()
            ops.append(FilterStmt(expr))
        elif kw == "apply":
            p = Parser(line[m.end():])
            p.expect_op("(")
            expr = p.parse_expr()
            if not isinstance(expr, Call):
                raise BadDSL(f"apply requires a transform call in {line!r}")
            p.expect_op(",")
            name = p.expect_ident()
            if name in ("true", "false", "in"):
                raise BadDSL(f"invalid column name {name!r}")
            p.expect_op(")")
            p.expect_eof()
            ops.append(ApplyStmt(expr, name))
        elif kw == "group_by":
            if group_by is not None:
                raise BadDSL("multiple group_by statements")
            p = Parser(line[m.end():])
            p.expect_op("(")
            cols = []
            if p.at_op("["):
                p.next()
                cols.append(p.expect_ident())
                while p.at_op(","):
                    p.next()
                    cols.append(p.expect_ident())
                p.expect_op("]")
            else:
                cols.append(p.expect_ident())
            p.expect_op(")")
            p.expect_eof()
            if len(set(cols)) != len(cols):
                raise BadDSL("duplicate group_by column")
            group_by = cols
        elif kw == "window":
            if window is not None:
                raise BadDSL("multiple window statements")
            wm = re.fullmatch(r"window\s*\(\s*(\d+)\s*([A-Za-z]+)\s*\)", line)
            if not wm:
                raise BadDSL(f"invalid window statement {line!r}")
            n, unit = int(wm.group(1)), wm.group(2)
            if unit not in DURATION_UNITS:
                raise BadDSL(f"invalid duration unit {unit!r}")
            if n <= 0:
                raise BadDSL("window duration must be positive")
            window = n * DURATION_UNITS[unit]
        elif kw == "aggregate":
            if aggregate is not None:
                raise BadDSL("multiple aggregate statements")
            aggregate = parse_agg_list(line[m.end():])
        else:
            raise BadDSL(f"unknown statement {kw!r}")
    if aggregate is None:
        raise BadDSL("missing aggregate statement")
    return ops, group_by, window, aggregate


def parse_agg_list(text):
    p = Parser(text)
    aggs = []
    seen = set()
    while True:
        fn = p.expect_ident()
        if fn not in AGG_FUNCS:
            raise BadDSL(f"unknown aggregate function {fn!r}")
        p.expect_op("(")
        if p.at_op("*"):
            p.next()
            col = "*"
            if fn != "count":
                raise BadDSL(f"{fn}(*) is not allowed")
        else:
            col = p.expect_ident()
        p.expect_op(")")
        if not p.at_ident("as"):
            raise BadDSL(f"aggregate {fn} requires an alias")
        p.next()
        alias = p.expect_ident()
        if alias in seen:
            raise BadDSL(f"duplicate alias {alias!r}")
        seen.add(alias)
        aggs.append((fn, col, alias))
        if p.at_op(","):
            p.next()
            continue
        p.expect_eof()
        break
    return aggs


# ---------------------------------------------------------------- type checking

def type_of(expr, schema):
    if isinstance(expr, Lit):
        return expr.type
    if isinstance(expr, Col):
        if expr.name not in schema:
            raise TypeErr(f"unknown column {expr.name!r}")
        return schema[expr.name]
    if isinstance(expr, Unary):
        t = type_of(expr.operand, schema)
        if expr.op == "!":
            if t != BOOL:
                raise TypeErr("'!' requires a boolean operand")
            return BOOL
        if t not in NUMERIC:
            raise TypeErr("unary '-' requires a numeric operand")
        return t
    if isinstance(expr, Binary):
        op = expr.op
        if op == "in":
            if not (isinstance(expr.left, Lit) and expr.left.type == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if not isinstance(expr.right, Col) or type_of(expr.right, schema) != STR:
                raise TypeErr("right side of 'in' must be a string column")
            return BOOL
        lt = type_of(expr.left, schema)
        rt = type_of(expr.right, schema)
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"'{op}' requires boolean operands")
            return BOOL
        if op in CMP_OPS:
            if kind_of(lt) != kind_of(rt):
                raise TypeErr(f"cannot compare {lt} with {rt}")
            if lt == BOOL and op not in ("==", "!="):
                raise TypeErr("booleans support only == and !=")
            return BOOL
        # arithmetic
        if lt not in NUMERIC or rt not in NUMERIC:
            raise TypeErr(f"'{op}' requires numeric operands")
        if op == "/":
            return FLOAT
        return INT if (lt == INT and rt == INT) else FLOAT
    if isinstance(expr, Call):
        name, args = expr.name, expr.args
        if name == "round":
            if len(args) not in (1, 2):
                raise BadDSL("round takes 1 or 2 arguments")
            t = type_of(args[0], schema)
            if t not in NUMERIC:
                raise TypeErr("round requires a numeric argument")
            if len(args) == 2:
                d = args[1]
                if not (isinstance(d, Lit) and d.type == INT):
                    raise TypeErr("round digits must be an integer literal")
            return FLOAT if t == FLOAT else INT
        if len(args) != 1:
            raise BadDSL(f"{name} takes exactly 1 argument")
        t = type_of(args[0], schema)
        if name == "len":
            if t != STR:
                raise TypeErr("len requires a string argument")
            return INT
        if t != TS:
            raise TypeErr(f"{name} requires a timestamp argument")
        return INT
    raise TypeErr("invalid expression")  # pragma: no cover


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("cannot round non-finite value")
    d = Decimal(repr(float(x)))
    q = Decimal(1).scaleb(-digits)
    r = d.quantize(q, rounding=ROUND_HALF_UP)
    return float(r)


def check_finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite numeric result")
    return v


def evaluate(expr, row):
    if isinstance(expr, Lit):
        return expr.value
    if isinstance(expr, Col):
        return row[expr.name]
    if isinstance(expr, Unary):
        v = evaluate(expr.operand, row)
        return (not v) if expr.op == "!" else -v
    if isinstance(expr, Binary):
        op = expr.op
        if op == "&":
            return evaluate(expr.left, row) and evaluate(expr.right, row)
        if op == "|":
            return evaluate(expr.left, row) or evaluate(expr.right, row)
        a = evaluate(expr.left, row)
        b = evaluate(expr.right, row)
        if op == "in":
            return a in b
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "+":
            return check_finite(a + b)
        if op == "-":
            return check_finite(a - b)
        if op == "*":
            return check_finite(a * b)
        if op == "/":
            if b == 0:
                raise RuntimeErr("division by zero")
            return check_finite(a / b)
    if isinstance(expr, Call):
        vals = [evaluate(a, row) for a in expr.args]
        name = expr.name
        if name == "len":
            return len(vals[0])
        if name == "day":
            return vals[0].day
        if name == "month":
            return vals[0].month
        if name == "year":
            return vals[0].year
        if name == "round":
            digits = vals[1] if len(vals) > 1 else 0
            r = round_half_away(vals[0], digits)
            if isinstance(vals[0], int):
                return int(r)
            return r
    raise RuntimeErr("invalid expression")  # pragma: no cover


# ---------------------------------------------------------------- CSV loading

REQUIRED = {
    "timestamp": TS, "location": STR, "item": STR, "price": FLOAT,
    "quantity": FLOAT, "unit": STR, "category": STR,
}

NUM_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


def parse_number(s):
    s = s.strip()
    if not NUM_RE.fullmatch(s):
        return None
    return float(s)


def make_ts_parser(fmt, tz):
    def parse(s):
        s = s.strip()
        try:
            if fmt:
                dt = datetime.strptime(s, fmt)
            else:
                v = s
                if v.endswith("z"):
                    v = v[:-1] + "Z"
                dt = datetime.fromisoformat(v)
        except ValueError:
            raise BadIO(f"invalid timestamp {s!r}")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        return dt.astimezone(timezone.utc)
    return parse


def load_csv(path, fmt, tz):
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            records = list(csv.reader(f))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise BadIO(f"cannot read CSV {path}: {e}")
    if not records:
        raise BadIO("CSV is empty (header row required)")
    header = [h.strip() for h in records[0]]
    if len(set(header)) != len(header):
        raise BadIO("duplicate CSV column names")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise BadIO(f"CSV missing required columns: {', '.join(missing)}")
    body = [r for r in records[1:] if any(c.strip() for c in r)]
    for r in body:
        if len(r) != len(header):
            raise BadIO("CSV row has wrong number of fields")
    schema = {}
    for i, h in enumerate(header):
        if h in REQUIRED:
            schema[h] = REQUIRED[h]
        else:
            vals = [r[i] for r in body]
            if vals and all(parse_number(v) is not None for v in vals):
                schema[h] = FLOAT
            else:
                schema[h] = STR
    parse_ts = make_ts_parser(fmt, tz)
    rows = []
    for r in body:
        row = {}
        for i, h in enumerate(header):
            t = schema[h]
            v = r[i]
            if t == TS:
                row[h] = parse_ts(v)
            elif t == FLOAT:
                n = parse_number(v)
                if n is None:
                    raise BadIO(f"invalid number {v!r} in column {h!r}")
                row[h] = n
            else:
                row[h] = v
        rows.append(row)
    return schema, rows


# ---------------------------------------------------------------- aggregation

def compute_agg(fn, values, n_rows):
    if fn == "count":
        return n_rows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        return sum(values)
    if fn == "min":
        return min(values)
    if fn == "max":
        return max(values)
    if fn == "average":
        return sum(values) / n
    if fn == "median":
        s = sorted(values)
        mid = n // 2
        if n % 2:
            return s[mid]
        return (s[mid - 1] + s[mid]) / 2
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / n
    if fn == "var":
        return var
    return math.sqrt(var)


def iso_z(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_json_value(v):
    if isinstance(v, datetime):
        return iso_z(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise RuntimeErr("non-finite numeric result")
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def run(ops, group_by, window, aggs, schema, rows):
    schema = dict(schema)
    # static type checking
    for op in ops:
        if isinstance(op, FilterStmt):
            if type_of(op.expr, schema) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            schema[op.name] = type_of(op.expr, schema)
    for c in group_by or []:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    for fn, col, alias in aggs:
        if col == "*":
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if schema[col] not in NUMERIC:
            raise TypeErr(f"aggregate {fn} requires a numeric column, got {schema[col]}")
    if window is not None and schema.get("timestamp") != TS:
        raise TypeErr("window requires a timestamp column")

    # execution
    for op in ops:
        if isinstance(op, FilterStmt):
            rows = [r for r in rows if evaluate(op.expr, r)]
        else:
            new_rows = []
            for r in rows:
                r = dict(r)
                r[op.name] = evaluate(op.expr, r)
                new_rows.append(r)
            rows = new_rows

    groups = {}
    for r in rows:
        key = []
        if window is not None:
            secs = (r["timestamp"] - EPOCH) // timedelta(seconds=1)
            key.append((secs // window) * window)
        for c in group_by or []:
            key.append(r[c])
        groups.setdefault(tuple(key), []).append(r)

    sorted_aliases = sorted(aggs, key=lambda a: a[2])

    def agg_obj(grp_rows, obj):
        for fn, col, alias in sorted_aliases:
            vals = None if col == "*" else [r[col] for r in grp_rows]
            obj[alias] = to_json_value(check_finite(compute_agg(fn, vals, len(grp_rows))))
        return obj

    if window is None and not group_by:
        return agg_obj(rows, {})

    out = []
    for key in sorted(groups):
        obj = {}
        idx = 0
        if window is not None:
            start = EPOCH + timedelta(seconds=key[0])
            obj["window_start"] = iso_z(start)
            obj["window_end"] = iso_z(start + timedelta(seconds=window))
            idx = 1
        for c in group_by or []:
            obj[c] = to_json_value(key[idx])
            idx += 1
        out.append(agg_obj(groups[key], obj))
    return out


# ---------------------------------------------------------------- main

def main(argv=None):
    ap = _ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", default=None)
    args = ap.parse_args(argv)

    if args.dsl == "-":
        try:
            dsl_text = sys.stdin.read()
        except (OSError, UnicodeDecodeError) as e:
            raise BadIO(f"cannot read DSL from stdin: {e}")
    else:
        try:
            with open(args.dsl, encoding="utf-8") as f:
                dsl_text = f.read()
        except (OSError, UnicodeDecodeError) as e:
            raise BadIO(f"cannot read DSL {args.dsl}: {e}")

    try:
        if args.tz.upper() == "UTC":
            tz = timezone.utc
        else:
            tz = ZoneInfo(args.tz)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        raise BadIO(f"unknown timezone {args.tz!r}")

    ops, group_by, window, aggs = parse_program(dsl_text)
    schema, rows = load_csv(args.csv, args.timestamp_format, tz)
    result = run(ops, group_by, window, aggs, schema, rows)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n"

    if args.out and args.out != "-" and args.out.lower() != "stdout":
        try:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
        except OSError as e:
            raise BadIO(f"cannot write output {args.out}: {e}")
    else:
        sys.stdout.write(text)
    return 0


def entry():
    try:
        code = main()
    except MTLError as e:
        msg = " ".join(str(e.message).split())
        sys.stderr.write(f"ERROR:{e.kind}:{msg}\n")
        code = e.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        code = 1
    except (ZeroDivisionError, OverflowError, ArithmeticError) as e:
        sys.stderr.write(f"ERROR:runtime_error:{e}\n")
        code = 4
    sys.exit(code)


if __name__ == "__main__":
    entry()
