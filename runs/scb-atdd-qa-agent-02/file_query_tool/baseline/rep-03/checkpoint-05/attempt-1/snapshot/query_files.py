#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet, optionally gz/bz2 compressed)."""
import argparse
import bz2
import csv
import glob
import gzip
import io
import json
import math
import os
import re
import sys
import zlib
from decimal import Decimal, InvalidOperation, localcontext


class QueryError(Exception):
    pass


class WindowError(QueryError):
    """Errors in window functions (exit code 3)."""

    def __init__(self, kind, msg):
        QueryError.__init__(self, "WINDOW_ERROR: %s: %s" % (kind, msg))
        self.kind = kind


class CTEError(QueryError):
    """Errors in common table expressions (exit code 4)."""

    def __init__(self, kind, msg):
        QueryError.__init__(self, "CTE_ERROR: %s: %s" % (kind, msg))
        self.kind = kind


class SubqueryError(QueryError):
    """Errors in subqueries (exit code 5)."""

    def __init__(self, kind, msg):
        QueryError.__init__(self, "SUBQUERY_ERROR: %s: %s" % (kind, msg))
        self.kind = kind


# Rows of enclosing queries while a (possibly correlated) subquery runs.
OUTER_ROWS = []
# Incremented whenever data visible to subqueries changes (recursive CTE steps).
EPOCH = [0]
MAX_RECURSION = 1000
MAX_RECURSIVE_ROWS = 1000000

# Words that end a select item / table reference and so cannot be bare aliases.
NON_ALIAS_WORDS = {"UNION", "INTERSECT", "EXCEPT", "WITH", "WINDOW", "LATERAL", "RECURSIVE"}


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "CROSS", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER",
    "ASC", "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "BETWEEN", "TRUE", "FALSE", "ALL",
}

# Words that only have meaning inside ORDER BY ... NULLS FIRST/LAST; they are
# tokenized as identifiers so they remain usable as column/table names.
SOFT_KEYWORDS = {"NULLS", "FIRST", "LAST"}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # 'kw', 'ident', 'qident', 'str', 'num', 'op', 'eof'
        self.value = value
        self.pos = pos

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
            j = sql.find(close, i + 1)
            if j < 0:
                raise QueryError("Unterminated quoted identifier")
            toks.append(Tok("qident", sql[i + 1:j], i))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = re.compile(r"\d*\.?\d*(?:[eE][+-]?\d+)?").match(sql, i)
            text = m.group(0)
            toks.append(Tok("num", text, i))
            i = m.end()
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            word = m.group(0)
            if word.upper() in KEYWORDS:
                toks.append(Tok("kw", word.upper(), i))
            else:
                toks.append(Tok("ident", word, i))
            i = m.end()
            continue
        two = sql[i:i + 2]
        if two in ("!=", "<>", "<=", ">=", "=="):
            toks.append(Tok("op", "!=" if two == "<>" else ("=" if two == "==" else two), i))
            i += 2
            continue
        if c in "=<>(),.*+-/%;":
            toks.append(Tok("op", c, i))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok("eof", None, n))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Node:
    pass


class Lit(Node):
    def __init__(self, value):
        self.value = value

    def key(self):
        return ("lit", type(self.value).__name__, self.value)


class Col(Node):
    def __init__(self, qual, name, text):
        self.qual = qual  # None or string
        self.name = name
        self.text = text
        self.index = None  # resolved
        self.depth = 0  # 0 = current query, n = n-th enclosing query

    def key(self):
        return ("col", self.depth, self.index)


class Agg(Node):
    def __init__(self, func, arg, distinct, text, filter=None):
        self.func = func  # upper case
        self.arg = arg  # Node or None for '*'
        self.distinct = distinct
        self.text = text
        self.filter = filter

    def key(self):
        return ("agg", self.func, self.distinct,
                None if self.arg is None else self.arg.key(),
                None if self.filter is None else self.filter.key())


class Window(Node):
    def __init__(self, func, arg, distinct, partition, order, frame, text, filter=None):
        self.filter = filter
        self.func = func
        self.arg = arg
        self.distinct = distinct
        self.partition = partition  # list of Node
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, (kind, n), (kind, n))
        self.text = text

    def key(self):
        return ("win", id(self))


class BinOp(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def key(self):
        return ("bin", self.op, self.left.key(), self.right.key())


class Unary(Node):
    def __init__(self, op, operand):
        self.op = op  # 'NOT' or '-'
        self.operand = operand

    def key(self):
        return ("un", self.op, self.operand.key())


class Like(Node):
    def __init__(self, operand, pattern, negated):
        self.operand = operand
        self.pattern = pattern
        self.negated = negated
        self._cache = {}

    def key(self):
        return ("like", self.negated, self.operand.key(), self.pattern.key())


class IsNull(Node):
    def __init__(self, operand, negated):
        self.operand = operand
        self.negated = negated

    def key(self):
        return ("isnull", self.negated, self.operand.key())


class InList(Node):
    def __init__(self, operand, items, negated):
        self.operand = operand
        self.items = items
        self.negated = negated

    def key(self):
        return ("in", self.negated, self.operand.key(),
                tuple(i.key() for i in self.items))


class Between(Node):
    def __init__(self, operand, low, high, negated):
        self.operand = operand
        self.low = low
        self.high = high
        self.negated = negated

    def key(self):
        return ("between", self.negated, self.operand.key(),
                self.low.key(), self.high.key())


class SubqueryNode(Node):
    """Base for expressions containing a nested query."""

    def init_sub(self, query):
        self.query = query
        self.outer = None  # Scope of the enclosing query (set on resolution)
        self.refs = set()  # outer references (depth, index) seen so far
        self.memo = {}
        self.memo_state = None

    def key(self):
        return ("sub", id(self))


class ScalarSub(SubqueryNode):
    def __init__(self, query):
        self.init_sub(query)


class ExistsSub(SubqueryNode):
    def __init__(self, query):
        self.init_sub(query)


class InSub(SubqueryNode):
    def __init__(self, operand, query, negated):
        self.init_sub(query)
        self.operand = operand
        self.negated = negated


class QuantSub(SubqueryNode):
    def __init__(self, op, operand, quant, query):
        self.init_sub(query)
        self.op = op
        self.operand = operand
        self.quant = quant  # 'ANY' or 'ALL'


def children(node):
    if isinstance(node, Window):
        out = [node.arg] if node.arg is not None else []
        if node.filter is not None:
            out.append(node.filter)
        return out + list(node.partition) + [o.expr for o in node.order]
    if isinstance(node, Agg):
        out = [node.arg] if node.arg is not None else []
        if node.filter is not None:
            out.append(node.filter)
        return out
    if isinstance(node, (InSub, QuantSub)):
        return [node.operand]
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
        for sub in walk(ch):
            yield sub


def contains_agg(node):
    return any(isinstance(n, Agg) for n in walk(node))


def contains_window(node):
    return any(isinstance(n, Window) for n in walk(node))


def forbid_window(node, where):
    if node is not None and contains_window(node):
        raise WindowError("INVALID_WINDOW_SPEC",
                          "Window functions are not allowed in %s" % where)


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class SelectItem:
    def __init__(self, expr=None, alias=None, star=False, star_qual=None, text=""):
        self.expr = expr
        self.alias = alias
        self.star = star
        self.star_qual = star_qual
        self.text = text


class TableRef:
    def __init__(self, name, alias, subquery=None, col_aliases=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # derived table query expression
        self.col_aliases = col_aliases


class Compound:
    """Set operation chain: parts[0] op parts[1] op ... with final ORDER/LIMIT."""

    def __init__(self, parts, ops):
        self.parts = parts
        self.ops = ops  # list of (op, all)
        self.order_by = []
        self.limit = None
        self.offset = None


class CTEDef:
    def __init__(self, name, columns, body):
        self.name = name
        self.columns = columns
        self.body = body


class With:
    def __init__(self, ctes, recursive, body):
        self.ctes = ctes
        self.recursive = recursive
        self.body = body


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


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    # helpers
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "eof":
            self.i += 1
        return t

    def is_kw(self, *words, k=0):
        t = self.peek(k)
        if t.kind == "ident" and t.value.upper() in SOFT_KEYWORDS:
            return t.value.upper() in words
        return t.kind == "kw" and t.value in words

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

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
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError("%s at position %d (found %s)" % (msg, t.pos, got))

    def ident(self):
        t = self.peek()
        if t.kind in ("ident", "qident"):
            self.advance()
            return t.value
        self.error("Expected identifier")

    def text_between(self, start_tok_index, end_tok_index):
        start = self.toks[start_tok_index].pos
        end_tok = self.toks[end_tok_index - 1]
        # compute end of the last token
        end = self.toks[end_tok_index].pos if end_tok_index < len(self.toks) else len(self.sql)
        return self.sql[start:end].strip()

    # grammar
    def parse(self):
        self.sub_depth = 0
        self.sub_aliases = set()
        qe = self.query_expr()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return qe

    def starts_query(self, k=0):
        return self.is_kw("SELECT", k=k) or self.is_word("WITH", k=k)

    def query_expr(self):
        if self.is_word("WITH"):
            return self.with_clause()
        return self.compound()

    def with_clause(self):
        self.advance()
        recursive = False
        if self.is_word("RECURSIVE"):
            self.advance()
            recursive = True
        ctes = []
        while True:
            try:
                t = self.peek()
                if t.kind not in ("ident", "qident") or \
                        (t.kind == "ident" and t.value.upper() in NON_ALIAS_WORDS):
                    self.error("Expected CTE name")
                name = self.ident()
                columns = None
                if self.accept_op("("):
                    columns = [self.ident()]
                    while self.accept_op(","):
                        columns.append(self.ident())
                    self.expect_op(")")
                self.expect_kw("AS")
                self.expect_op("(")
                if not self.starts_query():
                    self.error("Expected SELECT in CTE definition")
                body = self.query_expr()
                self.expect_op(")")
            except (WindowError, CTEError, SubqueryError):
                raise
            except QueryError as e:
                raise CTEError("INVALID_CTE_SYNTAX", str(e))
            if columns is not None and len(set(c.lower() for c in columns)) != len(columns):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Duplicate column name in CTE %r column list" % name)
            ctes.append(CTEDef(name, columns, body))
            if not self.accept_op(","):
                break
        if not (self.starts_query() or self.is_op("(")):
            try:
                self.error("Expected main query after WITH clause")
            except QueryError as e:
                raise CTEError("INVALID_CTE_SYNTAX", str(e))
        seen = set()
        for c in ctes:
            if c.name.lower() in seen:
                raise CTEError("INVALID_CTE_SYNTAX", "Duplicate CTE name %r" % c.name)
            seen.add(c.name.lower())
        return With(ctes, recursive, self.compound())

    def query_term(self):
        if self.is_op("(") and (self.starts_query(k=1) or self.is_op("(", k=1)):
            self.advance()
            qe = self.query_expr()
            self.expect_op(")")
            return qe
        return self.select_core()

    def compound(self):
        parts = [self.query_term()]
        ops = []
        while self.is_word("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value.upper()
            all_ = False
            if self.accept_kw("ALL"):
                all_ = True
            else:
                self.accept_kw("DISTINCT")
            ops.append((op, all_))
            parts.append(self.query_term())
        order_by = []
        limit = offset = None
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order_by.append(self.order_item())
            while self.accept_op(","):
                order_by.append(self.order_item())
        for _ in range(2):
            if limit is None and self.accept_kw("LIMIT"):
                limit = self.nonneg_int("LIMIT")
            elif offset is None and self.accept_kw("OFFSET"):
                offset = self.nonneg_int("OFFSET")
        if len(parts) == 1:
            first = parts[0]
            if not order_by and limit is None and offset is None:
                return first
            if isinstance(first, Query) and not first.order_by and \
                    first.limit is None and first.offset is None:
                first.order_by, first.limit, first.offset = order_by, limit, offset
                return first
        c = Compound(parts, ops)
        c.order_by, c.limit, c.offset = order_by, limit, offset
        return c

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items = self.select_list()
        if not self.accept_kw("FROM"):
            self.core_tail(q)
            return q
        q.table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER") and self.is_kw("JOIN", k=1):
                self.advance()
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
                if not self.is_kw("JOIN"):
                    self.error("Expected JOIN")
            elif self.is_kw("CROSS"):
                self.advance()
                kind = "CROSS"
                if not self.is_kw("JOIN"):
                    self.error("Expected JOIN")
            elif self.accept_op(","):
                q.joins.append(Join("CROSS", self.table_ref(), None))
                continue
            else:
                break
            self.expect_kw("JOIN")
            table = self.table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.expr()
                forbid_window(on, "JOIN ON")
                if contains_agg(on):
                    raise QueryError("Aggregate functions are not allowed in JOIN ON")
            q.joins.append(Join(kind, table, on))
        self.core_tail(q)
        return q

    def core_tail(self, q):
        if self.accept_kw("WHERE"):
            q.where = self.expr()
            forbid_window(q.where, "WHERE")
            if contains_agg(q.where):
                raise QueryError("Aggregate functions are not allowed in WHERE")
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
            for g in q.group_by:
                forbid_window(g, "GROUP BY")
                if contains_agg(g):
                    raise QueryError("Aggregate functions are not allowed in GROUP BY")
        if self.accept_kw("HAVING"):
            q.having = self.expr()

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind == "num" and re.fullmatch(r"\d+", t.value):
            self.advance()
            return int(t.value)
        self.error("%s requires a non-negative integer" % what)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.accept_op("*"):
            return SelectItem(star=True)
        # qualified star: a.b.*
        j = 0
        parts = []
        while self.peek(j).kind in ("ident", "qident") and self.is_op(".", k=j + 1):
            parts.append(self.peek(j).value)
            j += 2
        if parts and self.is_op("*", k=j):
            self.i += j + 1
            return SelectItem(star=True, star_qual=".".join(parts))
        start = self.i
        e = self.expr()
        text = self.text_between(start, self.i)
        alias = self.opt_alias()
        return SelectItem(expr=e, alias=alias, text=text)

    def opt_alias(self):
        if self.accept_kw("AS"):
            return self.ident()
        t = self.peek()
        if t.kind == "qident" or (t.kind == "ident" and t.value.upper() not in NON_ALIAS_WORDS):
            return self.ident()
        return None

    def table_ref(self):
        if self.is_op("("):
            if not (self.starts_query(k=1) or self.is_op("(", k=1)):
                self.error("Expected subquery")
            self.advance()
            self.sub_depth += 1
            try:
                qe = self.query_expr()
            finally:
                self.sub_depth -= 1
            self.expect_op(")")
            alias = self.opt_alias()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in FROM must have an alias")
            cols = None
            if self.accept_op("("):
                cols = [self.ident()]
                while self.accept_op(","):
                    cols.append(self.ident())
                self.expect_op(")")
            if self.sub_depth:
                self.sub_aliases.add(alias.lower())
            return TableRef(None, alias, subquery=qe, col_aliases=cols)
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        name = ".".join(parts)
        alias = self.opt_alias()
        if self.sub_depth:
            self.sub_aliases.add((alias or name).lower())
        return TableRef(name, alias)

    def subquery(self):
        """Parse '(' query_expr ')' at the current position."""
        self.expect_op("(")
        self.sub_depth += 1
        try:
            qe = self.query_expr()
        finally:
            self.sub_depth -= 1
        self.expect_op(")")
        return qe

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

    # expressions
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        left = self.and_expr()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Unary("NOT", self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        while True:
            t = self.peek()
            if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
                self.advance()
                if (self.is_kw("ALL") or self.is_word("ANY", "SOME")) and self.is_op("(", k=1) \
                        and self.starts_query(k=2):
                    quant = self.advance().value.upper()
                    quant = "ANY" if quant == "SOME" else quant
                    left = QuantSub(t.value, left, quant, self.subquery())
                    continue
                left = BinOp(t.value, left, self.additive())
                continue
            negated = False
            if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
                self.advance()
                negated = True
            if self.accept_kw("LIKE"):
                left = Like(left, self.additive(), negated)
                continue
            if self.accept_kw("IN"):
                if self.is_op("(") and self.starts_query(k=1):
                    left = InSub(left, self.subquery(), negated)
                    continue
                self.expect_op("(")
                items = [self.expr()]
                while self.accept_op(","):
                    items.append(self.expr())
                self.expect_op(")")
                left = InList(left, items, negated)
                continue
            if self.accept_kw("BETWEEN"):
                low = self.additive()
                self.expect_kw("AND")
                high = self.additive()
                left = Between(left, low, high, negated)
                continue
            if negated:
                self.error("Expected LIKE, IN or BETWEEN")
            if self.accept_kw("IS"):
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        if self.accept_op("-"):
            operand = self.unary()
            if isinstance(operand, Lit) and isinstance(operand.value, (int, Decimal)) \
                    and not isinstance(operand.value, bool):
                return Lit(-operand.value)
            return Unary("-", operand)
        if self.accept_op("+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.peek()
        if t.kind == "num":
            self.advance()
            if re.fullmatch(r"\d+", t.value):
                return Lit(int(t.value))
            try:
                return Lit(Decimal(t.value))
            except InvalidOperation:
                raise QueryError("Invalid number %r" % t.value)
        if t.kind == "str":
            self.advance()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Lit(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(t.value == "TRUE")
        if self.is_op("(") and self.starts_query(k=1):
            return ScalarSub(self.subquery())
        if self.accept_op("("):
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "ident" and t.value.upper() == "EXISTS" and self.is_op("(", k=1):
            self.advance()
            if not self.starts_query(k=1):
                self.error("EXISTS requires a subquery")
            return ExistsSub(self.subquery())
        if t.kind in ("ident", "qident"):
            if t.kind == "ident" and self.is_op("(", k=1):
                return self.func_call()
            start = self.i
            parts = [self.ident()]
            while self.is_op(".") and self.peek(1).kind in ("ident", "qident"):
                self.advance()
                parts.append(self.ident())
            text = self.text_between(start, self.i)
            qual = ".".join(parts[:-1]) if len(parts) > 1 else None
            return Col(qual, parts[-1], parts[-1] if qual is None else text)
        self.error("Expected expression")

    def is_word(self, *words, k=0):
        t = self.peek(k)
        if t.kind == "kw":
            return t.value in words
        return t.kind == "ident" and t.value.upper() in words

    def func_call(self):
        start = self.i
        name_tok = self.advance()
        fname = name_tok.value.upper()
        if fname not in AGGREGATES and fname not in RANKING:
            raise QueryError("Unsupported function %r" % name_tok.value)
        self.expect_op("(")
        distinct = False
        arg = None
        if fname in RANKING:
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "%s() does not take arguments" % fname)
        elif self.accept_op("*"):
            if fname != "COUNT":
                raise QueryError("%s(*) is not supported" % fname)
        else:
            if self.accept_kw("DISTINCT"):
                distinct = True
            else:
                self.accept_kw("ALL")
            arg = self.expr()
        self.expect_op(")")
        if arg is not None and contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions cannot be nested inside %s()" % fname)
        filt = None
        if self.is_word("FILTER") and self.is_op("(", k=1):
            if fname in RANKING:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "FILTER is not allowed for %s()" % fname)
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.expr()
            self.expect_op(")")
            if contains_agg(filt) or contains_window(filt):
                raise QueryError("Aggregate or window functions are not allowed in FILTER")
        if self.is_word("OVER"):
            self.advance()
            partition, order, frame = self.window_spec()
            text = self.text_between(start, self.i)
            return Window(fname, arg, distinct, partition, order, frame, text, filt)
        if fname in RANKING:
            raise WindowError("INVALID_WINDOW_SPEC",
                              "%s() requires an OVER clause" % fname)
        if arg is not None and contains_agg(arg):
            raise QueryError("Nested aggregate functions are not allowed")
        text = self.text_between(start, self.i)
        return Agg(fname, arg, distinct, text, filt)

    def wspec_error(self, msg, kind="INVALID_WINDOW_SPEC"):
        t = self.peek()
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise WindowError(kind, "%s at position %d (found %s)" % (msg, t.pos, got))

    def window_spec(self):
        if not self.accept_op("("):
            self.wspec_error("Expected '(' after OVER")
        partition, order, frame = [], [], None
        try:
            if self.is_word("PARTITION"):
                self.advance()
                if not self.accept_kw("BY"):
                    self.wspec_error("Expected BY after PARTITION")
                partition.append(self.expr())
                while self.accept_op(","):
                    partition.append(self.expr())
            if self.is_kw("ORDER"):
                self.advance()
                if not self.accept_kw("BY"):
                    self.wspec_error("Expected BY after ORDER")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in partition + [o.expr for o in order]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested in a window specification")
        if self.is_word("ROWS", "RANGE", "GROUPS"):
            frame = self.frame_clause()
        if not self.accept_op(")"):
            self.wspec_error("Expected ')' to close window specification")
        if frame is not None and frame[0] == "RANGE":
            uses_offset = frame[1][0] in ("P", "F") or frame[2][0] in ("P", "F")
            if uses_offset and len(order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with offset requires exactly one ORDER BY column")
        return partition, order, frame

    def frame_clause(self):
        mode = self.advance().value.upper()
        if mode == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                self.wspec_error("Expected AND in frame clause", "FRAME_ERROR")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CR", 0)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        rank = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        return (mode, start, end)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return ("UP", 0)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("UF", 0)
            self.wspec_error("Expected PRECEDING or FOLLOWING", "FRAME_ERROR")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                self.wspec_error("Expected ROW after CURRENT", "FRAME_ERROR")
            self.advance()
            return ("CR", 0)
        t = self.peek()
        if t.kind == "num":
            self.advance()
            try:
                n = int(t.value) if re.fullmatch(r"\d+", t.value) else Decimal(t.value)
            except InvalidOperation:
                raise WindowError("FRAME_ERROR", "Invalid frame offset %r" % t.value)
            if self.is_word("PRECEDING"):
                self.advance()
                return ("P", n)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("F", n)
            self.wspec_error("Expected PRECEDING or FOLLOWING", "FRAME_ERROR")
        if t.kind == "op" and t.value == "-":
            raise WindowError("FRAME_ERROR", "Frame offset must be non-negative")
        self.wspec_error("Invalid frame bound", "FRAME_ERROR")


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

INT_RE = re.compile(r"[+-]?\d+")
NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


FORMATS = (".csv", ".tsv", ".json", ".jsonl", ".parquet")
COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fname):
    """Return (stem, format, compression) for a supported data file, else None."""
    low = fname.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[:-len(c)]
            fname = fname[:-len(c)]
            break
    for fmt in FORMATS:
        if low.endswith(fmt) and len(low) > len(fmt):
            return fname[:-len(fmt)], fmt, comp
    return None


def table_name_for(rel_path, stem):
    parts = rel_path.replace(os.sep, "/").split("/")
    comps = [p.replace(".", "_") for p in parts[:-1]] + [stem.replace(".", "_")]
    return ".".join(comps)


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            stem, fmt, comp = info
            full = os.path.join(root, f)
            rel = os.path.relpath(full, data_dir)
            tables.setdefault(table_name_for(rel, stem), []).append((full, fmt, comp))
    return tables


class ShardSources(list):
    """Source list for a table defined with --sharded."""


def parse_sharded(specs):
    out = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError("Invalid --sharded value %r (expected <table>=<glob>)" % spec)
        if name.lower() in (n.lower() for n in out):
            raise QueryError("Duplicate --sharded table %r" % name)
        paths = sorted(f for f in glob.glob(pattern, recursive=True) if os.path.isfile(f))
        sources = ShardSources()
        for path in paths:
            info = split_data_name(os.path.basename(path))
            if info is None:
                raise QueryError("Unsupported file format for shard: %s" % path)
            sources.append((path, info[1], info[2]))
        out[name] = sources
    return out


def shard_is_empty(path, comp):
    try:
        with open_raw(path, comp) as fh:
            return fh.read(4096).strip() == b""
    except (EOFError, OSError, zlib.error):
        return False


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def open_raw(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def open_text(path, comp):
    return io.TextIOWrapper(open_raw(path, comp), encoding="utf-8-sig", newline="")


def raw_str(v):
    """Convert a typed value from a structured file into the raw string form."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None if math.isnan(v) else str(v)
        return repr(v)
    if isinstance(v, (int, str)):
        return v if isinstance(v, str) else str(v)
    if isinstance(v, Decimal):
        return format(v, "f")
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


def read_delimited(path, comp, delim):
    with open_text(path, comp) as fh:
        reader = csv.reader(fh, delimiter=delim)
        try:
            header = next(reader)
        except StopIteration:
            raise QueryError("Invalid file (missing header): %s" % path)
        header = [h.strip() for h in header]
        if not header or all(h == "" for h in header):
            raise QueryError("Invalid file (missing header): %s" % path)
        width = len(header)
        rows = []
        for r in reader:
            if not r or (len(r) == 1 and r[0] == ""):
                continue
            if len(r) < width:
                r = r + [""] * (width - len(r))
            elif len(r) > width:
                r = r[:width]
            rows.append([None if v.strip() == "" or v == "NULL" else v for v in r])
    return header, rows


def records_to_rows(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON data (expected objects): %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[raw_str(rec.get(k)) for k in header] for rec in records]
    return header, rows


def read_json(path, comp):
    with open_text(path, comp) as fh:
        text = fh.read()
    try:
        data = json.loads(text)
    except ValueError:
        # maybe it is JSON lines
        return read_jsonl_text(text, path)
    if isinstance(data, list):
        return records_to_rows(data, path)
    if isinstance(data, dict):
        if data and all(isinstance(v, list) for v in data.values()):
            header = [str(k) for k in data]
            n = max(len(v) for v in data.values())
            cols = [v + [None] * (n - len(v)) for v in data.values()]
            rows = [[raw_str(c[i]) for c in cols] for i in range(n)]
            return header, rows
        if data and all(isinstance(v, dict) for v in data.values()):
            # pandas 'columns' orientation: {col: {index: value}}
            header = [str(k) for k in data]
            index = []
            seen = set()
            for v in data.values():
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            rows = [[raw_str(data[c].get(i)) for c in data] for i in index]
            return header, rows
        if data and "columns" in data and "data" in data:
            header = [str(c) for c in data["columns"]]
            rows = [[raw_str(v) for v in r] for r in data["data"]]
            return header, rows
        return records_to_rows([data], path)
    raise QueryError("Unsupported JSON structure: %s" % path)


def read_jsonl_text(text, path):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            raise QueryError("Invalid JSON on line %d: %s" % (ln, path))
    return records_to_rows(records, path)


def read_jsonl(path, comp):
    with open_text(path, comp) as fh:
        return read_jsonl_text(fh.read(), path)


PARQUET_FALLBACK = r"""
import io, json, sys
import pyarrow as pa
import pyarrow.parquet as pq
try:
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
except Exception:
    pass
data = sys.stdin.buffer.read()
tbl = pq.read_table(io.BytesIO(data), use_threads=False)
cols = [tbl.column(i).to_pylist() for i in range(tbl.num_columns)]
sys.path.insert(0, sys.argv[1])
from query_files import raw_str
rows = [[raw_str(c[i]) for c in cols] for i in range(tbl.num_rows)]
out = json.dumps({"header": list(tbl.column_names), "rows": rows})
sys.stdout.write(out)
sys.stdout.flush()
import os
os._exit(0)
"""


def read_parquet_pyarrow(path, data):
    """Fallback: decode with pyarrow in an isolated child process, so that a
    native crash in pyarrow cannot take the main process down."""
    import subprocess
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        proc = subprocess.run(
            [sys.executable, "-c", PARQUET_FALLBACK, here],
            input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=dict(os.environ, OMP_NUM_THREADS="1",
                     ARROW_DEFAULT_MEMORY_POOL="system"))
    except OSError as e:
        raise QueryError("Cannot read Parquet file %s: %s" % (path, e))
    try:
        res = json.loads(proc.stdout.decode("utf-8"))
        return res["header"], res["rows"]
    except (ValueError, KeyError, UnicodeDecodeError):
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise QueryError("Invalid Parquet file %s%s"
                         % (path, (": " + err[-1]) if err else ""))


def read_parquet(path, comp):
    from parquet_reader import read_parquet_bytes
    with open_raw(path, comp) as fh:
        data = fh.read()
    try:
        header, cols = read_parquet_bytes(data)
    except Exception:
        # unsupported feature or decode problem: try pyarrow (isolated)
        header, rows = read_parquet_pyarrow(path, data)
    else:
        rows = [[raw_str(c[i]) for c in cols] for i in range(len(cols[0]) if cols else 0)]
    # drop pandas index columns (written by DataFrame.to_parquet)
    keep = [i for i, h in enumerate(header)
            if not re.fullmatch(r"__index_level_\d+__", str(h))]
    if len(keep) != len(header):
        header = [header[i] for i in keep]
        rows = [[r[i] for i in keep] for r in rows]
    return header, rows


def read_file(path, fmt, comp):
    if fmt == ".csv":
        return read_delimited(path, comp, ",")
    if fmt == ".tsv":
        return read_delimited(path, comp, "\t")
    if fmt == ".json":
        return read_json(path, comp)
    if fmt == ".jsonl":
        return read_jsonl(path, comp)
    if fmt == ".parquet":
        return read_parquet(path, comp)
    raise QueryError("Unsupported file format %s" % fmt)


def load_table(name, sources):
    header = None
    raw_rows = []
    first_path = None
    sharded = isinstance(sources, ShardSources)
    for path, fmt, comp in sources:
        if sharded and shard_is_empty(path, comp):
            continue
        try:
            h, rows = read_file(path, fmt, comp)
        except (EOFError, OSError, zlib.error, ValueError) as e:
            if isinstance(e, QueryError):
                raise
            raise QueryError("Cannot read %s: %s" % (path, e))
        if sharded and not h and not rows:
            continue
        if header is None:
            header, first_path = h, path
            raw_rows.extend(rows)
            continue
        if h != header:
            if sorted(h) == sorted(header) and len(set(h)) == len(h):
                pos = [h.index(c) for c in header]
                rows = [[r[p] for p in pos] for r in rows]
            else:
                raise QueryError(
                    "Files for table %r have different columns: %s %s vs %s %s"
                    % (name, os.path.basename(first_path), header,
                       os.path.basename(path), h))
        raw_rows.extend(rows)
    if header is None:
        return Table(name, [], [])
    width = len(header)
    # infer column types
    converters = []
    for ci in range(width):
        vals = [r[ci].strip() for r in raw_rows if r[ci] is not None and r[ci].strip() != ""]
        if vals and all(INT_RE.fullmatch(v) for v in vals):
            converters.append("int")
        elif vals and all(NUM_RE.fullmatch(v) for v in vals):
            converters.append("dec")
        else:
            converters.append("str")
    rows = []
    for r in raw_rows:
        out = []
        for ci in range(width):
            v = r[ci]
            if v is None or v.strip() == "":
                out.append(None)
                continue
            conv = converters[ci]
            if conv == "int":
                out.append(int(v.strip()))
            elif conv == "dec":
                out.append(Decimal(v.strip()))
            else:
                out.append(v)
        rows.append(out)
    return Table(name, header, rows)


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(s):
    s = s.strip()
    if INT_RE.fullmatch(s):
        return int(s)
    if NUM_RE.fullmatch(s):
        return Decimal(s)
    return None


def coerce_pair(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a, b
        if is_num(a) or is_num(b):
            return int(a) if isinstance(a, bool) else a, int(b) if isinstance(b, bool) else b
        return fmt_value(a), fmt_value(b)
    if is_num(a) and is_num(b):
        return a, b
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    if is_num(a) and isinstance(b, str):
        nb = to_num(b)
        if nb is not None:
            return a, nb
        return fmt_value(a), b
    if isinstance(a, str) and is_num(b):
        na = to_num(a)
        if na is not None:
            return na, b
        return a, fmt_value(b)
    return fmt_value(a), fmt_value(b)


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


def arith(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str):
        a = to_num(a)
    if isinstance(b, str):
        b = to_num(b)
    if a is None or b is None or not is_num(a) and not isinstance(a, bool) \
            or not is_num(b) and not isinstance(b, bool):
        return None
    a = int(a) if isinstance(a, bool) else a
    b = int(b) if isinstance(b, bool) else b
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        a, b = Decimal(a), Decimal(b)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int):
            if a % b == 0:
                return a // b
            return Decimal(a) / Decimal(b)
        return a / b
    if op == "%":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int):
            return int(a - b * int(a / b))
        return a % b
    raise QueryError("Unknown operator %s" % op)


def sort_key(v):
    if v is None:
        return (1, 0, 0)
    if isinstance(v, bool):
        return (0, 0, int(v))
    if is_num(v):
        return (0, 0, v)
    return (0, 1, str(v))


class Context:
    """Evaluation context: a row, and optionally the group of rows it belongs to."""
    __slots__ = ("row", "group", "agg_cache", "win")

    def __init__(self, row, group=None):
        self.row = row
        self.group = group
        self.agg_cache = {}
        self.win = None


def evaluate(node, ctx):
    if isinstance(node, Col):
        if node.depth:
            return OUTER_ROWS[-node.depth][node.index]
        return ctx.row[node.index]
    if isinstance(node, Lit):
        return node.value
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
        if op in ("+", "-", "*", "/", "%"):
            return arith(op, l, r)
        return compare(op, l, r)
    if isinstance(node, Unary):
        v = evaluate(node.operand, ctx)
        if node.op == "NOT":
            t = truthy(v)
            return None if t is None else (not t)
        if v is None:
            return None
        return arith("-", 0, v)
    if isinstance(node, Like):
        v = evaluate(node.operand, ctx)
        p = evaluate(node.pattern, ctx)
        if v is None or p is None:
            return None
        p = fmt_value(p)
        rx = node._cache.get(p)
        if rx is None:
            rx = like_regex(p)
            node._cache[p] = rx
        res = rx.fullmatch(fmt_value(v)) is not None
        return (not res) if node.negated else res
    if isinstance(node, IsNull):
        v = evaluate(node.operand, ctx)
        return (v is not None) if node.negated else (v is None)
    if isinstance(node, InList):
        v = evaluate(node.operand, ctx)
        if v is None:
            return None
        saw_null = False
        for it in node.items:
            c = compare("=", v, evaluate(it, ctx))
            if c is True:
                return not node.negated
            if c is None:
                saw_null = True
        if saw_null:
            return None
        return node.negated
    if isinstance(node, Between):
        v = evaluate(node.operand, ctx)
        lo = compare(">=", v, evaluate(node.low, ctx))
        hi = compare("<=", v, evaluate(node.high, ctx))
        if lo is False or hi is False:
            res = False
        elif lo is None or hi is None:
            return None
        else:
            res = True
        return (not res) if node.negated else res
    if isinstance(node, Window):
        if ctx.win is None or id(node) not in ctx.win:
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window function used in an invalid context")
        return ctx.win[id(node)]
    if isinstance(node, Agg):
        if ctx.group is None:
            raise QueryError("Aggregate used outside of aggregation context")
        k = id(node)
        if k in ctx.agg_cache:
            return ctx.agg_cache[k]
        val = compute_agg(node, ctx.group)
        ctx.agg_cache[k] = val
        return val
    if isinstance(node, SubqueryNode):
        return eval_subquery(node, ctx)
    raise QueryError("Cannot evaluate expression")


def run_subquery(node, ctx):
    """Run the nested query of node for the current row; returns (headers, rows)."""
    env = CURRENT_ENV[-1]
    OUTER_ROWS.append(ctx.row)
    try:
        state = (EPOCH[0], len(node.refs))
        if node.memo_state != state:
            node.memo = {}
            node.memo_state = state
        key = tuple(sorted((d, i, val_key(OUTER_ROWS[-d][i])) for d, i in node.refs))
        res = node.memo.get(key)
        if res is None:
            res = run(node.query, env, OuterLink(node.outer, node.refs), True)
            if (EPOCH[0], len(node.refs)) != state:
                node.memo = {}
                node.memo_state = (EPOCH[0], len(node.refs))
                key = tuple(sorted((d, i, val_key(OUTER_ROWS[-d][i])) for d, i in node.refs))
            node.memo[key] = res
        return res
    finally:
        OUTER_ROWS.pop()


def val_key(v):
    return ("null",) if v is None else hash_key(v)


def single_column(node, headers, what):
    if len(headers) != 1:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "%s subquery must return exactly one column (got %d)"
                            % (what, len(headers)))


def eval_subquery(node, ctx):
    if isinstance(node, ExistsSub):
        _, rows = run_subquery(node, ctx)
        return len(rows) > 0
    if isinstance(node, ScalarSub):
        headers, rows = run_subquery(node, ctx)
        single_column(node, headers, "Scalar")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                "Scalar subquery returned %d rows" % len(rows))
        return rows[0][0] if rows else None
    v = evaluate(node.operand, ctx)
    headers, rows = run_subquery(node, ctx)
    if isinstance(node, InSub):
        single_column(node, headers, "IN")
        if not rows:
            return node.negated
        if v is None:
            return None
        saw_null = False
        for r in rows:
            c = compare("=", v, r[0])
            if c is True:
                return not node.negated
            if c is None:
                saw_null = True
        if saw_null:
            return None
        return node.negated
    # QuantSub
    single_column(node, headers, node.quant)
    if not rows:
        return node.quant == "ALL"
    if v is None:
        return None
    saw_null = False
    for r in rows:
        c = compare(node.op, v, r[0])
        if node.quant == "ANY" and c is True:
            return True
        if node.quant == "ALL" and c is False:
            return False
        if c is None:
            saw_null = True
    if saw_null:
        return None
    return node.quant == "ALL"


def distinct_values(vals):
    seen = set()
    uniq = []
    for v in vals:
        k = sort_key(v)
        if k not in seen:
            seen.add(k)
            uniq.append(v)
    return uniq


def numeric_value(func, v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str):
        n = to_num(v)
        if n is None:
            raise QueryError("%s requires numeric values, got %r" % (func, v))
        return n
    return v


def add_num(total, v):
    if isinstance(v, Decimal) or isinstance(total, Decimal):
        return Decimal(total) + Decimal(v)
    return total + v


def make_avg(total, count):
    if count == 0:
        return None
    with localcontext() as c:
        c.prec = 15
        res = Decimal(total) / Decimal(count)
        return res + 0  # round to context precision


def agg_values(func, vals):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            total = add_num(total, numeric_value(func, v))
        return total if func == "SUM" else make_avg(total, len(vals))
    if func == "MIN":
        return min(vals, key=sort_key)
    if func == "MAX":
        return max(vals, key=sort_key)
    raise QueryError("Unsupported aggregate %s" % func)


def compute_agg(node, group):
    if node.filter is not None:
        group = [r for r in group if truthy(evaluate(node.filter, Context(r))) is True]
    if node.func == "COUNT" and node.arg is None:
        return len(group)
    vals = []
    for row in group:
        v = evaluate(node.arg, Context(row))
        if v is not None:
            vals.append(v)
    if node.distinct:
        vals = distinct_values(vals)
    return agg_values(node.func, vals)


# --------------------------------------------------------------------------
# Window functions
# --------------------------------------------------------------------------

def window_sort(idxs, ctxs, order):
    """Stable sort of context indices by window ORDER BY (NULLs last by default)."""
    idxs = list(idxs)
    for oi in reversed(order):
        nulls_first = bool(oi.nulls_first)
        desc = oi.desc
        vals = {i: evaluate(oi.expr, ctxs[i]) for i in idxs}

        def keyf(i, vals=vals, desc=desc, nulls_first=nulls_first):
            v = vals[i]
            if v is None:
                return (0 if nulls_first != desc else 2, 0, 0)
            return (1,) + sort_key(v)[1:]

        idxs.sort(key=keyf, reverse=desc)
    return idxs


def partition_rows(order_idx, ctxs, partition):
    parts = {}
    keys = []
    for i in order_idx:
        vals = [evaluate(p, ctxs[i]) for p in partition]
        k = tuple(("null",) if v is None else hash_key(v) for v in vals)
        if k not in parts:
            parts[k] = []
            keys.append((k, vals))
        parts[k].append(i)
    keys.sort(key=lambda kv: tuple(
        (1, 0, 0) if v is None else (0,) + sort_key(v)[1:] for v in kv[1]))
    return [parts[k] for k, _ in keys]


def frame_bounds(win, n, peers_start, peers_end, okeys, i):
    """Return inclusive (start, end) positions of the frame for row i."""
    if win.frame is None:
        mode, start, end = "RANGE", ("UP", 0), ("CR", 0)
    else:
        mode, start, end = win.frame
    if mode == "ROWS":
        def pos(b, is_start):
            k, off = b
            if k == "UP":
                return 0
            if k == "UF":
                return n - 1
            if k == "CR":
                return i
            off = int(off) if off == int(off) else off
            if not isinstance(off, int):
                raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
            return i - off if k == "P" else i + off
        return max(0, pos(start, True)), min(n - 1, pos(end, False))

    # RANGE
    def rpos(b, is_start):
        k, off = b
        if k == "UP":
            return 0
        if k == "UF":
            return n - 1
        if k == "CR":
            return peers_start[i] if is_start else peers_end[i]
        return range_offset(win, okeys, i, k, off, is_start, peers_start, peers_end)
    return rpos(start, True), rpos(end, False)


def range_offset(win, okeys, i, kind, off, is_start, peers_start, peers_end):
    v = okeys[i]
    if v is None:
        return peers_start[i] if is_start else peers_end[i]
    if not is_num(v):
        raise WindowError("FRAME_ERROR", "RANGE offset requires a numeric ORDER BY column")
    desc = win.order[0].desc
    # target bound value in sort direction
    forward = (kind == "F") != desc
    target = v + off if forward else v - off
    n = len(okeys)
    if is_start:
        for j in range(n):
            w = okeys[j]
            if w is None:
                return n
            if (w <= target) if desc else (w >= target):
                return j
        return n
    last = -1
    for j in range(n):
        w = okeys[j]
        if w is None:
            break
        if (w >= target) if desc else (w <= target):
            last = j
        else:
            break
    return last


def compute_window(win, ctxs, order_idx, borrowed_order):
    """Compute window values for all contexts; returns new row order."""
    parts = partition_rows(order_idx, ctxs, win.partition)
    sort_order = win.order or borrowed_order
    new_order = []
    for part in parts:
        if sort_order:
            part = window_sort(part, ctxs, sort_order)
        new_order.extend(part)
        n = len(part)
        # peer groups (by the window's own ORDER BY)
        if win.order:
            pkeys = [tuple(sort_key(evaluate(o.expr, ctxs[i])) for o in win.order)
                     for i in part]
        else:
            pkeys = [()] * n
        peers_start = [0] * n
        peers_end = [0] * n
        s0 = 0
        for j in range(1, n + 1):
            if j == n or pkeys[j] != pkeys[s0]:
                for t in range(s0, j):
                    peers_start[t] = s0
                    peers_end[t] = j - 1
                s0 = j
        f = win.func
        if f in RANKING:
            dense = 0
            for j, i in enumerate(part):
                if peers_start[j] == j:
                    dense += 1
                if f == "ROW_NUMBER":
                    val = j + 1
                elif f == "RANK":
                    val = peers_start[j] + 1
                else:
                    val = dense
                ctxs[i].win[id(win)] = val
            continue
        if win.arg is None:
            vals = [1] * n
        else:
            vals = [evaluate(win.arg, ctxs[i]) for i in part]
        if win.filter is not None:
            vals = [v if truthy(evaluate(win.filter, ctxs[i])) is True else None
                    for v, i in zip(vals, part)]
        okeys = None
        if win.frame is not None and win.frame[0] == "RANGE" and win.order:
            okeys = [evaluate(win.order[0].expr, ctxs[i]) for i in part]
        # prefix accumulators for frames starting at the partition start
        prefix = None
        if not win.distinct and f in ("COUNT", "SUM", "AVG"):
            prefix = [(0, 0)]
            cnt, tot = 0, 0
            for v in vals:
                if v is not None:
                    cnt += 1
                    if f != "COUNT":
                        tot = add_num(tot, numeric_value(f, v))
                prefix.append((cnt, tot))
        cache = {}
        for j, i in enumerate(part):
            s, e = frame_bounds(win, n, peers_start, peers_end, okeys, j)
            if (s, e) in cache:
                ctxs[i].win[id(win)] = cache[(s, e)]
                continue
            if s > e:
                res = 0 if f == "COUNT" else None
            elif prefix is not None:
                c1, t1 = prefix[e + 1]
                c0, t0 = prefix[s]
                cnt = c1 - c0
                if f == "COUNT":
                    res = cnt
                elif cnt == 0:
                    res = None
                else:
                    tot = t1 - t0
                    res = tot if f == "SUM" else make_avg(tot, cnt)
            else:
                fv = [v for v in vals[s:e + 1] if v is not None]
                if win.distinct:
                    fv = distinct_values(fv)
                res = agg_values(f, fv)
            cache[(s, e)] = res
            ctxs[i].win[id(win)] = res
    return new_order


def collect_windows(exprs):
    out = []
    seen = set()
    for e in exprs:
        for n in walk(e):
            if isinstance(n, Window) and id(n) not in seen:
                seen.add(id(n))
                out.append(n)
    return out


def compute_windows(windows, ctxs):
    for c in ctxs:
        c.win = {}
    order_idx = list(range(len(ctxs)))
    for win in windows:
        borrowed = []
        if not win.order:
            pk = tuple(p.key() for p in win.partition)
            for other in windows:
                if other.order and tuple(p.key() for p in other.partition) == pk:
                    borrowed = other.order
                    break
        order_idx = compute_window(win, ctxs, order_idx, borrowed)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

class OuterLink:
    """Connects a subquery's scope to the scope of its enclosing query."""

    def __init__(self, scope, collector):
        self.scope = scope
        self.collector = collector


class Scope:
    """Columns of the joined row: list of (alias, table_name, column)."""

    def __init__(self, parent=None, in_sub=False, env=None):
        self.cols = []
        self.sources = []  # list of (alias, table_name, start, count)
        self.derived = set()  # indices into sources that are derived tables
        self.parent = parent  # OuterLink or None
        self.in_sub = in_sub
        self.env = env

    def add_table(self, alias, tname, columns, derived=False):
        start = len(self.cols)
        for c in columns:
            self.cols.append((alias, tname, c))
        if derived:
            self.derived.add(len(self.sources))
        self.sources.append((alias, tname, start, len(columns)))

    def source_matches(self, qual, alias, tname, ci):
        if ci:
            q = qual.lower()
            return (alias is not None and alias.lower() == q) or tname.lower() == q
        return alias == qual or tname == qual

    def knows_qual(self, qual):
        return any(self.source_matches(qual, a, t, True) for a, t, _, _ in self.sources) or \
            any(t.lower() == qual.lower() for a, t, _, _ in self.sources)

    def lookup(self, col):
        for ci in (False, True):
            matches = []
            for idx, (alias, tname, cname) in enumerate(self.cols):
                if col.qual is not None and not self.source_matches(col.qual, alias, tname, ci):
                    continue
                if (cname.lower() == col.name.lower()) if ci else (cname == col.name):
                    matches.append(idx)
            if len(matches) > 1:
                raise QueryError("Ambiguous column reference %r" % col.text)
            if matches:
                return matches[0]
        if col.qual is not None:
            # fall back to the table name even when the table has an alias
            for idx, (alias, tname, cname) in enumerate(self.cols):
                if tname.lower() == col.qual.lower() and cname.lower() == col.name.lower():
                    return idx
        return None

    def resolve(self, col):
        idx = self.lookup(col)
        if idx is not None:
            col.depth = 0
            return idx
        if col.qual is None or not self.knows_qual(col.qual):
            link, d = self.parent, 1
            while link is not None:
                sc = link.scope
                idx = sc.lookup(col)
                if idx is not None:
                    col.depth = d
                    l, k = self.parent, d
                    while k >= 1:
                        l.collector.add((k, idx))
                        l = l.scope.parent
                        k -= 1
                    return idx
                if col.qual is not None and sc.knows_qual(col.qual):
                    raise SubqueryError(
                        "CORRELATED_SUBQUERY_ERROR",
                        "Column %r not found in outer query" % col.text)
                link, d = sc.parent, d + 1
        self.resolve_error(col)

    def resolve_error(self, col):
        local_known = col.qual is not None and self.knows_qual(col.qual)
        if self.in_sub:
            if col.qual is not None and not local_known:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    "Unknown table or alias %r referenced in subquery"
                                    % col.qual)
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Unknown column %r in subquery" % col.text)
        if col.qual is not None and not local_known:
            if self.env is not None and col.qual.lower() in self.env.sub_aliases:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Alias %r is only visible inside its subquery" % col.qual)
            raise QueryError("Unknown table or alias %r" % col.qual)
        if self.derived:
            cands = [i for i in range(len(self.sources))
                     if col.qual is None or
                     self.source_matches(col.qual, self.sources[i][0], self.sources[i][1], True)]
            if any(i in self.derived for i in cands):
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Unknown column %r in derived table" % col.text)
        raise QueryError("Unknown column %r" % col.text)

    def star_indices(self, qual):
        if qual is None:
            return list(range(len(self.cols)))
        for ci in (False, True):
            for alias, tname, start, count in self.sources:
                if self.source_matches(qual, alias, tname, ci):
                    return list(range(start, start + count))
        raise QueryError("Unknown table or alias %r" % qual)


def resolve_cols(node, scope):
    for n in walk(node):
        if isinstance(n, Col):
            n.index = scope.resolve(n)
        elif isinstance(n, SubqueryNode):
            n.outer = scope


def find_table(tables, name):
    if name in tables:
        return name
    low = [t for t in tables if t.lower() == name.lower()]
    if len(low) == 1:
        return low[0]
    alt = name.replace("/", ".")
    if alt in tables:
        return alt
    raise QueryError("Unknown table %r" % name)


def do_join(left_rows, left_width, right_rows, right_width, kind, on):
    out = []
    null_left = [None] * left_width
    null_right = [None] * right_width
    right_matched = [False] * len(right_rows)

    # Try a hash join for simple column equality
    hash_info = None
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) \
            and isinstance(on.right, Col) and not on.left.depth and not on.right.depth:
        a, b = on.left.index, on.right.index
        if a < left_width <= b:
            hash_info = (a, b - left_width)
        elif b < left_width <= a:
            hash_info = (b, a - left_width)

    if hash_info is not None:
        li, ri = hash_info
        index = {}
        for j, rr in enumerate(right_rows):
            v = rr[ri]
            if v is None:
                continue
            index.setdefault(hash_key(v), []).append(j)
        for lr in left_rows:
            v = lr[li]
            matched = False
            if v is not None:
                for j in index.get(hash_key(v), ()):
                    rr = right_rows[j]
                    if compare("=", v, rr[ri]) is True:
                        out.append(lr + rr)
                        right_matched[j] = True
                        matched = True
            if not matched and kind in ("LEFT", "FULL"):
                out.append(lr + null_right)
    else:
        for lr in left_rows:
            matched = False
            for j, rr in enumerate(right_rows):
                combined = lr + rr
                if on is None or truthy(evaluate(on, Context(combined))) is True:
                    out.append(combined)
                    right_matched[j] = True
                    matched = True
            if not matched and kind in ("LEFT", "FULL"):
                out.append(lr + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, rr in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + rr)
    return out


def hash_key(v):
    if isinstance(v, bool):
        return ("n", int(v))
    if is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    if isinstance(v, str):
        n = to_num(v)
        if n is not None:
            return ("n", Decimal(n).normalize() if isinstance(n, Decimal) else Decimal(n))
        return ("s", v)
    return ("o", v)


def output_name(item, scope):
    if item.alias is not None:
        return item.alias
    if isinstance(item.expr, Col):
        return item.expr.name
    return item.text


# --------------------------------------------------------------------------
# Query environment, CTEs and set operations
# --------------------------------------------------------------------------

CURRENT_ENV = []


class CTEState:
    def __init__(self, defn, recursive):
        self.defn = defn
        self.recursive = recursive
        self.status = "pending"  # pending, busy, iterating, done
        self.table = None
        self.working = None


class Env:
    def __init__(self, tables, sub_aliases=()):
        self.tables = tables
        self.loaded = {}
        self.frames = []  # list of dicts: lower name -> CTEState
        self.sub_aliases = set(sub_aliases)

    def lookup(self, name):
        lname = name.lower()
        saw_busy = None
        for fi in range(len(self.frames) - 1, -1, -1):
            st = self.frames[fi].get(lname)
            if st is None:
                continue
            if st.status == "done":
                return st.table
            if st.status == "iterating":
                return st.working
            if st.status == "busy":
                saw_busy = saw_busy or st
                continue
            self.materialize(st, fi)
            return st.table
        try:
            tname = find_table(self.tables, name)
        except QueryError:
            if saw_busy is not None:
                raise CTEError("CYCLIC_REFERENCE",
                               "CTE %r references itself cyclically" % saw_busy.defn.name)
            if self.frames:
                raise CTEError("CTE_NOT_FOUND", "Unknown table or CTE %r" % name)
            raise
        t = self.loaded.get(tname)
        if t is None:
            t = load_table(tname, self.tables[tname])
            self.loaded[tname] = t
        return t

    def materialize(self, st, fi):
        saved = self.frames
        self.frames = saved[:fi + 1]
        st.status = "busy"
        defn = st.defn
        try:
            if st.recursive and defn.name.lower() in query_table_names(defn.body):
                headers, rows = run_recursive(st, self)
            else:
                headers, rows = run(defn.body, self, None, False)
                headers = cte_headers(defn, headers)
        finally:
            self.frames = saved
        st.table = Table(defn.name, headers, rows)
        st.status = "done"


def cte_headers(defn, headers):
    if defn.columns is None:
        return headers
    if len(defn.columns) != len(headers):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "CTE %r has %d columns but %d were specified"
                       % (defn.name, len(headers), len(defn.columns)))
    return list(defn.columns)


def query_table_names(qe, out=None):
    """All table names referenced anywhere inside a query expression (lower case)."""
    if out is None:
        out = set()
    if isinstance(qe, With):
        for c in qe.ctes:
            query_table_names(c.body, out)
        query_table_names(qe.body, out)
    elif isinstance(qe, Compound):
        for p in qe.parts:
            query_table_names(p, out)
        for o in qe.order_by:
            expr_table_names(o.expr, out)
    elif isinstance(qe, Query):
        for tref in ([qe.table] if qe.table is not None else []) + [j.table for j in qe.joins]:
            if tref.subquery is not None:
                query_table_names(tref.subquery, out)
            else:
                out.add(tref.name.lower())
        exprs = [it.expr for it in qe.items if not it.star] + [j.on for j in qe.joins] + \
            [qe.where, qe.having] + list(qe.group_by) + [o.expr for o in qe.order_by]
        for e in exprs:
            if e is not None:
                expr_table_names(e, out)
    return out


def expr_table_names(e, out):
    for n in walk(e):
        if isinstance(n, SubqueryNode):
            query_table_names(n.query, out)
        elif isinstance(n, Window):
            for o in n.order:
                expr_table_names(o.expr, out)


def run(qe, env, outer=None, in_sub=False):
    """Execute any query expression; returns (headers, rows)."""
    if isinstance(qe, With):
        frame = {}
        for c in qe.ctes:
            frame[c.name.lower()] = CTEState(c, qe.recursive)
        env.frames.append(frame)
        try:
            idx = len(env.frames) - 1
            for c in qe.ctes:
                st = frame[c.name.lower()]
                if st.status == "pending":
                    env.materialize(st, idx)
            return run(qe.body, env, outer, in_sub)
        finally:
            env.frames.pop()
    if isinstance(qe, Compound):
        return run_compound(qe, env, outer, in_sub)
    return execute(qe, env, outer, in_sub)


def row_key(r):
    return tuple(val_key(v) for v in r)


def set_op(op, all_, left, right):
    if op == "UNION":
        rows = left + right
        if all_:
            return rows
        seen, out = set(), []
        for r in rows:
            k = row_key(r)
            if k not in seen:
                seen.add(k)
                out.append(r)
        return out
    counts = {}
    for r in right:
        k = row_key(r)
        counts[k] = counts.get(k, 0) + 1
    out, seen = [], set()
    for r in left:
        k = row_key(r)
        present = counts.get(k, 0) > 0
        if all_:
            if op == "INTERSECT" and present:
                counts[k] -= 1
                out.append(r)
            elif op == "EXCEPT":
                if present:
                    counts[k] -= 1
                else:
                    out.append(r)
        else:
            if k in seen:
                continue
            if (op == "INTERSECT") == present:
                seen.add(k)
                out.append(r)
    return out


def run_compound(c, env, outer, in_sub):
    headers, rows = run(c.parts[0], env, outer, in_sub)
    rows = list(rows)
    for (op, all_), part in zip(c.ops, c.parts[1:]):
        h2, r2 = run(part, env, outer, in_sub)
        if len(h2) != len(headers):
            raise QueryError("Each %s query must have the same number of columns "
                             "(%d vs %d)" % (op, len(headers), len(h2)))
        rows = set_op(op, all_, rows, list(r2))
    return headers, order_limit(c, headers, rows, outer, in_sub, env)


def order_limit(c, headers, rows, outer, in_sub, env):
    if c.order_by:
        scope = Scope(outer, in_sub, env)
        scope.add_table(None, "", headers)
        specs = []
        for oi in c.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if e.value < 1 or e.value > len(headers):
                    raise QueryError("ORDER BY position %d out of range" % e.value)
                c2 = Col(None, headers[e.value - 1], headers[e.value - 1])
                c2.index = e.value - 1
                e = c2
            else:
                for n in walk(e):
                    if isinstance(n, Col) and n.qual is not None and scope.lookup(n) is None:
                        n.qual = None
                resolve_cols(e, scope)
            specs.append((e, oi.desc, oi.nulls_first))
        rows = sort_rows(rows, [(lambda r, e=e: evaluate(e, Context(r)), d, nf)
                                for e, d, nf in specs])
    if c.offset:
        rows = rows[c.offset:]
    if c.limit is not None:
        rows = rows[:c.limit]
    return rows


def sort_rows(items, specs):
    """Stable multi-key sort; specs are (key_function, desc, nulls_first)."""
    items = list(items)
    for fn, desc, nulls_first in reversed(specs):
        if nulls_first is None:
            nulls_first = desc

        def keyf(it, fn=fn, desc=desc, nulls_first=nulls_first):
            val = fn(it)
            if val is None:
                return (0 if nulls_first != desc else 2, 0, 0)
            return (1,) + sort_key(val)[1:]

        items.sort(key=keyf, reverse=desc)
    return items


def run_recursive(st, env):
    defn = st.defn
    lname = defn.name.lower()
    body = defn.body
    if not isinstance(body, Compound) or not body.ops:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %r must be of the form anchor UNION [ALL] recursive"
                       % defn.name)
    refs = [lname in query_table_names(p) for p in body.parts]
    if refs[0]:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "The anchor member of recursive CTE %r cannot reference itself"
                       % defn.name)
    split = refs.index(True)
    if any(op not in ("UNION",) for op, _ in body.ops[split - 1:]):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %r must use UNION or UNION ALL" % defn.name)
    distinct = any(not all_ for _, all_ in body.ops[split - 1:])
    if body.order_by or body.limit is not None or body.offset is not None:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "ORDER BY/LIMIT are not allowed in recursive CTE %r" % defn.name)
    if split == 1:
        anchor = body.parts[0]
    else:
        anchor = Compound(body.parts[:split], body.ops[:split - 1])
    headers, rows = run(anchor, env, None, False)
    headers = cte_headers(defn, headers)
    rows = [list(r) for r in rows]
    seen = set()
    if distinct:
        rows = set_op("UNION", False, rows, [])
        seen = {row_key(r) for r in rows}
    result = list(rows)
    working = rows
    iterations = 0
    try:
        while working:
            iterations += 1
            if iterations > MAX_RECURSION:
                raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %r exceeded the maximum recursion depth of %d"
                               % (defn.name, MAX_RECURSION))
            st.working = Table(defn.name, headers, working)
            st.status = "iterating"
            EPOCH[0] += 1
            new = []
            for part in body.parts[split:]:
                h2, r2 = run(part, env, None, False)
                if len(h2) != len(headers):
                    raise CTEError("INVALID_CTE_SYNTAX",
                                   "Recursive member of CTE %r returns %d columns, expected %d"
                                   % (defn.name, len(h2), len(headers)))
                new.extend(list(r) for r in r2)
            if distinct:
                fresh = []
                for r in new:
                    k = row_key(r)
                    if k not in seen:
                        seen.add(k)
                        fresh.append(r)
                new = fresh
            result.extend(new)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %r produced too many rows" % defn.name)
            working = new
    finally:
        st.status = "busy"
        st.working = None
        EPOCH[0] += 1
    return headers, result


def execute(q, env, outer=None, in_sub=False):
    scope = Scope(outer, in_sub, env)
    loaded = []
    seen_aliases = set()
    trefs = ([q.table] if q.table is not None else []) + [j.table for j in q.joins]
    for tref in trefs:
        if tref.subquery is not None:
            h, r = run(tref.subquery, env, outer, True)
            if tref.col_aliases is not None:
                if len(tref.col_aliases) != len(h):
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                        "Derived table %r has %d columns but %d aliases"
                                        % (tref.alias, len(h), len(tref.col_aliases)))
                h = list(tref.col_aliases)
            t = Table(tref.alias, list(h), r)
            tname = tref.alias
        else:
            t = env.lookup(tref.name)
            tname = t.name
        key = (tref.alias or tname).lower()
        if key in seen_aliases:
            raise QueryError("Duplicate table alias %r" % (tref.alias or tname))
        seen_aliases.add(key)
        loaded.append(t)
        scope.add_table(tref.alias, tname, t.columns, derived=tref.subquery is not None)

    if q.table is None:
        rows = [[]]
    else:
        # Resolve join conditions incrementally (only tables seen so far are visible)
        partial = Scope(outer, in_sub, env)
        partial.add_table(q.table.alias, loaded[0].name, loaded[0].columns,
                          derived=q.table.subquery is not None)
        rows = [list(r) for r in loaded[0].rows]
        width = len(loaded[0].columns)
        for j, t in zip(q.joins, loaded[1:]):
            partial.add_table(j.table.alias, t.name, t.columns,
                              derived=j.table.subquery is not None)
            if j.on is not None:
                resolve_cols(j.on, partial)
            rows = do_join(rows, width, t.rows, len(t.columns), j.kind, j.on)
            width += len(t.columns)

    # Expand select list
    out_exprs = []  # (name, expr)
    for item in q.items:
        if item.star:
            for idx in scope.star_indices(item.star_qual):
                c = Col(None, scope.cols[idx][2], scope.cols[idx][2])
                c.index = idx
                out_exprs.append((scope.cols[idx][2], c))
        else:
            resolve_cols(item.expr, scope)
            out_exprs.append((output_name(item, scope), item.expr))
    alias_map = {}
    for i, item in enumerate(q.items):
        if not item.star and item.alias is not None:
            alias_map.setdefault(item.alias.lower(), item.expr)

    def resolve_with_alias(node):
        """Resolve columns; bare identifiers that are not columns may refer to select aliases."""
        if isinstance(node, Col) and node.qual is None:
            try:
                node.index = scope.resolve(node)
                return node
            except QueryError:
                if node.name.lower() in alias_map:
                    return alias_map[node.name.lower()]
                raise
        replaced = substitute_aliases(node)
        resolve_cols(replaced, scope)
        return replaced

    def substitute_aliases(node):
        # replace unresolvable bare identifiers with alias expressions
        for attr in ("left", "right", "operand", "pattern", "low", "high", "arg"):
            ch = getattr(node, attr, None)
            if isinstance(ch, Col) and ch.qual is None:
                try:
                    scope.resolve(ch)
                except QueryError:
                    if ch.name.lower() in alias_map:
                        setattr(node, attr, alias_map[ch.name.lower()])
                        continue
                    raise
            elif isinstance(ch, Node):
                substitute_aliases(ch)
        if isinstance(node, InList):
            node.items = [resolve_with_alias(it) for it in node.items]
        return node

    if q.where is not None:
        resolve_cols(q.where, scope)
        rows = [r for r in rows if truthy(evaluate(q.where, Context(r))) is True]

    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(out_exprs):
                raise QueryError("GROUP BY position %d out of range" % pos)
            e = out_exprs[pos - 1][1]
            forbid_window(e, "GROUP BY")
            if contains_agg(e):
                raise QueryError("Cannot GROUP BY an aggregate")
            group_exprs.append(e)
        else:
            e = resolve_with_alias(g)
            forbid_window(e, "GROUP BY")
            if contains_agg(e):
                raise QueryError("Cannot GROUP BY an aggregate")
            group_exprs.append(e)

    having = None
    if q.having is not None:
        having = resolve_with_alias(q.having)
        forbid_window(having, "HAVING")

    # ORDER BY items
    order_specs = []  # (kind, value, desc, nulls_first) kind: 'out' index or 'expr'
    out_names_lower = [n.lower() for n, _ in out_exprs]
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(out_exprs):
                raise QueryError("ORDER BY position %d out of range" % e.value)
            order_specs.append(("out", e.value - 1, oi.desc, oi.nulls_first))
            continue
        if isinstance(e, Col) and e.qual is None:
            # prefer output alias names
            alias_idx = None
            names = [n for n, _ in out_exprs]
            if e.name in names:
                alias_idx = names.index(e.name)
            elif e.name.lower() in out_names_lower:
                alias_idx = out_names_lower.index(e.name.lower())
            if alias_idx is not None:
                order_specs.append(("out", alias_idx, oi.desc, oi.nulls_first))
                continue
        e = resolve_with_alias(e)
        order_specs.append(("expr", e, oi.desc, oi.nulls_first))

    aggregated = bool(group_exprs) or having is not None or \
        any(contains_agg(e) for _, e in out_exprs) or \
        any(k == "expr" and contains_agg(v) for k, v, _, _ in order_specs)

    windows = collect_windows([e for _, e in out_exprs] +
                              [v for k, v, _, _ in order_specs if k == "expr"])
    ctxs = []
    if aggregated:
        group_keys = {g.key() for g in group_exprs}
        group_col_idx = {g.index for g in group_exprs if isinstance(g, Col)}

        def check(node, where):
            if node.key() in group_keys:
                return
            if isinstance(node, Agg):
                return
            if isinstance(node, Col):
                if node.depth:
                    return
                if node.index not in group_col_idx:
                    raise QueryError(
                        "Column %r must appear in the GROUP BY clause or be used in an "
                        "aggregate function (%s)" % (node.text, where))
                return
            for ch in children(node):
                check(ch, where)

        for _, e in out_exprs:
            check(e, "SELECT")
        if having is not None:
            check(having, "HAVING")
        for k, v, _, _ in order_specs:
            if k == "expr":
                check(v, "ORDER BY")

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                ctx = Context(r)
                key = tuple(("null",) if v is None else hash_key(v)
                            for v in (evaluate(g, ctx) for g in group_exprs))
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(r)
            group_list = [groups[k] for k in order]
        else:
            group_list = [rows]
        for grp in group_list:
            rep = grp[0] if grp else [None] * len(scope.cols)
            ctx = Context(rep, grp)
            if having is not None and truthy(evaluate(having, ctx)) is not True:
                continue
            ctxs.append(ctx)
    else:
        ctxs = [Context(r) for r in rows]
    if windows:
        compute_windows(windows, ctxs)
    results = [([evaluate(e, ctx) for _, e in out_exprs], ctx) for ctx in ctxs]
    if aggregated:
        if group_exprs and not order_specs:
            # deterministic output: sort by group keys
            results.sort(key=lambda vc: tuple(sort_key(evaluate(g, vc[1])) for g in group_exprs))

    if q.distinct:
        seen = set()
        uniq = []
        for vals, ctx in results:
            k = tuple(hash_key(v) if v is not None else ("null",) for v in vals)
            if k not in seen:
                seen.add(k)
                uniq.append((vals, ctx))
        results = uniq

    # stable multi-key sort: apply from last key to first
    for kind, v, desc, nulls_first in reversed(order_specs):
        if nulls_first is None:
            nulls_first = desc  # NULL sorts as the largest value

        def keyf(vc, kind=kind, v=v, desc=desc, nulls_first=nulls_first):
            val = vc[0][v] if kind == "out" else evaluate(v, vc[1])
            sk = sort_key(val)
            if val is None:
                # place nulls according to nulls_first, independent of reverse
                flag = 0 if nulls_first != desc else 2
                return (flag, 0, 0)
            return (1,) + sk[1:]

        results.sort(key=keyf, reverse=desc)

    offset = q.offset or 0
    if offset:
        results = results[offset:]
    if q.limit is not None:
        results = results[:q.limit]

    return [n for n, _ in out_exprs], [vals for vals, _ in results]


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def fmt_value(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent >= 0:
            return format(v, "f")
        s = format(v, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return "0" if s in ("-0", "") else s
    return str(v)


def to_markdown(headers, rows):
    cells = [[("NULL" if v is None else fmt_value(v)).replace("|", "\\|").replace("\n", " ")
              for v in r] for r in rows]
    hdr = [h.replace("|", "\\|") for h in headers]
    widths = [max(1, len(h)) for h in hdr]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in cells:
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
            w.writerow([fmt_value(v) for v in r])


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into one table (repeatable)")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        parser = Parser(sql)
        query = parser.parse()
        tables = discover_tables(args.data) if args.data is not None else {}
        sharded = parse_sharded(args.sharded)
        for sname in sharded:
            for t in [t for t in tables if t.lower() == sname.lower()]:
                del tables[t]
        tables.update(sharded)
        env = Env(tables, parser.sub_aliases)
        CURRENT_ENV.append(env)
        try:
            headers, rows = run(query, env)
        finally:
            CURRENT_ENV.pop()
        print(to_markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except WindowError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 3
    except CTEError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 4
    except SubqueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 5
    except RecursionError:
        print("Error: Query is nested too deeply", file=sys.stderr)
        return 1
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
