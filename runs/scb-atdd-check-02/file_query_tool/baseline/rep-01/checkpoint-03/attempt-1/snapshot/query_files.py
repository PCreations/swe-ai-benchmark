#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/Parquet/JSON files."""
import argparse
import glob
import bz2
import csv
import datetime
import gzip
import io
import json
import math
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "LIMIT", "OFFSET",
    "AND", "OR", "NOT", "LIKE", "ASC", "DESC", "IS", "NULL", "TRUE", "FALSE",
    "NULLS", "FIRST", "LAST", "CROSS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # KW, IDENT, QIDENT, STR, NUM, OP, EOF
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
            continue
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j + 1
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j == -1:
                raise QueryError("Unterminated comment")
            i = j + 2
            continue
        if c == "'":
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise QueryError("Unterminated string literal")
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(sql[j])
                j += 1
            toks.append(Tok("STR", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = sql.find(close, i + 1)
            if j == -1:
                raise QueryError("Unterminated quoted identifier")
            toks.append(Tok("QIDENT", sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        m = re.compile(r"[A-Za-z0-9_$]+").match(sql, i)
        if m:
            word = m.group(0)
            end = m.end()
            if word.isdigit():
                prev_dot = toks and toks[-1].kind == "OP" and toks[-1].value == "."
                m2 = re.compile(r"\.[0-9]+").match(sql, end)
                if m2 and not prev_dot:
                    toks.append(Tok("NUM", word + m2.group(0), i, m2.end()))
                    i = m2.end()
                    continue
                toks.append(Tok("NUM", word, i, end))
            elif word.upper() in KEYWORDS:
                toks.append(Tok("KW", word.upper(), i, end))
            else:
                toks.append(Tok("IDENT", word, i, end))
            i = end
            continue
        two = sql[i:i + 2]
        if two in ("<=", ">=", "!=", "<>", "=="):
            toks.append(Tok("OP", {"<>": "!=", "==": "="}.get(two, two), i, i + 2))
            i += 2
            continue
        if c in "=<>(),.*-+;":
            toks.append(Tok("OP", c, i, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r in query" % c)
    toks.append(Tok("EOF", None, n, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Col:
    def __init__(self, parts):
        self.parts = parts


class Lit:
    def __init__(self, value):
        self.value = value


class Star:
    def __init__(self, qualifier):
        self.qualifier = qualifier


class Agg:
    def __init__(self, func, arg, distinct=False):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct


class Cmp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Like:
    def __init__(self, expr, pattern, negated):
        self.expr = expr
        self.pattern = pattern
        self.negated = negated


class IsNull:
    def __init__(self, expr, negated):
        self.expr = expr
        self.negated = negated


class BoolOp:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items


class Not:
    def __init__(self, expr):
        self.expr = expr


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr = expr
        self.alias = alias
        self.text = text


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
    pass


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.pos = 0

    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def is_kw(self, *kws, k=0):
        t = self.peek(k)
        return t.kind == "KW" and t.value in kws

    def is_op(self, op, k=0):
        t = self.peek(k)
        return t.kind == "OP" and t.value == op

    def accept_kw(self, kw):
        if self.is_kw(kw):
            self.pos += 1
            return True
        return False

    def accept_op(self, op):
        if self.is_op(op):
            self.pos += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            raise QueryError("Expected %s near %s" % (kw, self.near()))

    def expect_op(self, op):
        if not self.accept_op(op):
            raise QueryError("Expected '%s' near %s" % (op, self.near()))

    def near(self):
        t = self.peek()
        if t.kind == "EOF":
            return "end of query"
        return repr(self.sql[t.start:t.start + 30])

    def name_part(self):
        t = self.peek()
        if t.kind in ("IDENT", "QIDENT", "NUM"):
            self.pos += 1
            return t.value
        raise QueryError("Expected identifier near %s" % self.near())

    def dotted_name(self):
        parts = [self.name_part()]
        while self.is_op("."):
            self.pos += 1
            parts.append(self.name_part())
        return parts

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        q.distinct = self.accept_kw("DISTINCT")
        q.select = [self.select_item()]
        while self.accept_op(","):
            q.select.append(self.select_item())
        self.expect_kw("FROM")
        q.table = self.table_ref()
        q.joins = []
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER", "CROSS"):
                kind = self.peek().value
                self.pos += 1
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.peek().value
                self.pos += 1
                self.accept_kw("OUTER")
            if kind is None:
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            cond = None
            if kind != "CROSS":
                self.expect_kw("ON")
                cond = self.bool_expr()
            q.joins.append(Join(kind, tref, cond))
        q.where = None
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        q.group_by = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
        q.having = None
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        q.order_by = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        q.limit = None
        q.offset = None
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            raise QueryError("Unexpected token near %s" % self.near())
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind == "NUM" and t.value.isdigit():
            self.pos += 1
            return int(t.value)
        raise QueryError("%s requires a non-negative integer" % what)

    def table_ref(self):
        parts = self.dotted_name()
        alias = None
        if self.accept_kw("AS"):
            alias = self.name_part()
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.next().value
        return TableRef(parts, alias)

    def select_item(self):
        start = self.peek().start
        if self.is_op("*"):
            self.pos += 1
            return SelectItem(Star(None), None, "*")
        if (self.peek().kind in ("IDENT", "QIDENT") and self.is_op(".", 1)):
            # qualified star: a.b.*
            save = self.pos
            parts = [self.name_part()]
            while self.accept_op("."):
                if self.accept_op("*"):
                    return SelectItem(Star(".".join(parts)), None, "*")
                parts.append(self.name_part())
            self.pos = save
        e = self.expr()
        text = self.sql[start:self.toks[self.pos - 1].end].strip()
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind not in ("IDENT", "QIDENT", "STR"):
                raise QueryError("Expected alias after AS")
            alias = t.value
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.next().value
        return SelectItem(e, alias, text)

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

    # boolean expressions
    def bool_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.expr()
        t = self.peek()
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.pos += 1
            return Cmp(t.value, left, self.expr())
        if self.is_kw("NOT") and self.is_kw("LIKE", k=1):
            self.pos += 2
            return Like(left, self.expr(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.expr(), False)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def expr(self):
        t = self.peek()
        if self.is_op("("):
            self.pos += 1
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if t.kind == "STR":
            self.pos += 1
            return Lit(t.value)
        if t.kind == "NUM":
            self.pos += 1
            return Lit(parse_number(t.value))
        if t.kind == "OP" and t.value in ("-", "+") and self.peek(1).kind == "NUM":
            self.pos += 2
            v = parse_number(self.toks[self.pos - 1].value)
            return Lit(-v if t.value == "-" else v)
        if t.kind == "KW":
            if t.value == "NULL":
                self.pos += 1
                return Lit(None)
            if t.value in ("TRUE", "FALSE"):
                self.pos += 1
                return Lit(t.value == "TRUE")
        if t.kind == "IDENT" and t.value.upper() in AGGREGATES and self.is_op("(", 1):
            func = t.value.upper()
            self.pos += 2
            distinct = self.accept_kw("DISTINCT")
            if self.is_op("*"):
                if func != "COUNT" or distinct:
                    raise QueryError("Only COUNT accepts '*'")
                self.pos += 1
                arg = None
            else:
                arg = self.expr()
                if not isinstance(arg, Col):
                    raise QueryError("Aggregate %s requires a column reference" % func)
            self.expect_op(")")
            return Agg(func, arg, distinct)
        if t.kind in ("IDENT", "QIDENT"):
            if self.is_op("(", 1):
                raise QueryError("Unsupported function %s" % t.value)
            return Col(self.dotted_name())
        raise QueryError("Unexpected token near %s" % self.near())


def parse_number(text):
    if re.fullmatch(r"[0-9]+", text):
        return int(text)
    return Decimal(text)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?[0-9]+$")
NUM_RE = re.compile(r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?$")

FORMATS = {".csv": "csv", ".tsv": "tsv", ".parquet": "parquet",
           ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}
COMPRESSIONS = {".gz": "gz", ".gzip": "gz", ".bz2": "bz2"}


def split_data_filename(fn):
    """Return (stem, format, compression) or None if not a supported data file."""
    lower = fn.lower()
    comp = None
    base = fn
    for ext, c in COMPRESSIONS.items():
        if lower.endswith(ext):
            comp = c
            base = fn[:-len(ext)]
            lower = base.lower()
            break
    for ext, f in FORMATS.items():
        if lower.endswith(ext) and len(base) > len(ext):
            return base[:-len(ext)], f, comp
    return None


def open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def read_text(path, comp):
    try:
        with open_binary(path, comp) as f:
            data = f.read()
    except (OSError, EOFError) as e:
        raise QueryError("Cannot read file %s: %s" % (path, e))
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError("Cannot decode file: %s" % path)


def normalize_native(v):
    """Convert a value from a typed source (JSON/Parquet) to an engine value."""
    if v is None or isinstance(v, (bool, int, Decimal)):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat(sep=" ") if isinstance(v, datetime.datetime) else v.isoformat()
    return str(v)


def load_delimited(path, comp, delimiter):
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None)
    if header is None or not any(h.strip() for h in header):
        raise QueryError("Invalid file (missing header): %s" % path)
    header = [h.strip() for h in header]
    raw = []
    for r in reader:
        if not r:
            continue
        if len(r) < len(header):
            r = r + [""] * (len(header) - len(r))
        raw.append(r[:len(header)])
    return header, raw


def records_to_table(records, path):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Unsupported JSON structure in %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[rec.get(c) for c in columns] for rec in records]
    return columns, rows


def json_to_table(obj, path):
    if isinstance(obj, list):
        if obj and all(isinstance(x, list) for x in obj):
            raise QueryError("Unsupported JSON structure (no column names) in %s" % path)
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if not obj:
            return [], []
        keys = list(obj.keys())
        if set(keys) >= {"columns", "data"} and isinstance(obj["columns"], list) \
                and isinstance(obj["data"], list) and set(keys) <= {"columns", "data", "index"}:
            columns = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                if not isinstance(r, list) or len(r) != len(columns):
                    raise QueryError("Malformed JSON data in %s" % path)
                rows.append(list(r))
            return columns, rows
        vals = list(obj.values())
        if all(isinstance(v, list) for v in vals):
            n = len(vals[0])
            if any(len(v) != n for v in vals):
                raise QueryError("JSON columns have different lengths in %s" % path)
            return keys, [[v[i] for v in vals] for i in range(n)]
        if all(isinstance(v, dict) for v in vals):
            # column -> {index -> value}
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            return keys, [[v.get(i) for v in vals] for i in index]
        return records_to_table([obj], path)
    raise QueryError("Unsupported JSON structure in %s" % path)


def parse_jsonl(text, path):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError:
            raise QueryError("Invalid JSON on line %d of %s" % (ln, path))
    return records


def load_json(path, comp, fmt):
    text = read_text(path, comp)
    if fmt == "json":
        try:
            obj = json.loads(text, parse_float=Decimal)
        except ValueError:
            try:
                obj = parse_jsonl(text, path)
            except QueryError:
                raise QueryError("Invalid JSON file: %s" % path)
        return json_to_table(obj, path)
    try:
        records = parse_jsonl(text, path)
    except QueryError:
        try:
            obj = json.loads(text, parse_float=Decimal)
        except ValueError:
            raise QueryError("Invalid JSON Lines file: %s" % path)
        return json_to_table(obj, path)
    if len(records) == 1 and not isinstance(records[0], dict):
        return json_to_table(records[0], path)
    if any(not isinstance(r, dict) for r in records):
        raise QueryError("Unsupported JSON Lines structure in %s" % path)
    return records_to_table(records, path)


def load_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if comp is None:
            table = pq.read_table(path)
        else:
            with open_binary(path, comp) as f:
                data = f.read()
            import pyarrow as pa
            table = pq.read_table(pa.BufferReader(data))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Cannot read Parquet file %s: %s" % (path, e))
    columns = [str(c) for c in table.column_names]
    # drop pandas index columns that are stored as regular columns
    keep = [i for i, c in enumerate(columns) if not re.fullmatch(r"__index_level_\d+__", c)]
    cols_data = [table.column(i).to_pylist() for i in keep]
    columns = [columns[i] for i in keep]
    rows = [list(r) for r in zip(*cols_data)] if cols_data else []
    return columns, rows


class Table:
    def __init__(self, name, sources, sharded=False):
        self.name = name
        self.sources = sources  # list of (path, fmt, comp)
        self.sharded = sharded
        self._loaded = False
        self.columns = None
        self.rows = None

    @property
    def path(self):
        return self.sources[0][0] if self.sources else self.name

    def load(self):
        if self._loaded:
            return
        parts = []  # (columns, rows, is_text)
        for path, fmt, comp in self.sources:
            try:
                if self.sharded and source_is_empty(path, fmt, comp):
                    continue
                if fmt in ("csv", "tsv"):
                    cols, rows = load_delimited(path, comp, "," if fmt == "csv" else "\t")
                    parts.append((cols, rows, True, path))
                elif fmt == "parquet":
                    cols, rows = load_parquet(path, comp)
                    parts.append((cols, rows, False, path))
                else:
                    cols, rows = load_json(path, comp, fmt)
                    parts.append((cols, rows, False, path))
            except OSError as e:
                raise QueryError("Cannot read file %s: %s" % (path, e))
            if self.sharded and not parts[-1][0] and not parts[-1][1]:
                parts.pop()
        if not parts:
            self.columns = []
            self.rows = []
            self._loaded = True
            return
        header = list(parts[0][0])
        if len(set(header)) != len(header):
            raise QueryError("Duplicate column names in %s" % parts[0][3])
        aligned = []
        for cols, rows, is_text, path in parts:
            if cols != header:
                if sorted(cols) != sorted(header):
                    raise QueryError(
                        "Files for table '%s' have different columns: %s has [%s], %s has [%s]"
                        % (self.name, parts[0][3], ", ".join(header), path, ", ".join(cols)))
                perm = [cols.index(c) for c in header]
                rows = [[r[i] for i in perm] for r in rows]
            aligned.append((rows, is_text))
        ncol = len(header)
        # Type inference across all textual sources together
        converters = []
        for ci in range(ncol):
            vals = [r[ci].strip() for rows, is_text in aligned if is_text
                    for r in rows if r[ci].strip() != ""]
            if vals and all(INT_RE.match(v) for v in vals):
                converters.append(int)
            elif vals and all(NUM_RE.match(v) for v in vals):
                converters.append(Decimal)
            else:
                converters.append(None)
        out_rows = []
        for rows, is_text in aligned:
            if is_text:
                for r in rows:
                    out = []
                    for ci in range(ncol):
                        v = r[ci]
                        if v.strip() == "":
                            out.append(None)
                        elif converters[ci] is not None:
                            out.append(converters[ci](v.strip()))
                        else:
                            out.append(v)
                    out_rows.append(tuple(out))
            else:
                for r in rows:
                    out_rows.append(tuple(normalize_native(v) for v in r))
        self.columns = header
        self.rows = out_rows
        self._loaded = True


def source_is_empty(path, fmt, comp):
    if fmt == "parquet":
        try:
            return os.path.getsize(path) == 0
        except OSError as e:
            raise QueryError("Cannot read file %s: %s" % (path, e))
    return read_text(path, comp).strip() == ""


def parse_sharded(spec):
    if "=" not in spec:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    name, pattern = spec.split("=", 1)
    name = name.strip()
    if not name or not pattern:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    sources = []
    for path in paths:
        info = split_data_filename(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        sources.append((path, fmt, comp))
    return name, Table(name, sources, sharded=True)


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    sources = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        prefix = [] if rel == "." else [p.replace(".", "_") for p in rel.split(os.sep)]
        for fn in sorted(files):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join(prefix + [stem.replace(".", "_")])
            sources.setdefault(name, []).append((os.path.join(root, fn), fmt, comp))
    return {name: Table(name, srcs) for name, srcs in sources.items()}


def lookup_table(tables, parts):
    name = ".".join(parts)
    candidates = [name, ".".join(p.replace(".", "_") for p in parts)]
    for c in candidates:
        if c in tables:
            return tables[c]
    lowered = {k.lower(): v for k, v in tables.items()}
    for c in candidates:
        if c.lower() in lowered:
            return lowered[c.lower()]
    raise QueryError("Unknown table: %s" % name)


# ---------------------------------------------------------------------------
# Execution helpers
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        try:
            return a, Decimal(b.strip())
        except InvalidOperation:
            return str(a), b
    if isinstance(a, str) and is_num(b):
        try:
            return Decimal(a.strip()), b
        except InvalidOperation:
            return a, format_value(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return str(a), str(b)
    return a, b


def compare(a, b):
    a, b = coerce_pair(a, b)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def like_regex(pattern):
    out = []
    for ch in pattern:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("".join(out), re.DOTALL)


def format_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


class Scope:
    """Describes the columns of a (possibly joined) row tuple."""

    def __init__(self):
        self.entries = []  # (alias, table_name, columns, offset)
        self.width = 0

    def add(self, alias, table_name, columns):
        self.entries.append((alias, table_name, columns, self.width))
        self.width += len(columns)

    def _match_qualifier(self, qual):
        res = [e for e in self.entries if e[0] == qual or e[1] == qual]
        if not res:
            ql = qual.lower()
            res = [e for e in self.entries
                   if (e[0] or "").lower() == ql or e[1].lower() == ql]
        return res

    def resolve(self, parts):
        col = parts[-1]
        if len(parts) > 1:
            qual = ".".join(parts[:-1])
            entries = self._match_qualifier(qual)
            if not entries:
                raise QueryError("Unknown table or alias: %s" % qual)
        else:
            entries = self.entries
        for exact in (True, False):
            hits = []
            for e in entries:
                for i, c in enumerate(e[2]):
                    if (c == col) if exact else (c.lower() == col.lower()):
                        hits.append(e[3] + i)
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
        raise QueryError("Unknown column: %s" % ".".join(parts))

    def star(self, qualifier):
        if qualifier is None:
            entries = self.entries
        else:
            entries = self._match_qualifier(qualifier)
            if not entries:
                raise QueryError("Unknown table or alias: %s" % qualifier)
        out = []
        for e in entries:
            for i, c in enumerate(e[2]):
                out.append((c, e[3] + i))
        return out


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    for child in children(e):
        if contains_agg(child):
            return True
    return False


def children(e):
    if isinstance(e, Cmp):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.expr, e.pattern]
    if isinstance(e, IsNull):
        return [e.expr]
    if isinstance(e, BoolOp):
        return e.items
    if isinstance(e, Not):
        return [e.expr]
    if isinstance(e, Agg):
        return [e.arg] if e.arg is not None else []
    return []


class Compiler:
    """Compiles AST expressions into callables f(row, group) -> value."""

    def __init__(self, scope, allow_agg, group_idx=None, aliases=None):
        self.scope = scope
        self.allow_agg = allow_agg
        self.group_idx = group_idx  # None = not grouped; set of allowed column indices
        self.aliases = aliases or {}  # name -> callable (for HAVING/ORDER alias refs)

    def compile(self, e, in_agg=False):
        if isinstance(e, Lit):
            v = e.value
            return lambda row, grp: v
        if isinstance(e, Col):
            if len(e.parts) == 1 and not in_agg and e.parts[0] in self.aliases:
                try:
                    idx = self.scope.resolve(e.parts)
                except QueryError:
                    idx = None
                if idx is None or (self.group_idx is not None and idx not in self.group_idx):
                    return self.aliases[e.parts[0]]
            idx = self.scope.resolve(e.parts)
            if self.group_idx is not None and not in_agg and idx not in self.group_idx:
                raise QueryError(
                    "Column %s must appear in the GROUP BY clause or be used in an aggregate"
                    % ".".join(e.parts))
            return lambda row, grp: row[idx]
        if isinstance(e, Agg):
            if not self.allow_agg:
                raise QueryError("Aggregate functions are not allowed here")
            if in_agg:
                raise QueryError("Nested aggregate functions are not allowed")
            return self.compile_agg(e)
        if isinstance(e, Cmp):
            lf = self.compile(e.left, in_agg)
            rf = self.compile(e.right, in_agg)
            op = e.op

            def cmp_fn(row, grp):
                a = lf(row, grp)
                b = rf(row, grp)
                if a is None or b is None:
                    return None
                c = compare(a, b)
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
            return cmp_fn
        if isinstance(e, Like):
            ef = self.compile(e.expr, in_agg)
            neg = e.negated
            if isinstance(e.pattern, Lit) and isinstance(e.pattern.value, str):
                rx = like_regex(e.pattern.value)
                pf = None
            else:
                rx = None
                pf = self.compile(e.pattern, in_agg)

            def like_fn(row, grp):
                v = ef(row, grp)
                if v is None:
                    return None
                r = rx
                if r is None:
                    p = pf(row, grp)
                    if p is None:
                        return None
                    r = like_regex(format_value(p))
                m = r.fullmatch(format_value(v)) is not None
                return (not m) if neg else m
            return like_fn
        if isinstance(e, IsNull):
            ef = self.compile(e.expr, in_agg)
            neg = e.negated
            return lambda row, grp: (ef(row, grp) is not None) if neg else (ef(row, grp) is None)
        if isinstance(e, Not):
            ef = self.compile(e.expr, in_agg)

            def not_fn(row, grp):
                v = ef(row, grp)
                return None if v is None else (not truthy(v))
            return not_fn
        if isinstance(e, BoolOp):
            fs = [self.compile(x, in_agg) for x in e.items]
            if e.op == "AND":
                def and_fn(row, grp):
                    result = True
                    for f in fs:
                        v = f(row, grp)
                        if v is None:
                            result = None
                        elif not truthy(v):
                            return False
                    return result
                return and_fn

            def or_fn(row, grp):
                result = False
                for f in fs:
                    v = f(row, grp)
                    if v is None:
                        result = None
                    elif truthy(v):
                        return True
                return result
            return or_fn
        if isinstance(e, Star):
            raise QueryError("'*' is not allowed here")
        raise QueryError("Unsupported expression")

    def compile_agg(self, e):
        func = e.func
        if e.arg is None:
            return lambda row, grp: len(grp) if grp is not None else 1
        idx = self.scope.resolve(e.arg.parts)
        distinct = e.distinct

        def agg_fn(row, grp):
            rows = grp if grp is not None else [row]
            vals = [r[idx] for r in rows if r[idx] is not None]
            if distinct:
                seen = []
                sset = set()
                for v in vals:
                    if v not in sset:
                        sset.add(v)
                        seen.append(v)
                vals = seen
            if func == "COUNT":
                return len(vals)
            if not vals:
                return None
            if func == "SUM":
                total = 0
                for v in vals:
                    if not is_num(v):
                        raise QueryError("SUM requires a numeric column")
                    total += v
                return total
            best = vals[0]
            for v in vals[1:]:
                c = compare(v, best)
                if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                    best = v
            return best
        return agg_fn


def truthy(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if is_num(v):
        return v != 0
    return bool(v)


def null_cmp(a, b, desc=False, nulls_first=None):
    if nulls_first is None:
        nulls_first = desc  # NULLs treated as largest
    if a is None and b is None:
        return 0
    if a is None:
        return -1 if nulls_first else 1
    if b is None:
        return 1 if nulls_first else -1
    c = compare(a, b)
    return -c if desc else c


# ---------------------------------------------------------------------------
# Query execution
# ---------------------------------------------------------------------------

def build_rows(q, tables):
    scope = Scope()
    base = lookup_table(tables, q.table.name)
    base.load()
    scope.add(q.table.alias, base.name, base.columns)
    rows = list(base.rows)
    for j in q.joins:
        t = lookup_table(tables, j.table.name)
        t.load()
        left_scope_width = scope.width
        left_entries = len(scope.entries)
        scope.add(j.table.alias, t.name, t.columns)
        right_rows = t.rows
        lw = left_scope_width
        rw = len(t.columns)
        null_left = (None,) * lw
        null_right = (None,) * rw

        cond_fn = None
        hash_keys = None
        if j.cond is not None:
            if contains_agg(j.cond):
                raise QueryError("Aggregate functions are not allowed in JOIN conditions")
            comp = Compiler(scope, allow_agg=False)
            cond_fn = comp.compile(j.cond)
            hash_keys = equi_keys(j.cond, scope, lw)

        matched_right = [False] * len(right_rows)
        out = []
        if hash_keys is not None:
            li, ri = hash_keys
            index = {}
            for k, r in enumerate(right_rows):
                key = r[ri - lw]
                if key is None:
                    continue
                index.setdefault(hash_key(key), []).append(k)
            for lrow in rows:
                key = lrow[li]
                hits = index.get(hash_key(key), []) if key is not None else []
                found = False
                for k in hits:
                    combined = lrow + right_rows[k]
                    if cond_fn(combined, None) is True:
                        out.append(combined)
                        matched_right[k] = True
                        found = True
                if not found and j.kind in ("LEFT", "FULL"):
                    out.append(lrow + null_right)
        else:
            for lrow in rows:
                found = False
                for k, rrow in enumerate(right_rows):
                    combined = lrow + rrow
                    if cond_fn is None or cond_fn(combined, None) is True:
                        out.append(combined)
                        matched_right[k] = True
                        found = True
                if not found and j.kind in ("LEFT", "FULL"):
                    out.append(lrow + null_right)
        if j.kind in ("RIGHT", "FULL"):
            for k, rrow in enumerate(right_rows):
                if not matched_right[k]:
                    out.append(null_left + rrow)
        rows = out
        del left_entries
    return scope, rows


def hash_key(v):
    if isinstance(v, str):
        try:
            if NUM_RE.match(v.strip()):
                return Decimal(v.strip())
        except InvalidOperation:
            pass
    return v


def equi_keys(cond, scope, lw):
    if isinstance(cond, Cmp) and cond.op == "=" and isinstance(cond.left, Col) \
            and isinstance(cond.right, Col):
        a = scope.resolve(cond.left.parts)
        b = scope.resolve(cond.right.parts)
        if a < lw <= b:
            return a, b
        if b < lw <= a:
            return b, a
    return None


def output_name(item):
    if item.alias is not None:
        return item.alias
    if isinstance(item.expr, Col):
        return item.expr.parts[-1]
    return item.text


def execute(q, tables):
    scope, rows = build_rows(q, tables)

    if q.where is not None:
        if contains_agg(q.where):
            raise QueryError("Aggregate functions are not allowed in WHERE")
        wf = Compiler(scope, allow_agg=False).compile(q.where)
        rows = [r for r in rows if wf(r, None) is True]

    # Expand select list
    sel = []  # (name, expr or index)
    for item in q.select:
        if isinstance(item.expr, Star):
            for name, idx in scope.star(item.expr.qualifier):
                sel.append((name, Col(None), idx))
        else:
            sel.append((output_name(item), item.expr, None))

    grouped = bool(q.group_by) or any(
        e is not None and not isinstance(e, Star) and contains_agg(e) for _, e, i in sel
        if i is None) or (q.having is not None)

    if grouped:
        group_idx = []
        for g in q.group_by:
            if not isinstance(g, Col):
                raise QueryError("GROUP BY supports column references only")
            group_idx.append(scope.resolve(g.parts))
        allowed = set(group_idx)
        comp = Compiler(scope, allow_agg=True, group_idx=allowed)
        sel_fns = []
        for name, e, idx in sel:
            if idx is not None:
                if idx not in allowed:
                    raise QueryError(
                        "Column %s must appear in the GROUP BY clause or be used in an aggregate"
                        % name)
                sel_fns.append((lambda i: lambda row, grp: row[i])(idx))
            else:
                sel_fns.append(comp.compile(e))
        groups = {}
        order = []
        for r in rows:
            key = tuple(r[i] for i in group_idx)
            g = groups.get(key)
            if g is None:
                g = groups[key] = []
                order.append(key)
            g.append(r)
        if q.group_by:
            def key_cmp(a, b):
                for x, y in zip(a, b):
                    c = null_cmp(x, y)
                    if c:
                        return c
                return 0
            order.sort(key=functools.cmp_to_key(key_cmp))
            contexts = [(groups[k][0], groups[k]) for k in order]
        else:
            contexts = [(rows[0] if rows else (None,) * scope.width, rows)]
    else:
        sel_fns = []
        comp = Compiler(scope, allow_agg=False)
        for name, e, idx in sel:
            if idx is not None:
                sel_fns.append((lambda i: lambda row, grp: row[i])(idx))
            else:
                sel_fns.append(comp.compile(e))
        contexts = [(r, None) for r in rows]

    names = [s[0] for s in sel]
    alias_fns = {}
    for name, fn in zip(names, sel_fns):
        alias_fns.setdefault(name, fn)

    if q.having is not None:
        hcomp = Compiler(scope, allow_agg=True, group_idx=comp.group_idx, aliases=alias_fns)
        hf = hcomp.compile(q.having)
        contexts = [c for c in contexts if hf(c[0], c[1]) is True]

    results = [(tuple(f(row, grp) for f in sel_fns), row, grp) for row, grp in contexts]

    if q.distinct:
        seen = set()
        uniq = []
        for res in results:
            k = tuple(hash_key(v) for v in res[0])
            if k in seen:
                continue
            seen.add(k)
            uniq.append(res)
        results = uniq

    if q.order_by:
        ocomp = Compiler(scope, allow_agg=grouped, group_idx=comp.group_idx if grouped else None,
                         aliases={})
        keys = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                pos = e.value
                if pos < 1 or pos > len(names):
                    raise QueryError("ORDER BY position %d is out of range" % pos)
                keys.append(("out", pos - 1, oi))
            elif isinstance(e, Col) and len(e.parts) == 1 and e.parts[0] in names:
                keys.append(("out", names.index(e.parts[0]), oi))
            elif isinstance(e, Col) and len(e.parts) == 1 and \
                    sum(1 for n in names if n.lower() == e.parts[0].lower()) == 1 and \
                    not _resolvable(scope, e.parts):
                idx = [n.lower() for n in names].index(e.parts[0].lower())
                keys.append(("out", idx, oi))
            else:
                keys.append(("fn", ocomp.compile(e), oi))

        def key_values(res):
            vals = []
            for kind, ref, oi in keys:
                if kind == "out":
                    vals.append(res[0][ref])
                else:
                    vals.append(ref(res[1], res[2]))
            return vals

        decorated = [(key_values(r), r) for r in results]

        def cmp(a, b):
            for (kind, ref, oi), x, y in zip(keys, a[0], b[0]):
                c = null_cmp(x, y, oi.desc, oi.nulls_first)
                if c:
                    return c
            return 0
        decorated.sort(key=functools.cmp_to_key(cmp))
        results = [d[1] for d in decorated]

    out_rows = [r[0] for r in results]
    if q.offset:
        out_rows = out_rows[q.offset:]
    if q.limit is not None:
        out_rows = out_rows[:q.limit]
    return names, out_rows


def _resolvable(scope, parts):
    try:
        scope.resolve(parts)
        return True
    except QueryError:
        return False


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def cell(v):
        s = "NULL" if v is None else format_value(v)
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    header = [n.replace("|", "\\|") for n in names]
    body = [[cell(v) for v in r] for r in rows]
    widths = [len(h) for h in header]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table_name>=<glob path> (repeatable)")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    args = ap.parse_args(argv)
    try:
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        if args.data is None and not args.sharded:
            raise QueryError("--data is required (or provide --sharded tables)")
        tables = discover_tables(args.data) if args.data is not None else {}
        for spec in args.sharded:
            name, table = parse_sharded(spec)
            for k in [k for k in tables if k.lower() == name.lower()]:
                del tables[k]
            tables[name] = table
        names, rows = execute(q, tables)
        print(to_markdown(names, rows))
        if args.out:
            write_csv(args.out, names, rows)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except OSError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
