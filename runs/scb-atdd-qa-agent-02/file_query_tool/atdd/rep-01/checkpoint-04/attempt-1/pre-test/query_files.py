#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally .gz/.bz2).

Usage:
    python query_files.py --data <dir> --sql <query or .sql file> [--out <file.csv>]
"""
import argparse
import glob
import bz2
import csv
import gzip
import io
import json
import os
import re
import sys
from pathlib import Path


class QueryError(Exception):
    pass


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "IN", "IS", "NULL", "CROSS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+-])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos", "end")

    def __init__(self, kind, value, pos, end):
        self.kind, self.value, self.pos, self.end = kind, value, pos, end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    i = 0
    while i < len(sql):
        m = TOKEN_RE.match(sql, i)
        if not m:
            raise QueryError(f"Unexpected character {sql[i]!r} at position {i}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "number":
            toks.append(Tok("number", float(text) if "." in text else int(text), m.start(), m.end()))
        elif kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qident":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            toks.append(Tok("ident", inner, m.start(), m.end()))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, m.start(), m.end()))
            else:
                toks.append(Tok("ident", text, m.start(), m.end()))
        else:
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            toks.append(Tok("op", text, m.start(), m.end()))
        i = m.end()
    toks.append(Tok("eof", None, len(sql), len(sql)))
    return toks


# --------------------------------------------------------------------------- AST

class Col:
    def __init__(self, qual, name):
        self.qual, self.name = qual, name


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, text):
        self.func, self.arg, self.text = func, arg, text  # arg None => COUNT(*)


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, expr):
        self.expr = expr


class Neg:
    def __init__(self, expr):
        self.expr = expr


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class Star:
    def __init__(self, qual=None):
        self.qual = qual


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, on):
        self.kind, self.table, self.on = kind, table, on


class Query:
    def __init__(self):
        self.distinct = False
        self.items = []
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
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *names, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in names

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, name):
        if self.is_kw(name):
            return self.next()
        return None

    def expect_kw(self, name):
        if not self.is_kw(name):
            raise QueryError(f"Expected {name} but found {self.desc(self.peek())}")
        return self.next()

    def expect_op(self, op):
        if not self.is_op(op):
            raise QueryError(f"Expected '{op}' but found {self.desc(self.peek())}")
        return self.next()

    def expect_ident(self):
        t = self.peek()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {self.desc(t)}")
        return self.next().value

    @staticmethod
    def desc(t):
        return "end of query" if t.kind == "eof" else repr(t.value)

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items.append(self.select_item())
        while self.is_op(","):
            self.next()
            q.items.append(self.select_item())
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER"):
                self.next()
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            if kind is None:
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            self.expect_kw("ON")
            on = self.bool_expr()
            q.joins.append(Join(kind, tref, on))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.is_op(","):
                self.next()
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.is_op(","):
                self.next()
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int("OFFSET")
        while self.is_op(";"):
            self.next()
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.desc(self.peek())}")
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return self.next().value

    def select_item(self):
        start = self.peek().pos
        if self.is_op("*"):
            self.next()
            return SelectItem(Star(), None, "*")
        if self.peek().kind == "ident" and self.is_op(".", k=1) and self.is_op("*", k=2):
            qual = self.next().value
            self.next()
            self.next()
            return SelectItem(Star(qual), None, f"{qual}.*")
        expr = self.value_expr()
        text = self.sql[start:self.toks[self.i - 1].end]
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind not in ("ident", "string"):
                raise QueryError("Expected alias after AS")
            alias = self.next().value
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias, text)

    def table_ref(self):
        parts = [self.expect_ident()]
        while self.is_op("."):
            self.next()
            parts.append(self.expect_ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def column_ref(self):
        name = self.expect_ident()
        if self.is_op("."):
            self.next()
            return Col(name, self.expect_ident())
        return Col(None, name)

    def order_item(self):
        expr = self.value_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return expr, desc

    # boolean expressions
    def bool_expr(self):
        left = self.and_expr()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        if self.is_op("("):
            # Could be a parenthesised boolean expr or a parenthesised value.
            save = self.i
            self.next()
            inner = self.bool_expr()
            self.expect_op(")")
            if not (self.is_op("=", "!=", "<", "<=", ">", ">=") or self.is_kw("LIKE", "IS", "IN")
                    or (self.is_kw("NOT") and self.is_kw("LIKE", "IN", k=1))):
                return inner
            self.i = save
        left = self.value_expr()
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.next().value
            return BinOp(op, left, self.value_expr())
        if self.is_kw("NOT") and self.is_kw("LIKE", k=1):
            self.next()
            self.next()
            return Not(BinOp("LIKE", left, self.value_expr()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.value_expr())
        if self.is_kw("NOT") and self.is_kw("IN", k=1):
            self.next()
            self.next()
            return Not(self.in_list(left))
        if self.accept_kw("IN"):
            return self.in_list(left)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def in_list(self, left):
        # x IN (a, b, ...) is equivalent to (x = a OR x = b OR ...).
        self.expect_op("(")
        items = []
        while True:
            t = self.peek()
            if t.kind == "op" and t.value == "-" and self.peek(1).kind == "number":
                self.next()
                items.append(Neg(Lit(self.next().value)))
            elif t.kind in ("number", "string"):
                self.next()
                items.append(Lit(t.value))
            elif t.kind == "kw" and t.value == "NULL":
                self.next()
                items.append(Lit(None))
            else:
                raise QueryError("IN list must contain only literals")
            if self.is_op(","):
                self.next()
                continue
            break
        self.expect_op(")")
        expr = None
        for item in items:
            eq = BinOp("=", left, item)
            expr = eq if expr is None else BinOp("OR", expr, eq)
        return expr

    def value_expr(self):
        t = self.peek()
        if t.kind == "op" and t.value == "-":
            self.next()
            return Neg(self.value_expr())
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if t.kind == "number":
            self.next()
            return Lit(t.value)
        if t.kind == "string":
            self.next()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "ident" and t.value.upper() in AGGREGATES and self.is_op("(", k=1):
            start = t.pos
            func = self.next().value.upper()
            self.next()
            if self.is_op("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not allowed")
                self.next()
                arg = None
            else:
                arg = self.column_ref()
            end = self.expect_op(")").end
            return Agg(func, arg, self.sql[start:end])
        if t.kind == "ident":
            return self.column_ref()
        raise QueryError(f"Unexpected token {self.desc(t)}")


# --------------------------------------------------------------------------- data loading

FORMATS = (".csv", ".tsv", ".jsonl", ".json", ".parquet")
COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(fn):
    """Return (stem, format, compression) for a supported data file, else None."""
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


def table_name_for(rel_dir_parts, stem):
    parts = list(rel_dir_parts) + [stem]
    return ".".join(p.replace(".", "_") for p in parts)


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression), sorted by filename."""
    tables = {}
    root = Path(data_dir)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = Path(dirpath).relative_to(root).parts
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = table_name_for(rel, stem)
            tables.setdefault(name, []).append((Path(dirpath) / fn, fmt, comp))
    return tables


def resolve_sharded(spec):
    """Parse '<table>=<glob>' into (table_name, sorted list of (path, fmt, comp))."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
    files = []
    for match in sorted(glob.glob(pattern, recursive=True)):
        path = Path(match)
        if not path.is_file():
            continue
        info = split_data_filename(path.name)
        if info is None:
            continue
        if _is_empty_shard(path, info[2]):
            # An empty shard contributes zero rows (and no schema); skip it.
            continue
        files.append((path, info[1], info[2]))
    return name, files


def _is_empty_shard(path, comp):
    try:
        if path.stat().st_size == 0:
            return True
    except OSError:
        return False
    if comp:
        try:
            data = read_bytes(path, comp)
        except QueryError:
            return False
        return data.strip() == b""
    return False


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


def read_bytes(path, comp):
    try:
        if comp == ".gz":
            with gzip.open(path, "rb") as fh:
                return fh.read()
        if comp == ".bz2":
            with bz2.open(path, "rb") as fh:
                return fh.read()
        with open(path, "rb") as fh:
            return fh.read()
    except (OSError, EOFError, ValueError) as exc:
        raise QueryError(f"Cannot read file {path}: {exc}")


def read_text(path, comp):
    data = read_bytes(path, comp)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError(f"File is not valid UTF-8: {path}")


class Text(str):
    """Marker for raw cell text coming from a delimited file (type inferred later)."""


def load_delimited(path, comp, delimiter):
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError(f"Invalid file (missing header): {path}")
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise QueryError(f"Invalid file (missing header): {path}")
    rows = []
    try:
        for rec in reader:
            if not rec:
                continue
            rec = rec + [""] * (len(header) - len(rec))
            rows.append({h: Text(v) for h, v in zip(header, rec[: len(header)])})
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    return header, rows


def py_value(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        if v != v:
            return None
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    return str(v)


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON record in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [{h: py_value(rec.get(h)) for h in header} for rec in records]
    return header, rows


def columns_to_table(obj, path):
    header = list(obj.keys())
    cols = []
    for h in header:
        v = obj[h]
        if isinstance(v, dict):
            v = list(v.values())
        elif not isinstance(v, list):
            v = [v]
        cols.append(v)
    n = max((len(c) for c in cols), default=0)
    rows = []
    for i in range(n):
        rows.append({h: py_value(c[i]) if i < len(c) else None for h, c in zip(header, cols)})
    return header, rows


def load_jsonl(path, comp):
    text = read_text(path, comp)
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            raise QueryError(f"Invalid JSON on line {lineno} of {path}")
    return records_to_table(records, path)


def load_json(path, comp):
    text = read_text(path, comp)
    try:
        obj = json.loads(text)
    except ValueError:
        # Fall back to JSON Lines content stored with a .json suffix.
        return load_jsonl(path, comp)
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, (list, dict)) for v in obj.values()):
            return columns_to_table(obj, path)
        return records_to_table([obj], path)
    raise QueryError(f"Unsupported JSON structure in {path}")


def load_parquet(path, comp):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if comp is None:
            table = pq.read_table(str(path))
        else:
            table = pq.read_table(pa.BufferReader(read_bytes(path, comp)))
    except QueryError:
        raise
    except Exception as exc:
        raise QueryError(f"Invalid Parquet file {path}: {exc}")
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(len(header))]
    rows = [{h: py_value(c[i]) for h, c in zip(header, cols)} for i in range(table.num_rows)]
    return header, rows


def load_file(path, fmt, comp):
    if fmt == ".csv":
        return load_delimited(path, comp, ",")
    if fmt == ".tsv":
        return load_delimited(path, comp, "\t")
    if fmt == ".jsonl":
        return load_jsonl(path, comp)
    if fmt == ".json":
        return load_json(path, comp)
    return load_parquet(path, comp)


def load_table(files):
    """Load and concatenate all files of one table; columns must match exactly."""
    header = None
    rows = []
    if not files:
        return [], []
    for path, fmt, comp in files:
        h, r = load_file(path, fmt, comp)
        if header is None:
            header = h
        elif set(h) != set(header) or len(h) != len(header):
            raise QueryError(
                f"Files for the same table have different columns: "
                f"{files[0][0].name} {header} vs {path.name} {h}"
            )
        rows.extend(r)
    # Per-column type inference for delimited text: numeric if every
    # non-empty text value in the column is numeric.
    numeric = {h: True for h in header}
    is_float = {h: False for h in header}
    for row in rows:
        for h in header:
            v = row[h]
            if type(v) is Text and v != "" and numeric[h]:
                n = parse_number(v.strip())
                if n is None:
                    numeric[h] = False
                elif isinstance(n, float):
                    is_float[h] = True
    for row in rows:
        for h in header:
            v = row[h]
            if type(v) is not Text:
                continue
            if v == "":
                row[h] = None
            elif numeric[h]:
                n = parse_number(v.strip())
                row[h] = float(n) if is_float[h] else n
            else:
                row[h] = str(v)
    return header, rows


# --------------------------------------------------------------------------- evaluation

class Source:
    def __init__(self, alias, table_name, header, rows):
        self.alias, self.table_name, self.header, self.rows = alias, table_name, header, rows


class Context:
    def __init__(self, sources):
        self.sources = sources

    def resolve(self, col):
        """Return (source_index, column_name) for a column reference."""
        if col.qual is not None:
            matches = [i for i, s in enumerate(self.sources) if s.alias == col.qual]
            if not matches:
                matches = [i for i, s in enumerate(self.sources)
                           if s.alias.lower() == col.qual.lower()
                           or s.table_name == col.qual
                           or s.table_name.split(".")[-1] == col.qual]
            if not matches:
                raise QueryError(f"Unknown table or alias '{col.qual}'")
            if len(matches) > 1:
                raise QueryError(f"Ambiguous table reference '{col.qual}'")
            src = self.sources[matches[0]]
            name = self._find_col(src, col.name)
            if name is None:
                raise QueryError(f"Unknown column '{col.qual}.{col.name}'")
            return matches[0], name
        found = []
        for i, s in enumerate(self.sources):
            name = self._find_col(s, col.name)
            if name is not None:
                found.append((i, name))
        if not found:
            raise QueryError(f"Unknown column '{col.name}'")
        if len(found) > 1:
            raise QueryError(f"Ambiguous column '{col.name}'")
        return found[0]

    @staticmethod
    def _find_col(src, name):
        if name in src.header:
            return name
        low = [h for h in src.header if h.lower() == name.lower()]
        return low[0] if len(low) == 1 else None


def coerce_pair(a, b):
    na, nb = isinstance(a, (int, float)), isinstance(b, (int, float))
    if na and nb:
        return a, b
    if na and isinstance(b, str):
        n = parse_number(b.strip())
        return (a, n) if n is not None else (str(a), b)
    if nb and isinstance(a, str):
        n = parse_number(a.strip())
        return (n, b) if n is not None else (a, str(b))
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


def like(value, pattern):
    if value is None or pattern is None:
        return None
    pattern = str(pattern)
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        for ch in pattern:
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(format_value(value) if not isinstance(value, str) else value) is not None


def truthy(v):
    return v is True or (v is not None and v is not False and bool(v))


class Evaluator:
    def __init__(self, ctx):
        self.ctx = ctx
        self.cache = {}

    def col_key(self, col):
        k = id(col)
        r = self.cache.get(k)
        if r is None:
            r = self.ctx.resolve(col)
            self.cache[k] = r
        return r

    def get(self, col, row):
        i, name = self.col_key(col)
        part = row[i]
        return None if part is None else part.get(name)

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            return self.get(e, row)
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise QueryError(f"Aggregate {e.text} not allowed here")
            return self.aggregate(e, group)
        if isinstance(e, BinOp):
            if e.op == "AND":
                l = self.eval(e.left, row, group)
                if l is not None and not truthy(l):
                    return False
                r = self.eval(e.right, row, group)
                if r is not None and not truthy(r):
                    return False
                if l is None or r is None:
                    return None
                return True
            if e.op == "OR":
                l = self.eval(e.left, row, group)
                if l is not None and truthy(l):
                    return True
                r = self.eval(e.right, row, group)
                if r is not None and truthy(r):
                    return True
                if l is None or r is None:
                    return None
                return False
            l = self.eval(e.left, row, group)
            r = self.eval(e.right, row, group)
            if e.op == "LIKE":
                return like(l, r)
            return compare(e.op, l, r)
        if isinstance(e, Not):
            v = self.eval(e.expr, row, group)
            return None if v is None else not truthy(v)
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            if not isinstance(v, (int, float)):
                raise QueryError("Unary minus requires a number")
            return -v
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negate else (v is None)
        raise QueryError("Unsupported expression")

    def aggregate(self, e, group):
        if e.arg is None:
            return len(group)
        vals = [v for v in (self.get(e.arg, r) for r in group) if v is not None]
        if e.func == "COUNT":
            return len(vals)
        if not vals:
            return None
        if e.func == "SUM":
            nums = []
            for v in vals:
                if isinstance(v, (int, float)):
                    nums.append(v)
                else:
                    n = parse_number(str(v).strip())
                    if n is None:
                        raise QueryError(f"SUM requires numeric values in {e.text}")
                    nums.append(n)
            total = sum(nums)
            if isinstance(total, float):
                total = round(total, 10)
            return total
        if all(isinstance(v, (int, float)) for v in vals):
            return min(vals) if e.func == "MIN" else max(vals)
        svals = [v if isinstance(v, str) else format_value(v) for v in vals]
        return min(svals) if e.func == "MIN" else max(svals)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, BinOp):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, (Not, Neg, IsNull)):
        return contains_agg(e.expr)
    return False


def iter_cols(e):
    if isinstance(e, Col):
        yield e
    elif isinstance(e, BinOp):
        yield from iter_cols(e.left)
        yield from iter_cols(e.right)
    elif isinstance(e, (Not, Neg, IsNull)):
        yield from iter_cols(e.expr)


def sort_key(v):
    if v is None:
        # NULLs sort after every non-NULL value in ascending order
        # (and therefore first in descending order, as in PostgreSQL).
        return (2, 0, "")
    if isinstance(v, bool):
        return (1, 0, int(v))
    if isinstance(v, (int, float)):
        return (1, 0, v)
    return (1, 1, str(v))


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return repr(round(v, 10))
    return str(v)


def execute(q, tables):
    def load(tref):
        path = tables.get(tref.name)
        if path is None:
            lowered = {k.lower(): k for k in tables}
            key = lowered.get(tref.name.lower())
            if key is None:
                raise QueryError(f"Unknown table '{tref.name}'")
            path = tables[key]
            name = key
        else:
            name = tref.name
        header, rows = load_table(path)
        return Source(tref.alias or name, name, header, rows)

    sources = [load(q.table)]
    for j in q.joins:
        sources.append(load(j.table))
    aliases = [s.alias for s in sources]
    if len(set(aliases)) != len(aliases):
        raise QueryError("Duplicate table alias in query")

    # Build joined rows (each row is a list aligned with sources; None = null-extended)
    rows = [[r] for r in sources[0].rows]
    for k, j in enumerate(q.joins, start=1):
        if contains_agg(j.on):
            raise QueryError("Aggregates are not allowed in ON")
        sub_ctx = Context(sources[: k + 1])
        ev = Evaluator(sub_ctx)
        right_rows = sources[k].rows
        new_rows = []
        right_matched = [False] * len(right_rows)
        width = k
        for lr in rows:
            matched = False
            for ri, rr in enumerate(right_rows):
                cand = lr + [rr]
                if truthy(ev.eval(j.on, cand)):
                    new_rows.append(cand)
                    matched = True
                    right_matched[ri] = True
            if not matched and j.kind in ("LEFT", "FULL"):
                new_rows.append(lr + [None])
        if j.kind in ("RIGHT", "FULL"):
            for ri, rr in enumerate(right_rows):
                if not right_matched[ri]:
                    new_rows.append([None] * width + [rr])
        rows = new_rows

    ctx = Context(sources)
    ev = Evaluator(ctx)

    # Expand select list
    items = []  # (header, expr)
    for it in q.items:
        if isinstance(it.expr, Star):
            idxs = range(len(sources))
            if it.expr.qual is not None:
                idxs = [i for i, s in enumerate(sources) if s.alias == it.expr.qual
                        or s.table_name == it.expr.qual]
                if not idxs:
                    raise QueryError(f"Unknown table or alias '{it.expr.qual}'")
            for i in idxs:
                for h in sources[i].header:
                    items.append((h, Col(sources[i].alias, h)))
        else:
            if it.alias is not None:
                name = it.alias
            elif isinstance(it.expr, Col):
                name = it.expr.name
            else:
                name = it.text
            items.append((name, it.expr))

    # Validate column references early
    for _, e in items:
        for c in iter_cols(e):
            ev.col_key(c)
        if isinstance(e, Agg) and e.arg is not None:
            ev.col_key(e.arg)

    if q.where is not None:
        if contains_agg(q.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        rows = [r for r in rows if truthy(ev.eval(q.where, r))]

    has_agg = any(contains_agg(e) for _, e in items) or (
        q.having is not None and contains_agg(q.having))
    grouped = bool(q.group_by) or has_agg or q.having is not None

    out_names = [n for n, _ in items]
    output_alias_map = {}
    for n, e in items:
        output_alias_map.setdefault(n, e)
        output_alias_map.setdefault(n.lower(), e)

    def order_expr(e):
        # Unqualified identifiers that match an output alias refer to it.
        if isinstance(e, Col) and e.qual is None:
            try:
                ctx.resolve(e)
                for n, ie in items:
                    if n == e.name and not (isinstance(ie, Col) and ctx.resolve(ie) == ctx.resolve(e)):
                        return ie
                return e
            except QueryError:
                if e.name in output_alias_map:
                    return output_alias_map[e.name]
                if e.name.lower() in output_alias_map:
                    return output_alias_map[e.name.lower()]
                raise
        return e

    order_items = [(order_expr(e), d) for e, d in q.order_by]

    # records: (rep_row, group_or_None)
    if grouped:
        group_keys = [ev.col_key(c) for c in q.group_by]
        key_set = set(group_keys)

        def check_grouped(e, where):
            if isinstance(e, Agg):
                return
            for c in iter_cols(e):
                if ev.col_key(c) not in key_set:
                    raise QueryError(
                        f"Column '{(c.qual + '.') if c.qual else ''}{c.name}' must appear in "
                        f"GROUP BY or be used in an aggregate ({where})")

        def check_tree(e, where):
            if isinstance(e, Agg):
                return
            if isinstance(e, Col):
                check_grouped(e, where)
            elif isinstance(e, BinOp):
                check_tree(e.left, where)
                check_tree(e.right, where)
            elif isinstance(e, (Not, Neg, IsNull)):
                check_tree(e.expr, where)

        for _, e in items:
            check_tree(e, "SELECT")
        if q.having is not None:
            check_tree(q.having, "HAVING")
        for e, _ in order_items:
            check_tree(e, "ORDER BY")

        groups = {}
        order = []
        for r in rows:
            key = tuple(_hashable(None if r[i] is None else r[i].get(n))
                        for i, n in group_keys)
            g = groups.get(key)
            if g is None:
                g = []
                groups[key] = g
                order.append(key)
            g.append(r)
        if not q.group_by:
            records = [(rows[0] if rows else [None] * len(sources), rows)]
        else:
            # Deterministic default ordering for grouped output: by group key.
            order.sort(key=lambda k: tuple(sort_key(v) for v in k))
            records = [(groups[k][0], groups[k]) for k in order]
        if q.having is not None:
            records = [(r, g) for r, g in records if truthy(ev.eval(q.having, r, g))]
    else:
        for e, _ in order_items:
            if contains_agg(e):
                raise QueryError("Aggregates in ORDER BY require GROUP BY")
        records = [(r, None) for r in rows]

    results = []
    for r, g in records:
        vals = tuple(ev.eval(e, r, g) for _, e in items)
        results.append((vals, r, g))

    if q.distinct:
        seen = set()
        uniq = []
        for rec in results:
            k = tuple(_hashable(v) for v in rec[0])
            if k not in seen:
                seen.add(k)
                uniq.append(rec)
        results = uniq

    if order_items:
        keyed = [(tuple(sort_key(ev.eval(e, r, g)) for e, _ in order_items), vals)
                 for vals, r, g in results]
        for idx in range(len(order_items) - 1, -1, -1):
            keyed.sort(key=lambda kv: kv[0][idx], reverse=order_items[idx][1])
        out_rows = [vals for _, vals in keyed]
    else:
        out_rows = [vals for vals, _, _ in results]

    start = q.offset or 0
    if q.limit is not None:
        out_rows = out_rows[start:start + q.limit]
    else:
        out_rows = out_rows[start:]
    return out_names, out_rows


def _hashable(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# --------------------------------------------------------------------------- output

def to_markdown(header, rows):
    str_rows = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in str_rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in str_rows:
        lines.append("| " + " | ".join(c.replace("|", "\\|").ljust(widths[i])
                                       for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        p = Path(arg)
        if len(arg) < 4096 and p.is_file():
            return p.read_text(encoding="utf-8")
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument(
        "--sharded",
        action="append",
        default=[],
        metavar="TABLE=GLOB",
        help="Merge all files matching GLOB into table TABLE (repeatable)",
    )
    ap.add_argument("--out", help="Optional path for the CSV result")
    args = ap.parse_args(argv)

    try:
        if not Path(args.data).is_dir():
            raise QueryError(f"Data directory not found: {args.data}")
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        tables = discover_tables(args.data)
        for spec in args.sharded:
            name, files = resolve_sharded(spec)
            tables[name] = files
        header, rows = execute(q, tables)
    except QueryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except RecursionError:
        print("Error: query too deeply nested", file=sys.stderr)
        return 1

    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as exc:
            print(f"Error: cannot write output: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
