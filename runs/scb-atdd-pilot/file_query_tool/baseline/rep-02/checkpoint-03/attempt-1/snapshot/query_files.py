#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files."""

import argparse
import csv
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class SqlError(Exception):
    pass


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "NULLS", "FIRST", "LAST", "CROSS", "UNION", "TRUE", "FALSE",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*|/\*.*?\*/)
  | (?P<number>\d+(?:\.\d+)?(?![A-Za-z_0-9])|\.\d+(?![A-Za-z_0-9]))
  | (?P<ident>[A-Za-z0-9_]+)
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<string>'(?:[^']|'')*')
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+\-])
    """,
    re.VERBOSE | re.DOTALL,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(text):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise SqlError("Unexpected character %r at position %d" % (text[pos], pos))
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "ident":
            if val.upper() in KEYWORDS:
                toks.append(Tok("kw", val.upper(), pos))
            else:
                toks.append(Tok("ident", val, pos))
        elif kind == "qident":
            if val[0] == '"':
                inner = val[1:-1].replace('""', '"')
            else:
                inner = val[1:-1]
            toks.append(Tok("ident", inner, pos))
        elif kind == "string":
            toks.append(Tok("string", val[1:-1].replace("''", "'"), pos))
        elif kind == "number":
            toks.append(Tok("number", val, pos))
        elif kind == "op":
            if val == "<>":
                val = "!="
            elif val == "==":
                val = "="
            toks.append(Tok("op", val, pos))
        pos = m.end()
    toks.append(Tok("eof", None, n))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Col:
    def __init__(self, parts):
        self.parts = parts  # list of identifier parts; last is column name
        self.resolved = None

    @property
    def name(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None

    def text(self):
        return ".".join(self.parts)


class Lit:
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value.replace("'", "''")
        if isinstance(self.value, bool):
            return "TRUE" if self.value else "FALSE"
        return fmt_number(self.value)


class Agg:
    def __init__(self, func, arg, distinct=False):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct

    def text(self):
        if self.arg is None:
            return "%s(*)" % self.func
        return "%s(%s%s)" % (self.func, "DISTINCT " if self.distinct else "", self.arg.text())


class Cmp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def text(self):
        return "%s %s %s" % (self.left.text(), self.op, self.right.text())


class Logic:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items

    def text(self):
        return "(" + (" %s " % self.op).join(i.text() for i in self.items) + ")"


class Not:
    def __init__(self, expr):
        self.expr = expr

    def text(self):
        return "NOT " + self.expr.text()


class Like:
    def __init__(self, expr, pattern, negated):
        self.expr = expr
        self.pattern = pattern
        self.negated = negated
        self._cache = {}

    def text(self):
        return "%s %sLIKE %s" % (self.expr.text(), "NOT " if self.negated else "", self.pattern.text())


class IsNull:
    def __init__(self, expr, negated):
        self.expr = expr
        self.negated = negated

    def text(self):
        return "%s IS %sNULL" % (self.expr.text(), "NOT " if self.negated else "")


class InList:
    def __init__(self, expr, items, negated):
        self.expr = expr
        self.items = items
        self.negated = negated

    def text(self):
        return "%s %sIN (%s)" % (self.expr.text(), "NOT " if self.negated else "",
                                 ", ".join(i.text() for i in self.items))


class Neg:
    def __init__(self, expr):
        self.expr = expr

    def text(self):
        return "-" + self.expr.text()


class Star:
    def __init__(self, qualifier):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, name, alias):
        self.name = name
        self.alias = alias


class Join:
    def __init__(self, kind, table, cond):
        self.kind = kind
        self.table = table
        self.cond = cond


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr = expr
        self.desc = desc
        self.nulls_first = nulls_first


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []
        self.table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []
        self.limit = None
        self.offset = None


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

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

    def is_kw(self, *kws, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in kws

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, kw):
        if self.is_kw(kw):
            self.i += 1
            return True
        return False

    def accept_op(self, op):
        if self.is_op(op):
            self.i += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            self.error("Expected %s" % kw)

    def expect_op(self, op):
        if not self.accept_op(op):
            self.error("Expected '%s'" % op)

    def error(self, msg):
        t = self.peek()
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise SqlError("%s near %s" % (msg, got))

    def ident(self):
        t = self.peek()
        if t.kind == "ident":
            self.i += 1
            return t.value
        self.error("Expected identifier")

    # -- query ----------------------------------------------------------
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select = self.select_list()
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
                self.next()
            elif self.is_kw("INNER"):
                self.next()
                self.expect_kw("JOIN")
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
                self.expect_kw("JOIN")
            else:
                break
            table = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q.joins.append(Join(kind, table, cond))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.is_kw("GROUP"):
            self.next()
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        if self.is_kw("ORDER"):
            self.next()
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int("OFFSET")
        if q.limit is None and self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind == "number" and re.fullmatch(r"\d+", t.value):
            self.i += 1
            return int(t.value)
        self.error("%s requires a non-negative integer" % what)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.is_op("*"):
            self.next()
            return SelectItem(Star(None), None)
        # qualified star: a.b.*
        j = 0
        while self.peek(j).kind == "ident" and self.is_op(".", k=j + 1):
            j += 2
        if j > 0 and self.is_op("*", k=j):
            parts = []
            for _ in range(j // 2):
                parts.append(self.next().value)
                self.next()
            self.next()
            return SelectItem(Star(".".join(parts)), None)
        e = self.expr()
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("ident", "string"):
                self.i += 1
                alias = t.value
            else:
                self.error("Expected alias")
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(e, alias)

    def table_ref(self):
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(parts, alias)

    def order_item(self):
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls_first = None
        if self.accept_kw("NULLS"):
            if self.accept_kw("FIRST"):
                nulls_first = True
            else:
                self.expect_kw("LAST")
                nulls_first = False
        return OrderItem(e, desc, nulls_first)

    # -- expressions ----------------------------------------------------
    def bool_expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Logic("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else Logic("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        left = self.expr()
        t = self.peek()
        if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.expr()
            return Cmp(t.value, left, right)
        negated = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", k=1):
            self.next()
            negated = True
        if self.accept_kw("LIKE"):
            return Like(left, self.expr(), negated)
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.expr()]
            while self.accept_op(","):
                items.append(self.expr())
            self.expect_op(")")
            return InList(left, items, negated)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def expr(self):
        t = self.peek()
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if t.kind == "op" and t.value in ("-", "+"):
            self.next()
            inner = self.expr()
            if t.value == "+":
                return inner
            if isinstance(inner, Lit) and isinstance(inner.value, Decimal):
                return Lit(-inner.value)
            return Neg(inner)
        if t.kind == "number":
            self.next()
            return Lit(Decimal(t.value))
        if t.kind == "string":
            self.next()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.next()
            return Lit(t.value == "TRUE")
        if t.kind == "ident":
            if t.value.upper() in AGGREGATES and self.is_op("(", k=1):
                return self.aggregate()
            parts = [self.next().value]
            while self.is_op(".") and self.peek(1).kind == "ident":
                self.next()
                parts.append(self.next().value)
            return Col(parts)
        self.error("Expected expression")

    def aggregate(self):
        func = self.next().value.upper()
        self.expect_op("(")
        if self.accept_op("*"):
            if func != "COUNT":
                raise SqlError("%s(*) is not allowed" % func)
            self.expect_op(")")
            return Agg(func, None)
        distinct = self.accept_kw("DISTINCT")
        arg = self.expr()
        self.expect_op(")")
        return Agg(func, arg, distinct)


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

NUM_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")


def parse_number(s):
    s = s.strip()
    if NUM_RE.fullmatch(s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def fmt_number(d):
    if d == d.to_integral_value() and d.as_tuple().exponent >= 0:
        return str(int(d))
    s = format(d, "f")
    return s


def fmt_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return fmt_number(v)
    if isinstance(v, int):
        return str(v)
    return str(v)


def coerce_pair(a, b):
    """Make two non-null values comparable."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a, b
    an = isinstance(a, (Decimal, int))
    bn = isinstance(b, (Decimal, int))
    if an and bn:
        return a, b
    if an and isinstance(b, str):
        nb = parse_number(b)
        if nb is not None:
            return a, nb
        return fmt_value(a), b
    if bn and isinstance(a, str):
        na = parse_number(a)
        if na is not None:
            return na, b
        return a, fmt_value(b)
    return a, b


def compare_values(a, b):
    a, b = coerce_pair(a, b)
    try:
        if a < b:
            return -1
        if a > b:
            return 1
        return 0
    except TypeError:
        ra, rb = type_rank(a), type_rank(b)
        return (ra > rb) - (ra < rb)


def type_rank(v):
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, Decimal)):
        return 1
    return 2


def sort_cmp(a, b):
    """Total order for sorting (None handled by caller)."""
    ra, rb = type_rank(a), type_rank(b)
    if ra != rb:
        return (ra > rb) - (ra < rb)
    return (a > b) - (a < b)


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def table_key(name):
    return name


FORMATS = (".parquet", ".csv", ".tsv", ".jsonl", ".json")
COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fname):
    """Return (base, fmt, compression) or None if not a supported data file."""
    low = fname.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[: -len(c)]
            fname = fname[: -len(c)]
            break
    for fmt in FORMATS:
        if low.endswith(fmt) and len(low) > len(fmt):
            return fname[: -len(fmt)], fmt, comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, f)
            rel = os.path.relpath(os.path.join(root, base), data_dir)
            parts = rel.split(os.sep)
            parts = [p.replace(".", "_") for p in parts]
            name = ".".join(parts)
            tables.setdefault(name, []).append((full, fmt, comp))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def read_bytes(path, comp):
    if comp == ".gz":
        import gzip
        with gzip.open(path, "rb") as fh:
            return fh.read()
    if comp == ".bz2":
        import bz2
        with bz2.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def decode_text(data):
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


def parse_delimited(path, text, delimiter):
    import io
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = None
    for row in reader:
        if row and any(c.strip() for c in row):
            header = row
            break
    if header is None:
        raise SqlError("Invalid file '%s': missing header" % path)
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise SqlError("Invalid file '%s': empty column name in header" % path)
    raw_rows = []
    ncol = len(header)
    for row in reader:
        if not row:
            continue
        if len(row) < ncol:
            row = row + [""] * (ncol - len(row))
        elif len(row) > ncol:
            if any(c.strip() for c in row[ncol:]):
                raise SqlError("Invalid file '%s': row has more fields than header" % path)
            row = row[:ncol]
        raw_rows.append(row)

    # Infer per-column types: numeric if every non-empty value is a number.
    numeric = []
    for ci in range(ncol):
        is_num = True
        for r in raw_rows:
            v = r[ci].strip()
            if v == "":
                continue
            if parse_number(v) is None:
                is_num = False
                break
        numeric.append(is_num)
    rows = []
    for r in raw_rows:
        out = []
        for ci in range(ncol):
            v = r[ci]
            if v.strip() == "":
                out.append(None)
            elif numeric[ci]:
                out.append(parse_number(v))
            else:
                out.append(v)
        rows.append(out)
    return header, rows


def norm_value(v):
    """Convert a natively typed value (JSON / Parquet) to the engine's types."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def records_to_table(path, records):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise SqlError("Invalid JSON file '%s': expected objects as records" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[norm_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def parse_json(path, text, lines):
    import json
    try:
        if lines:
            records = []
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
            return records_to_table(path, records)
        data = json.loads(text)
    except ValueError as e:
        # A .json file may actually hold JSON lines.
        if not lines:
            try:
                return parse_json(path, text, True)
            except SqlError:
                pass
        raise SqlError("Invalid JSON file '%s': %s" % (path, e))
    if isinstance(data, list):
        if all(isinstance(r, dict) for r in data):
            return records_to_table(path, data)
        raise SqlError("Invalid JSON file '%s': unsupported structure" % path)
    if isinstance(data, dict):
        # pandas "split" orient
        if "columns" in data and "data" in data and isinstance(data["columns"], list) \
                and isinstance(data["data"], list):
            cols = [str(c) for c in data["columns"]]
            rows = []
            for r in data["data"]:
                if not isinstance(r, list) or len(r) != len(cols):
                    raise SqlError("Invalid JSON file '%s': malformed data row" % path)
                rows.append([norm_value(v) for v in r])
            return cols, rows
        # pandas "records"-like wrapped in a key
        if len(data) == 1:
            only = next(iter(data.values()))
            if isinstance(only, list) and only and all(isinstance(r, dict) for r in only):
                return records_to_table(path, only)
        cols = list(data.keys())
        vals = list(data.values())
        if all(isinstance(v, list) for v in vals):
            n = len(vals[0]) if vals else 0
            if any(len(v) != n for v in vals):
                raise SqlError("Invalid JSON file '%s': columns have different lengths" % path)
            rows = [[norm_value(vals[ci][ri]) for ci in range(len(cols))] for ri in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {col: {index: value}}
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[norm_value(vals[ci].get(ix)) for ci in range(len(cols))] for ix in index]
            return cols, rows
        if not any(isinstance(v, (list, dict)) for v in vals):
            # single record
            return cols, [[norm_value(v) for v in vals]]
    raise SqlError("Invalid JSON file '%s': unsupported structure" % path)


def parse_parquet(path, data):
    try:
        import io
        import pyarrow.parquet as pq
    except ImportError:
        raise SqlError("Reading parquet files requires the 'pyarrow' package")
    try:
        tbl = pq.read_table(io.BytesIO(data))
    except Exception as e:
        raise SqlError("Invalid parquet file '%s': %s" % (path, e))
    meta = tbl.schema.metadata or {}
    cols = list(tbl.column_names)
    # Drop pandas index columns that aren't real data.
    if b"pandas" in meta:
        try:
            import json
            pmeta = json.loads(meta[b"pandas"].decode("utf-8"))
            idx = [c for c in pmeta.get("index_columns", []) if isinstance(c, str)]
            if idx:
                keep = [c for c in cols if c not in idx]
                tbl = tbl.select(keep)
                cols = keep
        except Exception:
            pass
    pycols = [tbl.column(i).to_pylist() for i in range(len(cols))]
    n = tbl.num_rows
    rows = [[norm_value(pycols[ci][ri]) for ci in range(len(cols))] for ri in range(n)]
    return [str(c) for c in cols], rows


def load_file(path, fmt, comp, allow_empty=False):
    try:
        data = read_bytes(path, comp)
        if allow_empty and not data.strip():
            return None
        if fmt == ".parquet":
            return parse_parquet(path, data)
        text = decode_text(data)
        if fmt == ".csv":
            return parse_delimited(path, text, ",")
        if fmt == ".tsv":
            return parse_delimited(path, text, "\t")
        if fmt == ".jsonl":
            return parse_json(path, text, True)
        return parse_json(path, text, False)
    except SqlError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise SqlError("Cannot read '%s': %s" % (path, e))


def load_table(name, files, sharded=False):
    header = None
    rows = []
    first_path = None
    for path, fmt, comp in files:
        loaded = load_file(path, fmt, comp, allow_empty=sharded)
        if loaded is None:
            continue
        cols, frows = loaded
        if header is None:
            header, first_path = cols, path
            rows.extend(frows)
            continue
        if cols != header:
            if sorted(cols) != sorted(header) or len(set(cols)) != len(cols):
                raise SqlError(
                    "Files '%s' and '%s' for table '%s' have different columns"
                    % (first_path, path, name))
            idx = [cols.index(h) for h in header]
            frows = [[r[i] for i in idx] for r in frows]
        rows.extend(frows)
    if header is None:
        if sharded:
            return Table(name, [], [])
        raise SqlError("Table '%s' has no data files" % name)
    return Table(name, header, [tuple(r) for r in rows])



# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

class Source:
    def __init__(self, ref_name, alias, table, offset):
        self.ref_name = ref_name
        self.alias = alias
        self.table = table
        self.offset = offset  # starting index in combined row


def walk(expr):
    """Yield all nodes in expression (not descending into aggregates' args)."""
    yield expr
    if isinstance(expr, Cmp):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Logic):
        for i in expr.items:
            yield from walk(i)
    elif isinstance(expr, (Not, Neg)):
        yield from walk(expr.expr)
    elif isinstance(expr, Like):
        yield from walk(expr.expr)
        yield from walk(expr.pattern)
    elif isinstance(expr, IsNull):
        yield from walk(expr.expr)
    elif isinstance(expr, InList):
        yield from walk(expr.expr)
        for i in expr.items:
            yield from walk(i)


def contains_agg(expr):
    return any(isinstance(n, Agg) for n in walk(expr))


def replace_aliases(expr, aliases, prefer_alias, has_column):
    """Replace unqualified Col references that match select aliases."""
    def rep(e):
        if isinstance(e, Col):
            if len(e.parts) == 1 and e.name in aliases:
                if prefer_alias or not has_column(e):
                    return aliases[e.name]
            return e
        if isinstance(e, Cmp):
            e.left = rep(e.left)
            e.right = rep(e.right)
        elif isinstance(e, Logic):
            e.items = [rep(i) for i in e.items]
        elif isinstance(e, (Not, Neg)):
            e.expr = rep(e.expr)
        elif isinstance(e, Like):
            e.expr = rep(e.expr)
            e.pattern = rep(e.pattern)
        elif isinstance(e, IsNull):
            e.expr = rep(e.expr)
        elif isinstance(e, InList):
            e.expr = rep(e.expr)
            e.items = [rep(i) for i in e.items]
        return e
    return rep(expr)


def like_to_regex(pattern):
    out = []
    for ch in pattern:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("".join(out), re.DOTALL)


class Executor:
    def __init__(self, query, data_dir, sharded=None):
        self.q = query
        self.data_dir = data_dir
        self.catalog = discover_tables(data_dir)
        self.sharded_names = set()
        for name, files in (sharded or {}).items():
            # A sharded table replaces any discovered table of the same name.
            for k in [k for k in self.catalog if k.lower() == name.lower()]:
                del self.catalog[k]
            self.catalog[name] = files
            self.sharded_names.add(name)
        self.sources = []
        self.width = 0

    # -- table resolution -------------------------------------------------
    def find_table(self, parts):
        candidates = [".".join(parts), ".".join(p.replace(".", "_") for p in parts)]
        for c in candidates:
            if c in self.catalog:
                return c
        lower = {k.lower(): k for k in self.catalog}
        for c in candidates:
            if c.lower() in lower:
                return lower[c.lower()]
        raise SqlError("Table '%s' not found" % ".".join(parts))

    def add_source(self, ref):
        name = self.find_table(ref.name)
        table = load_table(name, self.catalog[name], name in self.sharded_names)
        src = Source(".".join(ref.name), ref.alias, table, self.width)
        for s in self.sources:
            if self.source_label(s).lower() == self.source_label(src).lower():
                raise SqlError("Duplicate table name/alias '%s'" % self.source_label(src))
        self.sources.append(src)
        self.width += len(table.columns)
        return src

    @staticmethod
    def source_label(s):
        return s.alias if s.alias else s.ref_name

    def source_matches(self, s, qualifier):
        q = qualifier.lower()
        if s.alias is not None:
            if s.alias.lower() == q:
                return True
        names = {s.ref_name.lower(), s.table.name.lower()}
        if s.alias is None:
            return q in names
        return False

    def try_resolve(self, col):
        qual = col.qualifier
        name = col.name
        if qual is not None:
            srcs = [s for s in self.sources if self.source_matches(s, qual)]
            if not srcs:
                return None, "Unknown table or alias '%s'" % qual
        else:
            srcs = self.sources
        matches = []
        for s in srcs:
            idx = None
            if name in s.table.columns:
                idx = s.table.columns.index(name)
            else:
                lows = [c.lower() for c in s.table.columns]
                if name.lower() in lows:
                    idx = lows.index(name.lower())
            if idx is not None:
                matches.append(s.offset + idx)
        if not matches:
            return None, "Unknown column '%s'" % col.text()
        if len(matches) > 1:
            return None, "Ambiguous column reference '%s'" % col.text()
        return matches[0], None

    def has_column(self, col):
        idx, _ = self.try_resolve(col)
        return idx is not None

    def resolve(self, expr):
        for n in walk(expr):
            if isinstance(n, Col):
                idx, err = self.try_resolve(n)
                if err:
                    raise SqlError(err)
                n.resolved = idx
            elif isinstance(n, Agg):
                if n.arg is not None:
                    if contains_agg(n.arg):
                        raise SqlError("Nested aggregate functions are not allowed")
                    self.resolve(n.arg)

    # -- evaluation -------------------------------------------------------
    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            if row is None:
                raise SqlError("Column '%s' must appear in GROUP BY or be used in an aggregate" % e.text())
            return row[e.resolved]
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise SqlError("Aggregate functions are not allowed here")
            return self.eval_agg(e, group)
        if isinstance(e, Cmp):
            a = self.eval(e.left, row, group)
            b = self.eval(e.right, row, group)
            if a is None or b is None:
                return None
            c = compare_values(a, b)
            op = e.op
            if op == "=":
                return c == 0
            if op == "!=":
                return c != 0
            if op == "<":
                return c < 0
            if op == "<=":
                return c <= 0
            if op == ">":
                return c > 0
            return c >= 0
        if isinstance(e, Logic):
            if e.op == "AND":
                result = True
                for i in e.items:
                    v = truth(self.eval(i, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for i in e.items:
                v = truth(self.eval(i, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.expr, row, group))
            return None if v is None else (not v)
        if isinstance(e, Like):
            v = self.eval(e.expr, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = fmt_value(p)
            rx = e._cache.get(p)
            if rx is None:
                rx = like_to_regex(p)
                e._cache[p] = rx
            m = rx.fullmatch(fmt_value(v)) is not None
            return (not m) if e.negated else m
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negated else (v is None)
        if isinstance(e, InList):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            saw_null = False
            for i in e.items:
                x = self.eval(i, row, group)
                if x is None:
                    saw_null = True
                    continue
                if compare_values(v, x) == 0:
                    return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            if isinstance(v, str):
                n = parse_number(v)
                if n is None:
                    raise SqlError("Cannot negate non-numeric value %r" % v)
                v = n
            return -v
        raise SqlError("Unsupported expression")

    def eval_agg(self, a, group):
        if a.arg is None:
            return len(group)
        vals = []
        for r in group:
            v = self.eval(a.arg, r, None)
            if v is not None:
                vals.append(v)
        if a.distinct:
            seen = []
            keys = set()
            for v in vals:
                k = (type_rank(v), v)
                if k not in keys:
                    keys.add(k)
                    seen.append(v)
            vals = seen
        if a.func == "COUNT":
            return len(vals)
        if not vals:
            return None
        if a.func == "SUM":
            total = Decimal(0)
            for v in vals:
                if isinstance(v, bool):
                    v = Decimal(int(v))
                elif isinstance(v, str):
                    n = parse_number(v)
                    if n is None:
                        raise SqlError("SUM requires numeric values, got %r" % v)
                    v = n
                total += v
            return total
        best = vals[0]
        for v in vals[1:]:
            c = sort_cmp_values(v, best)
            if (a.func == "MIN" and c < 0) or (a.func == "MAX" and c > 0):
                best = v
        return best

    # -- main -------------------------------------------------------------
    def run(self):
        q = self.q
        self.add_source(q.table)
        for j in q.joins:
            self.add_source(j.table)

        # Expand select list
        items = []  # list of (expr, name)
        for si in q.select:
            if isinstance(si.expr, Star):
                found = False
                for s in self.sources:
                    if si.expr.qualifier is not None and not self.source_matches(s, si.expr.qualifier):
                        continue
                    found = True
                    for ci, cname in enumerate(s.table.columns):
                        c = Col([cname])
                        c.resolved = s.offset + ci
                        items.append((c, cname))
                if not found:
                    raise SqlError("Unknown table or alias '%s'" % si.expr.qualifier)
            else:
                if si.alias is not None:
                    name = si.alias
                elif isinstance(si.expr, Col):
                    name = si.expr.name
                else:
                    name = si.expr.text()
                items.append((si.expr, name))

        for e, _ in items:
            if not isinstance(e, Col) or e.resolved is None:
                self.resolve(e)

        aliases = {}
        for si in q.select:
            if si.alias is not None and not isinstance(si.expr, Star):
                aliases[si.alias] = si.expr

        # Join conditions
        for j in q.joins:
            if contains_agg(j.cond):
                raise SqlError("Aggregate functions are not allowed in JOIN conditions")
        # Resolve join conditions progressively (only sources so far visible)
        all_sources = self.sources
        for k, j in enumerate(q.joins):
            self.sources = all_sources[: k + 2]
            self.resolve(j.cond)
        self.sources = all_sources

        if q.where is not None:
            if contains_agg(q.where):
                raise SqlError("Aggregate functions are not allowed in WHERE")
            self.resolve(q.where)

        group_exprs = []
        for g in q.group_by:
            if isinstance(g, Lit) and isinstance(g.value, Decimal):
                pos = int(g.value)
                if pos < 1 or pos > len(items):
                    raise SqlError("GROUP BY position %d out of range" % pos)
                g = items[pos - 1][0]
            g = replace_aliases(g, aliases, False, self.has_column)
            if contains_agg(g):
                raise SqlError("Aggregate functions are not allowed in GROUP BY")
            self.resolve(g)
            group_exprs.append(g)

        having = None
        if q.having is not None:
            having = replace_aliases(q.having, aliases, False, self.has_column)
            self.resolve(having)

        order = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, Decimal):
                pos = int(e.value)
                if pos < 1 or pos > len(items):
                    raise SqlError("ORDER BY position %d out of range" % pos)
                e = items[pos - 1][0]
            else:
                e = replace_aliases(e, aliases, True, self.has_column)
                self.resolve(e)
            order.append((e, oi.desc, oi.nulls_first))

        aggregated = bool(group_exprs) or having is not None or \
            any(contains_agg(e) for e, _ in items) or \
            any(contains_agg(e) for e, _, _ in order)

        # Build joined rows
        rows = [r + (None,) * (self.width - len(r)) for r in self.sources[0].table.rows]
        for k, j in enumerate(q.joins):
            src = self.sources[k + 1]
            rows = self.do_join(rows, src, j)

        if q.where is not None:
            rows = [r for r in rows if truth(self.eval(q.where, r)) is True]

        # Produce output records: (values, sortkeys)
        records = []
        if aggregated:
            group_ids = set()
            for g in group_exprs:
                if isinstance(g, Col):
                    group_ids.add(g.resolved)
            exprs_to_check = [e for e, _ in items] + [e for e, _, _ in order]
            if having is not None:
                exprs_to_check.append(having)
            for e in exprs_to_check:
                self.check_grouped(e, group_exprs, group_ids)

            groups = {}
            order_keys = []
            if group_exprs:
                for r in rows:
                    key = tuple(hashable(self.eval(g, r)) for g in group_exprs)
                    if key not in groups:
                        groups[key] = []
                        order_keys.append(key)
                    groups[key].append(r)
                group_list = [groups[k] for k in order_keys]
                # Sort groups by their keys (default deterministic ordering)
                if not order:
                    keyvals = [tuple(self.eval(g, grp[0]) for g in group_exprs) for grp in group_list]
                    idxs = list(range(len(group_list)))
                    idxs.sort(key=functools.cmp_to_key(
                        lambda a, b: cmp_tuple(keyvals[a], keyvals[b], [False] * len(group_exprs), [None] * len(group_exprs))))
                    group_list = [group_list[i] for i in idxs]
            else:
                group_list = [rows]
            for grp in group_list:
                rep = grp[0] if grp else None
                if having is not None and truth(self.eval(having, rep, grp)) is not True:
                    continue
                vals = [self.eval(e, rep, grp) for e, _ in items]
                skeys = [self.eval(e, rep, grp) for e, _, _ in order]
                records.append((vals, skeys))
        else:
            for r in rows:
                vals = [self.eval(e, r) for e, _ in items]
                skeys = [self.eval(e, r) for e, _, _ in order]
                records.append((vals, skeys))

        if q.distinct:
            seen = set()
            uniq = []
            for rec in records:
                k = tuple(hashable(v) for v in rec[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(rec)
            records = uniq

        if order:
            descs = [d for _, d, _ in order]
            nfs = [nf for _, _, nf in order]
            records.sort(key=functools.cmp_to_key(lambda a, b: cmp_tuple(a[1], b[1], descs, nfs)))

        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        records = records[start:end]

        headers = [name for _, name in items]
        return headers, [rec[0] for rec in records]

    def check_grouped(self, e, group_exprs, group_ids):
        if isinstance(e, Agg):
            return
        if isinstance(e, Col):
            if e.resolved not in group_ids:
                raise SqlError("Column '%s' must appear in the GROUP BY clause or be used in an aggregate function" % e.text())
            return
        for g in group_exprs:
            if not isinstance(g, Col) and same_expr(g, e):
                return
        children = []
        if isinstance(e, Cmp):
            children = [e.left, e.right]
        elif isinstance(e, Logic):
            children = e.items
        elif isinstance(e, (Not, Neg, IsNull)):
            children = [e.expr]
        elif isinstance(e, Like):
            children = [e.expr, e.pattern]
        elif isinstance(e, InList):
            children = [e.expr] + e.items
        for c in children:
            self.check_grouped(c, group_exprs, group_ids)

    def do_join(self, left_rows, src, j):
        right_rows = src.table.rows
        lo = src.offset
        hi = src.offset + len(src.table.columns)
        out = []
        right_matched = [False] * len(right_rows)
        nright = hi - lo

        def combine(l, r):
            lst = list(l)
            lst[lo:hi] = r if r is not None else (None,) * nright
            return tuple(lst)

        # Try hash join for simple equality between left and right columns
        eq = self.simple_equi(j.cond, lo, hi)
        if eq is not None:
            lidx, ridx = eq
            index = {}
            for ri, r in enumerate(right_rows):
                v = r[ridx - lo]
                if v is None:
                    continue
                index.setdefault(join_key(v), []).append(ri)
            for l in left_rows:
                v = l[lidx]
                matched = False
                if v is not None:
                    for ri in index.get(join_key(v), ()):
                        out.append(combine(l, right_rows[ri]))
                        right_matched[ri] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    out.append(combine(l, None))
        else:
            for l in left_rows:
                matched = False
                for ri, r in enumerate(right_rows):
                    c = combine(l, r)
                    if truth(self.eval(j.cond, c)) is True:
                        out.append(c)
                        right_matched[ri] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    out.append(combine(l, None))
        if j.kind in ("RIGHT", "FULL"):
            if j.kind == "RIGHT":
                # Preserve right-side order: rebuild ordering by right rows
                pass
            empty = (None,) * self.width
            for ri, r in enumerate(right_rows):
                if not right_matched[ri]:
                    out.append(combine(empty, r))
        return out

    @staticmethod
    def simple_equi(cond, lo, hi):
        if isinstance(cond, Cmp) and cond.op == "=" and isinstance(cond.left, Col) and isinstance(cond.right, Col):
            a, b = cond.left.resolved, cond.right.resolved
            a_in = lo <= a < hi
            b_in = lo <= b < hi
            if a_in and not b_in and b < lo:
                return b, a
            if b_in and not a_in and a < lo:
                return a, b
        return None


def join_key(v):
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (Decimal, int)):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    n = parse_number(v)
    if n is not None:
        return ("n", n.normalize())
    return ("s", v)


def hashable(v):
    if isinstance(v, Decimal):
        return ("n", v.normalize())
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, int):
        return ("n", Decimal(v).normalize())
    return ("s", v)


def same_expr(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, Col):
        return a.resolved == b.resolved
    return a.text() == b.text()


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (Decimal, int)):
        return v != 0
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("true", "t", "1", "yes"):
            return True
        if low in ("false", "f", "0", "no"):
            return False
    raise SqlError("Cannot interpret %r as boolean" % (v,))


def sort_cmp_values(a, b):
    try:
        a2, b2 = coerce_pair(a, b)
        if type_rank(a2) == type_rank(b2):
            return (a2 > b2) - (a2 < b2)
    except TypeError:
        pass
    return sort_cmp(a, b)


def cmp_tuple(ka, kb, descs, nulls_first):
    for a, b, desc, nf in zip(ka, kb, descs, nulls_first):
        if a is None and b is None:
            continue
        if nf is None:
            nf = False  # NULLs last by default
        if a is None:
            return -1 if nf else 1
        if b is None:
            return 1 if nf else -1
        c = sort_cmp_values(a, b)
        if c != 0:
            return -c if desc else c
    return 0


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def to_markdown(headers, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    str_rows = [[esc("NULL" if fmt_value(v) is None else fmt_value(v)) for v in r] for r in rows]
    hdrs = [esc(h) for h in headers]
    widths = [max(1, len(h)) for h in hdrs]
    for r in str_rows:
        for i, s in enumerate(r):
            widths[i] = max(widths[i], len(s))
    lines = []
    lines.append("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdrs)) + " |")
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in str_rows:
        lines.append("| " + " | ".join(s.ljust(widths[i]) for i, s in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def parse_sharded(specs):
    import glob as globmod
    result = {}
    for spec in specs:
        if "=" not in spec:
            raise SqlError("Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise SqlError("Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
        files = []
        for path in sorted(globmod.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_name(os.path.basename(path))
            if info is None:
                raise SqlError("Unsupported shard file format '%s'" % path)
            _, fmt, comp = info
            files.append((path, fmt, comp))
        if any(k.lower() == name.lower() for k in result):
            raise SqlError("Duplicate --sharded table name '%s'" % name)
        result[name] = files
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="<table_name>=<glob path>; may be given multiple times")
    args = ap.parse_args(argv)

    try:
        if not os.path.isdir(args.data):
            raise SqlError("Data directory '%s' does not exist" % args.data)
        sharded = parse_sharded(args.sharded)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise SqlError("Empty query")
        query = Parser(sql).parse()
        headers, rows = Executor(query, args.data, sharded).run()
        print(to_markdown(headers, rows))
        if args.out:
            try:
                write_csv(args.out, headers, rows)
            except OSError as e:
                raise SqlError("Cannot write output '%s': %s" % (args.out, e))
    except SqlError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    code = main()
    if "pyarrow" in sys.modules:
        # pyarrow's native thread pools can hang during interpreter teardown;
        # all output is flushed, so exit immediately.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    sys.exit(code)
