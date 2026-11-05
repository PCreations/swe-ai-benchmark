#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2-compressed).

Usage:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
                          [--sharded <table>=<glob> ...]
"""
import argparse
import bz2
import csv
import glob
import gzip
import json
import os
import re
import sys


class QueryError(Exception):
    """Any user-facing error (bad SQL, unknown table/column, invalid data)."""
    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group: INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR."""
    exit_code = 3

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "WINDOW_ERROR (%s): %s" % (kind, msg))


class CteError(QueryError):
    """CTE_ERROR group: INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND,
    CYCLIC_REFERENCE."""
    exit_code = 4

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "CTE_ERROR (%s): %s" % (kind, msg))


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group: SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE,
    CORRELATED_SUBQUERY_ERROR."""
    exit_code = 5

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "SUBQUERY_ERROR (%s): %s" % (kind, msg))


class UnknownColumn(QueryError):
    pass


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# =========================================================================== data loading
FORMATS = ("csv", "tsv", "parquet", "json", "jsonl")
COMPRESSIONS = ("gz", "bz2")


def _convert_column(raw_values):
    """Convert raw text values into typed values. Empty -> None.

    A column is numeric if every non-empty value parses as a number; otherwise
    all its values stay strings.
    """
    converted = []
    numeric = True
    for v in raw_values:
        if v is None or v == "":
            converted.append(None)
            continue
        if numeric:
            try:
                converted.append(int(v))
                continue
            except ValueError:
                pass
            try:
                f = float(v)
                if f != f or f in (float("inf"), float("-inf")):
                    raise ValueError
                converted.append(f)
                continue
            except ValueError:
                numeric = False
        converted.append(v)
    if not numeric:
        return [None if v == "" else v for v in raw_values]
    return converted


def _normalize_value(v):
    """Normalize a typed value coming from JSON/Parquet."""
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return v
    if isinstance(v, (int, str)):
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return float(v)
    except Exception:
        pass
    return str(v)


def _open_text(path, compression):
    if compression == "gz":
        return gzip.open(path, "rt", newline="", encoding="utf-8-sig")
    if compression == "bz2":
        return bz2.open(path, "rt", newline="", encoding="utf-8-sig")
    return open(path, newline="", encoding="utf-8-sig")


def _open_binary(path, compression):
    if compression == "gz":
        return gzip.open(path, "rb")
    if compression == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_delimited(path, compression, delimiter):
    """Returns (header, columns) where columns are already typed lists."""
    with _open_text(path, compression) as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        header = next(reader, None)
        body = [r for r in reader if r]
    if not header or all(h.strip() == "" for h in header):
        raise QueryError("invalid file (no header): %s" % path)
    header = [h.strip() for h in header]
    cols = [_convert_column([r[i] if i < len(r) else "" for r in body])
            for i in range(len(header))]
    return header, cols, len(body)


def _records_to_columns(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("invalid JSON record in %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    cols = [[_normalize_value(rec.get(k)) for rec in records] for k in header]
    return header, cols, len(records)


def _read_json_obj(obj, path):
    if isinstance(obj, list):
        return _records_to_columns(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, list) for v in obj.values()):
            lengths = {len(v) for v in obj.values()}
            if len(lengths) > 1:
                raise QueryError("columns of different lengths in %s" % path)
            n = lengths.pop()
            header = list(obj.keys())
            cols = [[_normalize_value(x) for x in obj[k]] for k in header]
            return header, cols, n
        if obj and all(isinstance(v, dict) for v in obj.values()):
            # {column: {index: value}} (pandas default orientation)
            header = list(obj.keys())
            index = []
            seen = set()
            for v in obj.values():
                for i in v:
                    if i not in seen:
                        seen.add(i)
                        index.append(i)
            cols = [[_normalize_value(obj[k].get(i)) for i in index] for k in header]
            return header, cols, len(index)
        return _records_to_columns([obj], path)
    raise QueryError("unsupported JSON structure in %s" % path)


def _read_json(path, compression):
    with _open_text(path, compression) as fh:
        text = fh.read()
    try:
        obj = json.loads(text)
    except ValueError:
        # Fall back to line-delimited JSON
        return _read_jsonl_text(text, path)
    return _read_json_obj(obj, path)


def _read_jsonl_text(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError("invalid JSON in %s line %d: %s" % (path, lineno, e))
    return _records_to_columns(records, path)


def _read_jsonl(path, compression):
    with _open_text(path, compression) as fh:
        text = fh.read()
    return _read_jsonl_text(text, path)


def _read_parquet(path, compression):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("pyarrow is required to read parquet files")
    with _open_binary(path, compression) as fh:
        data = fh.read()
    import pyarrow as pa
    try:
        # Single-threaded read: arrow thread pools can deadlock in restricted
        # (sandboxed) environments, and our files are small anyway.
        table = pq.read_table(pa.BufferReader(data), use_threads=False)
    except Exception as e:
        raise QueryError("invalid parquet file %s: %s" % (path, e))
    header = list(table.column_names)
    cols = [[_normalize_value(x) for x in table.column(i).to_pylist()]
            for i in range(len(header))]
    return header, cols, table.num_rows


READERS = {
    "csv": lambda p, c: _read_delimited(p, c, ","),
    "tsv": lambda p, c: _read_delimited(p, c, "\t"),
    "json": _read_json,
    "jsonl": _read_jsonl,
    "parquet": _read_parquet,
}


def split_filename(fn):
    """Return (stem, format, compression) or None if not a supported file."""
    parts = fn.split(".")
    compression = None
    if len(parts) >= 3 and parts[-1].lower() in COMPRESSIONS:
        compression = parts[-1].lower()
        parts = parts[:-1]
    if len(parts) < 2 or parts[-1].lower() not in FORMATS:
        return None
    stem = ".".join(parts[:-1])
    if not stem:
        return None
    return stem, parts[-1].lower(), compression


def _unify_column(values):
    """If a combined column mixes strings and numbers, make it all strings."""
    has_str = any(isinstance(v, str) for v in values)
    has_num = any(isinstance(v, (int, float)) for v in values)
    if has_str and has_num:
        return [None if v is None else (v if isinstance(v, str) else format_value(v))
                for v in values]
    return values


class Table:
    def __init__(self, name):
        self.name = name
        self.sources = []  # (path, format, compression)
        self._loaded = False
        self.columns = []
        self.rows = []

    def add_source(self, path, fmt, compression):
        self.sources.append((path, fmt, compression))

    def load(self):
        if self._loaded:
            return
        header = None
        combined = None
        for path, fmt, compression in self.sources:
            try:
                h, cols, _n = READERS[fmt](path, compression)
            except QueryError:
                raise
            except (OSError, EOFError, UnicodeDecodeError, ValueError, csv.Error) as e:
                raise QueryError("cannot read %s: %s" % (path, e))
            if len(set(h)) != len(h):
                raise QueryError("duplicate column names in %s" % path)
            if header is None:
                header = h
                combined = [list(c) for c in cols]
                first_path = path
                continue
            if set(h) != set(header) or len(h) != len(header):
                raise QueryError(
                    "files for table '%s' have different columns: %s has [%s], %s has [%s]"
                    % (self.name, first_path, ", ".join(header), path, ", ".join(h)))
            pos = {name: i for i, name in enumerate(h)}
            for i, name in enumerate(header):
                combined[i].extend(cols[pos[name]])
        if header is None:  # no source files: empty table without schema
            header, combined = [], []
        combined = [_unify_column(c) for c in combined]
        self.columns = header
        n = len(combined[0]) if combined else 0
        self.rows = [tuple(c[j] for c in combined) for j in range(n)]
        self._loaded = True


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("data directory not found: %s" % data_dir)
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        parts = [] if rel in (".", "") else rel.split(os.sep)
        for fn in sorted(files):
            info = split_filename(fn)
            if info is None:
                continue
            stem, fmt, compression = info
            name = ".".join(parts + [stem.replace(".", "_")])
            key = name.lower()
            if key not in tables:
                tables[key] = Table(name)
            tables[key].add_source(os.path.join(root, fn), fmt, compression)
    return tables


def parse_sharded_spec(spec):
    """Parse '<table_name>=<glob path>' into (name, pattern)."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError("invalid --sharded value %r (expected <table_name>=<glob path>)" % spec)
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", name):
        raise QueryError("invalid table name in --sharded: %r" % name)
    return name, pattern


def sharded_table(name, pattern):
    """Build a Table from all supported files matching the glob pattern,
    concatenated in lexicographic path order."""
    table = Table(name)
    for path in sorted(glob.glob(os.path.expanduser(pattern), recursive=True)):
        if not os.path.isfile(path):
            continue
        info = split_filename(os.path.basename(path))
        if info is None:
            continue
        _stem, fmt, compression = info
        table.add_source(path, fmt, compression)
    return table


# =========================================================================== tokenizer
KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "IN", "WITH", "UNION",
}
ARITH_OPS = ("+", "-", "*", "/", "%")
COMPARE_OPS = ("=", "!=", "<", "<=", ">", ">=")
AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+/%-])
""", re.VERBOSE)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind, self.value, self.pos = kind, value, pos

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError("unexpected character %r at position %d" % (sql[pos], pos))
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "number":
            toks.append(Tok("number", float(text) if "." in text else int(text), pos))
        elif kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            if text[0] == '"':
                toks.append(Tok("ident", text[1:-1].replace('""', '"'), pos))
            else:
                toks.append(Tok("ident", text[1:-1], pos))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, pos))
            else:
                toks.append(Tok("ident", text, pos))
        else:
            toks.append(Tok("op", "!=" if text == "<>" else ("=" if text == "==" else text), pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# =========================================================================== AST
class ColumnRef:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier  # str or None
        self.name = name

    def text(self):
        return self.name if self.qualifier is None else "%s.%s" % (self.qualifier, self.name)


class Literal:
    def __init__(self, value):
        self.value = value


class Aggregate:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # ColumnRef or None for COUNT(*)
        self.distinct = distinct
        self.filter = filter  # boolean expression of FILTER (WHERE ...) or None

    def text(self):
        inner = "*" if self.arg is None else expr_text(self.arg)
        if self.distinct:
            inner = "DISTINCT " + inner
        return "%s(%s)" % (self.func, inner)


class Window:
    """func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, distinct, partition, order, frame):
        self.func = func  # aggregate or ranking function name
        self.arg = arg  # expression or None (COUNT(*) / ranking)
        self.distinct = distinct
        self.partition = partition  # list of expressions
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, start, end); bounds are (kind, n)

    def text(self):
        if self.func in RANKING:
            inner = ""
        else:
            inner = "*" if self.arg is None else expr_text(self.arg)
            if self.distinct:
                inner = "DISTINCT " + inner
        return "%s(%s) OVER (...)" % (self.func, inner)


def expr_text(e):
    if isinstance(e, Literal):
        return format_value(e.value)
    if hasattr(e, "text"):
        return e.text()
    return "expr"


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, operand):
        self.operand = operand


class IsNull:
    def __init__(self, operand, negate):
        self.operand, self.negate = operand, negate


class Like:
    def __init__(self, operand, pattern, negate):
        self.operand, self.pattern, self.negate = operand, pattern, negate


class SubqueryExpr:
    """Scalar subquery: (SELECT ...) used as a value."""

    def __init__(self, stmt):
        self.stmt = stmt


class Exists:
    def __init__(self, stmt):
        self.stmt = stmt


class InExpr:
    """operand [NOT] IN (list) / operand [NOT] IN (subquery)."""

    def __init__(self, operand, values, stmt, negate):
        self.operand, self.values, self.stmt, self.negate = operand, values, stmt, negate


class SelectItem:
    def __init__(self, expr, alias):
        self.expr, self.alias = expr, alias


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name, self.alias, self.subquery = name, alias, subquery


class Cte:
    def __init__(self, name, columns, stmt):
        self.name, self.columns, self.stmt = name, columns, stmt


class Compound:
    """part1 UNION [ALL] part2 ... with optional trailing ORDER BY / LIMIT / OFFSET."""

    def __init__(self, parts, all_flags):
        self.parts = parts
        self.all_flags = all_flags  # one per UNION connector
        self.ctes = []
        self.recursive = False
        self.order_by = []
        self.limit = None
        self.offset = None


class Join:
    def __init__(self, kind, table, condition):
        self.kind, self.table, self.condition = kind, table, condition


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of SelectItem; [] means *
        self.star = False
        self.from_table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # list of (expr, descending)
        self.limit = None
        self.offset = None
        self.ctes = []
        self.recursive = False


# =========================================================================== parser
class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    # -- helpers
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "op" and t.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.next()
        return None

    def accept_op(self, op):
        if self.at_op(op):
            return self.next()
        return None

    def expect_kw(self, kw):
        if not self.at_kw(kw):
            self.error("expected %s" % kw)
        return self.next()

    def expect_op(self, op):
        if not self.at_op(op):
            self.error("expected '%s'" % op)
        return self.next()

    def error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError("SQL syntax error: %s near %s" % (msg, found))

    def ident(self):
        t = self.peek()
        if t.kind != "ident":
            self.error("expected identifier")
        return self.next().value

    def dotted_name(self):
        parts = [self.ident()]
        while self.at_op(".") and self.peek(1).kind == "ident":
            self.next()
            parts.append(self.ident())
        return parts

    # -- grammar
    def parse(self):
        stmt = self.parse_statement()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            self.error("unexpected token")
        return stmt

    def at_subquery_start(self, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def cte_error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise CteError("INVALID_CTE_SYNTAX", "%s near %s" % (msg, found))

    def parse_statement(self):
        """[WITH [RECURSIVE] cte, ...] select [UNION [ALL] select ...]"""
        ctes, recursive = [], False
        if self.accept_kw("WITH"):
            recursive = bool(self.accept_word("RECURSIVE"))
            while True:
                if self.peek().kind != "ident":
                    self.cte_error("expected CTE name")
                name = self.next().value
                cols = None
                if self.accept_op("("):
                    cols = []
                    while True:
                        if self.peek().kind != "ident":
                            self.cte_error("expected column name in CTE column list")
                        cols.append(self.next().value)
                        if self.accept_op(")"):
                            break
                        if not self.accept_op(","):
                            self.cte_error("expected ',' or ')' in CTE column list")
                if not self.accept_kw("AS"):
                    self.cte_error("expected AS after CTE name")
                if not self.at_op("(") or not self.at_subquery_start(1):
                    self.cte_error("expected '(' SELECT ... ')' after AS")
                self.next()
                body = self.parse_statement()
                if not self.accept_op(")"):
                    self.cte_error("expected ')' to close CTE definition")
                if any(c.name.lower() == name.lower() for c in ctes):
                    raise CteError("INVALID_CTE_SYNTAX", "duplicate CTE name: %s" % name)
                ctes.append(Cte(name, cols, body))
                if not self.accept_op(","):
                    break
            if not self.at_kw("SELECT"):
                self.cte_error("expected main SELECT query after WITH clause")
        stmt = self.parse_compound()
        stmt.ctes = ctes
        stmt.recursive = recursive
        return stmt

    def parse_compound(self):
        parts = [self.parse_select()]
        flags = []
        while self.accept_kw("UNION"):
            flags.append(bool(self.accept_word("ALL")))
            if not self.at_kw("SELECT"):
                self.error("expected SELECT after UNION")
            parts.append(self.parse_select())
        if len(parts) == 1:
            return parts[0]
        c = Compound(parts, flags)
        last = parts[-1]
        c.order_by, c.limit, c.offset = last.order_by, last.limit, last.offset
        last.order_by, last.limit, last.offset = [], None, None
        for p in parts[:-1]:
            if p.order_by or p.limit is not None or p.offset is not None:
                raise QueryError("ORDER BY / LIMIT must come after the last UNION member")
        return c

    def parse_select(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        self.parse_select_list(q)
        self.expect_kw("FROM")
        q.from_table = self.parse_table_ref()
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                if kind != "INNER":
                    self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            self.expect_kw("ON")
            cond = self.parse_bool()
            q.joins.append(Join(kind, table, cond))
        if self.accept_kw("WHERE"):
            q.where = self.parse_bool()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_column_ref())
            while self.accept_op(","):
                q.group_by.append(self.parse_column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.parse_bool()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int("OFFSET")
        return q

    def parse_nonneg_int(self, what):
        t = self.peek()
        if t.kind != "number" or not isinstance(t.value, int):
            self.error("%s requires a non-negative integer" % what)
        return self.next().value

    def parse_select_list(self, q):
        if self.accept_op("*"):
            q.star = True
            return
        while True:
            expr = self.parse_operand(allow_agg=True)
            alias = None
            if self.accept_kw("AS"):
                alias = self.parse_alias()
            elif self.peek().kind in ("ident", "string"):
                alias = self.parse_alias()
            q.select.append(SelectItem(expr, alias))
            if not self.accept_op(","):
                break

    def parse_alias(self):
        t = self.peek()
        if t.kind in ("ident", "string"):
            return self.next().value
        self.error("expected alias")

    def parse_table_ref(self):
        if self.at_op("(") and self.at_subquery_start(1):
            self.next()
            stmt = self.parse_statement()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.peek().kind == "ident":
                alias = self.ident()
            return TableRef(alias or "subquery", alias, stmt)
        name = ".".join(self.dotted_name())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.ident()
        return TableRef(name, alias)

    def parse_column_ref(self):
        parts = self.dotted_name()
        if len(parts) == 1:
            return ColumnRef(None, parts[0])
        return ColumnRef(".".join(parts[:-1]), parts[-1])

    def parse_order_item(self):
        t = self.peek()
        if t.kind == "number" and isinstance(t.value, int):
            self.next()
            expr = ("position", t.value)
        else:
            expr = self.parse_operand(allow_agg=True)
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    def at_word(self, *words):
        t = self.peek()
        return t.kind in ("ident", "kw") and isinstance(t.value, str) and t.value.upper() in words

    def accept_word(self, word):
        if self.at_word(word):
            return self.next()
        return None

    def expect_word(self, word, kind="INVALID_WINDOW_SPEC"):
        if not self.at_word(word):
            self.window_spec_error(kind, "expected %s" % word)
        return self.next()

    def window_spec_error(self, kind, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise WindowError(kind, "%s near %s" % (msg, found))

    def parse_function(self):
        func = self.next().value.upper()
        self.next()  # (
        distinct = False
        arg = None
        if func in RANKING:
            if not self.at_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", "%s() takes no arguments" % func)
        else:
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.at_op("*"):
                if func != "COUNT" or distinct:
                    self.error("only COUNT accepts *")
                self.next()
            else:
                arg = self.parse_operand(allow_agg=True)
        self.expect_op(")")
        if arg is not None and contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions cannot be nested inside %s()" % func)
        flt = None
        if func not in RANKING and self.at_word("FILTER") and self.peek(1).kind == "op" \
                and self.peek(1).value == "(":
            self.next()
            self.next()
            self.expect_kw("WHERE")
            flt = self.parse_bool()
            self.expect_op(")")
            if contains_aggregate(flt) or contains_window(flt):
                raise QueryError("aggregate/window functions are not allowed in FILTER")
        if not self.at_word("OVER"):
            if func in RANKING:
                raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
            if arg is not None and contains_aggregate(arg):
                raise QueryError("aggregate functions cannot be nested")
            return Aggregate(func, arg, distinct, flt)
        if flt is not None:
            raise WindowError("INVALID_WINDOW_SPEC", "FILTER is not supported with OVER")
        self.next()  # OVER
        partition, order, frame = self.parse_window_spec()
        return Window(func, arg, distinct, partition, order, frame)

    def parse_window_expr(self, what):
        e = self.parse_operand(allow_agg=True)
        if contains_window(e):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions are not allowed in %s" % what)
        return e

    def parse_window_spec(self):
        if not self.at_op("("):
            self.window_spec_error("INVALID_WINDOW_SPEC", "expected '(' after OVER")
        self.next()
        partition, order, frame = [], [], None
        if self.accept_word("PARTITION"):
            self.expect_word("BY")
            partition.append(self.parse_window_expr("PARTITION BY"))
            while self.accept_op(","):
                partition.append(self.parse_window_expr("PARTITION BY"))
        if self.accept_kw("ORDER"):
            self.expect_word("BY")
            while True:
                e = self.parse_window_expr("window ORDER BY")
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                order.append((e, desc))
                if not self.accept_op(","):
                    break
        if self.at_word("ROWS", "RANGE"):
            frame = self.parse_frame()
        if not self.at_op(")"):
            self.window_spec_error("INVALID_WINDOW_SPEC", "unexpected token in window specification")
        self.next()
        return partition, order, frame

    def parse_frame_bound(self):
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("UP", None)
            if self.accept_word("FOLLOWING"):
                return ("UF", None)
            self.window_spec_error("FRAME_ERROR", "expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_word("CURRENT"):
            self.expect_word("ROW", "FRAME_ERROR")
            return ("CR", None)
        t = self.peek()
        if t.kind == "number" and isinstance(t.value, int):
            self.next()
            if self.accept_word("PRECEDING"):
                return ("P", t.value)
            if self.accept_word("FOLLOWING"):
                return ("F", t.value)
            self.window_spec_error("FRAME_ERROR", "expected PRECEDING or FOLLOWING")
        self.window_spec_error("FRAME_ERROR", "invalid frame bound")

    def parse_frame(self):
        mode = self.next().value.upper()
        if self.accept_word("BETWEEN"):
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                self.window_spec_error("FRAME_ERROR", "expected AND in frame BETWEEN clause")
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CR", None)
        rank = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "frame start cannot come after frame end")
        return (mode, start, end)

    def parse_bool(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self):
        # Parenthesised boolean expression (as opposed to a parenthesised operand).
        if self.at_op("(") and not self.at_subquery_start(1):
            save = self.i
            try:
                self.next()
                inner = self.parse_bool()
                self.expect_op(")")
                if not (self.at_op(*(COMPARE_OPS + ARITH_OPS)) or self.at_kw("LIKE", "IS", "IN")
                        or (self.at_kw("NOT") and self.peek(1).kind == "kw"
                            and self.peek(1).value in ("LIKE", "IN"))):
                    return inner
            except WindowError:
                raise
            except QueryError:
                pass
            self.i = save
        if self.at_word("EXISTS") and self.peek(1).kind == "op" and self.peek(1).value == "(" \
                and self.at_subquery_start(2):
            self.next()
            self.next()
            stmt = self.parse_statement()
            self.expect_op(")")
            return Exists(stmt)
        left = self.parse_operand(allow_agg=True)
        if self.at_op(*COMPARE_OPS):
            op = self.next().value
            right = self.parse_operand(allow_agg=True)
            return BinOp(op, left, right)
        negate = False
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value in ("LIKE", "IN"):
            self.next()
            negate = True
        if self.accept_kw("IN"):
            self.expect_op("(")
            if self.at_subquery_start():
                stmt = self.parse_statement()
                self.expect_op(")")
                return InExpr(left, None, stmt, negate)
            values = [self.parse_operand(allow_agg=True)]
            while self.accept_op(","):
                values.append(self.parse_operand(allow_agg=True))
            self.expect_op(")")
            return InExpr(left, values, None, negate)
        if self.accept_kw("LIKE"):
            pattern = self.parse_operand(allow_agg=True)
            return Like(left, pattern, negate)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        self.error("expected comparison operator")

    def parse_operand(self, allow_agg=True):
        left = self.parse_term()
        while self.at_op("+", "-"):
            op = self.next().value
            left = BinOp(op, left, self.parse_term())
        return left

    def parse_term(self):
        left = self.parse_unary()
        while self.at_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            if self.peek().kind == "number":
                return Literal(-self.next().value)
            return BinOp("-", Literal(0), self.parse_unary())
        if self.at_op("+"):
            self.next()
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.kind == "op" and t.value == "(":
            if self.at_subquery_start(1):
                self.next()
                stmt = self.parse_statement()
                self.expect_op(")")
                return SubqueryExpr(stmt)
            self.next()
            e = self.parse_operand()
            self.expect_op(")")
            return e
        if t.kind == "number":
            return Literal(self.next().value)
        if t.kind == "string":
            return Literal(self.next().value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if t.kind == "ident" and t.value.upper() in (AGGREGATES | RANKING) \
                and self.peek(1).kind == "op" and self.peek(1).value == "(":
            return self.parse_function()
        if t.kind == "ident":
            return self.parse_column_ref()
        self.error("expected column, literal or aggregate")


# =========================================================================== evaluation
def walk(expr):
    """Yield every node in an expression tree."""
    yield expr
    if isinstance(expr, BinOp):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Not):
        yield from walk(expr.operand)
    elif isinstance(expr, IsNull):
        yield from walk(expr.operand)
    elif isinstance(expr, Like):
        yield from walk(expr.operand)
        yield from walk(expr.pattern)
    elif isinstance(expr, InExpr):
        yield from walk(expr.operand)
        for v in expr.values or ():
            yield from walk(v)
    elif isinstance(expr, Window):
        if expr.arg is not None:
            yield from walk(expr.arg)
        for p in expr.partition:
            yield from walk(p)
        for o, _ in expr.order:
            yield from walk(o)


def contains_window(expr):
    return any(isinstance(n, Window) for n in walk(expr))


def contains_aggregate(expr):
    return any(isinstance(n, Aggregate) for n in walk(expr))


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def compare_values(a, b):
    """Return -1/0/1; caller handles None."""
    if is_number(a) and is_number(b):
        return (a > b) - (a < b)
    if is_number(a) and isinstance(b, str):
        try:
            bn = float(b)
            return (a > bn) - (a < bn)
        except ValueError:
            pass
    if isinstance(a, str) and is_number(b):
        try:
            an = float(a)
            return (an > b) - (an < b)
        except ValueError:
            pass
    sa, sb = format_value(a), format_value(b)
    return (sa > sb) - (sa < sb)


_like_cache = {}


def like_match(value, pattern):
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
    return rx.fullmatch(value) is not None


class Scope:
    """Resolves column references against the joined sources."""

    def __init__(self, sources, parent=None):
        # sources: list of (binding_name, table_name, columns)
        self.sources = sources
        self.parent = parent  # enclosing query's scope (for correlated subqueries)
        self.outer_hits = 0  # deepest outer level referenced from this scope
        self.offsets = []
        off = 0
        for _, _, cols in sources:
            self.offsets.append(off)
            off += len(cols)
        self.width = off
        self._cache = {}
        self._loc_cache = {}

    def locate(self, ref):
        """Return (depth, index): depth 0 is this scope, 1 its parent, ..."""
        key = (ref.qualifier, ref.name)
        hit = self._loc_cache.get(key)
        if hit is not None:
            return hit
        try:
            hit = (0, self.resolve(ref))
        except UnknownColumn:
            if self.parent is None:
                raise
            try:
                d, i = self.parent.locate(ref)
            except UnknownColumn:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "unknown column in subquery: %s" % ref.text())
            hit = (d + 1, i)
            self.outer_hits = max(self.outer_hits, d + 1)
        self._loc_cache[key] = hit
        return hit

    def resolve(self, ref):
        key = (ref.qualifier, ref.name)
        if key in self._cache:
            return self._cache[key]
        candidates = []  # (global index, column name)
        for si, (binding, tname, cols) in enumerate(self.sources):
            if ref.qualifier is not None:
                q = ref.qualifier.lower()
                if q != binding.lower() and q != tname.lower():
                    continue
            for ci, c in enumerate(cols):
                candidates.append((self.offsets[si] + ci, c))
        matches = [i for i, c in candidates if c == ref.name]
        if not matches:
            matches = [i for i, c in candidates if c.lower() == ref.name.lower()]
        if not matches:
            raise UnknownColumn("unknown column: %s" % ref.text())
        if len(matches) > 1:
            raise QueryError("ambiguous column: %s" % ref.text())
        self._cache[key] = matches[0]
        return matches[0]


def arith(op, a, b):
    if a is None or b is None:
        return None
    vals = []
    for v in (a, b):
        if isinstance(v, str):
            try:
                v = int(v)
            except ValueError:
                try:
                    v = float(v)
                except ValueError:
                    raise QueryError("arithmetic on non-numeric value %r" % v)
        vals.append(v)
    a, b = vals
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    elif op == "/":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        r = a / b
    else:
        if b == 0:
            return None
        r = a % b
    if isinstance(r, float):
        r = round(r, 10)
    return r


class Evaluator:
    def __init__(self, scope, env=None, outer_rows=()):
        self.scope = scope
        self.env = env
        self.outer_rows = list(outer_rows)  # outer_rows[0] is the parent query's row
        self.sub_cache = {}

    def run_subquery(self, stmt, row):
        key = id(stmt)
        if key in self.sub_cache:
            return self.sub_cache[key]
        headers, rows, correlated = execute_stmt(stmt, self.env, self.scope,
                                                 [row] + self.outer_rows)
        if not correlated:
            self.sub_cache[key] = (headers, rows)
        return headers, rows

    def single_column(self, stmt, row, what):
        headers, rows = self.run_subquery(stmt, row)
        if len(headers) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "%s subquery must return exactly one column, got %d"
                                % (what, len(headers)))
        return [r[0] for r in rows]

    def value(self, expr, row, group=None, aliases=None):
        """Evaluate an operand. `group` is a list of rows when aggregating."""
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, ColumnRef):
            if aliases is not None and expr.qualifier is None and expr.name in aliases:
                return aliases[expr.name]
            d, i = self.scope.locate(expr)
            if d == 0:
                return row[i]
            return self.outer_rows[d - 1][i]
        if isinstance(expr, BinOp) and expr.op in ARITH_OPS:
            return arith(expr.op, self.value(expr.left, row, group, aliases),
                         self.value(expr.right, row, group, aliases))
        if isinstance(expr, SubqueryExpr):
            vals = self.single_column(expr.stmt, row, "scalar")
            if len(vals) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "scalar subquery returned %d rows" % len(vals))
            return vals[0] if vals else None
        if isinstance(expr, Aggregate):
            if group is None:
                raise QueryError("aggregate %s not allowed here" % expr.text())
            return self.aggregate(expr, group)
        if isinstance(expr, Window):
            try:
                return self.win_values[id(expr)]
            except KeyError:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "window function %s not allowed here" % expr.text())
        return self.truth(expr, row, group, aliases)

    win_values = {}

    def aggregate(self, agg, group):
        if agg.filter is not None:
            group = [r for r in group if self.truth(agg.filter, r) is True]
        if agg.arg is None:
            return len(group)
        if isinstance(agg.arg, ColumnRef) and self.scope.locate(agg.arg)[0] == 0:
            idx = self.scope.resolve(agg.arg)
            vals = [r[idx] for r in group if r[idx] is not None]
        else:
            vals = [self.value(agg.arg, r) for r in group]
            vals = [v for v in vals if v is not None]
        return aggregate_values(agg.func, vals, agg.distinct, agg.arg)

    def truth(self, expr, row, group=None, aliases=None):
        """Three-valued logic: True / False / None (unknown)."""
        if isinstance(expr, BinOp):
            if expr.op == "AND":
                a = self.truth(expr.left, row, group, aliases)
                if a is False:
                    return False
                b = self.truth(expr.right, row, group, aliases)
                if b is False:
                    return False
                return None if (a is None or b is None) else True
            if expr.op == "OR":
                a = self.truth(expr.left, row, group, aliases)
                if a is True:
                    return True
                b = self.truth(expr.right, row, group, aliases)
                if b is True:
                    return True
                return None if (a is None or b is None) else False
            a = self.value(expr.left, row, group, aliases)
            b = self.value(expr.right, row, group, aliases)
            if a is None or b is None:
                return None
            c = compare_values(a, b)
            return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                    ">": c > 0, ">=": c >= 0}[expr.op]
        if isinstance(expr, Not):
            v = self.truth(expr.operand, row, group, aliases)
            return None if v is None else not v
        if isinstance(expr, IsNull):
            v = self.value(expr.operand, row, group, aliases)
            return (v is not None) if expr.negate else (v is None)
        if isinstance(expr, Like):
            v = self.value(expr.operand, row, group, aliases)
            p = self.value(expr.pattern, row, group, aliases)
            if v is None or p is None:
                return None
            r = like_match(format_value(v), format_value(p))
            return (not r) if expr.negate else r
        if isinstance(expr, Exists):
            _h, rows = self.run_subquery(expr.stmt, row)
            return bool(rows)
        if isinstance(expr, InExpr):
            v = self.value(expr.operand, row, group, aliases)
            if expr.stmt is not None:
                candidates = self.single_column(expr.stmt, row, "IN")
            else:
                candidates = [self.value(e, row, group, aliases) for e in expr.values]
            if v is None:
                r = None if candidates else False
            else:
                r = False
                for c in candidates:
                    if c is None:
                        r = None
                    elif compare_values(v, c) == 0:
                        r = True
                        break
            if r is None:
                return None
            return (not r) if expr.negate else r
        v = self.value(expr, row, group, aliases)
        if v is None:
            return None
        return bool(v)


def aggregate_values(func, vals, distinct, arg):
    """Aggregate a list of non-NULL values."""
    if distinct:
        seen = []
        for v in vals:
            if v not in seen:
                seen.append(v)
        vals = seen
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        if not all(is_number(v) for v in vals):
            raise QueryError("%s requires a numeric column: %s" % (func, expr_text(arg)))
        total = sum(vals)
        if func == "AVG":
            return round(total / len(vals), 10)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    best = vals[0]
    for v in vals[1:]:
        c = compare_values(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


class RunningAgg:
    """Incremental accumulator for non-DISTINCT aggregates over growing frames."""

    def __init__(self, func, arg):
        self.func, self.arg = func, arg
        self.count = 0
        self.total = 0
        self.best = None

    def add(self, v):
        if v is None:
            return
        self.count += 1
        if self.func in ("SUM", "AVG"):
            if not is_number(v):
                raise QueryError("%s requires a numeric column: %s" % (self.func, expr_text(self.arg)))
            self.total += v
        elif self.func in ("MIN", "MAX"):
            if self.best is None:
                self.best = v
            else:
                c = compare_values(v, self.best)
                if (self.func == "MIN" and c < 0) or (self.func == "MAX" and c > 0):
                    self.best = v

    def result(self):
        if self.func == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if self.func == "SUM":
            return round(self.total, 10) if isinstance(self.total, float) else self.total
        if self.func == "AVG":
            return round(self.total / self.count, 10)
        return self.best


def null_last_key(v, desc):
    """Sort key placing NULLs after all non-NULL values in either direction."""
    if v is None:
        return (1, 0)
    k = sort_key(v)
    return (0, Desc(k) if desc else k)


def compute_windows(windows, contexts, ev):
    """Compute every window function over `contexts` (list of (row, group)).

    Returns {id(window): [value per context]}. Windows are evaluated one after
    another; rows of a partition without ORDER BY are visited in the order left
    by the previously evaluated window (initially the input order).
    """
    n = len(contexts)
    out = {}
    current = list(range(n))
    for w in windows:
        part_keys = [tuple(ev.value(e, r, g) for e in w.partition) for r, g in contexts]
        order_vals = [tuple(ev.value(e, r, g) for e, _ in w.order) for r, g in contexts]
        if w.arg is not None:
            arg_vals = [ev.value(w.arg, r, g) for r, g in contexts]
        else:
            arg_vals = [1] * n  # COUNT(*): every row counts
        partitions = {}
        porder = []
        for i in current:
            k = tuple(join_key(v) if v is not None else None for v in part_keys[i])
            if k not in partitions:
                partitions[k] = []
                porder.append(k)
            partitions[k].append(i)
        result = [None] * n
        new_current = []
        for k in porder:
            idxs = partitions[k]
            if w.order:
                idxs.sort(key=lambda i: [null_last_key(v, d) for v, (_, d) in
                                         zip(order_vals[i], w.order)])
            new_current.extend(idxs)
            window_partition(w, idxs, order_vals, arg_vals, result)
        current = new_current
        out[id(w)] = result
    return out


def window_partition(w, idxs, order_vals, arg_vals, result):
    m = len(idxs)
    # peer groups: [start, end) of rows with equal ORDER BY values
    peer_start = [0] * m
    peer_end = [m] * m
    if w.order:
        s = 0
        for j in range(1, m + 1):
            if j == m or order_vals[idxs[j]] != order_vals[idxs[s]]:
                for t in range(s, j):
                    peer_start[t], peer_end[t] = s, j
                s = j
    if w.func in RANKING:
        dense = 0
        for j in range(m):
            if peer_start[j] == j:
                dense += 1
            if w.func == "ROW_NUMBER":
                result[idxs[j]] = j + 1
            elif w.func == "RANK":
                result[idxs[j]] = peer_start[j] + 1
            else:
                result[idxs[j]] = dense
        return
    frames = window_frames(w, idxs, order_vals, peer_start, peer_end)
    vals = [arg_vals[i] for i in idxs]
    growing = not w.distinct and all(f[0] == 0 for f in frames) and \
        all(frames[j][1] <= frames[j + 1][1] for j in range(m - 1))
    if growing:
        acc = RunningAgg(w.func, w.arg)
        pos = 0
        for j in range(m):
            while pos < frames[j][1]:
                acc.add(vals[pos])
                pos += 1
            result[idxs[j]] = acc.result()
        return
    for j in range(m):
        s, e = frames[j]
        frame_vals = [v for v in vals[s:e] if v is not None] if s < e else []
        result[idxs[j]] = aggregate_values(w.func, frame_vals, w.distinct, w.arg)


def window_frames(w, idxs, order_vals, peer_start, peer_end):
    """Return [start, end) row offsets within the partition for each row."""
    m = len(idxs)
    if w.frame is None:
        if w.order:
            return [(0, peer_end[j]) for j in range(m)]
        return [(0, m)] * m
    mode, start, end = w.frame
    if mode == "ROWS":
        def bound(b, j, is_start):
            kind, n = b
            if kind == "UP":
                return 0
            if kind == "UF":
                return m
            if kind == "CR":
                return j if is_start else j + 1
            off = -n if kind == "P" else n
            return j + off if is_start else j + off + 1
        frames = []
        for j in range(m):
            s = max(0, min(m, bound(start, j, True)))
            e = max(0, min(m, bound(end, j, False)))
            frames.append((s, max(s, e)))
        return frames
    # RANGE
    numeric_offsets = start[0] in ("P", "F") or end[0] in ("P", "F")
    if numeric_offsets:
        if len(w.order) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with offset requires exactly one ORDER BY expression")
        keys = [order_vals[i][0] for i in idxs]
        if not all(k is None or is_number(k) for k in keys):
            raise WindowError("FRAME_ERROR", "RANGE with offset requires a numeric ORDER BY expression")
        desc = w.order[0][1]

    def rbound(b, j, is_start):
        kind, n = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return m
        if kind == "CR":
            return peer_start[j] if is_start else peer_end[j]
        v = keys[j]
        if v is None:
            return peer_start[j] if is_start else peer_end[j]
        off = -n if kind == "P" else n
        if desc:
            off = -off
        target = v + off
        if is_start:
            # first row whose key is >= target (asc) / <= target (desc)
            for t in range(m):
                kt = keys[t]
                if kt is None or (kt >= target if not desc else kt <= target):
                    return t if kt is not None else m
            return m
        # one past the last row whose key is <= target (asc) / >= target (desc)
        last = 0
        for t in range(m):
            kt = keys[t]
            if kt is not None and (kt <= target if not desc else kt >= target):
                last = t + 1
        return last

    frames = []
    for j in range(m):
        s = rbound(start, j, True)
        e = rbound(end, j, False)
        frames.append((s, max(s, e)))
    return frames


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_number(v):
        return (1, v)
    return (2, v)


class Desc:
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __eq__(self, other):
        return self.k == other.k


# =========================================================================== execution
class MemTable:
    """An in-memory result set (CTE, derived table, recursive working table)."""

    def __init__(self, name, columns, rows):
        self.name, self.columns, self.rows = name, list(columns), rows

    def load(self):
        pass


class CteEntry:
    def __init__(self, cte, recursive):
        self.cte = cte
        self.recursive = recursive
        self.env = None  # environment the body is evaluated in
        self.state = None  # None / "busy" / MemTable

    def materialize(self):
        if isinstance(self.state, MemTable):
            return self.state
        if self.state == "busy":
            raise CteError("CYCLIC_REFERENCE",
                           "CTE '%s' references itself cyclically" % self.cte.name)
        self.state = "busy"
        try:
            if self.recursive and references_table(self.cte.stmt, self.cte.name):
                headers, rows = run_recursive_cte(self.cte, self.env)
            else:
                headers, rows, _ = execute_stmt(self.cte.stmt, self.env)
                headers = rename_cte_columns(self.cte, headers)
        except BaseException:
            self.state = None
            raise
        self.state = MemTable(self.cte.name, headers, rows)
        return self.state


class Env:
    """Lexical table namespace: CTEs layered over the data directory tables."""

    def __init__(self, entries, parent=None, has_ctes=False):
        self.entries = entries  # lower name -> Table / MemTable / CteEntry
        self.parent = parent
        self.has_ctes = has_ctes or (parent is not None and parent.has_ctes)

    def lookup(self, name):
        key = name.lower()
        e = self
        while e is not None:
            x = e.entries.get(key)
            if x is not None:
                if isinstance(x, CteEntry):
                    return x.materialize()
                x.load()
                return x
            e = e.parent
        if self.has_ctes:
            raise CteError("CTE_NOT_FOUND", "unknown table or CTE: %s" % name)
        raise QueryError("unknown table: %s" % name)


def rename_cte_columns(cte, headers):
    if cte.columns is None:
        return headers
    if len(cte.columns) != len(headers):
        raise CteError("INVALID_CTE_SYNTAX",
                       "CTE '%s' has %d column names but its query returns %d columns"
                       % (cte.name, len(cte.columns), len(headers)))
    return list(cte.columns)


def references_table(stmt, name):
    """Does the statement read from table `name` (directly or in derived tables)?"""
    key = name.lower()
    parts = stmt.parts if isinstance(stmt, Compound) else [stmt]
    for cte in stmt.ctes:
        if cte.name.lower() == key:
            return False  # shadowed
        if references_table(cte.stmt, name):
            return True
    for q in parts:
        for ref in [q.from_table] + [j.table for j in q.joins]:
            if ref.subquery is not None:
                if references_table(ref.subquery, name):
                    return True
            elif ref.name.lower() == key:
                return True
        exprs = [it.expr for it in q.select] + [q.where, q.having] + \
            [j.condition for j in q.joins]
        for e in exprs:
            if e is None:
                continue
            for node in walk(e):
                st = getattr(node, "stmt", None)
                if st is not None and references_table(st, name):
                    return True
    return False


def make_cte_env(ctes, recursive, parent):
    entries = {c.name.lower(): CteEntry(c, recursive) for c in ctes}
    env = Env(entries, parent, has_ctes=True)
    for key, entry in entries.items():
        if recursive:
            entry.env = env
        else:
            # A non-recursive CTE does not see itself (a same-named table stays visible).
            others = {k: v for k, v in entries.items() if k != key}
            entry.env = Env(others, parent, has_ctes=True)
    return env


def run_recursive_cte(cte, env):
    stmt = cte.stmt
    if not isinstance(stmt, Compound):
        raise CteError("INVALID_CTE_SYNTAX",
                       "recursive CTE '%s' must be of the form anchor UNION [ALL] recursive"
                       % cte.name)
    anchors = [p for p in stmt.parts if not references_table(p, cte.name)]
    recs = [p for p in stmt.parts if references_table(p, cte.name)]
    if not anchors:
        raise CteError("INVALID_CTE_SYNTAX",
                       "recursive CTE '%s' has no non-recursive anchor member" % cte.name)
    distinct = not all(stmt.all_flags)
    headers = None
    rows = []
    for p in anchors:
        h, r, _ = execute(p, env)
        if headers is None:
            headers = h
        elif len(h) != len(headers):
            raise CteError("INVALID_CTE_SYNTAX", "UNION members have different column counts")
        rows.extend(r)
    headers = rename_cte_columns(cte, headers)
    seen = set()
    if distinct:
        uniq = []
        for r in rows:
            k = tuple(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        rows = uniq
    result = list(rows)
    working = rows
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH or len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           "recursive CTE '%s' exceeded the maximum recursion depth of %d"
                           % (cte.name, MAX_RECURSION_DEPTH))
        it_env = Env({cte.name.lower(): MemTable(cte.name, headers, working)}, env)
        new = []
        for p in recs:
            h, r, _ = execute(p, it_env)
            if len(h) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "recursive member of '%s' returns %d columns, expected %d"
                               % (cte.name, len(h), len(headers)))
            new.extend(r)
        if distinct:
            uniq = []
            for r in new:
                k = tuple(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            new = uniq
        result.extend(new)
        working = new
    return headers, result


def execute_stmt(stmt, env, outer_scope=None, outer_rows=()):
    """Run a statement; returns (headers, rows, correlated)."""
    if stmt.ctes:
        env = make_cte_env(stmt.ctes, stmt.recursive, env)
    if isinstance(stmt, Query):
        return execute(stmt, env, outer_scope, outer_rows)
    headers = None
    rows = []
    correlated = False
    seen = set()
    for idx, part in enumerate(stmt.parts):
        h, r, corr = execute(part, env, outer_scope, outer_rows)
        correlated = correlated or corr
        if headers is None:
            headers = h
        elif len(h) != len(headers):
            raise QueryError("UNION members have different column counts (%d vs %d)"
                             % (len(headers), len(h)))
        rows.extend(tuple(x) for x in r)
        if idx > 0 and not stmt.all_flags[idx - 1]:
            uniq = []
            seen = set()
            for x in rows:
                if x not in seen:
                    seen.add(x)
                    uniq.append(x)
            rows = uniq
    if stmt.order_by:
        keys = []
        for expr, desc in stmt.order_by:
            if isinstance(expr, tuple):
                pos = expr[1] - 1
                if pos < 0 or pos >= len(headers):
                    raise QueryError("ORDER BY position %d out of range" % expr[1])
            elif isinstance(expr, ColumnRef) and expr.qualifier is None and expr.name in headers:
                pos = headers.index(expr.name)
            else:
                raise QueryError("ORDER BY of a UNION must reference an output column")
            keys.append((pos, desc))

        def key_for(r):
            return [Desc(sort_key(r[p])) if d else sort_key(r[p]) for p, d in keys]
        rows.sort(key=key_for)
    start = stmt.offset or 0
    rows = rows[start:]
    if stmt.limit is not None:
        rows = rows[: stmt.limit]
    return headers, rows, correlated


def execute(query, env, outer_scope=None, outer_rows=()):
    if isinstance(env, dict):
        env = Env(env)
    derived_correlated = [False]

    # ---- resolve tables
    def get_table(ref):
        if ref.subquery is not None:
            h, r, corr = execute_stmt(ref.subquery, env, outer_scope, outer_rows)
            if corr:
                derived_correlated[0] = True
            return MemTable(ref.alias or "subquery", h, r)
        return env.lookup(ref.name)

    refs = [query.from_table] + [j.table for j in query.joins]
    loaded = [get_table(r) for r in refs]
    sources = []
    seen_bindings = set()
    for ref, t in zip(refs, loaded):
        binding = ref.alias or ref.name
        if binding.lower() in seen_bindings:
            raise QueryError("duplicate table name or alias: %s" % binding)
        seen_bindings.add(binding.lower())
        sources.append((binding, t.name, t.columns))
    scope = Scope(sources, outer_scope)
    ev = Evaluator(scope, env, outer_rows)

    # ---- validate placement of aggregates
    for j in query.joins:
        if contains_aggregate(j.condition):
            raise QueryError("aggregates are not allowed in JOIN ... ON")
    if query.where is not None and contains_aggregate(query.where):
        raise QueryError("aggregates are not allowed in WHERE")
    for clause, exprs in (("JOIN ... ON", [j.condition for j in query.joins]),
                          ("WHERE", [query.where]), ("GROUP BY", query.group_by),
                          ("HAVING", [query.having])):
        for e in exprs:
            if e is not None and contains_window(e):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "window functions are not allowed in %s" % clause)

    # ---- FROM / JOIN
    rows = list(loaded[0].rows)
    width = len(loaded[0].columns)
    for j, t in zip(query.joins, loaded[1:]):
        right_width = len(t.columns)
        joined = []
        right_matched = [False] * len(t.rows)
        pad_right = (None,) * right_width
        pad_after = (None,) * (scope.width - width - right_width)
        equi = equi_join_keys(j.condition, scope, width, right_width)
        index = None
        if equi is not None:
            li, ri_col = equi
            index = {}
            for ri, rrow in enumerate(t.rows):
                k = rrow[ri_col - width]
                if k is not None:
                    index.setdefault(join_key(k), []).append(ri)
        for lrow in rows:
            matched = False
            if index is not None:
                k = lrow[li]
                candidates = index.get(join_key(k), ()) if k is not None else ()
            else:
                candidates = range(len(t.rows))
            for ri in candidates:
                rrow = t.rows[ri]
                combined = lrow + rrow
                if ev.truth(j.condition, combined + pad_after) is True:
                    joined.append(combined)
                    matched = True
                    right_matched[ri] = True
            if not matched and j.kind in ("LEFT", "FULL"):
                joined.append(lrow + pad_right)
        if j.kind in ("RIGHT", "FULL"):
            pad_left = (None,) * width
            for ri, rrow in enumerate(t.rows):
                if not right_matched[ri]:
                    joined.append(pad_left + rrow)
        rows = joined
        width += right_width

    # ---- WHERE
    if query.where is not None:
        rows = [r for r in rows if ev.truth(query.where, r) is True]

    # ---- SELECT list expansion
    if query.star:
        items = []
        for binding, _, cols in sources:
            for c in cols:
                items.append(SelectItem(ColumnRef(binding, c), None))
    else:
        items = query.select
    headers = []
    for it in items:
        if it.alias is not None:
            headers.append(it.alias)
        elif isinstance(it.expr, ColumnRef):
            headers.append(it.expr.name)
        elif isinstance(it.expr, (Aggregate, Window)):
            headers.append(it.expr.text())
        elif isinstance(it.expr, Literal):
            headers.append(format_value(it.expr.value))
        else:
            headers.append("expr")
    for it in items:
        scope_check(it.expr, scope)

    aggregated = bool(query.group_by) or query.having is not None or \
        any(contains_aggregate(it.expr) for it in items)

    alias_names = {it.alias for it in items if it.alias is not None}
    n_visible = len(items)

    # ---- resolve ORDER BY items
    order_exprs = []
    for expr, desc in query.order_by:
        if isinstance(expr, tuple):
            pos = expr[1]
            if pos < 1 or pos > len(items):
                raise QueryError("ORDER BY position %d out of range" % pos)
            order_exprs.append((("position", pos - 1), desc))
        elif isinstance(expr, ColumnRef) and expr.qualifier is None and expr.name in alias_names:
            idx = [i for i, it in enumerate(items) if it.alias == expr.name][0]
            order_exprs.append((("position", idx), desc))
        elif contains_window(expr):
            # Window expression used directly in ORDER BY: compute it as a hidden column.
            scope_check(expr, scope)
            items = items + [SelectItem(expr, None)]
            order_exprs.append((("position", len(items) - 1), desc))
        else:
            order_exprs.append((expr, desc))

    results = []  # list of (output_values, context_row, context_group)
    if aggregated:
        group_idx = [scope.resolve(c) for c in query.group_by]
        group_set = set(group_idx)

        def check_grouped(expr, where):
            for node in walk(expr):
                if isinstance(node, ColumnRef):
                    if node.qualifier is None and node.name in alias_names and where == "HAVING":
                        continue
                    depth, idx = scope.locate(node)
                    if depth == 0 and idx not in group_set:
                        raise QueryError(
                            "column %s must appear in GROUP BY or be used in an aggregate (%s)"
                            % (node.text(), where))

        for it in items:
            check_grouped(it.expr, "SELECT")
        if query.having is not None:
            check_grouped(query.having, "HAVING")
        for expr, _ in order_exprs:
            if not isinstance(expr, tuple):
                check_grouped(expr, "ORDER BY")

        groups = {}
        order = []
        for r in rows:
            k = tuple(r[i] for i in group_idx)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(r)
        if not group_idx:
            group_list = [rows]  # single group, even when empty
        else:
            group_list = [groups[k] for k in order]
        contexts = []
        for g in group_list:
            rep = g[0] if g else (None,) * scope.width
            if query.having is not None:
                aliases = {it.alias: ev.value(it.expr, rep, g) for it in items
                           if it.alias is not None and not contains_window(it.expr)}
                if ev.truth(query.having, rep, g, aliases) is not True:
                    continue
            contexts.append((rep, g))
    else:
        contexts = [(r, None) for r in rows]

    windows = []
    for it in items:
        for node in walk(it.expr):
            if isinstance(node, Window):
                windows.append(node)
    win_results = compute_windows(windows, contexts, ev) if windows else {}
    for ci, (rep, g) in enumerate(contexts):
        ev.win_values = {wid: vals[ci] for wid, vals in win_results.items()}
        results.append(([ev.value(it.expr, rep, g) for it in items], rep, g))
    ev.win_values = {}

    # ---- DISTINCT
    if query.distinct:
        seen = set()
        uniq = []
        for res in results:
            key = tuple(res[0])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(res)
        results = uniq

    # ---- ORDER BY (stable multi-key sort)
    if order_exprs:
        def key_for(res):
            vals, rep, g = res
            ks = []
            for expr, desc in order_exprs:
                if isinstance(expr, tuple):
                    v = vals[expr[1]]
                else:
                    v = ev.value(expr, rep, g)
                k = sort_key(v)
                ks.append(Desc(k) if desc else k)
            return ks
        results.sort(key=key_for)

    # ---- OFFSET / LIMIT
    start = query.offset or 0
    results = results[start:]
    if query.limit is not None:
        results = results[: query.limit]

    correlated = scope.outer_hits > 0 or derived_correlated[0]
    return headers, [tuple(r[0][:n_visible]) for r in results], correlated


def join_key(v):
    """Hash key consistent with compare_values equality for index lookups."""
    if is_number(v):
        return ("n", float(v))
    try:
        return ("n", float(v))
    except (TypeError, ValueError):
        return ("s", str(v))


def equi_join_keys(cond, scope, left_width, right_width):
    """If cond is `left_col = right_col`, return (left_idx, right_idx) for a hash join."""
    if not (isinstance(cond, BinOp) and cond.op == "="
            and isinstance(cond.left, ColumnRef) and isinstance(cond.right, ColumnRef)):
        return None
    (da, a), (db, b) = scope.locate(cond.left), scope.locate(cond.right)
    if da or db:
        return None
    end = left_width + right_width
    if a < left_width <= b < end:
        return a, b
    if b < left_width <= a < end:
        return b, a
    return None


def scope_check(expr, scope):
    for node in walk(expr):
        if isinstance(node, ColumnRef):
            scope.locate(node)
        elif isinstance(node, Aggregate):
            if node.arg is not None:
                scope_check(node.arg, scope)
            if node.filter is not None:
                scope_check(node.filter, scope)


# =========================================================================== output
def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return "%.1f" % v
        s = "%.10f" % v
        s = s.rstrip("0").rstrip(".")
        return s
    return str(v)


def to_markdown(headers, rows):
    str_rows = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in headers]
    for r in str_rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(headers, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in str_rows:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# =========================================================================== CLI
def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of CSV files.")
    ap.add_argument("--data", required=True, help="directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="merge all files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        sharded = [parse_sharded_spec(spec) for spec in args.sharded]
        sql = read_sql(args.sql)
        query = Parser(sql).parse()
        tables = discover_tables(args.data)
        for name, pattern in sharded:
            tables[name.lower()] = sharded_table(name, pattern)
        headers, rows, _ = execute_stmt(query, Env(tables))
        print(to_markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return e.exit_code
    except OSError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
