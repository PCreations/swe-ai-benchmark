#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet, optionally gz/bz2 compressed)."""

import argparse
import glob as globmod
import bisect
import bz2
import csv
import gzip
import io
import json
import zlib
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation, localcontext


class QueryError(Exception):
    pass


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""
    group = "WINDOW_ERROR"
    code = 3

    def __init__(self, kind, msg):
        QueryError.__init__(self, msg)
        self.kind = kind  # INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR

    def __str__(self):
        return "%s: %s: %s" % (self.group, self.kind, QueryError.__str__(self))


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "TRUE", "FALSE", "IN", "BETWEEN", "CROSS", "NULLS", "FIRST", "LAST", "ALL",
}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Tok:
    __slots__ = ("kind", "value", "pos", "end")

    def __init__(self, kind, value, pos, end):
        self.kind = kind  # KW, IDENT, QIDENT, STR, NUM, OP, EOF
        self.value = value
        self.pos = pos
        self.end = end

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<num>\d+\.\d*|\.\d+|\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\])
  | (?P<op><>|!=|<=|>=|==|\|\||[=<>(),.*+\-/%;])
    """,
    re.VERBOSE | re.DOTALL,
)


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
        if kind == "ws":
            pass
        elif kind == "num":
            toks.append(Tok("NUM", text, pos, m.end()))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("KW", up, pos, m.end()))
            else:
                toks.append(Tok("IDENT", text, pos, m.end()))
        elif kind == "str":
            toks.append(Tok("STR", text[1:-1].replace("''", "'"), pos, m.end()))
        elif kind == "qident":
            q = text[0]
            body = text[1:-1]
            if q == '"':
                body = body.replace('""', '"')
            elif q == "`":
                body = body.replace("``", "`")
            toks.append(Tok("QIDENT", body, pos, m.end()))
        else:
            if text == "==":
                text = "="
            elif text == "<>":
                text = "!="
            toks.append(Tok("OP", text, pos, m.end()))
        pos = m.end()
    toks.append(Tok("EOF", None, n, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node:
    text = ""


class Literal(Node):
    def __init__(self, value):
        self.value = value


class ColumnRef(Node):
    def __init__(self, parts):
        self.parts = parts  # list of identifier strings
        self.resolved = None  # index into row

    @property
    def name(self):
        return self.parts[-1]


class Star(Node):
    def __init__(self, qualifier=None):
        self.qualifier = qualifier  # list of parts or None


class FuncCall(Node):
    def __init__(self, name, args, distinct=False, star=False):
        self.name = name.upper()
        self.args = args
        self.distinct = distinct
        self.star = star


class FrameBound:
    def __init__(self, kind, offset=None):
        self.kind = kind  # UNBOUNDED_PRECEDING, PRECEDING, CURRENT, FOLLOWING, UNBOUNDED_FOLLOWING
        self.offset = offset


class Frame:
    def __init__(self, mode, start, end):
        self.mode = mode  # ROWS, RANGE, GROUPS
        self.start = start
        self.end = end


class WindowCall(Node):
    def __init__(self, func, partition, order, frame):
        self.func = func  # FuncCall (aggregate or ranking)
        self.partition = partition  # list of expr
        self.order = order  # list of OrderItem
        self.frame = frame  # Frame or None
        self.values = None

    @property
    def name(self):
        return self.func.name


class Unary(Node):
    def __init__(self, op, operand):
        self.op = op
        self.operand = operand


class Binary(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Like(Node):
    def __init__(self, operand, pattern, negate):
        self.operand = operand
        self.pattern = pattern
        self.negate = negate


class IsNull(Node):
    def __init__(self, operand, negate):
        self.operand = operand
        self.negate = negate


class InList(Node):
    def __init__(self, operand, items, negate):
        self.operand = operand
        self.items = items
        self.negate = negate


class Between(Node):
    def __init__(self, operand, low, high, negate):
        self.operand = operand
        self.low = low
        self.high = high
        self.negate = negate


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
    def __init__(self, kind, table, on):
        self.kind = kind
        self.table = table
        self.on = on


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr = expr
        self.desc = desc
        self.nulls_first = nulls_first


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
        j = min(self.i + k, len(self.toks) - 1)
        return self.toks[j]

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
            self.error("Expected %s" % kw)
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error("Expected '%s'" % op)
        return self.advance()

    def error(self, msg):
        t = self.cur
        found = "end of query" if t.kind == "EOF" else repr(self.sql[t.pos:t.end])
        raise QueryError("Syntax error: %s, found %s at position %d" % (msg, found, t.pos))

    def ident(self, what="identifier"):
        t = self.cur
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        self.error("Expected %s" % what)

    # -- statement ---------------------------------------------------------

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items.append(self.select_item())
        while self.accept_op(","):
            q.items.append(self.select_item())
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER"):
                self.advance()
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            elif self.is_kw("CROSS"):
                self.advance()
                kind = "CROSS"
            elif self.is_op(","):
                self.advance()
                q.joins.append(Join("CROSS", self.table_ref(), None))
                continue
            if kind is None:
                break
            self.expect_kw("JOIN")
            t = self.table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.expr()
            q.joins.append(Join(kind, t, on))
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
        # LIMIT / OFFSET in either order
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.nonneg_int("LIMIT")
                if self.accept_op(","):  # LIMIT offset, count
                    q.offset = q.limit
                    q.limit = self.nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.cur.kind != "EOF":
            self.error("Unexpected token")
        return q

    def nonneg_int(self, what):
        t = self.cur
        if t.kind != "NUM" or not t.value.isdigit():
            self.error("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def select_item(self):
        start = self.cur.pos
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None, "*")
        # qualified star: a.b.*
        j = self.i
        parts = []
        while self.toks[j].kind in ("IDENT", "QIDENT") and self.toks[j + 1].kind == "OP" \
                and self.toks[j + 1].value == ".":
            parts.append(self.toks[j].value)
            j += 2
            if self.toks[j].kind == "OP" and self.toks[j].value == "*":
                self.i = j + 1
                return SelectItem(Star(parts), None, self.sql[start:self.toks[j].end])
        e = self.expr()
        text = self.sql[start:self.toks[self.i - 1].end].strip()
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind == "STR":
                alias = self.advance().value
            else:
                alias = self.ident("alias")
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return SelectItem(e, alias, text)

    def table_ref(self):
        parts = [self.ident("table name")]
        while self.accept_op("."):
            parts.append(self.ident("table name"))
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident("alias")
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return TableRef(".".join(parts), alias)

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

    # -- expressions ------------------------------------------------------

    def expr(self):
        start = self.cur.pos
        e = self.or_expr()
        e.text = self.sql[start:self.toks[self.i - 1].end].strip()
        return e

    def or_expr(self):
        left = self.and_expr()
        while self.accept_kw("OR"):
            left = Binary("OR", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.accept_kw("AND"):
            left = Binary("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Unary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        while True:
            if self.is_op("=", "!=", "<", "<=", ">", ">="):
                op = self.advance().value
                left = Binary(op, left, self.additive())
                continue
            negate = False
            save = self.i
            if self.is_kw("NOT") and self.peek().kind == "KW" and \
                    self.peek().value in ("LIKE", "IN", "BETWEEN"):
                self.advance()
                negate = True
            if self.accept_kw("LIKE"):
                left = Like(left, self.additive(), negate)
                continue
            if self.accept_kw("IN"):
                self.expect_op("(")
                items = [self.expr()]
                while self.accept_op(","):
                    items.append(self.expr())
                self.expect_op(")")
                left = InList(left, items, negate)
                continue
            if self.accept_kw("BETWEEN"):
                low = self.additive()
                self.expect_kw("AND")
                high = self.additive()
                left = Between(left, low, high, negate)
                continue
            self.i = save
            if self.accept_kw("IS"):
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-", "||"):
            op = self.advance().value
            left = Binary(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = Binary(op, left, self.unary())
        return left

    def unary(self):
        if self.accept_op("-"):
            operand = self.unary()
            if isinstance(operand, Literal) and isinstance(operand.value, (int, Decimal)) \
                    and not isinstance(operand.value, bool):
                return Literal(-operand.value)
            return Unary("-", operand)
        if self.accept_op("+"):
            return self.unary()
        return self.primary()

    # -- window functions -------------------------------------------------

    def is_word(self, *words, tok=None):
        t = self.cur if tok is None else tok
        return t.kind in ("IDENT", "KW") and t.value.upper() in words

    def at_over(self):
        if not self.is_word("OVER"):
            return False
        nxt = self.peek()
        if nxt.kind == "OP" and nxt.value == "(":
            return True
        if nxt.kind in ("IDENT", "QIDENT"):
            raise WindowError("INVALID_WINDOW_SPEC", "Named windows are not supported")
        return False

    def window_spec(self, fc):
        self.advance()  # OVER
        self.advance()  # (
        for a in fc.args:
            if any(isinstance(n, WindowCall) for n in walk(a)):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside window functions")
        partition = []
        order = []
        frame = None
        try:
            if self.is_word("PARTITION"):
                self.advance()
                self.expect_kw("BY")
                partition.append(self.expr())
                while self.accept_op(","):
                    partition.append(self.expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        for e in partition + [o.expr for o in order]:
            if any(isinstance(n, WindowCall) for n in walk(e)):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed inside a window specification")
            if any(isinstance(n, FuncCall) and n.name in RANKING for n in walk(e)):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed inside a window specification")
        if self.is_word("ROWS", "RANGE", "GROUPS"):
            frame = self.frame_clause()
        if not self.is_op(")"):
            t = self.cur
            found = "end of query" if t.kind == "EOF" else repr(self.sql[t.pos:t.end])
            if self.is_word("ROWS", "RANGE", "GROUPS", "UNBOUNDED", "PRECEDING", "FOLLOWING",
                            "CURRENT", "BETWEEN"):
                raise WindowError("FRAME_ERROR", "Invalid frame clause near %s" % found)
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Invalid window specification: expected ')', found %s at position %d"
                              % (found, t.pos))
        self.advance()
        return WindowCall(fc, partition, order, frame)

    def frame_bound(self):
        t = self.cur
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return FrameBound("UNBOUNDED_PRECEDING")
            if self.is_word("FOLLOWING"):
                self.advance()
                return FrameBound("UNBOUNDED_FOLLOWING")
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.advance()
            return FrameBound("CURRENT")
        neg = False
        if self.is_op("-"):
            self.advance()
            neg = True
        if self.cur.kind == "NUM":
            txt = self.advance().value
            val = int(txt) if txt.isdigit() else Decimal(txt)
            if neg:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            if self.is_word("PRECEDING"):
                self.advance()
                return FrameBound("PRECEDING", val)
            if self.is_word("FOLLOWING"):
                self.advance()
                return FrameBound("FOLLOWING", val)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        found = "end of query" if t.kind == "EOF" else repr(self.sql[t.pos:t.end])
        raise WindowError("FRAME_ERROR", "Invalid frame bound %s" % found)

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame BETWEEN clause")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = FrameBound("CURRENT")
        order_rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                      "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start.kind == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end.kind == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if order_rank[start.kind] > order_rank[end.kind]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        if mode in ("ROWS", "GROUPS"):
            for b in (start, end):
                if b.offset is not None and not isinstance(b.offset, int):
                    raise WindowError("FRAME_ERROR", "%s frame offset must be an integer" % mode)
        return Frame(mode, start, end)

    def primary(self):
        t = self.cur
        if t.kind == "NUM":
            self.advance()
            if re.fullmatch(r"\d+", t.value):
                return Literal(int(t.value))
            return Literal(Decimal(t.value))
        if t.kind == "STR":
            self.advance()
            return Literal(t.value)
        if t.kind == "KW":
            if t.value == "NULL":
                self.advance()
                return Literal(None)
            if t.value == "TRUE":
                self.advance()
                return Literal(True)
            if t.value == "FALSE":
                self.advance()
                return Literal(False)
        if self.accept_op("("):
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind in ("IDENT", "QIDENT"):
            # function call
            if t.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "(":
                name = self.advance().value
                self.advance()  # (
                up = name.upper()
                if up in RANKING:
                    if not self.is_op(")"):
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "%s() does not take arguments" % up)
                    self.advance()
                    fc = FuncCall(up, [])
                    if not self.at_over():
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "%s() requires an OVER clause" % up)
                    return self.window_spec(fc)
                if up not in AGGREGATES:
                    raise QueryError("Unsupported function: %s" % name)
                if self.is_op("*"):
                    if up != "COUNT":
                        self.error("'*' is only allowed in COUNT(*)")
                    self.advance()
                    self.expect_op(")")
                    fc = FuncCall(up, [], star=True)
                else:
                    distinct = bool(self.accept_kw("DISTINCT"))
                    if not distinct:
                        self.accept_kw("ALL")
                    arg = self.expr()
                    self.expect_op(")")
                    fc = FuncCall(up, [arg], distinct=distinct)
                if self.at_over():
                    return self.window_spec(fc)
                for a in fc.args:
                    if any(isinstance(n, WindowCall) for n in walk(a)):
                        raise WindowError("NESTED_WINDOW_ERROR",
                                          "Window functions cannot be nested inside aggregate "
                                          "function %s" % fc.name)
                return fc
            parts = [self.advance().value]
            while self.is_op(".") and self.peek().kind in ("IDENT", "QIDENT"):
                self.advance()
                parts.append(self.advance().value)
            return ColumnRef(parts)
        self.error("Expected expression")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


FORMAT_EXTS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
COMPRESS_EXTS = (".gz", ".bz2")


def split_data_name(fname):
    """Return (base, format, compression) for a supported data file, else None."""
    low = fname.lower()
    comp = None
    for c in COMPRESS_EXTS:
        if low.endswith(c):
            comp = c[1:]
            fname = fname[: -len(c)]
            low = low[: -len(c)]
            break
    for ext in FORMAT_EXTS:
        if low.endswith(ext) and len(fname) > len(ext):
            return fname[: -len(ext)], ext[1:], comp
    return None


def table_name_for(rel_path):
    rel_path = rel_path.replace(os.sep, "/")
    parts = rel_path.split("/")
    fname = parts[-1]
    info = split_data_name(fname)
    base = info[0] if info else fname
    parts = [p.replace(".", "_") for p in parts[:-1]] + [base.replace(".", "_")]
    return ".".join(parts)


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            full = os.path.join(root, f)
            rel = os.path.relpath(full, data_dir)
            tables.setdefault(table_name_for(rel), []).append((full, info[1], info[2]))
    return tables


def is_canonical_int(s):
    if not INT_RE.match(s):
        return False
    body = s.lstrip("+-")
    return body == "0" or not body.startswith("0")


def convert_column(values):
    """Infer a type for a column and convert values. Empty strings are NULL."""
    non_null = [v for v in values if v is not None]
    if non_null and all(is_canonical_int(v) for v in non_null):
        return [None if v is None else int(v) for v in values]
    if non_null and all(NUM_RE.match(v) for v in non_null):
        try:
            return [None if v is None else Decimal(v) for v in values]
        except InvalidOperation:
            pass
    return values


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


def check_header(header, path):
    if any(h == "" for h in header):
        raise QueryError("Invalid file '%s': empty column name" % path)
    if len(set(header)) != len(header):
        raise QueryError("Invalid file '%s': duplicate column names" % path)


def load_delimited(path, comp, delimiter, allow_empty=False, raw_strings=False):
    kind = "TSV" if delimiter == "\t" else "CSV"
    with open_text(path, comp) as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        header = None
        for row in reader:
            if row and any(c.strip() for c in row):
                header = row
                break
        if header is None:
            if allow_empty:
                return [], [], 0
            raise QueryError("Invalid %s file '%s': missing header" % (kind, path))
        header = [h.strip() for h in header]
        if any(h == "" for h in header):
            raise QueryError("Invalid %s file '%s': empty column name in header" % (kind, path))
        ncol = len(header)
        raw = []
        for row in reader:
            if not row or (len(row) == 1 and row[0].strip() == ""):
                continue
            if len(row) < ncol:
                row = row + [""] * (ncol - len(row))
            elif len(row) > ncol:
                row = row[:ncol]
            raw.append([None if c.strip() == "" else c.strip() for c in row])
    if raw_strings:
        return header, [[r[i] for r in raw] for i in range(ncol)], len(raw)
    cols = [convert_column([r[i] for r in raw]) for i in range(ncol)]
    return header, cols, len(raw)


def native_value(v):
    """Normalise a value coming from a typed source (JSON / Parquet)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, Decimal):
        if not v.is_finite():
            return None
        if v == v.to_integral_value() and v.as_tuple().exponent >= 0:
            return int(v)
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        if v.is_integer() and abs(v) < 1e18:
            return Decimal(int(v))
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
    if hasattr(v, "isoformat"):
        return str(v)
    return str(v)


def records_to_columns(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON file '%s': expected objects" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    cols = [[native_value(rec.get(h)) for rec in records] for h in header]
    return header, cols, len(records)


def load_json(path, comp):
    try:
        with open_text(path, comp) as fh:
            data = json.loads(fh.read(), parse_float=Decimal)
    except ValueError as e:
        raise QueryError("Invalid JSON file '%s': %s" % (path, e))
    if isinstance(data, list):
        if data and all(isinstance(r, list) for r in data):
            raise QueryError("Invalid JSON file '%s': expected objects" % path)
        return records_to_columns(data, path)
    if isinstance(data, dict):
        # pandas "split" orient
        if set(data.keys()) >= {"columns", "data"} and isinstance(data.get("columns"), list) \
                and isinstance(data.get("data"), list) and set(data.keys()) <= {"columns", "data", "index"}:
            header = [str(c) for c in data["columns"]]
            rows = data["data"]
            cols = [[native_value(r[i] if i < len(r) else None) for r in rows]
                    for i in range(len(header))]
            return header, cols, len(rows)
        # pandas "table" orient
        if isinstance(data.get("schema"), dict) and isinstance(data.get("data"), list):
            return records_to_columns(data["data"], path)
        header = list(data.keys())
        if not header:
            return [], [], 0
        vals = list(data.values())
        if all(isinstance(v, list) for v in vals):
            n = max(len(v) for v in vals)
            cols = [[native_value(v[i] if i < len(v) else None) for i in range(n)] for v in vals]
            return header, cols, n
        if all(isinstance(v, dict) for v in vals):
            # column -> {index -> value}
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            cols = [[native_value(v.get(k)) for k in index] for v in vals]
            return header, cols, len(index)
        # single record
        return records_to_columns([data], path)
    raise QueryError("Invalid JSON file '%s': unsupported structure" % path)


def load_jsonl(path, comp):
    records = []
    with open_text(path, comp) as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line, parse_float=Decimal))
            except ValueError as e:
                raise QueryError("Invalid JSONL file '%s' line %d: %s" % (path, lineno, e))
    return records_to_columns(records, path)


def load_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if comp:
            with open_binary(path, comp) as fh:
                buf = fh.read()
            tbl = pq.read_table(io.BytesIO(buf))
        else:
            tbl = pq.read_table(path)
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Invalid Parquet file '%s': %s" % (path, e))
    header = [str(n) for n in tbl.column_names]
    # drop pandas index columns that were stored implicitly
    keep = [i for i, h in enumerate(header) if not (h.startswith("__index_level_") and h.endswith("__"))]
    cols = []
    for i in keep:
        col = tbl.column(i).to_pylist()
        cols.append([native_value(v) for v in col])
    header = [header[i] for i in keep]
    return header, cols, tbl.num_rows


def load_file(path, fmt, comp, allow_empty=False, raw_strings=False):
    try:
        if fmt == "csv":
            res = load_delimited(path, comp, ",", allow_empty, raw_strings)
        elif fmt == "tsv":
            res = load_delimited(path, comp, "\t", allow_empty, raw_strings)
        elif fmt == "json":
            res = load_json(path, comp)
        elif fmt == "jsonl":
            res = load_jsonl(path, comp)
        else:
            res = load_parquet(path, comp)
    except UnicodeDecodeError:
        raise QueryError("Could not decode file '%s'" % path)
    except csv.Error as e:
        raise QueryError("Invalid file '%s': %s" % (path, e))
    except (OSError, EOFError, zlib.error) as e:
        raise QueryError("Could not read file '%s': %s" % (path, e))
    header = [str(h) for h in res[0]]
    check_header(header, path)
    return header, res[1], res[2]


def load_table(name, sources, allow_empty=False):
    """Concatenate files into one table. Delimited (untyped) sources have
    their types inferred over all of their values combined."""
    header = None
    first_path = None
    parts = []  # (is_raw_strings, columns-in-header-order)
    multi = len(sources) > 1
    for path, fmt, comp in sources:
        is_raw = fmt in ("csv", "tsv") and multi
        h, c, n = load_file(path, fmt, comp, allow_empty=allow_empty or multi, raw_strings=is_raw)
        if not h and n == 0:
            continue  # empty file contributes nothing
        if header is None:
            header, first_path = h, path
            parts.append((is_raw, [list(x) for x in c]))
            continue
        if h != header:
            if sorted(h) == sorted(header):
                idx = {col: i for i, col in enumerate(h)}
                c = [c[idx[col]] for col in header]
            else:
                raise QueryError(
                    "Files for table '%s' have different columns: '%s' has [%s] but '%s' has [%s]"
                    % (name, first_path, ", ".join(header), path, ", ".join(h)))
        parts.append((is_raw, [list(x) for x in c]))
    if header is None:
        return Table(name, [], [])
    ncol = len(header)
    cols = []
    for i in range(ncol):
        raw_vals = [v for is_raw, pc in parts if is_raw for v in pc[i]]
        conv = iter(convert_column(raw_vals)) if raw_vals else iter(())
        col = []
        for is_raw, pc in parts:
            if is_raw:
                for _ in pc[i]:
                    col.append(next(conv))
            else:
                col.extend(pc[i])
        cols.append(col)
    nrows = len(cols[0]) if ncol else 0
    rows = [tuple(cols[i][r] for i in range(ncol)) for r in range(nrows)]
    return Table(name, header, rows)


# ---------------------------------------------------------------------------
# Values & comparisons
# ---------------------------------------------------------------------------

def is_number(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    if is_number(v):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.match(s):
            return int(s)
        if NUM_RE.match(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def coerce_pair(a, b):
    """Bring two non-null values to comparable types."""
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a, b
    if is_number(a) and is_number(b):
        return a, b
    if is_number(a) or is_number(b):
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            return na, nb
        return str(fmt_value(a)), str(fmt_value(b))
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    return str(fmt_value(a)), str(fmt_value(b))


def compare(a, b):
    a, b = coerce_pair(a, b)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def like_to_regex(pattern):
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "%":
            out.append(".*")
        elif c == "_":
            out.append(".")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


_like_cache = {}


def like_match(value, pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        rx = like_to_regex(pattern)
        _like_cache[pattern] = rx
    return rx.match(value) is not None


def fmt_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent > 0:
            return str(int(v))
        s = format(v, "f")
        return s
    return str(v)


def hash_key(v):
    if v is None:
        return None
    if isinstance(v, str):
        n = to_number(v)
        if n is not None:
            return ("n", n)
        return ("s", v)
    if is_number(v):
        return ("n", v)
    return ("o", v)


# ---------------------------------------------------------------------------
# Scope & evaluation
# ---------------------------------------------------------------------------

class ColumnInfo:
    def __init__(self, qualifiers, name, table_index):
        self.qualifiers = qualifiers  # list of strings that may qualify this column
        self.name = name
        self.table_index = table_index


class Scope:
    def __init__(self):
        self.columns = []
        self.sources = []  # (alias_or_name, [names], start, end)

    def add_table(self, table, alias):
        quals = [alias] if alias else [table.name]
        extra = [table.name] if alias else []
        if "." in table.name:
            extra.append(table.name.rsplit(".", 1)[1])
        start = len(self.columns)
        for c in table.columns:
            self.columns.append(ColumnInfo(quals + extra, c, len(self.sources)))
        self.sources.append((quals, start, len(self.columns), table, alias))

    def find(self, parts):
        """Return list of matching column indexes."""
        name = parts[-1]
        qual = ".".join(parts[:-1]) if len(parts) > 1 else None

        def matches(exact):
            res = []
            for idx, ci in enumerate(self.columns):
                cname_ok = ci.name == name if exact else ci.name.lower() == name.lower()
                if not cname_ok:
                    continue
                if qual is not None:
                    if exact:
                        ok = qual in ci.qualifiers
                    else:
                        ok = qual.lower() in [q.lower() for q in ci.qualifiers]
                    if not ok:
                        continue
                res.append(idx)
            return res

        res = matches(True)
        if not res:
            res = matches(False)
        if qual is not None and len(res) > 1:
            # Prefer alias qualifiers over bare table names (self joins etc.)
            primary = [i for i in res if self.columns[i].qualifiers[0] == qual or
                       self.columns[i].qualifiers[0].lower() == qual.lower()]
            if primary:
                res = primary
        return res

    def resolve(self, parts):
        res = self.find(parts)
        if not res:
            raise QueryError("Unknown column: %s" % ".".join(parts))
        if len(res) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
        return res[0]

    def star_indexes(self, qualifier):
        if qualifier is None:
            return list(range(len(self.columns)))
        q = ".".join(qualifier)
        for quals, start, end, table, alias in self.sources:
            if q in quals or q.lower() in [x.lower() for x in quals]:
                return list(range(start, end))
        for quals, start, end, table, alias in self.sources:
            if table.name == q or table.name.lower() == q.lower():
                return list(range(start, end))
        raise QueryError("Unknown table in %s.*" % q)


def walk(node):
    yield node
    for child in children(node):
        for n in walk(child):
            yield n


def children(node):
    if isinstance(node, FuncCall):
        return node.args
    if isinstance(node, WindowCall):
        return list(node.func.args) + list(node.partition) + [o.expr for o in node.order]
    if isinstance(node, Unary):
        return [node.operand]
    if isinstance(node, Binary):
        return [node.left, node.right]
    if isinstance(node, Like):
        return [node.operand, node.pattern]
    if isinstance(node, IsNull):
        return [node.operand]
    if isinstance(node, InList):
        return [node.operand] + node.items
    if isinstance(node, Between):
        return [node.operand, node.low, node.high]
    return []


def contains_aggregate(node):
    return any(isinstance(n, FuncCall) and n.name in AGGREGATES for n in walk(node))


def contains_window(node):
    return any(isinstance(n, WindowCall) for n in walk(node))


def reject_window(node, clause):
    if node is not None and contains_window(node):
        raise WindowError("INVALID_WINDOW_SPEC",
                          "Window functions are not allowed in %s" % clause)


class Evaluator:
    """Evaluates expressions; in group mode aggregates are computed over group rows."""

    ctx = 0  # index of the current output context (for precomputed window values)

    def eval(self, node, row, group=None):
        t = type(node)
        if t is ColumnRef:
            return row[node.resolved]
        if t is Literal:
            return node.value
        if t is Binary:
            op = node.op
            if op == "AND":
                l = truth(self.eval(node.left, row, group))
                if l is False:
                    return False
                r = truth(self.eval(node.right, row, group))
                if r is False:
                    return False
                if l is None or r is None:
                    return None
                return True
            if op == "OR":
                l = truth(self.eval(node.left, row, group))
                if l is True:
                    return True
                r = truth(self.eval(node.right, row, group))
                if r is True:
                    return True
                if l is None or r is None:
                    return None
                return False
            a = self.eval(node.left, row, group)
            b = self.eval(node.right, row, group)
            if a is None or b is None:
                return None
            if op in ("=", "!=", "<", "<=", ">", ">="):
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
            if op == "||":
                return fmt_value(a) + fmt_value(b)
            na, nb = to_number(a), to_number(b)
            if na is None or nb is None:
                raise QueryError("Arithmetic on non-numeric values in %s" % node.text)
            if op == "+":
                return na + nb
            if op == "-":
                return na - nb
            if op == "*":
                return na * nb
            if nb == 0:
                return None
            if op == "/":
                if isinstance(na, int) and isinstance(nb, int):
                    q = abs(na) // abs(nb)
                    return q if (na >= 0) == (nb >= 0) else -q
                return Decimal(na) / Decimal(nb)
            if op == "%":
                return Decimal(na) % Decimal(nb) if not (isinstance(na, int) and isinstance(nb, int)) \
                    else int(na - nb * int(na / nb))
        if t is Unary:
            v = self.eval(node.operand, row, group)
            if node.op == "NOT":
                v = truth(v)
                return None if v is None else (not v)
            if v is None:
                return None
            n = to_number(v)
            if n is None:
                raise QueryError("Cannot negate non-numeric value")
            return -n
        if t is Like:
            v = self.eval(node.operand, row, group)
            p = self.eval(node.pattern, row, group)
            if v is None or p is None:
                return None
            r = like_match(fmt_value(v), fmt_value(p))
            return (not r) if node.negate else r
        if t is IsNull:
            v = self.eval(node.operand, row, group)
            r = v is None
            return (not r) if node.negate else r
        if t is InList:
            v = self.eval(node.operand, row, group)
            if v is None:
                return None
            saw_null = False
            for item in node.items:
                x = self.eval(item, row, group)
                if x is None:
                    saw_null = True
                    continue
                if compare(v, x) == 0:
                    return not node.negate
            if saw_null:
                return None
            return node.negate
        if t is Between:
            v = self.eval(node.operand, row, group)
            lo = self.eval(node.low, row, group)
            hi = self.eval(node.high, row, group)
            if v is None or lo is None or hi is None:
                return None
            r = compare(v, lo) >= 0 and compare(v, hi) <= 0
            return (not r) if node.negate else r
        if t is FuncCall:
            if group is None:
                raise QueryError("Aggregate function %s not allowed here" % node.name)
            return self.aggregate(node, group)
        if t is WindowCall:
            if node.values is None:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window function %s is not allowed here" % node.name)
            return node.values[self.ctx]
        raise QueryError("Cannot evaluate expression")

    def aggregate(self, node, rows):
        if node.star:
            return len(rows)
        arg = node.args[0]
        vals = []
        for r in rows:
            v = self.eval(arg, r, None)
            if v is not None:
                vals.append(v)
        if node.distinct:
            seen = set()
            uniq = []
            for v in vals:
                k = hash_key(v)
                if k not in seen:
                    seen.add(k)
                    uniq.append(v)
            vals = uniq
        name = node.name
        if name == "COUNT":
            return len(vals)
        if not vals:
            return None
        if name in ("SUM", "AVG"):
            nums = []
            for v in vals:
                n = to_number(v)
                if n is None:
                    raise QueryError("%s requires numeric values, got %r" % (name, v))
                nums.append(n)
            total = sum(nums[1:], nums[0])
            if name == "SUM":
                return total
            return Decimal(total) / Decimal(len(nums))
        if name == "MIN":
            return functools.reduce(lambda a, b: b if compare(b, a) < 0 else a, vals)
        if name == "MAX":
            return functools.reduce(lambda a, b: b if compare(b, a) > 0 else a, vals)
        raise QueryError("Unsupported aggregate %s" % name)


class WindowAcc:
    """Incremental accumulator for aggregate window functions."""

    def __init__(self, name, distinct):
        self.name = name
        self.distinct = distinct
        self.seen = set() if distinct else None
        self.count = 0
        self.total = None
        self.best = None

    def add(self, v):
        if v is None:
            return
        if self.distinct:
            k = hash_key(v)
            if k in self.seen:
                return
            self.seen.add(k)
        self.count += 1
        name = self.name
        if name in ("SUM", "AVG"):
            n = to_number(v)
            if n is None:
                raise QueryError("%s requires numeric values, got %r" % (name, v))
            self.total = n if self.total is None else self.total + n
        elif name == "MIN":
            if self.best is None or compare(v, self.best) < 0:
                self.best = v
        elif name == "MAX":
            if self.best is None or compare(v, self.best) > 0:
                self.best = v

    def result(self):
        name = self.name
        if name == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if name == "SUM":
            return self.total
        if name == "AVG":
            d = Decimal(self.total) / Decimal(self.count)
            with localcontext() as c:
                c.prec = 15
                d = (+d).normalize()
            return d
        return self.best


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_number(v):
        return v != 0
    if isinstance(v, str):
        n = to_number(v)
        if n is not None:
            return n != 0
        low = v.lower()
        if low in ("true", "t", "yes"):
            return True
        if low in ("false", "f", "no"):
            return False
        raise QueryError("Cannot use string value %r as a boolean" % v)
    return bool(v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def sort_cmp_factory(specs):
    """specs: list of (desc, nulls_first). Rows are compared on key tuples."""

    def cmp(ka, kb):
        for (desc, nulls_first), a, b in zip(specs, ka, kb):
            if a is None and b is None:
                continue
            nf = nulls_first if nulls_first is not None else False
            if a is None:
                return -1 if nf else 1
            if b is None:
                return 1 if nf else -1
            c = compare(a, b)
            if c != 0:
                return -c if desc else c
        return 0

    return cmp


class Executor:
    def __init__(self, data_dir, sharded=None):
        if data_dir is not None:
            if not os.path.isdir(data_dir):
                raise QueryError("Data directory not found: %s" % data_dir)
            self.paths = discover_tables(data_dir)
        else:
            self.paths = {}
        self.cache = {}
        self.sharded = set()
        for tname, sources in (sharded or []):
            # sharded definitions override discovered tables of the same name
            for k in list(self.paths):
                if k.lower() == tname.lower():
                    del self.paths[k]
            self.paths[tname] = sources
            self.sharded.add(tname)
        self.ev = Evaluator()

    def get_table(self, name):
        path = self.paths.get(name)
        if path is None:
            for k, p in self.paths.items():
                if k.lower() == name.lower():
                    name, path = k, p
                    break
        if path is None:
            # allow referencing a dotted file name literally (e.g. my.file -> my_file)
            alt = name.replace(".", "_")
            for k, p in self.paths.items():
                if k.replace(".", "_").lower() == alt.lower() and k.count(".") == 0:
                    name, path = k, p
                    break
        if path is None:
            raise QueryError("Unknown table: %s" % name)
        if name not in self.cache:
            self.cache[name] = load_table(name, path, allow_empty=name in self.sharded)
        return self.cache[name]

    # -- resolution helpers ----------------------------------------------

    def bind(self, node, scope, aliases=None, allow_agg=True, clause="expression"):
        """Resolve column refs. aliases: dict name->expr for alias substitution.
        Returns possibly-substituted node."""
        if isinstance(node, ColumnRef):
            if len(node.parts) == 1 and aliases is not None:
                found = scope.find(node.parts)
                if not found:
                    key = node.parts[0]
                    a = aliases.get(key)
                    if a is None:
                        for k, v in aliases.items():
                            if k.lower() == key.lower():
                                a = v
                                break
                    if a is not None:
                        return a
            node.resolved = scope.resolve(node.parts)
            return node
        if isinstance(node, WindowCall):
            if not allow_agg:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are not allowed in %s" % clause)
            node.func.args = [self.bind(a, scope, None, True, "window function arguments")
                              for a in node.func.args]
            node.partition = [self.bind(p, scope, None, True, "PARTITION BY")
                              for p in node.partition]
            for o in node.order:
                o.expr = self.bind(o.expr, scope, None, True, "window ORDER BY")
            fr = node.frame
            if fr is not None and node.name not in RANKING:
                has_offset = any(b.kind in ("PRECEDING", "FOLLOWING") for b in (fr.start, fr.end))
                if fr.mode == "RANGE" and has_offset and len(node.order) != 1:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset PRECEDING/FOLLOWING requires exactly "
                                      "one ORDER BY column")
                if fr.mode == "GROUPS" and not node.order:
                    raise WindowError("FRAME_ERROR", "GROUPS mode requires an ORDER BY clause")
            return node
        if isinstance(node, FuncCall):
            if not allow_agg:
                raise QueryError("Aggregate functions are not allowed in %s" % clause)
            for a in node.args:
                if contains_aggregate(a):
                    raise QueryError("Nested aggregate functions are not allowed")
            node.args = [self.bind(a, scope, None, False, "aggregate arguments") for a in node.args]
            return node
        if isinstance(node, Unary):
            node.operand = self.bind(node.operand, scope, aliases, allow_agg, clause)
        elif isinstance(node, Binary):
            node.left = self.bind(node.left, scope, aliases, allow_agg, clause)
            node.right = self.bind(node.right, scope, aliases, allow_agg, clause)
        elif isinstance(node, Like):
            node.operand = self.bind(node.operand, scope, aliases, allow_agg, clause)
            node.pattern = self.bind(node.pattern, scope, aliases, allow_agg, clause)
        elif isinstance(node, IsNull):
            node.operand = self.bind(node.operand, scope, aliases, allow_agg, clause)
        elif isinstance(node, InList):
            node.operand = self.bind(node.operand, scope, aliases, allow_agg, clause)
            node.items = [self.bind(i, scope, aliases, allow_agg, clause) for i in node.items]
        elif isinstance(node, Between):
            node.operand = self.bind(node.operand, scope, aliases, allow_agg, clause)
            node.low = self.bind(node.low, scope, aliases, allow_agg, clause)
            node.high = self.bind(node.high, scope, aliases, allow_agg, clause)
        return node

    def check_grouped(self, node, group_idx, clause):
        """Ensure column references outside aggregates are group keys."""
        if isinstance(node, FuncCall):
            return
        if isinstance(node, ColumnRef):
            if node.resolved not in group_idx:
                raise QueryError(
                    "Column '%s' in %s must appear in the GROUP BY clause or be used in an "
                    "aggregate function" % (".".join(node.parts), clause))
            return
        for c in children(node):
            self.check_grouped(c, group_idx, clause)

    # -- main -------------------------------------------------------------

    def run(self, q):
        scope = Scope()
        base = self.get_table(q.table.name)
        scope.add_table(base, q.table.alias)
        rows = list(base.rows)
        width = len(base.columns)
        seen_names = {(q.table.alias or base.name).lower()}

        for j in q.joins:
            t = self.get_table(j.table.name)
            nm = (j.table.alias or t.name).lower()
            if nm in seen_names:
                raise QueryError("Duplicate table name/alias '%s'; use an alias" % nm)
            seen_names.add(nm)
            scope.add_table(t, j.table.alias)
            rows = self.do_join(rows, width, t, j, scope)
            width += len(t.columns)

        # select list expansion
        items = []  # (expr, header)
        for it in q.items:
            if isinstance(it.expr, Star):
                for idx in scope.star_indexes(it.expr.qualifier):
                    cr = ColumnRef([scope.columns[idx].name])
                    cr.resolved = idx
                    cr.text = scope.columns[idx].name
                    items.append((cr, scope.columns[idx].name))
                continue
            e = self.bind(it.expr, scope, None, True, "SELECT")
            if it.alias is not None:
                header = it.alias
            elif isinstance(e, ColumnRef):
                header = scope.columns[e.resolved].name
            else:
                header = it.text
            items.append((e, header))

        alias_map = {}
        for e, header in items:
            alias_map.setdefault(header, e)

        if q.where is not None:
            reject_window(q.where, "WHERE")
            if contains_aggregate(q.where):
                raise QueryError("Aggregate functions are not allowed in WHERE")
            self.bind(q.where, scope, None, False, "WHERE")
            rows = [r for r in rows if truth(self.ev.eval(q.where, r)) is True]

        group_exprs = []
        for g in q.group_by:
            reject_window(g, "GROUP BY")
            if contains_aggregate(g):
                raise QueryError("Aggregate functions are not allowed in GROUP BY")
            if isinstance(g, Literal) and isinstance(g.value, int) and not isinstance(g.value, bool):
                pos = g.value
                if pos < 1 or pos > len(items):
                    raise QueryError("GROUP BY position %d is out of range" % pos)
                g = items[pos - 1][0]
                reject_window(g, "GROUP BY")
                if contains_aggregate(g):
                    raise QueryError("Cannot GROUP BY an aggregate")
            else:
                g = self.bind(g, scope, alias_map, False, "GROUP BY")
                reject_window(g, "GROUP BY")
            group_exprs.append(g)

        having = None
        if q.having is not None:
            reject_window(q.having, "HAVING")
            having = self.bind(q.having, scope, alias_map, True, "HAVING")
            reject_window(having, "HAVING")

        # ORDER BY binding
        order_specs = []  # (kind, value): ("out", idx) or ("expr", node)
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if e.value < 1 or e.value > len(items):
                    raise QueryError("ORDER BY position %d is out of range" % e.value)
                order_specs.append(("out", e.value - 1))
                continue
            if isinstance(e, ColumnRef) and len(e.parts) == 1:
                hits = [i for i, (_, h) in enumerate(items) if h == e.parts[0]]
                if not hits:
                    hits = [i for i, (_, h) in enumerate(items) if h.lower() == e.parts[0].lower()]
                if hits:
                    # prefer alias only if it is not shadowed ambiguously
                    order_specs.append(("out", hits[0]))
                    continue
            # match select text
            hits = [i for i, (ex, h) in enumerate(items) if ex.text and ex.text == e.text]
            if hits and not isinstance(e, ColumnRef):
                order_specs.append(("out", hits[0]))
                continue
            e = self.bind(e, scope, alias_map, True, "ORDER BY")
            order_specs.append(("expr", e))

        grouped = bool(group_exprs) or any(contains_aggregate(e) for e, _ in items) or \
            (having is not None) or any(k == "expr" and contains_aggregate(v)
                                        for k, v in order_specs)

        out_rows = []  # (values, sortkeys)
        if grouped:
            col_keys = set()
            for g in group_exprs:
                if isinstance(g, ColumnRef):
                    col_keys.add(g.resolved)
            group_texts = [g.text for g in group_exprs]

            def check(node, clause):
                # Allow whole expressions that equal a group expression
                if node.text and node.text in group_texts and not isinstance(node, ColumnRef):
                    return
                if isinstance(node, FuncCall):
                    return
                if isinstance(node, ColumnRef):
                    if node.resolved not in col_keys:
                        raise QueryError(
                            "Column '%s' must appear in the GROUP BY clause or be used in an "
                            "aggregate function" % ".".join(node.parts))
                    return
                for c in children(node):
                    check(c, clause)

            for e, _ in items:
                check(e, "SELECT")
            if having is not None:
                check(having, "HAVING")
            for k, v in order_specs:
                if k == "expr":
                    check(v, "ORDER BY")

            groups = {}
            order = []
            if group_exprs:
                for r in rows:
                    kv = tuple(self.ev.eval(g, r) for g in group_exprs)
                    key = tuple(hash_key(v) for v in kv)
                    if key not in groups:
                        groups[key] = (kv, [])
                        order.append(key)
                    groups[key][1].append(r)
                # default: sort groups by their keys
                gcmp = sort_cmp_factory([(False, False)] * len(group_exprs))
                order.sort(key=functools.cmp_to_key(lambda a, b: gcmp(groups[a][0], groups[b][0])))
                group_list = [groups[k][1] for k in order]
            else:
                group_list = [rows]
            null_row = tuple([None] * width)
            contexts = []
            for grows in group_list:
                rep = grows[0] if grows else null_row
                if having is not None and truth(self.ev.eval(having, rep, grows)) is not True:
                    continue
                contexts.append((rep, grows))
        else:
            contexts = [(r, None) for r in rows]

        windows = []
        seen_w = set()
        for e in [e for e, _ in items] + [v for k, v in order_specs if k == "expr"]:
            for n in walk(e):
                if isinstance(n, WindowCall) and id(n) not in seen_w:
                    seen_w.add(id(n))
                    windows.append(n)
        if windows:
            self.compute_windows(windows, contexts)

        for ci, (rep, grows) in enumerate(contexts):
            self.ev.ctx = ci
            vals = [self.ev.eval(e, rep, grows) for e, _ in items]
            keys = [vals[v] if k == "out" else self.ev.eval(v, rep, grows)
                    for k, v in order_specs]
            out_rows.append((vals, keys))

        if q.distinct:
            seen = set()
            uniq = []
            for vals, keys in out_rows:
                k = tuple(hash_key(v) for v in vals)
                if k in seen:
                    continue
                seen.add(k)
                uniq.append((vals, keys))
            out_rows = uniq

        if order_specs:
            cmp = sort_cmp_factory([(oi.desc, oi.nulls_first) for oi in q.order_by])
            out_rows.sort(key=functools.cmp_to_key(lambda a, b: cmp(a[1], b[1])))

        start = q.offset or 0
        out_rows = out_rows[start:]
        if q.limit is not None:
            out_rows = out_rows[:q.limit]

        headers = [h for _, h in items]
        return headers, [v for v, _ in out_rows]

    # -- window functions -------------------------------------------------

    def compute_windows(self, windows, contexts):
        """Compute each window function's value for every context (output row).
        Windows are evaluated in order; rows keep the order produced by the
        previous window as a tiebreaker (stable sorting)."""
        ev = self.ev
        n = len(contexts)
        current = list(range(n))
        for w in windows:
            np_ = len(w.partition)
            specs = [(False, None)] * np_ + [(o.desc, o.nulls_first) for o in w.order]
            keys = []
            for rep, grows in contexts:
                keys.append(tuple(ev.eval(p, rep, grows) for p in w.partition) +
                            tuple(ev.eval(o.expr, rep, grows) for o in w.order))
            if specs:
                cmp = sort_cmp_factory(specs)
                current = sorted(current, key=functools.cmp_to_key(
                    lambda a, b: cmp(keys[a], keys[b])))
            pcmp = sort_cmp_factory(specs[:np_])
            ocmp = sort_cmp_factory(specs[np_:])
            arg_vals = None
            if w.name in AGGREGATES:
                if w.func.star:
                    arg_vals = [1] * n
                else:
                    arg = w.func.args[0]
                    arg_vals = [ev.eval(arg, rep, grows) for rep, grows in contexts]
            values = [None] * n
            i = 0
            while i < n:
                j = i + 1
                if np_:
                    while j < n and pcmp(keys[current[i]][:np_], keys[current[j]][:np_]) == 0:
                        j += 1
                else:
                    j = n
                part = current[i:j]
                okeys = [keys[c][np_:] for c in part]
                res = self.window_partition(w, part, okeys, ocmp, arg_vals)
                for c, v in zip(part, res):
                    values[c] = v
                i = j
            w.values = values

    def window_partition(self, w, part, okeys, ocmp, arg_vals):
        m = len(part)
        # peer groups
        peer_start = [0] * m
        peer_end = [0] * m
        gid = [0] * m
        group_bounds = []  # (start, end) per group
        k = 0
        g = 0
        while k < m:
            e = k + 1
            if w.order:
                while e < m and ocmp(okeys[k], okeys[e]) == 0:
                    e += 1
            else:
                e = m
            for x in range(k, e):
                peer_start[x] = k
                peer_end[x] = e - 1
                gid[x] = g
            group_bounds.append((k, e - 1))
            g += 1
            k = e
        name = w.name
        if name == "ROW_NUMBER":
            return list(range(1, m + 1))
        if name == "RANK":
            return [peer_start[x] + 1 for x in range(m)]
        if name == "DENSE_RANK":
            return [gid[x] + 1 for x in range(m)]

        vals = [arg_vals[c] for c in part]
        fr = w.frame
        bounds = []
        if fr is None:
            if w.order:
                bounds = [(0, peer_end[x]) for x in range(m)]
            else:
                bounds = [(0, m - 1)] * m
        elif fr.mode == "ROWS":
            for x in range(m):
                bounds.append((self._rows_bound(fr.start, x, m), self._rows_bound(fr.end, x, m)))
        elif fr.mode == "GROUPS":
            ng = len(group_bounds)
            for x in range(m):
                bounds.append((self._groups_bound(fr.start, x, gid[x], group_bounds, ng, m, True),
                               self._groups_bound(fr.end, x, gid[x], group_bounds, ng, m, False)))
        else:  # RANGE
            bounds = self._range_bounds(w, fr, okeys, peer_start, peer_end, m)

        out = []
        acc = None
        ps = pe = None
        for x in range(m):
            s, e = bounds[x]
            s = max(s, 0)
            e = min(e, m - 1)
            if s > e:
                out.append(0 if name == "COUNT" else None)
                acc = None
                continue
            if acc is not None and s == ps and e >= pe:
                for y in range(pe + 1, e + 1):
                    acc.add(vals[y])
            else:
                acc = WindowAcc(name, w.func.distinct)
                for y in range(s, e + 1):
                    acc.add(vals[y])
            ps, pe = s, e
            out.append(acc.result())
        return out

    @staticmethod
    def _rows_bound(b, x, m):
        if b.kind == "UNBOUNDED_PRECEDING":
            return 0
        if b.kind == "UNBOUNDED_FOLLOWING":
            return m - 1
        if b.kind == "CURRENT":
            return x
        if b.kind == "PRECEDING":
            return x - b.offset
        return x + b.offset

    @staticmethod
    def _groups_bound(b, x, g, gb, ng, m, is_start):
        if b.kind == "UNBOUNDED_PRECEDING":
            return 0
        if b.kind == "UNBOUNDED_FOLLOWING":
            return m - 1
        if b.kind == "CURRENT":
            t = g
        elif b.kind == "PRECEDING":
            t = g - b.offset
        else:
            t = g + b.offset
        if t < 0:
            return 0 if is_start else -1
        if t >= ng:
            return m if is_start else m - 1
        return gb[t][0] if is_start else gb[t][1]

    def _range_bounds(self, w, fr, okeys, peer_start, peer_end, m):
        has_offset = any(b.kind in ("PRECEDING", "FOLLOWING") for b in (fr.start, fr.end))
        xs = None
        if has_offset:
            sign = -1 if w.order[0].desc else 1
            nn_idx = [x for x in range(m) if okeys[x][0] is not None]
            nums = []
            for x in nn_idx:
                v = to_number(okeys[x][0])
                if v is None:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset requires a numeric ORDER BY column")
                nums.append(sign * v)
            xs = nums
            first_nn = nn_idx[0] if nn_idx else 0
        bounds = []
        for x in range(m):
            pair = []
            for b, is_start in ((fr.start, True), (fr.end, False)):
                if b.kind == "UNBOUNDED_PRECEDING":
                    pair.append(0)
                elif b.kind == "UNBOUNDED_FOLLOWING":
                    pair.append(m - 1)
                elif b.kind == "CURRENT":
                    pair.append(peer_start[x] if is_start else peer_end[x])
                elif okeys[x][0] is None:
                    pair.append(peer_start[x] if is_start else peer_end[x])
                else:
                    u = sign * to_number(okeys[x][0])
                    target = u - b.offset if b.kind == "PRECEDING" else u + b.offset
                    if is_start:
                        pair.append(first_nn + bisect.bisect_left(xs, target))
                    else:
                        pair.append(first_nn + bisect.bisect_right(xs, target) - 1)
            bounds.append(tuple(pair))
        return bounds

    def do_join(self, left_rows, left_width, table, join, scope):
        right_rows = table.rows
        rw = len(table.columns)
        if join.kind == "CROSS":
            return [l + r for l in left_rows for r in right_rows]
        on = self.bind(join.on, scope, None, False, "JOIN ON")
        if contains_aggregate(on):
            raise QueryError("Aggregate functions are not allowed in JOIN ON")

        null_left = tuple([None] * left_width)
        null_right = tuple([None] * rw)

        # Try hash join on simple equality between the two sides
        eq = None
        if isinstance(on, Binary) and on.op == "=" and isinstance(on.left, ColumnRef) \
                and isinstance(on.right, ColumnRef):
            a, b = on.left.resolved, on.right.resolved
            if a < left_width <= b:
                eq = (a, b - left_width)
            elif b < left_width <= a:
                eq = (b, a - left_width)

        matched_right = set()
        result = []
        if eq is not None:
            li, ri = eq
            index = {}
            for j, r in enumerate(right_rows):
                k = hash_key(r[ri])
                if k is None:
                    continue
                index.setdefault(k, []).append(j)
            for l in left_rows:
                k = hash_key(l[li])
                hits = index.get(k, []) if k is not None else []
                for j in hits:
                    result.append(l + right_rows[j])
                    matched_right.add(j)
                if not hits and join.kind in ("LEFT", "FULL"):
                    result.append(l + null_right)
        else:
            for l in left_rows:
                hit = False
                for j, r in enumerate(right_rows):
                    combined = l + r
                    if truth(self.ev.eval(on, combined)) is True:
                        result.append(combined)
                        matched_right.add(j)
                        hit = True
                if not hit and join.kind in ("LEFT", "FULL"):
                    result.append(l + null_right)
        if join.kind in ("RIGHT", "FULL"):
            for j, r in enumerate(right_rows):
                if j not in matched_right:
                    result.append(null_left + r)
        return result


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def md_escape(s):
    return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def to_markdown(headers, rows):
    hs = [md_escape(h) for h in headers]
    body = [[md_escape(fmt_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in hs]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hs)) + " |",
             "|" + "|".join("-" * (widths[i] + 2) for i in range(len(hs))) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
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


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql(arg):
    try:
        if len(arg) < 4096 and "\n" not in arg and os.path.isfile(arg):
            with open(arg, encoding="utf-8") as fh:
                return fh.read()
    except OSError as e:
        raise QueryError("Could not read SQL file '%s': %s" % (arg, e))
    return arg


def parse_sharded(specs):
    """Parse --sharded values of the form name=glob into (name, sources)."""
    result = []
    seen = set()
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
        tname, pattern = spec.split("=", 1)
        tname = tname.strip()
        if not tname or not re.match(r"^[A-Za-z_][A-Za-z0-9_.]*$", tname):
            raise QueryError("Invalid table name in --sharded value '%s'" % spec)
        if not pattern:
            raise QueryError("Invalid --sharded value '%s': empty glob path" % spec)
        if tname.lower() in seen:
            raise QueryError("Duplicate --sharded table name: %s" % tname)
        seen.add(tname.lower())
        matches = sorted(p for p in globmod.glob(pattern, recursive=True) if os.path.isfile(p))
        sources = []
        for p in matches:
            info = split_data_name(os.path.basename(p))
            if info is None:
                raise QueryError("Unsupported file format for shard '%s'" % p)
            sources.append((p, info[1], info[2]))
        result.append((tname, sources))
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over data files.")
    ap.add_argument("--data", help="Directory containing data files (CSV, TSV, JSON, JSONL, Parquet; optionally .gz/.bz2)")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="NAME=GLOB",
                    help="Define a table from all files matching GLOB (may be repeated)")
    args = ap.parse_args(argv)
    try:
        sql = read_sql(args.sql).strip()
        if not sql:
            raise QueryError("Empty SQL query")
        query = Parser(sql).parse()
        sharded = parse_sharded(args.sharded)
        if args.data is None and not sharded:
            raise QueryError("--data is required (unless --sharded is given)")
        ex = Executor(args.data, sharded)
        headers, rows = ex.run(query)
        if args.out:
            write_csv(args.out, headers, rows)
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except WindowError as e:
        sys.stderr.write("Error: %s\n" % e)
        return e.code
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: query is too deeply nested\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
