#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files.

Usage:
    python query_files.py --data <dir> --sql <query or path> [--out <file.csv>]
"""
import argparse
import glob
import bz2
import csv
import functools
import gzip
import io
import json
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
    "SELECT", "DISTINCT", "ALL", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "CROSS", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER",
    "ASC", "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "BETWEEN", "TRUE", "FALSE", "UNION",
    "INTERSECT", "EXCEPT", "INSERT", "UPDATE", "DELETE", "DROP", "CREATE",
    "ALTER", "WITH",
}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # KW, IDENT, QIDENT, STR, NUM, OP, EOF
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return "Token(%s, %r)" % (self.kind, self.value)


_OPS = ["<=", ">=", "!=", "<>", "=", "<", ">", "(", ")", ",", ".", "*", ";", "-", "+"]


def tokenize(sql):
    tokens = []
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
            tokens.append(Token("STR", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = sql.find(close, i + 1)
            if j == -1:
                raise QueryError("Unterminated quoted identifier")
            tokens.append(Token("QIDENT", sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()
                           and not (tokens and tokens[-1].kind in ("IDENT", "QIDENT"))):
            m = re.compile(r"\d*\.?\d+(?:[eE][+-]?\d+)?|\d+\.").match(sql, i)
            text = m.group(0)
            tokens.append(Token("NUM", text, i, m.end()))
            i = m.end()
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            word = m.group(0)
            after_dot = bool(tokens) and tokens[-1].kind == "OP" and tokens[-1].value == "."
            if word.upper() in KEYWORDS and not after_dot:
                tokens.append(Token("KW", word.upper(), i, m.end()))
            else:
                tokens.append(Token("IDENT", word, i, m.end()))
            i = m.end()
            continue
        for op in _OPS:
            if sql.startswith(op, i):
                tokens.append(Token("OP", "!=" if op == "<>" else op, i, i + len(op)))
                i += len(op)
                break
        else:
            raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Col:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier  # str or None
        self.name = name


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, distinct=False):
        self.func = func  # upper-case name
        self.arg = arg  # None means '*'
        self.distinct = distinct


class Cmp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Logic:
    def __init__(self, op, args):
        self.op, self.args = op, args  # AND / OR


class Not:
    def __init__(self, arg):
        self.arg = arg


class Like:
    def __init__(self, arg, pattern, negated):
        self.arg, self.pattern, self.negated = arg, pattern, negated


class IsNull:
    def __init__(self, arg, negated):
        self.arg, self.negated = arg, negated


class InList:
    def __init__(self, arg, items, negated):
        self.arg, self.items, self.negated = arg, items, negated


class Between:
    def __init__(self, arg, low, high, negated):
        self.arg, self.low, self.high, self.negated = arg, low, high, negated


class Star:
    def __init__(self, qualifier):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, on):
        self.kind, self.table, self.on = kind, table, on


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr, self.desc, self.nulls_first = expr, desc, nulls_first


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


def walk(expr):
    yield expr
    if isinstance(expr, Agg):
        if expr.arg is not None:
            for e in walk(expr.arg):
                yield e
    elif isinstance(expr, Cmp):
        for e in walk(expr.left):
            yield e
        for e in walk(expr.right):
            yield e
    elif isinstance(expr, Logic):
        for a in expr.args:
            for e in walk(a):
                yield e
    elif isinstance(expr, (Not,)):
        for e in walk(expr.arg):
            yield e
    elif isinstance(expr, Like):
        for e in walk(expr.arg):
            yield e
        for e in walk(expr.pattern):
            yield e
    elif isinstance(expr, IsNull):
        for e in walk(expr.arg):
            yield e
    elif isinstance(expr, InList):
        for e in walk(expr.arg):
            yield e
        for it in expr.items:
            for e in walk(it):
                yield e
    elif isinstance(expr, Between):
        for part in (expr.arg, expr.low, expr.high):
            for e in walk(part):
                yield e


def contains_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    # -- helpers
    def peek(self, k=0):
        return self.tokens[min(self.pos + k, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.pos]
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def is_kw(self, *words, k=0):
        tok = self.peek(k)
        return tok.kind == "KW" and tok.value in words

    def is_op(self, *ops, k=0):
        tok = self.peek(k)
        return tok.kind == "OP" and tok.value in ops

    def accept_kw(self, *words):
        if self.is_kw(*words):
            return self.advance()
        return None

    def accept_op(self, *ops):
        if self.is_op(*ops):
            return self.advance()
        return None

    def expect_kw(self, word):
        if not self.is_kw(word):
            self.error("Expected %s" % word)
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error("Expected '%s'" % op)
        return self.advance()

    def error(self, msg):
        tok = self.peek()
        if tok.kind == "EOF":
            where = "end of query"
        else:
            where = "%r (position %d)" % (self.sql[tok.start:tok.end], tok.start)
        raise QueryError("Syntax error: %s near %s" % (msg, where))

    def ident(self):
        tok = self.peek()
        if tok.kind in ("IDENT", "QIDENT"):
            self.advance()
            return tok.value
        self.error("Expected identifier")

    def is_ident(self, k=0):
        return self.peek(k).kind in ("IDENT", "QIDENT")

    # -- grammar
    def parse(self):
        if not self.is_kw("SELECT"):
            if self.peek().kind == "KW":
                raise QueryError("Only SELECT queries are supported (got %s)" % self.peek().value)
            self.error("Expected SELECT")
        q = self.parse_select()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            self.error("Unexpected token")
        return q

    def parse_select(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items.append(self.parse_select_item())
        while self.accept_op(","):
            q.items.append(self.parse_select_item())
        self.expect_kw("FROM")
        q.table = self.parse_table_ref()
        while True:
            kind = None
            if self.accept_kw("INNER"):
                kind = "INNER"
            elif self.accept_kw("LEFT"):
                self.accept_kw("OUTER")
                kind = "LEFT"
            elif self.accept_kw("RIGHT"):
                self.accept_kw("OUTER")
                kind = "RIGHT"
            elif self.accept_kw("FULL"):
                self.accept_kw("OUTER")
                kind = "FULL"
            elif self.accept_kw("CROSS"):
                kind = "CROSS"
            elif self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_op(","):
                self.error("Comma joins are not supported; use JOIN ... ON")
            if kind is None:
                break
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.parse_expr()
            q.joins.append(Join(kind, table, on))
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_expr())
            while self.accept_op(","):
                q.group_by.append(self.parse_expr())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int("OFFSET")
        if q.limit is None and self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        return q

    def parse_nonneg_int(self, what):
        tok = self.peek()
        if tok.kind != "NUM" or not tok.value.isdigit():
            self.error("%s requires a non-negative integer" % what)
        self.advance()
        return int(tok.value)

    def parse_select_item(self):
        start = self.peek().start
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(None), None, "*")
        # qualifier.* ?
        k = 0
        while self.is_ident(k) and self.is_op(".", k=k + 1):
            k += 2
        if k > 0 and self.is_op("*", k=k):
            parts = []
            for _ in range(k // 2):
                parts.append(self.ident())
                self.advance()
            self.advance()
            return SelectItem(Star(".".join(parts)), None, self.sql[start:self.tokens[self.pos - 1].end])
        expr = self.parse_expr()
        end = self.tokens[self.pos - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            tok = self.peek()
            if tok.kind in ("IDENT", "QIDENT", "STR"):
                self.advance()
                alias = tok.value
            else:
                self.error("Expected alias")
        elif self.is_ident():
            alias = self.ident()
        return SelectItem(expr, alias, text)

    def parse_table_ref(self):
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.is_ident():
            alias = self.ident()
        return TableRef(".".join(parts), alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls_first = None
        tok, nxt = self.peek(), self.peek(1)
        if (tok.kind == "IDENT" and tok.value.upper() == "NULLS"
                and nxt.kind == "IDENT" and nxt.value.upper() in ("FIRST", "LAST")):
            self.advance()
            self.advance()
            nulls_first = nxt.value.upper() == "FIRST"
        return OrderItem(expr, desc, nulls_first)

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        args = [self.parse_and()]
        while self.accept_kw("OR"):
            args.append(self.parse_and())
        return args[0] if len(args) == 1 else Logic("OR", args)

    def parse_and(self):
        args = [self.parse_not()]
        while self.accept_kw("AND"):
            args.append(self.parse_not())
        return args[0] if len(args) == 1 else Logic("AND", args)

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self):
        left = self.parse_primary()
        tok = self.peek()
        if tok.kind == "OP" and tok.value in ("=", "!=", "<", "<=", ">", ">="):
            self.advance()
            right = self.parse_primary()
            return Cmp(tok.value, left, right)
        negated = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            return Like(left, self.parse_primary(), negated)
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.parse_primary()]
            while self.accept_op(","):
                items.append(self.parse_primary())
            self.expect_op(")")
            return InList(left, items, negated)
        if self.accept_kw("BETWEEN"):
            low = self.parse_primary()
            self.expect_kw("AND")
            high = self.parse_primary()
            return Between(left, low, high, negated)
        if negated:
            self.error("Expected LIKE, IN or BETWEEN after NOT")
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_primary(self):
        tok = self.peek()
        if tok.kind == "OP" and tok.value == "(":
            self.advance()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if tok.kind == "STR":
            self.advance()
            return Lit(tok.value)
        if tok.kind == "OP" and tok.value in ("-", "+") and self.peek(1).kind == "NUM":
            self.advance()
            num = self.advance()
            v = parse_number_literal(num.value)
            return Lit(-v if tok.value == "-" else v)
        if tok.kind == "NUM":
            self.advance()
            return Lit(parse_number_literal(tok.value))
        if tok.kind == "KW" and tok.value == "NULL":
            self.advance()
            return Lit(None)
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(tok.value == "TRUE")
        if tok.kind in ("IDENT", "QIDENT"):
            if tok.kind == "IDENT" and self.is_op("(", k=1):
                return self.parse_function()
            parts = [self.ident()]
            while self.is_op(".") and self.is_ident(1):
                self.advance()
                parts.append(self.ident())
            if len(parts) == 1:
                return Col(None, parts[0])
            return Col(".".join(parts[:-1]), parts[-1])
        self.error("Expected expression")

    def parse_function(self):
        name_tok = self.advance()
        fname = name_tok.value.upper()
        if fname not in AGGREGATES:
            raise QueryError("Unsupported function: %s" % name_tok.value)
        self.expect_op("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.is_op("*"):
            if fname != "COUNT" or distinct:
                self.error("'*' is only allowed in COUNT(*)")
            self.advance()
            arg = None
        else:
            arg = self.parse_primary()
            if not isinstance(arg, Col):
                raise QueryError("Aggregate %s expects a column reference" % fname)
        self.expect_op(")")
        return Agg(fname, arg, distinct)


def parse_number_literal(text):
    if re.fullmatch(r"\d+", text):
        return int(text)
    return Decimal(text)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"[+-]?\d+")
_NUM_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def _has_leading_zero(s):
    s = s.lstrip("+-")
    return len(s) > 1 and s[0] == "0" and s[1].isdigit()


def infer_column(values):
    """Convert a list of raw strings (None for empty) into typed values."""
    non_null = [v for v in values if v is not None]
    if not non_null:
        return values
    if all(_INT_RE.fullmatch(v) and not _has_leading_zero(v) for v in non_null):
        return [None if v is None else int(v) for v in values]
    if all(_NUM_RE.fullmatch(v) and not _has_leading_zero(v) for v in non_null):
        try:
            return [None if v is None else Decimal(v) for v in values]
        except InvalidOperation:
            return values
    return values


_FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
_COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fn):
    """Return (base, fmt, compression) for a supported data file, else None."""
    low = fn.lower()
    comp = None
    for c in _COMPRESSIONS:
        if low.endswith(c):
            comp = c
            fn = fn[:-len(c)]
            low = low[:-len(c)]
            break
    for f in _FORMATS:
        if low.endswith(f) and len(fn) > len(f):
            return fn[:-len(f)], f, comp
    return None


def _open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_text(path, comp):
    with _open_binary(path, comp) as f:
        data = f.read()
    return data.decode("utf-8-sig")


def _raw_str(v):
    """Convert a value from a typed source into the raw string form used by CSV."""
    if v is None:
        return None
    if isinstance(v, float):
        if v != v:
            return None
        if v in (float("inf"), float("-inf")):
            return str(v)
        return repr(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, Decimal)):
        return str(v)
    if isinstance(v, str):
        return None if v.strip() == "" else v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (dict, list, tuple)):
        try:
            return json.dumps(v, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(v)
    return str(v)


def _read_delimited(path, comp, delim):
    text = _read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    raw_rows = []
    for rec in reader:
        if header is None:
            if not rec or all(not c.strip() for c in rec):
                continue
            header = [c.strip() for c in rec]
            continue
        if not rec:
            continue
        raw_rows.append(rec)
    if header is None or any(h == "" for h in header):
        raise QueryError("Invalid %s file (missing header): %s"
                         % ("CSV" if delim == "," else "TSV", path))
    ncols = len(header)
    rows = []
    for rec in raw_rows:
        row = []
        for i in range(ncols):
            v = rec[i] if i < len(rec) else ""
            row.append(None if v.strip() == "" else v)
        rows.append(row)
    return header, rows


def _records_to_table(records, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError("Invalid JSON data (expected objects): %s" % path)
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_raw_str(r.get(k)) for k in header] for r in records]
    return header, rows


def _columns_to_table(obj, path):
    header = list(obj.keys())
    cols = []
    for k in header:
        v = obj[k]
        if isinstance(v, dict):
            v = list(v.values())
        elif not isinstance(v, list):
            v = [v]
        cols.append(v)
    n = max((len(c) for c in cols), default=0)
    rows = [[_raw_str(c[i]) if i < len(c) else None for c in cols] for i in range(n)]
    return header, rows


def _read_json(path, comp, lines):
    text = _read_text(path, comp)
    try:
        if lines:
            records = []
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
            return _records_to_table(records, path)
        obj = json.loads(text)
    except ValueError as e:
        # Maybe a JSON-lines document stored with a .json suffix.
        if not lines:
            try:
                records = [json.loads(l) for l in text.splitlines() if l.strip()]
                return _records_to_table(records, path)
            except ValueError:
                pass
        raise QueryError("Invalid JSON file %s: %s" % (path, e))
    if isinstance(obj, list):
        return _records_to_table(obj, path)
    if isinstance(obj, dict):
        if (isinstance(obj.get("columns"), list) and isinstance(obj.get("data"), list)
                and set(obj.keys()) <= {"columns", "data", "index"}):
            cols = obj["columns"]
            rows = [[_raw_str(r[i]) if isinstance(r, list) and i < len(r) else None
                     for i in range(len(cols))] for r in obj["data"]]
            return [str(c) for c in cols], rows
        if obj and all(not isinstance(v, (list, dict)) for v in obj.values()):
            return _records_to_table([obj], path)
        return _columns_to_table(obj, path)
    raise QueryError("Invalid JSON data: %s" % path)


def _read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    try:
        if comp:
            with _open_binary(path, comp) as f:
                buf = io.BytesIO(f.read())
            tbl = pq.read_table(buf)
        else:
            tbl = pq.read_table(path)
    except Exception as e:  # pyarrow raises a variety of errors
        raise QueryError("Could not read parquet file %s: %s" % (path, e))
    header = [str(c) for c in tbl.column_names]
    # Drop pandas index columns that may have been serialized.
    keep = [i for i, h in enumerate(header) if not re.fullmatch(r"__index_level_\d+__", h)]
    cols = [tbl.column(i).to_pylist() for i in keep]
    header = [header[i] for i in keep]
    rows = [[_raw_str(c[r]) for c in cols] for r in range(tbl.num_rows)]
    return header, rows


def read_data_file(path, fmt, comp):
    try:
        if fmt == ".csv":
            return _read_delimited(path, comp, ",")
        if fmt == ".tsv":
            return _read_delimited(path, comp, "\t")
        if fmt == ".jsonl":
            return _read_json(path, comp, True)
        if fmt == ".json":
            return _read_json(path, comp, False)
        if fmt == ".parquet":
            return _read_parquet(path, comp)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    raise QueryError("Unsupported file format: %s" % path)


class Table:
    def __init__(self, name, path, fmt=".csv", comp=None, allow_empty=False):
        self.name = name
        self.sources = [(path, fmt, comp)] if path is not None else []
        self.allow_empty = allow_empty
        self._loaded = False
        self.columns = None
        self.rows = None

    @property
    def path(self):
        return self.sources[0][0]

    def add_source(self, path, fmt, comp):
        self.sources.append((path, fmt, comp))

    def load(self):
        if self._loaded:
            return
        header = None
        all_rows = []
        for path, fmt, comp in self.sources:
            if self.allow_empty and _is_empty_file(path, comp):
                continue
            h, rows = read_data_file(path, fmt, comp)
            if self.allow_empty and not h and not rows:
                continue
            if header is None:
                header = h
                header_set = set(h)
                if len(header_set) != len(h):
                    raise QueryError("Duplicate column names in %s" % path)
                first_path = path
            else:
                if h != header:
                    if set(h) != header_set or len(h) != len(header):
                        raise QueryError(
                            "Files for table '%s' have different columns: %s %s vs %s %s"
                            % (self.name, first_path, header, path, h))
                    pos = [h.index(c) for c in header]
                    rows = [[r[i] for i in pos] for r in rows]
            all_rows.extend(rows)
        if header is None:
            header = []
        ncols = len(header)
        cols = [[r[i] for r in all_rows] for i in range(ncols)]
        cols = [infer_column(c) for c in cols]
        self.columns = header
        self.rows = list(zip(*cols)) if all_rows else []
        self._loaded = True


def _is_empty_file(path, comp):
    """True if the (decompressed) file contains nothing but whitespace."""
    try:
        with _open_binary(path, comp) as f:
            data = f.read(1 << 16)
            while data:
                if data.strip():
                    return False
                data = f.read(1 << 16)
    except (OSError, EOFError):
        return False
    return True


def sharded_table(spec):
    """Build a Table from a '<name>=<glob>' specification."""
    if "=" not in spec:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    name, pattern = spec.split("=", 1)
    name = name.strip()
    pattern = pattern.strip()
    if not name or not pattern:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    table = Table(name, None, allow_empty=True)
    for p in paths:
        info = split_data_name(os.path.basename(p))
        if info is None:
            continue
        _, fmt, comp = info
        table.add_source(p, fmt, comp)
    return table


def table_name_for(rel_base):
    parts = re.split(r"[\\/]+", rel_base)
    return ".".join(p.replace(".", "_") for p in parts if p)


_FMT_ORDER = {f: i for i, f in enumerate((".csv", ".tsv", ".json", ".jsonl", ".parquet"))}


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    found = []
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_data_name(fn)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, fn)
            rel_dir = os.path.relpath(root, data_dir)
            rel_base = base if rel_dir == "." else os.path.join(rel_dir, base)
            name = table_name_for(rel_base)
            found.append((name, full, fmt, comp))
    # Deterministic ordering: a table's files are concatenated in alphabetical
    # order of file name.
    found.sort(key=lambda t: (t[0].lower(), os.path.basename(t[1]), t[1]))
    tables = {}
    for name, full, fmt, comp in found:
        key = name.lower()
        if key in tables:
            tables[key].add_source(full, fmt, comp)
        else:
            tables[key] = Table(name, full, fmt, comp)
    return tables


# ---------------------------------------------------------------------------
# Value semantics
# ---------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def _to_num(s):
    try:
        if _NUM_RE.fullmatch(s.strip()):
            return Decimal(s.strip())
    except InvalidOperation:
        pass
    return None


def compare(a, b):
    """Three-way comparison of two non-null values."""
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = (int(a) if isinstance(a, bool) else a), (int(b) if isinstance(b, bool) else b)
    if _is_num(a) and _is_num(b):
        return (a > b) - (a < b)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    # mixed: try numeric coercion of the string side
    if _is_num(a):
        nb = _to_num(b)
        if nb is not None:
            return (a > nb) - (a < nb)
        a = fmt_value(a)
    else:
        na = _to_num(a)
        if na is not None:
            return (na > b) - (na < b)
        b = fmt_value(b)
    return (a > b) - (a < b)


def sql_cmp(op, a, b):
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


_like_cache = {}


def like_regex(pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        i = 0
        while i < len(pattern):
            ch = pattern[i]
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
            i += 1
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx


def fmt_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = str(v)
        if "E" in s or "e" in s:
            s = format(v, "f")
        return s
    return str(v)


def norm_key(v):
    """Normalize a value for hashing (grouping / joins / distinct)."""
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, bool):
        return ("b", v)
    if _is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else v)
    return ("z", None)


def join_key(v):
    if isinstance(v, str):
        n = _to_num(v)
        if n is not None:
            return ("n", n.normalize())
        return ("s", v)
    if _is_num(v):
        return ("n", Decimal(v).normalize())
    return ("o", v)


# ---------------------------------------------------------------------------
# Scope / compilation
# ---------------------------------------------------------------------------

class Binding:
    def __init__(self, alias, table, offset):
        self.alias = alias
        self.table = table
        self.offset = offset

    def matches(self, qualifier):
        q = qualifier.lower()
        if self.alias is not None:
            return self.alias.lower() == q
        tn = self.table.name.lower()
        return tn == q or tn.split(".")[-1] == q


class Scope:
    def __init__(self):
        self.bindings = []
        self.width = 0

    def add(self, alias, table):
        b = Binding(alias, table, self.width)
        self.bindings.append(b)
        self.width += len(table.columns)
        return b

    def resolve(self, col):
        matches = []
        bindings = self.bindings
        if col.qualifier is not None:
            bindings = [b for b in self.bindings if b.matches(col.qualifier)]
            if not bindings:
                raise QueryError("Unknown table or alias: %s" % col.qualifier)
        name = col.name.lower()
        for b in bindings:
            for i, c in enumerate(b.table.columns):
                if c.lower() == name:
                    matches.append(b.offset + i)
                    break
        if not matches:
            full = col.name if col.qualifier is None else "%s.%s" % (col.qualifier, col.name)
            raise QueryError("Unknown column: %s" % full)
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % col.name)
        return matches[0]

    def column_name(self, idx):
        for b in self.bindings:
            if b.offset <= idx < b.offset + len(b.table.columns):
                return b.table.columns[idx - b.offset]
        raise AssertionError


def compile_row(expr, scope, context):
    """Compile an expression evaluated against a single row tuple."""
    if isinstance(expr, Agg):
        raise QueryError("Aggregate functions are not allowed in %s" % context)
    return _compile(expr, lambda e: compile_row(e, scope, context), scope, row_mode=True)


def compile_group(expr, scope, group_idx, context):
    """Compile an expression evaluated against a list of rows (a group)."""
    if isinstance(expr, Agg):
        return compile_agg(expr, scope)
    if isinstance(expr, Col):
        idx = scope.resolve(expr)
        if idx not in group_idx:
            full = expr.name if expr.qualifier is None else "%s.%s" % (expr.qualifier, expr.name)
            raise QueryError("Column %s must appear in the GROUP BY clause or be used in an aggregate function (%s)"
                             % (full, context))
        return lambda rows: rows[0][idx] if rows else None
    return _compile(expr, lambda e: compile_group(e, scope, group_idx, context), scope, row_mode=False)


def compile_agg(expr, scope):
    func = expr.func
    if expr.arg is None:
        return lambda rows: len(rows)
    if contains_agg(expr.arg):
        raise QueryError("Nested aggregate functions are not allowed")
    idx = scope.resolve(expr.arg)
    distinct = expr.distinct

    def values(rows):
        vals = [r[idx] for r in rows if r[idx] is not None]
        if distinct:
            seen = set()
            out = []
            for v in vals:
                k = norm_key(v)
                if k not in seen:
                    seen.add(k)
                    out.append(v)
            vals = out
        return vals

    if func == "COUNT":
        return lambda rows: len(values(rows))
    if func == "SUM":
        def f(rows):
            vals = values(rows)
            if not vals:
                return None
            total = 0
            for v in vals:
                if isinstance(v, str):
                    n = _to_num(v)
                    if n is None:
                        raise QueryError("SUM requires a numeric column")
                    v = n
                total += v
            if isinstance(total, Decimal):
                total = total.normalize()
                if total == total.to_integral_value():
                    total = int(total)
            return total
        return f
    if func in ("MIN", "MAX"):
        sign = -1 if func == "MIN" else 1

        def f(rows):
            best = None
            for v in values(rows):
                if best is None or compare(v, best) * sign > 0:
                    best = v
            return best
        return f
    raise QueryError("Unsupported aggregate: %s" % func)


def _compile(expr, sub, scope, row_mode):
    if isinstance(expr, Lit):
        v = expr.value
        return lambda r: v
    if isinstance(expr, Col):
        idx = scope.resolve(expr)
        return lambda r: r[idx]
    if isinstance(expr, Cmp):
        lf, rf, op = sub(expr.left), sub(expr.right), expr.op
        return lambda r: sql_cmp(op, lf(r), rf(r))
    if isinstance(expr, Logic):
        fs = [sub(a) for a in expr.args]
        if expr.op == "AND":
            def f(r):
                res = True
                for g in fs:
                    v = g(r)
                    if v is False:
                        return False
                    if v is None:
                        res = None
                return res
        else:
            def f(r):
                res = False
                for g in fs:
                    v = g(r)
                    if v is True:
                        return True
                    if v is None:
                        res = None
                return res
        return f
    if isinstance(expr, Not):
        g = sub(expr.arg)

        def f(r):
            v = g(r)
            return None if v is None else not v
        return f
    if isinstance(expr, Like):
        g, p, neg = sub(expr.arg), sub(expr.pattern), expr.negated

        def f(r):
            v, pat = g(r), p(r)
            if v is None or pat is None:
                return None
            m = like_regex(fmt_value(pat)).fullmatch(fmt_value(v)) is not None
            return m != neg
        return f
    if isinstance(expr, IsNull):
        g, neg = sub(expr.arg), expr.negated
        return lambda r: (g(r) is None) != neg
    if isinstance(expr, InList):
        g, items, neg = sub(expr.arg), [sub(i) for i in expr.items], expr.negated

        def f(r):
            v = g(r)
            if v is None:
                return None
            saw_null = False
            for it in items:
                res = sql_cmp("=", v, it(r))
                if res is True:
                    return not neg
                if res is None:
                    saw_null = True
            return None if saw_null else neg
        return f
    if isinstance(expr, Between):
        g, lo, hi, neg = sub(expr.arg), sub(expr.low), sub(expr.high), expr.negated

        def f(r):
            v = g(r)
            a, b = sql_cmp(">=", v, lo(r)), sql_cmp("<=", v, hi(r))
            if a is False or b is False:
                res = False
            elif a is None or b is None:
                return None
            else:
                res = True
            return res != neg
        return f
    raise QueryError("Unsupported expression")


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def get_table(tables, ref):
    t = tables.get(ref.name.lower())
    if t is None:
        alt = ref.name.lower().replace(".", "_")
        t = tables.get(alt)
    if t is None:
        raise QueryError("Unknown table: %s" % ref.name)
    t.load()
    return t


def _split_and(expr):
    if isinstance(expr, Logic) and expr.op == "AND":
        out = []
        for a in expr.args:
            out.extend(_split_and(a))
        return out
    return [expr]


def _cols_in(expr):
    return [e for e in walk(expr) if isinstance(e, Col)]


def do_join(left_rows, left_width, right_rows, right_width, kind, on, scope):
    null_left = (None,) * left_width
    null_right = (None,) * right_width
    if on is None:
        return [l + r for l in left_rows for r in right_rows]
    cond = compile_row(on, scope, "JOIN ON")

    # try to extract equi-join keys for a hash join
    left_keys, right_keys = [], []
    hashable = True
    for part in _split_and(on):
        if not (isinstance(part, Cmp) and part.op == "="):
            hashable = False
            break
        sides = []
        for side in (part.left, part.right):
            cols = _cols_in(side)
            if not cols or not isinstance(side, Col):
                sides.append(None)
                continue
            idx = scope.resolve(side)
            sides.append(idx)
        if None in sides:
            hashable = False
            break
        a, b = sides
        if a < left_width <= b:
            left_keys.append(a)
            right_keys.append(b - left_width)
        elif b < left_width <= a:
            left_keys.append(b)
            right_keys.append(a - left_width)
        else:
            hashable = False
            break

    result = []
    if hashable and left_keys:
        def keyof(row, idxs):
            vals = []
            for i in idxs:
                v = row[i]
                if v is None:
                    return None
                vals.append(join_key(v))
            return tuple(vals)

        if kind == "RIGHT":
            index = {}
            for li, l in enumerate(left_rows):
                k = keyof(l, left_keys)
                if k is not None:
                    index.setdefault(k, []).append(l)
            for r in right_rows:
                k = keyof(r, right_keys)
                matches = index.get(k, []) if k is not None else []
                if matches:
                    for l in matches:
                        result.append(l + r)
                else:
                    result.append(null_left + r)
            return result
        index = {}
        for ri, r in enumerate(right_rows):
            k = keyof(r, right_keys)
            if k is not None:
                index.setdefault(k, []).append((ri, r))
        matched_right = set()
        for l in left_rows:
            k = keyof(l, left_keys)
            matches = index.get(k, []) if k is not None else []
            if matches:
                for ri, r in matches:
                    result.append(l + r)
                    matched_right.add(ri)
            elif kind in ("LEFT", "FULL"):
                result.append(l + null_right)
        if kind == "FULL":
            for ri, r in enumerate(right_rows):
                if ri not in matched_right:
                    result.append(null_left + r)
        return result

    # nested-loop join
    if kind == "RIGHT":
        for r in right_rows:
            found = False
            for l in left_rows:
                if cond(l + r) is True:
                    result.append(l + r)
                    found = True
            if not found:
                result.append(null_left + r)
        return result
    matched_right = set()
    for l in left_rows:
        found = False
        for ri, r in enumerate(right_rows):
            if cond(l + r) is True:
                result.append(l + r)
                matched_right.add(ri)
                found = True
        if not found and kind in ("LEFT", "FULL"):
            result.append(l + null_right)
    if kind == "FULL":
        for ri, r in enumerate(right_rows):
            if ri not in matched_right:
                result.append(null_left + r)
    return result


def make_sort_cmp(directions):
    """directions: list of (desc, nulls_first)."""
    def cmp(a, b):
        for (desc, nulls_first), x, y in zip(directions, a, b):
            if x is None and y is None:
                continue
            if x is None or y is None:
                nf = False if nulls_first is None else nulls_first
                if x is None:
                    return -1 if nf else 1
                return 1 if nf else -1
            c = compare(x, y)
            if c:
                return -c if desc else c
        return 0
    return cmp


def execute(query, tables):
    scope = Scope()
    base = get_table(tables, query.table)
    scope.add(query.table.alias, base)
    rows = list(base.rows)

    for j in query.joins:
        t = get_table(tables, j.table)
        left_width = scope.width
        scope.add(j.table.alias, t)
        rows = do_join(rows, left_width, t.rows, len(t.columns), j.kind, j.on, scope)

    if query.where is not None:
        pred = compile_row(query.where, scope, "WHERE")
        rows = [r for r in rows if pred(r) is True]

    # Expand select list
    out_exprs = []  # list of (expr, name)
    for item in query.items:
        if isinstance(item.expr, Star):
            bindings = scope.bindings
            if item.expr.qualifier is not None:
                bindings = [b for b in scope.bindings if b.matches(item.expr.qualifier)]
                if not bindings:
                    raise QueryError("Unknown table or alias: %s" % item.expr.qualifier)
            for b in bindings:
                for i, c in enumerate(b.table.columns):
                    out_exprs.append((Col(None, c), c, b.offset + i))
        else:
            if item.alias is not None:
                name = item.alias
            elif isinstance(item.expr, Col):
                name = item.expr.name
            else:
                name = item.text
            out_exprs.append((item.expr, name, None))

    out_names = [n for _, n, _ in out_exprs]

    def idx_expr(i):
        return lambda r: r[i]

    is_grouped = bool(query.group_by) or query.having is not None or any(
        e is not None and not isinstance(e, Col) and contains_agg(e) for e, _, _ in out_exprs
    ) or any(contains_agg(o.expr) for o in query.order_by)

    # ORDER BY: map to output column index or expression
    def order_target(o):
        e = o.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if 1 <= e.value <= len(out_names):
                return ("out", e.value - 1)
            raise QueryError("ORDER BY position %d is out of range" % e.value)
        if isinstance(e, Col) and e.qualifier is None:
            hits = [i for i, n in enumerate(out_names) if n.lower() == e.name.lower()]
            if len(hits) == 1:
                return ("out", hits[0])
        return ("expr", e)

    order_targets = [order_target(o) for o in query.order_by]
    directions = [(o.desc, o.nulls_first) for o in query.order_by]

    results = []  # list of (output_tuple, sort_key_tuple)
    if is_grouped:
        group_idx = []
        for g in query.group_by:
            if contains_agg(g):
                raise QueryError("Aggregate functions are not allowed in GROUP BY")
            if not isinstance(g, Col):
                raise QueryError("GROUP BY supports column references only")
            try:
                group_idx.append(scope.resolve(g))
            except QueryError:
                # allow grouping by a select alias that refers to a column
                hits = [ex for ex, n, _ in out_exprs if g.qualifier is None and n.lower() == g.name.lower()
                        and isinstance(ex, Col)]
                if len(hits) != 1:
                    raise
                group_idx.append(scope.resolve(hits[0]))
        gset = set(group_idx)
        sel_fns = []
        for e, name, direct in out_exprs:
            if direct is not None:
                if direct not in gset:
                    raise QueryError("Column %s must appear in the GROUP BY clause or be used in an aggregate function"
                                     % name)
                sel_fns.append((lambda i: (lambda rows: rows[0][i] if rows else None))(direct))
            else:
                sel_fns.append(compile_group(e, scope, gset, "SELECT"))
        having = compile_group(query.having, scope, gset, "HAVING") if query.having is not None else None
        ord_fns = []
        for kind, t in order_targets:
            if kind == "out":
                ord_fns.append(("out", t))
            else:
                ord_fns.append(("fn", compile_group(t, scope, gset, "ORDER BY")))

        groups = {}
        order = []
        if query.group_by:
            for r in rows:
                k = tuple(norm_key(r[i]) for i in group_idx)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order.append(k)
                g.append(r)
            group_list = [groups[k] for k in order]
            if not query.order_by:
                cmpf = make_sort_cmp([(False, None)] * len(group_idx))
                group_list.sort(key=functools.cmp_to_key(
                    lambda a, b: cmpf(tuple(a[0][i] for i in group_idx), tuple(b[0][i] for i in group_idx))))
        else:
            group_list = [rows]
        for g in group_list:
            if having is not None and having(g) is not True:
                continue
            out = tuple(f(g) for f in sel_fns)
            key = tuple(out[t] if kind == "out" else t(g) for kind, t in ord_fns)
            results.append((out, key))
    else:
        sel_fns = []
        for e, name, direct in out_exprs:
            if direct is not None:
                sel_fns.append(idx_expr(direct))
            else:
                sel_fns.append(compile_row(e, scope, "SELECT"))
        ord_fns = []
        for kind, t in order_targets:
            if kind == "out":
                ord_fns.append(("out", t))
            else:
                ord_fns.append(("fn", compile_row(t, scope, "ORDER BY")))
        for r in rows:
            out = tuple(f(r) for f in sel_fns)
            key = tuple(out[t] if kind == "out" else t(r) for kind, t in ord_fns)
            results.append((out, key))

    if query.distinct:
        seen = set()
        deduped = []
        for out, key in results:
            k = tuple(norm_key(v) for v in out)
            if k not in seen:
                seen.add(k)
                deduped.append((out, key))
        results = deduped

    if query.order_by:
        cmpf = make_sort_cmp(directions)
        results.sort(key=functools.cmp_to_key(lambda a, b: cmpf(a[1], b[1])))

    out_rows = [o for o, _ in results]
    if query.offset:
        out_rows = out_rows[query.offset:]
    if query.limit is not None:
        out_rows = out_rows[:query.limit]
    return out_names, out_rows


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def cell(v):
        s = "NULL" if v is None else fmt_value(v)
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    header = [n.replace("|", "\\|") for n in names]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max(1, len(h)) for h in header]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Merge files matching a glob into one table: <table>=<glob>")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        tables = discover_tables(args.data) if args.data is not None else {}
        for spec in args.sharded:
            t = sharded_table(spec)
            tables[t.name.lower()] = t
        names, rows = execute(query, tables)
        print(to_markdown(names, rows))
        if args.out:
            try:
                write_csv(args.out, names, rows)
            except OSError as e:
                raise QueryError("Could not write output file: %s" % e)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except RecursionError:
        print("Error: query is too deeply nested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
