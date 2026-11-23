#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/JSON/Parquet files."""

import argparse
import glob
import bz2
import csv
import datetime
import gzip
import io
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""

    group = "WINDOW_ERROR"
    exit_code = 3

    def __init__(self, kind, msg):
        QueryError.__init__(self, msg)
        self.kind = kind


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "BETWEEN", "CROSS", "NULLS", "FIRST", "LAST", "ALL", "UNION", "TRUE",
    "FALSE",
}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Tok(object):
    __slots__ = ("kind", "value", "pos", "raw")

    def __init__(self, kind, value, pos, raw=None):
        self.kind = kind  # 'kw', 'ident', 'qident', 'str', 'num', 'op', 'eof'
        self.value = value
        self.pos = pos
        self.raw = value if raw is None else raw

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
    i = 0
    n = len(sql)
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
            toks.append(Tok("str", "".join(buf), i))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise QueryError("Unterminated quoted identifier")
                if sql[j] == close:
                    if close != "]" and j + 1 < n and sql[j + 1] == close:
                        buf.append(close)
                        j += 2
                        continue
                    break
                buf.append(sql[j])
                j += 1
            toks.append(Tok("qident", "".join(buf), i))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()
                           and not (toks and toks[-1].kind in ("ident", "qident"))):
            m = re.compile(r"\d*\.?\d*(?:[eE][+-]?\d+)?").match(sql, i)
            text = m.group(0)
            toks.append(Tok("num", text, i))
            i = m.end()
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            word = m.group(0)
            if word.upper() in KEYWORDS:
                toks.append(Tok("kw", word.upper(), i, word))
            else:
                toks.append(Tok("ident", word, i))
            i = m.end()
            continue
        two = sql[i:i + 2]
        if two in ("<=", ">=", "!=", "<>", "=="):
            toks.append(Tok("op", {"<>": "!=", "==": "="}.get(two, two), i))
            i += 2
            continue
        if c in "=<>(),.*+-/%;":
            toks.append(Tok("op", c, i))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok("eof", None, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node(object):
    def key(self):
        raise NotImplementedError

    def __eq__(self, other):
        return isinstance(other, Node) and self.key() == other.key()

    def __hash__(self):
        return hash(self.key())


class Col(Node):
    def __init__(self, parts):
        self.parts = parts

    def key(self):
        return ("col", tuple(self.parts))


class Star(Node):
    def __init__(self, qualifier=None):
        self.qualifier = qualifier

    def key(self):
        return ("star", self.qualifier)


class Lit(Node):
    def __init__(self, value):
        self.value = value

    def key(self):
        return ("lit", type(self.value).__name__, self.value)


class Agg(Node):
    def __init__(self, func, arg, distinct=False):
        self.func = func
        self.arg = arg  # Node or None for COUNT(*)
        self.distinct = distinct

    def key(self):
        return ("agg", self.func, self.arg.key() if self.arg else None, self.distinct)


class Window(Node):
    def __init__(self, func, arg, distinct, partition, order, frame):
        self.func = func
        self.arg = arg  # Node or None (COUNT(*) / ranking functions)
        self.distinct = distinct
        self.partition = partition  # list of Node
        self.order = order  # list of OrderItem
        self.frame = frame  # (mode, start, end); bounds are tuples

    def key(self):
        return ("win", self.func, self.arg.key() if self.arg else None, self.distinct,
                tuple(p.key() for p in self.partition),
                tuple((o.expr.key(), o.desc, o.nulls) for o in self.order), self.frame)


class BinOp(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def key(self):
        return ("bin", self.op, self.left.key(), self.right.key())


class Unary(Node):
    def __init__(self, op, operand):
        self.op = op  # 'NOT', '-'
        self.operand = operand

    def key(self):
        return ("un", self.op, self.operand.key())


class Like(Node):
    def __init__(self, operand, pattern, negated):
        self.operand = operand
        self.pattern = pattern
        self.negated = negated

    def key(self):
        return ("like", self.operand.key(), self.pattern.key(), self.negated)


class IsNull(Node):
    def __init__(self, operand, negated):
        self.operand = operand
        self.negated = negated

    def key(self):
        return ("isnull", self.operand.key(), self.negated)


class InList(Node):
    def __init__(self, operand, items, negated):
        self.operand = operand
        self.items = items
        self.negated = negated

    def key(self):
        return ("in", self.operand.key(), tuple(i.key() for i in self.items), self.negated)


class Between(Node):
    def __init__(self, operand, low, high, negated):
        self.operand = operand
        self.low = low
        self.high = high
        self.negated = negated

    def key(self):
        return ("between", self.operand.key(), self.low.key(), self.high.key(), self.negated)


def children(node):
    if isinstance(node, Window):
        return ([node.arg] if node.arg is not None else []) + list(node.partition) + \
            [o.expr for o in node.order]
    if isinstance(node, Agg):
        return [node.arg] if node.arg is not None else []
    if isinstance(node, BinOp):
        return [node.left, node.right]
    if isinstance(node, Unary):
        return [node.operand]
    if isinstance(node, Like):
        return [node.operand, node.pattern]
    if isinstance(node, IsNull):
        return [node.operand]
    if isinstance(node, InList):
        return [node.operand] + list(node.items)
    if isinstance(node, Between):
        return [node.operand, node.low, node.high]
    return []


def walk(node):
    yield node
    for ch in children(node):
        for x in walk(ch):
            yield x


def contains_agg(node):
    return any(isinstance(n, Agg) for n in walk(node))


def contains_window(node):
    return any(isinstance(n, Window) for n in walk(node))


def reject_window(node, where):
    if node is not None and contains_window(node):
        raise WindowError("INVALID_WINDOW_SPEC",
                          "Window functions are not allowed in %s" % where)


class SelectItem(object):
    def __init__(self, expr, alias, text):
        self.expr = expr
        self.alias = alias
        self.text = text


class TableRef(object):
    def __init__(self, name, alias):
        self.name = name
        self.alias = alias


class JoinClause(object):
    def __init__(self, kind, table, on):
        self.kind = kind
        self.table = table
        self.on = on


class OrderItem(object):
    def __init__(self, expr, desc, nulls):
        self.expr = expr
        self.desc = desc
        self.nulls = nulls  # None, 'FIRST', 'LAST'


class Query(object):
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

class Parser(object):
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
        if t.kind != "eof":
            self.i += 1
        return t

    def is_kw(self, *words):
        return self.cur.kind == "kw" and self.cur.value in words

    def is_op(self, *ops):
        return self.cur.kind == "op" and self.cur.value in ops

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
        t = self.cur
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError("%s near %s (position %d)" % (msg, found, t.pos))

    def is_name(self):
        return self.cur.kind in ("ident", "qident")

    def name(self):
        if not self.is_name():
            self.error("Expected identifier")
        return self.advance().value

    # -- statement --------------------------------------------------------
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select = self.parse_select_list()
        self.expect_kw("FROM")
        q.from_table = self.parse_table_ref()
        while True:
            kind = None
            if self.accept_kw("INNER"):
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            elif self.accept_kw("CROSS"):
                kind = "CROSS"
            elif self.is_kw("JOIN"):
                kind = "INNER"
            else:
                break
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.parse_expr()
                reject_window(on, "JOIN ... ON")
                if contains_agg(on):
                    raise QueryError("Aggregate functions are not allowed in JOIN ... ON")
            q.joins.append(JoinClause(kind, table, on))
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
            reject_window(q.where, "WHERE")
            if contains_agg(q.where):
                raise QueryError("Aggregate functions are not allowed in WHERE")
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_expr())
            while self.accept_op(","):
                q.group_by.append(self.parse_expr())
            for g in q.group_by:
                reject_window(g, "GROUP BY")
                if contains_agg(g):
                    raise QueryError("Aggregate functions are not allowed in GROUP BY")
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
            reject_window(q.having, "HAVING")
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.parse_nonneg_int("LIMIT")
                if q.offset is None and self.accept_op(","):
                    # LIMIT offset, count
                    q.offset = q.limit
                    q.limit = self.parse_nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.parse_nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.cur.kind != "eof":
            self.error("Unexpected token")
        return q

    def parse_nonneg_int(self, what):
        t = self.cur
        if t.kind != "num" or not t.value.isdigit():
            self.error("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.accept_op(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        start = self.cur.pos
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None, "*")
        # qualified star: a.b.*
        j = self.i
        parts = []
        while (self.toks[j].kind in ("ident", "qident") or (parts and self.toks[j].kind == "kw")) \
                and self.toks[j + 1].kind == "op" and self.toks[j + 1].value == ".":
            parts.append(self.toks[j].raw)
            j += 2
            if self.toks[j].kind == "op" and self.toks[j].value == "*":
                self.i = j + 1
                return SelectItem(Star(".".join(parts)), None, ".".join(parts) + ".*")
        expr = self.parse_expr()
        end_tok = self.toks[self.i - 1]
        text = self.sql[start:self.cur.pos].strip() if self.cur.kind != "eof" \
            else self.sql[start:].strip()
        del end_tok
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind == "str":
                alias = self.advance().value
            else:
                alias = self.name()
        elif self.is_name():
            alias = self.advance().value
        elif self.cur.kind == "str":
            alias = self.advance().value
        return SelectItem(expr, alias, text)

    def parse_table_ref(self):
        parts = [self.name()]
        while self.is_op(".") and self.peek().kind in ("ident", "qident", "kw"):
            self.advance()
            parts.append(self.advance().raw if self.cur.kind == "kw" else self.name())
        alias = None
        if self.accept_kw("AS"):
            alias = self.name()
        elif self.is_name():
            alias = self.advance().value
        return TableRef(".".join(parts), alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls = None
        if self.accept_kw("NULLS"):
            if self.accept_kw("FIRST"):
                nulls = "FIRST"
            elif self.accept_kw("LAST"):
                nulls = "LAST"
            else:
                self.error("Expected FIRST or LAST")
        return OrderItem(expr, desc, nulls)

    # -- window functions -------------------------------------------------
    def is_word(self, *words):
        return self.cur.kind == "ident" and self.cur.value.upper() in words

    def is_over(self):
        return self.is_word("OVER")

    def win_error(self, kind, msg):
        t = self.cur
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise WindowError(kind, "%s near %s (position %d)" % (msg, found, t.pos))

    def parse_over(self, func, arg, distinct):
        self.advance()  # OVER
        if not self.is_op("("):
            self.win_error("INVALID_WINDOW_SPEC", "Expected '(' after OVER")
        self.advance()
        partition = []
        order = []
        frame = None
        try:
            if self.is_word("PARTITION"):
                self.advance()
                if not self.accept_kw("BY"):
                    self.win_error("INVALID_WINDOW_SPEC", "Expected BY after PARTITION")
                partition.append(self.parse_expr())
                while self.accept_op(","):
                    partition.append(self.parse_expr())
            if self.is_kw("ORDER"):
                self.advance()
                if not self.accept_kw("BY"):
                    self.win_error("INVALID_WINDOW_SPEC", "Expected BY after ORDER")
                order.append(self.parse_order_item())
                while self.accept_op(","):
                    order.append(self.parse_order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        for e in partition + [o.expr for o in order]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested in a window specification")
        if self.is_word("ROWS", "RANGE", "GROUPS"):
            frame = self.parse_frame()
        if not self.is_op(")"):
            if self.is_word("ROWS", "RANGE", "GROUPS") or self.is_kw("BETWEEN"):
                self.win_error("FRAME_ERROR", "Invalid frame clause")
            self.win_error("INVALID_WINDOW_SPEC", "Invalid window specification")
        self.advance()
        if frame is not None and frame[0] == "RANGE" and \
                any(b[0] in ("P", "F") for b in frame[1:]):
            if len(order) != 1:
                raise WindowError("FRAME_ERROR", "RANGE with an offset requires exactly one "
                                  "ORDER BY expression")
        return Window(func, arg, distinct, partition, order, frame)

    def parse_frame(self):
        mode = self.advance().value.upper()
        if mode == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.accept_kw("BETWEEN"):
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                self.win_error("FRAME_ERROR", "Expected AND in frame clause")
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CR",)
            if start[0] in ("F", "UF"):
                raise WindowError("FRAME_ERROR", "Frame start cannot be FOLLOWING "
                                  "without an explicit frame end")
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if mode == "ROWS":
            for b in (start, end):
                if b[0] in ("P", "F") and not isinstance(b[1], int):
                    raise WindowError("FRAME_ERROR", "ROWS frame offsets must be integers")
        rank = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        return (mode, start, end)

    def parse_frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return ("UP",)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("UF",)
            self.win_error("FRAME_ERROR", "Expected PRECEDING or FOLLOWING")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                self.win_error("FRAME_ERROR", "Expected ROW after CURRENT")
            self.advance()
            return ("CR",)
        if self.cur.kind == "num" or self.is_op("-"):
            neg = bool(self.accept_op("-"))
            t = self.cur
            if t.kind != "num":
                self.win_error("FRAME_ERROR", "Invalid frame offset")
            self.advance()
            if neg:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            try:
                n = Decimal(t.value)
            except InvalidOperation:
                self.win_error("FRAME_ERROR", "Invalid frame offset")
            if n == n.to_integral_value():
                n = int(n)
            if self.is_word("PRECEDING"):
                self.advance()
                return ("P", n)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("F", n)
            self.win_error("FRAME_ERROR", "Expected PRECEDING or FOLLOWING")
        self.win_error("FRAME_ERROR", "Invalid frame bound")

    # -- expressions ------------------------------------------------------
    def parse_expr(self):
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
            return Unary("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_additive()
        while True:
            if self.is_op("=", "!=", "<", "<=", ">", ">="):
                op = self.advance().value
                left = BinOp(op, left, self.parse_additive())
                continue
            negated = False
            save = self.i
            if self.is_kw("NOT") and self.peek().kind == "kw" and \
                    self.peek().value in ("LIKE", "IN", "BETWEEN"):
                self.advance()
                negated = True
            if self.accept_kw("LIKE"):
                left = Like(left, self.parse_additive(), negated)
                continue
            if self.accept_kw("IN"):
                self.expect_op("(")
                items = [self.parse_expr()]
                while self.accept_op(","):
                    items.append(self.parse_expr())
                self.expect_op(")")
                left = InList(left, items, negated)
                continue
            if self.accept_kw("BETWEEN"):
                low = self.parse_additive()
                self.expect_kw("AND")
                high = self.parse_additive()
                left = Between(left, low, high, negated)
                continue
            self.i = save
            if self.accept_kw("IS"):
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            return left

    def parse_additive(self):
        left = self.parse_multiplicative()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_multiplicative())
        return left

    def parse_multiplicative(self):
        left = self.parse_unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.accept_op("-"):
            operand = self.parse_unary()
            if isinstance(operand, Lit) and isinstance(operand.value, (int, Decimal)) \
                    and not isinstance(operand.value, bool):
                return Lit(-operand.value)
            return Unary("-", operand)
        if self.accept_op("+"):
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        t = self.cur
        if t.kind == "num":
            self.advance()
            if re.match(r"^\d+$", t.value):
                return Lit(int(t.value))
            try:
                return Lit(Decimal(t.value))
            except InvalidOperation:
                self.error("Invalid number")
        if t.kind == "str":
            self.advance()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Lit(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(t.value == "TRUE")
        if self.accept_op("("):
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "ident" and t.value.upper() in AGGREGATES and \
                self.peek().kind == "op" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            arg = None
            distinct = False
            if self.is_op("*"):
                if func != "COUNT":
                    self.error("%s(*) is not supported" % func)
                self.advance()
            else:
                distinct = bool(self.accept_kw("DISTINCT"))
                if not distinct:
                    self.accept_kw("ALL")
                arg = self.parse_expr()
            self.expect_op(")")
            if arg is not None and contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside %s()" % func)
            if self.is_over():
                return self.parse_over(func, arg, distinct)
            if arg is not None and contains_agg(arg):
                raise QueryError("Nested aggregate functions are not allowed")
            return Agg(func, arg, distinct)
        if t.kind == "ident" and t.value.upper() in RANKING and \
                self.peek().kind == "op" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "%s() does not take arguments" % func)
            self.advance()
            if not self.is_over():
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "%s() requires an OVER clause" % func)
            return self.parse_over(func, None, False)
        if t.kind == "ident" and self.peek().kind == "op" and self.peek().value == "(":
            raise QueryError("Unsupported function: %s" % t.value)
        if t.kind in ("ident", "qident"):
            parts = [self.advance().value]
            while self.is_op(".") and self.peek().kind in ("ident", "qident", "kw"):
                self.advance()
                parts.append(self.advance().raw)
            return Col(parts)
        self.error("Unexpected token in expression")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


FORMAT_EXTS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
COMPRESSION_EXTS = (".gz", ".bz2")


def split_data_filename(fn):
    """Return (stem, fmt, compression) or None if not a supported data file."""
    low = fn.lower()
    comp = None
    for c in COMPRESSION_EXTS:
        if low.endswith(c):
            comp = c[1:]
            fn = fn[:-len(c)]
            low = low[:-len(c)]
            break
    for ext in FORMAT_EXTS:
        if low.endswith(ext) and len(fn) > len(ext):
            return fn[:-len(ext)], ext[1:], comp
    return None


def table_name_for(rel_dir, stem):
    parts = [] if rel_dir in ("", ".") else rel_dir.replace(os.sep, "/").split("/")
    parts.append(stem)
    return ".".join(p.replace(".", "_") for p in parts)


def open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def read_bytes(path, comp):
    with open_binary(path, comp) as f:
        return f.read()


def decode_text(data):
    return data.decode("utf-8-sig")


def native_value(v):
    """Normalize a natively-typed value (from JSON/Parquet) for the engine."""
    if v is None or isinstance(v, (bool, int, Decimal)):
        return v
    if isinstance(v, float):
        if v != v:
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
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    return str(v)


class RawData(object):
    """Column names plus per-column value lists; text=True means string cells."""

    def __init__(self, columns, cols, nrows):
        self.columns = columns
        self.cols = cols
        self.nrows = nrows


def parse_delimited(text, delim, label):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    raw_rows = []
    try:
        for row in reader:
            if header is None:
                if not row or all(not c.strip() for c in row):
                    continue
                header = [c.strip() for c in row]
                continue
            if not row:
                continue
            raw_rows.append(row)
    except csv.Error as e:
        raise QueryError("Cannot read %s: %s" % (label, e))
    if header is None:
        raise QueryError("Invalid file %s: missing header" % label)
    if any(h == "" for h in header):
        raise QueryError("Invalid file %s: empty column name in header" % label)
    check_unique_columns(header, label)
    ncols = len(header)
    cols = [[] for _ in range(ncols)]
    for row in raw_rows:
        if len(row) > ncols:
            if any(c.strip() for c in row[ncols:]):
                raise QueryError("Invalid file %s: row has more fields than header" % label)
            row = row[:ncols]
        for k in range(ncols):
            v = row[k] if k < len(row) else ""
            cols[k].append(None if v.strip() == "" else v)
    return RawData(header, cols, len(raw_rows))


def check_unique_columns(columns, label):
    seen = set()
    for c in columns:
        if c in seen:
            raise QueryError("Invalid file %s: duplicate column name '%s'" % (label, c))
        seen.add(c)


def records_to_raw(records, label):
    columns = []
    index = {}
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON file %s: expected objects as records" % label)
        for k in rec:
            if k not in index:
                index[k] = len(columns)
                columns.append(k)
    cols = [[native_value(rec.get(c)) for rec in records] for c in columns]
    return RawData(columns, cols, len(records))


def parse_json_text(text, label, lines):
    if not lines:
        try:
            doc = json.loads(text)
        except ValueError:
            lines = True
    if lines:
        records = []
        for ln, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError as e:
                raise QueryError("Invalid JSON in %s (line %d): %s" % (label, ln, e))
        return records_to_raw(records, label)
    if isinstance(doc, list):
        if doc and all(isinstance(r, list) for r in doc):
            raise QueryError("Invalid JSON file %s: rows without column names" % label)
        return records_to_raw(doc, label)
    if isinstance(doc, dict):
        if "columns" in doc and "data" in doc and isinstance(doc["columns"], list) \
                and isinstance(doc["data"], list):
            columns = [str(c) for c in doc["columns"]]
            check_unique_columns(columns, label)
            n = len(columns)
            cols = [[] for _ in range(n)]
            for row in doc["data"]:
                if not isinstance(row, list) or len(row) != n:
                    raise QueryError("Invalid JSON file %s: malformed data row" % label)
                for k in range(n):
                    cols[k].append(native_value(row[k]))
            return RawData(columns, cols, len(doc["data"]))
        if doc and all(isinstance(v, list) for v in doc.values()):
            lengths = set(len(v) for v in doc.values())
            if len(lengths) > 1:
                raise QueryError("Invalid JSON file %s: columns have different lengths"
                                 % label)
            nrows = lengths.pop()
            columns = list(doc.keys())
            cols = [[native_value(v) for v in doc[c]] for c in columns]
            return RawData(columns, cols, nrows)
        if doc and all(isinstance(v, dict) for v in doc.values()):
            # pandas orient="columns": {col: {index: value}}
            columns = list(doc.keys())
            idx = []
            seen = set()
            for c in columns:
                for k in doc[c]:
                    if k not in seen:
                        seen.add(k)
                        idx.append(k)
            cols = [[native_value(doc[c].get(i)) for i in idx] for c in columns]
            return RawData(columns, cols, len(idx))
        if not doc:
            return RawData([], [], 0)
        return records_to_raw([doc], label)
    raise QueryError("Invalid JSON file %s: unsupported structure" % label)


def parse_parquet(data, label):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        tbl = pq.read_table(io.BytesIO(data))
    except Exception as e:  # pyarrow raises a variety of exception types
        raise QueryError("Cannot read %s: %s" % (label, e))
    columns = [str(c) for c in tbl.column_names]
    check_unique_columns(columns, label)
    cols = []
    for i in range(tbl.num_columns):
        try:
            values = tbl.column(i).to_pylist()
        except Exception as e:
            raise QueryError("Cannot read %s: %s" % (label, e))
        cols.append([native_value(v) for v in values])
    return RawData(columns, cols, tbl.num_rows)


def read_raw(path, fmt, comp):
    label = "'%s'" % os.path.basename(path)
    try:
        data = read_bytes(path, comp)
    except (OSError, EOFError, ValueError) as e:
        raise QueryError("Cannot read %s: %s" % (label, e))
    if fmt == "parquet":
        return parse_parquet(data, label)
    try:
        text = decode_text(data)
    except UnicodeDecodeError as e:
        raise QueryError("Cannot read %s: %s" % (label, e))
    if fmt == "csv":
        return parse_delimited(text, ",", label)
    if fmt == "tsv":
        return parse_delimited(text, "\t", label)
    if fmt == "json":
        return parse_json_text(text, label, lines=False)
    if fmt == "jsonl":
        return parse_json_text(text, label, lines=True)
    raise QueryError("Unsupported file format: %s" % fmt)


class Table(object):
    def __init__(self, name, sources, sharded=False):
        self.name = name
        self.sharded = sharded
        self.sources = sources  # list of (path, fmt, comp)
        self._loaded = False
        self.columns = None
        self.rows = None

    @property
    def path(self):
        return self.sources[0][0] if self.sources else self.name

    def _read_shard(self, p, f, c):
        try:
            data = read_bytes(p, c)
        except (OSError, EOFError, ValueError) as e:
            raise QueryError("Cannot read '%s': %s" % (os.path.basename(p), e))
        if f != "parquet" and not data.strip():
            return RawData([], [], 0)
        return read_raw(p, f, c)

    def load(self):
        if self._loaded:
            return
        if self.sharded:
            pairs = [(src, self._read_shard(*src)) for src in self.sources]
            pairs = [(src, raw) for src, raw in pairs if raw.columns or raw.nrows]
            if not pairs:
                self.columns = []
                self.rows = []
                self._loaded = True
                return
            srcs = [src for src, _ in pairs]
            parts = [raw for _, raw in pairs]
        else:
            srcs = self.sources
            parts = [read_raw(p, f, c) for p, f, c in self.sources]
        header = parts[0].columns
        for (p, _, _), raw in zip(srcs[1:], parts[1:]):
            if raw.columns != header and (len(raw.columns) != len(header)
                                          or set(raw.columns) != set(header)):
                raise QueryError(
                    "Files for table '%s' have different columns: %s has [%s], %s has [%s]"
                    % (self.name, os.path.basename(srcs[0][0]), ", ".join(header),
                       os.path.basename(p), ", ".join(raw.columns)))
        if not header:
            raise QueryError("Table '%s' has no columns" % self.name)
        merged = [[] for _ in header]
        for raw in parts:
            pos = {c: k for k, c in enumerate(raw.columns)}
            for k, c in enumerate(header):
                merged[k].extend(raw.cols[pos[c]])
        typed_cols = [convert_column(c) for c in merged]
        nrows = sum(r.nrows for r in parts)
        self.columns = list(header)
        self.rows = [tuple(tc[r] for tc in typed_cols) for r in range(nrows)]
        self._loaded = True


def convert_column(values):
    """Infer numeric types for string cells; natively typed values are kept."""
    strs = [v.strip() for v in values if isinstance(v, str)]
    if not strs:
        return list(values)
    others = [v for v in values if v is not None and not isinstance(v, str)]
    if others and not all(is_num(v) for v in others):
        return list(values)
    if all(INT_RE.match(v) for v in strs):
        return [int(v.strip()) if isinstance(v, str) else v for v in values]
    if all(DEC_RE.match(v) and not re.match(r"^[+-]?0\d", v) for v in strs):
        return [Decimal(v.strip()) if isinstance(v, str) else v for v in values]
    if others:
        return [fmt_value(v) if v is not None else None for v in values]
    return list(values)


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel_dir = os.path.relpath(root, data_dir)
        for fn in sorted(files):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = table_name_for(rel_dir, stem)
            src = (os.path.join(root, fn), fmt, comp)
            if name in tables:
                tables[name].sources.append(src)
            else:
                tables[name] = Table(name, [src])
    return tables


def parse_sharded_arg(arg):
    if "=" not in arg:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % arg)
    name, pattern = arg.split("=", 1)
    name = name.strip()
    if not name or not pattern:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % arg)
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    sources = []
    for p in paths:
        info = split_data_filename(os.path.basename(p))
        if info is None:
            continue
        _, fmt, comp = info
        sources.append((p, fmt, comp))
    return name, Table(name, sources, sharded=True)


def lookup_table(tables, name):
    if name in tables:
        return tables[name]
    alt = ".".join(p.replace(".", "_") for p in name.split("."))
    if alt in tables:
        return tables[alt]
    lowered = [t for n, t in tables.items() if n.lower() == name.lower()]
    if len(lowered) == 1:
        return lowered[0]
    raise QueryError("Unknown table: %s" % name)


# ---------------------------------------------------------------------------
# Values & semantics
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(s):
    if isinstance(s, bool):
        return int(s)
    if is_num(s):
        return s
    if isinstance(s, str):
        t = s.strip()
        if INT_RE.match(t):
            return int(t)
        if DEC_RE.match(t):
            return Decimal(t)
    return None


def coerce_pair(a, b):
    if is_num(a) and is_num(b):
        return a, b
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a, b
    if is_num(a) or is_num(b) or isinstance(a, bool) or isinstance(b, bool):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return na, nb
    return str(a) if not isinstance(a, str) else a, str(b) if not isinstance(b, str) else b


def compare(a, b):
    """Return -1/0/1, or None if either is NULL."""
    if a is None or b is None:
        return None
    a, b = coerce_pair(a, b)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def truthy(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    if isinstance(v, str):
        n = to_num(v)
        return n is not None and n != 0
    return bool(v)


_like_cache = {}


def like_match(value, pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        i = 0
        while i < len(pattern):
            c = pattern[i]
            if c == "\\" and i + 1 < len(pattern):
                out.append(re.escape(pattern[i + 1]))
                i += 2
                continue
            if c == "%":
                out.append(".*")
            elif c == "_":
                out.append(".")
            else:
                out.append(re.escape(c))
            i += 1
        rx = re.compile("^" + "".join(out) + "$", re.DOTALL)
        _like_cache[pattern] = rx
    return rx.match(value) is not None


def fmt_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent > 0:
            return str(int(v))
        s = format(v, "f")
        return s
    return str(v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Scope(object):
    """Describes the columns of a (joined) row."""

    def __init__(self):
        self.cols = []  # list of (binding_names(set), column_name)
        self.bindings = []  # list of (names set, start, end)

    def add_table(self, table, alias):
        names = set()
        if alias:
            names.add(alias)
        names.add(table.name)
        if not alias:
            names.add(table.name.split(".")[-1])
        start = len(self.cols)
        for c in table.columns:
            self.cols.append((names, c))
        self.bindings.append((names, start, len(self.cols)))

    def resolve(self, parts):
        colname = parts[-1]
        if len(parts) == 1:
            cands = [i for i, (_, c) in enumerate(self.cols) if c == colname]
            if not cands:
                cands = [i for i, (_, c) in enumerate(self.cols) if c.lower() == colname.lower()]
        else:
            qual = ".".join(parts[:-1])
            b = self.find_binding(qual)
            if b is None:
                raise QueryError("Unknown table or alias: %s" % qual)
            _, s, e = b
            cands = [i for i in range(s, e) if self.cols[i][1] == colname]
            if not cands:
                cands = [i for i in range(s, e) if self.cols[i][1].lower() == colname.lower()]
        if not cands:
            raise QueryError("Unknown column: %s" % ".".join(parts))
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
        return cands[0]

    def find_binding(self, qual):
        for b in self.bindings:
            if qual in b[0]:
                return b
        alt = ".".join(p.replace(".", "_") for p in qual.split("."))
        matches = [b for b in self.bindings
                   if alt in b[0] or any(n.lower() == qual.lower() for n in b[0])]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise QueryError("Ambiguous table reference: %s" % qual)
        return None

    def star_indices(self, qualifier):
        if qualifier is None:
            return list(range(len(self.cols)))
        b = self.find_binding(qualifier)
        if b is None:
            raise QueryError("Unknown table or alias: %s" % qualifier)
        return list(range(b[1], b[2]))


class Bound(object):
    """Expression compiled against a scope; Col nodes replaced by indexes."""


def bind(node, scope, alias_map=None):
    """Return a new tree where Col nodes carry a resolved index ('idx' attr)."""
    if isinstance(node, Col):
        path = []
        try:
            idx = scope.resolve(node.parts)
        except QueryError as err:
            if alias_map is not None and len(node.parts) == 1 and node.parts[0] in alias_map:
                return alias_map[node.parts[0]]
            idx = None
            for k in range(len(node.parts) - 1, 0, -1):
                try:
                    idx = scope.resolve(node.parts[:k])
                except QueryError:
                    continue
                path = node.parts[k:]
                break
            if idx is None:
                raise err
        b = Col(node.parts)
        b.idx = idx
        b.path = path
        return b
    if isinstance(node, (Lit, Star)):
        return node
    if isinstance(node, Agg):
        return Agg(node.func, bind(node.arg, scope) if node.arg is not None else None,
                   node.distinct)
    if isinstance(node, Window):
        return Window(node.func, bind(node.arg, scope) if node.arg is not None else None,
                      node.distinct, [bind(p, scope) for p in node.partition],
                      [OrderItem(bind(o.expr, scope), o.desc, o.nulls) for o in node.order],
                      node.frame)
    if isinstance(node, BinOp):
        return BinOp(node.op, bind(node.left, scope, alias_map), bind(node.right, scope, alias_map))
    if isinstance(node, Unary):
        return Unary(node.op, bind(node.operand, scope, alias_map))
    if isinstance(node, Like):
        return Like(bind(node.operand, scope, alias_map), bind(node.pattern, scope, alias_map),
                    node.negated)
    if isinstance(node, IsNull):
        return IsNull(bind(node.operand, scope, alias_map), node.negated)
    if isinstance(node, InList):
        return InList(bind(node.operand, scope, alias_map),
                      [bind(i, scope, alias_map) for i in node.items], node.negated)
    if isinstance(node, Between):
        return Between(bind(node.operand, scope, alias_map), bind(node.low, scope, alias_map),
                       bind(node.high, scope, alias_map), node.negated)
    raise QueryError("Unsupported expression")


def bkey(node):
    """Structural key of a bound expression using resolved column indexes."""
    if isinstance(node, Col):
        return ("col", node.idx)
    if isinstance(node, Lit):
        return node.key()
    if isinstance(node, Agg):
        return ("agg", node.func, bkey(node.arg) if node.arg is not None else None, node.distinct)
    if isinstance(node, Window):
        return ("win", node.func, bkey(node.arg) if node.arg is not None else None,
                node.distinct, tuple(bkey(p) for p in node.partition),
                tuple((bkey(o.expr), o.desc, o.nulls) for o in node.order), node.frame)
    if isinstance(node, BinOp):
        return ("bin", node.op, bkey(node.left), bkey(node.right))
    if isinstance(node, Unary):
        return ("un", node.op, bkey(node.operand))
    if isinstance(node, Like):
        return ("like", bkey(node.operand), bkey(node.pattern), node.negated)
    if isinstance(node, IsNull):
        return ("isnull", bkey(node.operand), node.negated)
    if isinstance(node, InList):
        return ("in", bkey(node.operand), tuple(bkey(i) for i in node.items), node.negated)
    if isinstance(node, Between):
        return ("between", bkey(node.operand), bkey(node.low), bkey(node.high), node.negated)
    return ("other", id(node))


class Ctx(object):
    """Evaluation context: a single row, or a group of rows."""

    def __init__(self, row, group=None, agg_cache=None):
        self.row = row
        self.group = group
        self.agg_cache = agg_cache
        self.win = None


def arith(op, a, b):
    if a is None or b is None:
        return None
    na, nb = to_num(a), to_num(b)
    if na is None or nb is None:
        if op == "+" and isinstance(a, str) and isinstance(b, str):
            return a + b
        raise QueryError("Arithmetic on non-numeric values: %r %s %r" % (a, op, b))
    if op == "+":
        return norm_dec(na + nb)
    if op == "-":
        return norm_dec(na - nb)
    if op == "*":
        return norm_dec(na * nb)
    if nb == 0:
        return None
    if op == "/":
        if isinstance(na, int) and isinstance(nb, int):
            q = abs(na) // abs(nb)
            return q if (na >= 0) == (nb >= 0) else -q
        return Decimal(na) / Decimal(nb)
    if op == "%":
        return Decimal(na) % Decimal(nb) if not (isinstance(na, int) and isinstance(nb, int)) \
            else int(abs(na) % abs(nb)) * (1 if na >= 0 else -1)
    raise QueryError("Unknown operator %s" % op)


_json_cache = {}


def extract_path(v, path):
    """Access a field of a nested (JSON-encoded) object value."""
    if not isinstance(v, str):
        return None
    doc = _json_cache.get(v)
    if doc is None:
        try:
            doc = json.loads(v)
        except ValueError:
            return None
        if len(_json_cache) < 100000:
            _json_cache[v] = doc
    for p in path:
        if isinstance(doc, dict):
            if p in doc:
                doc = doc[p]
            else:
                low = [k for k in doc if k.lower() == p.lower()]
                if len(low) != 1:
                    return None
                doc = doc[low[0]]
        elif isinstance(doc, list) and re.match(r"^\d+$", p) and int(p) < len(doc):
            doc = doc[int(p)]
        else:
            return None
    return native_value(doc)


def norm_dec(v):
    """Drop insignificant trailing zeros of computed decimals (29.50 -> 29.5)."""
    if isinstance(v, Decimal) and v.is_finite() and v.as_tuple().exponent < -1:
        t = v.normalize()
        if t.as_tuple().exponent >= 0:
            t = t.quantize(Decimal("0.1"))
        return t
    return v


def evaluate(node, ctx):
    if isinstance(node, Col):
        row = ctx.row
        if row is None:
            return None
        v = row[node.idx]
        path = getattr(node, "path", None)
        if path:
            return extract_path(v, path)
        return v
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, Window):
        if ctx.win is None:
            raise WindowError("INVALID_WINDOW_SPEC", "Window function used in an invalid context")
        return ctx.win[bkey(node)]
    if isinstance(node, Agg):
        if ctx.group is None:
            raise QueryError("Aggregate used outside of an aggregation context")
        k = bkey(node)
        if ctx.agg_cache is not None and k in ctx.agg_cache:
            return ctx.agg_cache[k]
        v = compute_agg(node, ctx.group)
        if ctx.agg_cache is not None:
            ctx.agg_cache[k] = v
        return v
    if isinstance(node, BinOp):
        op = node.op
        if op == "AND":
            l = truthy(evaluate(node.left, ctx))
            if l is False:
                return False
            r = truthy(evaluate(node.right, ctx))
            if r is False:
                return False
            if l is None or r is None:
                return None
            return True
        if op == "OR":
            l = truthy(evaluate(node.left, ctx))
            if l is True:
                return True
            r = truthy(evaluate(node.right, ctx))
            if r is True:
                return True
            if l is None or r is None:
                return None
            return False
        l = evaluate(node.left, ctx)
        r = evaluate(node.right, ctx)
        if op in ("=", "!=", "<", "<=", ">", ">="):
            c = compare(l, r)
            if c is None:
                return None
            return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                    ">": c > 0, ">=": c >= 0}[op]
        return arith(op, l, r)
    if isinstance(node, Unary):
        v = evaluate(node.operand, ctx)
        if node.op == "NOT":
            t = truthy(v)
            return None if t is None else (not t)
        if v is None:
            return None
        n = to_num(v)
        if n is None:
            raise QueryError("Cannot negate non-numeric value %r" % v)
        return -n
    if isinstance(node, Like):
        v = evaluate(node.operand, ctx)
        p = evaluate(node.pattern, ctx)
        if v is None or p is None:
            return None
        res = like_match(fmt_value(v), fmt_value(p))
        return (not res) if node.negated else res
    if isinstance(node, IsNull):
        v = evaluate(node.operand, ctx)
        return (v is not None) if node.negated else (v is None)
    if isinstance(node, InList):
        v = evaluate(node.operand, ctx)
        if v is None:
            return None
        saw_null = False
        for item in node.items:
            iv = evaluate(item, ctx)
            c = compare(v, iv)
            if c is None:
                saw_null = True
            elif c == 0:
                return not node.negated
        if saw_null:
            return None
        return node.negated
    if isinstance(node, Between):
        v = evaluate(node.operand, ctx)
        lo = compare(v, evaluate(node.low, ctx))
        hi = compare(v, evaluate(node.high, ctx))
        if lo is None or hi is None:
            return None
        res = lo >= 0 and hi <= 0
        return (not res) if node.negated else res
    raise QueryError("Unsupported expression")


def compute_agg(node, rows):
    func = node.func
    if node.arg is None:
        return len(rows)
    vals = []
    for r in rows:
        v = evaluate(node.arg, Ctx(r))
        if v is not None:
            vals.append(v)
    if node.distinct:
        seen = set()
        uniq = []
        for v in vals:
            k = sort_key_scalar(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        vals = uniq
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError("%s requires numeric values, got %r" % (func, v))
            total = total + n
        if func == "AVG":
            return norm_dec(Decimal(total) / Decimal(len(vals)))
        return norm_dec(total)
    if func in ("MIN", "MAX"):
        best = vals[0]
        for v in vals[1:]:
            c = compare(v, best)
            if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                best = v
        return best
    raise QueryError("Unsupported aggregate %s" % func)


def sort_key_scalar(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if is_num(v):
        return (1, v)
    return (2, v)


class Rev(object):
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __eq__(self, other):
        return self.k == other.k


def do_join(left_rows, left_width, right_rows, right_width, kind, on, scope):
    out = []
    null_left = (None,) * left_width
    null_right = (None,) * right_width
    if kind == "CROSS":
        for l in left_rows:
            for r in right_rows:
                out.append(l + r)
        return out

    # Try hash join on equality of two columns from opposite sides.
    hash_keys = None
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) \
            and isinstance(on.right, Col):
        a, b = on.left.idx, on.right.idx
        if a < left_width <= b:
            hash_keys = (a, b - left_width)
        elif b < left_width <= a:
            hash_keys = (b, a - left_width)

    right_matched = [False] * len(right_rows)
    if hash_keys is not None:
        li, ri = hash_keys
        index = {}
        for j, r in enumerate(right_rows):
            v = r[ri]
            if v is None:
                continue
            index.setdefault(sort_key_scalar(norm_join_key(v)), []).append(j)
        for l in left_rows:
            v = l[li]
            matches = []
            if v is not None:
                matches = index.get(sort_key_scalar(norm_join_key(v)), [])
                # verify with full comparison semantics
                matches = [j for j in matches if compare(v, right_rows[j][ri]) == 0]
            if matches:
                for j in matches:
                    right_matched[j] = True
                    out.append(l + right_rows[j])
            elif kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    else:
        for l in left_rows:
            matched = False
            for j, r in enumerate(right_rows):
                row = l + r
                if truthy(evaluate(on, Ctx(row))) is True:
                    matched = True
                    right_matched[j] = True
                    out.append(row)
            if not matched and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + r)
    return out


def norm_join_key(v):
    if isinstance(v, str):
        n = to_num(v)
        if n is not None:
            return norm_join_key(n)
        return v
    if isinstance(v, Decimal) and v == v.to_integral_value():
        return int(v)
    return v


def check_grouped(node, group_keys, where):
    """Ensure non-aggregated column refs are covered by GROUP BY."""
    if bkey(node) in group_keys:
        return
    if isinstance(node, Agg):
        return
    if isinstance(node, Col):
        raise QueryError("Column '%s' must appear in the GROUP BY clause or be used in an "
                         "aggregate function (%s)" % (".".join(node.parts), where))
    for ch in children(node):
        check_grouped(ch, group_keys, where)


def execute(q, tables):
    scope = Scope()
    base = lookup_table(tables, q.from_table.name)
    base.load()
    scope.add_table(base, q.from_table.alias)
    rows = list(base.rows)
    width = len(base.columns)
    seen_names = set([q.from_table.alias or base.name])
    for j in q.joins:
        t = lookup_table(tables, j.table.name)
        t.load()
        name = j.table.alias or t.name
        if name in seen_names:
            raise QueryError("Duplicate table name or alias: %s" % name)
        seen_names.add(name)
        scope.add_table(t, j.table.alias)
        on = bind(j.on, scope) if j.on is not None else None
        rows = do_join(rows, width, t.rows, len(t.columns), j.kind, on, scope)
        width += len(t.columns)

    # WHERE
    if q.where is not None:
        w = bind(q.where, scope)
        rows = [r for r in rows if truthy(evaluate(w, Ctx(r))) is True]

    # Expand select list
    sel_exprs = []  # (bound expr, header)
    for item in q.select:
        if isinstance(item.expr, Star):
            for idx in scope.star_indices(item.expr.qualifier):
                c = Col([scope.cols[idx][1]])
                c.idx = idx
                sel_exprs.append((c, scope.cols[idx][1]))
            continue
        b = bind(item.expr, scope)
        if item.alias is not None:
            header = item.alias
        elif isinstance(item.expr, Col):
            header = item.expr.parts[-1]
        else:
            header = item.text
        sel_exprs.append((b, header))

    alias_map = {}
    for (b, header) in sel_exprs:
        if header not in alias_map:
            alias_map[header] = b

    # GROUP BY
    group_bound = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(sel_exprs):
                raise QueryError("GROUP BY position %d is out of range" % pos)
            gb = sel_exprs[pos - 1][0]
            if contains_agg(gb):
                raise QueryError("Cannot GROUP BY an aggregate")
            group_bound.append(gb)
        else:
            gb = bind(g, scope, alias_map)
            if contains_agg(gb):
                raise QueryError("Cannot GROUP BY an aggregate")
            group_bound.append(gb)

    having = bind(q.having, scope, alias_map) if q.having is not None else None
    is_agg = bool(group_bound) or having is not None or \
        any(contains_agg(b) for b, _ in sel_exprs)

    # Resolve ORDER BY items
    order_specs = []  # (kind, payload, desc, nulls) kind: 'out' index or 'expr'
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(sel_exprs):
                raise QueryError("ORDER BY position %d is out of range" % e.value)
            order_specs.append(("out", e.value - 1, oi.desc, oi.nulls))
            continue
        if isinstance(e, Col) and len(e.parts) == 1:
            matches = [i for i, (_, h) in enumerate(sel_exprs) if h == e.parts[0]
                       and (q.select and True)]
            # Prefer explicit aliases / output names
            if matches:
                order_specs.append(("out", matches[0], oi.desc, oi.nulls))
                continue
        b = bind(e, scope, alias_map)
        k = bkey(b)
        matched = None
        for i, (sb, _) in enumerate(sel_exprs):
            if bkey(sb) == k:
                matched = i
                break
        if matched is not None:
            order_specs.append(("out", matched, oi.desc, oi.nulls))
        else:
            if q.distinct:
                raise QueryError("For SELECT DISTINCT, ORDER BY expressions must appear in "
                                 "the select list")
            order_specs.append(("expr", b, oi.desc, oi.nulls))

    results = []  # list of (out_values, ctx)
    if is_agg:
        gkeys = set(bkey(g) for g in group_bound)
        for b, h in sel_exprs:
            check_grouped(b, gkeys, "SELECT")
        if having is not None:
            check_grouped(having, gkeys, "HAVING")
        for kind, payload, _, _ in order_specs:
            if kind == "expr":
                check_grouped(payload, gkeys, "ORDER BY")
        groups = {}
        order = []
        if group_bound:
            for r in rows:
                ctx = Ctx(r)
                kv = tuple(evaluate(g, ctx) for g in group_bound)
                hk = tuple(sort_key_scalar(norm_join_key(v)) for v in kv)
                if hk not in groups:
                    groups[hk] = (kv, [])
                    order.append(hk)
                groups[hk][1].append(r)
            # Default: groups ordered by their key values
            order.sort(key=lambda hk: tuple(null_last_key(groups[hk][0][i])
                                            for i in range(len(group_bound))))
            group_list = [groups[hk][1] for hk in order]
        else:
            group_list = [rows]
        ctxs = []
        for grp in group_list:
            ctx = Ctx(grp[0] if grp else None, grp, {})
            if having is not None and truthy(evaluate(having, ctx)) is not True:
                continue
            ctxs.append(ctx)
    else:
        ctxs = [Ctx(r) for r in rows]

    windows = {}
    for b, _ in sel_exprs:
        collect_windows(b, windows)
    for kind, payload, _, _ in order_specs:
        if kind == "expr":
            collect_windows(payload, windows)
    if windows:
        compute_windows(list(windows.values()), ctxs)
    for ctx in ctxs:
        vals = [evaluate(b, ctx) for b, _ in sel_exprs]
        results.append((vals, ctx))

    if q.distinct:
        seen = set()
        uniq = []
        for vals, ctx in results:
            k = tuple(sort_key_scalar(norm_join_key(v)) for v in vals)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((vals, ctx))
        results = uniq

    if order_specs:
        def sort_key(item):
            vals, ctx = item
            parts = []
            for kind, payload, desc, nulls in order_specs:
                v = vals[payload] if kind == "out" else evaluate(payload, ctx)
                # Default: NULLs sort as the largest value (last in ASC, first in DESC)
                if nulls is None:
                    null_first = desc
                else:
                    null_first = nulls == "FIRST"
                if v is None:
                    pk = (0 if null_first else 2, 0)
                    parts.append(pk)
                else:
                    sk = sort_key_scalar(v)
                    parts.append((1, Rev(sk) if desc else sk))
            return tuple(parts)

        # Mixed-type values in a column: map to comparable keys
        results.sort(key=lambda it: WrappedKey(sort_key(it)))

    off = q.offset or 0
    if off:
        results = results[off:]
    if q.limit is not None:
        results = results[:q.limit]

    headers = [h for _, h in sel_exprs]
    return headers, [vals for vals, _ in results]


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def collect_windows(node, out):
    for n in walk(node):
        if isinstance(n, Window):
            out.setdefault(bkey(n), n)


AVG_CONTEXT = None


def avg_value(total, count):
    global AVG_CONTEXT
    if AVG_CONTEXT is None:
        import decimal
        AVG_CONTEXT = decimal.Context(prec=15)
    v = AVG_CONTEXT.plus(Decimal(total) / Decimal(count))
    if v == v.to_integral_value():
        v = v.quantize(Decimal(1))
    return norm_dec(v)


class WinAcc(object):
    """Incremental aggregate accumulator for window frames."""

    __slots__ = ("func", "distinct", "count", "total", "best", "seen")

    def __init__(self, func, distinct):
        self.func = func
        self.distinct = distinct
        self.count = 0
        self.total = 0
        self.best = None
        self.seen = set() if distinct else None

    def add(self, v, star=False):
        if star:
            self.count += 1
            return
        if v is None:
            return
        if self.distinct:
            k = sort_key_scalar(norm_join_key(v))
            if k in self.seen:
                return
            self.seen.add(k)
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            n = to_num(v)
            if n is None:
                raise QueryError("%s requires numeric values, got %r" % (f, v))
            self.total = self.total + n
        elif f == "MIN":
            if self.best is None or compare(v, self.best) < 0:
                self.best = v
        elif f == "MAX":
            if self.best is None or compare(v, self.best) > 0:
                self.best = v

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if f == "SUM":
            return norm_dec(self.total)
        if f == "AVG":
            return avg_value(self.total, self.count)
        return self.best


def win_order_key(vals, order):
    parts = []
    for v, o in zip(vals, order):
        null_first = o.nulls == "FIRST"
        if v is None:
            parts.append((0 if null_first else 2, 0))
        else:
            sk = sort_key_scalar(v)
            parts.append((1, Rev(sk) if o.desc else sk))
    return parts


def compute_windows(windows, ctxs):
    for c in ctxs:
        c.win = {}
    n = len(ctxs)
    current = list(range(n))  # row order carried between windows
    for w in windows:
        wk = bkey(w)
        pkeys = [tuple(sort_key_scalar(norm_join_key(evaluate(p, c))) for p in w.partition)
                 for c in ctxs]
        ovals = [[evaluate(o.expr, c) for o in w.order] for c in ctxs]
        if w.order or w.partition:
            keyed = {}
            for i in range(n):
                keyed[i] = WrappedKey([(1, pk) for pk in pkeys[i]] +
                                      win_order_key(ovals[i], w.order))
            current = sorted(current, key=lambda i: keyed[i])
        # split into partitions (contiguous after sorting)
        parts = []
        seen = {}
        for i in current:
            pk = pkeys[i]
            if pk not in seen:
                seen[pk] = len(parts)
                parts.append([])
            parts[seen[pk]].append(i)
        for part in parts:
            vals = compute_partition(w, part, ctxs, ovals)
            for i, v in zip(part, vals):
                ctxs[i].win[wk] = v


def compute_partition(w, part, ctxs, ovals):
    m = len(part)
    # peer groups by ORDER BY values
    peer_start = [0] * m
    peer_end = [0] * m
    if w.order:
        eqk = [tuple(sort_key_scalar(norm_join_key(v)) for v in ovals[i]) for i in part]
    else:
        eqk = [()] * m
    s = 0
    for j in range(1, m + 1):
        if j == m or eqk[j] != eqk[s]:
            for t in range(s, j):
                peer_start[t] = s
                peer_end[t] = j - 1
            s = j
    f = w.func
    if f == "ROW_NUMBER":
        return list(range(1, m + 1))
    if f == "RANK":
        return [peer_start[j] + 1 for j in range(m)]
    if f == "DENSE_RANK":
        out = []
        d = 0
        for j in range(m):
            if j == 0 or peer_start[j] == j:
                d += 1
            out.append(d)
        return out

    star = w.arg is None
    args = [None if star else evaluate(w.arg, ctxs[i]) for i in part]
    mode, start, end = w.frame if w.frame is not None else ("RANGE", ("UP",), ("CR",))

    bounds = []
    for j in range(m):
        if mode == "ROWS":
            lo = {"UP": lambda: 0, "CR": lambda: j,
                  "P": lambda: j - start[1], "F": lambda: j + start[1]}[start[0]]()
            hi = {"UF": lambda: m - 1, "CR": lambda: j,
                  "P": lambda: j - end[1], "F": lambda: j + end[1]}[end[0]]()
        else:
            lo = range_bound(start, j, m, peer_start, peer_end, part, ovals, w, True)
            hi = range_bound(end, j, m, peer_start, peer_end, part, ovals, w, False)
        bounds.append((max(lo, 0), min(hi, m - 1)))

    out = []
    if all(lo == 0 for lo, _ in bounds):
        # prefix accumulation
        prefix = []
        acc = WinAcc(f, w.distinct)
        for j in range(m):
            acc.add(args[j], star)
            prefix.append(acc.result())
        empty = WinAcc(f, w.distinct).result()
        for lo, hi in bounds:
            out.append(prefix[hi] if hi >= lo else empty)
        return out
    for lo, hi in bounds:
        acc = WinAcc(f, w.distinct)
        for j in range(lo, hi + 1):
            acc.add(args[j], star)
        out.append(acc.result())
    return out


def range_bound(b, j, m, peer_start, peer_end, part, ovals, w, is_start):
    kind = b[0]
    if kind == "UP":
        return 0
    if kind == "UF":
        return m - 1
    if kind == "CR":
        return peer_start[j] if is_start else peer_end[j]
    # numeric offset on the single ORDER BY key
    cur = ovals[part[j]][0]
    if cur is None:
        return peer_start[j] if is_start else peer_end[j]
    cn = to_num(cur)
    if cn is None:
        raise WindowError("FRAME_ERROR", "RANGE with an offset requires a numeric ORDER BY key")
    off = b[1]
    desc = w.order[0].desc
    # target value in "sort direction" terms
    sign = -1 if kind == "P" else 1
    if desc:
        sign = -sign
    target = cn + sign * off

    def before(v):
        # True if v comes strictly before the target in sort order
        if v is None:
            return False if w.order[0].nulls != "FIRST" else True
        nv = to_num(v)
        if nv is None:
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires a numeric ORDER BY key")
        return nv > target if desc else nv < target

    def after(v):
        if v is None:
            return True if w.order[0].nulls != "FIRST" else False
        nv = to_num(v)
        if nv is None:
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires a numeric ORDER BY key")
        return nv < target if desc else nv > target

    if is_start:
        k = 0
        while k < m and before(ovals[part[k]][0]):
            k += 1
        return k
    k = m - 1
    while k >= 0 and after(ovals[part[k]][0]):
        k -= 1
    return k


def null_last_key(v):
    if v is None:
        return (1, (0, 0))
    return (0, sort_key_scalar(v))


class WrappedKey(object):
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        for (a0, a1), (b0, b1) in zip(self.k, other.k):
            if a0 != b0:
                return a0 < b0
            if a0 != 1:
                continue
            if a1 < b1:
                return True
            if b1 < a1:
                return False
        return False


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(headers, rows):
    def cell(v):
        s = fmt_value(v)
        if s is None:
            s = "NULL"
        return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ") \
            .replace("\n", " ").replace("\r", " ")

    hdr = [cell(h) for h in headers]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in hdr]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = []
    lines.append("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |")
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql_arg(arg):
    candidate = arg.strip()
    if candidate and "\n" not in candidate and len(candidate) < 4096:
        try:
            if os.path.isfile(candidate):
                with open(candidate, "r", encoding="utf-8-sig") as f:
                    return f.read()
        except (OSError, ValueError):
            pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table>=<glob>; may be repeated")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write result CSV")
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        if args.data is None and not args.sharded:
            raise QueryError("Either --data or --sharded must be provided")
        tables = discover_tables(args.data) if args.data is not None else {}
        for spec in args.sharded:
            name, table = parse_sharded_arg(spec)
            tables[name] = table
        headers, rows = execute(q, tables)
        if args.out:
            try:
                write_csv(args.out, headers, rows)
            except OSError as e:
                raise QueryError("Cannot write output file: %s" % e)
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except WindowError as e:
        sys.stderr.write("Error: %s (%s): %s\n" % (e.group, e.kind, e))
        return e.exit_code
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: query is too deeply nested\n")
        return 1
    return 0


if __name__ == "__main__":
    rc = main()
    if "pyarrow" in sys.modules:
        # pyarrow's background threads can occasionally stall interpreter
        # shutdown; all output is done, so exit immediately.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)
    sys.exit(rc)
