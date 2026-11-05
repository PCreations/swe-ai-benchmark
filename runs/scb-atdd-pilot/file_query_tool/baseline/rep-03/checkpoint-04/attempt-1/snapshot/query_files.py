#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally gz/bz2 compressed)."""
import argparse
import glob
import bz2
import csv
import gzip
import io
import json
import math
import os
import re
import sys
from decimal import Context, Decimal, InvalidOperation


AVG_CONTEXT = Context(prec=15)


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """Errors in the WINDOW_ERROR group (exit code 3)."""
    exit_code = 3
    group = "WINDOW_ERROR"

    def __init__(self, kind, msg):
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))
        self.kind = kind


INVALID_WINDOW_SPEC = "INVALID_WINDOW_SPEC"
FRAME_ERROR = "FRAME_ERROR"
NESTED_WINDOW_ERROR = "NESTED_WINDOW_ERROR"


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "FROM", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "LIMIT",
    "OFFSET", "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "ON",
    "AS", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN", "ASC", "DESC",
    "DISTINCT", "ALL", "TRUE", "FALSE",
}

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<num>\d+(?:\.\d+)?|\.\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<qident>"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\])
  | (?P<str>'(?:[^']|'')*')
  | (?P<op><>|!=|<=|>=|=|<|>|\(|\)|,|\.|\*|;|-|\+)
""", re.VERBOSE | re.DOTALL)


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
    pos = 0
    n = len(sql)
    while pos < n:
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError("Unexpected character %r at position %d" % (sql[pos], pos))
        kind = m.lastgroup
        text = m.group(kind)
        start, pos = m.start(), m.end()
        if kind == "ws":
            continue
        if kind == "num":
            value = Decimal(text) if "." in text else int(text)
            toks.append(Tok("num", value, start, pos))
        elif kind == "ident":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), start, pos))
            else:
                toks.append(Tok("ident", text, start, pos))
        elif kind == "qident":
            q = text[0]
            if q == "[":
                val = text[1:-1]
            else:
                val = text[1:-1].replace(q + q, q)
            toks.append(Tok("ident", val, start, pos))
        elif kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), start, pos))
        else:
            toks.append(Tok("op", "!=" if text == "<>" else text, start, pos))
    toks.append(Tok("eof", None, n, n))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Node:
    text = ""


class Col(Node):
    def __init__(self, parts):
        self.parts = parts


class ColIdx(Node):
    def __init__(self, idx, name):
        self.idx = idx
        self.name = name


class Lit(Node):
    def __init__(self, value):
        self.value = value


class Agg(Node):
    def __init__(self, func, arg, distinct):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct


class Star(Node):
    def __init__(self, qual):
        self.qual = qual


class BoolOp(Node):
    def __init__(self, op, items):
        self.op = op
        self.items = items


class Not(Node):
    def __init__(self, e):
        self.e = e


class Cmp(Node):
    def __init__(self, op, l, r):
        self.op = op
        self.l = l
        self.r = r


class Like(Node):
    def __init__(self, e, pat, neg):
        self.e = e
        self.pat = pat
        self.neg = neg


class IsNull(Node):
    def __init__(self, e, neg):
        self.e = e
        self.neg = neg


class InList(Node):
    def __init__(self, e, items, neg):
        self.e = e
        self.items = items
        self.neg = neg


class OutRef(Node):
    """Reference to an output (select-list) column, used by ORDER BY."""

    def __init__(self, idx):
        self.idx = idx


class WinFunc(Node):
    def __init__(self, func, arg, distinct, partition, order, frame):
        self.func = func
        self.arg = arg  # None means '*' (or no argument for ranking functions)
        self.distinct = distinct
        self.partition = partition  # list of exprs
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, (start_kind, n), (end_kind, n))
        self.cur = None


AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias)
        self.from_table = None  # (name, alias)
        self.joins = []  # (kind, (name, alias), on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    # helpers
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

    def accept_kw(self, *kws):
        if self.is_kw(*kws):
            return self.next()
        return None

    def accept_op(self, *ops):
        if self.is_op(*ops):
            return self.next()
        return None

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            self.error("Expected %s" % kw)
        return self.next()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error("Expected '%s'" % op)
        return self.next()

    def error(self, msg):
        t = self.peek()
        if t.kind == "eof":
            where = "end of query"
        else:
            where = "%r" % self.sql[t.start:t.end]
        raise QueryError("Syntax error: %s near %s" % (msg, where))

    def ident(self):
        t = self.peek()
        if t.kind != "ident":
            self.error("Expected identifier")
        self.next()
        return t.value

    # statement
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select.append(self.select_item())
        while self.accept_op(","):
            q.select.append(self.select_item())
        self.expect_kw("FROM")
        q.from_table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER") and self.is_kw("JOIN", k=1):
                kind = "INNER"
                self.next()
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            elif self.is_kw("CROSS"):
                kind = "CROSS"
                self.next()
            else:
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.expr()
            q.joins.append((kind, tref, on))
        if self.accept_kw("WHERE"):
            q.where = self.expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
        if self.accept_kw("HAVING"):
            q.having = self.expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind != "num" or not isinstance(t.value, int):
            self.error("%s requires a non-negative integer" % what)
        self.next()
        return t.value

    def table_ref(self):
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.ident()
        return (".".join(parts), alias)

    def select_item(self):
        if self.is_op("*"):
            self.next()
            return (Star(None), None)
        # qualifier.*
        j = 0
        parts = []
        while self.peek(j).kind == "ident" and self.is_op(".", k=j + 1):
            parts.append(self.peek(j).value)
            j += 2
        if parts and self.is_op("*", k=j):
            self.i += j + 1
            return (Star(".".join(parts)), None)
        e = self.expr()
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("ident", "str"):
                self.next()
                alias = t.value
            else:
                self.error("Expected alias")
        elif self.peek().kind in ("ident", "str"):
            alias = self.next().value
        return (e, alias)

    def order_item(self):
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (e, desc)

    # expressions
    def expr(self):
        return self.or_expr()

    def _wrap(self, node, start_tok):
        node.text = self.sql[start_tok.start:self.toks[self.i - 1].end]
        return node

    def or_expr(self):
        st = self.peek()
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        if len(items) == 1:
            return items[0]
        return self._wrap(BoolOp("OR", items), st)

    def and_expr(self):
        st = self.peek()
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        if len(items) == 1:
            return items[0]
        return self._wrap(BoolOp("AND", items), st)

    def not_expr(self):
        st = self.peek()
        if self.accept_kw("NOT"):
            return self._wrap(Not(self.not_expr()), st)
        return self.predicate()

    def predicate(self):
        st = self.peek()
        left = self.operand()
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.next().value
            right = self.operand()
            return self._wrap(Cmp(op, left, right), st)
        neg = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", k=1):
            self.next()
            neg = True
        if self.accept_kw("LIKE"):
            pat = self.operand()
            return self._wrap(Like(left, pat, neg), st)
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.operand()]
            while self.accept_op(","):
                items.append(self.operand())
            self.expect_op(")")
            return self._wrap(InList(left, items, neg), st)
        if self.accept_kw("IS"):
            n = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return self._wrap(IsNull(left, n), st)
        return left

    def operand(self):
        st = self.peek()
        t = st
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "op" and t.value in ("-", "+"):
            self.next()
            n = self.peek()
            if n.kind != "num":
                self.error("Expected number")
            self.next()
            v = -n.value if t.value == "-" else n.value
            return self._wrap(Lit(v), st)
        if t.kind == "num":
            self.next()
            return self._wrap(Lit(t.value), st)
        if t.kind == "str":
            self.next()
            return self._wrap(Lit(t.value), st)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return self._wrap(Lit(None), st)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.next()
            return self._wrap(Lit(t.value == "TRUE"), st)
        if t.kind == "ident":
            if self.is_op("(", k=1):
                return self.function_call(st)
            return self.column_ref()
        self.error("Unexpected token")

    def function_call(self, st):
        t = st
        fname = t.value.upper()
        if fname not in AGG_FUNCS and fname not in RANK_FUNCS:
            self.error("Unsupported function %s" % t.value)
        self.next()
        self.next()
        if fname in RANK_FUNCS:
            if not self.is_op(")"):
                raise WindowError(INVALID_WINDOW_SPEC, "%s() takes no arguments" % fname)
            self.next()
            if not self.is_over():
                raise WindowError(INVALID_WINDOW_SPEC, "%s() requires an OVER clause" % fname)
            part, order, frame = self.window_spec()
            return self._wrap(WinFunc(fname, None, False, part, order, frame), st)
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.is_op("*"):
            if fname != "COUNT" or distinct:
                self.error("'*' only allowed in COUNT(*)")
            self.next()
            arg = None
        else:
            arg = self.expr()
        self.expect_op(")")
        if self.is_over():
            if arg is not None and contains_win(arg):
                raise WindowError(NESTED_WINDOW_ERROR,
                                  "Window functions cannot be nested inside window functions")
            part, order, frame = self.window_spec()
            return self._wrap(WinFunc(fname, arg, distinct, part, order, frame), st)
        if arg is not None and contains_win(arg):
            raise WindowError(NESTED_WINDOW_ERROR,
                              "Window functions cannot be nested inside aggregate functions")
        if arg is not None and not isinstance(arg, Col):
            raise QueryError("Syntax error: aggregate arguments must be column references "
                             "in '%s'" % self.sql[st.start:self.toks[self.i - 1].end])
        return self._wrap(Agg(fname, arg, distinct), st)

    def is_word(self, *words, k=0):
        t = self.peek(k)
        return t.kind in ("ident", "kw") and isinstance(t.value, str) and \
            t.value.upper() in words and not self.sql[t.start:t.end].startswith(('"', '`', '['))

    def is_over(self):
        if not self.is_word("OVER"):
            return False
        if self.is_op("(", k=1):
            return True
        if self.peek(1).kind == "ident":
            raise WindowError(INVALID_WINDOW_SPEC, "Named windows are not supported")
        return False

    def window_spec(self):
        self.next()  # OVER
        try:
            self.expect_op("(")
            part = []
            order = []
            frame = None
            if self.is_word("PARTITION"):
                self.next()
                self.expect_kw("BY")
                part.append(self.expr())
                while self.accept_op(","):
                    part.append(self.expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
            if self.is_word("ROWS", "RANGE"):
                frame = self.frame_clause()
            if not self.is_op(")"):
                self.error("Expected ')' to close window specification")
            self.next()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError(INVALID_WINDOW_SPEC, "Invalid window specification: %s" % e)
        for x in part + [o for o, _ in order]:
            if contains_win(x):
                raise WindowError(NESTED_WINDOW_ERROR,
                                  "Window functions cannot be nested inside window specifications")
        return part, order, frame

    def frame_clause(self):
        mode = self.next().value.upper()
        try:
            if self.is_word("BETWEEN"):
                self.next()
                start = self.frame_bound()
                self.expect_kw("AND")
                end = self.frame_bound()
            else:
                start = self.frame_bound()
                end = ("CURRENT", 0)
                if start[0] in ("FOLLOWING", "UNBOUNDED_FOLLOWING"):
                    raise WindowError(FRAME_ERROR, "Frame start cannot be FOLLOWING without BETWEEN")
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError(FRAME_ERROR, "Invalid frame clause: %s" % e)
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError(FRAME_ERROR, "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError(FRAME_ERROR, "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError(FRAME_ERROR, "Frame start cannot come after frame end")
        return (mode, start, end)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.next()
            if self.is_word("PRECEDING"):
                self.next()
                return ("UNBOUNDED_PRECEDING", None)
            if self.is_word("FOLLOWING"):
                self.next()
                return ("UNBOUNDED_FOLLOWING", None)
            self.error("Expected PRECEDING or FOLLOWING")
        if self.is_word("CURRENT"):
            self.next()
            if not self.is_word("ROW"):
                self.error("Expected ROW")
            self.next()
            return ("CURRENT", 0)
        t = self.peek()
        if t.kind == "op" and t.value == "-":
            raise WindowError(FRAME_ERROR, "Frame offset must not be negative")
        if t.kind != "num":
            self.error("Expected frame bound")
        self.next()
        if self.is_word("PRECEDING"):
            self.next()
            return ("PRECEDING", t.value)
        if self.is_word("FOLLOWING"):
            self.next()
            return ("FOLLOWING", t.value)
        self.error("Expected PRECEDING or FOLLOWING")

    def column_ref(self):
        st = self.peek()
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        return self._wrap(Col(parts), st)


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)$")

FORMATS = {"csv": "csv", "tsv": "tsv", "json": "json", "jsonl": "jsonl",
           "ndjson": "jsonl", "parquet": "parquet", "pq": "parquet"}
COMPRESSIONS = {"gz": "gz", "gzip": "gz", "bz2": "bz2", "bz": "bz2"}


def split_data_filename(fn):
    """Return (base, format, compression) or None if not a supported file."""
    parts = fn.split(".")
    if len(parts) < 2:
        return None
    comp = None
    if parts[-1].lower() in COMPRESSIONS and len(parts) >= 3:
        comp = COMPRESSIONS[parts[-1].lower()]
        parts = parts[:-1]
    fmt_ = FORMATS.get(parts[-1].lower())
    if fmt_ is None:
        return None
    base = ".".join(parts[:-1])
    if not base:
        return None
    return base, fmt_, comp


def discover_tables(root):
    tables = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            base, fmt_, comp = info
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(os.path.join(dirpath, base), root)
            parts = [p.replace(".", "_") for p in rel.split(os.sep)]
            name = ".".join(parts)
            tables.setdefault(name, []).append((full, fmt_, comp))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def open_text(path, comp):
    return io.TextIOWrapper(open_binary(path, comp), encoding="utf-8-sig", newline="")


class TextCell(str):
    """Marker for values read from text formats (subject to type inference)."""
    __slots__ = ()


def read_delimited(name, path, comp, delim):
    with open_text(path, comp) as f:
        reader = csv.reader(f, delimiter=delim)
        header = None
        for row in reader:
            if row and any(c.strip() for c in row):
                header = row
                break
        if header is None:
            raise QueryError("Invalid file for table '%s': missing header (%s)" % (name, path))
        header = [h.strip() for h in header]
        ncol = len(header)
        rows = []
        for row in reader:
            if not row:
                continue
            if len(row) < ncol:
                row = row + [""] * (ncol - len(row))
            elif len(row) > ncol:
                row = row[:ncol]
            rows.append([None if v == "" else TextCell(v) for v in row])
    return header, rows


def norm_value(v):
    """Normalise a natively typed value (JSON / Parquet) to the engine's types."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return None if v == "" else v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def records_to_table(records, name, path):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON for table '%s': expected objects (%s)" % (name, path))
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[norm_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def json_to_table(data, name, path):
    if isinstance(data, list):
        if all(isinstance(r, dict) for r in data):
            return records_to_table(data, name, path)
        raise QueryError("Invalid JSON for table '%s': unsupported layout (%s)" % (name, path))
    if isinstance(data, dict):
        # pandas orient="split"
        if "columns" in data and "data" in data and isinstance(data["columns"], list) \
                and isinstance(data["data"], list):
            cols = [str(c) for c in data["columns"]]
            rows = []
            for r in data["data"]:
                if not isinstance(r, list):
                    raise QueryError("Invalid JSON for table '%s' (%s)" % (name, path))
                r = list(r) + [None] * (len(cols) - len(r))
                rows.append([norm_value(v) for v in r[:len(cols)]])
            return cols, rows
        if not data:
            return [], []
        vals = list(data.values())
        cols = [str(k) for k in data.keys()]
        if all(isinstance(v, list) for v in vals):
            n = max(len(v) for v in vals)
            rows = [[norm_value(v[i]) if i < len(v) else None for v in vals]
                    for i in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas orient="columns": {col: {rowkey: value}}
            keys = []
            kseen = set()
            for v in vals:
                for k in v:
                    if k not in kseen:
                        kseen.add(k)
                        keys.append(k)
            rows = [[norm_value(v.get(k)) for v in vals] for k in keys]
            return cols, rows
        # single record
        return records_to_table([data], name, path)
    raise QueryError("Invalid JSON for table '%s': unsupported layout (%s)" % (name, path))


def read_json(name, path, comp):
    with open_text(path, comp) as f:
        text = f.read()
    try:
        data = json.loads(text, parse_float=Decimal)
    except ValueError:
        # maybe it is actually JSON lines
        try:
            return read_jsonl_text(name, path, text)
        except QueryError:
            raise QueryError("Invalid JSON file for table '%s' (%s)" % (name, path))
    return json_to_table(data, name, path)


def read_jsonl_text(name, path, text):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s:
            continue
        try:
            rec = json.loads(s, parse_float=Decimal)
        except ValueError:
            raise QueryError("Invalid JSON on line %d of %s (table '%s')" % (ln, path, name))
        records.append(rec)
    return records_to_table(records, name, path)


def read_jsonl(name, path, comp):
    with open_text(path, comp) as f:
        text = f.read()
    return read_jsonl_text(name, path, text)


INDEX_COL_RE = re.compile(r"^__index_level_\d+__$")


def read_parquet(name, path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with open_binary(path, comp) as f:
            data = f.read()
        tbl = pq.read_table(io.BytesIO(data), use_threads=False)
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Invalid Parquet file for table '%s' (%s): %s" % (name, path, e))
    cols = [c for c in tbl.column_names if not INDEX_COL_RE.match(c)]
    columns = [tbl.column(c).to_pylist() for c in cols]
    n = tbl.num_rows
    rows = [[norm_value(col[i]) for col in columns] for i in range(n)]
    return cols, rows


def read_file(name, path, fmt_, comp):
    if fmt_ == "csv":
        return read_delimited(name, path, comp, ",")
    if fmt_ == "tsv":
        return read_delimited(name, path, comp, "\t")
    if fmt_ == "json":
        return read_json(name, path, comp)
    if fmt_ == "jsonl":
        return read_jsonl(name, path, comp)
    if fmt_ == "parquet":
        return read_parquet(name, path, comp)
    raise QueryError("Unsupported file format '%s'" % fmt_)


def file_is_blank(path, comp):
    """True if the (decompressed) file contains only whitespace."""
    try:
        with open_binary(path, comp) as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    return True
                if chunk.strip(b" \t\r\n\xef\xbb\xbf"):
                    return False
    except (OSError, EOFError):
        return False


def load_table(name, files, sharded=False):
    header = None
    first_path = None
    raw = []
    for path, fmt_, comp in files:
        if sharded and fmt_ != "parquet" and file_is_blank(path, comp):
            continue
        try:
            cols, rows = read_file(name, path, fmt_, comp)
        except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
            raise QueryError("Could not read file '%s' for table '%s': %s" % (path, name, e))
        cols = [str(c) for c in cols]
        if sharded and not cols and not rows:
            continue
        if header is None:
            header, first_path = cols, path
        elif cols != header:
            if sharded and len(cols) == len(header) and set(cols) == set(header):
                idx = [cols.index(c) for c in header]
                rows = [[r[i] for i in idx] for r in rows]
            else:
                raise QueryError(
                    "Files for table '%s' have different columns: '%s' has [%s] but '%s' has [%s]"
                    % (name, first_path, ", ".join(header), path, ", ".join(cols)))
        raw.extend(rows)
    if header is None:
        return Table(name, [], [])
    ncol = len(header)
    # infer per-column types for values coming from text formats
    for ci in range(ncol):
        text_vals = [r[ci] for r in raw if isinstance(r[ci], TextCell)]
        if not text_vals:
            continue
        others = [r[ci] for r in raw if r[ci] is not None and not isinstance(r[ci], TextCell)]
        others_numeric = all(is_num(v) for v in others)
        conv = str
        if others_numeric and all(INT_RE.match(v.strip()) for v in text_vals):
            conv = lambda v: int(v)
        elif others_numeric and all(NUM_RE.match(v.strip()) for v in text_vals):
            conv = lambda v: Decimal(v.strip())
        for r in raw:
            v = r[ci]
            if isinstance(v, TextCell):
                r[ci] = conv(v)
    return Table(name, header, [tuple(r) for r in raw])


# --------------------------------------------------------------------------
# Evaluation helpers
# --------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str) and NUM_RE.match(v.strip()):
        s = v.strip()
        return int(s) if INT_RE.match(s) else Decimal(s)
    return None


def compare(op, a, b):
    if a is None or b is None:
        return None
    if is_num(a) != is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            a, b = na, nb
        else:
            a, b = fmt(a), fmt(b)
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


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    pattern = fmt(pattern)
    rx = _like_cache.get(pattern)
    if rx is None:
        buf = []
        for ch in pattern:
            if ch == "%":
                buf.append(".*")
            elif ch == "_":
                buf.append(".")
            else:
                buf.append(re.escape(ch))
        rx = re.compile("".join(buf), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(fmt(value)) is not None


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    if isinstance(v, bool):
        return (1, int(v))
    return (2, v)


def fmt(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    for c in children(e):
        if contains_agg(c):
            return True
    return False


def contains_win(e):
    if isinstance(e, WinFunc):
        return True
    for c in children(e):
        if contains_win(c):
            return True
    return False


def children(e):
    if isinstance(e, Agg):
        return [e.arg] if e.arg is not None else []
    if isinstance(e, WinFunc):
        return ([e.arg] if e.arg is not None else []) + list(e.partition) + \
            [o for o, _ in e.order]
    if isinstance(e, BoolOp):
        return e.items
    if isinstance(e, Not):
        return [e.e]
    if isinstance(e, Cmp):
        return [e.l, e.r]
    if isinstance(e, Like):
        return [e.e, e.pat]
    if isinstance(e, IsNull):
        return [e.e]
    if isinstance(e, InList):
        return [e.e] + e.items
    return []


class Scope:
    """Column schema of the (joined) row set."""

    def __init__(self):
        self.cols = []  # (set of lowercase qualifiers, column name)
        self.quals = set()

    def add_table(self, table, alias):
        quals = {table.name.lower()}
        if alias:
            quals = {alias.lower()}
        self.quals |= quals
        for c in table.columns:
            self.cols.append((quals, c))

    def find(self, parts):
        col = parts[-1]
        qual = ".".join(parts[:-1]).lower()
        cands = [i for i, (q, c) in enumerate(self.cols)
                 if c == col and (not qual or qual in q)]
        if not cands:
            cands = [i for i, (q, c) in enumerate(self.cols)
                     if c.lower() == col.lower() and (not qual or qual in q)]
        return cands

    def resolve_col(self, parts, text):
        cands = self.find(parts)
        if not cands:
            raise QueryError("Unknown column '%s'" % text)
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference '%s'" % text)
        return cands[0]

    def star(self, qual):
        idxs = []
        for i, (q, c) in enumerate(self.cols):
            if qual is None or qual.lower() in q:
                idxs.append(i)
        if not idxs and not (qual is None or qual.lower() in self.quals):
            raise QueryError("Unknown table '%s' in '%s.*'" % (qual, qual))
        return idxs


def resolve(e, scope, aliases=None, allow_agg=True, clause=""):
    """Replace Col nodes by ColIdx. aliases: dict name->resolved select expr."""
    if isinstance(e, Col):
        cands = scope.find(e.parts)
        if len(cands) == 1:
            n = ColIdx(cands[0], e.parts[-1])
            n.text = e.text
            return n
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference '%s'" % e.text)
        if aliases is not None and len(e.parts) == 1:
            key = e.parts[0]
            if key in aliases:
                return aliases[key]
            for k, v in aliases.items():
                if k.lower() == key.lower():
                    return v
        raise QueryError("Unknown column '%s'" % e.text)
    if isinstance(e, WinFunc):
        if clause not in ("SELECT", "ORDER BY"):
            raise WindowError(INVALID_WINDOW_SPEC,
                              "Window functions are not allowed in %s" % clause)
        arg = None
        if e.arg is not None:
            arg = resolve(e.arg, scope, None, allow_agg, "window function arguments")
        part = [resolve(x, scope, None, allow_agg, "PARTITION BY") for x in e.partition]
        order = [(resolve(x, scope, None, allow_agg, "window ORDER BY"), d) for x, d in e.order]
        n = WinFunc(e.func, arg, e.distinct, part, order, e.frame)
        n.text = e.text
        return n
    if isinstance(e, Agg):
        if not allow_agg:
            raise QueryError("Aggregate functions are not allowed in %s" % clause)
        arg = None
        if e.arg is not None:
            arg = resolve(e.arg, scope, None, False, "aggregate arguments")
        n = Agg(e.func, arg, e.distinct)
        n.text = e.text
        return n
    if isinstance(e, BoolOp):
        n = BoolOp(e.op, [resolve(x, scope, aliases, allow_agg, clause) for x in e.items])
    elif isinstance(e, Not):
        n = Not(resolve(e.e, scope, aliases, allow_agg, clause))
    elif isinstance(e, Cmp):
        n = Cmp(e.op, resolve(e.l, scope, aliases, allow_agg, clause),
                resolve(e.r, scope, aliases, allow_agg, clause))
    elif isinstance(e, Like):
        n = Like(resolve(e.e, scope, aliases, allow_agg, clause),
                 resolve(e.pat, scope, aliases, allow_agg, clause), e.neg)
    elif isinstance(e, IsNull):
        n = IsNull(resolve(e.e, scope, aliases, allow_agg, clause), e.neg)
    elif isinstance(e, InList):
        n = InList(resolve(e.e, scope, aliases, allow_agg, clause),
                   [resolve(x, scope, aliases, allow_agg, clause) for x in e.items], e.neg)
    else:
        return e
    n.text = e.text
    return n


def check_grouped(e, group_idxs, clause):
    if isinstance(e, Agg):
        return
    if isinstance(e, ColIdx):
        if e.idx not in group_idxs:
            raise QueryError(
                "Column '%s' in %s must appear in the GROUP BY clause or be used "
                "in an aggregate function" % (e.text or e.name, clause))
        return
    for c in children(e):
        check_grouped(c, group_idxs, clause)


def aggregate(e, group):
    if e.arg is None:
        return len(group)
    idx = e.arg.idx
    return agg_values(e.func, [r[idx] for r in group], e.distinct, e.arg.text)


def avg_result(total, cnt):
    q = Decimal(total) / Decimal(cnt)
    q = AVG_CONTEXT.create_decimal(q)
    if q == q.to_integral_value():
        return int(q)
    return q.normalize(AVG_CONTEXT)


def agg_values(f, vals, distinct, text):
    vals = [v for v in vals if v is not None]
    if distinct:
        seen = []
        s = set()
        for v in vals:
            if v not in s:
                s.add(v)
                seen.append(v)
        vals = seen
    if f == "COUNT":
        return len(vals)
    if not vals:
        return None
    if f in ("SUM", "AVG"):
        total = 0
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError("%s requires a numeric column: '%s'" % (f, text))
            total = total + n
        if f == "AVG":
            return avg_result(total, len(vals))
        return total
    if f == "MIN":
        return min(vals, key=sort_key)
    if f == "MAX":
        return max(vals, key=sort_key)
    raise QueryError("Unsupported aggregate %s" % f)


def evaluate(e, row, group=None):
    if isinstance(e, ColIdx):
        return row[e.idx]
    if isinstance(e, Lit):
        return e.value
    if isinstance(e, Agg):
        return aggregate(e, group if group is not None else [row])
    if isinstance(e, WinFunc):
        return e.cur
    if isinstance(e, Cmp):
        return compare(e.op, evaluate(e.l, row, group), evaluate(e.r, row, group))
    if isinstance(e, BoolOp):
        if e.op == "AND":
            res = True
            for x in e.items:
                v = truth(evaluate(x, row, group))
                if v is False:
                    return False
                if v is None:
                    res = None
            return res
        res = False
        for x in e.items:
            v = truth(evaluate(x, row, group))
            if v is True:
                return True
            if v is None:
                res = None
        return res
    if isinstance(e, Not):
        v = truth(evaluate(e.e, row, group))
        return None if v is None else (not v)
    if isinstance(e, Like):
        r = like_match(evaluate(e.e, row, group), evaluate(e.pat, row, group))
        if r is None:
            return None
        return (not r) if e.neg else r
    if isinstance(e, IsNull):
        v = evaluate(e.e, row, group) is None
        return (not v) if e.neg else v
    if isinstance(e, InList):
        v = evaluate(e.e, row, group)
        if v is None:
            return None
        found = False
        unknown = False
        for x in e.items:
            c = compare("=", v, evaluate(x, row, group))
            if c is True:
                found = True
                break
            if c is None:
                unknown = True
        if found:
            res = True
        elif unknown:
            return None
        else:
            res = False
        return (not res) if e.neg else res
    raise QueryError("Cannot evaluate expression")


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def lookup_table(tables, name, data_dir):
    if name in tables:
        return name
    alt = name.lower()
    for k in tables:
        if k.lower() == alt:
            return k
    raise QueryError("Table '%s' not found in '%s'" % (name, data_dir))


def resolve_shards(pattern):
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    files = []
    for p in paths:
        info = split_data_filename(os.path.basename(p))
        if info is None:
            continue
        _, fmt_, comp = info
        files.append((p, fmt_, comp))
    return files


def execute(q, data_dir, sharded=None):
    tables = discover_tables(data_dir)
    sharded_names = set()
    for sname, pattern in (sharded or []):
        for k in [k for k in tables if k.lower() == sname.lower()]:
            del tables[k]
        tables[sname] = resolve_shards(pattern)
        sharded_names.add(sname)
    loaded = {}

    def get(name):
        key = lookup_table(tables, name, data_dir)
        if key not in loaded:
            loaded[key] = load_table(key, tables[key], sharded=key in sharded_names)
        return loaded[key]

    scope = Scope()
    t0 = get(q.from_table[0])
    scope.add_table(t0, q.from_table[1])
    rows = list(t0.rows)
    seen_quals = {(q.from_table[1] or t0.name).lower()}
    for kind, (tname, alias), on in q.joins:
        t = get(tname)
        qual = (alias or t.name).lower()
        if qual in seen_quals:
            raise QueryError("Duplicate table name or alias '%s'; use an alias" % qual)
        seen_quals.add(qual)
        nleft = len(scope.cols)
        scope.add_table(t, alias)
        rows = do_join(kind, rows, t.rows, nleft, len(t.columns), on, scope)

    if q.where is not None:
        w = resolve(q.where, scope, None, False, "WHERE")
        rows = [r for r in rows if truth(evaluate(w, r)) is True]

    # select list
    sel = []  # (expr, name)
    for e, alias in q.select:
        if isinstance(e, Star):
            for i in scope.star(e.qual):
                n = ColIdx(i, scope.cols[i][1])
                n.text = scope.cols[i][1]
                sel.append((n, scope.cols[i][1]))
            continue
        r = resolve(e, scope, None, True, "SELECT")
        if alias is not None:
            name = alias
        elif isinstance(e, Col):
            name = e.parts[-1]
        else:
            name = e.text
        sel.append((r, name))
    alias_map = {}
    # alias map: output name -> resolved expr
    for r, name in sel:
        alias_map.setdefault(name, r)

    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            if not 1 <= g.value <= len(sel):
                raise QueryError("GROUP BY position %d is out of range" % g.value)
            r = sel[g.value - 1][0]
        else:
            r = resolve(g, scope, alias_map, False, "GROUP BY")
        if not isinstance(r, ColIdx):
            raise QueryError("GROUP BY items must be column references")
        group_exprs.append(r)

    having = None
    if q.having is not None:
        having = resolve(q.having, scope, alias_map, True, "HAVING")

    # order by
    order = []
    for e, desc in q.order_by:
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if not 1 <= e.value <= len(sel):
                raise QueryError("ORDER BY position %d is out of range" % e.value)
            order.append((OutRef(e.value - 1), desc))
            continue
        if isinstance(e, Col) and len(e.parts) == 1:
            matches = [i for i, (_, name) in enumerate(sel) if name == e.parts[0]]
            if not matches:
                matches = [i for i, (_, name) in enumerate(sel)
                           if name.lower() == e.parts[0].lower()]
            if matches:
                order.append((OutRef(matches[0]), desc))
                continue
        order.append((resolve(e, scope, alias_map, True, "ORDER BY"), desc))

    grouped = bool(group_exprs) or any(contains_agg(r) for r, _ in sel) or \
        (having is not None) or any(contains_agg(e) for e, _ in order)

    if having is not None and contains_win(having):
        raise WindowError(INVALID_WINDOW_SPEC, "Window functions are not allowed in HAVING")

    base = []  # (representative row, group or None)
    if grouped:
        gidx = {g.idx for g in group_exprs}
        for r, name in sel:
            check_grouped(r, gidx, "SELECT")
        if having is not None:
            check_grouped(having, gidx, "HAVING")
        for e, _ in order:
            check_grouped(e, gidx, "ORDER BY")
        groups = {}
        if group_exprs:
            for row in rows:
                key = tuple(row[g.idx] for g in group_exprs)
                groups.setdefault(key, []).append(row)
            keys = sorted(groups.keys(), key=lambda k: tuple(sort_key(v) for v in k))
            glist = [groups[k] for k in keys]
        else:
            glist = [rows]
        empty = tuple([None] * len(scope.cols))
        for grp in glist:
            rep = grp[0] if grp else empty
            if having is not None and truth(evaluate(having, rep, grp)) is not True:
                continue
            base.append((rep, grp))
    else:
        base = [(row, None) for row in rows]

    # window functions
    wins = []
    seen_w = set()

    def collect(e):
        if isinstance(e, WinFunc):
            if id(e) not in seen_w:
                seen_w.add(id(e))
                wins.append(e)
            return
        for c in children(e):
            collect(c)

    for r, _ in sel:
        collect(r)
    for e, _ in order:
        collect(e)
    win_results = []
    cur_order = list(range(len(base)))
    for w in wins:
        res, cur_order = compute_window(w, base, cur_order)
        win_results.append(res)

    results = []  # (values, order keys)
    for bi, (rep, grp) in enumerate(base):
        for w, res in zip(wins, win_results):
            w.cur = res[bi]
        vals = [evaluate(r, rep, grp) for r, _ in sel]
        okeys = [vals[e.idx] if isinstance(e, OutRef) else evaluate(e, rep, grp)
                 for e, _ in order]
        results.append((vals, okeys))

    if q.distinct:
        seen = set()
        uniq = []
        for vals, okeys in results:
            k = tuple(vals)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((vals, okeys))
        results = uniq

    for i in range(len(order) - 1, -1, -1):
        desc = order[i][1]
        results.sort(key=lambda x: sort_key(x[1][i]), reverse=desc)

    off = q.offset or 0
    results = results[off:]
    if q.limit is not None:
        results = results[:q.limit]
    return [name for _, name in sel], [vals for vals, _ in results]


def compute_window(w, base, cur_order):
    """Evaluate window function w for every base row.

    Returns (list of values indexed like base, new row order)."""
    n = len(base)
    pkeys = [tuple(norm_key(evaluate(p, rep, grp)) for p in w.partition) for rep, grp in base]
    okeys = [tuple(evaluate(o, rep, grp) for o, _ in w.order) for rep, grp in base]
    idxs = list(cur_order)
    for k in range(len(w.order) - 1, -1, -1):
        desc = w.order[k][1]
        idxs.sort(key=lambda i: sort_key(okeys[i][k]), reverse=desc)
        idxs.sort(key=lambda i: okeys[i][k] is None)  # NULLs last, regardless of direction
    parts = {}
    for i in idxs:
        parts.setdefault(pkeys[i], []).append(i)
    out = [None] * n
    new_order = []
    frame = w.frame
    if frame is None:
        if w.order:
            frame = ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", 0))
        else:
            frame = ("RANGE", ("UNBOUNDED_PRECEDING", None), ("UNBOUNDED_FOLLOWING", None))
    mode, start, end = frame
    if mode == "RANGE" and (start[0] in ("PRECEDING", "FOLLOWING") or
                            end[0] in ("PRECEDING", "FOLLOWING")):
        if len(w.order) != 1:
            raise WindowError(FRAME_ERROR,
                              "RANGE with offset requires exactly one ORDER BY column")
        for v in okeys:
            if v[0] is not None and not is_num(v[0]):
                raise WindowError(FRAME_ERROR,
                                  "RANGE with offset requires a numeric ORDER BY column")
    if mode == "ROWS":
        for b in (start, end):
            if b[0] in ("PRECEDING", "FOLLOWING") and not isinstance(b[1], int):
                raise WindowError(FRAME_ERROR, "ROWS frame offset must be an integer")
    wdesc = w.order[0][1] if w.order else False
    for plist in parts.values():
        new_order.extend(plist)
        m = len(plist)
        # peer groups
        peer_start = [0] * m
        peer_end = [0] * m
        j = 0
        while j < m:
            k = j
            kj = tuple(sort_key(v) for v in okeys[plist[j]])
            while k + 1 < m and tuple(sort_key(v) for v in okeys[plist[k + 1]]) == kj:
                k += 1
            for t in range(j, k + 1):
                peer_start[t] = j
                peer_end[t] = k
            j = k + 1
        if w.func in RANK_FUNCS:
            dense = 0
            for t in range(m):
                if peer_start[t] == t:
                    dense += 1
                if w.func == "ROW_NUMBER":
                    out[plist[t]] = t + 1
                elif w.func == "RANK":
                    out[plist[t]] = peer_start[t] + 1
                else:
                    out[plist[t]] = dense
            continue

        # frame bounds
        def range_bound(t, b, is_start):
            kind, off = b
            if kind == "UNBOUNDED_PRECEDING":
                return 0
            if kind == "UNBOUNDED_FOLLOWING":
                return m - 1
            if kind == "CURRENT":
                return peer_start[t] if is_start else peer_end[t]
            v = okeys[plist[t]][0]
            if v is None:
                return peer_start[t] if is_start else peer_end[t]
            sign = -1 if kind == "PRECEDING" else 1
            if wdesc:
                sign = -sign
            target = v + sign * off
            # rows sorted ascending (or descending) by key, NULLs last
            if is_start:
                for u in range(m):
                    x = okeys[plist[u]][0]
                    if x is None:
                        return m
                    if (x >= target) if not wdesc else (x <= target):
                        return u
                return m
            res = -1
            for u in range(m):
                x = okeys[plist[u]][0]
                if x is None:
                    break
                if (x <= target) if not wdesc else (x >= target):
                    res = u
                else:
                    break
            return res

        def rows_bound(t, b):
            kind, off = b
            if kind == "UNBOUNDED_PRECEDING":
                return 0
            if kind == "UNBOUNDED_FOLLOWING":
                return m - 1
            if kind == "CURRENT":
                return t
            if kind == "PRECEDING":
                return t - off
            return t + off

        vals = None
        if w.arg is not None:
            vals = [evaluate(w.arg, base[i][0], base[i][1]) for i in plist]
        prefix = None
        if start[0] == "UNBOUNDED_PRECEDING" and not w.distinct:
            prefix = running_agg(w.func, vals, m, w.arg)
        cache = {}
        for t in range(m):
            if mode == "ROWS":
                lo, hi = rows_bound(t, start), rows_bound(t, end)
            else:
                lo, hi = range_bound(t, start, True), range_bound(t, end, False)
            lo = max(lo, 0)
            hi = min(hi, m - 1)
            if lo > hi:
                out[plist[t]] = 0 if w.func == "COUNT" else None
                continue
            if prefix is not None and lo == 0:
                out[plist[t]] = prefix[hi]
                continue
            key = (lo, hi)
            if key not in cache:
                if vals is None:
                    cache[key] = hi - lo + 1
                else:
                    cache[key] = agg_values(w.func, vals[lo:hi + 1], w.distinct,
                                            w.arg.text if w.arg is not None else "*")
            out[plist[t]] = cache[key]
    return out, new_order


def running_agg(func, vals, m, arg):
    """Aggregate results over prefixes: res[k] = agg(vals[0..k])."""
    res = []
    cnt = 0
    total = 0
    best = None
    for k in range(m):
        v = None if vals is None else vals[k]
        if vals is None:
            cnt += 1
        elif v is not None:
            cnt += 1
            if func in ("SUM", "AVG"):
                nv = to_num(v)
                if nv is None:
                    raise QueryError("%s requires a numeric column: '%s'" % (func, arg.text))
                total = total + nv
            elif func == "MIN":
                if best is None or sort_key(v) < sort_key(best):
                    best = v
            elif func == "MAX":
                if best is None or sort_key(v) > sort_key(best):
                    best = v
        if func == "COUNT":
            res.append(cnt)
        elif cnt == 0:
            res.append(None)
        elif func == "SUM":
            res.append(total)
        elif func == "AVG":
            res.append(avg_result(total, cnt))
        else:
            res.append(best)
    return res


def do_join(kind, left, right, nleft, nright, on, scope):
    if kind == "CROSS":
        return [l + r for l in left for r in right]
    cond = resolve(on, scope, None, False, "JOIN ON")
    lnull = tuple([None] * nleft)
    rnull = tuple([None] * nright)
    # hash join on simple equality between a left and a right column
    li = ri = None
    if isinstance(cond, Cmp) and cond.op == "=" and isinstance(cond.l, ColIdx) \
            and isinstance(cond.r, ColIdx):
        a, b = cond.l.idx, cond.r.idx
        if a < nleft <= b:
            li, ri = a, b - nleft
        elif b < nleft <= a:
            li, ri = b, a - nleft
    out = []
    matched_right = set()
    if li is not None:
        index = {}
        for j, r in enumerate(right):
            k = norm_key(r[ri])
            if k is not None:
                index.setdefault(k, []).append(j)
        for l in left:
            k = norm_key(l[li])
            js = index.get(k, []) if k is not None else []
            for j in js:
                out.append(l + right[j])
                matched_right.add(j)
            if not js and kind in ("LEFT", "FULL"):
                out.append(l + rnull)
    else:
        for l in left:
            hit = False
            for j, r in enumerate(right):
                if truth(evaluate(cond, l + r)) is True:
                    out.append(l + r)
                    matched_right.add(j)
                    hit = True
            if not hit and kind in ("LEFT", "FULL"):
                out.append(l + rnull)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right):
            if j not in matched_right:
                out.append(lnull + r)
    return out


def norm_key(v):
    if v is None:
        return None
    if is_num(v):
        return v
    n = to_num(v)
    if n is not None:
        return n
    return v


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def md_cell(v):
    s = fmt(v)
    return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ") \
        .replace("\n", " ").replace("\r", " ")


def to_markdown(header, rows):
    hdr = [md_cell(h) if h is not None else "" for h in header]
    body = [[md_cell(v) for v in r] for r in rows]
    widths = [max([len(hdr[i])] + [len(r[i]) for r in body]) for i in range(len(hdr))]
    lines = ["| " + " | ".join(hdr[i].ljust(widths[i]) for i in range(len(hdr))) + " |",
             "|" + "|".join("-" * (widths[i] + 2) for i in range(len(hdr))) + "|"]
    for r in body:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(len(r))) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow([fmt(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional output CSV path")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table_name>=<glob path> (repeatable)")
    args = ap.parse_args(argv)
    try:
        sharded = []
        for spec in args.sharded:
            sname, sep, pattern = spec.partition("=")
            sname = sname.strip()
            if not sep or not sname or not pattern:
                raise QueryError(
                    "Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
            sharded = [(n, p) for n, p in sharded if n.lower() != sname.lower()]
            sharded.append((sname, pattern))
        if not os.path.isdir(args.data):
            raise QueryError("Data directory '%s' does not exist" % args.data)
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        header, rows = execute(q, args.data, sharded)
        print(to_markdown(header, rows))
        if args.out:
            write_csv(args.out, header, rows)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return e.exit_code
    except (OSError, EOFError, UnicodeDecodeError, csv.Error, InvalidOperation) as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    if "pyarrow" in sys.modules:
        # avoid pyarrow thread-pool teardown stalls at interpreter exit
        os._exit(code)
    sys.exit(code)
