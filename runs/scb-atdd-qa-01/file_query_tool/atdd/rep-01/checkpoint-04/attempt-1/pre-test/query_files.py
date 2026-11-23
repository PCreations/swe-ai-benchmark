#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally .gz/.bz2 compressed).

Usage:
    python query_files.py --data <dir> --sql <query or path> [--out <file.csv>]
"""
import argparse
import bz2
import csv
import glob
import gzip
import io
import json
import os
import re
import sys
from collections import OrderedDict


class QueryError(Exception):
    pass


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<punct>[(),.*;])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), m.start()))
        elif kind == "qident":
            if text[0] == '"':
                toks.append(Tok("ident", text[1:-1].replace('""', '"'), m.start()))
            else:
                toks.append(Tok("ident", text[1:-1], m.start()))
        elif kind == "number":
            val = float(text) if "." in text else int(text)
            toks.append(Tok("number", val, m.start()))
        elif kind == "ident":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), m.start()))
            else:
                toks.append(Tok("ident", text, m.start()))
        elif kind == "op":
            toks.append(Tok("op", "!=" if text == "<>" else text, m.start()))
        else:
            toks.append(Tok("punct", text, m.start()))
    # drop trailing semicolons
    while toks and toks[-1].kind == "punct" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, len(sql)))
    return toks


# --------------------------------------------------------------------------- AST

class ColumnRef:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier
        self.name = name
        self.resolved = None  # (source_index, column_name)

    def text(self):
        return f"{self.qualifier}.{self.name}" if self.qualifier else self.name


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        return "NULL" if self.value is None else str(self.value)


class Aggregate:
    def __init__(self, func, arg):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # ColumnRef or None for '*'

    def text(self):
        return f"{self.func}({'*' if self.arg is None else self.arg.text()})"


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, operand, negate):
        self.operand, self.negate = operand, negate


class BoolOp:
    def __init__(self, op, items):
        self.op, self.items = op, items


class Not:
    def __init__(self, item):
        self.item = item


class SelectItem:
    def __init__(self, expr, alias):
        self.expr, self.alias = expr, alias


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, left, right):
        self.kind, self.table, self.left, self.right = kind, table, left, right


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


# --------------------------------------------------------------------------- parser

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_punct(self, p):
        t = self.peek()
        return t.kind == "punct" and t.value == p

    def expect_kw(self, kw):
        t = self.next()
        if t.kind != "kw" or t.value != kw:
            raise QueryError(f"Expected {kw} but found {t.value!r}")
        return t

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "punct" or t.value != p:
            raise QueryError(f"Expected {p!r} but found {t.value!r}")

    def ident(self):
        t = self.next()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {t.value!r}")
        return t.value

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.at_kw("DISTINCT"):
            self.next()
            q.distinct = True
        q.select.append(self.select_item())
        while self.at_punct(","):
            self.next()
            q.select.append(self.select_item())
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if not self.at_kw("JOIN"):
                kind = self.next().value
                if self.at_kw("OUTER"):
                    if kind == "INNER":
                        raise QueryError("INNER OUTER JOIN is invalid")
                    self.next()
            self.expect_kw("JOIN")
            table = self.table_ref()
            self.expect_kw("ON")
            left = self.operand()
            t = self.next()
            if t.kind != "op" or t.value != "=":
                raise QueryError("JOIN condition must be an equality predicate")
            right = self.operand()
            if not isinstance(left, ColumnRef) or not isinstance(right, ColumnRef):
                raise QueryError("JOIN condition must compare two columns")
            q.joins.append(Join(kind, table, left, right))
        if self.at_kw("WHERE"):
            self.next()
            q.where = self.bool_expr()
        if self.at_kw("GROUP"):
            self.next()
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.at_punct(","):
                self.next()
                q.group_by.append(self.column_ref())
        if self.at_kw("HAVING"):
            self.next()
            q.having = self.bool_expr()
        if self.at_kw("ORDER"):
            self.next()
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.at_punct(","):
                self.next()
                q.order_by.append(self.order_item())
        if self.at_kw("LIMIT"):
            self.next()
            q.limit = self.nonneg_int("LIMIT")
        if self.at_kw("OFFSET"):
            self.next()
            q.offset = self.nonneg_int("OFFSET")
        t = self.peek()
        if t.kind != "eof":
            raise QueryError(f"Unexpected token {t.value!r}")
        return q

    def nonneg_int(self, what):
        t = self.next()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return t.value

    def select_item(self):
        if self.at_punct("*"):
            self.next()
            return SelectItem(Star(), None)
        if (self.peek().kind == "ident" and self.peek(1).kind == "punct"
                and self.peek(1).value == "." and self.peek(2).kind == "punct"
                and self.peek(2).value == "*"):
            q = self.next().value
            self.next()
            self.next()
            return SelectItem(Star(q), None)
        expr = self.operand()
        alias = None
        if self.at_kw("AS"):
            self.next()
            t = self.next()
            if t.kind not in ("ident", "string"):
                raise QueryError("Expected alias after AS")
            alias = t.value
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias)

    def table_ref(self):
        parts = [self.ident()]
        while self.at_punct("."):
            self.next()
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.at_kw("AS"):
            self.next()
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def column_ref(self):
        parts = [self.ident()]
        while self.at_punct("."):
            self.next()
            parts.append(self.ident())
        if len(parts) == 1:
            return ColumnRef(None, parts[0])
        return ColumnRef(".".join(parts[:-1]), parts[-1])

    def operand(self):
        t = self.peek()
        if t.kind == "string":
            self.next()
            return Literal(t.value)
        if t.kind == "number":
            self.next()
            return Literal(t.value)
        if t.kind == "op" and t.value == "-" :
            raise QueryError("Unexpected '-'")
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if (t.kind == "ident" and t.value.upper() in AGGREGATES
                and self.peek(1).kind == "punct" and self.peek(1).value == "("):
            func = self.next().value.upper()
            self.expect_punct("(")
            if self.at_punct("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not allowed")
                self.next()
                arg = None
            else:
                arg = self.column_ref()
            self.expect_punct(")")
            return Aggregate(func, arg)
        if t.kind == "ident":
            return self.column_ref()
        raise QueryError(f"Unexpected token {t.value!r}")

    def order_item(self):
        t = self.peek()
        if t.kind == "number" and isinstance(t.value, int):
            self.next()
            expr = ("pos", t.value)
        else:
            expr = self.operand()
        desc = False
        if self.at_kw("ASC", "DESC"):
            desc = self.next().value == "DESC"
        return (expr, desc)

    # boolean expressions
    def bool_expr(self):
        items = [self.and_expr()]
        while self.at_kw("OR"):
            self.next()
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.at_kw("AND"):
            self.next()
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.at_kw("NOT"):
            self.next()
            return Not(self.not_expr())
        if self.at_punct("("):
            self.next()
            e = self.bool_expr()
            self.expect_punct(")")
            return e
        return self.predicate()

    def predicate(self):
        left = self.operand()
        if self.at_kw("IS"):
            self.next()
            neg = False
            if self.at_kw("NOT"):
                self.next()
                neg = True
            self.expect_kw("NULL")
            return IsNull(left, neg)
        neg = False
        if self.at_kw("NOT"):
            self.next()
            neg = True
            if not self.at_kw("LIKE", "IN"):
                raise QueryError("Expected LIKE or IN after NOT")
        if self.at_kw("IN"):
            self.next()
            self.expect_punct("(")
            values = [self.operand()]
            while self.at_punct(","):
                self.next()
                values.append(self.operand())
            self.expect_punct(")")
            items = [Compare("=", left, v) for v in values]
            expr = items[0] if len(items) == 1 else BoolOp("OR", items)
            return Not(expr) if neg else expr
        if self.at_kw("LIKE"):
            self.next()
            return Like(left, self.operand(), neg)
        t = self.next()
        if t.kind != "op":
            raise QueryError(f"Expected comparison operator but found {t.value!r}")
        return Compare(t.value, left, self.operand())


# --------------------------------------------------------------------------- data loading

FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
COMPRESSIONS = (".gz", ".bz2")


def split_ext(fn):
    """Return (stem, format, compression) for a supported file name, else None."""
    low = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[: -len(c)]
            fn = fn[: -len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(low) > len(f):
            return fn[: -len(f)], f, comp
    return None


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_ext(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            rel = os.path.relpath(root, data_dir)
            parts = [] if rel in (".", "") else rel.split(os.sep)
            name = ".".join([p.replace(".", "_") for p in parts] + [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, fn), fmt, comp))
    return tables


def parse_number(s):
    try:
        return int(s)
    except ValueError:
        pass
    try:
        f = float(s)
    except ValueError:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def open_text(path, comp):
    return io.TextIOWrapper(open_binary(path, comp), encoding="utf-8-sig", newline="")


def invalid(name, path, why):
    return QueryError(f"Table {name!r} is invalid ({os.path.basename(path)}): {why}")


def load_delimited(path, comp, name, delimiter):
    with open_text(path, comp) as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            raise invalid(name, path, "missing header")
        header = [h.strip() for h in header]
        if not header or all(h == "" for h in header):
            raise invalid(name, path, "missing header")
        raw = []
        for row in reader:
            if not row or all(c == "" for c in row) and len(row) <= 1:
                continue
            row = list(row) + [""] * (len(header) - len(row))
            raw.append(row[: len(header)])
    # per-column type inference
    columns = []
    for ci in range(len(header)):
        vals = [r[ci] for r in raw if r[ci].strip() != ""]
        kind = "int"
        for v in vals:
            n = parse_number(v.strip())
            if n is None:
                kind = "str"
                break
            if isinstance(n, float):
                kind = "float"
        columns.append(kind)
    rows = []
    for r in raw:
        out = {}
        for ci, h in enumerate(header):
            v = r[ci]
            if v.strip() == "":
                out[h] = None
            elif columns[ci] == "int":
                out[h] = int(v.strip())
            elif columns[ci] == "float":
                out[h] = float(v.strip())
            else:
                out[h] = v
        rows.append(out)
    return header, rows


def norm_value(v):
    """Normalize a value coming from a typed source (JSON / Parquet)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        return None if v.strip() == "" else v
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str)
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(records, name, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise invalid(name, path, "expected JSON objects")
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [{h: norm_value(r.get(h)) for h in header} for r in records]
    return header, rows


def load_json(path, comp, name):
    try:
        with open_text(path, comp) as fh:
            data = json.load(fh)
    except (ValueError, OSError, EOFError) as e:
        raise invalid(name, path, f"bad JSON: {e}")
    if isinstance(data, list):
        return records_to_table(data, name, path)
    if not isinstance(data, dict):
        raise invalid(name, path, "unsupported JSON layout")
    header = [str(k) for k in data]
    cols = []
    for k in data:
        v = data[k]
        if isinstance(v, list):
            cols.append(v)
        elif isinstance(v, dict):
            # pandas-style {column: {index: value}}
            cols.append(list(v.values()))
        else:
            cols.append([v])
    n = max((len(c) for c in cols), default=0)
    rows = []
    for i in range(n):
        rows.append({h: norm_value(c[i] if i < len(c) else None) for h, c in zip(header, cols)})
    return header, rows


def load_jsonl(path, comp, name):
    records = []
    try:
        with open_text(path, comp) as fh:
            for line in fh:
                if line.strip():
                    records.append(json.loads(line))
    except (ValueError, OSError, EOFError) as e:
        raise invalid(name, path, f"bad JSON line: {e}")
    return records_to_table(records, name, path)


def load_parquet(path, comp, name):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
        table = pq.read_table(pa.BufferReader(data), use_threads=False)
    except Exception as e:
        raise invalid(name, path, f"bad Parquet: {e}")
    header = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = []
    for i in range(table.num_rows):
        rows.append({h: norm_value(c[i]) for h, c in zip(header, cols)})
    return header, rows


def load_file(path, fmt, comp, name):
    try:
        if fmt == ".csv":
            return load_delimited(path, comp, name, ",")
        if fmt == ".tsv":
            return load_delimited(path, comp, name, "\t")
        if fmt == ".json":
            return load_json(path, comp, name)
        if fmt == ".jsonl":
            return load_jsonl(path, comp, name)
        if fmt == ".parquet":
            return load_parquet(path, comp, name)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise invalid(name, path, str(e))
    raise invalid(name, path, "unsupported format")


def resolve_sharded(specs):
    """Parse ``name=glob`` specs into table name -> list of (path, format, compression)."""
    tables = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value {spec!r}; expected <table_name>=<glob path>")
        files = tables.setdefault(name, [])
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_ext(os.path.basename(path))
            if info is None:
                continue  # unsupported files are ignored, as in --data discovery
            files.append((path, info[1], info[2]))
    return tables


def is_blank_file(path, comp):
    """True when the file (after decompression) has no content at all, or only whitespace."""
    try:
        if os.path.getsize(path) == 0:
            return True
        with open_binary(path, comp) as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    return True
                if chunk.strip(b" \t\r\n\xef\xbb\xbf"):
                    return False
    except (OSError, EOFError):
        return False  # let the real loader report the problem


def load_table(files, name):
    if not files:
        return [], []
    header = None
    rows = []
    for path, fmt, comp in files:
        # A completely empty file (e.g. an empty shard) contributes no rows and no schema.
        if is_blank_file(path, comp):
            continue
        h, r = load_file(path, fmt, comp, name)
        if header is None:
            header = h
        elif list(h) != list(header):
            raise QueryError(
                f"Table {name!r}: files have different columns "
                f"({', '.join(header)}) vs ({', '.join(h)}) in {os.path.basename(path)}"
            )
        rows.extend(r)
    if header is None:
        return [], []
    return header, rows


# --------------------------------------------------------------------------- evaluation helpers

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        n = parse_number(b.strip())
        if n is not None:
            return a, n
        return str(a), b
    if isinstance(a, str) and is_num(b):
        n = parse_number(a.strip())
        if n is not None:
            return n, b
        return a, str(b)
    return a, b


def compare(op, a, b):
    if a is None or b is None:
        return None
    a, b = coerce_pair(a, b)
    if op == "=":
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
    raise QueryError(f"Unknown operator {op}")


_like_cache = {}


def like_regex(pattern):
    r = _like_cache.get(pattern)
    if r is None:
        parts = []
        for ch in pattern:
            if ch == "%":
                parts.append(".*")
            elif ch == "_":
                parts.append(".")
            else:
                parts.append(re.escape(ch))
        r = re.compile("^" + "".join(parts) + "$", re.DOTALL)
        _like_cache[pattern] = r
    return r


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    return (2, str(v))


def order_key(v, desc):
    """ORDER BY key: NULLs sort last for both ASC and DESC (sort is reversed for DESC)."""
    null_rank = 0 if desc else 1
    if v is None:
        return (null_rank, (0, 0))
    return (1 - null_rank, sort_key(v))


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        v = round(v, 10)
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return str(v)


# --------------------------------------------------------------------------- engine

class Engine:
    def __init__(self, data_dir, sharded=None):
        self.data_dir = data_dir
        self.tables = discover_tables(data_dir)
        self.tables.update(sharded or {})

    def get_table(self, name):
        path = self.tables.get(name)
        if path is None:
            # allow case-insensitive match as a fallback
            matches = [k for k in self.tables if k.lower() == name.lower()]
            if len(matches) == 1:
                path = self.tables[matches[0]]
        if path is None:
            raise QueryError(f"Unknown table {name!r}")
        return load_table(path, name)

    # --- resolution
    def setup_sources(self, q):
        self.sources = []  # list of (names set, header)
        refs = [q.table] + [j.table for j in q.joins]
        data = []
        for tr in refs:
            header, rows = self.get_table(tr.name)
            names = {tr.alias} if tr.alias else {tr.name}
            if tr.alias is None:
                names.add(tr.name.split(".")[-1])
            else:
                names.add(tr.name)
            self.sources.append((names, header, tr))
            data.append(rows)
        seen = set()
        for tr in refs:
            a = tr.alias or tr.name
            if a in seen:
                raise QueryError(f"Duplicate table alias {a!r}")
            seen.add(a)
        return data

    def resolve(self, ref):
        if ref.resolved is not None:
            return ref.resolved
        cands = []
        for si, (names, header, tr) in enumerate(self.sources):
            if ref.qualifier is not None:
                primary = tr.alias or tr.name
                if ref.qualifier != primary and ref.qualifier not in names:
                    continue
            for h in header:
                if h == ref.name:
                    cands.append((si, h))
        if not cands:
            # case-insensitive fallback
            for si, (names, header, tr) in enumerate(self.sources):
                if ref.qualifier is not None:
                    lower = {n.lower() for n in names}
                    if ref.qualifier.lower() not in lower:
                        continue
                for h in header:
                    if h.lower() == ref.name.lower():
                        cands.append((si, h))
        if not cands:
            raise QueryError(f"Unknown column {ref.text()!r}")
        if len({c[0] for c in cands}) > 1:
            raise QueryError(f"Ambiguous column {ref.text()!r}")
        ref.resolved = cands[0]
        return ref.resolved

    def resolve_all(self, node, allow_agg):
        if node is None:
            return
        if isinstance(node, ColumnRef):
            self.resolve(node)
        elif isinstance(node, Aggregate):
            if not allow_agg:
                raise QueryError("Aggregate functions are not allowed here")
            if node.arg is not None:
                self.resolve(node.arg)
        elif isinstance(node, Compare):
            self.resolve_all(node.left, allow_agg)
            self.resolve_all(node.right, allow_agg)
        elif isinstance(node, Like):
            self.resolve_all(node.left, allow_agg)
            self.resolve_all(node.pattern, allow_agg)
        elif isinstance(node, IsNull):
            self.resolve_all(node.operand, allow_agg)
        elif isinstance(node, BoolOp):
            for it in node.items:
                self.resolve_all(it, allow_agg)
        elif isinstance(node, Not):
            self.resolve_all(node.item, allow_agg)

    # --- evaluation
    def value(self, node, row, group):
        if isinstance(node, Literal):
            return node.value
        if isinstance(node, ColumnRef):
            si, col = node.resolved
            src = row[si]
            return None if src is None else src.get(col)
        if isinstance(node, Aggregate):
            if group is None:
                raise QueryError("Aggregate functions are not allowed here")
            return self.aggregate(node, group)
        raise QueryError("Unsupported expression")

    def aggregate(self, agg, rows):
        if agg.arg is None:
            return len(rows)
        si, col = agg.arg.resolved
        vals = []
        for r in rows:
            src = r[si]
            v = None if src is None else src.get(col)
            if v is not None:
                vals.append(v)
        if agg.func == "COUNT":
            return len(vals)
        if not vals:
            return None
        if agg.func == "SUM":
            if not all(is_num(v) for v in vals):
                raise QueryError(f"SUM requires a numeric column: {agg.arg.text()}")
            total = sum(vals)
            if isinstance(total, float):
                total = round(total, 10)
            return total
        keyed = sorted(vals, key=sort_key)
        return keyed[0] if agg.func == "MIN" else keyed[-1]

    def truth(self, node, row, group):
        if isinstance(node, BoolOp):
            if node.op == "AND":
                result = True
                for it in node.items:
                    v = self.truth(it, row, group)
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for it in node.items:
                v = self.truth(it, row, group)
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(node, Not):
            v = self.truth(node.item, row, group)
            return None if v is None else not v
        if isinstance(node, Compare):
            return compare(node.op, self.value(node.left, row, group),
                           self.value(node.right, row, group))
        if isinstance(node, Like):
            a = self.value(node.left, row, group)
            p = self.value(node.pattern, row, group)
            if a is None or p is None:
                return None
            m = bool(like_regex(str(p)).match(format_value(a) if not isinstance(a, str) else a))
            return (not m) if node.negate else m
        if isinstance(node, IsNull):
            v = self.value(node.operand, row, group) is None
            return (not v) if node.negate else v
        raise QueryError("Invalid boolean expression")

    # --- execution
    def execute(self, q):
        data = self.setup_sources(q)

        # expand select list
        items = []
        for it in q.select:
            if isinstance(it.expr, Star):
                matched = False
                for si, (names, header, tr) in enumerate(self.sources):
                    if it.expr.qualifier is not None and it.expr.qualifier not in names \
                            and it.expr.qualifier != (tr.alias or tr.name):
                        continue
                    matched = True
                    for h in header:
                        ref = ColumnRef(None, h)
                        ref.resolved = (si, h)
                        items.append(SelectItem(ref, None))
                if not matched:
                    raise QueryError(f"Unknown table {it.expr.qualifier!r}")
            else:
                items.append(it)

        for it in items:
            self.resolve_all(it.expr, True)
        for ji, j in enumerate(q.joins, start=1):
            self.resolve(j.left)
            self.resolve(j.right)
            sides = sorted((j.left.resolved[0], j.right.resolved[0]))
            if sides[1] != ji or sides[0] >= ji:
                raise QueryError("JOIN condition must reference both tables")
        self.resolve_all(q.where, False)
        for g in q.group_by:
            self.resolve(g)
        self.resolve_all(q.having, True)

        out_names = []
        for it in items:
            if it.alias is not None:
                out_names.append(it.alias)
            elif isinstance(it.expr, ColumnRef):
                out_names.append(it.expr.resolved[1])
            else:
                out_names.append(it.expr.text())

        # order-by resolution: position, output alias, or expression
        order_specs = []
        for expr, desc in q.order_by:
            if isinstance(expr, tuple):
                pos = expr[1]
                if pos < 1 or pos > len(items):
                    raise QueryError(f"ORDER BY position {pos} out of range")
                order_specs.append(("out", pos - 1, desc))
                continue
            if isinstance(expr, ColumnRef) and expr.qualifier is None:
                idx = [i for i, it in enumerate(items) if it.alias == expr.name]
                if len(idx) == 1:
                    order_specs.append(("out", idx[0], desc))
                    continue
            if isinstance(expr, Literal):
                raise QueryError("Cannot ORDER BY a literal")
            self.resolve_all(expr, True)
            order_specs.append(("expr", expr, desc))

        # FROM / JOIN
        rows = [(r,) for r in data[0]]
        for ji, j in enumerate(q.joins, start=1):
            rows = self.join(rows, data[ji], j, ji)

        # WHERE
        if q.where is not None:
            rows = [r for r in rows if self.truth(q.where, r, None) is True]

        has_agg = any(contains_agg(it.expr) for it in items) or q.having is not None \
            or any(s[0] == "expr" and contains_agg(s[1]) for s in order_specs)
        grouped = bool(q.group_by) or has_agg

        results = []  # (out_values, row_ctx, group_ctx)
        if grouped:
            group_keys = {g.resolved for g in q.group_by}
            for it in items:
                check_grouped(it.expr, group_keys)
            for s in order_specs:
                if s[0] == "expr":
                    check_grouped(s[1], group_keys)
            if q.having is not None:
                check_grouped(q.having, group_keys)
            groups = OrderedDict()
            if q.group_by:
                for r in rows:
                    key = tuple(group_key_value(self.value(g, r, None)) for g in q.group_by)
                    groups.setdefault(key, []).append(r)
            else:
                groups[()] = rows
            for grp in groups.values():
                rep = grp[0] if grp else tuple(None for _ in self.sources)
                if q.having is not None and self.truth(q.having, rep, grp) is not True:
                    continue
                vals = [self.value(it.expr, rep, grp) for it in items]
                results.append((vals, rep, grp))
        else:
            for r in rows:
                vals = [self.value(it.expr, r, None) for it in items]
                results.append((vals, r, None))

        if q.distinct:
            seen = set()
            uniq = []
            for res in results:
                key = tuple(group_key_value(v) for v in res[0])
                if key not in seen:
                    seen.add(key)
                    uniq.append(res)
            results = uniq

        for kind, ref, desc in reversed(order_specs):
            if kind == "out":
                keyf = (lambda i, d: lambda res: order_key(res[0][i], d))(ref, desc)
            else:
                keyf = (lambda e, d: lambda res: order_key(self.value(e, res[1], res[2]), d))(ref, desc)
            results.sort(key=keyf, reverse=desc)

        out = [res[0] for res in results]
        start = q.offset or 0
        out = out[start:]
        if q.limit is not None:
            out = out[: q.limit]
        return out_names, out

    def join(self, left_rows, right_rows, j, ri_src):
        lref, rref = j.left, j.right
        if lref.resolved[0] == ri_src:
            lref, rref = rref, lref
        lsrc, lcol = lref.resolved
        rcol = rref.resolved[1]
        index = {}
        for ri, r in enumerate(right_rows):
            k = join_key(r.get(rcol))
            if k is not None:
                index.setdefault(k, []).append(ri)
        out = []
        matched_right = set()
        for l in left_rows:
            ls = l[lsrc]
            k = join_key(None if ls is None else ls.get(lcol))
            hits = index.get(k, []) if k is not None else []
            for ri in hits:
                out.append(l + (right_rows[ri],))
                matched_right.add(ri)
            if not hits and j.kind in ("LEFT", "FULL"):
                out.append(l + (None,))
        if j.kind in ("RIGHT", "FULL"):
            for ri, r in enumerate(right_rows):
                if ri not in matched_right:
                    out.append((None,) * ri_src + (r,))
        return out


def join_key(v):
    if v is None:
        return None
    if is_num(v):
        return ("n", float(v))
    n = parse_number(v.strip())
    if n is not None:
        return ("n", float(n))
    return ("s", v)


def group_key_value(v):
    if is_num(v):
        return ("n", float(v))
    return ("s", v)


def contains_agg(node):
    if isinstance(node, Aggregate):
        return True
    if isinstance(node, (Compare,)):
        return contains_agg(node.left) or contains_agg(node.right)
    if isinstance(node, Like):
        return contains_agg(node.left) or contains_agg(node.pattern)
    if isinstance(node, IsNull):
        return contains_agg(node.operand)
    if isinstance(node, BoolOp):
        return any(contains_agg(i) for i in node.items)
    if isinstance(node, Not):
        return contains_agg(node.item)
    return False


def check_grouped(node, group_keys):
    if isinstance(node, ColumnRef):
        if node.resolved not in group_keys:
            raise QueryError(
                f"Column {node.text()!r} must appear in the GROUP BY clause "
                f"or be used in an aggregate function")
    elif isinstance(node, Compare):
        check_grouped(node.left, group_keys)
        check_grouped(node.right, group_keys)
    elif isinstance(node, Like):
        check_grouped(node.left, group_keys)
        check_grouped(node.pattern, group_keys)
    elif isinstance(node, IsNull):
        check_grouped(node.operand, group_keys)
    elif isinstance(node, BoolOp):
        for i in node.items:
            check_grouped(i, group_keys)
    elif isinstance(node, Not):
        check_grouped(node.item, group_keys)


# --------------------------------------------------------------------------- output

def to_markdown(header, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(header)]

    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ")

    hdr = [esc(h) for h in header]
    cells = [[esc(c) for c in r] for r in cells]
    widths = [max([len(hdr[i])] + [len(r[i]) for r in cells]) for i in range(len(hdr))]
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in cells:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow(["NULL" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8") as fh:
                return fh.read()
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        if not os.path.isdir(args.data):
            raise QueryError(f"Data directory not found: {args.data}")
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(tokenize(sql)).parse()
        sharded = resolve_sharded(args.sharded)
        header, rows = Engine(args.data, sharded).execute(query)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as e:
            print(f"Error: cannot write output: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    code = main()
    if "pyarrow" in sys.modules:
        # pyarrow's background thread pools can occasionally deadlock during
        # interpreter shutdown; all work is done, so flush and exit directly.
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code or 0)
    sys.exit(code)
