#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2 compressed).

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
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    """Any user-facing error (bad SQL, missing table, invalid data...)."""


# =============================================================== tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<punct>[(),.*;])
    """,
    re.VERBOSE,
)


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # 'kw', 'ident', 'num', 'str', 'op', 'punct', 'eof'
        self.value = value
        self.pos = pos


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise QueryError("Unexpected character %r at position %d" % (text[pos], pos))
        kind = m.lastgroup
        raw = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "num":
            tokens.append(Token("num", int(raw) if "." not in raw else Decimal(raw), m.start()))
        elif kind == "str":
            tokens.append(Token("str", raw[1:-1].replace("''", "'"), m.start()))
        elif kind == "qident":
            q = raw[0]
            tokens.append(Token("ident", raw[1:-1].replace(q + q, q), m.start()))
        elif kind == "ident":
            up = raw.upper()
            tokens.append(Token("kw", up, m.start()) if up in KEYWORDS
                          else Token("ident", raw, m.start()))
        elif kind == "op":
            tokens.append(Token("op", "!=" if raw == "<>" else raw, m.start()))
        else:
            tokens.append(Token("punct", raw, m.start()))
    tokens.append(Token("eof", None, len(text)))
    return tokens


# =============================================================== AST

class Column:
    def __init__(self, parts):
        self.parts = parts
        self.index = None

    def text(self):
        return ".".join(self.parts)


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value.replace("'", "''")
        return str(self.value)


class Aggregate:
    def __init__(self, func, arg, distinct=False):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None means '*'
        self.distinct = distinct

    def text(self):
        inner = "*" if self.arg is None else self.arg.text()
        if self.distinct:
            inner = "DISTINCT " + inner
        return "%s(%s)" % (self.func, inner)


class BinOp:
    def __init__(self, op, left, right):
        self.op = op  # AND, OR, =, !=, <, <=, >, >=, LIKE
        self.left = left
        self.right = right

    def text(self):
        return "%s %s %s" % (self.left.text(), self.op, self.right.text())


class Not:
    def __init__(self, operand):
        self.operand = operand

    def text(self):
        return "NOT %s" % self.operand.text()


class IsNull:
    def __init__(self, operand, negated):
        self.operand = operand
        self.negated = negated

    def text(self):
        return "%s IS %sNULL" % (self.operand.text(), "NOT " if self.negated else "")


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, parts, alias):
        self.parts = parts
        self.alias = alias


class Join:
    def __init__(self, kind, table, condition):
        self.kind = kind  # INNER/LEFT/RIGHT/FULL
        self.table = table
        self.condition = condition


class OrderItem:
    def __init__(self, expr, desc):
        self.expr = expr
        self.desc = desc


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


# =============================================================== parser

class Parser:
    def __init__(self, text):
        self.tokens = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.tokens[min(self.i + offset, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.i]
        if tok.kind != "eof":
            self.i += 1
        return tok

    def at_kw(self, *words):
        t = self.peek()
        return t.kind == "kw" and t.value in words

    def at_punct(self, value, offset=0):
        t = self.peek(offset)
        return t.kind == "punct" and t.value == value

    def accept_kw(self, word):
        return self.advance() if self.at_kw(word) else None

    def accept_punct(self, value):
        return self.advance() if self.at_punct(value) else None

    def expect_kw(self, word):
        tok = self.accept_kw(word)
        if tok is None:
            self.error("Expected %s" % word)
        return tok

    def expect_punct(self, value):
        tok = self.accept_punct(value)
        if tok is None:
            self.error("Expected '%s'" % value)
        return tok

    def expect_ident(self):
        if self.peek().kind != "ident":
            self.error("Expected identifier")
        return self.advance().value

    def error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError("%s near %s (position %d)" % (msg, found, t.pos))

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        q.distinct = bool(self.accept_kw("DISTINCT"))
        q.select = [self.parse_select_item()]
        while self.accept_punct(","):
            q.select.append(self.parse_select_item())
        self.expect_kw("FROM")
        q.table = self.parse_table_ref()
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            q.joins.append(self.parse_join())
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_column_ref())
            while self.accept_punct(","):
                q.group_by.append(self.parse_column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_punct(","):
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int("OFFSET")
        self.accept_punct(";")
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return q

    def parse_nonneg_int(self, what):
        t = self.peek()
        if t.kind != "num" or not isinstance(t.value, int):
            self.error("%s requires a non-negative integer" % what)
        return self.advance().value

    def parse_select_item(self):
        if self.accept_punct("*"):
            return SelectItem(Star(), None)
        # qualified star: a.b.*
        j = 0
        parts = []
        while self.peek(j).kind == "ident" and self.at_punct(".", j + 1):
            parts.append(self.peek(j).value)
            j += 2
            if self.at_punct("*", j):
                self.i += j + 1
                return SelectItem(Star(parts), None)
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            alias = self.parse_alias()
        elif self.peek().kind in ("ident", "str"):
            alias = self.parse_alias()
        return SelectItem(expr, alias)

    def parse_alias(self):
        if self.peek().kind in ("ident", "str"):
            return self.advance().value
        self.error("Expected alias")

    def parse_table_ref(self):
        parts = [self.expect_ident()]
        while self.accept_punct("."):
            parts.append(self.expect_ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.advance().value
        return TableRef(parts, alias)

    def parse_join(self):
        kind = "INNER"
        if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
            kind = self.advance().value
            if kind != "INNER":
                self.accept_kw("OUTER")
        self.expect_kw("JOIN")
        table = self.parse_table_ref()
        self.expect_kw("ON")
        return Join(kind, table, self.parse_expr())

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_column_ref(self):
        parts = [self.expect_ident()]
        while self.accept_punct("."):
            parts.append(self.expect_ident())
        return Column(parts)

    # precedence: OR < AND < NOT < comparison < primary
    def parse_expr(self):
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
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_primary()
        t = self.peek()
        if t.kind == "op":
            self.advance()
            return BinOp(t.value, left, self.parse_primary())
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.advance()
            self.advance()
            return Not(BinOp("LIKE", left, self.parse_primary()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.parse_primary())
        if self.accept_kw("IS"):
            negated = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, negated)
        return left

    def parse_primary(self):
        t = self.peek()
        if t.kind == "punct" and t.value == "(":
            self.advance()
            e = self.parse_expr()
            self.expect_punct(")")
            return e
        if t.kind in ("num", "str"):
            self.advance()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "ident":
            if t.value.upper() in AGGREGATES and self.at_punct("(", 1):
                return self.parse_aggregate()
            return self.parse_column_ref()
        self.error("Expected expression")

    def parse_aggregate(self):
        func = self.advance().value.upper()
        self.expect_punct("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.accept_punct("*"):
            if func != "COUNT" or distinct:
                self.error("Only COUNT(*) may use '*'")
            arg = None
        else:
            arg = self.parse_column_ref()
        self.expect_punct(")")
        return Aggregate(func, arg, distinct)


# =============================================================== values

INT_RE = re.compile(r"[+-]?\d+")
DEC_RE = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")


def number_or_none(s):
    """Parse a string as int/Decimal; return None if not numeric."""
    try:
        if INT_RE.fullmatch(s):
            return int(s)
        if DEC_RE.fullmatch(s):
            return Decimal(s)
    except (ValueError, InvalidOperation):
        pass
    return None


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        return number_or_none(v.strip())
    return None


def coerce_pair(a, b):
    """Make two non-null values comparable (numeric if both can be numbers)."""
    if is_num(a) and is_num(b):
        return a, b
    if is_num(a) or is_num(b):
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            return na, nb
        return format_value(a), format_value(b)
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
    raise QueryError("Unknown operator %s" % op)


_like_cache = {}


def like(value, pattern):
    if value is None or pattern is None:
        return None
    value, pattern = format_value(value), format_value(pattern)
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


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s
    return str(v)


def sort_key(v):
    """Total ordering across numbers, strings and NULLs (NULLs sort last)."""
    if v is None:
        return (2, 0)
    if is_num(v):
        return (0, v)
    return (1, v)


class Desc:
    """Wrapper inverting comparison for descending sort keys."""
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __eq__(self, other):
        return self.k == other.k


def hash_key(v):
    """Key for equality-based grouping/joining (numbers by value)."""
    if v is None:
        return None
    n = to_number(v)
    if n is not None:
        return ("n", Decimal(n).normalize())
    return ("s", v)


def truthy(v):
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    raise QueryError("Expected boolean expression, got %r" % v)


# =============================================================== data loading

class Table:
    def __init__(self, name, path, columns, rows):
        self.name = name
        self.path = path
        self.columns = columns
        self.rows = rows


FORMATS = (".parquet", ".jsonl", ".json", ".csv", ".tsv")
COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(fn):
    """Return (stem, format, compression) for a supported data file, else None."""
    low = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c[1:]
            fn, low = fn[: -len(c)], low[: -len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(low) > len(f):
            return fn[: -len(f)], f[1:], comp
    return None


def table_name_for(root, dirpath, stem):
    rel = os.path.relpath(dirpath, root)
    parts = [] if rel == "." else rel.split(os.sep)
    parts.append(stem)
    return ".".join(p.replace(".", "_") for p in parts)


def discover_tables(root):
    """Map lowercased table name -> {exact name: [(path, fmt, comp), ...]}."""
    if not os.path.isdir(root):
        raise QueryError("Data directory not found: %s" % root)
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = table_name_for(root, dirpath, stem)
            found.setdefault(name.lower(), {}).setdefault(name, []).append(
                (os.path.join(dirpath, fn), fmt, comp))
    return found


def read_bytes(path, comp):
    try:
        if comp == "gz":
            with gzip.open(path, "rb") as fh:
                return fh.read()
        if comp == "bz2":
            with bz2.open(path, "rb") as fh:
                return fh.read()
    except (OSError, EOFError, ValueError) as e:
        raise QueryError("Cannot decompress %s: %s" % (path, e))
    with open(path, "rb") as fh:
        return fh.read()


def decode_text(data, path):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError("File is not valid UTF-8: %s" % path)


def native_value(v):
    """Convert a JSON/Parquet value to the engine's value types."""
    if v is None or isinstance(v, (bool, int, str, Decimal)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return Decimal(repr(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def read_delimited(text, path, delimiter):
    """Return (header, raw string rows); typing happens after combining files."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError("Invalid file (no header): %s" % path)
    except csv.Error as e:
        raise QueryError("Invalid file %s: %s" % (path, e))
    header = [h.strip() for h in header]
    if not header or any(h == "" for h in header):
        raise QueryError("Invalid file (missing header): %s" % path)
    rows = []
    try:
        for lineno, rec in enumerate(reader, start=2):
            if not rec:
                continue
            if len(rec) != len(header):
                raise QueryError("Row %d of %s has %d fields, expected %d"
                                 % (lineno, path, len(rec), len(header)))
            rows.append(rec)
    except csv.Error as e:
        raise QueryError("Invalid file %s: %s" % (path, e))
    return header, rows


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON record in %s: expected an object" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [tuple(native_value(rec.get(k)) for k in header) for rec in records]
    return header, rows


def read_json(text, path):
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise QueryError("Invalid JSON file %s: %s" % (path, e))
    if isinstance(doc, list):
        return records_to_table(doc, path)
    if not isinstance(doc, dict):
        raise QueryError("Invalid JSON file %s: expected an object or array" % path)
    header = list(doc.keys())
    if all(isinstance(v, list) for v in doc.values()):
        lengths = {len(v) for v in doc.values()}
        if len(lengths) > 1:
            raise QueryError("Invalid JSON file %s: columns have different lengths" % path)
        n = lengths.pop() if lengths else 0
        rows = [tuple(native_value(doc[k][i]) for k in header) for i in range(n)]
        return header, rows
    # a single record object
    return records_to_table([doc], path)


def read_jsonl(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError("Invalid JSON on line %d of %s: %s" % (lineno, path, e))
    return records_to_table(records, path)


def read_parquet(data, path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("pyarrow is required to read Parquet files: %s" % path)
    try:
        # Single-threaded: avoids thread-pool start-up cost/hangs in restricted envs.
        tbl = pq.read_table(io.BytesIO(data), use_threads=False)
    except Exception as e:  # pyarrow raises a variety of error types
        raise QueryError("Invalid Parquet file %s: %s" % (path, e))
    header = list(tbl.column_names)
    cols = [tbl.column(i).to_pylist() for i in range(len(header))]
    rows = [tuple(native_value(c[r]) for c in cols) for r in range(tbl.num_rows)]
    return header, rows


def read_file(path, fmt, comp, skip_empty=False):
    """Return (header, rows, is_text). Text rows hold raw strings to be typed later.

    With skip_empty, a file with no content returns None instead of failing."""
    data = read_bytes(path, comp)
    if skip_empty and not data.strip():
        return None
    if fmt == "parquet":
        h, r = read_parquet(data, path)
        return h, r, False
    text = decode_text(data, path)
    if fmt in ("csv", "tsv"):
        h, r = read_delimited(text, path, "," if fmt == "csv" else "\t")
        return h, r, True
    h, r = (read_json if fmt == "json" else read_jsonl)(text, path)
    return h, r, False


def type_text_rows(raw_rows, ncols):
    """Per-column typing: numeric when every non-empty cell is numeric."""
    numeric = [True] * ncols
    for rec in raw_rows:
        for c in range(ncols):
            if numeric[c] and rec[c] != "" and number_or_none(rec[c]) is None:
                numeric[c] = False
    return [tuple(None if v == "" else (number_or_none(v) if numeric[c] else v)
                  for c, v in enumerate(rec))
            for rec in raw_rows]


def load_table(name, files, skip_empty=False):
    """Load and combine all files of a table; they must share the exact same columns."""
    header = None
    first_path = None
    parts = []
    for path, fmt, comp in files:
        result = read_file(path, fmt, comp, skip_empty)
        if result is None:
            continue
        h, rows, is_text = result
        if len(set(h)) != len(h):
            raise QueryError("Duplicate column names in %s" % path)
        if header is None:
            header, first_path = h, path
        elif h != header:
            if set(h) != set(header):
                raise QueryError(
                    "Files for table %s have different columns: %s has (%s) but %s has (%s)"
                    % (name, first_path, ", ".join(header), path, ", ".join(h)))
            order = [h.index(c) for c in header]
            rows = [tuple(r[i] for i in order) for r in rows]
        parts.append((rows, is_text))
    if header is None:
        # No (non-empty) files: an empty table with no schema.
        return Table(name, None, [], [])
    # Text cells are typed together so a column gets one consistent type.
    typed = iter(type_text_rows([r for rows, t in parts if t for r in rows], len(header)))
    combined = []
    for rows, is_text in parts:
        if is_text:
            combined.extend(next(typed) for _ in rows)
        else:
            combined.extend(rows)
    return Table(name, first_path, header, combined)


def parse_sharded(spec):
    """Parse '<table>=<glob>' into (table name, glob pattern)."""
    name, sep, pattern = spec.partition("=")
    name, pattern = name.strip(), pattern.strip()
    if not sep or not name or not pattern:
        raise QueryError("Invalid --sharded value %r: expected <table>=<glob>" % spec)
    return name, pattern


def sharded_files(name, pattern):
    """Files matching the glob, in lexicographic path order, as (path, fmt, comp)."""
    paths = sorted(p for p in glob.glob(os.path.expanduser(pattern), recursive=True)
                   if os.path.isfile(p))
    files = []
    for path in paths:
        info = split_data_filename(os.path.basename(path))
        if info is None:
            raise QueryError("Unsupported file format for sharded table %s: %s" % (name, path))
        files.append((path, info[1], info[2]))
    return files


# =============================================================== execution

class Scope:
    """Columns of the (joined) row: list of (qualifier set, column name)."""

    def __init__(self):
        self.cols = []

    def add_table(self, table, alias):
        if alias:
            quals = {alias.lower()}
        else:
            quals = {table.name.lower(), table.name.split(".")[-1].lower()}
        for c in table.columns:
            self.cols.append((quals, c))

    def width(self):
        return len(self.cols)

    def try_resolve(self, parts):
        name = parts[-1].lower()
        qual = ".".join(parts[:-1]).lower() if len(parts) > 1 else None
        return [i for i, (quals, c) in enumerate(self.cols)
                if c.lower() == name and (qual is None or qual in quals)]

    def resolve(self, parts):
        matches = self.try_resolve(parts)
        if not matches:
            raise QueryError("Unknown column: %s" % ".".join(parts))
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
        return matches[0]

    def star_indices(self, qualifier):
        if qualifier is None:
            return list(range(len(self.cols)))
        q = ".".join(qualifier).lower()
        idx = [i for i, (quals, _) in enumerate(self.cols) if q in quals]
        if not idx:
            raise QueryError("Unknown table in %s.*" % ".".join(qualifier))
        return idx


def contains_aggregate(expr):
    if isinstance(expr, Aggregate):
        return True
    if isinstance(expr, BinOp):
        return contains_aggregate(expr.left) or contains_aggregate(expr.right)
    if isinstance(expr, (Not, IsNull)):
        return contains_aggregate(expr.operand)
    return False


def iter_columns(expr, inside_agg=False):
    """Yield (Column, inside_aggregate) for each column ref in an expression."""
    if isinstance(expr, Column):
        yield expr, inside_agg
    elif isinstance(expr, Aggregate):
        if expr.arg is not None:
            yield from iter_columns(expr.arg, True)
    elif isinstance(expr, BinOp):
        yield from iter_columns(expr.left, inside_agg)
        yield from iter_columns(expr.right, inside_agg)
    elif isinstance(expr, (Not, IsNull)):
        yield from iter_columns(expr.operand, inside_agg)


class Executor:
    def __init__(self, data_dir, sharded=()):
        self.catalog = discover_tables(data_dir)
        self.loaded = {}
        self.sharded = set()
        for spec in sharded:
            name, pattern = parse_sharded(spec)
            # A sharded table replaces any same-named table from --data.
            self.catalog[name.lower()] = {name: sharded_files(name, pattern)}
            self.sharded.add(name)

    def get_table(self, parts):
        name = ".".join(parts)
        entries = self.catalog.get(name.lower())
        if not entries:
            raise QueryError("Unknown table: %s" % name)
        if len(entries) > 1 and name not in entries:
            raise QueryError("Ambiguous table name: %s" % name)
        tname = name if name in entries else next(iter(entries))
        if tname not in self.loaded:
            self.loaded[tname] = load_table(tname, entries[tname],
                                            skip_empty=tname in self.sharded)
        return self.loaded[tname]

    # -- binding
    def bind(self, expr, scope, allow_agg, where):
        """Resolve column refs to row indices and validate aggregate placement."""
        if isinstance(expr, Column):
            expr.index = scope.resolve(expr.parts)
        elif isinstance(expr, Aggregate):
            if not allow_agg:
                raise QueryError("Aggregate %s not allowed in %s" % (expr.text(), where))
            if expr.arg is not None:
                self.bind(expr.arg, scope, False, "aggregate argument")
        elif isinstance(expr, BinOp):
            self.bind(expr.left, scope, allow_agg, where)
            self.bind(expr.right, scope, allow_agg, where)
        elif isinstance(expr, (Not, IsNull)):
            self.bind(expr.operand, scope, allow_agg, where)

    # -- evaluation
    def eval(self, expr, row, group=None):
        """Evaluate expr against `row`; `group` is the list of rows when aggregating."""
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, Column):
            return row[expr.index] if row is not None else None
        if isinstance(expr, Aggregate):
            if group is None:
                raise QueryError("Aggregate %s not allowed here" % expr.text())
            return self.eval_aggregate(expr, group)
        if isinstance(expr, BinOp):
            if expr.op in ("AND", "OR"):
                short = expr.op == "OR"  # value that short-circuits
                a = self.eval(expr.left, row, group)
                a = None if a is None else truthy(a)
                if a is short:
                    return short
                b = self.eval(expr.right, row, group)
                b = None if b is None else truthy(b)
                if b is short:
                    return short
                return None if (a is None or b is None) else (not short)
            a = self.eval(expr.left, row, group)
            b = self.eval(expr.right, row, group)
            if expr.op == "LIKE":
                return like(a, b)
            return compare(expr.op, a, b)
        if isinstance(expr, Not):
            v = self.eval(expr.operand, row, group)
            return None if v is None else (not truthy(v))
        if isinstance(expr, IsNull):
            v = self.eval(expr.operand, row, group)
            return (v is not None) if expr.negated else (v is None)
        raise QueryError("Unsupported expression")

    def eval_aggregate(self, agg, group):
        if agg.arg is None:
            return len(group)
        values = [row[agg.arg.index] for row in group if row[agg.arg.index] is not None]
        if agg.distinct:
            seen = {}
            for v in values:
                seen.setdefault(hash_key(v), v)
            values = list(seen.values())
        if agg.func == "COUNT":
            return len(values)
        if not values:
            return None
        if agg.func == "SUM":
            total = 0
            for v in values:
                n = to_number(v)
                if n is None:
                    raise QueryError("SUM over non-numeric value %r" % v)
                total += n
            return total
        if agg.func == "MIN":
            return min(values, key=sort_key)
        if agg.func == "MAX":
            return max(values, key=sort_key)
        raise QueryError("Unknown aggregate %s" % agg.func)

    # -- joins
    def do_join(self, left_rows, left_width, right_table, join):
        right_rows = right_table.rows
        cond = join.condition
        null_left = (None,) * left_width
        null_right = (None,) * len(right_table.columns)

        # Simple equi-join between one column of each side -> hash join.
        equi = None
        if isinstance(cond, BinOp) and cond.op == "=" and isinstance(cond.left, Column) \
                and isinstance(cond.right, Column):
            li, ri = cond.left.index, cond.right.index
            if li < left_width <= ri:
                equi = (li, ri - left_width)
            elif ri < left_width <= li:
                equi = (ri, li - left_width)

        result = []
        right_matched = [False] * len(right_rows)
        if equi is not None:
            lidx, ridx = equi
            buckets = {}
            for j, r in enumerate(right_rows):
                k = hash_key(r[ridx])
                if k is not None:
                    buckets.setdefault(k, []).append(j)
        for lrow in left_rows:
            if equi is not None:
                k = hash_key(lrow[lidx])
                candidates = buckets.get(k, []) if k is not None else []
                matches = candidates
            else:
                matches = [j for j, r in enumerate(right_rows)
                           if self.eval(cond, lrow + r) is True]
            for j in matches:
                result.append(lrow + right_rows[j])
                right_matched[j] = True
            if not matches and join.kind in ("LEFT", "FULL"):
                result.append(lrow + null_right)
        if join.kind in ("RIGHT", "FULL"):
            for j, r in enumerate(right_rows):
                if not right_matched[j]:
                    result.append(null_left + r)
        return result

    # -- main
    def execute(self, q):
        scope = Scope()
        base = self.get_table(q.table.parts)
        scope.add_table(base, q.table.alias)
        rows = list(base.rows)
        for join in q.joins:
            width = scope.width()
            t = self.get_table(join.table.parts)
            scope.add_table(t, join.table.alias)
            self.bind(join.condition, scope, False, "JOIN condition")
            rows = self.do_join(rows, width, t, join)

        # SELECT list
        items = []  # (header, expr)
        for it in q.select:
            if isinstance(it.expr, Star):
                for idx in scope.star_indices(it.expr.qualifier):
                    col = Column([scope.cols[idx][1]])
                    col.index = idx
                    items.append((scope.cols[idx][1], col))
                continue
            self.bind(it.expr, scope, True, "SELECT")
            if it.alias is not None:
                header = it.alias
            elif isinstance(it.expr, Column):
                header = scope.cols[it.expr.index][1]
            else:
                header = it.expr.text()
            items.append((header, it.expr))
        headers_lower = [h.lower() for h, _ in items]

        # WHERE
        if q.where is not None:
            self.bind(q.where, scope, False, "WHERE")
            rows = [r for r in rows if self.eval(q.where, r) is True]

        # GROUP BY (column refs; a select alias of a plain column is tolerated)
        group_indices = []
        for col in q.group_by:
            if not scope.try_resolve(col.parts) and len(col.parts) == 1 \
                    and col.parts[0].lower() in headers_lower:
                target = items[headers_lower.index(col.parts[0].lower())][1]
                if not isinstance(target, Column):
                    raise QueryError("Cannot GROUP BY non-column alias %s" % col.text())
                col.index = target.index
            else:
                col.index = scope.resolve(col.parts)
            group_indices.append(col.index)

        aggregating = bool(q.group_by) or q.having is not None \
            or any(contains_aggregate(e) for _, e in items)
        if q.having is not None:
            self.bind(q.having, scope, True, "HAVING")

        # ORDER BY: output position, select alias, or expression
        order_targets = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Literal) and isinstance(e.value, int):
                if not 1 <= e.value <= len(items):
                    raise QueryError("ORDER BY position %d out of range" % e.value)
                target = ("item", e.value - 1)
            elif isinstance(e, Column) and len(e.parts) == 1 \
                    and e.parts[0].lower() in headers_lower:
                target = ("item", headers_lower.index(e.parts[0].lower()))
            else:
                self.bind(e, scope, aggregating, "ORDER BY")
                target = ("expr", e)
            order_targets.append((target, oi.desc))

        if aggregating:
            gset = set(group_indices)
            to_check = [(e, "SELECT") for _, e in items]
            if q.having is not None:
                to_check.append((q.having, "HAVING"))
            to_check += [(t[1], "ORDER BY") for t, _ in order_targets if t[0] == "expr"]
            for e, where in to_check:
                for col, inside in iter_columns(e):
                    if not inside and col.index not in gset:
                        raise QueryError(
                            "Column %s must appear in GROUP BY or be used in an aggregate (%s)"
                            % (col.text(), where))
            groups = {}
            for r in rows:
                groups.setdefault(tuple(hash_key(r[i]) for i in group_indices), []).append(r)
            if not group_indices and not groups:
                groups[()] = []
            units = []
            for g in groups.values():
                rep = g[0] if g else None
                if q.having is not None and self.eval(q.having, rep, g) is not True:
                    continue
                units.append((rep, g))
        else:
            units = [(r, None) for r in rows]

        # Project + compute sort keys
        projected = []
        for rep, g in units:
            out = tuple(self.eval(e, rep, g) for _, e in items)
            keys = []
            for target, desc in order_targets:
                v = out[target[1]] if target[0] == "item" else self.eval(target[1], rep, g)
                keys.append(Desc(sort_key(v)) if desc else sort_key(v))
            projected.append((out, keys))

        if q.distinct:
            seen = set()
            uniq = []
            for p in projected:
                k = tuple(hash_key(v) for v in p[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(p)
            projected = uniq

        if order_targets:
            projected.sort(key=lambda p: p[1])

        result = [p[0] for p in projected]
        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        return [h for h, _ in items], result[start:end]


# =============================================================== output

def to_markdown(headers, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in headers]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(vals):
        return "| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(vals)) + " |"

    out = [line(headers), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out.extend(line(r) for r in cells)
    return "\n".join(out)


def write_csv(path, headers, rows):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# =============================================================== CLI

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def run_query(data_dir, sql_arg, sharded=()):
    sql = read_sql(sql_arg)
    if not sql.strip():
        raise QueryError("Empty query")
    return Executor(data_dir, sharded).execute(Parser(sql).parse())


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Combine all files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        headers, rows = run_query(args.data, args.sql, args.sharded)
        if args.out:
            write_csv(args.out, headers, rows)
    except (QueryError, OSError) as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    print(to_markdown(headers, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
