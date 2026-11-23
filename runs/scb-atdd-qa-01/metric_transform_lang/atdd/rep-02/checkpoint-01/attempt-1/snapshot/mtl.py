#!/usr/bin/env python3
"""MTL: a tiny metric transformation language over CSV sales events."""
import argparse
import csv
import json
import math
import re
import sys
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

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


# Types
INT, FLOAT, STR, TS, BOOL = "int", "float", "string", "timestamp", "bool"
NUMERIC = (INT, FLOAT)


def kind_of(t):
    return "number" if t in NUMERIC else t


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>'[^']*')
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|==|!=|<|>|&|\||!|\(|\)|,|\[|\]|\*)
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("type", "value")

    def __init__(self, type_, value):
        self.type = type_
        self.value = value

    def __repr__(self):
        return f"{self.type}:{self.value!r}"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise DSLError(f"unexpected character {text[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        val = m.group()
        if kind == "ws":
            continue
        if kind == "str":
            inner = val[1:-1]
            if "\\" in inner:
                raise DSLError("escape sequences are not allowed in strings")
            toks.append(Tok("str", inner))
        elif kind == "num":
            if re.fullmatch(r"\d+", val):
                toks.append(Tok("int", int(val)))
            else:
                toks.append(Tok("float", float(val)))
        elif kind == "id":
            toks.append(Tok("id", val))
        else:
            toks.append(Tok("op", val))
    toks.append(Tok("eof", None))
    return toks


# --------------------------------------------------------------------------
# Expression AST
# --------------------------------------------------------------------------

FUNCS = {"len": (1, 1), "day": (1, 1), "month": (1, 1), "year": (1, 1), "round": (1, 2)}
KEYWORDS = {"true", "false", "in", "as"}


class Lit:
    def __init__(self, value, type_):
        self.value = value
        self.type = type_


class Col:
    def __init__(self, name):
        self.name = name


class Not:
    def __init__(self, e):
        self.e = e


class BinLogic:
    def __init__(self, op, l, r):
        self.op, self.l, self.r = op, l, r


class Cmp:
    def __init__(self, op, l, r):
        self.op, self.l, self.r = op, l, r


class In:
    def __init__(self, l, r):
        self.l, self.r = l, r


class Call:
    def __init__(self, name, args):
        self.name, self.args = name, args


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

    def is_op(self, v):
        t = self.peek()
        return t.type == "op" and t.value == v

    def expect_op(self, v):
        t = self.next()
        if t.type != "op" or t.value != v:
            raise DSLError(f"expected '{v}'")
        return t

    def expect_ident(self):
        t = self.next()
        if t.type != "id" or t.value in KEYWORDS:
            raise DSLError("expected identifier")
        return t.value

    def at_end(self):
        return self.peek().type == "eof"

    def expect_end(self):
        if not self.at_end():
            raise DSLError(f"unexpected token {self.peek().value!r}")

    # grammar
    def expr(self):
        left = self.and_expr()
        while self.is_op("|"):
            self.next()
            left = BinLogic("|", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.is_op("&"):
            self.next()
            left = BinLogic("&", left, self.not_expr())
        return left

    def not_expr(self):
        if self.is_op("!"):
            self.next()
            return Not(self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        left = self.primary()
        t = self.peek()
        if t.type == "op" and t.value in ("<", "<=", ">", ">=", "==", "!="):
            self.next()
            return Cmp(t.value, left, self.primary())
        if t.type == "id" and t.value == "in":
            self.next()
            return In(left, self.primary())
        return left

    def primary(self):
        t = self.next()
        if t.type == "op" and t.value == "(":
            e = self.expr()
            self.expect_op(")")
            return e
        if t.type == "int":
            return Lit(t.value, INT)
        if t.type == "float":
            return Lit(t.value, FLOAT)
        if t.type == "str":
            return Lit(t.value, STR)
        if t.type == "id":
            if t.value == "true":
                return Lit(True, BOOL)
            if t.value == "false":
                return Lit(False, BOOL)
            if t.value in KEYWORDS:
                raise DSLError(f"unexpected keyword {t.value!r}")
            if self.is_op("("):
                if t.value not in FUNCS:
                    raise DSLError(f"unknown function {t.value!r}")
                self.next()
                args = []
                if not self.is_op(")"):
                    args.append(self.expr())
                    while self.is_op(","):
                        self.next()
                        args.append(self.expr())
                self.expect_op(")")
                lo, hi = FUNCS[t.value]
                if not lo <= len(args) <= hi:
                    raise DSLError(f"wrong number of arguments to {t.value}")
                return Call(t.value, args)
            return Col(t.value)
        if t.type == "op" and t.value == "-":
            raise DSLError("unexpected '-'")
        raise DSLError(f"unexpected token {t.value!r}" if t.type != "eof" else "unexpected end of expression")


# --------------------------------------------------------------------------
# DSL program parsing
# --------------------------------------------------------------------------

AGG_FUNCS = {"average", "median", "sum", "count", "std", "var", "min", "max"}
STATEMENT_KW = ("filter", "apply", "group_by", "window", "aggregate")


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


def split_statements(text):
    stmts = []
    for raw in text.splitlines():
        line = strip_comment(raw).strip()
        if not line:
            continue
        if stmts:
            prev = stmts[-1]
            first = re.match(r"[A-Za-z_]\w*", line)
            starts_kw = first is not None and first.group() in STATEMENT_KW
            if prev.rstrip().endswith(",") or (paren_depth(prev) > 0 and not starts_kw) or line.startswith(","):
                stmts[-1] = prev + " " + line
                continue
        stmts.append(line)
    return stmts


class Program:
    def __init__(self):
        self.steps = []  # ("filter", expr) / ("apply", expr, name)
        self.group_by = None
        self.window = None  # seconds
        self.aggs = None  # list of (fn, col or None, alias)


def parse_program(text):
    prog = Program()
    for stmt in split_statements(text):
        m = re.match(r"([A-Za-z_]\w*)", stmt)
        if not m:
            raise DSLError(f"invalid statement: {stmt}")
        kw = m.group(1)
        rest = stmt[m.end():]
        if kw == "filter":
            p = Parser(tokenize(rest))
            p.expect_op("(")
            e = p.expr()
            p.expect_op(")")
            p.expect_end()
            prog.steps.append(("filter", e))
        elif kw == "apply":
            p = Parser(tokenize(rest))
            p.expect_op("(")
            e = p.expr()
            p.expect_op(",")
            name = p.expect_ident()
            p.expect_op(")")
            p.expect_end()
            prog.steps.append(("apply", e, name))
        elif kw == "group_by":
            if prog.group_by is not None:
                raise DSLError("multiple group_by statements")
            p = Parser(tokenize(rest))
            p.expect_op("(")
            cols = []
            if p.is_op("["):
                p.next()
                cols.append(p.expect_ident())
                while p.is_op(","):
                    p.next()
                    cols.append(p.expect_ident())
                p.expect_op("]")
            else:
                cols.append(p.expect_ident())
            p.expect_op(")")
            p.expect_end()
            if len(set(cols)) != len(cols):
                raise DSLError("duplicate group_by column")
            prog.group_by = cols
        elif kw == "window":
            if prog.window is not None:
                raise DSLError("multiple window statements")
            wm = re.fullmatch(r"\s*\(\s*(\d+)\s*([mhd])\s*\)\s*", rest)
            if not wm:
                raise DSLError(f"invalid window: {stmt}")
            n = int(wm.group(1))
            if n <= 0:
                raise DSLError("window duration must be positive")
            prog.window = n * {"m": 60, "h": 3600, "d": 86400}[wm.group(2)]
        elif kw == "aggregate":
            if prog.aggs is not None:
                raise DSLError("multiple aggregate statements")
            if not rest[:1].isspace():
                raise DSLError("invalid aggregate statement")
            p = Parser(tokenize(rest))
            aggs = []
            while True:
                t = p.next()
                if t.type != "id" or t.value not in AGG_FUNCS:
                    raise DSLError(f"unknown aggregate function {t.value!r}")
                fn = t.value
                p.expect_op("(")
                if p.is_op("*"):
                    p.next()
                    col = None
                    if fn != "count":
                        raise DSLError(f"{fn}(*) is not allowed")
                else:
                    col = p.expect_ident()
                p.expect_op(")")
                t = p.next()
                if t.type != "id" or t.value != "as":
                    raise DSLError("aggregate requires 'as <alias>'")
                alias = p.expect_ident()
                aggs.append((fn, col, alias))
                if p.is_op(","):
                    p.next()
                    continue
                p.expect_end()
                break
            aliases = [a[2] for a in aggs]
            if len(set(aliases)) != len(aliases):
                raise DSLError("duplicate aggregate alias")
            prog.aggs = aggs
        else:
            raise DSLError(f"unknown statement {kw!r}")
    if prog.aggs is None:
        raise DSLError("exactly one aggregate statement is required")
    return prog


# --------------------------------------------------------------------------
# Type checking
# --------------------------------------------------------------------------


def typeof(e, schema):
    if isinstance(e, Lit):
        return e.type
    if isinstance(e, Col):
        if e.name not in schema:
            raise TypeErr(f"unknown column {e.name!r}")
        return schema[e.name]
    if isinstance(e, Not):
        if typeof(e.e, schema) != BOOL:
            raise TypeErr("'!' requires a boolean operand")
        return BOOL
    if isinstance(e, BinLogic):
        if typeof(e.l, schema) != BOOL or typeof(e.r, schema) != BOOL:
            raise TypeErr(f"'{e.op}' requires boolean operands")
        return BOOL
    if isinstance(e, Cmp):
        lt, rt = typeof(e.l, schema), typeof(e.r, schema)
        if kind_of(lt) != kind_of(rt):
            raise TypeErr(f"cannot compare {lt} with {rt}")
        if lt == BOOL and e.op not in ("==", "!="):
            raise TypeErr("booleans only support == and !=")
        return BOOL
    if isinstance(e, In):
        if not (isinstance(e.l, Lit) and e.l.type == STR):
            raise TypeErr("'in' requires a string literal on the left")
        if not isinstance(e.r, Col) or typeof(e.r, schema) != STR:
            raise TypeErr("'in' requires a string column on the right")
        return BOOL
    if isinstance(e, Call):
        ats = [typeof(a, schema) for a in e.args]
        if e.name == "len":
            if ats[0] != STR:
                raise TypeErr("len requires a string")
            return INT
        if e.name in ("day", "month", "year"):
            if ats[0] != TS:
                raise TypeErr(f"{e.name} requires a timestamp")
            return INT
        if e.name == "round":
            if ats[0] not in NUMERIC:
                raise TypeErr("round requires a number")
            if len(ats) > 1 and ats[1] != INT:
                raise TypeErr("round digits must be an integer")
            return FLOAT
    raise TypeErr("invalid expression")


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------


def round_half_away(x, digits):
    if not math.isfinite(x):
        raise RuntimeErr("round of non-finite value")
    try:
        q = Decimal(1).scaleb(-digits)
        r = Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise RuntimeErr("round failed")
    return float(r)


CMP_OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
}


def evaluate(e, row):
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Col):
        return row[e.name]
    if isinstance(e, Not):
        return not evaluate(e.e, row)
    if isinstance(e, BinLogic):
        if e.op == "&":
            return evaluate(e.l, row) and evaluate(e.r, row)
        return evaluate(e.l, row) or evaluate(e.r, row)
    if isinstance(e, Cmp):
        a, b = evaluate(e.l, row), evaluate(e.r, row)
        if a is None or b is None:
            return False
        return CMP_OPS[e.op](a, b)
    if isinstance(e, In):
        v = evaluate(e.r, row)
        return v is not None and e.l.value in v
    if isinstance(e, Call):
        args = [evaluate(a, row) for a in e.args]
        if args[0] is None:
            return None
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


# --------------------------------------------------------------------------
# CSV loading
# --------------------------------------------------------------------------

BASE_TYPES = {
    "timestamp": TS,
    "location": STR,
    "item": STR,
    "price": FLOAT,
    "quantity": FLOAT,
    "unit": STR,
    "category": STR,
}

INT_RE = re.compile(r"[+-]?\d+")
FLOAT_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


def load_tz(name):
    if name.upper() in ("UTC", "Z"):
        return timezone.utc
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        raise IOErr(f"unknown timezone {name!r}")


def parse_timestamp(s, tz, fmt):
    s = s.strip()
    try:
        if fmt:
            dt = datetime.strptime(s, fmt)
        else:
            if s.endswith("z") or s.endswith("Z"):
                s = s[:-1] + "+00:00"
            dt = datetime.fromisoformat(s)
    except ValueError:
        raise TypeErr(f"invalid timestamp {s!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(timezone.utc)


def parse_float(s, col):
    t = s.strip()
    if not FLOAT_RE.fullmatch(t):
        raise TypeErr(f"invalid number {s!r} in column {col!r}")
    v = float(t)
    if not math.isfinite(v):
        raise RuntimeErr(f"non-finite number in column {col!r}")
    return v


def load_csv(path, tz, fmt):
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            reader = csv.reader(f)
            try:
                header = next(reader)
            except StopIteration:
                raise IOErr("CSV file is empty (header row required)")
            raw_rows = [r for r in reader if r and any(c.strip() for c in r)]
    except IOErr:
        raise
    except (OSError, UnicodeDecodeError, csv.Error) as ex:
        raise IOErr(f"cannot read CSV {path!r}: {ex}")
    header = [h.strip() for h in header]
    if len(set(header)) != len(header):
        raise IOErr("duplicate column names in CSV header")
    missing = [c for c in BASE_TYPES if c not in header]
    if missing:
        raise IOErr(f"missing required columns: {', '.join(missing)}")
    for i, r in enumerate(raw_rows):
        if len(r) != len(header):
            raise IOErr(f"row {i + 2} has {len(r)} fields, expected {len(header)}")

    schema = {}
    for idx, col in enumerate(header):
        if col in BASE_TYPES:
            schema[col] = BASE_TYPES[col]
            continue
        vals = [r[idx].strip() for r in raw_rows]
        if vals and all(INT_RE.fullmatch(v) for v in vals):
            schema[col] = INT
        elif vals and all(FLOAT_RE.fullmatch(v) for v in vals):
            schema[col] = FLOAT
        elif vals and all(v.lower() in ("true", "false") for v in vals):
            schema[col] = BOOL
        else:
            schema[col] = STR

    rows = []
    for r in raw_rows:
        row = {}
        for idx, col in enumerate(header):
            v = r[idx]
            t = schema[col]
            if t == TS:
                row[col] = parse_timestamp(v, tz, fmt)
            elif t == FLOAT:
                row[col] = parse_float(v, col)
            elif t == INT:
                row[col] = int(v.strip())
            elif t == BOOL:
                row[col] = v.strip().lower() == "true"
            else:
                row[col] = v
        rows.append(row)
    return schema, rows


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def finite(v):
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("aggregate produced a non-finite value")
    return v


def compute_agg(fn, col, rows):
    if fn == "count":
        if col is None:
            return len(rows)
        return sum(1 for r in rows if r[col] is not None)
    vals = [r[col] for r in rows if r[col] is not None]
    if not vals:
        return None
    n = len(vals)
    try:
        if fn == "sum":
            if all(isinstance(v, int) for v in vals):
                return sum(vals)
            return finite(math.fsum(vals))
        if fn == "min":
            return finite(min(vals))
        if fn == "max":
            return finite(max(vals))
        if fn == "average":
            return finite(math.fsum(vals) / n)
        if fn == "median":
            s = sorted(vals)
            mid = n // 2
            if n % 2:
                return finite(float(s[mid]) if isinstance(s[mid], float) else s[mid])
            return finite((s[mid - 1] + s[mid]) / 2)
        if fn in ("var", "std"):
            mean = finite(math.fsum(vals) / n)
            var = finite(math.fsum((v - mean) ** 2 for v in vals) / n)
            return var if fn == "var" else finite(math.sqrt(var))
    except (OverflowError, ValueError, ZeroDivisionError) as ex:
        raise RuntimeErr(f"error computing {fn}: {ex}")
    raise RuntimeErr(f"unknown aggregate {fn}")


def iso_utc(epoch_seconds):
    return datetime.fromtimestamp(epoch_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def json_value(v):
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(v, float) and not math.isfinite(v):
        raise RuntimeErr("non-finite value in output")
    return v


def sort_key(v):
    if v is None:
        return (0, 0)
    if isinstance(v, datetime):
        return (1, v.timestamp())
    if isinstance(v, bool):
        return (1, int(v))
    return (1, v)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------


def run(prog, schema, rows):
    schema = dict(schema)
    # type-check pipeline
    for step in prog.steps:
        if step[0] == "filter":
            if typeof(step[1], schema) != BOOL:
                raise TypeErr("filter expression must be boolean")
        else:
            t = typeof(step[1], schema)
            schema[step[2]] = t
    for c in prog.group_by or []:
        if c not in schema:
            raise TypeErr(f"unknown group_by column {c!r}")
    for fn, col, alias in prog.aggs:
        if col is None:
            continue
        if col not in schema:
            raise TypeErr(f"unknown column {col!r} in aggregate")
        if schema[col] not in NUMERIC:
            raise TypeErr(f"{fn}({col}) requires a numeric column")

    # execute pipeline
    for step in prog.steps:
        if step[0] == "filter":
            rows = [r for r in rows if evaluate(step[1], r) is True]
        else:
            new = []
            for r in rows:
                r = dict(r)
                r[step[2]] = evaluate(step[1], r)
                new.append(r)
            rows = new

    aggs_sorted = sorted(prog.aggs, key=lambda a: a[2])

    def agg_obj(group_rows):
        return {alias: json_value(compute_agg(fn, col, group_rows)) for fn, col, alias in aggs_sorted}

    gb = prog.group_by or []
    if not gb and prog.window is None:
        return agg_obj(rows)

    groups = {}
    for r in rows:
        if prog.window is not None:
            ts = r["timestamp"]
            if not isinstance(ts, datetime):
                raise TypeErr("window requires a timestamp column")
            epoch = int(ts.timestamp() // 1)
            wstart = (epoch // prog.window) * prog.window
        else:
            wstart = None
        key = (wstart, tuple(r[c] for c in gb))
        groups.setdefault(key, []).append(r)

    def full_key(k):
        return (k[0] if k[0] is not None else 0, tuple(sort_key(v) for v in k[1]))

    out = []
    for key in sorted(groups, key=full_key):
        obj = {}
        if prog.window is not None:
            obj["window_start"] = iso_utc(key[0])
            obj["window_end"] = iso_utc(key[0] + prog.window)
        for c, v in zip(gb, key[1]):
            obj[c] = json_value(v)
        obj.update(agg_obj(groups[key]))
        out.append(obj)
    return out


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        raise IOErr(f"invalid arguments: {message}")


def main(argv=None):
    ap = ArgParser(prog="mtl.py", add_help=True)
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsl", required=True)
    ap.add_argument("--out", default=None)
    ap.add_argument("--tz", default="UTC")
    ap.add_argument("--timestamp-format", default=None)
    try:
        args = ap.parse_args(argv)
        if args.dsl == "-":
            try:
                dsl_text = sys.stdin.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL from stdin: {ex}")
        else:
            try:
                with open(args.dsl, encoding="utf-8") as f:
                    dsl_text = f.read()
            except (OSError, UnicodeDecodeError) as ex:
                raise IOErr(f"cannot read DSL {args.dsl!r}: {ex}")
        prog = parse_program(dsl_text)
        tz = load_tz(args.tz)
        schema, rows = load_csv(args.csv, tz, args.timestamp_format)
        result = run(prog, schema, rows)
        try:
            text = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except ValueError as ex:
            raise RuntimeErr(f"non-finite value in output: {ex}")
        if args.out and args.out != "-":
            try:
                with open(args.out, "w", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError as ex:
                raise IOErr(f"cannot write output {args.out!r}: {ex}")
        else:
            sys.stdout.write(text + "\n")
        return 0
    except MTLError as ex:
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:{ex.kind}:{msg}\n")
        return ex.code
    except RecursionError:
        sys.stderr.write("ERROR:bad_dsl:expression too deeply nested\n")
        return 1
    except Exception as ex:  # pragma: no cover - safety net
        msg = " ".join(str(ex).split())
        sys.stderr.write(f"ERROR:runtime_error:{msg}\n")
        return 4


if __name__ == "__main__":
    sys.exit(main())
