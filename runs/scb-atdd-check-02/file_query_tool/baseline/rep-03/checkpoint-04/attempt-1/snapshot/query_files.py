#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/JSON/JSONL/Parquet files (optionally .gz/.bz2)."""
import argparse
import bz2
import gzip
import io
import json
import math
import csv
import glob
import os
import re
import sys
from decimal import Decimal, InvalidOperation, localcontext


class QueryError(Exception):
    pass


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""
    code = 3
    group = "WINDOW_ERROR"

    def __init__(self, kind, msg):
        QueryError.__init__(self, msg)
        self.kind = kind


INVALID_WINDOW_SPEC = "INVALID_WINDOW_SPEC"
FRAME_ERROR = "FRAME_ERROR"
NESTED_WINDOW_ERROR = "NESTED_WINDOW_ERROR"


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "TRUE", "FALSE", "NULLS", "FIRST", "LAST", "IN", "BETWEEN", "CROSS",
}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, QIDENT, STRING, NUMBER, OP, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Token(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    tokens = []
    i = 0
    n = len(sql)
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
            tokens.append(Token("STRING", "".join(buf), i))
            i = j + 1
            continue
        if c in ('"', "`"):
            end = c
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise QueryError("Unterminated quoted identifier")
                if sql[j] == end:
                    if j + 1 < n and sql[j + 1] == end:
                        buf.append(end)
                        j += 2
                        continue
                    break
                buf.append(sql[j])
                j += 1
            tokens.append(Token("QIDENT", "".join(buf), i))
            i = j + 1
            continue
        if c == "[":
            j = sql.find("]", i)
            if j == -1:
                raise QueryError("Unterminated quoted identifier")
            tokens.append(Token("QIDENT", sql[i + 1:j], i))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = re.match(r"\d*\.?\d+|\d+\.?", sql[i:])
            # prefer the longest numeric match
            m = re.match(r"(\d+(\.\d*)?|\.\d+)", sql[i:])
            text = m.group(0)
            j = i + len(text)
            if j < n and (sql[j].isalpha() or sql[j] == "_"):
                raise QueryError("Invalid token near %r" % sql[i:j + 1])
            tokens.append(Token("NUMBER", text, i))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            word = sql[i:j]
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i))
            else:
                tokens.append(Token("IDENT", word, i))
            i = j
            continue
        two = sql[i:i + 2]
        if two in ("!=", "<>", "<=", ">=", "=="):
            tokens.append(Token("OP", {"<>": "!=", "==": "="}.get(two, two), i))
            i += 2
            continue
        if c in "=<>(),.*;-+":
            tokens.append(Token("OP", c, i))
            i += 1
            continue
        raise QueryError("Unexpected character %r in query" % c)
    tokens.append(Token("EOF", None, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Literal:
    def __init__(self, value):
        self.value = value


class ColumnRef:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier  # str or None
        self.name = name
        self.index = None  # resolved later

    def text(self):
        return self.name if not self.qualifier else self.qualifier + "." + self.name


class Aggregate:
    def __init__(self, func, arg, distinct=False, text=""):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.text = text


class WindowFunc:
    def __init__(self, func, arg, partition, order, frame, text=""):
        self.func = func  # aggregate or ranking name
        self.arg = arg  # None for COUNT(*) / ranking functions
        self.partition = partition  # list of exprs
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, start, end); bound = (kind, offset)
        self.text = text


class Compare:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Like:
    def __init__(self, left, pattern, negate):
        self.left = left
        self.pattern = pattern
        self.negate = negate
        self._cache = {}


class IsNull:
    def __init__(self, operand, negate):
        self.operand = operand
        self.negate = negate


class InList:
    def __init__(self, operand, items, negate):
        self.operand = operand
        self.items = items
        self.negate = negate


class Between:
    def __init__(self, operand, low, high, negate):
        self.operand = operand
        self.low = low
        self.high = high
        self.negate = negate


class BoolOp:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items


class Not:
    def __init__(self, operand):
        self.operand = operand


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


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
        self.kind = kind  # INNER/LEFT/RIGHT/FULL/CROSS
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
        self.select = []
        self.from_table = None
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
        self.tokens = tokenize(sql)
        self.pos = 0

    # helpers
    def peek(self, k=0):
        return self.tokens[min(self.pos + k, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def is_kw(self, *words, k=0):
        t = self.peek(k)
        return t.kind == "KW" and t.value in words

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "OP" and t.value in ops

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
        t = self.peek()
        near = "end of query" if t.kind == "EOF" else repr(self.sql[t.pos:t.pos + 20])
        raise QueryError("Syntax error: %s near %s" % (msg, near))

    def identifier(self):
        t = self.peek()
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        self.error("Expected identifier")

    # grammar
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select = self.parse_select_list()
        self.expect_kw("FROM")
        q.from_table = self.parse_table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER") and self.is_kw("JOIN", k=1):
                self.advance()
                kind = "INNER"
            elif self.is_kw("CROSS") and self.is_kw("JOIN", k=1):
                self.advance()
                kind = "CROSS"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
                if not self.is_kw("JOIN"):
                    self.error("Expected JOIN")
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
        if self.is_kw("GROUP"):
            self.advance()
            self.expect_kw("BY")
            q.group_by.append(self.parse_operand())
            while self.accept_op(","):
                q.group_by.append(self.parse_operand())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.is_kw("ORDER"):
            self.advance()
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.parse_nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.parse_nonneg_int("OFFSET")
        self.accept_op(";")
        if self.peek().kind != "EOF":
            self.error("Unexpected token")
        return q

    def parse_nonneg_int(self, what):
        t = self.peek()
        if t.kind != "NUMBER" or not t.value.isdigit():
            self.error("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.accept_op(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        start = self.peek().pos
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None, "*")
        # qualified star: ident(.ident)* . *
        k = 0
        parts = []
        while self.peek(k).kind in ("IDENT", "QIDENT") and self.is_op(".", k=k + 1):
            parts.append(self.peek(k).value)
            k += 2
        if parts and self.is_op("*", k=k):
            self.pos += k + 1
            return SelectItem(Star(".".join(parts)), None, ".".join(parts) + ".*")
        expr = self.parse_expr()
        end = self.peek().pos
        text = self.sql[start:end].strip()
        if isinstance(expr, ColumnRef):
            text = expr.name
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("IDENT", "QIDENT", "STRING"):
                self.advance()
                alias = t.value
            else:
                self.error("Expected alias")
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return SelectItem(expr, alias, text)

    def parse_table_ref(self):
        t = self.peek()
        if t.kind == "QIDENT":
            self.advance()
            name = t.value
            while self.is_op(".") and self.peek(1).kind in ("IDENT", "QIDENT"):
                self.advance()
                name += "." + self.advance().value
        else:
            parts = [self.identifier()]
            while self.accept_op("."):
                parts.append(self.identifier())
            name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.identifier()
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return TableRef(name, alias)

    def parse_order_item(self):
        expr = self.parse_operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls_first = None
        if self.accept_kw("NULLS"):
            if self.accept_kw("FIRST"):
                nulls_first = True
            elif self.accept_kw("LAST"):
                nulls_first = False
            else:
                self.error("Expected FIRST or LAST")
        return OrderItem(expr, desc, nulls_first)

    def parse_expr(self):
        items = [self.parse_and()]
        while self.accept_kw("OR"):
            items.append(self.parse_and())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def parse_and(self):
        items = [self.parse_not()]
        while self.accept_kw("AND"):
            items.append(self.parse_not())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self):
        left = self.parse_operand()
        t = self.peek()
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.advance()
            right = self.parse_operand()
            return Compare(t.value, left, right)
        negate = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
            self.advance()
            negate = True
        if self.accept_kw("LIKE"):
            return Like(left, self.parse_operand(), negate)
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.parse_operand()]
            while self.accept_op(","):
                items.append(self.parse_operand())
            self.expect_op(")")
            return InList(left, items, negate)
        if self.accept_kw("BETWEEN"):
            low = self.parse_operand()
            self.expect_kw("AND")
            high = self.parse_operand()
            return Between(left, low, high, negate)
        if negate:
            self.error("Expected LIKE, IN or BETWEEN")
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_operand(self):
        t = self.peek()
        if t.kind == "OP" and t.value == "(":
            self.advance()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "STRING":
            self.advance()
            return Literal(t.value)
        if t.kind == "NUMBER":
            self.advance()
            return Literal(parse_number(t.value))
        if t.kind == "OP" and t.value in ("-", "+") and self.peek(1).kind == "NUMBER":
            self.advance()
            v = parse_number(self.advance().value)
            return Literal(-v if t.value == "-" else v)
        if t.kind == "KW" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Literal(t.value == "TRUE")
        if t.kind == "IDENT" and t.value.upper() in RANKING and self.is_op("(", k=1):
            start = t.pos
            func = t.value.upper()
            self.advance()
            self.advance()
            if not self.is_op(")"):
                raise WindowError(INVALID_WINDOW_SPEC, "%s() does not take arguments" % func)
            self.advance()
            if not self.is_over():
                raise WindowError(INVALID_WINDOW_SPEC,
                                  "Window function %s requires an OVER clause" % func)
            self.advance()
            partition, order, frame = self.parse_window_spec()
            return WindowFunc(func, None, partition, order, frame,
                              self.sql[start:self.tokens[self.pos - 1].pos + 1])
        if t.kind == "IDENT" and t.value.upper() in AGGREGATES and self.is_op("(", k=1):
            start = t.pos
            func = t.value.upper()
            self.advance()
            self.advance()
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.is_op("*"):
                if func != "COUNT" or distinct:
                    self.error("'*' is only allowed in COUNT(*)")
                self.advance()
                arg = None
            else:
                arg = self.parse_expr()
            close = self.expect_op(")")
            if arg is not None and contains_window(arg):
                raise WindowError(NESTED_WINDOW_ERROR,
                                  "Window functions cannot be nested inside %s()" % func)
            if self.is_over():
                self.advance()
                if distinct:
                    raise WindowError(INVALID_WINDOW_SPEC,
                                      "DISTINCT is not supported in window functions")
                partition, order, frame = self.parse_window_spec()
                if arg is not None and not isinstance(arg, (ColumnRef, Aggregate)):
                    raise QueryError("Window function %s expects a column reference" % func)
                return WindowFunc(func, arg, partition, order, frame,
                                  self.sql[start:self.tokens[self.pos - 1].pos + 1])
            if self.is_word("OVER") and self.peek(1).kind in ("IDENT", "QIDENT"):
                raise WindowError(INVALID_WINDOW_SPEC, "OVER requires a parenthesized window "
                                  "specification (named windows are not supported)")
            if arg is not None and not isinstance(arg, ColumnRef):
                raise QueryError("Aggregate %s expects a column reference" % func)
            return Aggregate(func, arg, distinct, self.sql[start:close.pos + 1])
        if t.kind == "IDENT" and self.is_op("(", k=1):
            raise QueryError("Unsupported function: %s" % t.value)
        if t.kind in ("IDENT", "QIDENT"):
            parts = [self.advance().value]
            while self.is_op(".") and self.peek(1).kind in ("IDENT", "QIDENT"):
                self.advance()
                parts.append(self.advance().value)
            if len(parts) == 1:
                return ColumnRef(None, parts[0])
            return ColumnRef(".".join(parts[:-1]), parts[-1])
        self.error("Expected expression")

    # window functions
    def is_word(self, *words, k=0):
        t = self.peek(k)
        return t.kind == "IDENT" and t.value.upper() in words

    def is_over(self):
        return self.is_word("OVER") and self.is_op("(", k=1)

    def parse_window_spec(self):
        """Parse '( [PARTITION BY ...] [ORDER BY ...] [frame] )' (OVER already consumed)."""
        try:
            return self._parse_window_spec()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError(INVALID_WINDOW_SPEC, "Invalid window specification: %s" % e)

    def _parse_window_spec(self):
        self.expect_op("(")
        partition = []
        order = []
        frame = None
        if self.is_word("PARTITION"):
            self.advance()
            self.expect_kw("BY")
            partition.append(self.parse_operand())
            while self.accept_op(","):
                partition.append(self.parse_operand())
            for p in partition:
                if contains_window(p):
                    raise WindowError(NESTED_WINDOW_ERROR,
                                      "Window functions are not allowed in PARTITION BY")
        if self.is_kw("ORDER"):
            self.advance()
            self.expect_kw("BY")
            order.append(self.parse_order_item())
            while self.accept_op(","):
                order.append(self.parse_order_item())
            for o in order:
                if contains_window(o.expr):
                    raise WindowError(NESTED_WINDOW_ERROR,
                                      "Window functions are not allowed in window ORDER BY")
        if self.is_word("ROWS", "RANGE", "GROUPS"):
            frame = self.parse_frame(len(order))
        if not self.is_op(")"):
            if self.peek().kind == "EOF":
                raise WindowError(INVALID_WINDOW_SPEC, "Unterminated window specification")
            t = self.peek()
            raise WindowError(INVALID_WINDOW_SPEC, "Unexpected token in window specification near %r"
                              % self.sql[t.pos:t.pos + 20])
        self.advance()
        return partition, order, frame

    FRAME_ORD = {"UNBOUNDED PRECEDING": 0, "PRECEDING": 1, "CURRENT ROW": 2,
                 "FOLLOWING": 3, "UNBOUNDED FOLLOWING": 4}

    def parse_frame(self, n_order):
        mode = self.advance().value.upper()
        if mode == "GROUPS":
            raise WindowError(FRAME_ERROR, "GROUPS frames are not supported")
        if self.accept_kw("BETWEEN"):
            start = self.parse_frame_bound(mode)
            if not self.accept_kw("AND"):
                raise WindowError(FRAME_ERROR, "Expected AND in frame clause")
            end = self.parse_frame_bound(mode)
        else:
            start = self.parse_frame_bound(mode)
            end = ("CURRENT ROW", 0)
        if start[0] == "UNBOUNDED FOLLOWING":
            raise WindowError(FRAME_ERROR, "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED PRECEDING":
            raise WindowError(FRAME_ERROR, "Frame end cannot be UNBOUNDED PRECEDING")
        if self.FRAME_ORD[start[0]] > self.FRAME_ORD[end[0]]:
            raise WindowError(FRAME_ERROR, "Frame start cannot be after frame end")
        if mode == "RANGE" and (start[0] in ("PRECEDING", "FOLLOWING")
                                or end[0] in ("PRECEDING", "FOLLOWING")) and n_order != 1:
            raise WindowError(FRAME_ERROR,
                              "RANGE with offset requires exactly one ORDER BY expression")
        return (mode, start, end)

    def parse_frame_bound(self, mode):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING", "FOLLOWING"):
                return ("UNBOUNDED " + self.advance().value.upper(), None)
            raise WindowError(FRAME_ERROR, "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.advance()
            if self.is_word("ROW"):
                self.advance()
                return ("CURRENT ROW", 0)
            raise WindowError(FRAME_ERROR, "Expected ROW after CURRENT")
        t = self.peek()
        if t.kind == "OP" and t.value in ("-", "+") and self.peek(1).kind == "NUMBER":
            if t.value == "-":
                raise WindowError(FRAME_ERROR, "Frame offset must not be negative")
            self.advance()
            t = self.peek()
        if t.kind == "NUMBER":
            self.advance()
            n = parse_number(t.value)
            if mode == "ROWS" and not isinstance(n, int):
                raise WindowError(FRAME_ERROR, "ROWS frame offset must be an integer")
            if self.is_word("PRECEDING", "FOLLOWING"):
                return (self.advance().value.upper(), n)
            raise WindowError(FRAME_ERROR, "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError(FRAME_ERROR, "Invalid frame bound")


def parse_number(text):
    if re.fullmatch(r"\d+", text):
        return int(text)
    return Decimal(text)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(0|[1-9]\d*)?\.\d+$|^[+-]?(0|[1-9]\d*)\.$")


FORMAT_EXTS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
COMPRESSION_EXTS = (".gz", ".bz2")


def split_data_filename(f):
    """Return (stem, format, compression) or None if not a supported data file."""
    low = f.lower()
    comp = None
    for c in COMPRESSION_EXTS:
        if low.endswith(c):
            comp = c[1:]
            f = f[:-len(c)]
            low = low[:-len(c)]
            break
    for ext in FORMAT_EXTS:
        if low.endswith(ext) and len(f) > len(ext):
            return f[:-len(ext)], ext[1:], comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        prefix = [] if rel in (".", "") else [p.replace(".", "_") for p in rel.split(os.sep)]
        for f in sorted(files):
            info = split_data_filename(f)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join(prefix + [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, f), fmt, comp))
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


def load_delimited(name, path, comp, delimiter, label):
    header, raw = read_delimited_raw(name, path, comp, delimiter, label)
    return infer_delimited(header, raw)


def read_delimited_raw(name, path, comp, delimiter, label, allow_empty=False):
    try:
        text = read_text(path, comp)
        if allow_empty and not text.strip():
            return None, []
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            raise QueryError("Invalid %s file for table '%s': missing header" % (label, name))
        header = [h.strip() for h in header]
        if not header or all(h == "" for h in header):
            raise QueryError("Invalid %s file for table '%s': missing header" % (label, name))
        raw = []
        width = len(header)
        for rec in reader:
            if not rec or (len(rec) == 1 and rec[0] == "" and width != 1):
                continue
            if len(rec) < width:
                rec = rec + [""] * (width - len(rec))
            elif len(rec) > width:
                raise QueryError("Invalid %s file for table '%s': row has too many fields"
                                 % (label, name))
            raw.append(rec)
    except QueryError:
        raise
    except (OSError, EOFError) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    except (csv.Error, UnicodeDecodeError) as e:
        raise QueryError("Invalid %s file for table '%s': %s" % (label, name, e))
    return header, raw


def infer_delimited(header, raw):
    # infer column types
    converters = []
    for ci in range(len(header)):
        kind = "int"
        seen = False
        for rec in raw:
            v = rec[ci].strip()
            if v == "":
                continue
            seen = True
            if INT_RE.match(v):
                continue
            if DEC_RE.match(v):
                kind = "dec"
                continue
            kind = "str"
            break
        if not seen:
            kind = "str"
        converters.append(kind)

    rows = []
    for rec in raw:
        row = []
        for ci, kind in enumerate(converters):
            v = rec[ci]
            if v == "":
                row.append(None)
            elif kind == "int":
                row.append(int(v.strip()))
            elif kind == "dec":
                d = v.strip()
                row.append(int(d) if INT_RE.match(d) else Decimal(d))
            else:
                row.append(v)
        rows.append(row)
    return header, rows


def normalize_value(v):
    """Convert a value from JSON/Parquet into the engine's value domain."""
    if v is None or isinstance(v, (bool, int, str, Decimal)):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(name, records, label):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid %s file for table '%s': expected objects" % (label, name))
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[normalize_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def json_to_table(name, data, label):
    if isinstance(data, list):
        return records_to_table(name, data, label)
    if isinstance(data, dict):
        # wrapped form: {"data": [...]} / {"columns": [...], "data": [[...]]}
        if isinstance(data.get("columns"), list) and isinstance(data.get("data"), list) \
                and all(isinstance(r, list) for r in data["data"]):
            cols = [str(c) for c in data["columns"]]
            rows = []
            for r in data["data"]:
                if len(r) != len(cols):
                    raise QueryError("Invalid %s file for table '%s': row length mismatch"
                                     % (label, name))
                rows.append([normalize_value(v) for v in r])
            return cols, rows
        if not data:
            return [], []
        vals = list(data.values())
        if all(isinstance(v, list) for v in vals):
            # column-oriented
            n = max(len(v) for v in vals)
            cols = list(data.keys())
            rows = [[normalize_value(data[c][i]) if i < len(data[c]) else None for c in cols]
                    for i in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {col: {index: value}}
            cols = list(data.keys())
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[normalize_value(data[c].get(i)) for c in cols] for i in index]
            return cols, rows
        # single record
        return records_to_table(name, [data], label)
    raise QueryError("Invalid %s file for table '%s': unsupported structure" % (label, name))


def load_json(name, path, comp):
    try:
        text = read_text(path, comp)
        data = json.loads(text, parse_float=Decimal)
    except (OSError, EOFError) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    except (ValueError, UnicodeDecodeError) as e:
        # maybe it's actually JSON lines
        try:
            return load_jsonl_text(name, text)
        except Exception:
            raise QueryError("Invalid JSON file for table '%s': %s" % (name, e))
    return json_to_table(name, data, "JSON")


def load_jsonl_text(name, text):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError as e:
            raise QueryError("Invalid JSONL file for table '%s' (line %d): %s" % (name, ln, e))
    return records_to_table(name, records, "JSONL")


def load_jsonl(name, path, comp):
    try:
        text = read_text(path, comp)
    except (OSError, EOFError) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    except UnicodeDecodeError as e:
        raise QueryError("Invalid JSONL file for table '%s': %s" % (name, e))
    return load_jsonl_text(name, text)


def load_parquet(name, path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    try:
        if comp:
            with open_binary(path, comp) as fh:
                buf = io.BytesIO(fh.read())
            tbl = pq.read_table(buf)
        else:
            tbl = pq.read_table(path)
    except (OSError, EOFError) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    except Exception as e:
        raise QueryError("Invalid Parquet file for table '%s': %s" % (name, e))
    cols = [str(c) for c in tbl.column_names]
    data = [tbl.column(i).to_pylist() for i in range(tbl.num_columns)]
    rows = [[normalize_value(data[c][r]) for c in range(len(cols))]
            for r in range(tbl.num_rows)]
    return cols, rows


def load_file(name, path, fmt, comp):
    if fmt == "csv":
        return load_delimited(name, path, comp, ",", "CSV")
    if fmt == "tsv":
        return load_delimited(name, path, comp, "\t", "TSV")
    if fmt == "json":
        return load_json(name, path, comp)
    if fmt == "jsonl":
        return load_jsonl(name, path, comp)
    if fmt == "parquet":
        return load_parquet(name, path, comp)
    raise QueryError("Unsupported file format: %s" % path)


def load_table(name, files):
    columns = None
    first_path = None
    rows = []
    for path, fmt, comp in files:
        cols, rs = load_file(name, path, fmt, comp)
        if columns is None:
            columns, first_path = cols, path
        elif cols != columns:
            raise QueryError(
                "Column mismatch for table '%s': %s has columns [%s] but %s has columns [%s]"
                % (name, os.path.basename(first_path), ", ".join(columns),
                   os.path.basename(path), ", ".join(cols)))
        rows.extend(rs)
    return Table(name, columns, rows)


def expand_shard_glob(pattern):
    paths = [p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p)]
    paths.sort()
    files = []
    for p in paths:
        info = split_data_filename(os.path.basename(p))
        if info is None:
            raise QueryError("Unsupported file format for shard: %s" % p)
        files.append((p, info[1], info[2]))
    return files


def load_sharded_table(name, files):
    """Concatenate shard files (possibly of mixed formats) into one table.

    Empty shards are skipped. Columns must match by name (order may differ;
    the first non-empty shard's order is used). Delimited shards are type
    inferred jointly so per-shard inference cannot disagree.
    """
    columns = None
    first_path = None
    parts = []  # (kind, rows) where kind in ("raw", "typed")

    for path, fmt, comp in files:
        if fmt in ("csv", "tsv"):
            label = fmt.upper()
            delim = "," if fmt == "csv" else "\t"
            cols, data = read_delimited_raw(name, path, comp, delim, label, allow_empty=True)
            kind = "raw"
        else:
            try:
                if os.path.getsize(path) == 0:
                    continue
            except OSError as e:
                raise QueryError("Could not read %s: %s" % (path, e))
            cols, data = load_file(name, path, fmt, comp)
            kind = "typed"
        if not cols:
            if data:
                raise QueryError("Invalid file for table '%s': %s" % (name, path))
            continue
        if columns is None:
            columns, first_path = list(cols), path
            order = list(range(len(cols)))
        elif cols == columns:
            order = list(range(len(cols)))
        elif len(cols) == len(columns) and set(cols) == set(columns) \
                and len(set(cols)) == len(cols):
            pos = {c: i for i, c in enumerate(cols)}
            order = [pos[c] for c in columns]
        else:
            raise QueryError(
                "Column mismatch for table '%s': %s has columns [%s] but %s has columns [%s]"
                % (name, os.path.basename(first_path), ", ".join(columns),
                   os.path.basename(path), ", ".join(cols)))
        parts.append((kind, [[r[i] for i in order] for r in data]))

    if columns is None:
        return Table(name, [], [])

    raw_all = [r for kind, d in parts if kind == "raw" for r in d]
    typed_raw = iter(infer_delimited(columns, raw_all)[1]) if raw_all else iter(())
    rows = []
    for kind, d in parts:
        if kind == "raw":
            for _ in d:
                rows.append(next(typed_raw))
        else:
            rows.extend(d)
    return Table(name, columns, rows)


# ---------------------------------------------------------------------------
# Evaluation helpers
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if isinstance(v, bool):
        return int(v)
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.match(s) or re.match(r"^[+-]?\d+$", s):
            return int(s)
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def coerce_pair(a, b):
    if is_num(a) and is_num(b):
        return a, b
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    if isinstance(a, bool) or isinstance(b, bool):
        return to_num(a), to_num(b)
    if is_num(a) and isinstance(b, str):
        nb = to_num(b)
        if nb is not None:
            return a, nb
        return format_value(a), b
    if isinstance(a, str) and is_num(b):
        na = to_num(a)
        if na is not None:
            return na, b
        return a, format_value(b)
    return a, b


def compare_values(op, a, b):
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


def like_regex(pattern):
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "%":
            out.append(".*")
        elif c == "_":
            out.append(".")
        elif c == "\\" and i + 1 < len(pattern):
            i += 1
            out.append(re.escape(pattern[i]))
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def format_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


def sort_key(v):
    if is_num(v):
        return (0, v)
    if isinstance(v, bool):
        return (0, int(v))
    return (1, str(v))


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class Source:
    def __init__(self, table, alias, offset):
        self.table = table
        self.alias = alias
        self.offset = offset


class Scope:
    def __init__(self):
        self.sources = []
        self.width = 0

    def add(self, table, alias):
        key = (alias or table.name)
        for s in self.sources:
            if (s.alias or s.table.name).lower() == key.lower():
                raise QueryError("Duplicate table name or alias: %s" % key)
        src = Source(table, alias, self.width)
        self.sources.append(src)
        self.width += len(table.columns)
        return src

    def match_qualifier(self, src, qual):
        q = qual.lower()
        if src.alias is not None:
            if src.alias.lower() == q:
                return True
            # also accept the full table name when unambiguous
        return src.table.name.lower() == q or src.table.name.lower().split(".")[-1] == q

    def resolve(self, ref):
        cands = []
        for src in self.sources:
            if ref.qualifier is not None:
                if src.alias is not None and src.alias.lower() == ref.qualifier.lower():
                    pass
                elif not self.match_qualifier(src, ref.qualifier):
                    continue
            idx = self._find_col(src.table.columns, ref.name)
            if idx is not None:
                cands.append(src.offset + idx)
        if ref.qualifier is not None and len(cands) > 1:
            # prefer exact alias matches
            exact = []
            for src in self.sources:
                if src.alias is not None and src.alias.lower() == ref.qualifier.lower():
                    idx = self._find_col(src.table.columns, ref.name)
                    if idx is not None:
                        exact.append(src.offset + idx)
            if len(exact) == 1:
                cands = exact
        if not cands:
            if ref.qualifier is not None and not any(
                    self.match_qualifier(s, ref.qualifier) for s in self.sources):
                raise QueryError("Unknown table or alias: %s" % ref.qualifier)
            raise QueryError("Unknown column: %s" % ref.text())
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference: %s" % ref.text())
        return cands[0]

    @staticmethod
    def _find_col(columns, name):
        for i, c in enumerate(columns):
            if c == name:
                return i
        matches = [i for i, c in enumerate(columns) if c.lower() == name.lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % name)
        return None

    def star_indices(self, qualifier):
        out = []
        found = False
        for src in self.sources:
            if qualifier is not None and not self.match_qualifier(src, qualifier):
                continue
            found = True
            for i, c in enumerate(src.table.columns):
                out.append((src.offset + i, c))
        if not found:
            raise QueryError("Unknown table or alias: %s" % qualifier)
        return out


def walk(expr):
    yield expr
    if isinstance(expr, (Compare,)):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Like):
        yield from walk(expr.left)
        yield from walk(expr.pattern)
    elif isinstance(expr, IsNull):
        yield from walk(expr.operand)
    elif isinstance(expr, InList):
        yield from walk(expr.operand)
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, Between):
        yield from walk(expr.operand)
        yield from walk(expr.low)
        yield from walk(expr.high)
    elif isinstance(expr, BoolOp):
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, Not):
        yield from walk(expr.operand)
    elif isinstance(expr, Aggregate):
        if expr.arg is not None:
            yield from walk(expr.arg)
    elif isinstance(expr, WindowFunc):
        for c in children(expr):
            yield from walk(c)


def contains_aggregate(expr):
    return any(isinstance(e, Aggregate) for e in walk(expr))


def contains_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def collect_windows(expr, out):
    for e in walk(expr):
        if isinstance(e, WindowFunc) and all(e is not w for w in out):
            out.append(e)


def resolve_columns(expr, scope, outside_agg_check=None):
    """Resolve column refs; outside_agg_check(index, ref) called for refs not inside aggregates."""

    def rec(e, in_agg):
        if isinstance(e, ColumnRef):
            if e.index is None:
                e.index = scope.resolve(e)
            if not in_agg and outside_agg_check is not None:
                outside_agg_check(e)
            return
        if isinstance(e, Aggregate):
            if in_agg:
                raise QueryError("Nested aggregate functions are not allowed")
            if e.arg is not None:
                rec(e.arg, True)
            return
        for child in children(e):
            rec(child, in_agg)

    rec(expr, False)


def children(e):
    if isinstance(e, Compare):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.left, e.pattern]
    if isinstance(e, IsNull):
        return [e.operand]
    if isinstance(e, InList):
        return [e.operand] + list(e.items)
    if isinstance(e, Between):
        return [e.operand, e.low, e.high]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, Not):
        return [e.operand]
    if isinstance(e, WindowFunc):
        return ([e.arg] if e.arg is not None else []) + list(e.partition) + \
            [o.expr for o in e.order]
    return []


class Context:
    __slots__ = ("row", "group", "wv")

    def __init__(self, row, group=None):
        self.row = row
        self.group = group
        self.wv = None


def evaluate(e, ctx):
    if isinstance(e, Literal):
        return e.value
    if isinstance(e, ColumnRef):
        return ctx.row[e.index]
    if isinstance(e, Aggregate):
        return eval_aggregate(e, ctx)
    if isinstance(e, WindowFunc):
        if ctx.wv is None or id(e) not in ctx.wv:
            raise WindowError(INVALID_WINDOW_SPEC, "Window functions are not allowed here")
        return ctx.wv[id(e)]
    if isinstance(e, Compare):
        return compare_values(e.op, evaluate(e.left, ctx), evaluate(e.right, ctx))
    if isinstance(e, Like):
        v = evaluate(e.left, ctx)
        p = evaluate(e.pattern, ctx)
        if v is None or p is None:
            return None
        p = format_value(p)
        rx = e._cache.get(p)
        if rx is None:
            rx = e._cache[p] = like_regex(p)
        res = rx.match(format_value(v)) is not None
        return (not res) if e.negate else res
    if isinstance(e, IsNull):
        v = evaluate(e.operand, ctx)
        return (v is not None) if e.negate else (v is None)
    if isinstance(e, InList):
        v = evaluate(e.operand, ctx)
        if v is None:
            return None
        saw_null = False
        for it in e.items:
            r = compare_values("=", v, evaluate(it, ctx))
            if r is True:
                return not e.negate
            if r is None:
                saw_null = True
        if saw_null:
            return None
        return e.negate
    if isinstance(e, Between):
        v = evaluate(e.operand, ctx)
        r = tv_and([compare_values(">=", v, evaluate(e.low, ctx)),
                    compare_values("<=", v, evaluate(e.high, ctx))])
        return tv_not(r) if e.negate else r
    if isinstance(e, BoolOp):
        if e.op == "AND":
            result = True
            for it in e.items:
                r = truth(evaluate(it, ctx))
                if r is False:
                    return False
                if r is None:
                    result = None
            return result
        result = False
        for it in e.items:
            r = truth(evaluate(it, ctx))
            if r is True:
                return True
            if r is None:
                result = None
        return result
    if isinstance(e, Not):
        return tv_not(truth(evaluate(e.operand, ctx)))
    raise QueryError("Cannot evaluate expression")


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    raise QueryError("Expected a boolean expression")


def tv_not(v):
    return None if v is None else (not v)


def tv_and(vals):
    if any(v is False for v in vals):
        return False
    if any(v is None for v in vals):
        return None
    return True


def eval_aggregate(e, ctx):
    if ctx.group is None:
        raise QueryError("Aggregate functions are not allowed here")
    rows = ctx.group
    if e.arg is None:
        return len(rows)
    idx = e.arg.index
    vals = [r[idx] for r in rows if r[idx] is not None]
    if e.distinct:
        seen = []
        seen_set = set()
        for v in vals:
            if v not in seen_set:
                seen_set.add(v)
                seen.append(v)
        vals = seen
    if e.func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if e.func == "SUM":
        total = 0
        for v in vals:
            if not is_num(v):
                raise QueryError("SUM requires a numeric column: %s" % e.arg.text())
            total += v
        return total
    if e.func == "AVG":
        total = 0
        for v in vals:
            if not is_num(v):
                raise QueryError("AVG requires a numeric column: %s" % e.arg.text())
            total += v
        return make_avg(total, len(vals))
    if e.func == "MIN":
        return min(vals, key=sort_key)
    if e.func == "MAX":
        return max(vals, key=sort_key)
    raise QueryError("Unsupported aggregate %s" % e.func)


def make_avg(total, count):
    if count == 0:
        return None
    with localcontext() as c:
        c.prec = 15
        q = Decimal(total) / Decimal(count)
        q = +q
    if q == q.to_integral_value():
        return int(q)
    return q.normalize()


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def _hk(v):
    return None if v is None else hash_key(v)


def sort_rows_by(items, keyvals, order):
    """Stable sort of index list `items` by order items; NULLs last unless NULLS FIRST."""
    for k in range(len(order) - 1, -1, -1):
        o = order[k]
        nonnull = [i for i in items if keyvals[i][k] is not None]
        nulls = [i for i in items if keyvals[i][k] is None]
        try:
            nonnull.sort(key=lambda i: sort_key(keyvals[i][k]), reverse=o.desc)
        except TypeError:
            nonnull.sort(key=lambda i: str(keyvals[i][k]), reverse=o.desc)
        items = (nulls + nonnull) if o.nulls_first else (nonnull + nulls)
    return items


def compute_window(w, contexts, current_order):
    """Compute window function values. Returns (values, new_order)."""
    n_rows = len(contexts)
    pvals = [tuple(_hk(evaluate(p, c)) for p in w.partition) for c in contexts]
    ovals = [[evaluate(o.expr, c) for o in w.order] for c in contexts]
    okeys = [tuple(_hk(v) for v in ov) for ov in ovals]

    parts = {}
    part_order = []
    for i in current_order:
        key = pvals[i]
        lst = parts.get(key)
        if lst is None:
            lst = parts[key] = []
            part_order.append(key)
        lst.append(i)

    values = [None] * n_rows
    new_order = []
    for key in part_order:
        idxs = sort_rows_by(parts[key], ovals, w.order) if w.order else parts[key]
        new_order.extend(idxs)
        compute_partition(w, contexts, idxs, ovals, okeys, values)
    return values, new_order


def compute_partition(w, contexts, idxs, ovals, okeys, values):
    n = len(idxs)
    # peer groups
    peer_start = [0] * n
    peer_end = [0] * n
    s = 0
    while s < n:
        e = s
        if w.order:
            while e + 1 < n and okeys[idxs[e + 1]] == okeys[idxs[s]]:
                e += 1
        else:
            e = n - 1
        for j in range(s, e + 1):
            peer_start[j] = s
            peer_end[j] = e
        s = e + 1

    if w.func in RANKING:
        dense = 0
        for j in range(n):
            if peer_start[j] == j:
                dense += 1
            if w.func == "ROW_NUMBER":
                values[idxs[j]] = j + 1
            elif w.func == "RANK":
                values[idxs[j]] = peer_start[j] + 1
            else:
                values[idxs[j]] = dense
        return

    # frame bounds
    frame = w.frame
    if frame is None:
        frame = ("RANGE", ("UNBOUNDED PRECEDING", None), ("CURRENT ROW", 0))
    mode, start, end = frame
    bounds = []
    if mode == "ROWS":
        for j in range(n):
            lo = rows_bound(start, j, n)
            hi = rows_bound(end, j, n)
            bounds.append((max(lo, 0), min(hi, n - 1)))
    else:
        for j in range(n):
            lo = range_bound(start, j, n, idxs, ovals, peer_start, peer_end, w, True)
            hi = range_bound(end, j, n, idxs, ovals, peer_start, peer_end, w, False)
            bounds.append((lo, hi))

    if w.arg is None:
        vals = [1] * n  # COUNT(*)
    else:
        vals = [evaluate(w.arg, contexts[i]) for i in idxs]

    func = w.func
    if func in ("COUNT", "SUM", "AVG"):
        pre_cnt = [0] * (n + 1)
        pre_sum = [0] * (n + 1)
        for j, v in enumerate(vals):
            if v is not None and func != "COUNT" and not is_num(v):
                raise QueryError("%s requires a numeric column" % func)
            pre_cnt[j + 1] = pre_cnt[j] + (0 if v is None else 1)
            pre_sum[j + 1] = pre_sum[j] + (v if (v is not None and func != "COUNT") else 0)
        for j, (lo, hi) in enumerate(bounds):
            if lo > hi:
                cnt, tot = 0, 0
            else:
                cnt = pre_cnt[hi + 1] - pre_cnt[lo]
                tot = pre_sum[hi + 1] - pre_sum[lo]
            if func == "COUNT":
                values[idxs[j]] = cnt
            elif cnt == 0:
                values[idxs[j]] = None
            elif func == "SUM":
                values[idxs[j]] = tot
            else:
                values[idxs[j]] = make_avg(tot, cnt)
        return

    # MIN / MAX
    pick = min if func == "MIN" else max

    def better(a, b):
        if a is None:
            return b
        if b is None:
            return a
        return pick(a, b, key=sort_key)

    if all(lo == 0 for lo, _ in bounds):
        run = [None] * n
        acc = None
        for j in range(n):
            acc = better(acc, vals[j])
            run[j] = acc
        for j, (lo, hi) in enumerate(bounds):
            values[idxs[j]] = run[hi] if hi >= lo and hi >= 0 else None
    elif all(hi == n - 1 for _, hi in bounds):
        run = [None] * n
        acc = None
        for j in range(n - 1, -1, -1):
            acc = better(acc, vals[j])
            run[j] = acc
        for j, (lo, hi) in enumerate(bounds):
            values[idxs[j]] = run[lo] if lo <= hi and lo < n else None
    else:
        for j, (lo, hi) in enumerate(bounds):
            acc = None
            for k in range(lo, hi + 1):
                acc = better(acc, vals[k])
            values[idxs[j]] = acc


def rows_bound(b, j, n):
    kind, off = b
    if kind == "UNBOUNDED PRECEDING":
        return 0
    if kind == "UNBOUNDED FOLLOWING":
        return n - 1
    if kind == "CURRENT ROW":
        return j
    if kind == "PRECEDING":
        return j - off
    return j + off


def range_bound(b, j, n, idxs, ovals, peer_start, peer_end, w, is_start):
    kind, off = b
    if kind == "UNBOUNDED PRECEDING":
        return 0
    if kind == "UNBOUNDED FOLLOWING":
        return n - 1
    if kind == "CURRENT ROW":
        return peer_start[j] if is_start else peer_end[j]
    # value offset: single ORDER BY expression (validated at parse time)
    cur = ovals[idxs[j]][0]
    if cur is None:
        # NULLs: frame is the NULL peer group
        return peer_start[j] if is_start else peer_end[j]
    if not is_num(cur):
        raise WindowError(FRAME_ERROR, "RANGE with offset requires a numeric ORDER BY expression")
    desc = w.order[0].desc
    # PRECEDING means towards the start of the ordering
    if kind == "PRECEDING":
        target = cur + off if desc else cur - off
    else:
        target = cur - off if desc else cur + off

    def in_lower(v):  # v is not before target in sort order
        return (v <= target) if desc else (v >= target)

    def in_upper(v):  # v is not after target in sort order
        return (v >= target) if desc else (v <= target)

    if is_start:
        for k in range(n):
            v = ovals[idxs[k]][0]
            if v is None:
                if w.order[0].nulls_first:
                    continue
                return k
            if not is_num(v):
                raise WindowError(FRAME_ERROR,
                                  "RANGE with offset requires a numeric ORDER BY expression")
            if in_lower(v):
                return k
        return n
    last = -1
    for k in range(n):
        v = ovals[idxs[k]][0]
        if v is None:
            if w.order[0].nulls_first:
                continue
            break
        if not is_num(v):
            raise WindowError(FRAME_ERROR,
                              "RANGE with offset requires a numeric ORDER BY expression")
        if in_upper(v):
            last = k
        else:
            break
    return last


class ShardSpec:
    def __init__(self, files):
        self.files = files


def get_table(tables, cache, name):
    if name in cache:
        return cache[name]
    path = tables.get(name)
    if path is None:
        lowered = {k.lower(): k for k in tables}
        key = lowered.get(name.lower())
        if key is None:
            alt = name.replace("/", ".")
            key = lowered.get(alt.lower())
        if key is None:
            raise QueryError("Unknown table: %s" % name)
        name_key = key
        path = tables[key]
    else:
        name_key = name
    if isinstance(path, ShardSpec):
        t = load_sharded_table(name_key, path.files)
    else:
        t = load_table(name_key, path)
    cache[name] = t
    return t


def equi_join_keys(on, left_width, total_width):
    """If ON is a single equality between a left col and right col, return (li, ri)."""
    if isinstance(on, Compare) and on.op == "=" and isinstance(on.left, ColumnRef) \
            and isinstance(on.right, ColumnRef):
        a, b = on.left.index, on.right.index
        if a < left_width <= b:
            return a, b
        if b < left_width <= a:
            return b, a
    return None


def hash_key(v):
    if is_num(v):
        return ("n", v)
    if isinstance(v, str):
        n = to_num(v)
        if n is not None and re.match(r"^\s*[+-]?(\d+\.?\d*|\.\d+)\s*$", v):
            return ("n", n)
    return ("s", v)


def do_join(left_rows, left_width, right_rows, right_width, join, scope):
    kind = join.kind
    total = left_width + right_width
    null_left = [None] * left_width
    null_right = [None] * right_width
    out = []
    if kind == "CROSS":
        for l in left_rows:
            for r in right_rows:
                out.append(l + r)
        return out
    keys = equi_join_keys(join.on, left_width, total)
    right_matched = [False] * len(right_rows)
    if keys is not None:
        li, ri = keys
        ri_local = ri - left_width
        index = {}
        for j, r in enumerate(right_rows):
            v = r[ri_local]
            if v is None:
                continue
            index.setdefault(hash_key(v), []).append(j)
        for l in left_rows:
            v = l[li]
            matches = index.get(hash_key(v), []) if v is not None else []
            for j in matches:
                out.append(l + right_rows[j])
                right_matched[j] = True
            if not matches and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    else:
        for l in left_rows:
            matched = False
            for j, r in enumerate(right_rows):
                combined = l + r
                if truth(evaluate(join.on, Context(combined))) is True:
                    out.append(combined)
                    matched = True
                    right_matched[j] = True
            if not matched and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        if kind == "RIGHT":
            # Keep right-side ordering semantics: re-emit in right-table order
            pass
        for j, r in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + r)
    return out


def execute(query, tables):
    cache = {}
    scope = Scope()
    base = get_table(tables, cache, query.from_table.name)
    scope.add(base, query.from_table.alias)
    rows = [list(r) for r in base.rows]
    width = len(base.columns)
    for join in query.joins:
        t = get_table(tables, cache, join.table.name)
        scope.add(t, join.table.alias)
        if join.on is not None:
            if contains_window(join.on):
                raise WindowError(INVALID_WINDOW_SPEC,
                                  "Window functions are not allowed in JOIN conditions")
            if contains_aggregate(join.on):
                raise QueryError("Aggregate functions are not allowed in JOIN conditions")
            resolve_columns(join.on, scope)
        rows = do_join(rows, width, t.rows, len(t.columns), join, scope)
        width += len(t.columns)

    # WHERE
    if query.where is not None:
        if contains_window(query.where):
            raise WindowError(INVALID_WINDOW_SPEC, "Window functions are not allowed in WHERE")
        if contains_aggregate(query.where):
            raise QueryError("Aggregate functions are not allowed in WHERE")
        resolve_columns(query.where, scope)
        rows = [r for r in rows if truth(evaluate(query.where, Context(r))) is True]

    # Expand select list
    out_exprs = []  # (expr, name)
    for item in query.select:
        if isinstance(item.expr, Star):
            for idx, colname in scope.star_indices(item.expr.qualifier):
                ref = ColumnRef(None, colname)
                ref.index = idx
                out_exprs.append((ref, colname))
        else:
            out_exprs.append((item.expr, item.alias if item.alias is not None else item.text))

    alias_map = {}
    for expr, name in out_exprs:
        alias_map.setdefault(name.lower(), expr)

    # GROUP BY resolution
    group_indices = []
    for g in query.group_by:
        if isinstance(g, Literal) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(out_exprs):
                raise QueryError("GROUP BY position %d is out of range" % pos)
            g = out_exprs[pos - 1][0]
        if contains_window(g):
            raise WindowError(INVALID_WINDOW_SPEC, "Window functions are not allowed in GROUP BY")
        if not isinstance(g, ColumnRef):
            raise QueryError("GROUP BY supports column references only")
        try:
            resolve_columns(g, scope)
        except QueryError:
            target = alias_map.get(g.name.lower()) if g.qualifier is None else None
            if isinstance(target, ColumnRef):
                resolve_columns(target, scope)
                g = target
            else:
                raise
        group_indices.append(g.index)

    has_agg = any(contains_aggregate(e) for e, _ in out_exprs) or \
        (query.having is not None) or \
        any(contains_aggregate(o.expr) for o in query.order_by)
    grouped = bool(query.group_by) or has_agg

    group_set = set(group_indices)

    def check_grouped(ref):
        if grouped and ref.index not in group_set:
            raise QueryError(
                "Column '%s' must appear in the GROUP BY clause or be used in an aggregate function"
                % ref.text())

    for expr, _ in out_exprs:
        resolve_columns(expr, scope, check_grouped)
    if query.having is not None:
        if contains_window(query.having):
            raise WindowError(INVALID_WINDOW_SPEC, "Window functions are not allowed in HAVING")
        resolve_columns(query.having, scope, check_grouped)

    # ORDER BY resolution: returns ("out", position) or ("expr", expr)
    order_specs = []
    for o in query.order_by:
        e = o.expr
        if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(out_exprs):
                raise QueryError("ORDER BY position %d is out of range" % e.value)
            order_specs.append(("out", e.value - 1, o))
            continue
        if isinstance(e, ColumnRef) and e.qualifier is None:
            pos = None
            for i, (_, name) in enumerate(out_exprs):
                if name == e.name:
                    pos = i
                    break
            if pos is None:
                for i, (_, name) in enumerate(out_exprs):
                    if name.lower() == e.name.lower():
                        pos = i
                        break
            if pos is not None:
                order_specs.append(("out", pos, o))
                continue
        if isinstance(e, Aggregate):
            # match by text against select items
            pos = None
            for i, (ex, name) in enumerate(out_exprs):
                if isinstance(ex, Aggregate) and ex.text.replace(" ", "").lower() == \
                        e.text.replace(" ", "").lower():
                    pos = i
                    break
            if pos is not None:
                order_specs.append(("out", pos, o))
                continue
        resolve_columns(e, scope, check_grouped)
        if query.distinct:
            # must be one of the output expressions
            pos = None
            if isinstance(e, ColumnRef):
                for i, (ex, _) in enumerate(out_exprs):
                    if isinstance(ex, ColumnRef) and ex.index == e.index:
                        pos = i
                        break
            if pos is None:
                raise QueryError("For SELECT DISTINCT, ORDER BY expressions must appear in select list")
            order_specs.append(("out", pos, o))
            continue
        order_specs.append(("expr", e, o))

    # Build contexts
    if grouped:
        groups = {}
        order = []
        for r in rows:
            key = tuple(hash_key(r[i]) if r[i] is not None else None for i in group_indices)
            g = groups.get(key)
            if g is None:
                g = groups[key] = []
                order.append(key)
            g.append(r)
        contexts = []
        if not group_indices:
            rep = rows[0] if rows else [None] * width
            contexts.append(Context(rep, rows))
        else:
            for key in order:
                grp = groups[key]
                contexts.append(Context(grp[0], grp))
            if not query.order_by:
                def gkey(ctx):
                    return tuple((ctx.row[i] is None, sort_key(ctx.row[i]) if ctx.row[i] is not None else (0, 0))
                                 for i in group_indices)
                try:
                    contexts.sort(key=gkey)
                except TypeError:
                    pass
        if query.having is not None:
            contexts = [c for c in contexts if truth(evaluate(query.having, c)) is True]
    else:
        contexts = [Context(r) for r in rows]

    # Window functions (evaluated after WHERE/GROUP BY/HAVING, before DISTINCT/ORDER BY)
    windows = []
    for expr, _ in out_exprs:
        collect_windows(expr, windows)
    for spec in order_specs:
        if spec[0] == "expr":
            collect_windows(spec[1], windows)
    if windows:
        for c in contexts:
            c.wv = {}
        current = list(range(len(contexts)))
        for w in windows:
            vals, current = compute_window(w, contexts, current)
            wid = id(w)
            for c, v in zip(contexts, vals):
                c.wv[wid] = v

    # Project
    results = []
    for ctx in contexts:
        vals = [evaluate(e, ctx) for e, _ in out_exprs]
        extra = [evaluate(spec[1], ctx) if spec[0] == "expr" else None for spec in order_specs]
        results.append((vals, extra))

    if query.distinct:
        seen = set()
        uniq = []
        for vals, extra in results:
            key = tuple(hash_key(v) if v is not None else None for v in vals)
            if key in seen:
                continue
            seen.add(key)
            uniq.append((vals, extra))
        results = uniq

    # ORDER BY: stable sorts from last key to first
    for k in range(len(order_specs) - 1, -1, -1):
        kind, ref, o = order_specs[k]

        def getv(item, kind=kind, ref=ref, k=k):
            return item[0][ref] if kind == "out" else item[1][k]

        nonnull = [it for it in results if getv(it) is not None]
        nulls = [it for it in results if getv(it) is None]
        try:
            nonnull.sort(key=lambda it: sort_key(getv(it)), reverse=o.desc)
        except TypeError:
            nonnull.sort(key=lambda it: str(getv(it)), reverse=o.desc)
        nulls_first = o.nulls_first if o.nulls_first is not None else False
        results = (nulls + nonnull) if nulls_first else (nonnull + nulls)

    start = query.offset or 0
    if query.limit is not None:
        results = results[start:start + query.limit]
    else:
        results = results[start:]

    headers = [name for _, name in out_exprs]
    return headers, [vals for vals, _ in results]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(headers, rows):
    def cell(v):
        s = format_value(v)
        if s is None:
            s = "NULL"
        return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    hdr = [h.replace("|", "\\|") for h in headers]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max([len(hdr[i])] + [len(r[i]) for r in body] + [1]) for i in range(len(hdr))]
    lines = ["| " + " | ".join(hdr[i].ljust(widths[i]) for i in range(len(hdr))) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(len(r))) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional output CSV path")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into TABLE (repeatable)")
    args = ap.parse_args(argv)

    try:
        if not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        tables = discover_tables(args.data)
        for spec in args.sharded:
            tname, sep, pattern = spec.partition("=")
            tname = tname.strip()
            if not sep or not tname or not pattern:
                raise QueryError("Invalid --sharded value (expected TABLE=GLOB): %s" % spec)
            for k in [k for k in tables if k.lower() == tname.lower()]:
                del tables[k]
            tables[tname] = ShardSpec(expand_shard_glob(pattern))
        headers, rows = execute(query, tables)
        print(to_markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except WindowError as e:
        print("Error: %s: %s: %s" % (e.group, e.kind, e), file=sys.stderr)
        return e.code
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except RecursionError:
        print("Error: query too deeply nested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
