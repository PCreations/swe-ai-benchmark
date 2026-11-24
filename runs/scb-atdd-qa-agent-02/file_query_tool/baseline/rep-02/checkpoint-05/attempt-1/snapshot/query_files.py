#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally .gz/.bz2 compressed)."""

import argparse
import bz2
import copy
import decimal
import itertools
import datetime
import gzip
import io
import json
import csv
import functools
import glob
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """Errors in the WINDOW_ERROR group (exit code 3)."""
    exit_code = 3

    def __init__(self, kind, message):
        QueryError.__init__(self, message)
        self.kind = kind

    def __str__(self):
        return "WINDOW_ERROR: %s: %s" % (self.kind, self.args[0])


class CteError(QueryError):
    """Errors in the CTE_ERROR group (exit code 4)."""
    exit_code = 4

    def __init__(self, kind, message):
        QueryError.__init__(self, message)
        self.kind = kind

    def __str__(self):
        return "CTE_ERROR: %s: %s" % (self.kind, self.args[0])


class SubqueryError(QueryError):
    """Errors in the SUBQUERY_ERROR group (exit code 5)."""
    exit_code = 5

    def __init__(self, kind, message):
        QueryError.__init__(self, message)
        self.kind = kind

    def __str__(self):
        return "SUBQUERY_ERROR: %s: %s" % (self.kind, self.args[0])


MAX_RECURSION = 1000
MAX_RECURSIVE_ROWS = 2000000


def win_spec_error(msg):
    return WindowError("INVALID_WINDOW_SPEC", msg)


def frame_error(msg):
    return WindowError("FRAME_ERROR", msg)


def nested_window_error(msg):
    return WindowError("NESTED_WINDOW_ERROR", msg)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "TRUE", "FALSE", "CROSS", "WITH", "RECURSIVE", "UNION", "ALL",
    "INTERSECT", "EXCEPT", "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
}

SCALAR_FUNCS = {"COALESCE", "NULLIF", "ABS", "ROUND", "UPPER", "LOWER",
                "LENGTH", "IFNULL"}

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


_NUM_RE = re.compile(r"\d+(\.\d*)?|\.\d+")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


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
            tokens.append(Token("STRING", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = sql.find(close, i + 1)
            if j < 0:
                raise QueryError("Unterminated quoted identifier")
            tokens.append(Token("QIDENT", sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        m = _NUM_RE.match(sql, i)
        if m and (c.isdigit() or c == "."):
            # '.' followed by digits only counts as number if previous token
            # is not an identifier (e.g. t.1 is unlikely anyway)
            if c == "." and tokens and tokens[-1].kind in ("IDENT", "QIDENT"):
                pass
            else:
                tokens.append(Token("NUMBER", m.group(0), i, m.end()))
                i = m.end()
                continue
        m = _IDENT_RE.match(sql, i)
        if m:
            word = m.group(0)
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i, m.end()))
            else:
                tokens.append(Token("IDENT", word, i, m.end()))
            i = m.end()
            continue
        for op in ("||", "<=", ">=", "!=", "<>", "==", "=", "<", ">", "(", ")",
                   ",", ".", "*", ";", "-", "+", "/", "%"):
            if sql.startswith(op, i):
                tokens.append(Token("OP", op, i, i + len(op)))
                i += len(op)
                break
        else:
            raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Expr:
    text = ""
    _fields = ()


class Col(Expr):
    def __init__(self, qual, name, text):
        self.qual = qual  # string or None
        self.name = name
        self.text = text


class Lit(Expr):
    def __init__(self, value, text):
        self.value = value
        self.text = text


class Agg(Expr):
    _fields = ("arg", "filter")

    def __init__(self, func, arg, distinct, text, filter=None):
        self.func = func  # upper-case
        self.arg = arg  # Expr or None for '*'
        self.distinct = distinct
        self.text = text
        self.filter = filter


class WindowFunc(Expr):
    def __init__(self, func, arg, distinct, partition, order, frame, text,
                 filter=None):
        self.func = func  # upper-case
        self.arg = arg  # Expr or None ('*' or ranking function)
        self.distinct = distinct
        self.partition = partition  # list of Expr
        self.order = order  # list of OrderItem
        self.frame = frame  # Frame or None
        self.text = text
        self.filter = filter


class Frame:
    def __init__(self, mode, start, end):
        self.mode = mode  # ROWS / RANGE
        # bounds are (kind, offset); kind in UNBOUNDED_PRECEDING, PRECEDING,
        # CURRENT, FOLLOWING, UNBOUNDED_FOLLOWING
        self.start = start
        self.end = end


class Cmp(Expr):
    _fields = ("left", "right")

    def __init__(self, op, left, right, text):
        self.op = op
        self.left = left
        self.right = right
        self.text = text


class Arith(Expr):
    _fields = ("left", "right")

    def __init__(self, op, left, right, text):
        self.op = op  # + - * / % ||
        self.left = left
        self.right = right
        self.text = text


class Neg(Expr):
    _fields = ("item",)

    def __init__(self, item, text):
        self.item = item
        self.text = text


class BoolOp(Expr):
    _fields = ("items",)

    def __init__(self, op, items, text):
        self.op = op  # AND / OR
        self.items = items
        self.text = text


class Not(Expr):
    _fields = ("item",)

    def __init__(self, item, text):
        self.item = item
        self.text = text


class Like(Expr):
    _fields = ("item", "pattern")

    def __init__(self, item, pattern, negated, text):
        self.item = item
        self.pattern = pattern
        self.negated = negated
        self.text = text


class IsNull(Expr):
    _fields = ("item",)

    def __init__(self, item, negated, text):
        self.item = item
        self.negated = negated
        self.text = text


class InList(Expr):
    _fields = ("item", "values")

    def __init__(self, item, values, negated, text):
        self.item = item
        self.values = values
        self.negated = negated
        self.text = text


class Between(Expr):
    _fields = ("item", "low", "high")

    def __init__(self, item, low, high, negated, text):
        self.item = item
        self.low = low
        self.high = high
        self.negated = negated
        self.text = text


class Case(Expr):
    _fields = ("operand", "conds", "results", "else_")

    def __init__(self, operand, conds, results, else_, text):
        self.operand = operand
        self.conds = conds
        self.results = results
        self.else_ = else_
        self.text = text


class Func(Expr):
    _fields = ("args",)

    def __init__(self, func, args, text):
        self.func = func
        self.args = args
        self.text = text


class ScalarSub(Expr):
    def __init__(self, query, text):
        self.query = query
        self.text = text


class Exists(Expr):
    def __init__(self, query, text):
        self.query = query
        self.text = text


class InSub(Expr):
    _fields = ("item",)

    def __init__(self, item, query, negated, text):
        self.item = item
        self.query = query
        self.negated = negated
        self.text = text


class QuantCmp(Expr):
    """expr op ANY/ALL (subquery)"""
    _fields = ("item",)

    def __init__(self, op, item, quant, query, text):
        self.op = op
        self.item = item
        self.quant = quant  # ANY / ALL
        self.query = query
        self.text = text


class Star:
    def __init__(self, qual):
        self.qual = qual


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, name, alias, subquery=None, columns=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # derived table query
        self.columns = columns  # optional column alias list


class Join:
    def __init__(self, kind, table, on):
        self.kind = kind
        self.table = table
        self.on = on


class OrderItem:
    def __init__(self, expr, desc):
        self.expr = expr
        self.desc = desc


class CteDef:
    def __init__(self, name, columns, query):
        self.name = name
        self.columns = columns
        self.query = query


class Query:
    def __init__(self):
        self.ctes = []
        self.recursive = False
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


class Compound:
    def __init__(self, parts, ops):
        self.ctes = []
        self.recursive = False
        self.parts = parts
        self.ops = ops  # list of (op, all)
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
        self.i = 0

    # helpers
    @property
    def tok(self):
        return self.tokens[self.i]

    def peek(self, k=1):
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def advance(self):
        t = self.tokens[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        return self.tok.kind == "KW" and self.tok.value in kws

    def at_op(self, *ops):
        return self.tok.kind == "OP" and self.tok.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.at_kw(kw):
            raise QueryError("Expected %s near %s" % (kw, self.describe()))
        return self.advance()

    def accept_op(self, op):
        if self.at_op(op):
            return self.advance()
        return None

    def expect_op(self, op):
        if not self.at_op(op):
            raise QueryError("Expected '%s' near %s" % (op, self.describe()))
        return self.advance()

    def describe(self):
        t = self.tok
        if t.kind == "EOF":
            return "end of query"
        return "'%s' (position %d)" % (self.sql[t.pos:t.end], t.pos)

    def text_from(self, start_tok_index):
        start = self.tokens[start_tok_index].pos
        end = self.tokens[self.i - 1].end
        return self.sql[start:end]

    def ident(self, allow_kw=False):
        t = self.tok
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        if allow_kw and t.kind == "KW":
            self.advance()
            return self.sql[t.pos:t.end]
        raise QueryError("Expected identifier near %s" % self.describe())

    # grammar
    def parse(self):
        q = self.parse_statement()
        while self.accept_op(";"):
            pass
        if self.tok.kind != "EOF":
            raise QueryError("Unexpected token near %s" % self.describe())
        return q

    def at_query_start(self, k=0):
        t = self.peek(k) if k else self.tok
        return t.kind == "KW" and t.value in ("SELECT", "WITH")

    def at_subquery(self):
        """At '(' that opens a (possibly nested-parenthesised) query."""
        if not self.at_op("("):
            return False
        k = 1
        while True:
            t = self.peek(k)
            if t.kind == "OP" and t.value == "(":
                k += 1
                continue
            return t.kind == "KW" and t.value in ("SELECT", "WITH")

    def parse_statement(self):
        ctes, recursive = [], False
        if self.at_kw("WITH"):
            ctes, recursive = self.parse_with()
        body = self.parse_set_expr()
        if ctes:
            if body.ctes:
                c = Compound([body], [])
                body = c
            body.ctes = ctes
            body.recursive = recursive
        return body

    def parse_with(self):
        def bad(msg):
            return CteError("INVALID_CTE_SYNTAX", msg)
        self.advance()  # WITH
        recursive = bool(self.accept_kw("RECURSIVE"))
        ctes = []
        seen = set()
        while True:
            if self.tok.kind not in ("IDENT", "QIDENT"):
                raise bad("Expected CTE name near %s" % self.describe())
            name = self.advance().value
            if name.lower() in seen:
                raise bad("Duplicate CTE name: %s" % name)
            seen.add(name.lower())
            cols = None
            if self.accept_op("("):
                cols = []
                while True:
                    if self.tok.kind not in ("IDENT", "QIDENT", "KW"):
                        raise bad("Invalid column list for CTE %s near %s"
                                  % (name, self.describe()))
                    t = self.advance()
                    cols.append(t.value if t.kind != "KW" else self.sql[t.pos:t.end])
                    if self.accept_op(","):
                        continue
                    if not self.accept_op(")"):
                        raise bad("Expected ')' in column list of CTE %s near %s"
                                  % (name, self.describe()))
                    break
                if len(set(c.lower() for c in cols)) != len(cols):
                    raise bad("Duplicate column name in CTE %s" % name)
            if not self.accept_kw("AS"):
                raise bad("Expected AS after CTE name %s near %s"
                          % (name, self.describe()))
            if not self.at_op("("):
                raise bad("Expected '(' after AS in CTE %s near %s"
                          % (name, self.describe()))
            self.advance()
            if not self.at_query_start() and not self.at_subquery():
                raise bad("CTE %s must contain a SELECT statement near %s"
                          % (name, self.describe()))
            try:
                q = self.parse_statement()
            except QueryError as e:
                if type(e) is QueryError:
                    raise bad("Invalid definition of CTE %s: %s" % (name, e))
                raise
            if not self.accept_op(")"):
                raise bad("Expected ')' to close CTE %s near %s"
                          % (name, self.describe()))
            ctes.append(CteDef(name, cols, q))
            if not self.accept_op(","):
                break
        if not self.at_query_start() and not self.at_subquery():
            raise bad("Expected main query after WITH clause near %s"
                      % self.describe())
        return ctes, recursive

    def parse_set_operand(self):
        if self.at_subquery():
            self.advance()
            q = self.parse_statement()
            self.expect_op(")")
            return q
        return self.parse_select_core()

    def parse_set_expr(self):
        parts = [self.parse_set_operand()]
        ops = []
        while self.at_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value
            all_ = bool(self.accept_kw("ALL"))
            if not all_:
                self.accept_kw("DISTINCT")
            ops.append((op, all_))
            parts.append(self.parse_set_operand())
        order_by, limit, offset = self.parse_order_limit()
        if not ops:
            q = parts[0]
            if isinstance(q, Query) and not q.ctes and not q.order_by and \
                    q.limit is None and q.offset is None:
                q.order_by, q.limit, q.offset = order_by, limit, offset
                return q
            if not order_by and limit is None and offset is None:
                return q
        c = Compound(parts, ops)
        c.order_by, c.limit, c.offset = order_by, limit, offset
        return c

    def parse_order_limit(self):
        order_by = []
        limit = offset = None
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order_by.append(self.parse_order_item())
            while self.accept_op(","):
                order_by.append(self.parse_order_item())
        # LIMIT / OFFSET in either order
        for _ in range(2):
            if limit is None and self.accept_kw("LIMIT"):
                limit = self.parse_nonneg_int("LIMIT")
                if self.accept_op(","):
                    # LIMIT offset, count
                    offset = limit
                    limit = self.parse_nonneg_int("LIMIT")
            elif offset is None and self.accept_kw("OFFSET"):
                offset = self.parse_nonneg_int("OFFSET")
        return order_by, limit, offset

    def parse_select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select = self.parse_select_list()
        if self.accept_kw("FROM"):
            q.table = self.parse_table_ref()
            while True:
                kind = None
                if self.accept_op(","):
                    q.joins.append(Join("CROSS", self.parse_table_ref(), None))
                    continue
                if self.at_kw("JOIN"):
                    kind = "INNER"
                elif self.at_kw("INNER"):
                    self.advance()
                    kind = "INNER"
                elif self.at_kw("LEFT", "RIGHT", "FULL"):
                    kind = self.advance().value
                    self.accept_kw("OUTER")
                elif self.at_kw("CROSS"):
                    self.advance()
                    kind = "CROSS"
                else:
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
        return q

    def parse_nonneg_int(self, what):
        t = self.tok
        if t.kind != "NUMBER" or not t.value.isdigit():
            raise QueryError("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.accept_op(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        if self.at_op("*"):
            self.advance()
            return Star(None)
        # qualified star: a.b.*
        j = self.i
        parts = []
        while self.tokens[j].kind in ("IDENT", "QIDENT") and \
                self.tokens[j + 1].kind == "OP" and self.tokens[j + 1].value == ".":
            parts.append(self.tokens[j].value)
            j += 2
            if self.tokens[j].kind == "OP" and self.tokens[j].value == "*":
                self.i = j + 1
                return Star(".".join(parts))
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.tok.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return SelectItem(expr, alias)

    def parse_alias_columns(self):
        if not self.at_op("("):
            return None
        self.advance()
        cols = [self.ident(allow_kw=True)]
        while self.accept_op(","):
            cols.append(self.ident(allow_kw=True))
        self.expect_op(")")
        return cols

    def parse_table_ref(self):
        if self.at_op("("):
            if not self.at_subquery():
                raise QueryError("Expected subquery near %s" % self.describe())
            self.advance()
            q = self.parse_statement()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.tok.kind in ("IDENT", "QIDENT"):
                alias = self.advance().value
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in FROM must have an alias")
            cols = self.parse_alias_columns()
            return TableRef(alias, alias, subquery=q, columns=cols)
        parts = [self.ident(allow_kw=True)]
        while self.accept_op("."):
            parts.append(self.ident(allow_kw=True))
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.tok.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return TableRef(name, alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_expr(self):
        return self.parse_or()

    # -- functions and window specifications --------------------------------

    def at_word(self, *words):
        t = self.tok
        return t.kind == "IDENT" and t.value.upper() in words

    def parse_function(self, start):
        t = self.tok
        fname = t.value.upper()
        if fname in SCALAR_FUNCS:
            self.advance()
            self.advance()
            args = []
            if not self.at_op(")"):
                args.append(self.parse_expr())
                while self.accept_op(","):
                    args.append(self.parse_expr())
            self.expect_op(")")
            return Func(fname, args, self.text_from(start))
        if fname not in AGGREGATES and fname not in RANKING:
            raise QueryError("Unsupported function: %s" % t.value)
        self.advance()
        self.advance()
        distinct = False
        arg = None
        if fname in RANKING:
            if not self.at_op(")"):
                raise win_spec_error("%s() does not take arguments" % fname)
        else:
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.at_op("*"):
                if fname != "COUNT" or distinct:
                    raise QueryError("Only COUNT(*) may use '*'")
                self.advance()
            else:
                arg = self.parse_expr()
                if contains_window(arg):
                    raise nested_window_error(
                        "Window functions cannot be nested inside %s()" % fname)
        self.expect_op(")")
        filt = None
        if self.at_word("FILTER") and self.peek().kind == "OP" and \
                self.peek().value == "(":
            if fname in RANKING:
                raise win_spec_error("FILTER is not allowed for %s()" % fname)
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.parse_expr()
            self.expect_op(")")
            if has_agg(filt) or contains_window(filt):
                raise QueryError("Aggregates are not allowed in FILTER")
        if self.at_word("OVER"):
            self.advance()
            partition, order, frame = self.parse_window_spec()
            if distinct:
                raise win_spec_error(
                    "DISTINCT is not supported in window function %s" % fname)
            return WindowFunc(fname, arg, distinct, partition, order, frame,
                              self.text_from(start), filt)
        if fname in RANKING:
            raise win_spec_error("%s() requires an OVER clause" % fname)
        return Agg(fname, arg, distinct, self.text_from(start), filt)

    def parse_window_spec(self):
        if not self.at_op("("):
            raise win_spec_error("Expected '(' after OVER near %s" % self.describe())
        self.advance()
        partition = []
        order = []
        frame = None
        try:
            if self.at_word("PARTITION"):
                self.advance()
                if not self.at_kw("BY"):
                    raise win_spec_error("Expected BY after PARTITION")
                self.advance()
                partition.append(self.parse_expr())
                while self.accept_op(","):
                    partition.append(self.parse_expr())
            if self.at_kw("ORDER"):
                self.advance()
                if not self.at_kw("BY"):
                    raise win_spec_error("Expected BY after ORDER in window")
                self.advance()
                order.append(self.parse_window_order_item())
                while self.accept_op(","):
                    order.append(self.parse_window_order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise win_spec_error("Invalid window specification: %s" % e)
        for e in partition + [o.expr for o in order]:
            if contains_window(e):
                raise nested_window_error(
                    "Window functions cannot be nested in a window specification")
        if self.at_word("ROWS", "RANGE"):
            frame = self.parse_frame(order)
        elif self.at_word("GROUPS"):
            raise frame_error("GROUPS frames are not supported")
        if not self.at_op(")"):
            raise win_spec_error(
                "Invalid window specification near %s" % self.describe())
        self.advance()
        return partition, order, frame

    def parse_window_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_frame_bound(self):
        if self.at_word("UNBOUNDED"):
            self.advance()
            if self.at_word("PRECEDING"):
                self.advance()
                return ("UNBOUNDED_PRECEDING", None)
            if self.at_word("FOLLOWING"):
                self.advance()
                return ("UNBOUNDED_FOLLOWING", None)
            raise frame_error("Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_word("CURRENT"):
            self.advance()
            if not self.at_word("ROW"):
                raise frame_error("Expected ROW after CURRENT")
            self.advance()
            return ("CURRENT", None)
        t = self.tok
        if t.kind == "OP" and t.value in ("-", "+") and self.peek().kind == "NUMBER":
            raise frame_error("Frame offset must be a non-negative number")
        if t.kind == "NUMBER":
            self.advance()
            n = parse_number(t.value)
            if self.at_word("PRECEDING"):
                self.advance()
                return ("PRECEDING", n)
            if self.at_word("FOLLOWING"):
                self.advance()
                return ("FOLLOWING", n)
            raise frame_error("Expected PRECEDING or FOLLOWING after frame offset")
        raise frame_error("Invalid frame bound near %s" % self.describe())

    def parse_frame(self, order):
        mode = self.advance().value.upper()
        if self.at_word("BETWEEN"):
            self.advance()
            start = self.parse_frame_bound()
            if not self.at_kw("AND"):
                raise frame_error("Expected AND in frame clause near %s"
                                  % self.describe())
            self.advance()
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CURRENT", None)
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise frame_error("Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise frame_error("Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise frame_error("Frame start cannot be after frame end")
        for kind, off in (start, end):
            if off is None:
                continue
            if mode == "ROWS" and not isinstance(off, int):
                raise frame_error("ROWS frame offset must be an integer")
            if mode == "RANGE" and len(order) != 1:
                raise frame_error(
                    "RANGE with offset requires exactly one ORDER BY column")
        return Frame(mode, start, end)

    def parse_or(self):
        start = self.i
        items = [self.parse_and()]
        while self.accept_kw("OR"):
            items.append(self.parse_and())
        if len(items) == 1:
            return items[0]
        return BoolOp("OR", items, self.text_from(start))

    def parse_and(self):
        start = self.i
        items = [self.parse_not()]
        while self.accept_kw("AND"):
            items.append(self.parse_not())
        if len(items) == 1:
            return items[0]
        return BoolOp("AND", items, self.text_from(start))

    def parse_not(self):
        start = self.i
        if self.accept_kw("NOT"):
            item = self.parse_not()
            return Not(item, self.text_from(start))
        return self.parse_predicate()

    def parse_subquery_parens(self):
        self.expect_op("(")
        q = self.parse_statement()
        self.expect_op(")")
        return q

    def parse_predicate(self):
        start = self.i
        if self.at_kw("EXISTS"):
            self.advance()
            if not (self.at_op("(") and self.at_query_start(1)):
                raise QueryError("Expected subquery after EXISTS near %s"
                                 % self.describe())
            q = self.parse_subquery_parens()
            return Exists(q, self.text_from(start))
        left = self.parse_operand()
        if self.at_op("=", "==", "!=", "<>", "<", "<=", ">", ">="):
            op = self.advance().value
            if op == "==":
                op = "="
            if op == "<>":
                op = "!="
            if (self.at_word("ANY", "SOME") or self.at_kw("ALL")) and \
                    self.peek().kind == "OP" and self.peek().value == "(" and \
                    self.at_query_start(2):
                quant = self.advance().value.upper()
                if quant == "SOME":
                    quant = "ANY"
                q = self.parse_subquery_parens()
                return QuantCmp(op, left, quant, q, self.text_from(start))
            right = self.parse_operand()
            return Cmp(op, left, right, self.text_from(start))
        negated = False
        if self.at_kw("NOT") and ((self.peek().kind == "KW" and
                                   self.peek().value in ("LIKE", "IN")) or
                                  (self.peek().kind == "IDENT" and
                                   self.peek().value.upper() == "BETWEEN")):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            pattern = self.parse_operand()
            return Like(left, pattern, negated, self.text_from(start))
        if self.accept_kw("IN"):
            if self.at_op("(") and self.at_query_start(1):
                q = self.parse_subquery_parens()
                return InSub(left, q, negated, self.text_from(start))
            self.expect_op("(")
            values = [self.parse_operand()]
            while self.accept_op(","):
                values.append(self.parse_operand())
            self.expect_op(")")
            return InList(left, values, negated, self.text_from(start))
        if self.at_word("BETWEEN"):
            self.advance()
            low = self.parse_operand()
            self.expect_kw("AND")
            high = self.parse_operand()
            return Between(left, low, high, negated, self.text_from(start))
        if negated:
            raise QueryError("Expected LIKE, IN or BETWEEN after NOT")
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg, self.text_from(start))
        return left

    def parse_operand(self):
        return self.parse_concat()

    def parse_concat(self):
        start = self.i
        left = self.parse_additive()
        while self.at_op("||"):
            self.advance()
            right = self.parse_additive()
            left = Arith("||", left, right, self.text_from(start))
        return left

    def parse_additive(self):
        start = self.i
        left = self.parse_multiplicative()
        while self.at_op("+", "-"):
            op = self.advance().value
            right = self.parse_multiplicative()
            left = Arith(op, left, right, self.text_from(start))
        return left

    def parse_multiplicative(self):
        start = self.i
        left = self.parse_unary()
        while self.at_op("*", "/", "%"):
            op = self.advance().value
            right = self.parse_unary()
            left = Arith(op, left, right, self.text_from(start))
        return left

    def parse_unary(self):
        start = self.i
        t = self.tok
        if t.kind == "OP" and t.value in ("-", "+") and self.peek().kind != "NUMBER":
            self.advance()
            item = self.parse_unary()
            if t.value == "+":
                return item
            return Neg(item, self.text_from(start))
        return self.parse_primary()

    def parse_case(self, start):
        self.advance()  # CASE
        operand = None
        if not self.at_kw("WHEN"):
            operand = self.parse_expr()
        conds, results = [], []
        while self.accept_kw("WHEN"):
            conds.append(self.parse_expr())
            self.expect_kw("THEN")
            results.append(self.parse_expr())
        if not conds:
            raise QueryError("CASE requires at least one WHEN near %s"
                             % self.describe())
        else_ = None
        if self.accept_kw("ELSE"):
            else_ = self.parse_expr()
        self.expect_kw("END")
        return Case(operand, conds, results, else_, self.text_from(start))

    def parse_primary(self):
        start = self.i
        t = self.tok
        if self.at_op("(") and self.at_query_start(1):
            q = self.parse_subquery_parens()
            return ScalarSub(q, self.text_from(start))
        if self.accept_op("("):
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "KW" and t.value == "CASE":
            return self.parse_case(start)
        if t.kind == "STRING":
            self.advance()
            return Lit(t.value, self.text_from(start))
        if t.kind == "NUMBER" or (t.kind == "OP" and t.value in ("-", "+")
                                  and self.peek().kind == "NUMBER"):
            sign = ""
            if t.kind == "OP":
                sign = "-" if t.value == "-" else ""
                self.advance()
            num = self.advance().value
            return Lit(parse_number(sign + num), self.text_from(start))
        if t.kind == "KW" and t.value == "NULL":
            self.advance()
            return Lit(None, "NULL")
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(1 if t.value == "TRUE" else 0, t.value)
        if t.kind in ("IDENT", "QIDENT"):
            # function call?
            if t.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "(":
                return self.parse_function(start)
            parts = [self.advance().value]
            while self.at_op(".") and self.peek().kind in ("IDENT", "QIDENT", "KW"):
                self.advance()
                nt = self.advance()
                parts.append(nt.value if nt.kind != "KW" else self.sql[nt.pos:nt.end])
            qual = ".".join(parts[:-1]) if len(parts) > 1 else None
            return Col(qual, parts[-1], self.text_from(start))
        raise QueryError("Unexpected token near %s" % self.describe())


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

_NUMERIC_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")


def parse_number(s):
    s = s.strip()
    if "." in s:
        return Decimal(s)
    return int(s)


def is_number(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    """Try converting a value to a number, return None on failure."""
    if is_number(v):
        return v
    if isinstance(v, str) and _NUMERIC_RE.match(v.strip()):
        try:
            return parse_number(v)
        except (InvalidOperation, ValueError):
            return None
    return None


def compare_values(a, b):
    """Return -1/0/1, or None if either is NULL."""
    if a is None or b is None:
        return None
    if is_number(a) and is_number(b):
        return (a > b) - (a < b)
    if is_number(a) or is_number(b):
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
        a, b = format_value(a), format_value(b)
    return (a > b) - (a < b)


def sort_compare(a, b, nulls_last=False):
    """Total ordering for sorting: NULLs first (or last), numbers before
    strings."""
    if a is None and b is None:
        return 0
    if a is None:
        return 1 if nulls_last else -1
    if b is None:
        return -1 if nulls_last else 1
    na, nb = is_number(a), is_number(b)
    if na and nb:
        return (a > b) - (a < b)
    if na != nb:
        return -1 if na else 1
    return (a > b) - (a < b)


def normalize_decimal(v):
    """Strip trailing fractional zeros from a computed Decimal."""
    if isinstance(v, Decimal) and v.is_finite():
        if v == v.to_integral_value():
            return v.quantize(Decimal(1))
        return v.normalize()
    return v


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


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


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

_FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
_COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(f):
    """Return (stem, fmt, compression) or None if not a supported data file."""
    low = f.lower()
    comp = None
    for c in _COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[:-len(c)]
            f = f[:-len(c)]
            break
    for fmt in _FORMATS:
        if low.endswith(fmt):
            stem = f[:-len(fmt)]
            if not stem:
                return None
            return stem, fmt, comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        parts = [] if rel == "." else rel.split(os.sep)
        for f in sorted(files):
            info = split_data_filename(f)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join([p.replace(".", "_") for p in parts] +
                            [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, f), fmt, comp))
    return tables


def _read_bytes(path, comp):
    if comp == ".gz":
        with gzip.open(path, "rb") as fh:
            return fh.read()
    if comp == ".bz2":
        with bz2.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def _decode_text(data):
    text = data.decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _native_to_raw(v):
    """Convert a natively typed value (JSON/Parquet) to the raw string form
    used for type inference, or None for NULL."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        d = Decimal(repr(v))
        if d == d.to_integral_value() and abs(v) < 1e16:
            return str(int(d)) + ".0"
        return format(d, "f")
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def _read_delimited(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = next(reader, None)
    if header is None or not any(h.strip() for h in header):
        return None, []
    header = [h.strip() for h in header]
    width = len(header)
    rows = []
    for r in reader:
        if not r:
            continue
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        rows.append([None if v.strip() == "" or v == "NULL" else v for v in r])
    return header, rows


def _records_to_table(records):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError("JSON records must be objects")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_native_to_raw(rec.get(k)) for k in header] for rec in records]
    return header, rows


def _json_to_table(obj):
    if isinstance(obj, list):
        if obj and all(isinstance(r, list) for r in obj):
            raise ValueError("unsupported JSON layout")
        return _records_to_table(obj)
    if isinstance(obj, dict):
        # pandas "split" orient
        if "columns" in obj and "data" in obj and isinstance(obj["data"], list):
            cols = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                r = list(r) + [None] * (len(cols) - len(r))
                rows.append([_native_to_raw(v) for v in r[:len(cols)]])
            return cols, rows
        if not obj:
            return [], []
        vals = list(obj.values())
        if all(isinstance(v, list) for v in vals):
            header = list(obj.keys())
            n = max(len(v) for v in vals)
            rows = []
            for i in range(n):
                rows.append([_native_to_raw(obj[k][i]) if i < len(obj[k]) else None
                             for k in header])
            return header, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {col: {index: value}}
            header = list(obj.keys())
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[_native_to_raw(obj[c].get(i)) for c in header] for i in index]
            return header, rows
        # single record
        return _records_to_table([obj])
    raise ValueError("unsupported JSON layout")


def _read_jsonl(text):
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        records.append(json.loads(line))
    if records and all(isinstance(r, dict) for r in records):
        return _records_to_table(records)
    if len(records) == 1:
        return _json_to_table(records[0])
    raise ValueError("unsupported JSON lines layout")


def _read_parquet(data):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    table = pq.read_table(io.BytesIO(data), use_threads=False)
    header = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = [[_native_to_raw(c[i]) for c in cols] for i in range(table.num_rows)]
    return header, rows


def read_raw_file(path, fmt, comp, name):
    """Return (header, rows) where values are strings or None."""
    try:
        data = _read_bytes(path, comp)
        if fmt == ".parquet":
            return _read_parquet(data)
        text = _decode_text(data)
        if fmt == ".csv":
            return _read_delimited(text, ",")
        if fmt == ".tsv":
            return _read_delimited(text, "\t")
        if fmt == ".jsonl":
            return _read_jsonl(text)
        if fmt == ".json":
            if not text.strip():
                return None, []
            try:
                obj = json.loads(text)
            except ValueError:
                return _read_jsonl(text)
            return _json_to_table(obj)
    except QueryError:
        raise
    except (OSError, EOFError) as e:
        raise QueryError("Cannot read table %s: %s" % (name, e))
    except Exception as e:  # malformed file contents
        raise QueryError("Table %s is invalid: %s" % (name, e))
    raise QueryError("Unsupported file format for table %s" % name)


def discover_shards(pattern):
    """Return the sorted list of (path, fmt, comp) data files matching a glob."""
    out = []
    for path in sorted(glob.glob(pattern, recursive=True)):
        if not os.path.isfile(path):
            continue
        info = split_data_filename(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        out.append((path, fmt, comp))
    return out


def load_table(files, name, sharded=False):
    header = None
    cleaned = []
    if sharded and not files:
        return [], []
    for path, fmt, comp in files:
        h, rows = read_raw_file(path, fmt, comp, name)
        if h is None or not h or not any(str(x).strip() for x in h):
            if sharded and not rows:
                continue  # empty shard
            raise QueryError("Table %s is invalid: missing header" % name)
        h = [str(x).strip() for x in h]
        if header is None:
            header = h
            cleaned.extend(rows)
            continue
        if sharded and h != header and sorted(h) == sorted(header) \
                and len(set(h)) == len(h):
            idx = [h.index(c) for c in header]
            cleaned.extend([[r[i] for i in idx] for r in rows])
            continue
        if h != header:
            raise QueryError(
                "Table %s is invalid: files have different columns (%s vs %s)"
                % (name, ", ".join(header), ", ".join(h)))
        cleaned.extend(rows)
    if header is None:
        return [], []
    width = len(header)
    # infer column types
    numeric = []
    for ci in range(width):
        is_num = True
        seen = False
        for r in cleaned:
            v = r[ci]
            if v is None:
                continue
            v = v.strip()
            if v == "":
                continue
            seen = True
            if not _NUMERIC_RE.match(v):
                is_num = False
                break
            digits = v.lstrip("+-")
            if len(digits) > 1 and digits[0] == "0" and digits[1] != ".":
                is_num = False  # leading zeros: keep as text
                break
        numeric.append(is_num and seen)
    data = []
    for r in cleaned:
        row = []
        for ci in range(width):
            v = r[ci]
            if v is None or v.strip() == "":
                row.append(None)
            elif numeric[ci]:
                row.append(parse_number(v))
            else:
                row.append(v)
        data.append(tuple(row))
    return header, data


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Schema:
    def __init__(self):
        self.cols = []  # list of (alias_lower, tablename_lower, colname)
        self.tables = []  # list of (alias_lower, tablename_lower)

    def add_table(self, alias, tname, header):
        self.tables.append(((alias or tname).lower(), tname.lower()))
        for h in header:
            self.cols.append(((alias or tname).lower(), tname.lower(), h))

    def resolve(self, col):
        """Return the index of a column or raise QueryError."""
        idx = self.try_resolve(col)
        if idx is None:
            raise QueryError("Unknown column: %s" % col.text)
        return idx

    def has_table(self, qual):
        q = qual.lower()
        return any(q in (a, t) for a, t in self.tables)

    def try_resolve(self, col, strict=True):
        qual = col.qual.lower() if col.qual else None

        def matches(exact):
            res = []
            for i, (alias, tname, cname) in enumerate(self.cols):
                if exact:
                    if cname != col.name:
                        continue
                elif cname.lower() != col.name.lower():
                    continue
                if qual is not None and qual != alias and qual != tname:
                    continue
                res.append(i)
            return res

        res = matches(True)
        if not res:
            res = matches(False)
        if len(res) > 1:
            if qual is None:
                raise QueryError("Ambiguous column reference: %s" % col.text)
            # same alias and table name used twice: prefer alias match
            res2 = [i for i in res if self.cols[i][0] == qual]
            if len(res2) == 1:
                return res2[0]
            raise QueryError("Ambiguous column reference: %s" % col.text)
        if not res:
            if strict and qual is not None and not any(
                    qual in (a, t) for a, t in self.tables):
                raise QueryError("Unknown table or alias: %s" % col.qual)
            return None
        return res[0]


def children(e):
    if isinstance(e, WindowFunc):
        out = window_children(e)
        if e.filter is not None:
            out.append(e.filter)
        return out
    out = []
    for f in e._fields:
        v = getattr(e, f)
        if v is None:
            continue
        if isinstance(v, list):
            out.extend(x for x in v if x is not None)
        else:
            out.append(v)
    return out


def walk(expr):
    """Yield expr and its sub-expressions (not descending into subqueries)."""
    yield expr
    for c in children(expr):
        yield from walk(c)


def window_children(w):
    out = []
    if w.arg is not None:
        out.append(w.arg)
    out.extend(w.partition)
    out.extend(o.expr for o in w.order)
    return out


def contains_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def has_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


def substitute_aliases(expr, aliases, schema, prefer_alias):
    """Replace unqualified column refs matching a SELECT alias."""
    def sub(e):
        if isinstance(e, Col):
            if e.qual is None and e.name.lower() in aliases:
                if prefer_alias or schema.try_resolve(e) is None:
                    return aliases[e.name.lower()]
            return e
        if isinstance(e, (Agg, WindowFunc)) or not e._fields:
            return e
        n = copy.copy(e)
        for f in e._fields:
            v = getattr(e, f)
            if isinstance(v, list):
                setattr(n, f, [sub(x) if x is not None else None for x in v])
            elif v is not None:
                setattr(n, f, sub(v))
        return n
    return sub(expr)


class Scope:
    """An outer query row visible to a (correlated) subquery."""
    __slots__ = ("schema", "row", "parent", "used", "refs")

    def __init__(self, schema, row, parent):
        self.schema = schema
        self.row = row
        self.parent = parent
        self.used = False
        # outer columns read through this scope: (relative depth, index)
        self.refs = set()

    def mark(self, depth, idx):
        """Record a read of the column `idx` located `depth` scopes up
        (1 = this scope)."""
        t = self
        for k in range(depth):
            t.used = True
            t.refs.add((depth - k, idx))
            t = t.parent

    def values(self, refs):
        out = []
        for depth, idx in refs:
            t = self
            for _ in range(depth - 1):
                t = t.parent
            out.append(None if t.row is None else hash_key(t.row[idx]))
        return tuple(out)


def _num_operand(v, e):
    n = to_number(v)
    if n is None:
        raise QueryError("Arithmetic requires numeric values: %s" % e.text)
    return n


def arith(op, l, r, e):
    if op == "||":
        if l is None or r is None:
            return None
        return format_value(l) + format_value(r)
    if l is None or r is None:
        return None
    l = _num_operand(l, e)
    r = _num_operand(r, e)
    if op == "+":
        return l + r
    if op == "-":
        return l - r
    if op == "*":
        return l * r
    if r == 0:
        return None
    if op == "/":
        if isinstance(l, int) and isinstance(r, int) and l % r == 0:
            return l // r
        with decimal.localcontext() as ctx:
            ctx.prec = 15
            q = Decimal(l) / Decimal(r)
            q = +q
        return normalize_decimal(q)
    # modulo, sign follows the dividend
    if isinstance(l, int) and isinstance(r, int):
        m = abs(l) % abs(r)
        return -m if l < 0 else m
    m = Decimal(abs(l)) % Decimal(abs(r))
    return -m if l < 0 else m


class Evaluator:
    def __init__(self, schema, ctx=None, cte_scope=None, outer=None):
        self.schema = schema
        self.ctx = ctx
        self.cte_scope = cte_scope
        self.outer = outer
        self.col_cache = {}
        self.outer_cache = {}
        self.like_cache = {}
        self.cur_win = None
        self.has_derived = False

    def check_col(self, col):
        """Resolve a column locally or in an enclosing query; raise if unknown."""
        key = id(col)
        if key in self.col_cache or key in self.outer_cache:
            return
        idx = self.schema.try_resolve(col, strict=False)
        if idx is not None:
            self.col_cache[key] = idx
            return
        depth = 1
        sc = self.outer
        while sc is not None:
            idx = sc.schema.try_resolve(col, strict=False)
            if idx is not None:
                self.outer_cache[key] = (depth, idx)
                self.outer.mark(depth, idx)
                return
            sc = sc.parent
            depth += 1
        self.unknown_col(col)

    def unknown_col(self, col):
        qual = col.qual
        if self.outer is not None:
            known = self.schema.has_table(qual) if qual else True
            sc = self.outer
            while qual and sc is not None and not known:
                known = sc.schema.has_table(qual)
                sc = sc.parent
            if not known:
                raise SubqueryError(
                    "INVALID_SUBQUERY_REFERENCE",
                    "Unknown table or alias in subquery: %s" % qual)
            raise SubqueryError(
                "CORRELATED_SUBQUERY_ERROR",
                "Column %s cannot be resolved in the subquery or any outer query"
                % col.text)
        if qual is not None and not self.schema.has_table(qual):
            if self.has_derived:
                raise SubqueryError(
                    "INVALID_SUBQUERY_REFERENCE",
                    "Unknown table or alias: %s (derived table columns must be "
                    "referenced through the derived table alias)" % qual)
            raise QueryError("Unknown table or alias: %s" % qual)
        raise QueryError("Unknown column: %s" % col.text)

    def col_index(self, col):
        """Local column index, or None for an outer (correlated) reference."""
        self.check_col(col)
        return self.col_cache.get(id(col))

    def is_outer(self, col):
        return id(col) in self.outer_cache

    # -- subqueries ---------------------------------------------------------

    def run_sub(self, q, row, first_only=False):
        """Execute a subquery for the current row. Returns (columns, rows,
        correlated)."""
        key = (id(q), self.cte_scope.uid if self.cte_scope is not None else 0)
        hit = self.ctx.subq_cache.get(key)
        if hit is not None:
            return hit[0], hit[1], False
        scope = Scope(self.schema, row, self.outer)
        memo = self.ctx.corr_cache.get(key)
        if memo is not None:
            for refs, table in memo.items():
                try:
                    hit = table.get(scope.values(refs))
                except TypeError:
                    hit = None
                if hit is not None:
                    for depth, idx in refs:
                        scope.mark(depth, idx)
                    return hit[0], hit[1], True
        cols, rows = execute_query(q, self.ctx, self.cte_scope, scope,
                                   first_only)
        if not scope.used:
            self.ctx.subq_cache[key] = (cols, rows)
        else:
            refs = tuple(sorted(scope.refs))
            memo = self.ctx.corr_cache.setdefault(key, {})
            try:
                memo.setdefault(refs, {})[scope.values(refs)] = (cols, rows)
            except TypeError:
                pass
        return cols, rows, scope.used

    def sub_values(self, e, row):
        cols, rows, corr = self.run_sub(e.query, row)
        if len(cols) != 1:
            raise SubqueryError(
                "INVALID_SUBQUERY_REFERENCE",
                "Subquery must return exactly one column (got %d): %s"
                % (len(cols), e.text))
        return [r[0] for r in rows], rows, corr

    def eval_scalar_sub(self, e, row):
        cols, rows, corr = self.run_sub(e.query, row)
        if len(cols) != 1:
            raise SubqueryError(
                "SCALAR_SUBQUERY_MULTIPLE_ROWS" if len(rows) > 1 else
                "INVALID_SUBQUERY_REFERENCE",
                "Scalar subquery must return exactly one column (got %d): %s"
                % (len(cols), e.text))
        if len(rows) > 1:
            raise SubqueryError(
                "SCALAR_SUBQUERY_MULTIPLE_ROWS",
                "Scalar subquery returned %d rows: %s" % (len(rows), e.text))
        if not rows:
            return None
        v = rows[0][0]
        if corr and isinstance(v, Decimal) and v.is_finite() and \
                v == v.to_integral_value() and _is_avg_query(e.query):
            v = Decimal(format(v.quantize(Decimal(1)), "f") + ".0")
        return v

    def eval_in_sub(self, e, row, group):
        v = self.eval(e.item, row, group)
        vals, rows, corr = self.sub_values(e, row)
        if v is None:
            return None if vals else e.negated
        cache = self.ctx.in_cache
        entry = cache.get(id(rows))
        if entry is None or entry[0] is not rows:
            keys = set()
            saw_null = False
            for x in vals:
                if x is None:
                    saw_null = True
                else:
                    try:
                        keys.add(hash_key(x))
                    except TypeError:
                        pass
            entry = (rows, keys, saw_null)
            cache[id(rows)] = entry
        _, keys, saw_null = entry
        found = False
        try:
            found = hash_key(v) in keys
        except TypeError:
            found = False
        if not found:
            for x in vals:
                if compare_values(v, x) == 0:
                    found = True
                    break
        if found:
            return not e.negated
        if saw_null:
            return None
        return e.negated

    def eval_quant(self, e, row, group):
        v = self.eval(e.item, row, group)
        vals, _, _ = self.sub_values(e, row)
        results = [cmp_result(e.op, compare_values(v, x)) for x in vals]
        if e.quant == "ANY":
            if any(r is True for r in results):
                return True
            if any(r is None for r in results):
                return None
            return False
        if any(r is False for r in results):
            return False
        if any(r is None for r in results):
            return None
        return True

    # -- evaluation ---------------------------------------------------------

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            k = id(e)
            idx = self.col_cache.get(k)
            if idx is not None:
                if row is None:
                    return None
                return row[idx]
            o = self.outer_cache.get(k)
            if o is None:
                self.check_col(e)
                return self.eval(e, row, group)
            depth, idx = o
            sc = self.outer
            for _ in range(depth - 1):
                sc = sc.parent
            return None if sc.row is None else sc.row[idx]
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise QueryError("Aggregate not allowed here: %s" % e.text)
            return self.eval_agg(e, group)
        if isinstance(e, WindowFunc):
            if self.cur_win is None or id(e) not in self.cur_win:
                raise win_spec_error(
                    "Window function not allowed here: %s" % e.text)
            return self.cur_win[id(e)]
        if isinstance(e, Cmp):
            c = compare_values(self.eval(e.left, row, group),
                               self.eval(e.right, row, group))
            return cmp_result(e.op, c)
        if isinstance(e, Arith):
            return arith(e.op, self.eval(e.left, row, group),
                         self.eval(e.right, row, group), e)
        if isinstance(e, Neg):
            v = self.eval(e.item, row, group)
            if v is None:
                return None
            return -_num_operand(v, e)
        if isinstance(e, BoolOp):
            if e.op == "AND":
                result = True
                for it in e.items:
                    v = truth(self.eval(it, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for it in e.items:
                v = truth(self.eval(it, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.item, row, group))
            return None if v is None else (not v)
        if isinstance(e, Like):
            v = self.eval(e.item, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = format_value(p)
            rx = self.like_cache.get(p)
            if rx is None:
                rx = like_to_regex(p)
                self.like_cache[p] = rx
            r = rx.match(format_value(v)) is not None
            return (not r) if e.negated else r
        if isinstance(e, IsNull):
            v = self.eval(e.item, row, group)
            r = v is None
            return (not r) if e.negated else r
        if isinstance(e, InList):
            v = self.eval(e.item, row, group)
            if v is None:
                return None
            found = False
            saw_null = False
            for x in e.values:
                c = compare_values(v, self.eval(x, row, group))
                if c is None:
                    saw_null = True
                elif c == 0:
                    found = True
                    break
            if found:
                return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Between):
            v = self.eval(e.item, row, group)
            lo = compare_values(v, self.eval(e.low, row, group))
            hi = compare_values(v, self.eval(e.high, row, group))
            a = None if lo is None else lo >= 0
            b = None if hi is None else hi <= 0
            if a is False or b is False:
                r = False
            elif a is None or b is None:
                return None
            else:
                r = True
            return (not r) if e.negated else r
        if isinstance(e, Case):
            if e.operand is not None:
                v = self.eval(e.operand, row, group)
                for c, res in zip(e.conds, e.results):
                    if compare_values(v, self.eval(c, row, group)) == 0:
                        return self.eval(res, row, group)
            else:
                for c, res in zip(e.conds, e.results):
                    if truth(self.eval(c, row, group)) is True:
                        return self.eval(res, row, group)
            if e.else_ is not None:
                return self.eval(e.else_, row, group)
            return None
        if isinstance(e, Func):
            return eval_func(e, [self.eval(a, row, group) for a in e.args])
        if isinstance(e, ScalarSub):
            return self.eval_scalar_sub(e, row)
        if isinstance(e, Exists):
            _, rows, _ = self.run_sub(e.query, row, first_only=True)
            return bool(rows)
        if isinstance(e, InSub):
            return self.eval_in_sub(e, row, group)
        if isinstance(e, QuantCmp):
            return self.eval_quant(e, row, group)
        raise QueryError("Unsupported expression")

    def eval_agg(self, e, group):
        cache = group.agg_cache
        key = id(e)
        if key in cache:
            return cache[key]
        rows = group.rows
        if e.filter is not None:
            rows = [r for r in rows if truth(self.eval(e.filter, r)) is True]
        if e.arg is None:
            result = len(rows)
        else:
            vals = [self.eval(e.arg, r) for r in rows]
            vals = [v for v in vals if v is not None]
            if e.distinct:
                seen = set()
                uniq = []
                for v in vals:
                    k = hash_key(v)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(v)
                vals = uniq
            if e.func == "COUNT":
                result = len(vals)
            elif e.func == "SUM":
                if not vals:
                    result = None
                else:
                    total = 0
                    for v in vals:
                        n = to_number(v)
                        if n is None:
                            raise QueryError(
                                "SUM requires numeric values: %s" % e.text)
                        total = total + n
                    result = normalize_decimal(total)
            elif e.func == "AVG":
                acc = Accumulator("AVG", e.text)
                for v in vals:
                    acc.add(v)
                result = acc.result()
            else:
                if not vals:
                    result = None
                else:
                    keyf = functools.cmp_to_key(sort_compare)
                    result = (min if e.func == "MIN" else max)(vals, key=keyf)
        cache[key] = result
        return result


def _is_avg_query(q):
    return isinstance(q, Query) and len(q.select) == 1 and \
        isinstance(q.select[0], SelectItem) and \
        isinstance(q.select[0].expr, Agg) and q.select[0].expr.func == "AVG"


def cmp_result(op, c):
    if c is None:
        return None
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


def eval_func(e, args):
    f = e.func

    def nargs(*ns):
        if len(args) not in ns:
            raise QueryError("Wrong number of arguments for %s" % f)
    if f in ("COALESCE", "IFNULL"):
        if not args:
            raise QueryError("Wrong number of arguments for %s" % f)
        for a in args:
            if a is not None:
                return a
        return None
    if f == "NULLIF":
        nargs(2)
        return None if compare_values(args[0], args[1]) == 0 else args[0]
    if f == "ABS":
        nargs(1)
        return None if args[0] is None else abs(_num_operand(args[0], e))
    if f == "ROUND":
        nargs(1, 2)
        if args[0] is None:
            return None
        v = _num_operand(args[0], e)
        nd = 0
        if len(args) == 2:
            if args[1] is None:
                return None
            nd = int(_num_operand(args[1], e))
        if isinstance(v, int) and nd >= 0:
            return v
        r = Decimal(v).quantize(Decimal(1).scaleb(-nd), rounding=decimal.ROUND_HALF_UP) \
            if nd >= 0 else Decimal(v).quantize(Decimal(1).scaleb(-nd),
                                                rounding=decimal.ROUND_HALF_UP)
        return r
    if f in ("UPPER", "LOWER", "LENGTH"):
        nargs(1)
        if args[0] is None:
            return None
        sv = format_value(args[0])
        if f == "UPPER":
            return sv.upper()
        if f == "LOWER":
            return sv.lower()
        return len(sv)
    raise QueryError("Unsupported function: %s" % f)


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_number(v):
        return v != 0
    n = to_number(v)
    return bool(n) if n is not None else False


def hash_key(v):
    if isinstance(v, Decimal):
        v = v.normalize()
        if v == v.to_integral_value():
            return int(v)
    return v


_SKIP = object()


class Accumulator:
    """Incremental aggregate state for COUNT/SUM/AVG/MIN/MAX."""

    def __init__(self, func, text, star=False):
        self.func = func
        self.text = text
        self.star = star
        self.count = 0
        self.total = 0
        self.best = None
        self.keyf = functools.cmp_to_key(sort_compare)

    def add(self, v):
        if v is _SKIP:
            return
        if self.star:
            self.count += 1
            return
        if v is None:
            return
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            n = to_number(v)
            if n is None:
                raise QueryError("%s requires numeric values: %s" % (f, self.text))
            self.total = self.total + n
        elif f in ("MIN", "MAX"):
            if self.best is None:
                self.best = v
            else:
                c = sort_compare(v, self.best)
                if (f == "MIN" and c < 0) or (f == "MAX" and c > 0):
                    self.best = v

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if f == "SUM":
            return normalize_decimal(self.total)
        if f == "AVG":
            import decimal
            with decimal.localcontext() as ctx:
                ctx.prec = 15
                avg = Decimal(self.total) / Decimal(self.count)
                avg = +avg
            return normalize_decimal(avg)
        return self.best


def _window_key_cmp(a, b, descs):
    for i, d in enumerate(descs):
        x, y = a[i], b[i]
        # NULLs always sort after non-NULL values, regardless of direction
        if x is None or y is None:
            if x is None and y is None:
                continue
            return 1 if x is None else -1
        c = sort_compare(x, y)
        if c:
            return -c if d else c
    return 0


def compute_windows(wfuncs, contexts, ev):
    """Compute window function values. contexts is a list of (row, group).
    Returns a list (per context) of dicts {id(window): value}."""
    n = len(contexts)
    results = [dict() for _ in range(n)]
    order = list(range(n))  # working order, carried across windows
    for w in wfuncs:
        pvals = [tuple(ev.eval(p, r, g) for p in w.partition) for r, g in contexts]
        ovals = [tuple(ev.eval(o.expr, r, g) for o in w.order) for r, g in contexts]
        pdescs = [False] * len(w.partition)
        odescs = [o.desc for o in w.order]

        def cmp(i, j):
            c = _window_key_cmp(pvals[i], pvals[j], pdescs)
            if c:
                return c
            return _window_key_cmp(ovals[i], ovals[j], odescs)
        order.sort(key=functools.cmp_to_key(cmp))
        # split into partitions
        parts = []
        cur = []
        cur_key = None
        for i in order:
            k = tuple(hash_key(v) for v in pvals[i])
            if cur and k != cur_key:
                parts.append(cur)
                cur = []
            cur_key = k
            cur.append(i)
        if cur:
            parts.append(cur)
        for part in parts:
            vals = compute_partition(w, part, ovals, contexts, ev)
            for i, v in zip(part, vals):
                results[i][id(w)] = v
    return results


def compute_partition(w, part, ovals, contexts, ev):
    m = len(part)
    # peer groups
    okeys = [tuple(hash_key(v) for v in ovals[i]) for i in part]
    peer_start = [0] * m
    peer_end = [m] * m
    group_no = [0] * m
    if w.order:
        s = 0
        g = 0
        for j in range(1, m + 1):
            if j == m or okeys[j] != okeys[s]:
                for k in range(s, j):
                    peer_start[k] = s
                    peer_end[k] = j
                    group_no[k] = g
                g += 1
                s = j
    f = w.func
    if f == "ROW_NUMBER":
        return [j + 1 for j in range(m)]
    if f == "RANK":
        return [peer_start[j] + 1 for j in range(m)]
    if f == "DENSE_RANK":
        return [group_no[j] + 1 for j in range(m)]

    if w.arg is None:
        args = [None] * m
    else:
        args = [ev.eval(w.arg, *contexts[i]) for i in part]
    if w.filter is not None:
        for k, i in enumerate(part):
            if truth(ev.eval(w.filter, contexts[i][0])) is not True:
                args[k] = _SKIP

    frame = w.frame
    if frame is None:
        frame = Frame("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", None))

    range_vals = None
    if frame.mode == "RANGE" and (frame.start[1] is not None or
                                  frame.end[1] is not None):
        range_vals = []
        for i in part:
            v = ovals[i][0]
            if v is not None:
                nv = to_number(v)
                if nv is None:
                    raise frame_error(
                        "RANGE with offset requires a numeric ORDER BY column")
                v = nv
            range_vals.append(v)
    desc = bool(w.order) and w.order[0].desc

    def bound(j, b, is_start):
        kind, off = b
        if kind == "UNBOUNDED_PRECEDING":
            return 0
        if kind == "UNBOUNDED_FOLLOWING":
            return m
        if frame.mode == "ROWS":
            if kind == "CURRENT":
                pos = j
            elif kind == "PRECEDING":
                pos = j - off
            else:
                pos = j + off
            return pos if is_start else pos + 1
        # RANGE
        if kind == "CURRENT":
            return peer_start[j] if is_start else peer_end[j]
        v = range_vals[j]
        if v is None:
            # NULL rows: frame is the NULL peer group
            return peer_start[j] if is_start else peer_end[j]
        delta = off if kind == "FOLLOWING" else -off
        target = v - delta if desc else v + delta
        # rows are sorted ascending (or descending) with NULLs last
        if is_start:
            for k in range(m):
                x = range_vals[k]
                if x is None:
                    return k
                if (x <= target) if desc else (x >= target):
                    return k
            return m
        for k in range(m - 1, -1, -1):
            x = range_vals[k]
            if x is None:
                continue
            if (x >= target) if desc else (x <= target):
                return k + 1
        return 0

    star = w.arg is None
    out = []
    if frame.start[0] == "UNBOUNDED_PRECEDING":
        acc = Accumulator(f, w.text, star)
        pos = 0
        for j in range(m):
            e = max(0, min(m, bound(j, frame.end, False)))
            while pos < e:
                acc.add(args[pos])
                pos += 1
            if pos > e:  # non-monotonic end (shouldn't happen); recompute
                acc = Accumulator(f, w.text, star)
                for k in range(e):
                    acc.add(args[k])
                pos = e
            out.append(acc.result())
        return out
    for j in range(m):
        s = max(0, min(m, bound(j, frame.start, True)))
        e = max(0, min(m, bound(j, frame.end, False)))
        acc = Accumulator(f, w.text, star)
        for k in range(s, e):
            acc.add(args[k])
        out.append(acc.result())
    return out


class Group:
    __slots__ = ("rows", "agg_cache")

    def __init__(self, rows):
        self.rows = rows
        self.agg_cache = {}


def split_equi(on_expr):
    if isinstance(on_expr, Cmp) and on_expr.op == "=":
        return [on_expr]
    if isinstance(on_expr, BoolOp) and on_expr.op == "AND":
        res = []
        for it in on_expr.items:
            sub = split_equi(it)
            if sub is None:
                return None
            res.extend(sub)
        return res
    return None


def do_join(kind, left_rows, left_width, right_rows, right_width, schema, on,
            parent_ev=None):
    if parent_ev is not None:
        ev = Evaluator(schema, parent_ev.ctx, parent_ev.cte_scope, parent_ev.outer)
        ev.has_derived = parent_ev.has_derived
    else:
        ev = Evaluator(schema)
    if on is not None and contains_window(on):
        raise win_spec_error("Window functions are not allowed in JOIN conditions")
    if on is not None and has_agg(on):
        raise QueryError("Aggregates are not allowed in JOIN conditions")
    # validate column refs
    if on is not None:
        for e in walk(on):
            if isinstance(e, Col):
                ev.check_col(e)

    # try hash join
    pairs = None
    eqs = split_equi(on) if on is not None else None
    if eqs:
        pairs = []
        for c in eqs:
            if not (isinstance(c.left, Col) and isinstance(c.right, Col)):
                pairs = None
                break
            li, ri = ev.col_index(c.left), ev.col_index(c.right)
            if li is None or ri is None:
                pairs = None
                break
            if li < left_width <= ri:
                pairs.append((li, ri - left_width))
            elif ri < left_width <= li:
                pairs.append((ri, li - left_width))
            else:
                pairs = None
                break

    null_left = (None,) * left_width
    null_right = (None,) * right_width
    out = []
    right_matched = [False] * len(right_rows)

    if pairs:
        index = {}
        for j, r in enumerate(right_rows):
            k = tuple(hash_key(r[ri]) for _, ri in pairs)
            if any(x is None for x in k):
                continue
            index.setdefault(k, []).append(j)
        for l in left_rows:
            k = tuple(hash_key(l[li]) for li, _ in pairs)
            matches = [] if any(x is None for x in k) else index.get(k, [])
            # verify with full comparison semantics (handles str/num mixes)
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
                combined = l + r
                if on is None or truth(ev.eval(on, combined)) is True:
                    matched = True
                    right_matched[j] = True
                    out.append(combined)
            if not matched and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + r)
    return out


class Context:
    """Per-statement execution state: data tables and caches."""

    def __init__(self, data_dir, sharded=None):
        tables = discover_tables(data_dir) if data_dir is not None else {}
        shard_names = set()
        for sname, pattern in (sharded or []):
            # Sharded definitions take precedence over discovered tables.
            for k in [k for k in tables if k.lower() == sname.lower()]:
                del tables[k]
            tables[sname] = discover_shards(pattern)
            shard_names.add(sname)
        lower_map = {}
        for k in sorted(tables, key=lambda k: k not in shard_names):
            lower_map.setdefault(k.lower(), k)
        self.tables = tables
        self.shard_names = shard_names
        self.lower_map = lower_map
        self.table_cache = {}
        self.subq_cache = {}
        self.corr_cache = {}
        self.derived_cache = {}
        self.in_cache = {}

    def find_table(self, name):
        if name in self.tables:
            return name
        alt = self.lower_map.get(name.lower())
        if alt is None:
            alt = self.lower_map.get(name.replace(" ", "").lower())
        return alt

    def load(self, name):
        if name not in self.table_cache:
            self.table_cache[name] = load_table(self.tables[name], name,
                                                name in self.shard_names)
        return self.table_cache[name]


_scope_ids = itertools.count(1)


class CteBinding:
    def __init__(self, name, columns, query, scope):
        self.name = name
        self.columns = columns
        self.query = query
        self.scope = scope  # CteScope the CTE is defined in
        self.recursive = False
        self.result = None
        self.state = None


class CteScope:
    def __init__(self, parent, hidden=()):
        self.uid = next(_scope_ids)
        self.parent = parent
        self.defs = {}
        self.hidden = set(hidden)

    def lookup(self, name):
        low = name.lower()
        sc = self
        hidden = set()
        while sc is not None:
            hidden |= sc.hidden
            b = sc.defs.get(low)
            if b is not None and b not in hidden:
                return b
            sc = sc.parent
        return None

    def any_defs(self):
        sc = self
        while sc is not None:
            if sc.defs:
                return True
            sc = sc.parent
        return False


def query_exprs(q):
    if isinstance(q, Compound):
        return [o.expr for o in q.order_by]
    out = [it.expr for it in q.select if isinstance(it, SelectItem)]
    out += [j.on for j in q.joins if j.on is not None]
    out += [q.where, q.having] + list(q.group_by) + [o.expr for o in q.order_by]
    return [e for e in out if e is not None]


def table_refs(q, acc=None):
    """Set of lower-cased table names referenced anywhere in a query."""
    acc = set() if acc is None else acc
    for d in q.ctes:
        table_refs(d.query, acc)
    if isinstance(q, Compound):
        for p in q.parts:
            table_refs(p, acc)
    else:
        refs = ([q.table] if q.table is not None else []) + [j.table for j in q.joins]
        for r in refs:
            if r.subquery is not None:
                table_refs(r.subquery, acc)
            else:
                acc.add(r.name.lower())
    for e in query_exprs(q):
        for sub in walk(e):
            if isinstance(sub, (ScalarSub, Exists, InSub, QuantCmp)):
                table_refs(sub.query, acc)
    return acc


def make_with_scope(q, ctx, parent):
    scope = CteScope(parent)
    for d in q.ctes:
        scope.defs[d.name.lower()] = CteBinding(d.name, d.columns, d.query, scope)
    refs = {d.name.lower(): table_refs(d.query) for d in q.ctes}
    graph = {}
    for d in q.ctes:
        low = d.name.lower()
        b = scope.defs[low]
        deps = set(r for r in refs[low] if r in scope.defs and r != low)
        if low in refs[low]:
            if q.recursive:
                b.recursive = True
            elif ctx.find_table(d.name) is None and \
                    (parent is None or parent.lookup(low) is None):
                raise CteError(
                    "CYCLIC_REFERENCE",
                    "CTE %s references itself; use WITH RECURSIVE" % d.name)
        graph[low] = deps
    # cycle detection between sibling CTEs
    state = {}

    def visit(n, path):
        st = state.get(n)
        if st == 1:
            cyc = path[path.index(n):] + [n]
            raise CteError("CYCLIC_REFERENCE",
                           "Cyclic reference between CTEs: %s"
                           % " -> ".join(scope.defs[c].name for c in cyc))
        if st == 2:
            return
        state[n] = 1
        for m in sorted(graph[n]):
            visit(m, path + [n])
        state[n] = 2
    for d in q.ctes:
        visit(d.name.lower(), [])
    return scope


def rename_columns(cols, names, what):
    if names is None:
        return list(cols)
    if len(names) != len(cols):
        raise CteError("INVALID_CTE_SYNTAX",
                       "%s has %d columns but %d column names were specified"
                       % (what, len(cols), len(names)))
    return list(names)


def materialize(b, ctx):
    if b.result is not None:
        return b.result
    if b.state == "running":
        raise CteError("CYCLIC_REFERENCE",
                       "Cyclic reference involving CTE %s" % b.name)
    b.state = "running"
    if b.recursive:
        b.result = run_recursive(b, ctx)
    else:
        view = CteScope(b.scope, hidden={b})
        cols, rows = execute_query(b.query, ctx, view, None)
        b.result = (rename_columns(cols, b.columns, "CTE %s" % b.name), rows)
    b.state = "done"
    return b.result


def run_recursive(b, ctx):
    q = b.query
    low = b.name.lower()
    if not isinstance(q, Compound) or not q.ops or \
            any(op != "UNION" for op, _ in q.ops):
        raise CteError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s must have the form "
                       "<anchor> UNION [ALL] <recursive member>" % b.name)
    if q.order_by or q.limit is not None or q.offset is not None:
        raise CteError("INVALID_CTE_SYNTAX",
                       "ORDER BY/LIMIT not allowed in recursive CTE %s" % b.name)
    anchors = [p for p in q.parts if low not in table_refs(p)]
    recs = [p for p in q.parts if low in table_refs(p)]
    if not anchors or anchors[0] is not q.parts[0]:
        raise CteError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s requires a non-recursive anchor member "
                       "before UNION" % b.name)
    union_all = all(a for _, a in q.ops)
    base = b.scope
    if q.ctes:
        base = make_with_scope(q, ctx, base)
    view = CteScope(base, hidden={b})
    columns = None
    result = []
    seen = set()

    def add_rows(rows, width_cols, out):
        for r in rows:
            if len(r) != len(columns):
                raise CteError(
                    "INVALID_CTE_SYNTAX",
                    "Members of recursive CTE %s have different numbers of "
                    "columns" % b.name)
            if not union_all:
                k = tuple(hash_key(v) for v in r)
                if k in seen:
                    continue
                seen.add(k)
            out.append(r)

    for p in anchors:
        cols, rows = execute_query(p, ctx, view, None)
        if columns is None:
            columns = rename_columns(cols, b.columns, "CTE %s" % b.name)
        if len(cols) != len(columns):
            raise CteError("INVALID_CTE_SYNTAX",
                           "Members of recursive CTE %s have different numbers "
                           "of columns" % b.name)
        add_rows(rows, cols, result)
    working = list(result)
    iteration = 0
    while working:
        iteration += 1
        if iteration > MAX_RECURSION:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE %s exceeded the maximum recursion "
                           "depth of %d" % (b.name, MAX_RECURSION))
        wscope = CteScope(base, hidden={b})
        wb = CteBinding(b.name, columns, None, wscope)
        wb.result = (columns, working)
        wb.state = "done"
        wscope.defs[low] = wb
        new = []
        for p in recs:
            cols, rows = execute_query(p, ctx, wscope, None)
            if len(cols) != len(columns):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Members of recursive CTE %s have different "
                               "numbers of columns" % b.name)
            add_rows(rows, cols, new)
        result.extend(new)
        if len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE %s produced too many rows" % b.name)
        working = new
    return columns, result


def execute_query(q, ctx, cte_scope=None, outer=None, first_only=False):
    """first_only: the caller only needs to know whether any row exists."""
    if q.ctes:
        cte_scope = make_with_scope(q, ctx, cte_scope)
    if isinstance(q, Compound):
        return execute_compound(q, ctx, cte_scope, outer)
    return execute_select(q, ctx, cte_scope, outer, first_only)


def execute_compound(q, ctx, cte_scope, outer):
    columns, rows = execute_query(q.parts[0], ctx, cte_scope, outer)
    rows = list(rows)
    for (op, all_), part in zip(q.ops, q.parts[1:]):
        cols2, rows2 = execute_query(part, ctx, cte_scope, outer)
        if len(cols2) != len(columns):
            raise QueryError("Each %s query must have the same number of "
                             "columns" % op)
        key = lambda r: tuple(hash_key(v) for v in r)
        if op == "UNION":
            rows = rows + list(rows2)
            if not all_:
                rows = dedupe_rows(rows)
        elif op == "INTERSECT":
            counts = {}
            for r in rows2:
                counts[key(r)] = counts.get(key(r), 0) + 1
            out = []
            for r in rows:
                k = key(r)
                if counts.get(k, 0) > 0:
                    out.append(r)
                    if all_:
                        counts[k] -= 1
            rows = out if all_ else dedupe_rows(out)
        else:  # EXCEPT
            counts = {}
            for r in rows2:
                counts[key(r)] = counts.get(key(r), 0) + 1
            out = []
            for r in rows:
                k = key(r)
                if counts.get(k, 0) > 0:
                    if all_:
                        counts[k] -= 1
                    continue
                out.append(r)
            rows = out if all_ else dedupe_rows(out)
    if q.order_by:
        schema = Schema()
        schema.add_table(None, "", columns)
        ev = Evaluator(schema, ctx, cte_scope, outer)
        keyed = []
        exprs = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, int):
                if e.value < 1 or e.value > len(columns):
                    raise QueryError("ORDER BY position %d is out of range"
                                     % e.value)
                c = Col(None, columns[e.value - 1], columns[e.value - 1])
                ev.col_cache[id(c)] = e.value - 1
                e = c
            else:
                for sub in walk(e):
                    if isinstance(sub, Col):
                        ev.check_col(sub)
            exprs.append((e, oi.desc))
        for r in rows:
            keyed.append((r, tuple(ev.eval(e, r) for e, _ in exprs)))
        descs = [d for _, d in exprs]

        def cmp(a, b):
            for i, d in enumerate(descs):
                c = sort_compare(a[1][i], b[1][i], nulls_last=True)
                if c:
                    return -c if d else c
            return 0
        keyed.sort(key=functools.cmp_to_key(cmp))
        rows = [r for r, _ in keyed]
    if q.offset:
        rows = rows[q.offset:]
    if q.limit is not None:
        rows = rows[:q.limit]
    return columns, rows


def dedupe_rows(rows):
    seen = set()
    out = []
    for r in rows:
        k = tuple(hash_key(v) for v in r)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def resolve_table(ref, ctx, cte_scope, outer):
    """Return (header, rows) for a FROM item."""
    if ref.subquery is not None:
        key = (id(ref.subquery), cte_scope.uid if cte_scope is not None else 0)
        hit = ctx.derived_cache.get(key) if outer is None else None
        if hit is None:
            cols, rows = execute_query(ref.subquery, ctx, cte_scope, outer)
            if ref.columns is not None:
                if len(ref.columns) != len(cols):
                    raise SubqueryError(
                        "INVALID_SUBQUERY_REFERENCE",
                        "Derived table %s has %d columns but %d column names "
                        "were specified" % (ref.alias, len(cols), len(ref.columns)))
                cols = list(ref.columns)
            hit = (cols, rows)
            if outer is None:
                ctx.derived_cache[key] = hit
        return hit
    if cte_scope is not None and "." not in ref.name:
        b = cte_scope.lookup(ref.name)
        if b is not None:
            return materialize(b, ctx)
    name = ctx.find_table(ref.name)
    if name is None:
        if cte_scope is not None and cte_scope.any_defs():
            raise CteError("CTE_NOT_FOUND",
                           "Unknown table or CTE: %s" % ref.name)
        raise QueryError("Unknown table: %s" % ref.name)
    if ref.columns is not None:
        h, r = ctx.load(name)
        return rename_columns(h, ref.columns, "Table %s" % ref.name), r
    return ctx.load(name)


def execute(query, data_dir, sharded=None):
    return execute_query(query, Context(data_dir, sharded), None, None)


def execute_select(query, ctx, cte_scope, outer, first_only=False):
    schema = Schema()
    has_derived = False
    if query.table is None:
        rows = [()]
    else:
        header, rows = resolve_table(query.table, ctx, cte_scope, outer)
        has_derived = query.table.subquery is not None
        schema.add_table(query.table.alias, query.table.name, header)
        seen_aliases = {(query.table.alias or query.table.name).lower()}
        for j in query.joins:
            jheader, jrows = resolve_table(j.table, ctx, cte_scope, outer)
            has_derived = has_derived or j.table.subquery is not None
            a = (j.table.alias or j.table.name).lower()
            if a in seen_aliases:
                raise QueryError("Duplicate table alias: %s"
                                 % (j.table.alias or j.table.name))
            seen_aliases.add(a)
            left_width = len(schema.cols)
            schema.add_table(j.table.alias, j.table.name, jheader)
            pev = Evaluator(schema, ctx, cte_scope, outer)
            pev.has_derived = has_derived
            rows = do_join(j.kind, rows, left_width, jrows, len(jheader), schema,
                           j.on, pev)

    ev = Evaluator(schema, ctx, cte_scope, outer)
    ev.has_derived = has_derived

    # WHERE
    if query.where is not None:
        if contains_window(query.where):
            raise win_spec_error("Window functions are not allowed in WHERE")
        if has_agg(query.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        for e in walk(query.where):
            if isinstance(e, Col):
                ev.check_col(e)
        if first_only and not query.group_by and query.having is None and \
                not query.offset and query.limit != 0 and not any(
                    isinstance(it, SelectItem) and (has_agg(it.expr) or
                                                    contains_window(it.expr))
                    for it in query.select):
            for r in rows:
                if truth(ev.eval(query.where, r)) is True:
                    rows = [r]
                    break
            else:
                rows = []
        else:
            rows = [r for r in rows if truth(ev.eval(query.where, r)) is True]

    # Expand SELECT list
    items = []  # (expr, name)
    for it in query.select:
        if isinstance(it, Star):
            found = False
            q = it.qual.lower() if it.qual else None
            for i, (alias, tn, cname) in enumerate(schema.cols):
                if q is None or q in (alias, tn):
                    found = True
                    c = Col(None, cname, cname)
                    ev.col_cache[id(c)] = i
                    items.append((c, cname))
            if not found and (q is None or any(
                    q in (a, t) for a, t in schema.tables)):
                found = True  # table(s) with no columns (e.g. empty shard set)
            if not found:
                raise QueryError("Unknown table or alias: %s" % it.qual)
        else:
            e = it.expr
            if it.alias is not None:
                name = it.alias
            elif isinstance(e, Col):
                name = e.name
            else:
                name = e.text
            items.append((e, name))

    for e, _ in items:
        for sub in walk(e):
            if isinstance(sub, Agg):
                for s2 in walk(sub.arg) if sub.arg is not None else []:
                    if isinstance(s2, Agg):
                        raise QueryError("Nested aggregates are not allowed")
            if isinstance(sub, Col):
                ev.check_col(sub)

    aliases = {}
    for it in query.select:
        if isinstance(it, SelectItem) and it.alias is not None:
            aliases.setdefault(it.alias.lower(), it.expr)

    having = None
    if query.having is not None:
        having = substitute_aliases(query.having, aliases, schema, False)
        if contains_window(having):
            raise win_spec_error("Window functions are not allowed in HAVING")

    # ORDER BY expressions
    order_exprs = []
    for oi in query.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            pos = e.value
            if pos < 1 or pos > len(items):
                raise QueryError("ORDER BY position %d is out of range" % pos)
            order_exprs.append((items[pos - 1][0], oi.desc))
            continue
        e = substitute_aliases(e, aliases, schema, True)
        order_exprs.append((e, oi.desc))

    group_exprs = [substitute_aliases(g, aliases, schema, False)
                   for g in query.group_by]
    for g in group_exprs:
        if contains_window(g):
            raise win_spec_error("Window functions are not allowed in GROUP BY")
        if has_agg(g):
            raise QueryError("Aggregates are not allowed in GROUP BY")
        for sub in walk(g):
            if isinstance(sub, Col):
                ev.check_col(sub)

    is_agg = bool(group_exprs) or having is not None or \
        any(has_agg(e) for e, _ in items) or \
        any(has_agg(e) for e, _ in order_exprs)

    wfuncs = []
    for e in [e for e, _ in items] + [e for e, _ in order_exprs]:
        for sub in walk(e):
            if isinstance(sub, WindowFunc) and \
                    all(sub is not w for w in wfuncs):
                if not is_agg and any(isinstance(x, Agg) for x in walk(sub)):
                    raise win_spec_error(
                        "Aggregate inside window function requires grouping")
                wfuncs.append(sub)

    contexts = []  # list of (row, group)
    results = []  # list of (values tuple, sort keys)
    if is_agg:
        group_cols = set()
        group_texts = set()
        for g in group_exprs:
            if isinstance(g, Col) and not ev.is_outer(g):
                group_cols.add(ev.col_index(g))
            group_texts.add(g.text.lower())

        def check_grouped(expr, where):
            def visit(e):
                if isinstance(e, Agg):
                    return
                if e.text.lower() in group_texts and not isinstance(e, Lit):
                    return
                if isinstance(e, Col):
                    if ev.is_outer(e):
                        return
                    if ev.col_index(e) not in group_cols:
                        raise QueryError(
                            "Column %s must appear in the GROUP BY clause or be "
                            "used in an aggregate function (%s)" % (e.text, where))
                    return
                for child in direct_children(e):
                    visit(child)
            visit(expr)

        for e, _ in items:
            check_grouped(e, "SELECT")
        if having is not None:
            for sub in walk(having):
                if isinstance(sub, Col):
                    ev.check_col(sub)
            check_grouped(having, "HAVING")
        for e, _ in order_exprs:
            for sub in walk(e):
                if isinstance(sub, Col):
                    ev.check_col(sub)
            check_grouped(e, "ORDER BY")

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                k = tuple(hash_key(ev.eval(g, r)) for g in group_exprs)
                if k not in groups:
                    groups[k] = []
                    order.append(k)
                groups[k].append(r)
            keyf = functools.cmp_to_key(
                lambda a, b: tuple_compare(a, b))
            order.sort(key=keyf)
            group_list = [groups[k] for k in order]
        else:
            group_list = [rows]

        for grows in group_list:
            g = Group(grows)
            rep = grows[0] if grows else None
            if having is not None:
                if truth(ev.eval(having, rep, g)) is not True:
                    continue
            contexts.append((rep, g))
    else:
        for e, _ in order_exprs:
            for sub in walk(e):
                if isinstance(sub, Col):
                    ev.check_col(sub)
        contexts = [(r, None) for r in rows]

    win_vals = compute_windows(wfuncs, contexts, ev) if wfuncs else None
    for ci, (r, g) in enumerate(contexts):
        if win_vals is not None:
            ev.cur_win = win_vals[ci]
        vals = tuple(ev.eval(e, r, g) for e, _ in items)
        keys = tuple(ev.eval(e, r, g) for e, _ in order_exprs)
        results.append((vals, keys))
    ev.cur_win = None

    if query.distinct:
        seen = set()
        uniq = []
        for vals, keys in results:
            k = tuple(hash_key(v) for v in vals)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((vals, keys))
        results = uniq

    if order_exprs:
        descs = [d for _, d in order_exprs]

        def cmp(a, b):
            for i, d in enumerate(descs):
                c = sort_compare(a[1][i], b[1][i], nulls_last=True)
                if c:
                    return -c if d else c
            return 0
        results.sort(key=functools.cmp_to_key(cmp))

    out_rows = [vals for vals, _ in results]
    if query.offset:
        out_rows = out_rows[query.offset:]
    if query.limit is not None:
        out_rows = out_rows[:query.limit]
    return [name for _, name in items], out_rows


def tuple_compare(a, b):
    for x, y in zip(a, b):
        c = sort_compare(x, y)
        if c:
            return c
    return 0


def direct_children(e):
    return children(e)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(columns, rows):
    def cell(s):
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    str_rows = [[cell(format_value(v)) for v in r] for r in rows]
    heads = [cell(c) for c in columns]
    widths = [len(h) for h in heads]
    for r in str_rows:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    widths = [max(w, 1) for w in widths]
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(heads)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in str_rows:
        lines.append("| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, columns, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(columns)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")

    try:
        sharded = []
        for spec in args.sharded:
            tname, sep, pattern = spec.partition("=")
            tname = tname.strip()
            if not sep or not tname or not pattern:
                raise QueryError("Invalid --sharded value (expected TABLE=GLOB): %s"
                                 % spec)
            sharded.append((tname, pattern))
        if args.data is not None and not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        columns, rows = execute_query(query, Context(args.data, sharded))
        if args.out:
            write_csv(args.out, columns, rows)
        if columns:
            sys.stdout.write(to_markdown(columns, rows) + "\n")
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return e.exit_code
    except OSError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    if "pyarrow" in sys.modules:
        # Avoid occasional hangs in pyarrow's thread-pool teardown at exit.
        os._exit(_rc)
    sys.exit(_rc)
