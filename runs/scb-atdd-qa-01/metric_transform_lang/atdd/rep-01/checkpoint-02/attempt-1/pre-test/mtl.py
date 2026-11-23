#!/usr/bin/env python3
"""MTL: a small metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation
from zoneinfo import ZoneInfo

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


# ---------------------------------------------------------------- errors

class MTLError(Exception):
    kind = "runtime_error"
    code = 4


class DSLError(MTLError):
    kind, code = "bad_dsl", 1


class TypeErr(MTLError):
    kind, code = "type_error", 2


class IOErr(MTLError):
    kind, code = "bad_io", 3


class RuntimeErr(MTLError):
    kind, code = "runtime_error", 4


# ---------------------------------------------------------------- types

INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# ---------------------------------------------------------------- tokenizer

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<string>'[^'\\]*')
  | (?P<number>-?(?:\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|,|\[|\]|\*)
""", re.VERBOSE)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"{self.type}:{self.value}"


def tokenize(text):
    pos, out = 0, []
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise DSLError(f"unexpected character {text[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind == "ws":
            continue
        val = m.group(kind)
        if kind == "ident" and val in ("true", "false", "in"):
            kind = "kw"
        out.append(Tok(kind, val))
    out.append(Tok("eof", None))
    return out


# ---------------------------------------------------------------- AST

class Lit:
    def __init__(self, value, type_):
        self.value, self.type = value, type_


class Col:
    def __init__(self, name):
        self.name = name


class Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, operand):
        self.operand = operand


TRANSFORMS = ("len", "day", "month", "year", "round")


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, type_, value=None):
        t = self.next()
        if t.type != type_ or (value is not None and t.value != value):
            raise DSLError(f"expected {value or type_}, got {t.value!r}")
        return t

    def at(self, type_, value=None):
        t = self.peek()
        return t.type == type_ and (value is None or t.value == value)

    def expr(self):
        node = self.and_expr()
        while self.at("op", "|"):
            self.next()
            node = BinOp("|", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.at("op", "&"):
            self.next()
            node = BinOp("&", node, self.not_expr())
        return node

    def not_expr(self):
        if self.at("op", "!"):
            self.next()
            return Not(self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        left = self.primary()
        t = self.peek()
        if t.type == "op" and t.value in ("<", "<=", ">", ">=", "==", "!="):
            self.next()
            return BinOp(t.value, left, self.primary())
        if t.type == "kw" and t.value == "in":
            self.next()
            return BinOp("in", left, self.primary())
        return left

    def primary(self):
        t = self.next()
        if t.type == "string":
            return Lit(t.value[1:-1], STR)
        if t.type == "number":
            if re.fullmatch(r"-?\d+", t.value):
                return Lit(int(t.value), INT)
            return Lit(float(t.value), FLOAT)
        if t.type == "kw" and t.value in ("true", "false"):
            return Lit(t.value == "true", BOOL)
        if t.type == "op" and t.value == "(":
            node = self.expr()
            self.expect("op", ")")
            return node
        if t.type == "ident":
            if self.at("op", "("):
                if t.value not in TRANSFORMS:
                    raise DSLError(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.at("op", ")"):
                    args.append(self.expr())
                    while self.at("op", ","):
                        self.next()
                        args.append(self.expr())
                self.expect("op", ")")
                return Call(t.value, args)
            return Col(t.value)
        raise DSLError(f"unexpected token {t.value!r}")


# ---------------------------------------------------------------- statements

KEYWORDS = ("filter", "apply", "group_by", "window", "aggregate")
AGG_FNS = ("average", "median", "sum", "count", "std", "var", "min", "max")
STMT_START = re.compile(r"^(filter|apply|group_by|window|aggregate)(?![A-Za-z0-9_])")
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"


def strip_comment(line):
    in_str = False
    for i, ch in enumerate(line):
        if ch == "'":
            in_str = not in_str
        elif ch == "#" and not in_str:
            return line[:i]
    return line


def paren_depth(text):
    depth, in_str = 0, False
    for ch in text:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
    return depth


def split_statements(src):
    stmts = []
    cur = None
    for raw in src.splitlines():
        line = strip_comment(raw).strip()
        if not line:
            continue
        continuing = cur is not None and (
            paren_depth(cur) > 0 or cur.rstrip().endswith(",") or line.startswith(",")
            or not STMT_START.match(line))
        if continuing:
            cur = cur + " " + line
        else:
            if not STMT_START.match(line):
                raise DSLError(f"unknown statement: {line}")
            if cur is not None:
                stmts.append(cur)
            cur = line
    if cur is not None:
        stmts.append(cur)
    return stmts


def split_top_level(text, sep=","):
    parts, depth, in_str, buf = [], 0, False, []
    for ch in text:
        if ch == "'":
            in_str = not in_str
        elif not in_str:
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch == sep and depth == 0:
                parts.append("".join(buf))
                buf = []
                continue
        buf.append(ch)
    parts.append("".join(buf))
    return parts


def parse_program(src):
    program = {"steps": [], "group_by": None, "window": None, "aggregate": None}
    for stmt in split_statements(src):
        kw = STMT_START.match(stmt).group(1)
        rest = stmt[len(kw):].strip()
        if kw == "aggregate":
            if program["aggregate"] is not None:
                raise DSLError("multiple aggregate statements")
            program["aggregate"] = parse_aggregate(rest)
        elif kw == "window":
            if program["window"] is not None:
                raise DSLError("multiple window statements")
            m = re.fullmatch(r"\(\s*(\d+)\s*([mhd])\s*\)", rest)
            if not m:
                raise DSLError(f"invalid window: {rest}")
            n = int(m.group(1))
            if n <= 0:
                raise DSLError("window duration must be positive")
            program["window"] = n * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
        elif kw == "group_by":
            if program["group_by"] is not None:
                raise DSLError("multiple group_by statements")
            m = re.fullmatch(r"\(\s*(" + IDENT + r")\s*\)", rest)
            if m:
                cols = [m.group(1)]
            else:
                m = re.fullmatch(r"\(\s*\[(.*)\]\s*\)", rest)
                if not m:
                    raise DSLError(f"invalid group_by: {rest}")
                cols = [c.strip() for c in m.group(1).split(",")]
                if not all(re.fullmatch(IDENT, c) for c in cols):
                    raise DSLError(f"invalid group_by: {rest}")
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate group_by column")
            program["group_by"] = cols
        elif kw == "filter":
            p = Parser(tokenize(rest))
            p.expect("op", "(")
            e = p.expr()
            p.expect("op", ")")
            p.expect("eof")
            program["steps"].append(("filter", e))
        elif kw == "apply":
            p = Parser(tokenize(rest))
            p.expect("op", "(")
            e = p.expr()
            p.expect("op", ",")
            name = p.expect("ident").value
            p.expect("op", ")")
            p.expect("eof")
            program["steps"].append(("apply", e, name))
    if program["aggregate"] is None:
        raise DSLError("missing aggregate statement")
    return program


def parse_aggregate(rest):
    if not rest:
        raise DSLError("empty aggregate list")
    aggs, seen = [], set()
    for part in split_top_level(rest):
        m = re.fullmatch(r"\s*(" + IDENT + r")\s*\(\s*(\*|" + IDENT + r")\s*\)\s+as\s+(" + IDENT + r")\s*",
                         part)
        if not m:
            raise DSLError(f"invalid aggregate entry: {part.strip()}")
        fn, col, alias = m.groups()
        if fn not in AGG_FNS:
            raise DSLError(f"unknown aggregate function {fn!r}")
        if col == "*" and fn != "count":
            raise DSLError(f"{fn}(*) is not allowed")
        if alias in seen:
            raise DSLError(f"duplicate alias {alias!r}")
        seen.add(alias)
        aggs.append((fn, col, alias))
    return aggs


# ---------------------------------------------------------------- type checking

def typecheck(node, schema):
    if isinstance(node, Lit):
        return node.type
    if isinstance(node, Col):
        if node.name not in schema:
            raise TypeErr(f"unknown column {node.name!r}")
        return schema[node.name]
    if isinstance(node, Not):
        if typecheck(node.operand, schema) != BOOL:
            raise TypeErr("'!' requires a boolean operand")
        return BOOL
    if isinstance(node, Call):
        args = [typecheck(a, schema) for a in node.args]
        fn = node.fn
        if fn == "len":
            if len(args) != 1 or args[0] != STR:
                raise TypeErr("len() requires a string argument")
            return INT
        if fn in ("day", "month", "year"):
            if len(args) != 1 or args[0] != TS:
                raise TypeErr(f"{fn}() requires a timestamp argument")
            return INT
        if fn == "round":
            if len(args) not in (1, 2) or args[0] not in NUMERIC:
                raise TypeErr("round() requires a numeric argument")
            if len(args) == 2 and not (isinstance(node.args[1], Lit) and node.args[1].type == INT):
                raise TypeErr("round() digits must be an integer literal")
            return FLOAT
        raise DSLError(f"unknown function {fn!r}")
    if isinstance(node, BinOp):
        lt = typecheck(node.left, schema)
        rt = typecheck(node.right, schema)
        op = node.op
        if op in ("&", "|"):
            if lt != BOOL or rt != BOOL:
                raise TypeErr(f"'{op}' requires boolean operands")
            return BOOL
        if op == "in":
            if not (isinstance(node.left, Lit) and lt == STR):
                raise TypeErr("left side of 'in' must be a string literal")
            if isinstance(node.right, Lit) or rt != STR:
                raise TypeErr("right side of 'in' must be a string column")
            return BOOL
        if kind_of(lt) != kind_of(rt):
            raise TypeErr(f"cannot compare {lt} with {rt}")
        if lt == BOOL and op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        return BOOL
    raise DSLError("invalid expression")


# ---------------------------------------------------------------- evaluation

def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("non-finite value in round()")
    # decimal on the shortest repr avoids binary artifacts (e.g. 1.25 -> 1.3)
    d = Decimal(repr(abs(x))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    r = float(d)
    r = math.copysign(r, x) if r != 0 else 0.0
    if not math.isfinite(r):
        raise RuntimeErr("non-finite result in round()")
    return r


def evaluate(node, row):
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Col):
        return row[node.name]
    if isinstance(node, Not):
        return not evaluate(node.operand, row)
    if isinstance(node, Call):
        args = [evaluate(a, row) for a in node.args]
        fn = node.fn
        if fn == "len":
            return len(args[0])
        if fn == "day":
            return args[0].astimezone(timezone.utc).day
        if fn == "month":
            return args[0].astimezone(timezone.utc).month
        if fn == "year":
            return args[0].astimezone(timezone.utc).year
        if fn == "round":
            return round_half_away(float(args[0]), args[1] if len(args) > 1 else 0)
    if isinstance(node, BinOp):
        op = node.op
        if op == "&":
            return bool(evaluate(node.left, row)) and bool(evaluate(node.right, row))
        if op == "|":
            return bool(evaluate(node.left, row)) or bool(evaluate(node.right, row))
        a = evaluate(node.left, row)
        b = evaluate(node.right, row)
        if op == "in":
            return a in b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
    raise RuntimeErr("invalid expression")


# ---------------------------------------------------------------- CSV loading

REQUIRED = ("timestamp", "location", "item", "price", "quantity", "unit", "category")
INT_RE = re.compile(r"[+-]?\d+")


def parse_number(s):
    s = s.strip()
    try:
        v = float(s)
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    return v


class TsParser:
    def __init__(self, tz, fmt):
        self.tz = tz
        self.fmt = fmt

    def __call__(self, s):
        s = s.strip()
        try:
            if self.fmt:
                dt = datetime.strptime(s, self.fmt)
            else:
                dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.tz)
        return dt.astimezone(timezone.utc)


def load_csv(path, ts_parser):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            reader = csv.reader(f)
            rows = list(reader)
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise IOErr(f"cannot read CSV {path}: {e}")
    if not rows:
        raise IOErr("CSV is empty (header row required)")
    header = [h.strip() for h in rows[0]]
    if len(set(header)) != len(header):
        raise IOErr("duplicate CSV header")
    missing = [c for c in REQUIRED if c not in header]
    if missing:
        raise IOErr(f"CSV missing required columns: {', '.join(missing)}")
    data = []
    for i, r in enumerate(rows[1:], start=2):
        if not r or all(not c.strip() for c in r):
            continue
        if len(r) != len(header):
            raise IOErr(f"CSV row {i} has {len(r)} fields, expected {len(header)}")
        data.append(dict(zip(header, r)))

    schema = {}
    for col in header:
        values = [d[col] for d in data]
        if col == "timestamp":
            t = TS
        elif col in ("price", "quantity"):
            t = FLOAT
        elif col in ("location", "item", "unit", "category"):
            t = STR
        else:
            t = infer_type(values, ts_parser)
        schema[col] = t
        for i, d in enumerate(data):
            raw = d[col]
            if t == TS:
                v = ts_parser(raw)
                if v is None:
                    raise TypeErr(f"invalid timestamp in column {col!r}: {raw!r}")
            elif t in NUMERIC:
                v = parse_number(raw)
                if v is None:
                    raise TypeErr(f"invalid number in column {col!r}: {raw!r}")
                if t == INT:
                    v = int(v)
            else:
                v = raw
            d[col] = v
    return schema, data


def infer_type(values, ts_parser):
    vals = [v.strip() for v in values]
    if vals and all(INT_RE.fullmatch(v) for v in vals):
        return INT
    if vals and all(parse_number(v) is not None for v in vals):
        return FLOAT
    if vals and all(re.match(r"\d", v) and ts_parser(v) is not None for v in vals):
        return TS
    return STR


# ---------------------------------------------------------------- aggregation

def compute_agg(fn, values, col_type, n_rows):
    if fn == "count":
        return n_rows if values is None else len(values)
    if not values:
        return None
    n = len(values)
    if fn == "sum":
        res = sum(values)
    elif fn == "min":
        res = min(values)
    elif fn == "max":
        res = max(values)
    elif fn == "average":
        res = sum(float(v) for v in values) / n
    elif fn == "median":
        s = sorted(values)
        mid = n // 2
        res = float(s[mid]) if n % 2 else (s[mid - 1] + s[mid]) / 2.0
    elif fn in ("var", "std"):
        mean = sum(float(v) for v in values) / n
        var = sum((v - mean) ** 2 for v in values) / n
        res = var if fn == "var" else math.sqrt(var)
    else:
        raise DSLError(f"unknown aggregate {fn}")
    if isinstance(res, float) and not math.isfinite(res):
        raise RuntimeErr(f"{fn} produced a non-finite value")
    return res


def fmt_ts(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_json_value(v):
    if isinstance(v, datetime):
        return fmt_ts(v)
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite value in output")
    return v


def sort_key_value(v):
    if isinstance(v, datetime):
        return v.timestamp()
    return v


# ---------------------------------------------------------------- main pipeline

def run(program, schema, rows):
    schema = dict(schema)
    # static type checking, in statement order
    for step in program["steps"]:
        if step[0] == "filter":
            if typecheck(step[1], schema) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            t = typecheck(step[1], schema)
            schema[step[2]] = t
    group_cols = program["group_by"] or []
    for c in group_cols:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    for fn, col, alias in program["aggregate"]:
        if col == "*":
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if fn != "count" and schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}({col}) requires a numeric column, got {schema[col]}")
    if program["group_by"] is not None or program["window"] is not None:
        for alias in [a for _, _, a in program["aggregate"]]:
            if alias in group_cols or alias in ("window_start", "window_end") and program["window"]:
                raise DSLError(f"alias {alias!r} collides with an output key")

    # execution
    for step in program["steps"]:
        if step[0] == "filter":
            rows = [r for r in rows if evaluate(step[1], r)]
        else:
            new_rows = []
            for r in rows:
                r = dict(r)
                r[step[2]] = evaluate(step[1], r)
                new_rows.append(r)
            rows = new_rows

    width = program["window"]
    buckets = {}
    order = []
    for r in rows:
        key = []
        if width is not None:
            secs = (r["timestamp"] - EPOCH) // timedelta(seconds=1)
            key.append(secs // width * width)
        key.extend(r[c] for c in group_cols)
        key = tuple(key)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(r)

    aggs = sorted(program["aggregate"], key=lambda a: a[2])

    def make_aggs(bucket_rows):
        out = {}
        for fn, col, alias in aggs:
            if col == "*":
                out[alias] = compute_agg(fn, None, None, len(bucket_rows))
            else:
                vals = [r[col] for r in bucket_rows if r[col] is not None]
                out[alias] = compute_agg(fn, vals, schema[col], len(bucket_rows))
        return out

    if width is None and not group_cols:
        return make_aggs(rows)

    keys = sorted(order, key=lambda k: tuple(sort_key_value(v) for v in k))
    result = []
    for key in keys:
        obj = {}
        idx = 0
        if width is not None:
            start = EPOCH + timedelta(seconds=key[0])
            obj["window_start"] = fmt_ts(start)
            obj["window_end"] = fmt_ts(start + timedelta(seconds=width))
            idx = 1
        for c, v in zip(group_cols, key[idx:]):
            obj[c] = to_json_value(v)
        obj.update(make_aggs(buckets[key]))
        result.append(obj)
    return result


def read_dsl(path):
    try:
        if path == "-":
            return sys.stdin.read()
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise IOErr(f"cannot read DSL {path}: {e}")


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr(f"invalid arguments: {message}")


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", dest="timestamp_format", default=None)
    try:
        args = ap.parse_args(argv)
        src = read_dsl(args.dsl)
        program = parse_program(src)
        try:
            tz = ZoneInfo(args.tz)
        except Exception:
            raise IOErr(f"unknown timezone {args.tz!r}")
        schema, rows = load_csv(args.csv, TsParser(tz, args.timestamp_format))
        result = run(program, schema, rows)
        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError:
            raise RuntimeErr("non-finite number in output")
        if args.out and args.out != "-":
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError as e:
                raise IOErr(f"cannot write output {args.out}: {e}")
        else:
            sys.stdout.write(text + "\n")
        return 0
    except MTLError as e:
        msg = str(e).replace("\n", " ")
        sys.stderr.write(f"ERROR:{e.kind}:{msg}\n")
        return e.code
    except (ZeroDivisionError, OverflowError, ArithmeticError) as e:
        sys.stderr.write(f"ERROR:runtime_error:{e}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
