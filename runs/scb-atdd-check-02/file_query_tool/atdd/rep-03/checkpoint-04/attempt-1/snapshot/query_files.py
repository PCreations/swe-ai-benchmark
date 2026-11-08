#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files."""

import argparse
import glob
import bz2
import csv
import gzip
import json
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""

    code = 3

    def __init__(self, kind, message):
        super().__init__(f"WINDOW_ERROR ({kind}): {message}")
        self.kind = kind


# ---------------------------------------------------------------- values

_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")
_INT_RE = re.compile(r"^[+-]?\d+$")


def convert_cell(text):
    if text is None or text == "":
        return None
    s = text.strip()
    if _INT_RE.match(s):
        return int(s)
    if _NUM_RE.match(s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return text
    return text


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        c = convert_cell(v)
        if is_num(c):
            return c
    return None


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    return (2, str(v))


def compare_values(a, b):
    """Return -1/0/1, or None if either is NULL."""
    if a is None or b is None:
        return None
    if is_num(a) and not is_num(b):
        nb = to_num(b)
        if nb is not None:
            b = nb
        else:
            a = format_value(a)
    elif is_num(b) and not is_num(a):
        na = to_num(a)
        if na is not None:
            a = na
        else:
            b = format_value(b)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def like_to_regex(pattern):
    out = []
    for ch in pattern:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


# ---------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "CROSS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*)
  | (?P<number>\d+(\.\d+)?|\.\d+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<word>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|=|<|>)
  | (?P<punct>[(),.*;\-+])
    """,
    re.VERBOSE,
)


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Token({self.kind},{self.value!r})"


def tokenize(sql):
    tokens = []
    pos = 0
    while pos < len(sql):
        m = _TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "number":
            tokens.append(Token("number", text, pos))
        elif kind == "string":
            tokens.append(Token("string", text[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            if text[0] == '"':
                tokens.append(Token("ident", text[1:-1].replace('""', '"'), pos))
            else:
                tokens.append(Token("ident", text[1:-1], pos))
        elif kind == "word":
            tokens.append(Token("word", text, pos))
        elif kind == "op":
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            tokens.append(Token("op", text, pos))
        elif kind == "punct":
            tokens.append(Token("punct", text, pos))
        pos = m.end()
    tokens.append(Token("eof", None, pos))
    return tokens


# ---------------------------------------------------------------- AST
# Expressions are tuples:
#   ('col', qualifier_or_None, name)
#   ('lit', value)
#   ('star',)
#   ('agg', FUNC, arg_expr_or_None, distinct)
#   ('and', a, b) / ('or', a, b) / ('not', a)
#   ('cmp', op, a, b)
#   ('like', a, b, negated)
#   ('isnull', a, negated)


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

    # helpers
    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, kw, offset=0):
        t = self.peek(offset)
        return t.kind == "word" and t.value.upper() == kw

    def accept_kw(self, kw):
        if self.is_kw(kw):
            self.i += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            raise QueryError(f"Expected {kw} but found {self.describe(self.peek())}")

    def is_punct(self, p, offset=0):
        t = self.peek(offset)
        return t.kind == "punct" and t.value == p

    def accept_punct(self, p):
        if self.is_punct(p):
            self.i += 1
            return True
        return False

    def expect_punct(self, p):
        if not self.accept_punct(p):
            raise QueryError(f"Expected '{p}' but found {self.describe(self.peek())}")

    @staticmethod
    def describe(t):
        if t.kind == "eof":
            return "end of query"
        return repr(t.value)

    def name_token(self, allow_keywords=False):
        t = self.peek()
        if t.kind == "ident":
            self.i += 1
            return t.value
        if t.kind == "word" and (allow_keywords or t.value.upper() not in KEYWORDS):
            self.i += 1
            return t.value
        raise QueryError(f"Expected identifier but found {self.describe(t)}")

    # statement
    def parse(self):
        q = {}
        self.expect_kw("SELECT")
        q["distinct"] = self.accept_kw("DISTINCT")
        q["select"] = self.parse_select_list()
        self.expect_kw("FROM")
        q["from"] = self.parse_table_ref()
        q["join"] = None
        join_type = None
        if self.is_kw("JOIN"):
            join_type = "INNER"
        elif self.is_kw("INNER"):
            self.next()
            join_type = "INNER"
        elif self.is_kw("LEFT") or self.is_kw("RIGHT") or self.is_kw("FULL"):
            join_type = self.next().value.upper()
            self.accept_kw("OUTER")
        if join_type is not None:
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            self.expect_kw("ON")
            cond = self.parse_expr()
            q["join"] = (join_type, table, cond)
            if self.is_kw("JOIN") or self.is_kw("INNER") or self.is_kw("LEFT") \
                    or self.is_kw("RIGHT") or self.is_kw("FULL"):
                raise QueryError("Only a single JOIN is supported")
        q["where"] = self.parse_expr() if self.accept_kw("WHERE") else None
        q["group_by"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group_by"].append(self.parse_column_ref())
            while self.accept_punct(","):
                q["group_by"].append(self.parse_column_ref())
        q["having"] = self.parse_expr() if self.accept_kw("HAVING") else None
        q["order_by"] = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                e = self.parse_expr()
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                q["order_by"].append((e, desc))
                if not self.accept_punct(","):
                    break
        q["limit"] = None
        q["offset"] = None
        if self.accept_kw("LIMIT"):
            q["limit"] = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q["offset"] = self.parse_nonneg_int("OFFSET")
        if q["limit"] is None and self.accept_kw("LIMIT"):
            q["limit"] = self.parse_nonneg_int("LIMIT")
        self.accept_punct(";")
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.describe(self.peek())}")
        return q

    def parse_nonneg_int(self, what):
        t = self.next()
        if t.kind != "number" or not t.value.isdigit():
            raise QueryError(f"{what} requires a non-negative integer")
        return int(t.value)

    def parse_select_list(self):
        items = []
        while True:
            if self.is_punct("*"):
                self.next()
                items.append((("star", None), None))
            elif (self.peek().kind in ("word", "ident") and self.is_punct(".", 1)
                  and self.is_punct("*", 2)):
                qual = self.next().value
                self.next()
                self.next()
                items.append((("star", qual), None))
            else:
                e = self.parse_expr()
                alias = None
                if self.accept_kw("AS"):
                    alias = self.alias_token()
                elif self.peek().kind == "ident" or (
                    self.peek().kind == "word" and self.peek().value.upper() not in KEYWORDS
                ):
                    alias = self.alias_token()
                items.append((e, alias))
            if not self.accept_punct(","):
                break
        return items

    def alias_token(self):
        t = self.peek()
        if t.kind == "string":
            self.i += 1
            return t.value
        return self.name_token()

    def parse_table_ref(self):
        parts = [self.name_token(allow_keywords=True)]
        while self.accept_punct("."):
            parts.append(self.name_token(allow_keywords=True))
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.name_token()
        elif self.peek().kind == "ident" or (
            self.peek().kind == "word" and self.peek().value.upper() not in KEYWORDS
        ):
            alias = self.name_token()
        return (name, alias)

    def parse_column_ref(self):
        e = self.parse_primary()
        if e[0] != "col":
            raise QueryError("GROUP BY only supports column references")
        return e

    # expressions
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = ("or", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = ("and", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            return ("not", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_primary()
        t = self.peek()
        if t.kind == "op":
            self.next()
            right = self.parse_primary()
            return ("cmp", t.value, left, right)
        if self.is_kw("NOT") and self.is_kw("LIKE", 1):
            self.next()
            self.next()
            return ("like", left, self.parse_primary(), True)
        if self.accept_kw("LIKE"):
            return ("like", left, self.parse_primary(), False)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        return left

    def parse_primary(self):
        t = self.peek()
        if t.kind == "punct" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_punct(")")
            return e
        if t.kind == "string":
            self.next()
            return ("lit", t.value)
        if t.kind == "number":
            self.next()
            return ("lit", convert_cell(t.value))
        if t.kind == "punct" and t.value in ("-", "+"):
            self.next()
            n = self.next()
            if n.kind != "number":
                raise QueryError("Expected number after sign")
            v = convert_cell(n.value)
            return ("lit", -v if t.value == "-" else v)
        if t.kind == "word" and t.value.upper() == "NULL":
            self.next()
            return ("lit", None)
        if t.kind == "word" and t.value.upper() in RANKING and self.is_punct("(", 1):
            func = t.value.upper()
            self.next()
            self.next()
            if not self.is_punct(")"):
                arg = self.parse_expr()
                if contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested")
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
            self.next()
            if not self.is_kw("OVER"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            self.next()
            return ("win", func, None, False, self.parse_window_spec())
        if t.kind == "word" and t.value.upper() in AGGREGATES and self.is_punct("(", 1):
            func = t.value.upper()
            self.next()
            self.next()
            distinct = self.accept_kw("DISTINCT")
            if self.is_punct("*"):
                self.next()
                if func != "COUNT" or distinct:
                    raise QueryError(f"{func}(*) is not allowed")
                arg = None
            else:
                arg = self.parse_expr()
                if contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested")
            self.expect_punct(")")
            if self.is_kw("OVER"):
                self.next()
                return ("win", func, arg, distinct, self.parse_window_spec())
            if arg is not None and arg[0] != "col":
                raise QueryError(f"{func} requires a column reference")
            return ("agg", func, arg, distinct)
        if t.kind in ("word", "ident"):
            if t.kind == "word" and t.value.upper() in KEYWORDS:
                raise QueryError(f"Unexpected keyword {t.value!r}")
            parts = [self.name_token(allow_keywords=True)]
            while self.is_punct(".") and self.peek(1).kind in ("word", "ident"):
                self.next()
                parts.append(self.name_token(allow_keywords=True))
            if len(parts) == 1:
                return ("col", None, parts[0])
            return ("col", ".".join(parts[:-1]), parts[-1])
        raise QueryError(f"Unexpected token {self.describe(t)}")


    # window specification
    def parse_window_spec(self):
        if not self.accept_punct("("):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Expected '(' after OVER but found {self.describe(self.peek())}")
        spec = {"partition": [], "order": [], "frame": None}
        try:
            if self.accept_kw("PARTITION"):
                self.expect_kw("BY")
                while True:
                    spec["partition"].append(self.parse_expr())
                    if not self.accept_punct(","):
                        break
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                while True:
                    e = self.parse_expr()
                    desc = False
                    if self.accept_kw("DESC"):
                        desc = True
                    else:
                        self.accept_kw("ASC")
                    spec["order"].append((e, desc))
                    if not self.accept_punct(","):
                        break
            if self.is_kw("ROWS") or self.is_kw("RANGE"):
                spec["frame"] = self.parse_frame()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        if not self.accept_punct(")"):
            t = self.peek()
            if t.kind == "word" and t.value.upper() in ("PARTITION", "ORDER", "ROWS", "RANGE"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"Misplaced {t.value.upper()} in window specification "
                                  "(expected PARTITION BY, then ORDER BY, then frame clause)")
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Unexpected {self.describe(t)} in window specification")
        for e in spec["partition"] + [o[0] for o in spec["order"]]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
        return spec

    # UNBOUNDED PRECEDING < n PRECEDING < CURRENT ROW < n FOLLOWING < UNBOUNDED FOLLOWING
    _BOUND_RANK = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}

    def parse_frame_bound(self):
        t = self.peek()
        if self.accept_kw("UNBOUNDED"):
            if self.accept_kw("PRECEDING"):
                return ("UP", None)
            if self.accept_kw("FOLLOWING"):
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_kw("CURRENT"):
            if not self.accept_kw("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            return ("CR", None)
        if t.kind == "number":
            self.next()
            n = convert_cell(t.value)
            if self.accept_kw("PRECEDING"):
                return ("P", n)
            if self.accept_kw("FOLLOWING"):
                return ("F", n)
            raise WindowError("FRAME_ERROR", f"Expected PRECEDING or FOLLOWING after {t.value}")
        raise WindowError("FRAME_ERROR", f"Invalid frame bound {self.describe(t)}")

    def parse_frame(self):
        unit = self.next().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause")
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CR", None)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame cannot start with UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame cannot end with UNBOUNDED PRECEDING")
        if self._BOUND_RANK[start[0]] > self._BOUND_RANK[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        return (unit, start, end)


def contains_window(expr):
    if not isinstance(expr, tuple) or not expr:
        return False
    if expr[0] == "win":
        return True
    return any(isinstance(x, tuple) and contains_window(x) for x in expr[1:])


# ---------------------------------------------------------------- data loading


FORMATS = {".csv": "csv", ".tsv": "tsv", ".json": "json", ".jsonl": "jsonl", ".parquet": "parquet"}
COMPRESSIONS = {".gz": "gz", ".bz2": "bz2"}


def split_data_filename(fn):
    """Return (stem, format, compression) for a supported data file, else None."""
    lower = fn.lower()
    compression = None
    for ext, comp in COMPRESSIONS.items():
        if lower.endswith(ext):
            compression = comp
            fn, lower = fn[: -len(ext)], lower[: -len(ext)]
            break
    for ext, fmt in FORMATS.items():
        if lower.endswith(ext):
            stem = fn[: -len(ext)]
            return (stem, fmt, compression) if stem else None
    return None


def discover_tables(root):
    """Map table name -> list of (path, format, compression), sorted by file name."""
    tables = {}
    if not os.path.isdir(root):
        raise QueryError(f"Data directory not found: {root}")
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = os.path.relpath(dirpath, root)
        prefix = [] if rel in (".", "") else rel.split(os.sep)
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join([p.replace(".", "_") for p in prefix] + [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(dirpath, fn), fmt, comp))
    return tables


def open_data(path, compression, binary=False):
    if compression == "gz":
        opener = gzip.open
    elif compression == "bz2":
        opener = bz2.open
    else:
        if binary:
            return open(path, "rb")
        return open(path, "r", newline="", encoding="utf-8-sig")
    if binary:
        return opener(path, "rb")
    return opener(path, "rt", newline="", encoding="utf-8-sig")


def load_delimited(path, compression, delimiter):
    with open_data(path, compression) as f:
        reader = csv.reader(f, delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            raise QueryError(f"Invalid data file (no header): {path}")
        header = [h.strip() for h in header]
        if not header or all(h == "" for h in header):
            raise QueryError(f"Invalid data file (no header): {path}")
        rows = []
        n = len(header)
        for rec in reader:
            if not rec:
                continue
            if len(rec) < n:
                rec = rec + [""] * (n - len(rec))
            rows.append(tuple(convert_cell(c) for c in rec[:n]))
    return header, rows


def convert_native(v):
    """Convert a value coming from JSON/Parquet into the engine's value domain."""
    if v is None or isinstance(v, (bool, int, str, Decimal)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON data (expected objects): {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    if not header:
        raise QueryError(f"Invalid JSON data (no columns): {path}")
    rows = [tuple(convert_native(rec.get(k)) for k in header) for rec in records]
    return header, rows


def load_json(path, compression):
    with open_data(path, compression) as f:
        try:
            data = json.load(f)
        except ValueError as e:
            raise QueryError(f"Invalid JSON file {path}: {e}")
    if isinstance(data, list):
        return records_to_table(data, path)
    if isinstance(data, dict):
        if not data:
            raise QueryError(f"Invalid JSON data (no columns): {path}")
        cols = list(data.values())
        if all(isinstance(c, list) for c in cols):
            header = [str(k) for k in data]
            n = max(len(c) for c in cols)
            rows = [
                tuple(convert_native(c[i]) if i < len(c) else None for c in cols)
                for i in range(n)
            ]
            return header, rows
        if all(isinstance(c, dict) for c in cols):
            # {"col": {"rowkey": value}} (pandas "columns" orientation)
            header = [str(k) for k in data]
            keys = []
            seen = set()
            for c in cols:
                for k in c:
                    if k not in seen:
                        seen.add(k)
                        keys.append(k)
            rows = [tuple(convert_native(c.get(k)) for c in cols) for k in keys]
            return header, rows
        # a single record
        return records_to_table([data], path)
    raise QueryError(f"Invalid JSON data: {path}")


def load_jsonl(path, compression):
    records = []
    with open_data(path, compression) as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError as e:
                raise QueryError(f"Invalid JSON line {lineno} in {path}: {e}")
    return records_to_table(records, path)


def load_parquet(path, compression):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if compression is None:
            table = pq.read_table(path)
        else:
            with open_data(path, compression, binary=True) as f:
                table = pq.read_table(pa.BufferReader(f.read()))
    except (pa.ArrowException, OSError) as e:
        raise QueryError(f"Invalid Parquet file {path}: {e}")
    header = list(table.column_names)
    if not header:
        raise QueryError(f"Invalid Parquet file (no columns): {path}")
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = [tuple(convert_native(c[i]) for c in cols) for i in range(table.num_rows)]
    return header, rows


def load_file(path, fmt, compression):
    if fmt == "csv":
        return load_delimited(path, compression, ",")
    if fmt == "tsv":
        return load_delimited(path, compression, "\t")
    if fmt == "json":
        return load_json(path, compression)
    if fmt == "jsonl":
        return load_jsonl(path, compression)
    if fmt == "parquet":
        return load_parquet(path, compression)
    raise QueryError(f"Unsupported file format: {path}")


def load_table(name, files, allow_empty=False):
    """Load every file backing a table; all of them must have exactly the same columns.

    With allow_empty (sharded tables), a table backed by no files is an empty
    table with no columns, and JSON/JSONL shards without any record are skipped.
    """
    header = None
    rows = []
    first_path = None
    for path, fmt, comp in files:
        if allow_empty and fmt in ("json", "jsonl") and json_is_empty(path, fmt, comp):
            continue
        h, r = load_file(path, fmt, comp)
        if header is None:
            header, first_path = h, path
            rows.extend(r)
            continue
        if len(h) != len(set(h)) or sorted(h) != sorted(header):
            raise QueryError(
                f"Column mismatch for table '{name}': {os.path.basename(first_path)} has "
                f"{header} but {os.path.basename(path)} has {h}"
            )
        if h == header:
            rows.extend(r)
        else:
            order = [h.index(c) for c in header]
            rows.extend(tuple(row[i] for i in order) for row in r)
    if header is None:
        header = []
    return header, rows


def json_is_empty(path, fmt, comp):
    """True when a JSON/JSONL file holds no data at all (blank, [] or no lines)."""
    with open_data(path, comp) as f:
        text = f.read()
    if not text.strip():
        return True
    if fmt == "json":
        try:
            return json.loads(text) in ([], {})
        except ValueError:
            return False
    return False


def parse_sharded(spec):
    """Parse '<table>=<glob>' into (table, sorted list of (path, format, compression))."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
    files = []
    for path in sorted(glob.glob(pattern, recursive=True)):
        if not os.path.isfile(path):
            continue
        info = split_data_filename(os.path.basename(path))
        if info is None:
            raise QueryError(f"Unsupported file format in shards of '{name}': {path}")
        _, fmt, comp = info
        files.append((path, fmt, comp))
    return name, files


# ---------------------------------------------------------------- planning


class Scope:
    """Maps column references to indexes in a combined row tuple."""

    def __init__(self):
        self.sources = []  # (alias, table_name, header, offset)
        self.width = 0

    def add(self, alias, table_name, header):
        for a, t, _, _ in self.sources:
            if a.lower() == alias.lower():
                raise QueryError(f"Duplicate table alias: {alias}")
        self.sources.append((alias, table_name, header, self.width))
        self.width += len(header)

    def _find_in(self, header, name):
        if name in header:
            return header.index(name)
        low = [h.lower() for h in header]
        if name.lower() in low:
            return low.index(name.lower())
        return None

    def resolve(self, qual, name):
        if qual is not None:
            for alias, tname, header, off in self.sources:
                if qual == alias or qual.lower() == alias.lower() or \
                        qual.lower() == tname.lower():
                    idx = self._find_in(header, name)
                    if idx is None:
                        raise QueryError(f"Unknown column: {qual}.{name}")
                    return off + idx
            raise QueryError(f"Unknown table or alias: {qual}")
        found = []
        for alias, tname, header, off in self.sources:
            idx = self._find_in(header, name)
            if idx is not None:
                found.append(off + idx)
        if not found:
            raise QueryError(f"Unknown column: {name}")
        if len(found) > 1:
            raise QueryError(f"Ambiguous column reference: {name}")
        return found[0]

    def star(self, qual):
        out = []
        for alias, tname, header, off in self.sources:
            if qual is None or qual.lower() in (alias.lower(), tname.lower()):
                out.extend((h, off + i) for i, h in enumerate(header))
        if qual is not None and not out:
            raise QueryError(f"Unknown table or alias: {qual}")
        return out


def bind(expr, scope, allow_agg, where_name):
    """Resolve column references into ('idx', i) nodes."""
    kind = expr[0]
    if kind == "col":
        return ("idx", scope.resolve(expr[1], expr[2]))
    if kind == "lit":
        return expr
    if kind == "agg":
        if not allow_agg:
            raise QueryError(f"Aggregate functions are not allowed in {where_name}")
        arg = None if expr[2] is None else bind(expr[2], scope, False, "aggregate arguments")
        return ("agg", expr[1], arg, expr[3])
    if kind == "win":
        if where_name not in ("SELECT", "ORDER BY"):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Window functions are not allowed in {where_name}")
        _, func, arg, distinct, spec = expr
        b = lambda e: bind(e, scope, allow_agg, where_name)  # noqa: E731
        return ("win", {
            "func": func,
            "arg": None if arg is None else b(arg),
            "distinct": distinct,
            "partition": [b(p) for p in spec["partition"]],
            "order": [(b(e), d) for e, d in spec["order"]],
            "frame": spec["frame"],
        })
    if kind in ("and", "or"):
        return (kind, bind(expr[1], scope, allow_agg, where_name),
                bind(expr[2], scope, allow_agg, where_name))
    if kind == "not":
        return ("not", bind(expr[1], scope, allow_agg, where_name))
    if kind == "cmp":
        return ("cmp", expr[1], bind(expr[2], scope, allow_agg, where_name),
                bind(expr[3], scope, allow_agg, where_name))
    if kind == "like":
        return ("like", bind(expr[1], scope, allow_agg, where_name),
                bind(expr[2], scope, allow_agg, where_name), expr[3])
    if kind == "isnull":
        return ("isnull", bind(expr[1], scope, allow_agg, where_name), expr[2])
    if kind == "star":
        raise QueryError("'*' is not allowed here")
    raise QueryError(f"Unsupported expression: {kind}")


def window_subexprs(spec):
    out = [] if spec["arg"] is None else [spec["arg"]]
    out.extend(spec["partition"])
    out.extend(e for e, _ in spec["order"])
    return out


def collect_windows(expr, out):
    """Append every bound window spec found in `expr` to `out`."""
    if expr[0] == "win":
        out.append(expr[1])
        return
    for x in expr[1:]:
        if isinstance(x, tuple):
            collect_windows(x, out)


def contains_agg(expr):
    if expr[0] == "agg":
        return True
    if expr[0] == "win":
        return any(contains_agg(e) for e in window_subexprs(expr[1]))
    return any(isinstance(x, tuple) and contains_agg(x) for x in expr[1:])


def bare_indexes(expr):
    """Column indexes referenced outside of aggregate calls."""
    if expr[0] == "idx":
        return {expr[1]}
    if expr[0] in ("agg", "lit"):
        return set()
    if expr[0] == "win":
        out = set()
        for e in window_subexprs(expr[1]):
            out |= bare_indexes(e)
        return out
    out = set()
    for x in expr[1:]:
        if isinstance(x, tuple):
            out |= bare_indexes(x)
    return out


def expr_label(expr):
    kind = expr[0]
    if kind == "col":
        return expr[2]
    if kind == "lit":
        return format_value(expr[1])
    if kind == "agg":
        inner = "*" if expr[2] is None else (
            (expr[2][1] + "." if expr[2][1] else "") + expr[2][2])
        return f"{expr[1]}({'DISTINCT ' if expr[3] else ''}{inner})"
    if kind == "win":
        if expr[2] is None:
            inner = "*" if expr[1] in AGGREGATES else ""
        elif expr[2][0] == "col":
            inner = (expr[2][1] + "." if expr[2][1] else "") + expr[2][2]
        else:
            inner = "expr"
        return f"{expr[1]}({'DISTINCT ' if expr[3] else ''}{inner}) OVER (...)"
    return "expr"


# ---------------------------------------------------------------- evaluation

_like_cache = {}


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


def evaluate(expr, row, group=None, wvals=None):
    """Evaluate bound expression. `row` is a representative row; `group` the
    list of rows when evaluating in aggregate context; `wvals` maps window
    spec ids to their precomputed value for the current result row."""
    kind = expr[0]
    if kind == "idx":
        return None if row is None else row[expr[1]]
    if kind == "lit":
        return expr[1]
    if kind == "win":
        if wvals is None or id(expr[1]) not in wvals:
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window function used outside of SELECT/ORDER BY")
        return wvals[id(expr[1])]
    if kind == "agg":
        if group is None:
            raise QueryError("Aggregate used outside of an aggregate context")
        return compute_agg(expr, group)
    if kind == "and":
        a = truth(evaluate(expr[1], row, group, wvals))
        if a is False:
            return False
        b = truth(evaluate(expr[2], row, group, wvals))
        if b is False:
            return False
        if a is None or b is None:
            return None
        return True
    if kind == "or":
        a = truth(evaluate(expr[1], row, group, wvals))
        if a is True:
            return True
        b = truth(evaluate(expr[2], row, group, wvals))
        if b is True:
            return True
        if a is None or b is None:
            return None
        return False
    if kind == "not":
        a = truth(evaluate(expr[1], row, group, wvals))
        return None if a is None else not a
    if kind == "cmp":
        c = compare_values(evaluate(expr[2], row, group, wvals), evaluate(expr[3], row, group, wvals))
        if c is None:
            return None
        op = expr[1]
        return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                ">": c > 0, ">=": c >= 0}[op]
    if kind == "like":
        v = evaluate(expr[1], row, group, wvals)
        p = evaluate(expr[2], row, group, wvals)
        if v is None or p is None:
            return None
        p = format_value(p)
        rx = _like_cache.get(p)
        if rx is None:
            rx = _like_cache[p] = like_to_regex(p)
        res = rx.match(format_value(v)) is not None
        return (not res) if expr[3] else res
    if kind == "isnull":
        v = evaluate(expr[1], row, group, wvals)
        return (v is not None) if expr[2] else (v is None)
    raise QueryError(f"Cannot evaluate expression: {kind}")


def avg_value(total, count):
    if not count:
        return None
    q = Decimal(total) / Decimal(count)
    if q == q.to_integral_value():
        return int(q)
    import decimal
    with decimal.localcontext() as ctx:
        ctx.prec = 15
        q = +q
    return q.normalize() if q != q.to_integral_value() else int(q)


def compute_agg(expr, rows):
    func, arg, distinct = expr[1], expr[2], expr[3]
    if arg is None:
        return len(rows)
    return agg_values(func, [evaluate(arg, r) for r in rows], distinct)


def agg_values(func, vals, distinct):
    vals = [v for v in vals if v is not None]
    if distinct:
        seen = []
        keys = set()
        for v in vals:
            k = sort_key(v)
            if k not in keys:
                keys.add(k)
                seen.append(v)
        vals = seen
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func == "SUM":
        total = 0
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError(f"SUM over non-numeric value: {v!r}")
            total += n
        return total
    if func == "AVG":
        total = 0
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError(f"AVG over non-numeric value: {v!r}")
            total += n
        return avg_value(total, len(vals))
    if func == "MIN":
        return min(vals, key=sort_key)
    if func == "MAX":
        return max(vals, key=sort_key)
    raise QueryError(f"Unsupported aggregate: {func}")


# ---------------------------------------------------------------- execution


def execute(q, data_dir, sharded=None):
    tables = discover_tables(data_dir) if data_dir is not None else {}
    sharded = sharded or {}

    def lookup(mapping, name):
        if name in mapping:
            return mapping[name]
        for k, v in mapping.items():
            if k.lower() == name.lower():
                return v
        return None

    def get_table(name):
        files = lookup(sharded, name)
        if files is not None:
            return load_table(name, files, allow_empty=True)
        files = lookup(tables, name)
        if files is None:
            raise QueryError(f"Unknown table: {name}")
        return load_table(name, files)

    scope = Scope()
    fname, falias = q["from"]
    fheader, frows = get_table(fname)
    scope.add(falias or fname, fname, fheader)
    rows = frows

    if q["join"] is not None:
        jtype, (jname, jalias), cond = q["join"]
        jheader, jrows = get_table(jname)
        left_width = scope.width
        scope.add(jalias or jname, jname, jheader)
        bcond = bind(cond, scope, False, "JOIN conditions")
        rows = do_join(jtype, rows, jrows, left_width, len(jheader), bcond)

    if q["where"] is not None:
        w = bind(q["where"], scope, False, "WHERE")
        rows = [r for r in rows if truth(evaluate(w, r)) is True]

    # select list
    select = []  # (label, bound_expr)
    for expr, alias in q["select"]:
        if expr[0] == "star":
            for h, idx in scope.star(expr[1]):
                select.append((h, ("idx", idx)))
        else:
            select.append((alias if alias is not None else expr_label(expr),
                           bind(expr, scope, True, "SELECT")))

    group_by = [bind(g, scope, False, "GROUP BY") for g in q["group_by"]]
    having = bind(q["having"], scope, True, "HAVING") if q["having"] is not None else None

    labels = [s[0] for s in select]
    label_lookup = {}
    for i, l in enumerate(labels):
        label_lookup.setdefault(l.lower(), i)

    # ORDER BY binding: alias references resolve to output columns
    order = []
    for expr, desc in q["order_by"]:
        if expr[0] == "col" and expr[1] is None:
            try:
                order.append((("idx", scope.resolve(None, expr[2])), desc, None))
                # prefer an output alias if it names a different expression
                if expr[2].lower() in label_lookup:
                    pos = label_lookup[expr[2].lower()]
                    order[-1] = (None, desc, pos)
                continue
            except QueryError:
                if expr[2].lower() in label_lookup:
                    order.append((None, desc, label_lookup[expr[2].lower()]))
                    continue
                raise
        if expr[0] == "lit" and isinstance(expr[1], int) and not isinstance(expr[1], bool):
            pos = expr[1] - 1
            if pos < 0 or pos >= len(select):
                raise QueryError(f"ORDER BY position {expr[1]} out of range")
            order.append((None, desc, pos))
            continue
        order.append((bind(expr, scope, True, "ORDER BY"), desc, None))

    aggregated = bool(group_by) or any(contains_agg(e) for _, e in select) or \
        having is not None or any(e is not None and contains_agg(e) for e, _, _ in order)

    results = []  # (output_values, row, group)
    if aggregated:
        allowed = {g[1] for g in group_by}
        for label, e in select:
            missing = bare_indexes(e) - allowed
            if missing:
                raise QueryError(
                    f"Column '{label}' must appear in the GROUP BY clause "
                    "or be used in an aggregate function")
        if having is not None and bare_indexes(having) - allowed:
            raise QueryError("HAVING references a column not in GROUP BY")
        for e, _, _ in order:
            if e is not None and bare_indexes(e) - allowed:
                raise QueryError("ORDER BY references a column not in GROUP BY")
        groups = {}
        if group_by:
            for r in rows:
                key = tuple(sort_key(evaluate(g, r)) for g in group_by)
                groups.setdefault(key, []).append(r)
            group_list = list(groups.values())
        else:
            group_list = [rows]
        for grp in group_list:
            rep = grp[0] if grp else None
            if having is not None and truth(evaluate(having, rep, grp)) is not True:
                continue
            results.append((None, rep, grp))
    else:
        for r in rows:
            results.append((None, r, None))

    windows = []
    for _, e in select:
        collect_windows(e, windows)
    for e, _, _ in order:
        if e is not None:
            collect_windows(e, windows)
    wvals = compute_windows(windows, results)
    results = [
        ([evaluate(e, rep, grp, wv) for _, e in select], rep, grp, wv)
        for (_, rep, grp), wv in zip(results, wvals)
    ]

    if q["distinct"]:
        seen = set()
        uniq = []
        for item in results:
            k = tuple(sort_key(v) for v in item[0])
            if k not in seen:
                seen.add(k)
                uniq.append(item)
        results = uniq

    if order:
        keyed = []
        for item in results:
            vals, rep, grp, wv = item
            ks = []
            for e, desc, pos in order:
                ks.append(vals[pos] if pos is not None else evaluate(e, rep, grp, wv))
            keyed.append((ks, item))

        def cmp(a, b):
            for (va, vb, (_, desc, _)) in zip(a[0], b[0], order):
                ka, kb = sort_key(va), sort_key(vb)
                c = (ka > kb) - (ka < kb)
                if c:
                    return -c if desc else c
            return 0

        keyed.sort(key=functools.cmp_to_key(cmp))
        results = [item for _, item in keyed]

    out_rows = [item[0] for item in results]
    if q["offset"]:
        out_rows = out_rows[q["offset"]:]
    if q["limit"] is not None:
        out_rows = out_rows[: q["limit"]]
    return labels, out_rows


def _null_last_cmp(a, b, desc):
    """Compare two values for window ORDER BY: NULLs always sort last."""
    if a is None or b is None:
        return (a is None) - (b is None)
    ka, kb = sort_key(a), sort_key(b)
    c = (ka > kb) - (ka < kb)
    return -c if desc else c


def compute_windows(windows, items):
    """Compute every window function over the result items.

    `items` are (_, rep, grp) tuples; returns one dict per item mapping
    id(window spec) -> value. Windows are evaluated in order, each one
    re-sorting the working row order (stable), so a window without ORDER BY
    sees its partition in the order left by the previous window.
    """
    n = len(items)
    out = [dict() for _ in range(n)]
    if not windows:
        return out
    cur = list(range(n))
    for spec in windows:
        ev = lambda e, i: evaluate(e, items[i][1], items[i][2])  # noqa: E731
        parts = {}
        for i in cur:
            key = tuple(sort_key(ev(p, i)) for p in spec["partition"])
            parts.setdefault(key, []).append(i)
        order = spec["order"]
        new_cur = []
        for key in sorted(parts, key=functools.cmp_to_key(_part_cmp)):
            idxs = parts[key]
            okeys = {i: [ev(e, i) for e, _ in order] for i in idxs}
            if order:
                def cmp(a, b):
                    for va, vb, (_, desc) in zip(okeys[a], okeys[b], order):
                        c = _null_last_cmp(va, vb, desc)
                        if c:
                            return c
                    return 0
                idxs = sorted(idxs, key=functools.cmp_to_key(cmp))
            new_cur.extend(idxs)
            vals = window_partition(spec, idxs, [okeys[i] for i in idxs], ev)
            for i, v in zip(idxs, vals):
                out[i][id(spec)] = v
        cur = new_cur
    return out


def _part_cmp(a, b):
    for x, y in zip(a, b):
        if x != y:
            try:
                return -1 if x < y else 1
            except TypeError:
                return -1 if repr(x) < repr(y) else 1
    return 0


def _peer_bounds(okeys):
    """For each position, the [start, end] positions of its peer group."""
    m = len(okeys)
    starts, ends = [0] * m, [0] * m
    k = 0
    while k < m:
        j = k
        kk = [sort_key(v) for v in okeys[k]]
        while j + 1 < m and [sort_key(v) for v in okeys[j + 1]] == kk:
            j += 1
        for t in range(k, j + 1):
            starts[t], ends[t] = k, j
        k = j + 1
    return starts, ends


def window_partition(spec, idxs, okeys, ev):
    func = spec["func"]
    m = len(idxs)
    has_order = bool(spec["order"])
    if has_order:
        pstart, pend = _peer_bounds(okeys)
    else:
        pstart, pend = [0] * m, [m - 1] * m
    if func == "ROW_NUMBER":
        return list(range(1, m + 1))
    if func == "RANK":
        return [pstart[k] + 1 for k in range(m)]
    if func == "DENSE_RANK":
        out, rank = [], 0
        for k in range(m):
            if k == pstart[k]:
                rank += 1
            out.append(rank)
        return out

    frame = spec["frame"] or ("RANGE", ("UP", None), ("CR", None))
    unit, start, end = frame
    if unit == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
        if len(spec["order"]) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires exactly one ORDER BY expression")
    arg = spec["arg"]
    argvals = [None if arg is None else ev(arg, i) for i in idxs]

    def bound(b, k, is_start):
        kind, off = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return m - 1
        if kind == "CR":
            if unit == "ROWS":
                return k
            return pstart[k] if is_start else pend[k]
        if unit == "ROWS":
            off = int(off)
            return k - off if kind == "P" else k + off
        # RANGE with numeric offset
        cv = okeys[k][0]
        if cv is None:
            return pstart[k] if is_start else pend[k]
        cn = to_num(cv)
        if cn is None:
            raise WindowError("FRAME_ERROR", "RANGE offset requires a numeric ORDER BY")
        desc = spec["order"][0][1]
        delta = -off if kind == "P" else off
        if desc:
            delta = -delta
        target = cn + delta

        def inside(t):
            v = to_num(okeys[t][0])
            if v is None:
                return False
            if is_start:
                return v >= target if not desc else v <= target
            return v <= target if not desc else v >= target
        if is_start:
            t = 0
            while t < m and not inside(t):
                t += 1
            return t
        t = m - 1
        while t >= 0 and not inside(t):
            t -= 1
        return t

    out = []
    for k in range(m):
        lo = max(bound(start, k, True), 0)
        hi = min(bound(end, k, False), m - 1)
        if lo > hi:
            window = []
        else:
            window = argvals[lo:hi + 1]
        if arg is None:  # COUNT(*)
            out.append(len(window))
        else:
            out.append(agg_values(func, window, spec["distinct"]))
    return out


def do_join(jtype, left, right, lw, rw, cond):
    null_left = (None,) * lw
    null_right = (None,) * rw
    out = []
    right_matched = [False] * len(right)

    # hash join on simple equality between a left and right column
    hash_cols = None
    if cond[0] == "cmp" and cond[1] == "=" and cond[2][0] == "idx" and cond[3][0] == "idx":
        a, b = cond[2][1], cond[3][1]
        if a < lw <= b:
            hash_cols = (a, b - lw)
        elif b < lw <= a:
            hash_cols = (b, a - lw)

    if hash_cols is not None:
        li, ri = hash_cols
        index = {}
        for j, r in enumerate(right):
            v = r[ri]
            if v is None:
                continue
            index.setdefault(join_key(v), []).append(j)
        for lrow in left:
            v = lrow[li]
            matches = [] if v is None else index.get(join_key(v), [])
            for j in matches:
                out.append(lrow + right[j])
                right_matched[j] = True
            if not matches and jtype in ("LEFT", "FULL"):
                out.append(lrow + null_right)
    else:
        for lrow in left:
            matched = False
            for j, rrow in enumerate(right):
                combined = lrow + rrow
                if truth(evaluate(cond, combined)) is True:
                    out.append(combined)
                    right_matched[j] = True
                    matched = True
            if not matched and jtype in ("LEFT", "FULL"):
                out.append(lrow + null_right)
    if jtype in ("RIGHT", "FULL"):
        for j, rrow in enumerate(right):
            if not right_matched[j]:
                out.append(null_left + rrow)
    return out


def join_key(v):
    if is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    n = to_num(v)
    if n is not None:
        return ("n", Decimal(n).normalize())
    return ("s", v)


# ---------------------------------------------------------------- output


def to_markdown(labels, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(l)) for l in labels]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(vals):
        return "| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(vals)) + " |"

    out = [line(labels), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out.extend(line(r) for r in cells)
    return "\n".join(out)


def write_csv(path, labels, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(labels)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8") as f:
                return f.read()
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV/TSV/JSON/JSONL/Parquet files (optionally gz/bz2 compressed).")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Define a table from all files matching a glob (repeatable)")
    ap.add_argument("--sql", required=True, help="SQL query or path to SQL file")
    ap.add_argument("--out", help="Path to write CSV result")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data (or at least one --sharded)")
    try:
        sharded = {}
        for spec in args.sharded:
            name, files = parse_sharded(spec)
            sharded[name] = files
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        q = Parser(tokenize(sql)).parse()
        labels, rows = execute(q, args.data, sharded)
        print(to_markdown(labels, rows))
        if args.out:
            write_csv(args.out, labels, rows)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.code
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 - never show a traceback
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
