#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/JSON/JSONL/Parquet files."""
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
import zlib
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""
    group = "WINDOW_ERROR"
    code = 3

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN", "BETWEEN",
    "NULLS", "FIRST", "LAST", "TRUE", "FALSE",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Token:
    __slots__ = ("kind", "value", "pos", "end")

    def __init__(self, kind, value, pos, end):
        self.kind = kind  # KW, IDENT, QIDENT, STRING, NUMBER, OP, EOF
        self.value = value
        self.pos = pos
        self.end = end

    def __repr__(self):
        return "Token(%s,%r)" % (self.kind, self.value)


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
            i = n if j < 0 else j + 1
            continue
        if sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise QueryError("Unterminated comment")
            i = j + 2
            continue
        start = i
        if c == "'":
            buf = []
            i += 1
            while True:
                if i >= n:
                    raise QueryError("Unterminated string literal")
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            tokens.append(Token("STRING", "".join(buf), start, i))
            continue
        if c in '"`[':
            close = {'"': '"', "`": "`", "[": "]"}[c]
            buf = []
            i += 1
            while True:
                if i >= n:
                    raise QueryError("Unterminated quoted identifier")
                if sql[i] == close:
                    if close != "]" and i + 1 < n and sql[i + 1] == close:
                        buf.append(close)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            tokens.append(Token("QIDENT", "".join(buf), start, i))
            continue
        if c.isdigit():
            m = re.match(r"\d+(\.\d+)?", sql[i:])
            i += m.end()
            tokens.append(Token("NUMBER", m.group(0), start, i))
            continue
        if c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_][A-Za-z0-9_$]*", sql[i:])
            word = m.group(0)
            i += m.end()
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), start, i))
            else:
                tokens.append(Token("IDENT", word, start, i))
            continue
        two = sql[i:i + 2]
        if two in ("<=", ">=", "!=", "<>", "=="):
            tokens.append(Token("OP", {"<>": "!=", "==": "="}.get(two, two), start, i + 2))
            i += 2
            continue
        if c in "=<>(),.*;-+":
            tokens.append(Token("OP", c, start, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class ColRef:
    def __init__(self, parts):
        self.parts = parts  # list of name parts, last is column
        self.index = None   # resolved index into joined row
        self.name = parts[-1]


class Literal:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, distinct=False):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg    # None means '*'
        self.distinct = distinct
        self.slot = None


class WindowSpec:
    def __init__(self, partition, order, frame):
        self.partition = partition  # list of exprs
        self.order = order          # list of OrderItem
        self.frame = frame          # None or (mode, (start_kind, n), (end_kind, n))


class WindowFunc:
    def __init__(self, func, arg, distinct, spec):
        self.func = func
        self.arg = arg   # None for COUNT(*) / ranking
        self.distinct = distinct
        self.spec = spec
        self.slot = None


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Logical:
    def __init__(self, op, items):
        self.op, self.items = op, items  # AND / OR


class Not:
    def __init__(self, expr):
        self.expr = expr


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class InList:
    def __init__(self, expr, items, negate):
        self.expr, self.items, self.negate = expr, items, negate


class Between:
    def __init__(self, expr, low, high, negate):
        self.expr, self.low, self.high, self.negate = expr, low, high, negate


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, cond):
        self.kind, self.table, self.cond = kind, table, cond


class OrderItem:
    def __init__(self, expr, desc, nulls):
        self.expr, self.desc, self.nulls = expr, desc, nulls


class Query:
    pass


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def is_kw(self, *kws):
        return self.cur.kind == "KW" and self.cur.value in kws

    def is_op(self, *ops):
        return self.cur.kind == "OP" and self.cur.value in ops

    def accept_kw(self, *kws):
        if self.is_kw(*kws):
            return self.advance()
        return None

    def accept_op(self, *ops):
        if self.is_op(*ops):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            raise QueryError("Expected %s near %s" % (kw, self.describe()))
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            raise QueryError("Expected '%s' near %s" % (op, self.describe()))
        return self.advance()

    def describe(self):
        t = self.cur
        if t.kind == "EOF":
            return "end of query"
        return repr(self.sql[t.pos:t.end])

    def ident(self):
        t = self.cur
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        raise QueryError("Expected identifier near %s" % self.describe())

    # -- query ------------------------------------------------------------
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        q.distinct = bool(self.accept_kw("DISTINCT"))
        q.select = self.select_list()
        self.expect_kw("FROM")
        q.table = self.table_ref()
        q.joins = []
        while self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if self.is_kw("JOIN"):
                self.advance()
            else:
                kind = self.advance().value
                if kind != "INNER":
                    self.accept_kw("OUTER")
                self.expect_kw("JOIN")
            table = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q.joins.append(Join(kind, table, cond))
        q.where = None
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        q.group_by = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.operand())
            while self.accept_op(","):
                q.group_by.append(self.operand())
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
        if self.cur.kind != "EOF":
            raise QueryError("Unexpected token near %s" % self.describe())
        return q

    def nonneg_int(self, what):
        t = self.cur
        if t.kind != "NUMBER" or "." in t.value:
            raise QueryError("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        start = self.cur.pos
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None, "*")
        # qualifier.*
        if self.cur.kind in ("IDENT", "QIDENT"):
            j = self.i
            parts = []
            while self.toks[j].kind in ("IDENT", "QIDENT") and \
                    self.toks[j + 1].kind == "OP" and self.toks[j + 1].value == ".":
                parts.append(self.toks[j].value)
                j += 2
            if parts and self.toks[j].kind == "OP" and self.toks[j].value == "*":
                self.i = j + 1
                return SelectItem(Star(".".join(parts)), None, self.sql[start:self.toks[j].end])
        expr = self.operand()
        end = self.toks[self.i - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind == "STRING":
                alias = self.advance().value
            else:
                alias = self.ident()
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        return SelectItem(expr, alias, text)

    def table_ref(self):
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        return TableRef(name, alias)

    def is_word(self, *words, k=0):
        t = self.peek(k) if k else self.cur
        return t.kind == "IDENT" and t.value.upper() in words

    def at_over(self):
        if self.is_word("OVER"):
            nxt = self.peek()
            if nxt.kind == "OP" and nxt.value == "(":
                return True
            if nxt.kind in ("IDENT", "QIDENT"):
                raise WindowError("INVALID_WINDOW_SPEC", "Named windows are not supported")
        return False

    def window_spec(self):
        self.advance()  # OVER
        self.advance()  # (
        try:
            partition = []
            order = []
            if self.is_word("PARTITION"):
                self.advance()
                self.expect_kw("BY")
                partition.append(self.operand())
                while self.accept_op(","):
                    partition.append(self.operand())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
            frame = None
            if self.is_word("ROWS", "RANGE"):
                frame = self.frame_clause()
            if not self.is_op(")"):
                raise QueryError("Unexpected token in window specification near %s"
                                 % self.describe())
            self.advance()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in partition + [o.expr for o in order]:
            if has_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed in a window specification")
        return WindowSpec(partition, order, frame)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return ("UNBOUNDED_PRECEDING", None)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("UNBOUNDED_FOLLOWING", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.advance()
            return ("CURRENT", None)
        neg = False
        if self.is_op("-") and self.peek().kind == "NUMBER":
            self.advance()
            neg = True
        if self.cur.kind == "NUMBER":
            v = parse_number_literal(self.advance().value)
            if neg:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            if self.is_word("PRECEDING"):
                self.advance()
                return ("PRECEDING", v)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("FOLLOWING", v)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound near %s" % self.describe())

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause near %s"
                                  % self.describe())
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CURRENT", None)
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame starting from %s cannot end with %s"
                              % (start[0].replace("_", " "), end[0].replace("_", " ")))
        if mode == "ROWS":
            for b in (start, end):
                if b[1] is not None and not isinstance(b[1], int):
                    raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
        return (mode, start, end)

    def order_item(self):
        expr = self.operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls = None
        if self.accept_kw("NULLS"):
            if self.accept_kw("FIRST"):
                nulls = "FIRST"
            else:
                self.expect_kw("LAST")
                nulls = "LAST"
        return OrderItem(expr, desc, nulls)

    # -- boolean expressions ---------------------------------------------
    def bool_expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Logical("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else Logical("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        # Parenthesised boolean expression?
        if self.is_op("("):
            save = self.i
            self.advance()
            try:
                inner = self.bool_expr()
                self.expect_op(")")
            except QueryError:
                self.i = save
            else:
                if not self._at_comparison():
                    return inner
                self.i = save
        left = self.operand()
        if self.cur.kind == "OP" and self.cur.value in ("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            right = self.operand()
            return Compare(op, left, right)
        negate = False
        if self.is_kw("NOT") and self.peek().kind == "KW" and self.peek().value in ("LIKE", "IN", "BETWEEN"):
            self.advance()
            negate = True
        if self.accept_kw("LIKE"):
            return Like(left, self.operand(), negate)
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.operand()]
            while self.accept_op(","):
                items.append(self.operand())
            self.expect_op(")")
            return InList(left, items, negate)
        if self.accept_kw("BETWEEN"):
            low = self.operand()
            self.expect_kw("AND")
            high = self.operand()
            return Between(left, low, high, negate)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        if isinstance(left, Literal) and isinstance(left.value, bool):
            return left
        raise QueryError("Expected comparison near %s" % self.describe())

    def _at_comparison(self):
        t = self.cur
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            return True
        return t.kind == "KW" and t.value in ("LIKE", "IN", "BETWEEN", "IS") or \
            (t.kind == "KW" and t.value == "NOT" and self.peek().kind == "KW"
             and self.peek().value in ("LIKE", "IN", "BETWEEN"))

    # -- operands ---------------------------------------------------------
    def operand(self):
        t = self.cur
        if t.kind == "OP" and t.value == "(":
            self.advance()
            e = self.operand()
            self.expect_op(")")
            return e
        if t.kind == "OP" and t.value in ("-", "+") and self.peek().kind == "NUMBER":
            self.advance()
            num = self.advance().value
            v = parse_number_literal(num)
            return Literal(-v if t.value == "-" else v)
        if t.kind == "STRING":
            self.advance()
            return Literal(t.value)
        if t.kind == "NUMBER":
            self.advance()
            return Literal(parse_number_literal(t.value))
        if t.kind == "KW" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Literal(t.value == "TRUE")
        if t.kind == "IDENT" and t.value.upper() in AGGREGATES and \
                self.peek().kind == "OP" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.is_op("*"):
                if func != "COUNT" or distinct:
                    raise QueryError("%s(*) is not allowed" % func)
                self.advance()
                arg = None
            else:
                arg = self.operand()
            self.expect_op(")")
            if self.at_over():
                if arg is not None and has_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested")
                return WindowFunc(func, arg, distinct, self.window_spec())
            if arg is not None and has_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed inside aggregate functions")
            if not isinstance(arg, ColRef) and arg is not None:
                raise QueryError("Aggregate %s requires a column reference" % func)
            return Agg(func, arg, distinct)
        if t.kind == "IDENT" and t.value.upper() in RANKING and \
                self.peek().kind == "OP" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", "%s() takes no arguments" % func)
            self.advance()
            if not self.at_over():
                raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
            return WindowFunc(func, None, False, self.window_spec())
        if t.kind == "IDENT" and t.value.upper() == "OVER":
            raise WindowError("INVALID_WINDOW_SPEC", "OVER must follow a window function")
        if t.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "(":
            raise QueryError("Unsupported function %s" % t.value)
        if t.kind in ("IDENT", "QIDENT"):
            parts = [self.ident()]
            while self.is_op(".") and self.peek().kind in ("IDENT", "QIDENT"):
                self.advance()
                parts.append(self.ident())
            return ColRef(parts)
        raise QueryError("Unexpected token near %s" % self.describe())


def parse_number_literal(s):
    if "." in s:
        return Decimal(s)
    return int(s)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


FORMAT_EXTS = {".csv": "csv", ".tsv": "tsv", ".json": "json", ".jsonl": "jsonl",
               ".ndjson": "jsonl", ".parquet": "parquet", ".pq": "parquet"}
COMPRESSION_EXTS = {".gz": "gz", ".gzip": "gz", ".bz2": "bz2"}


def classify_file(filename):
    """Return (base_name, format, compression) or None if unsupported."""
    stem = filename
    comp = None
    low = stem.lower()
    for ext, c in COMPRESSION_EXTS.items():
        if low.endswith(ext):
            comp = c
            stem = stem[:-len(ext)]
            low = stem.lower()
            break
    for ext, fmt in FORMAT_EXTS.items():
        if low.endswith(ext) and len(stem) > len(ext):
            return stem[:-len(ext)], fmt, comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = classify_file(f)
            if info is None:
                continue
            base, fmt, comp = info
            path = os.path.join(root, f)
            rel_dir = os.path.relpath(root, data_dir)
            parts = [] if rel_dir in (".", "") else rel_dir.split(os.sep)
            parts.append(base)
            name = ".".join(p.replace(".", "_") for p in parts)
            entry = tables.setdefault(name.lower(), (name, []))
            entry[1].append((path, fmt, comp))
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


def read_text(path, comp):
    with open_binary(path, comp) as fh:
        data = fh.read()
    return data.decode("utf-8-sig")


def read_delimited(path, comp, delim):
    """Return (header, raw rows of strings-or-None)."""
    kind = "TSV" if delim == "\t" else "CSV"
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    for row in reader:
        if row and any(c.strip() for c in row):
            header = row
            break
    if header is None:
        raise QueryError("Invalid %s file (missing header): %s" % (kind, path))
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise QueryError("Invalid %s file (empty column name in header): %s" % (kind, path))
    raw = []
    width = len(header)
    for row in reader:
        if not row or (len(row) == 1 and row[0].strip() == "" and width > 1):
            continue
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            raise QueryError("Invalid %s file (row has too many fields): %s" % (kind, path))
        raw.append(row)
    return header, raw


def scalar_to_text(v):
    """Convert a typed value (JSON/Parquet) to its raw text form (None stays None)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else repr(v)
        return repr(v)
    if isinstance(v, (int, Decimal)):
        return fmt_value(v) if isinstance(v, Decimal) else str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON file (expected objects): %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[scalar_to_text(rec.get(k)) for k in header] for rec in records]
    return header, raw


def read_json(path, comp):
    text = read_text(path, comp)
    try:
        data = json.loads(text, parse_float=Decimal)
    except ValueError:
        # maybe JSON lines
        return read_jsonl_text(text, path)
    if isinstance(data, list):
        return records_to_table(data, path)
    if isinstance(data, dict):
        vals = list(data.values())
        if vals and all(isinstance(v, list) for v in vals):
            # column oriented: {"col": [v1, v2, ...]}
            header = [str(k) for k in data]
            n = max(len(v) for v in vals)
            raw = []
            for i in range(n):
                raw.append([scalar_to_text(v[i]) if i < len(v) else None for v in vals])
            return header, raw
        if vals and all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {"col": {"0": v, "1": v}}
            header = [str(k) for k in data]
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            raw = [[scalar_to_text(v.get(i)) for v in vals] for i in index]
            return header, raw
        if not vals:
            raise QueryError("Invalid JSON file (no columns): %s" % path)
        # single record
        return records_to_table([data], path)
    raise QueryError("Invalid JSON file: %s" % path)


def read_jsonl_text(text, path):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError as e:
            raise QueryError("Invalid JSON at line %d of %s: %s" % (ln, path, e))
    return records_to_table(records, path)


def read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
        import pyarrow as pa
        table = pq.read_table(pa.BufferReader(data))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Cannot read Parquet file %s: %s" % (path, e))
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    raw = [[scalar_to_text(c[r]) for c in cols] for r in range(table.num_rows)]
    return header, raw


def read_file(path, fmt, comp):
    try:
        if fmt == "csv":
            return read_delimited(path, comp, ",")
        if fmt == "tsv":
            return read_delimited(path, comp, "\t")
        if fmt == "json":
            return read_json(path, comp)
        if fmt == "jsonl":
            return read_jsonl_text(read_text(path, comp), path)
        if fmt == "parquet":
            return read_parquet(path, comp)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error, zlib.error) as e:
        raise QueryError("Cannot read %s: %s" % (path, e))
    raise QueryError("Unsupported file format: %s" % path)


def is_blank_file(path, comp):
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
    except (OSError, EOFError, zlib.error):
        return False
    return data.decode("utf-8-sig", "replace").strip() == ""


def load_table(name, files, sharded=False):
    header = None
    first_path = None
    raw = []
    for path, fmt, comp in files:
        if sharded and is_blank_file(path, comp):
            continue
        h, r = read_file(path, fmt, comp)
        if header is None:
            header, first_path = h, path
        elif h != header:
            if sharded and len(h) == len(header) and set(h) == set(header) \
                    and len(set(h)) == len(h):
                idx = [h.index(c) for c in header]
                r = [[row[i] for i in idx] for row in r]
            else:
                raise QueryError("Files for table %s have different columns: %s [%s] vs %s [%s]"
                                 % (name, first_path, ", ".join(header), path, ", ".join(h)))
        raw.extend(r)
    if sharded and header is None:
        return Table(name, [], [])
    if not header:
        raise QueryError("Table %s has no columns" % name)
    # infer column types
    ncols = len(header)
    kinds = []
    for c in range(ncols):
        kind = "int"
        seen = False
        for r in raw:
            v = r[c]
            if v is None:
                continue
            v = v.strip()
            if v == "":
                continue
            seen = True
            if kind == "int" and not INT_RE.match(v):
                kind = "num"
            if kind == "num" and not NUM_RE.match(v):
                kind = "str"
                break
        kinds.append(kind if seen else "str")
    rows = []
    for r in raw:
        out = []
        for c in range(ncols):
            v = r[c]
            s = v.strip() if v is not None else ""
            if s == "":
                out.append(None)
            elif kinds[c] == "int":
                out.append(int(s))
            elif kinds[c] == "num":
                out.append(Decimal(s))
            else:
                out.append(v)
        rows.append(tuple(out))
    return Table(name, header, rows)


# ---------------------------------------------------------------------------
# Value semantics
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if NUM_RE.match(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def compare(a, b):
    """Return -1/0/1 or None if either is NULL."""
    if a is None or b is None:
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = (int(a) if isinstance(a, bool) else a), (int(b) if isinstance(b, bool) else b)
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
    sa, sb = fmt_value(a), fmt_value(b)
    return (sa > sb) - (sa < sb)


def join_key(v):
    if v is None:
        return None
    if is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    n = to_num(v)
    if n is not None:
        return ("n", Decimal(n).normalize())
    return ("s", v)


def sort_key(v):
    if is_num(v):
        return (0, Decimal(v), "")
    if isinstance(v, bool):
        return (0, Decimal(int(v)), "")
    return (1, Decimal(0), str(v))


def like_to_regex(pattern):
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def fmt_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Scope:
    """Describes the columns of the joined row."""

    def __init__(self):
        self.sources = []  # (names set, table, offset)
        self.width = 0

    def add(self, table, ref):
        names = set()
        if ref.alias:
            names.add(ref.alias.lower())
        else:
            names.add(ref.name.lower())
            names.add(ref.name.split(".")[-1].lower())
        for s in self.sources:
            if s[0] & names and ref.alias:
                raise QueryError("Duplicate table alias %s" % ref.alias)
        self.sources.append((names, table, self.width))
        self.width += len(table.columns)

    def resolve(self, col):
        cname = col.parts[-1].lower()
        qual = ".".join(col.parts[:-1]).lower() if len(col.parts) > 1 else None
        matches = []
        for names, table, off in self.sources:
            if qual is not None and qual not in names:
                continue
            for i, c in enumerate(table.columns):
                if c.lower() == cname:
                    matches.append(off + i)
        if not matches:
            if qual is not None and not any(qual in s[0] for s in self.sources):
                raise QueryError("Unknown table or alias: %s" % ".".join(col.parts[:-1]))
            raise QueryError("Unknown column: %s" % ".".join(col.parts))
        if len(set(matches)) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(col.parts))
        return matches[0]

    def star_columns(self, qualifier):
        out = []
        found = False
        for names, table, off in self.sources:
            if qualifier is not None and qualifier.lower() not in names:
                continue
            found = True
            for i, c in enumerate(table.columns):
                out.append((off + i, c))
        if not found:
            raise QueryError("Unknown table or alias: %s" % qualifier)
        return out


def walk(expr):
    yield expr
    if isinstance(expr, Compare):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Logical):
        for e in expr.items:
            yield from walk(e)
    elif isinstance(expr, Not):
        yield from walk(expr.expr)
    elif isinstance(expr, Like):
        yield from walk(expr.left)
        yield from walk(expr.pattern)
    elif isinstance(expr, IsNull):
        yield from walk(expr.expr)
    elif isinstance(expr, InList):
        yield from walk(expr.expr)
        for e in expr.items:
            yield from walk(e)
    elif isinstance(expr, Between):
        yield from walk(expr.expr)
        yield from walk(expr.low)
        yield from walk(expr.high)
    elif isinstance(expr, Agg):
        if expr.arg is not None:
            yield from walk(expr.arg)
    elif isinstance(expr, WindowFunc):
        if expr.arg is not None:
            yield from walk(expr.arg)
        for e in expr.spec.partition:
            yield from walk(e)
        for o in expr.spec.order:
            yield from walk(o.expr)


def has_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def has_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


def resolve_all(expr, scope):
    for e in walk(expr):
        if isinstance(e, ColRef):
            e.index = scope.resolve(e)


def evaluate(expr, row, aggvals=None):
    if isinstance(expr, ColRef):
        return row[expr.index]
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, (Agg, WindowFunc)):
        if aggvals is None or expr.slot is None:
            raise QueryError("Aggregate functions are not allowed here")
        return aggvals[expr.slot]
    if isinstance(expr, Compare):
        c = compare(evaluate(expr.left, row, aggvals), evaluate(expr.right, row, aggvals))
        if c is None:
            return None
        op = expr.op
        return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                ">": c > 0, ">=": c >= 0}[op]
    if isinstance(expr, Logical):
        if expr.op == "AND":
            result = True
            for e in expr.items:
                v = truth(evaluate(e, row, aggvals))
                if v is False:
                    return False
                if v is None:
                    result = None
            return result
        result = False
        for e in expr.items:
            v = truth(evaluate(e, row, aggvals))
            if v is True:
                return True
            if v is None:
                result = None
        return result
    if isinstance(expr, Not):
        v = truth(evaluate(expr.expr, row, aggvals))
        return None if v is None else not v
    if isinstance(expr, Like):
        v = evaluate(expr.left, row, aggvals)
        p = evaluate(expr.pattern, row, aggvals)
        if v is None or p is None:
            return None
        r = like_to_regex(fmt_value(p)).match(fmt_value(v)) is not None
        return (not r) if expr.negate else r
    if isinstance(expr, IsNull):
        v = evaluate(expr.expr, row, aggvals) is None
        return (not v) if expr.negate else v
    if isinstance(expr, InList):
        v = evaluate(expr.expr, row, aggvals)
        if v is None:
            return None
        saw_null = False
        for it in expr.items:
            c = compare(v, evaluate(it, row, aggvals))
            if c is None:
                saw_null = True
            elif c == 0:
                return not expr.negate
        if saw_null:
            return None
        return expr.negate
    if isinstance(expr, Between):
        v = evaluate(expr.expr, row, aggvals)
        lo = compare(v, evaluate(expr.low, row, aggvals))
        hi = compare(v, evaluate(expr.high, row, aggvals))
        if lo is None or hi is None:
            return None
        r = lo >= 0 and hi <= 0
        return (not r) if expr.negate else r
    if isinstance(expr, Star):
        raise QueryError("'*' is not allowed here")
    raise QueryError("Unsupported expression")


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    raise QueryError("Expression is not a boolean condition")


def avg_value(total, count):
    d = Decimal(total) / Decimal(count)
    return Decimal(format(d, ".15g"))


def numeric_or_error(v, func, label):
    if is_num(v):
        return v
    n = to_num(v)
    if n is None:
        raise QueryError("%s requires a numeric column: %s" % (func, label))
    return n


def dedupe(vals):
    seen = set()
    uniq = []
    for v in vals:
        k = join_key(v)
        if k not in seen:
            seen.add(k)
            uniq.append(v)
    return uniq


def aggregate_values(func, vals, label):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            total = total + numeric_or_error(v, func, label)
        return total if func == "SUM" else avg_value(total, len(vals))
    best = vals[0]
    for v in vals[1:]:
        c = compare(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


def expr_label(e):
    return ".".join(e.parts) if isinstance(e, ColRef) else "expression"


def compute_agg(agg, rows):
    if agg.arg is None:
        return len(rows)
    idx = agg.arg.index
    vals = [r[idx] for r in rows if r[idx] is not None]
    if agg.distinct:
        vals = dedupe(vals)
    return aggregate_values(agg.func, vals, expr_label(agg.arg))


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def window_sort(indices, okeys, order_items):
    """Stable sort of indices by order keys; NULLs last unless NULLS FIRST given."""
    res = list(indices)
    for k in range(len(order_items) - 1, -1, -1):
        oi = order_items[k]
        nulls_first = oi.nulls == "FIRST"
        nonnull = [i for i in res if okeys[i][k] is not None]
        nulls = [i for i in res if okeys[i][k] is None]
        nonnull.sort(key=lambda i: sort_key(okeys[i][k]), reverse=oi.desc)
        res = nulls + nonnull if nulls_first else nonnull + nulls
    return res


def compute_windows(wfuncs, contexts):
    """contexts: list of (row, values-list). Appends window results to values lists."""
    n = len(contexts)
    current = list(range(n))
    for wf in wfuncs:
        spec = wf.spec
        pkeys = [tuple(join_key(evaluate(e, r, v)) for e in spec.partition) for r, v in contexts]
        okeys = [tuple(evaluate(o.expr, r, v) for o in spec.order) for r, v in contexts]
        if wf.arg is not None:
            args = [evaluate(wf.arg, r, v) for r, v in contexts]
        else:
            args = None
        partitions = {}
        porder = []
        for i in current:
            k = pkeys[i]
            if k not in partitions:
                partitions[k] = []
                porder.append(k)
            partitions[k].append(i)
        results = [None] * n
        new_current = []
        for k in porder:
            part = window_sort(partitions[k], okeys, spec.order)
            new_current.extend(part)
            compute_partition(wf, part, okeys, args, results)
        current = new_current
        for i, (r, v) in enumerate(contexts):
            v.append(results[i])


def compute_partition(wf, part, okeys, args, results):
    m = len(part)
    # peer groups
    okk = [tuple(join_key(x) for x in okeys[i]) for i in part]
    peer_start = [0] * m
    peer_end = [0] * m
    j = 0
    while j < m:
        e = j
        while e + 1 < m and okk[e + 1] == okk[j]:
            e += 1
        for t in range(j, e + 1):
            peer_start[t] = j
            peer_end[t] = e
        j = e + 1
    func = wf.func
    if func == "ROW_NUMBER":
        for p, i in enumerate(part):
            results[i] = p + 1
        return
    if func == "RANK":
        for p, i in enumerate(part):
            results[i] = peer_start[p] + 1
        return
    if func == "DENSE_RANK":
        rank = 0
        for p, i in enumerate(part):
            if p == 0 or peer_start[p] == p:
                rank += 1
            results[i] = rank
        return
    mode, start, end = wf.spec.frame or ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", None))
    bounds = frame_bounds(wf, mode, start, end, part, okeys, peer_start, peer_end)
    label = expr_label(wf.arg) if wf.arg is not None else "*"
    if wf.arg is None:
        vals = [1] * m
    else:
        vals = [args[i] for i in part]
    if wf.distinct or func in ("MIN", "MAX"):
        # prefix-incremental when frame start is fixed at 0 and end non-decreasing
        if not wf.distinct and all(b[0] == 0 for b in bounds):
            best = []
            cur = None
            for v in vals:
                if v is not None:
                    if cur is None:
                        cur = v
                    else:
                        c = compare(v, cur)
                        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                            cur = v
                best.append(cur)
            for p, i in enumerate(part):
                lo, hi = bounds[p]
                results[i] = best[hi] if hi >= lo else None
            return
        for p, i in enumerate(part):
            lo, hi = bounds[p]
            fv = [x for x in vals[lo:hi + 1] if x is not None] if hi >= lo else []
            if wf.distinct:
                fv = dedupe(fv)
            results[i] = aggregate_values(func, fv, label)
        return
    # COUNT / SUM / AVG via prefix sums
    pc = [0] * (m + 1)
    ps = [0] * (m + 1)
    for p, v in enumerate(vals):
        if v is None:
            pc[p + 1] = pc[p]
            ps[p + 1] = ps[p]
        else:
            pc[p + 1] = pc[p] + 1
            ps[p + 1] = ps[p] + (numeric_or_error(v, func, label) if func != "COUNT" else 0)
    for p, i in enumerate(part):
        lo, hi = bounds[p]
        if hi < lo:
            cnt, tot = 0, 0
        else:
            cnt, tot = pc[hi + 1] - pc[lo], ps[hi + 1] - ps[lo]
        if func == "COUNT":
            results[i] = cnt
        elif cnt == 0:
            results[i] = None
        elif func == "SUM":
            results[i] = tot
        else:
            results[i] = avg_value(tot, cnt)


def frame_bounds(wf, mode, start, end, part, okeys, peer_start, peer_end):
    m = len(part)
    out = []
    if mode == "ROWS":
        for p in range(m):
            lo = row_bound(start, p, m)
            hi = row_bound(end, p, m)
            lo = max(lo, 0)
            hi = min(hi, m - 1)
            out.append((lo, hi))
        return out
    offsets = [b for b in (start, end) if b[0] in ("PRECEDING", "FOLLOWING")]
    keyvals = None
    desc = False
    if offsets:
        if len(wf.spec.order) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with offset requires exactly one ORDER BY column")
        desc = wf.spec.order[0].desc
        keyvals = []
        for i in part:
            v = okeys[i][0]
            if v is not None and not is_num(v):
                v = to_num(v)
                if v is None:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset requires a numeric ORDER BY column")
            keyvals.append(v)

    def range_bound(b, p, is_start):
        kind, off = b
        if kind == "UNBOUNDED_PRECEDING":
            return 0
        if kind == "UNBOUNDED_FOLLOWING":
            return m - 1
        if kind == "CURRENT":
            return peer_start[p] if is_start else peer_end[p]
        cv = keyvals[p]
        if cv is None:
            return peer_start[p] if is_start else peer_end[p]
        sign = -1 if kind == "PRECEDING" else 1
        if desc:
            sign = -sign
        target = cv + sign * off
        # rows with non-null keys whose value lies on the proper side of target
        if is_start:
            for q in range(m):
                kv = keyvals[q]
                if kv is None:
                    continue
                if (kv >= target) if not desc else (kv <= target):
                    return q
            return m
        for q in range(m - 1, -1, -1):
            kv = keyvals[q]
            if kv is None:
                continue
            if (kv <= target) if not desc else (kv >= target):
                return q
        return -1

    for p in range(m):
        out.append((range_bound(start, p, True), range_bound(end, p, False)))
    return out


def row_bound(b, p, m):
    kind, off = b
    if kind == "UNBOUNDED_PRECEDING":
        return 0
    if kind == "UNBOUNDED_FOLLOWING":
        return m - 1
    if kind == "CURRENT":
        return p
    if kind == "PRECEDING":
        return p - off
    return p + off


def do_join(left_rows, left_width, right_rows, right_width, kind, cond, scope_left_width):
    # Determine equality columns
    if not isinstance(cond, Compare) or cond.op != "=" or \
            not isinstance(cond.left, ColRef) or not isinstance(cond.right, ColRef):
        raise QueryError("JOIN ... ON requires an equality between two columns")
    a, b = cond.left.index, cond.right.index
    if a < scope_left_width <= b:
        li, ri = a, b - scope_left_width
    elif b < scope_left_width <= a:
        li, ri = b, a - scope_left_width
    else:
        raise QueryError("JOIN condition must compare a column from each side")
    index = {}
    for j, r in enumerate(right_rows):
        k = join_key(r[ri])
        if k is not None:
            index.setdefault(k, []).append(j)
    out = []
    matched_right = set()
    null_right = (None,) * right_width
    null_left = (None,) * left_width
    for l in left_rows:
        k = join_key(l[li])
        js = index.get(k, []) if k is not None else []
        if js:
            for j in js:
                matched_right.add(j)
                out.append(l + right_rows[j])
        elif kind in ("LEFT", "FULL"):
            out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if j not in matched_right:
                out.append(null_left + r)
    return out


def parse_sharded(specs):
    result = {}
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        if name.lower() in result:
            raise QueryError("Duplicate --sharded table: %s" % name)
        paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
        files = []
        for path in paths:
            info = classify_file(os.path.basename(path))
            if info is None:
                continue
            files.append((path, info[1], info[2]))
        result[name.lower()] = (name, files)
    return result


def execute(q, data_dir, sharded=None):
    tables = discover_tables(data_dir) if data_dir else {}
    shard_tables = sharded or {}
    tables.update(shard_tables)
    scope = Scope()
    loaded = []

    def get_table(ref):
        key = ref.name.lower()
        if key not in tables:
            alt = key.replace(".", "_")
            if alt in tables:
                key = alt
            else:
                raise QueryError("Unknown table: %s" % ref.name)
        name, files = tables[key]
        return load_table(name, files, sharded=key in shard_tables)

    t0 = get_table(q.table)
    scope.add(t0, q.table)
    rows = list(t0.rows)
    for j in q.joins:
        t = get_table(j.table)
        left_width = scope.width
        scope.add(t, j.table)
        resolve_all(j.cond, scope)
        if has_window(j.cond):
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window functions are not allowed in JOIN conditions")
        if has_agg(j.cond):
            raise QueryError("Aggregate functions are not allowed in JOIN conditions")
        rows = do_join(rows, left_width, t.rows, len(t.columns), j.kind, j.cond, left_width)

    # Expand select list
    columns = []  # (header, expr)
    for item in q.select:
        if isinstance(item.expr, Star):
            for idx, cname in scope.star_columns(item.expr.qualifier):
                c = ColRef([cname])
                c.index = idx
                columns.append((cname, c))
        else:
            resolve_all(item.expr, scope)
            if item.alias is not None:
                header = item.alias
            elif isinstance(item.expr, ColRef):
                header = item.expr.name
            else:
                header = item.text
            columns.append((header, item.expr))

    # WHERE
    if q.where is not None:
        resolve_all(q.where, scope)
        if has_window(q.where):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in WHERE")
        if has_agg(q.where):
            raise QueryError("Aggregate functions are not allowed in WHERE")
        rows = [r for r in rows if truth(evaluate(q.where, r)) is True]

    # GROUP BY expressions
    for g in q.group_by:
        if has_window(g):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in GROUP BY")
    for g in q.group_by:
        if isinstance(g, Literal) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(columns):
                raise QueryError("GROUP BY position %d is out of range" % pos)
        elif not isinstance(g, ColRef):
            raise QueryError("GROUP BY supports column references only")
    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Literal):
            e = columns[g.value - 1][1]
            if not isinstance(e, ColRef):
                raise QueryError("GROUP BY position must refer to a column")
            group_exprs.append(e)
        else:
            try:
                g.index = scope.resolve(g)
            except QueryError:
                # maybe a select alias
                alias_match = [e for h, e in columns
                               if len(g.parts) == 1 and h.lower() == g.name.lower() and isinstance(e, ColRef)]
                if alias_match:
                    g.index = alias_match[0].index
                else:
                    raise
            group_exprs.append(g)
    group_idx = [g.index for g in group_exprs]

    # ORDER BY resolution
    order_specs = []  # (kind, value, desc, nulls) kind: 'out' -> output column index, 'expr'
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(columns):
                raise QueryError("ORDER BY position %d is out of range" % e.value)
            order_specs.append(("out", e.value - 1, oi))
            continue
        if isinstance(e, ColRef) and len(e.parts) == 1:
            hits = [i for i, (h, ex) in enumerate(columns)
                    if h.lower() == e.name.lower() and not isinstance(ex, ColRef)]
            alias_hits = [i for i, item in enumerate(columns) if item[0].lower() == e.name.lower()]
            if hits:
                order_specs.append(("out", hits[0], oi))
                continue
            try:
                e.index = scope.resolve(e)
            except QueryError:
                if alias_hits:
                    order_specs.append(("out", alias_hits[0], oi))
                    continue
                raise
            order_specs.append(("expr", e, oi))
            continue
        if isinstance(e, Literal):
            continue  # constant: no effect
        resolve_all(e, scope)
        order_specs.append(("expr", e, oi))

    if q.having is not None:
        resolve_all(q.having, scope)
        if has_window(q.having):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")

    select_exprs = [e for _, e in columns]
    order_exprs = [s[1] for s in order_specs if s[0] == "expr"]
    all_exprs = select_exprs + order_exprs + ([q.having] if q.having is not None else [])
    aggregate_mode = bool(q.group_by) or any(has_agg(e) for e in all_exprs)

    if q.distinct and order_exprs:
        # ORDER BY terms must appear in the select list for DISTINCT
        for e in order_exprs:
            if not (isinstance(e, ColRef) and any(isinstance(se, ColRef) and se.index == e.index
                                                  for se in select_exprs)):
                raise QueryError("ORDER BY expressions must appear in select list when using DISTINCT")

    wfuncs = []
    for e in all_exprs:
        for sub in walk(e):
            if isinstance(sub, WindowFunc):
                wfuncs.append(sub)

    contexts = []  # (row, values)
    if aggregate_mode:
        aggs = []
        for e in all_exprs:
            for sub in walk(e):
                if isinstance(sub, Agg):
                    sub.slot = len(aggs)
                    aggs.append(sub)
        # validate non-aggregated column references
        gset = set(group_idx)

        def check(expr, where):
            if isinstance(expr, Agg):
                if expr.arg is not None and has_agg(expr.arg):
                    raise QueryError("Nested aggregate functions are not allowed")
                return
            if isinstance(expr, ColRef):
                if expr.index not in gset:
                    raise QueryError("Column %s must appear in the GROUP BY clause or be used "
                                     "in an aggregate function" % ".".join(expr.parts))
                return
            for sub in direct_children(expr):
                check(sub, where)

        for e in select_exprs:
            check(e, "SELECT")
        for e in order_exprs:
            check(e, "ORDER BY")
        if q.having is not None:
            check(q.having, "HAVING")

        groups = {}
        order = []
        for r in rows:
            k = tuple(join_key(r[i]) for i in group_idx)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(r)
        if not q.group_by and not groups:
            groups[()] = []
            order.append(())
        group_list = []
        for k in order:
            grows = groups[k]
            rep = grows[0] if grows else (None,) * scope.width
            aggvals = [compute_agg(a, grows) for a in aggs]
            if q.having is not None and truth(evaluate(q.having, rep, aggvals)) is not True:
                continue
            gkey = tuple(rep[i] for i in group_idx)
            group_list.append((gkey, rep, aggvals))
        if not q.order_by and group_idx:
            group_list.sort(key=lambda g: tuple((v is None, sort_key(v)) if v is not None
                                                else (True, (0, Decimal(0), "")) for v in g[0]))
        for _, rep, aggvals in group_list:
            contexts.append((rep, aggvals))
        base = len(aggs)
    else:
        if q.having is not None:
            raise QueryError("HAVING requires GROUP BY or aggregate functions")
        for r in rows:
            contexts.append((r, []))
        base = 0
    for k, wf in enumerate(wfuncs):
        wf.slot = base + k
    if wfuncs:
        compute_windows(wfuncs, contexts)
    results = []  # (output values, order values)
    for r, vals in contexts:
        outv = [evaluate(e, r, vals) for e in select_exprs]
        ordv = [evaluate(e, r, vals) for e in order_exprs]
        results.append((outv, ordv))

    if q.distinct:
        seen = set()
        uniq = []
        for outv, ordv in results:
            k = tuple(join_key(v) for v in outv)
            if k not in seen:
                seen.add(k)
                uniq.append((outv, ordv))
        results = uniq

    if order_specs:
        # stable multi-key sort: apply keys from last to first
        expr_pos = 0
        keyfuncs = []
        for kind, val, oi in order_specs:
            if kind == "out":
                keyfuncs.append((lambda res, i=val: res[0][i], oi))
            else:
                keyfuncs.append((lambda res, i=expr_pos: res[1][i], oi))
                expr_pos += 1
        for getter, oi in reversed(keyfuncs):
            nulls_first = oi.nulls == "FIRST" if oi.nulls else oi.desc
            nonnull = [r for r in results if getter(r) is not None]
            nulls = [r for r in results if getter(r) is None]
            nonnull.sort(key=lambda r: sort_key(getter(r)), reverse=oi.desc)
            results = nulls + nonnull if nulls_first else nonnull + nulls

    if q.offset:
        results = results[q.offset:]
    if q.limit is not None:
        results = results[:q.limit]

    headers = [h for h, _ in columns]
    return headers, [r[0] for r in results]


def direct_children(expr):
    if isinstance(expr, Compare):
        return [expr.left, expr.right]
    if isinstance(expr, Logical):
        return list(expr.items)
    if isinstance(expr, Not):
        return [expr.expr]
    if isinstance(expr, Like):
        return [expr.left, expr.pattern]
    if isinstance(expr, IsNull):
        return [expr.expr]
    if isinstance(expr, InList):
        return [expr.expr] + list(expr.items)
    if isinstance(expr, Between):
        return [expr.expr, expr.low, expr.high]
    if isinstance(expr, WindowFunc):
        return ([expr.arg] if expr.arg is not None else []) + list(expr.spec.partition) + \
            [o.expr for o in expr.spec.order]
    return []


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(headers, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    if not headers:
        return ""
    hdr = [esc(h) for h in headers]
    body = [[esc(fmt_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in hdr]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def to_csv(headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    for r in rows:
        w.writerow(["" if v is None else fmt_value(v) for v in r])
    return buf.getvalue()


def read_sql(arg):
    if os.path.isfile(arg):
        try:
            with open(arg, encoding="utf-8") as fh:
                return fh.read()
        except OSError as e:
            raise QueryError("Cannot read SQL file %s: %s" % (arg, e))
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table>=<glob>; may be repeated")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")
    try:
        sharded = parse_sharded(args.sharded)
        if args.data is not None and not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        headers, rows = execute(q, args.data, sharded)
        if args.out:
            out_dir = os.path.dirname(os.path.abspath(args.out))
            os.makedirs(out_dir, exist_ok=True)
            with open(args.out, "w", newline="", encoding="utf-8") as fh:
                fh.write(to_csv(headers, rows))
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except WindowError as e:
        sys.stderr.write("Error: %s\n" % e)
        return e.code
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except OSError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
