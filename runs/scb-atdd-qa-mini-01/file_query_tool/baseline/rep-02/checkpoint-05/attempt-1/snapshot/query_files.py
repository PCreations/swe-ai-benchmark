#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files.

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


class SqlError(Exception):
    pass


class WindowError(SqlError):
    """Errors related to window functions (exit code 3, group WINDOW_ERROR)."""
    group = "WINDOW_ERROR"
    code = 3

    def __init__(self, kind, msg):
        SqlError.__init__(self, msg)
        self.kind = kind  # INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR


class CteError(SqlError):
    """Errors related to CTEs (exit code 4, group CTE_ERROR)."""
    group = "CTE_ERROR"
    code = 4

    def __init__(self, kind, msg):
        SqlError.__init__(self, msg)
        self.kind = kind  # INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND, CYCLIC_REFERENCE


class SubqueryError(SqlError):
    """Errors related to subqueries (exit code 5, group SUBQUERY_ERROR)."""
    group = "SUBQUERY_ERROR"
    code = 5

    def __init__(self, kind, msg):
        SqlError.__init__(self, msg)
        self.kind = kind  # SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE, CORRELATED_SUBQUERY_ERROR


GROUPED_ERRORS = (WindowError, CteError, SubqueryError)
MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "ALL", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "CROSS", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER",
    "ASC", "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "BETWEEN", "TRUE", "FALSE", "NULLS", "FIRST", "LAST", "UNION",
    "WITH", "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
}

AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
# name -> (min args, max args or None)
SCALAR_FUNCS = {"COALESCE": (1, None), "NULLIF": (2, 2), "ABS": (1, 1),
                "UPPER": (1, 1), "LOWER": (1, 1), "LENGTH": (1, 1), "ROUND": (1, 2)}


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # IDENT, QIDENT, STRING, NUMBER, OP, EOF
        self.value = value
        self.start = start
        self.end = end

    def is_kw(self, *kws):
        return self.kind == "IDENT" and self.value.upper() in kws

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
                raise SqlError("Unterminated comment")
            i = j + 2
            continue
        start = i
        if c == "'":
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise SqlError("Unterminated string literal")
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            toks.append(Tok("STRING", "".join(buf), start, i))
            continue
        if c in "\"`[":
            close = {'"': '"', "`": "`", "[": "]"}[c]
            i += 1
            buf = []
            while True:
                if i >= n:
                    raise SqlError("Unterminated quoted identifier")
                if sql[i] == close:
                    if close != "]" and i + 1 < n and sql[i + 1] == close:
                        buf.append(close)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            toks.append(Tok("QIDENT", "".join(buf), start, i))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = re.compile(r"\d*\.?\d+(?:[eE][+-]?\d+)?|\d+\.").match(sql, i)
            i = m.end()
            toks.append(Tok("NUMBER", m.group(0), start, i))
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            i = m.end()
            toks.append(Tok("IDENT", m.group(0), start, i))
            continue
        two = sql[i:i + 2]
        if two in ("<=", ">=", "!=", "<>", "==", "||"):
            toks.append(Tok("OP", {"<>": "!=", "==": "="}.get(two, two), start, i + 2))
            i += 2
            continue
        if c in "=<>(),.*+-/;%":
            toks.append(Tok("OP", c, start, i + 1))
            i += 1
            continue
        raise SqlError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok("EOF", None, n, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node:
    text = None


class Col(Node):
    def __init__(self, qual, name):
        self.qual = qual
        self.name = name
        self.idx = None
        self.path = ()
        self.outer = 0  # 0: current query; k: k-th enclosing query

    def key(self):
        return ("col", self.outer, self.idx if self.idx is not None else (self.qual, self.name), tuple(self.path))


class Lit(Node):
    def __init__(self, value):
        self.value = value

    def key(self):
        return ("lit", type(self.value).__name__, self.value)


class Agg(Node):
    def __init__(self, func, arg, distinct, filt=None):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filt  # FILTER (WHERE ...) condition or None

    def key(self):
        return ("agg", self.func, self.distinct, self.arg.key() if self.arg else "*",
                self.filter.key() if self.filter is not None else None)


class SubqueryExpr(Node):
    """Scalar subquery: (SELECT ...)."""

    def __init__(self, query):
        self.query = query

    def key(self):
        return ("subq", id(self))


class Exists(Node):
    def __init__(self, query):
        self.query = query

    def key(self):
        return ("exists", id(self))


class InSubquery(Node):
    def __init__(self, expr, query, negated):
        self.expr = expr
        self.query = query
        self.negated = negated

    def key(self):
        return ("insub", self.negated, self.expr.key(), id(self))


class Func(Node):
    """Scalar function call (COALESCE, NULLIF, ...)."""

    def __init__(self, name, args):
        self.name = name
        self.args = args

    def key(self):
        return ("func", self.name, tuple(a.key() for a in self.args))


class Case(Node):
    def __init__(self, operand, whens, default):
        self.operand = operand
        self.whens = whens  # list of (cond, result)
        self.default = default

    def key(self):
        return ("case", self.operand.key() if self.operand is not None else None,
                tuple((c.key(), r.key()) for c, r in self.whens),
                self.default.key() if self.default is not None else None)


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
    def __init__(self, expr, pattern, negated):
        self.expr = expr
        self.pattern = pattern
        self.negated = negated
        self._cache = {}

    def key(self):
        return ("like", self.negated, self.expr.key(), self.pattern.key())


class IsNull(Node):
    def __init__(self, expr, negated):
        self.expr = expr
        self.negated = negated

    def key(self):
        return ("isnull", self.negated, self.expr.key())


class InList(Node):
    def __init__(self, expr, items, negated):
        self.expr = expr
        self.items = items
        self.negated = negated

    def key(self):
        return ("in", self.negated, self.expr.key(), tuple(i.key() for i in self.items))


class Between(Node):
    def __init__(self, expr, lo, hi, negated):
        self.expr = expr
        self.lo = lo
        self.hi = hi
        self.negated = negated

    def key(self):
        return ("between", self.negated, self.expr.key(), self.lo.key(), self.hi.key())


class Window(Node):
    """A window function call: func(arg) OVER (PARTITION BY .. ORDER BY .. frame)."""

    def __init__(self, func, arg, partition, order, frame):
        self.func = func
        self.arg = arg  # None for '*' or ranking functions
        self.partition = partition  # list of exprs
        self.order = order  # list of (expr, desc, nulls_first)
        self.frame = frame  # None or (mode, (start_kind, n), (end_kind, n))

    def key(self):
        return ("win", self.func, self.arg.key() if self.arg else "*",
                tuple(p.key() for p in self.partition),
                tuple((e.key(), d, nf) for e, d, nf in self.order), self.frame)


def children(node):
    if isinstance(node, Window):
        out = [node.arg] if node.arg is not None else []
        return out + list(node.partition) + [e for e, _, _ in node.order]
    if isinstance(node, Agg):
        out = [node.arg] if node.arg is not None else []
        return out + ([node.filter] if node.filter is not None else [])
    if isinstance(node, InSubquery):
        return [node.expr]
    if isinstance(node, Func):
        return list(node.args)
    if isinstance(node, Case):
        out = [node.operand] if node.operand is not None else []
        for c, r in node.whens:
            out += [c, r]
        return out + ([node.default] if node.default is not None else [])
    if isinstance(node, BinOp):
        return [node.left, node.right]
    if isinstance(node, Unary):
        return [node.operand]
    if isinstance(node, Like):
        return [node.expr, node.pattern]
    if isinstance(node, IsNull):
        return [node.expr]
    if isinstance(node, InList):
        return [node.expr] + list(node.items)
    if isinstance(node, Between):
        return [node.expr, node.lo, node.hi]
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


class SelectItem:
    def __init__(self, expr=None, alias=None, star=False, star_qual=None):
        self.expr = expr
        self.alias = alias
        self.star = star
        self.star_qual = star_qual


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # derived table statement


class Join:
    def __init__(self, kind, table, on):
        self.kind = kind  # INNER, LEFT, RIGHT, FULL, CROSS
        self.table = table
        self.on = on


class Query:
    def __init__(self):
        self.distinct = False
        self.items = []
        self.table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc, nulls_first or None)
        self.limit = None
        self.offset = None
        self.ctes = None  # list of CteDef
        self.recursive = False


class Compound:
    """SELECT ... UNION [ALL] SELECT ... [ORDER BY ...] [LIMIT ...]."""

    def __init__(self, parts, alls):
        self.parts = parts
        self.alls = alls  # alls[i] is True for UNION ALL between parts[i] and parts[i+1]
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = None
        self.recursive = False


class CteDef:
    def __init__(self, name, columns, query):
        self.name = name
        self.columns = columns
        self.query = query


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

CLAUSE_STOP = {"FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "OFFSET",
               "JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "ON", "UNION",
               "OUTER"}


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.pos = 0

    @property
    def tok(self):
        return self.toks[self.pos]

    def advance(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def at_op(self, op):
        return self.tok.kind == "OP" and self.tok.value == op

    def accept_op(self, op):
        if self.at_op(op):
            return self.advance()
        return None

    def expect_op(self, op):
        if not self.at_op(op):
            raise SqlError("Expected %r near %s" % (op, self.where_str()))
        return self.advance()

    def accept_kw(self, *kws):
        if self.tok.is_kw(*kws):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.tok.is_kw(kw):
            raise SqlError("Expected %s near %s" % (kw, self.where_str()))
        return self.advance()

    def where_str(self):
        t = self.tok
        if t.kind == "EOF":
            return "end of query"
        return repr(self.sql[t.start:t.start + 20])

    def ident(self, what="identifier"):
        t = self.tok
        if t.kind == "QIDENT":
            self.advance()
            return t.value
        if t.kind == "IDENT" and t.value.upper() not in KEYWORDS:
            self.advance()
            return t.value
        raise SqlError("Expected %s near %s" % (what, self.where_str()))

    def ident_part(self, what="identifier"):
        """Identifier following a '.', where keywords are allowed (e.g. name.first)."""
        t = self.tok
        if t.kind in ("QIDENT", "IDENT"):
            self.advance()
            return t.value
        raise SqlError("Expected %s near %s" % (what, self.where_str()))

    def parse(self):
        q = self.statement()
        while self.accept_op(";"):
            pass
        if self.tok.kind != "EOF":
            raise SqlError("Unexpected token near %s" % self.where_str())
        return q

    def at_query_start(self, offset=0):
        t = self.toks[self.pos + offset]
        return t.is_kw("SELECT", "WITH")

    def statement(self):
        ctes, recursive = None, False
        if self.tok.is_kw("WITH"):
            ctes, recursive = self.with_clause()
        body = self.compound()
        if ctes:
            if body.ctes:
                body = Compound([body], [])
            body.ctes = ctes
            body.recursive = recursive
        return body

    def with_clause(self):
        self.advance()
        recursive = bool(self.accept_kw("RECURSIVE"))
        defs = []
        seen = set()
        while True:
            t = self.tok
            if t.kind == "QIDENT" or (t.kind == "IDENT" and t.value.upper() not in KEYWORDS):
                self.advance()
                name = t.value
            else:
                raise CteError("INVALID_CTE_SYNTAX", "Expected CTE name near %s" % self.where_str())
            if name.lower() in seen:
                raise CteError("INVALID_CTE_SYNTAX", "CTE name specified more than once: %s" % name)
            seen.add(name.lower())
            cols = None
            if self.accept_op("("):
                cols = []
                try:
                    cols.append(self.ident("column name"))
                    while self.accept_op(","):
                        cols.append(self.ident("column name"))
                    self.expect_op(")")
                except SqlError as e:
                    raise CteError("INVALID_CTE_SYNTAX", "Invalid column list for CTE %s: %s" % (name, e))
                if len(set(c.lower() for c in cols)) != len(cols):
                    raise CteError("INVALID_CTE_SYNTAX", "Duplicate column name in CTE %s" % name)
            if not self.accept_kw("AS"):
                raise CteError("INVALID_CTE_SYNTAX", "Expected AS after CTE name %s" % name)
            if not self.accept_op("("):
                raise CteError("INVALID_CTE_SYNTAX", "Expected '(' after AS for CTE %s" % name)
            if self.at_op(")"):
                raise CteError("INVALID_CTE_SYNTAX", "Empty body for CTE %s" % name)
            try:
                body = self.statement()
                self.expect_op(")")
            except GROUPED_ERRORS:
                raise
            except SqlError as e:
                raise CteError("INVALID_CTE_SYNTAX", "Invalid definition of CTE %s: %s" % (name, e))
            defs.append(CteDef(name, cols, body))
            if not self.accept_op(","):
                break
        if not self.tok.is_kw("SELECT"):
            raise CteError("INVALID_CTE_SYNTAX",
                           "Expected SELECT after WITH clause near %s" % self.where_str())
        return defs, recursive

    def compound(self):
        first = self.select_core()
        parts, alls = [first], []
        while self.tok.is_kw("UNION"):
            prev = parts[-1]
            if prev.order_by or prev.limit is not None or prev.offset is not None:
                raise SqlError("ORDER BY/LIMIT must come after the last SELECT of a UNION")
            self.advance()
            is_all = bool(self.accept_kw("ALL"))
            if not is_all:
                self.accept_kw("DISTINCT")
            parts.append(self.select_core())
            alls.append(is_all)
        if len(parts) == 1:
            return first
        c = Compound(parts, alls)
        last = parts[-1]
        c.order_by, c.limit, c.offset = last.order_by, last.limit, last.offset
        last.order_by, last.limit, last.offset = [], None, None
        return c

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items.append(self.select_item())
        while self.accept_op(","):
            q.items.append(self.select_item())
        if self.accept_kw("FROM"):
            q.table = self.table_ref()
        while q.table is not None:
            kind = None
            if self.accept_kw("INNER"):
                kind = "INNER"
            elif self.accept_kw("LEFT"):
                kind = "LEFT"
                self.accept_kw("OUTER")
            elif self.accept_kw("RIGHT"):
                kind = "RIGHT"
                self.accept_kw("OUTER")
            elif self.accept_kw("FULL"):
                kind = "FULL"
                self.accept_kw("OUTER")
            elif self.accept_kw("CROSS"):
                kind = "CROSS"
            elif self.tok.is_kw("JOIN"):
                kind = "INNER"
            if kind is None:
                if self.accept_op(","):
                    q.joins.append(Join("CROSS", self.table_ref(), None))
                    continue
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.expr()
            q.joins.append(Join(kind, tref, on))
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
                self.accept_kw("ROWS", "ROW")
        return q

    def nonneg_int(self, clause):
        t = self.tok
        if t.kind == "NUMBER" and re.fullmatch(r"\d+", t.value):
            self.advance()
            return int(t.value)
        raise SqlError("%s requires a non-negative integer" % clause)

    def select_item(self):
        if self.at_op("*"):
            self.advance()
            return SelectItem(star=True)
        # qualifier.*
        save = self.pos
        parts = []
        try:
            parts.append(self.ident())
            while self.accept_op("."):
                if self.at_op("*"):
                    self.advance()
                    return SelectItem(star=True, star_qual=".".join(parts))
                parts.append(self.ident_part())
        except SqlError:
            pass
        self.pos = save
        start = self.tok.start
        e = self.expr()
        e.text = self.sql[start:self.toks[self.pos - 1].end]
        alias = None
        if self.accept_kw("AS"):
            alias = self.alias_name()
        elif self.tok.kind == "QIDENT" or (self.tok.kind == "IDENT" and self.tok.value.upper() not in KEYWORDS):
            alias = self.alias_name()
        return SelectItem(expr=e, alias=alias)

    def alias_name(self):
        t = self.tok
        if t.kind in ("QIDENT", "STRING"):
            self.advance()
            return t.value
        if t.kind == "IDENT" and t.value.upper() not in KEYWORDS:
            self.advance()
            return t.value
        raise SqlError("Expected alias near %s" % self.where_str())

    def table_ref(self):
        if self.at_op("("):
            if not self.at_query_start(1):
                raise SqlError("Expected subquery after '(' in FROM near %s" % self.where_str())
            self.advance()
            sub = self.statement()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.alias_name()
            elif self.tok.kind == "QIDENT" or (self.tok.kind == "IDENT" and self.tok.value.upper() not in KEYWORDS):
                alias = self.alias_name()
            return TableRef(None, alias, sub)
        parts = [self.ident("table name")]
        while self.accept_op("."):
            parts.append(self.ident_part("table name"))
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.alias_name()
        elif self.tok.kind == "QIDENT" or (self.tok.kind == "IDENT" and self.tok.value.upper() not in KEYWORDS):
            alias = self.alias_name()
        return TableRef(name, alias)

    def order_item(self):
        start = self.tok.start
        e = self.expr()
        e.text = self.sql[start:self.toks[self.pos - 1].end]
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
        return (e, desc, nulls_first)

    # ---- window specification ----
    def window_spec(self, fname, arg):
        if not self.at_op("("):
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Expected '(' after OVER near %s" % self.where_str())
        self.advance()
        partition, order, frame = [], [], None
        try:
            if self.accept_kw("PARTITION"):
                self.expect_kw("BY")
                partition.append(self.expr())
                while self.accept_op(","):
                    partition.append(self.expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
            if self.tok.is_kw("ROWS", "RANGE", "GROUPS"):
                frame = self.frame_clause(order)
            if not self.at_op(")"):
                raise SqlError("Expected ')' to close window specification near %s"
                               % self.where_str())
            self.advance()
        except WindowError:
            raise
        except SqlError as e:
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        for e in partition + [o[0] for o in order]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested in a window specification")
        return Window(fname, arg, partition, order, frame)

    def frame_bound(self):
        t = self.tok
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
        neg = False
        if self.at_op("-"):
            self.advance()
            neg = True
            t = self.tok
        if t.kind == "NUMBER":
            self.advance()
            n = parse_number(t.value)
            if neg or n < 0:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            if self.accept_kw("PRECEDING"):
                return ("NP", n)
            if self.accept_kw("FOLLOWING"):
                return ("NF", n)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound near %s" % self.where_str())

    def frame_clause(self, order):
        mode = self.advance().value.upper()
        if mode == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame BETWEEN clause")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CR", None)
        rank = {"UP": 0, "NP": 1, "CR": 2, "NF": 3, "UF": 4}
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame starting point is after its ending point")
        for b in (start, end):
            if b[0] in ("NP", "NF"):
                if mode == "ROWS" and not isinstance(b[1], int):
                    raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
                if mode == "RANGE" and len(order) != 1:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset requires exactly one ORDER BY column")
        if self.tok.is_kw("EXCLUDE"):
            raise WindowError("FRAME_ERROR", "Frame EXCLUDE is not supported")
        return (mode, start, end)

    # ---- expressions ----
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
        return self.predicate()

    def predicate(self):
        left = self.additive()
        while True:
            t = self.tok
            if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
                self.advance()
                left = BinOp(t.value, left, self.additive())
                continue
            negated = False
            save = self.pos
            if self.accept_kw("NOT"):
                negated = True
            if self.accept_kw("LIKE"):
                left = Like(left, self.additive(), negated)
                continue
            if self.accept_kw("IN"):
                self.expect_op("(")
                if self.at_query_start():
                    sub = self.statement()
                    self.expect_op(")")
                    left = InSubquery(left, sub, negated)
                    continue
                items = [self.expr()]
                while self.accept_op(","):
                    items.append(self.expr())
                self.expect_op(")")
                left = InList(left, items, negated)
                continue
            if self.accept_kw("BETWEEN"):
                lo = self.additive()
                self.expect_kw("AND")
                hi = self.additive()
                left = Between(left, lo, hi, negated)
                continue
            if negated:
                self.pos = save
                break
            if self.accept_kw("IS"):
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            break
        return left

    def additive(self):
        left = self.multiplicative()
        while self.tok.kind == "OP" and self.tok.value in ("+", "-", "||"):
            op = self.advance().value
            left = BinOp(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.tok.kind == "OP" and self.tok.value in ("*", "/", "%"):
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
        t = self.tok
        if t.kind == "NUMBER":
            self.advance()
            return Lit(parse_number(t.value))
        if t.kind == "STRING":
            self.advance()
            return Lit(t.value)
        if t.kind == "OP" and t.value == "(":
            self.advance()
            if self.at_query_start():
                sub = self.statement()
                self.expect_op(")")
                return SubqueryExpr(sub)
            e = self.expr()
            self.expect_op(")")
            return e
        if t.is_kw("EXISTS"):
            self.advance()
            self.expect_op("(")
            if not self.at_query_start():
                raise SqlError("EXISTS requires a subquery near %s" % self.where_str())
            sub = self.statement()
            self.expect_op(")")
            return Exists(sub)
        if t.is_kw("CASE"):
            self.advance()
            operand = None
            if not self.tok.is_kw("WHEN"):
                operand = self.expr()
            whens = []
            while self.accept_kw("WHEN"):
                c = self.expr()
                self.expect_kw("THEN")
                whens.append((c, self.expr()))
            if not whens:
                raise SqlError("CASE requires at least one WHEN")
            default = self.expr() if self.accept_kw("ELSE") else None
            self.expect_kw("END")
            return Case(operand, whens, default)
        if t.is_kw("NULL"):
            self.advance()
            return Lit(None)
        if t.is_kw("TRUE"):
            self.advance()
            return Lit(True)
        if t.is_kw("FALSE"):
            self.advance()
            return Lit(False)
        if t.kind == "IDENT" and self.toks[self.pos + 1].kind == "OP" \
                and self.toks[self.pos + 1].value == "(":
            fname = t.value.upper()
            if fname in RANK_FUNCS:
                self.advance()
                self.advance()
                if not self.at_op(")"):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "%s() does not take arguments" % fname)
                self.advance()
                if not self.tok.is_kw("OVER"):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "%s() requires an OVER clause" % fname)
                self.advance()
                return self.window_spec(fname, None)
            if fname in SCALAR_FUNCS:
                self.advance()
                self.advance()
                args = []
                if not self.at_op(")"):
                    args.append(self.expr())
                    while self.accept_op(","):
                        args.append(self.expr())
                self.expect_op(")")
                lo, hi = SCALAR_FUNCS[fname]
                if len(args) < lo or (hi is not None and len(args) > hi):
                    raise SqlError("Wrong number of arguments to %s" % fname)
                return Func(fname, args)
            if fname not in AGG_FUNCS:
                raise SqlError("Unsupported function: %s" % t.value)
            self.advance()
            self.advance()
            distinct = bool(self.accept_kw("DISTINCT"))
            if not distinct:
                self.accept_kw("ALL")
            if self.at_op("*"):
                if fname != "COUNT" or distinct:
                    raise SqlError("%s(*) is not supported" % fname)
                self.advance()
                arg = None
            else:
                arg = self.expr()
                if contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested inside %s()" % fname)
            self.expect_op(")")
            filt = None
            if self.tok.is_kw("FILTER") and self.toks[self.pos + 1].kind == "OP" \
                    and self.toks[self.pos + 1].value == "(":
                self.advance()
                self.advance()
                self.expect_kw("WHERE")
                filt = self.expr()
                self.expect_op(")")
                if contains_agg(filt):
                    raise SqlError("Aggregate functions are not allowed in FILTER")
            if self.tok.is_kw("OVER"):
                if filt is not None:
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "FILTER is not supported in window functions")
                self.advance()
                if distinct:
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "DISTINCT is not supported in window functions")
                return self.window_spec(fname, arg)
            if arg is not None and contains_agg(arg):
                raise SqlError("Nested aggregate functions are not allowed")
            return Agg(fname, arg, distinct, filt)
        if t.kind in ("IDENT", "QIDENT"):
            parts = [self.ident("column name")]
            while self.accept_op("."):
                parts.append(self.ident_part("column name"))
            if len(parts) == 1:
                return Col(None, parts[0])
            return Col(".".join(parts[:-1]), parts[-1])
        raise SqlError("Unexpected token near %s" % self.where_str())


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"[+-]?\d+")
NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def parse_number(s):
    if INT_RE.fullmatch(s):
        return int(s)
    return Decimal(s)


def try_number(s):
    s2 = s.strip()
    if INT_RE.fullmatch(s2):
        return int(s2)
    if NUM_RE.fullmatch(s2):
        try:
            return Decimal(s2)
        except InvalidOperation:
            return None
    return None


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def format_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


def coerce_pair(a, b):
    """Make two non-null values comparable."""
    if is_num(a) and is_num(b):
        return a, b
    if isinstance(a, str) and isinstance(b, str):
        return a, b
    if isinstance(a, bool) or isinstance(b, bool):
        return (int(a) if isinstance(a, bool) else a), (int(b) if isinstance(b, bool) else b)
    if is_num(a) and isinstance(b, str):
        nb = try_number(b)
        if nb is not None:
            return a, nb
        return format_value(a), b
    if isinstance(a, str) and is_num(b):
        na = try_number(a)
        if na is not None:
            return na, b
        return a, format_value(b)
    return str(a), str(b)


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
    raise SqlError("Unknown operator %s" % op)


def sort_key(v):
    if v is None:
        return (1, 0, 0)
    if isinstance(v, bool):
        return (0, 0, int(v))
    if is_num(v):
        return (0, 0, v)
    return (0, 1, v)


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
        return False
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


def to_bool(v):
    """Three-valued logic: None stays None."""
    if v is None:
        return None
    return truthy(v)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

COMPRESSIONS = (".gz", ".bz2")
FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")


def split_data_filename(fn):
    """Return (stem, fmt, compression) or None if not a supported data file."""
    low = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            fn = fn[:-len(c)]
            low = low[:-len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(fn) > len(f):
            return fn[:-len(f)], f, comp
    return None


def open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def infer_text_columns(raw, ncol):
    conv = []
    for ci in range(ncol):
        kind = "int"
        seen = False
        for r in raw:
            s = r[ci].strip()
            if s == "":
                continue
            seen = True
            if INT_RE.fullmatch(s):
                continue
            if NUM_RE.fullmatch(s):
                kind = "dec"
                continue
            kind = "str"
            break
        conv.append(kind if seen else "str")
    rows = []
    for r in raw:
        row = []
        for ci in range(ncol):
            s = r[ci]
            if s.strip() == "":
                row.append(None)
            elif conv[ci] == "int":
                row.append(int(s.strip()))
            elif conv[ci] == "dec":
                row.append(Decimal(s.strip()))
            else:
                row.append(s)
        rows.append(row)
    return conv, rows


def _jsonable(v):
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent >= 0:
            return int(v)
        return float(v)
    if isinstance(v, float) and v != v:
        return None
    if isinstance(v, bytes):
        return native_value(v)
    if hasattr(v, "isoformat"):
        return native_value(v)
    return v


class NestedStr(str):
    """A nested (struct/list) value rendered as JSON text, keeping the
    original object so that dotted field access can reach into it."""

    @classmethod
    def make(cls, obj):
        s = cls(json.dumps(_jsonable(obj), ensure_ascii=False, default=str))
        s.obj = obj
        return s


def extract_path(v, path):
    for key in path:
        if v is None:
            return None
        obj = getattr(v, "obj", v)
        if isinstance(obj, dict):
            if key in obj:
                v = obj[key]
            else:
                low = [k for k in obj if str(k).lower() == key.lower()]
                v = obj[low[0]] if len(low) == 1 else None
        elif isinstance(obj, (list, tuple)) and re.fullmatch(r"\d+", key):
            i = int(key)
            v = obj[i] if i < len(obj) else None
        else:
            return None
    return native_value(getattr(v, "obj", v))


def native_value(v):
    """Convert a value from JSON/Parquet into the engine's value domain."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        return NestedStr.make(v)
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "date") else v.isoformat()
    return str(v)


_PQ = None


def import_pyarrow_parquet():
    """Import pyarrow with its thread pools limited to a single thread; this
    avoids C++ thread-pool teardown crashes in constrained environments."""
    global _PQ
    if _PQ is None:
        for var in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "ARROW_IO_THREADS"):
            os.environ.setdefault(var, "1")
        import pyarrow as pa
        import pyarrow.parquet as pq
        try:
            pa.set_cpu_count(1)
            pa.set_io_thread_count(1)
        except Exception:
            pass
        _PQ = pq
    return _PQ


def pa_buffer_reader(data):
    import pyarrow as pa
    return pa.BufferReader(data)


class Table:
    def __init__(self, name, path, fmt=".csv", comp=None):
        self.name = name
        self.path = path
        self.fmt = fmt
        self.comp = comp
        self.columns = None
        self.rows = None
        self.error = None
        self.allow_empty = False
        self.raw = None

    def load(self):
        if self.rows is not None or self.error is not None:
            return
        try:
            if self.fmt in (".csv", ".tsv"):
                self._load_text()
            elif self.fmt == ".parquet":
                self._load_parquet()
            else:
                self._load_json()
        except SqlError as e:
            self.error = str(e)
        except (OSError, EOFError, UnicodeDecodeError, csv.Error, ValueError) as e:
            self.error = "Cannot read %s: %s" % (self.path, e)
        except Exception as e:  # e.g. pyarrow errors
            self.error = "Cannot read %s: %s" % (self.path, e)
        if self.error is not None:
            self.rows = None
            self.columns = None

    def _read_text(self):
        with open_binary(self.path, self.comp) as f:
            data = f.read()
        return data.decode("utf-8-sig")

    def _load_text(self):
        text = self._read_text()
        delim = "\t" if self.fmt == ".tsv" else ","
        kind = "TSV" if self.fmt == ".tsv" else "CSV"
        records = [r for r in csv.reader(io.StringIO(text, newline=""), delimiter=delim) if r]
        if not records and self.allow_empty:
            self.columns = []
            self.types = []
            self.rows = []
            self.raw = []
            return
        if not records:
            raise SqlError("Invalid %s file (no header): %s" % (kind, self.path))
        header = [h.strip() for h in records[0]]
        if any(h == "" for h in header) or all(try_number(h) is not None for h in header):
            raise SqlError("Invalid %s file (no header): %s" % (kind, self.path))
        ncol = len(header)
        raw = []
        for r in records[1:]:
            if len(r) < ncol:
                r = r + [""] * (ncol - len(r))
            elif len(r) > ncol:
                r = r[:ncol]
            raw.append(r)
        conv, rows = infer_text_columns(raw, ncol)
        self.raw = raw
        self.columns = header
        self.types = conv
        self.rows = rows

    def _set_columnar(self, columns, data):
        """columns: list of names; data: list of lists (column-major)."""
        n = max([len(c) for c in data] + [0])
        rows = []
        for i in range(n):
            rows.append([native_value(c[i]) if i < len(c) else None for c in data])
        self.columns = list(columns)
        self.types = [None] * len(columns)
        self.rows = rows

    def _set_records(self, records):
        columns = []
        seen = set()
        for rec in records:
            for k in rec:
                if k not in seen:
                    seen.add(k)
                    columns.append(k)
        rows = [[native_value(rec.get(c)) for c in columns] for rec in records]
        self.columns = columns
        self.types = [None] * len(columns)
        self.rows = rows

    def _load_parquet(self):
        pq = import_pyarrow_parquet()
        with open_binary(self.path, self.comp) as f:
            data = f.read()
        tbl = pq.read_table(pa_buffer_reader(data), use_threads=False, pre_buffer=False)
        cols = list(tbl.column_names)
        self._set_columnar(cols, [tbl.column(i).to_pylist() for i in range(len(cols))])

    def _load_json(self):
        text = self._read_text()
        bad = SqlError("Invalid JSON file: %s" % self.path)
        if self.fmt == ".jsonl":
            records = []
            for line in text.splitlines():
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line, parse_float=Decimal)
                except ValueError:
                    raise bad
                if not isinstance(obj, dict):
                    raise bad
                records.append(obj)
            self._set_records(records)
            return
        try:
            obj = json.loads(text, parse_float=Decimal)
        except ValueError:
            # maybe it's actually JSON lines
            try:
                objs = [json.loads(l, parse_float=Decimal) for l in text.splitlines() if l.strip()]
            except ValueError:
                raise bad
            if not objs or not all(isinstance(o, dict) for o in objs):
                raise bad
            self._set_records(objs)
            return
        if isinstance(obj, list):
            if not all(isinstance(o, dict) for o in obj):
                raise bad
            self._set_records(obj)
            return
        if not isinstance(obj, dict):
            raise bad
        # pandas-style {"columns": [...], "data": [[...]]} (orient="split")
        if isinstance(obj.get("columns"), list) and isinstance(obj.get("data"), list) \
                and all(isinstance(r, list) for r in obj["data"]):
            cols = obj["columns"]
            rows = obj["data"]
            self._set_columnar([str(c) for c in cols],
                               [[r[i] if i < len(r) else None for r in rows] for i in range(len(cols))])
            return
        # {"records"/"data": [ {...}, ... ]}
        if len(obj) == 1:
            v = next(iter(obj.values()))
            if isinstance(v, list) and v and all(isinstance(o, dict) for o in v):
                self._set_records(v)
                return
        vals = list(obj.values())
        if vals and all(isinstance(v, list) for v in vals):
            self._set_columnar(list(obj.keys()), vals)
            return
        if vals and all(isinstance(v, dict) for v in vals):
            # pandas orient="columns": {"col": {"0": v, ...}}
            index = []
            seen = set()
            for v in vals:
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            self._set_columnar(list(obj.keys()), [[v.get(k) for k in index] for v in vals])
            return
        if not vals:
            self._set_records([])
            return
        # a single record
        self._set_records([obj])


class MergedTable:
    """Union of several files sharing the same table name."""

    def __init__(self, name, parts):
        self.name = name
        self.parts = parts
        self.columns = None
        self.rows = None
        self.error = None

    def load(self):
        if self.rows is not None or self.error is not None:
            return
        for p in self.parts:
            p.load()
            if p.error:
                self.error = p.error
                return
        base = self.parts[0]
        rows = list(base.rows)
        for p in self.parts[1:]:
            if p.columns != base.columns:
                self.error = ("Column mismatch for table %s: %s has columns (%s) but %s has columns (%s)"
                              % (self.name, base.path, ", ".join(base.columns),
                                 p.path, ", ".join(p.columns)))
                return
            rows.extend(p.rows)
        self.columns = list(base.columns)
        self.types = list(base.types)
        self.rows = rows


class ShardedTable:
    """Concatenation of all files matching a glob (lexicographic path order)."""

    def __init__(self, name, pattern):
        self.name = name
        self.pattern = pattern
        self.columns = None
        self.rows = None
        self.error = None
        self.types = None

    def load(self):
        if self.rows is not None or self.error is not None:
            return
        paths = sorted(p for p in glob.glob(self.pattern, recursive=True) if os.path.isfile(p))
        parts = []
        for path in paths:
            parsed = split_data_filename(os.path.basename(path))
            if parsed is None:
                continue
            _, fmt, comp = parsed
            t = Table(self.name, path, fmt, comp)
            t.allow_empty = True
            t.load()
            if t.error:
                self.error = t.error
                return
            if not t.columns and not t.rows:
                continue  # empty shard: contributes no schema and no rows
            parts.append(t)
        if not parts:
            self.columns = []
            self.types = []
            self.rows = []
            return
        base = parts[0]
        cols = list(base.columns)
        # Re-infer CSV/TSV column types jointly across all text shards.
        text_parts = [t for t in parts if t.raw is not None]
        joint = None
        if len(text_parts) > 1:
            ncol = len(cols)
            allraw = []
            ok = True
            for t in text_parts:
                if sorted(t.columns) != sorted(cols):
                    ok = False
                    break
                idx = [t.columns.index(c) for c in cols]
                allraw.extend([r[i] for i in idx] for r in t.raw)
            if ok:
                conv, jrows = infer_text_columns(allraw, ncol)
                joint = {}
                pos = 0
                for t in text_parts:
                    joint[id(t)] = jrows[pos:pos + len(t.raw)]
                    pos += len(t.raw)
        rows = []
        for t in parts:
            if t.columns == cols:
                idx = None
            elif len(t.columns) == len(cols) and sorted(t.columns) == sorted(cols):
                idx = [t.columns.index(c) for c in cols]
            else:
                self.error = ("Column mismatch for table %s: %s has columns (%s) but %s has columns (%s)"
                              % (self.name, base.path, ", ".join(cols),
                                 t.path, ", ".join(t.columns)))
                return
            if joint is not None and id(t) in joint:
                rows.extend(joint[id(t)])
            elif idx is None:
                rows.extend(t.rows)
            else:
                rows.extend([r[i] for i in idx] for r in t.rows)
        self.columns = cols
        self.types = [None] * len(cols)
        self.rows = rows


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            parsed = split_data_filename(fn)
            if parsed is None:
                continue
            stem, fmt, comp = parsed
            path = os.path.join(root, fn)
            rel_dir = os.path.relpath(root, data_dir)
            stem = stem.replace(".", "_")
            parts = [] if rel_dir in (".", "") else [p.replace(".", "_") for p in rel_dir.split(os.sep)]
            name = ".".join(parts + [stem])
            tables.setdefault(name, []).append(Table(name, path, fmt, comp))
    for name, lst in tables.items():
        if len(lst) > 1:
            # rows are concatenated in file-name order (users.csv before
            # users.parquet, users.json before users.jsonl/users.tsv, ...)
            lst.sort(key=lambda t: t.path)
            tables[name] = [MergedTable(name, lst)]
    return tables


def lookup_table(tables, name):
    cands = tables.get(name)
    if cands is None:
        lname = name.lower()
        matches = [v for k, v in tables.items() if k.lower() == lname]
        if len(matches) > 1:
            raise SqlError("Ambiguous table name: %s" % name)
        cands = matches[0] if matches else None
    if not cands:
        raise SqlError("Unknown table: %s" % name)
    if len(cands) > 1:
        raise SqlError("Ambiguous table name: %s" % name)
    t = cands[0]
    t.load()
    if t.error:
        raise SqlError(t.error)
    return t


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class Binding:
    def __init__(self, name, table, offset):
        self.name = name
        self.table = table
        self.offset = offset
        self.width = len(table.columns)


class Scope:
    def __init__(self, ctx=None):
        self.bindings = []
        self.width = 0
        self.ctx = ctx

    def add(self, name, table):
        for b in self.bindings:
            if b.name.lower() == name.lower():
                raise SqlError("Duplicate table alias: %s" % name)
        b = Binding(name, table, self.width)
        self.bindings.append(b)
        self.width += b.width
        return b

    def find_binding(self, qual):
        exact = [b for b in self.bindings if b.name == qual]
        if not exact:
            exact = [b for b in self.bindings if b.name.lower() == qual.lower()]
        if not exact:
            exact = [b for b in self.bindings if b.table.name.lower() == qual.lower()]
        if not exact:
            exact = [b for b in self.bindings
                     if b.name.split(".")[-1].lower() == qual.lower()]
        if not exact:
            raise SqlError("Unknown table or alias: %s" % qual)
        if len(exact) > 1:
            raise SqlError("Ambiguous table reference: %s" % qual)
        return exact[0]

    @staticmethod
    def col_index(b, name):
        cols = b.table.columns
        if name in cols:
            if cols.count(name) > 1:
                raise SqlError("Ambiguous column: %s" % name)
            return cols.index(name)
        low = [c.lower() for c in cols]
        if low.count(name.lower()) == 1:
            return low.index(name.lower())
        if low.count(name.lower()) > 1:
            raise SqlError("Ambiguous column: %s" % name)
        return None

    def resolve(self, col):
        """Resolve a column reference; sets col.path for nested-field access
        (e.g. ``name.first`` or ``u.address.city``) and returns the index."""
        try:
            idx = self._resolve(col.qual, col.name)
            col.path = ()
            return idx
        except SqlError as err:
            first_err = err
        parts = (col.qual.split(".") if col.qual else []) + [col.name]
        # a literally dotted column name, e.g. flattened "name.first"
        if col.qual is not None:
            try:
                idx = self._resolve(None, ".".join(parts))
                col.path = ()
                return idx
            except SqlError:
                pass
        for k in range(len(parts) - 2, -1, -1):
            qual = ".".join(parts[:k]) if k > 0 else None
            try:
                idx = self._resolve(qual, parts[k])
            except SqlError:
                continue
            col.path = tuple(parts[k + 1:])
            return idx
        raise first_err

    def _resolve(self, qual, name):
        col = Col(qual, name)
        if col.qual is not None:
            b = self.find_binding(col.qual)
            i = self.col_index(b, col.name)
            if i is None:
                raise SqlError("Unknown column: %s.%s" % (col.qual, col.name))
            return b.offset + i
        hits = []
        for b in self.bindings:
            i = self.col_index(b, col.name)
            if i is not None:
                hits.append(b.offset + i)
        if not hits:
            raise SqlError("Unknown column: %s" % col.name)
        if len(hits) > 1:
            raise SqlError("Ambiguous column: %s" % col.name)
        return hits[0]


def resolve_col(n, scope):
    """Resolve a column in the current scope, falling back to enclosing
    query scopes (correlated references)."""
    try:
        n.idx = scope.resolve(n)
        n.outer = 0
        return
    except SqlError as err:
        first_err = err
    ctx = scope.ctx
    outer_scopes = ctx.outer_scopes if ctx is not None else []
    for depth, s in enumerate(outer_scopes, 1):
        try:
            n.idx = s.resolve(n)
        except SqlError:
            continue
        n.outer = depth
        ctx.record_outer(depth)
        return
    if isinstance(first_err, GROUPED_ERRORS):
        raise first_err
    if outer_scopes:
        if n.qual is not None:
            raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                "Cannot resolve reference %s.%s in subquery: %s"
                                % (n.qual, n.name, first_err))
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "Invalid reference in subquery: %s" % first_err)
    derived = [b for b in scope.bindings if getattr(b.table, "derived", False)]
    if derived:
        if n.qual is None or any(b.name.lower() == n.qual.lower() for b in derived):
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Invalid reference to derived table column: %s" % first_err)
    raise first_err


def resolve_expr(expr, scope, allow_agg, clause):
    for n in walk(expr):
        if isinstance(n, Col):
            resolve_col(n, scope)
        elif isinstance(n, Agg) and not allow_agg:
            raise SqlError("Aggregate functions are not allowed in %s" % clause)
        elif isinstance(n, Window) and not allow_agg:
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window functions are not allowed in %s" % clause)


class ResultTable:
    """An in-memory table: CTE result or derived table."""

    def __init__(self, name, columns, rows, derived=False):
        self.name = name
        self.columns = list(columns)
        self.types = [None] * len(self.columns)
        self.rows = rows
        self.error = None
        self.derived = derived

    def load(self):
        pass


class Ctx:
    """Execution context of one query level."""

    def __init__(self, tables, ctes, outer, same_level=None):
        self.tables = tables
        self.ctes = ctes  # dict lower name -> ResultTable
        self.outer = outer  # list of (scope, row), innermost first
        self.outer_scopes = [s for s, _ in outer]
        self.outer_rows = [r for _, r in outer]
        self.max_depth = 0
        self.same_level = same_level
        self.scope = None
        self.cache = {}

    def record_outer(self, depth):
        if depth > self.max_depth:
            self.max_depth = depth
        if self.same_level is not None:
            self.same_level.record_outer(depth)

    def sibling(self, ctes=None):
        """Context for a statement at the same query level (CTE bodies,
        derived tables, UNION parts)."""
        return Ctx(self.tables, self.ctes if ctes is None else ctes, self.outer, self)

    def child(self, row):
        """Context for a subquery evaluated for ``row`` of this level."""
        return Ctx(self.tables, self.ctes, [(self.scope, row)] + self.outer)


class Evaluator:
    def __init__(self, ctx=None):
        self.group_rows = None
        self.agg_cache = {}
        self.win = None
        self.ctx = ctx

    def run_subquery(self, node, row):
        ctx = self.ctx
        if ctx is None:
            raise SqlError("Subquery used out of context")
        key = id(node)
        if key in ctx.cache:
            return ctx.cache[key]
        sub = ctx.child(row)
        res = execute_stmt(node.query, sub)
        if sub.max_depth == 0:
            ctx.cache[key] = res
        elif sub.max_depth > 1:
            ctx.record_outer(sub.max_depth - 1)
        return res

    def eval(self, e, row):
        if isinstance(e, Col):
            if e.outer:
                v = self.ctx.outer_rows[e.outer - 1][e.idx]
            else:
                v = row[e.idx]
            if e.path:
                return extract_path(v, e.path)
            return v
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            return self.eval_agg(e)
        if isinstance(e, Window):
            if self.win is None or id(e) not in self.win:
                raise WindowError("INVALID_WINDOW_SPEC", "Window function used out of context")
            return self.win[id(e)]
        if isinstance(e, BinOp):
            op = e.op
            if op == "AND":
                l = to_bool(self.eval(e.left, row))
                if l is False:
                    return False
                r = to_bool(self.eval(e.right, row))
                if r is False:
                    return False
                if l is None or r is None:
                    return None
                return True
            if op == "OR":
                l = to_bool(self.eval(e.left, row))
                if l is True:
                    return True
                r = to_bool(self.eval(e.right, row))
                if r is True:
                    return True
                if l is None or r is None:
                    return None
                return False
            l = self.eval(e.left, row)
            r = self.eval(e.right, row)
            if op in ("=", "!=", "<", "<=", ">", ">="):
                return compare(op, l, r)
            return arith(op, l, r)
        if isinstance(e, Unary):
            v = self.eval(e.operand, row)
            if e.op == "NOT":
                v = to_bool(v)
                return None if v is None else (not v)
            if v is None:
                return None
            if not is_num(v):
                v = try_number(str(v))
                if v is None:
                    raise SqlError("Cannot negate non-numeric value")
            return -v
        if isinstance(e, Like):
            v = self.eval(e.expr, row)
            p = self.eval(e.pattern, row)
            if v is None or p is None:
                return None
            p = format_value(p)
            rx = e._cache.get(p)
            if rx is None:
                rx = e._cache[p] = like_regex(p)
            res = rx.fullmatch(format_value(v)) is not None
            return (not res) if e.negated else res
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row)
            return (v is not None) if e.negated else (v is None)
        if isinstance(e, InList):
            v = self.eval(e.expr, row)
            if v is None:
                return None
            saw_null = False
            for it in e.items:
                c = compare("=", v, self.eval(it, row))
                if c is None:
                    saw_null = True
                elif c:
                    return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Between):
            v = self.eval(e.expr, row)
            lo = compare(">=", v, self.eval(e.lo, row))
            hi = compare("<=", v, self.eval(e.hi, row))
            if lo is False or hi is False:
                res = False
            elif lo is None or hi is None:
                return None
            else:
                res = True
            return (not res) if e.negated else res
        if isinstance(e, SubqueryExpr):
            names, rows = self.run_subquery(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Scalar subquery must return exactly one column (got %d)"
                                    % len(names))
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned more than one row (%d rows)"
                                    % len(rows))
            return rows[0][0] if rows else None
        if isinstance(e, Exists):
            _, rows = self.run_subquery(e, row)
            return bool(rows)
        if isinstance(e, InSubquery):
            v = self.eval(e.expr, row)
            names, rows = self.run_subquery(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in IN must return exactly one column (got %d)"
                                    % len(names))
            if not rows:
                return e.negated
            if v is None:
                return None
            saw_null = False
            for r in rows:
                c = compare("=", v, r[0])
                if c is None:
                    saw_null = True
                elif c:
                    return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Case):
            if e.operand is not None:
                ov = self.eval(e.operand, row)
                for c, r in e.whens:
                    if compare("=", ov, self.eval(c, row)):
                        return self.eval(r, row)
            else:
                for c, r in e.whens:
                    if truthy(self.eval(c, row)):
                        return self.eval(r, row)
            return self.eval(e.default, row) if e.default is not None else None
        if isinstance(e, Func):
            return eval_func(e.name, [self.eval(a, row) for a in e.args])
        raise SqlError("Cannot evaluate expression")

    def eval_agg(self, a):
        if self.group_rows is None:
            raise SqlError("Aggregate used outside of aggregation context")
        k = id(a)
        if k in self.agg_cache:
            return self.agg_cache[k]
        rows = self.group_rows
        if a.filter is not None:
            fev = Evaluator(self.ctx)
            rows = [r for r in rows if truthy(fev.eval(a.filter, r))]
        if a.arg is None:
            res = len(rows)
        else:
            inner = Evaluator(self.ctx)
            vals = [inner.eval(a.arg, r) for r in rows]
            vals = [v for v in vals if v is not None]
            if a.distinct:
                seen = set()
                uniq = []
                for v in vals:
                    hk = (type(v) is str, v)
                    if hk not in seen:
                        seen.add(hk)
                        uniq.append(v)
                vals = uniq
            if a.func == "COUNT":
                res = len(vals)
            elif a.func in ("SUM", "AVG"):
                if not vals:
                    res = None
                else:
                    nums = []
                    for v in vals:
                        if isinstance(v, bool):
                            v = int(v)
                        if not is_num(v):
                            n = try_number(v)
                            if n is None:
                                raise SqlError("%s requires a numeric column" % a.func)
                            v = n
                        nums.append(v)
                    total = sum(nums[1:], nums[0])
                    if a.func == "SUM":
                        res = float_like(total)
                    else:
                        res = Decimal(total) / Decimal(len(nums))
                        if self.ctx is not None and self.ctx.max_depth > 0:
                            # correlated subquery: floating-point style result
                            res = float_like(res)
                        elif res == res.to_integral_value():
                            res = int(res)
            elif a.func in ("MIN", "MAX"):
                if not vals:
                    res = None
                else:
                    fn = min if a.func == "MIN" else max
                    res = fn(vals, key=sort_key)
            else:
                raise SqlError("Unsupported aggregate %s" % a.func)
        self.agg_cache[k] = res
        return res


def float_like(v):
    """Render computed decimals the way a floating-point engine would:
    no trailing zeros (29.50 -> 29.5) but keep one decimal for whole values."""
    if not isinstance(v, Decimal) or not v.is_finite():
        return v
    n = v.normalize()
    if n.as_tuple().exponent >= 0:
        return n.quantize(Decimal("0.1")) if abs(n) < Decimal("1e27") else n
    return n


def eval_func(name, args):
    if name == "COALESCE":
        for v in args:
            if v is not None:
                return v
        return None
    if name == "NULLIF":
        return None if compare("=", args[0], args[1]) else args[0]
    v = args[0]
    if v is None:
        return None
    if name == "UPPER":
        return format_value(v).upper()
    if name == "LOWER":
        return format_value(v).lower()
    if name == "LENGTH":
        return len(format_value(v))
    n = v if is_num(v) else try_number(format_value(v))
    if n is None:
        raise SqlError("%s requires a numeric argument" % name)
    if name == "ABS":
        return abs(n)
    if name == "ROUND":
        digits = args[1] if len(args) > 1 else 0
        if digits is None:
            return None
        digits = int(digits)
        q = Decimal(1).scaleb(-digits)
        import decimal
        r = Decimal(n).quantize(q, rounding=decimal.ROUND_HALF_UP)
        if digits <= 0:
            return int(r)
        return float_like(r)
    raise SqlError("Unsupported function: %s" % name)


def arith(op, l, r):
    if l is None or r is None:
        return None
    if op == "||":
        return format_value(l) + format_value(r)
    if not is_num(l):
        l2 = try_number(str(l))
        if l2 is None:
            raise SqlError("Arithmetic on non-numeric value: %r" % l)
        l = l2
    if not is_num(r):
        r2 = try_number(str(r))
        if r2 is None:
            raise SqlError("Arithmetic on non-numeric value: %r" % r)
        r = r2
    if op == "+":
        return float_like(l + r)
    if op == "-":
        return float_like(l - r)
    if op == "*":
        return float_like(l * r)
    if op in ("/", "%"):
        if r == 0:
            return None
        if op == "%":
            return float_like(l % r)
        if isinstance(l, int) and isinstance(r, int) and l % r == 0:
            return l // r
        return float_like(Decimal(l) / Decimal(r))
    raise SqlError("Unknown operator %s" % op)


def output_name(item):
    if item.alias is not None:
        return item.alias
    if isinstance(item.expr, Col):
        return item.expr.name
    return item.expr.text.strip() if item.expr.text else "?"


def do_join(left_rows, left_width, right_table, kind, on, scope, right_binding, ctx=None):
    rwidth = right_binding.width
    rrows = right_table.rows
    out = []
    lnull = [None] * left_width
    rnull = [None] * rwidth
    if kind == "CROSS" or on is None:
        for l in left_rows:
            for r in rrows:
                out.append(l + r)
        return out
    # Try hash join on equality of columns from each side.
    eq_pairs = []
    residual = []

    def split_and(e):
        if isinstance(e, BinOp) and e.op == "AND":
            split_and(e.left)
            split_and(e.right)
        else:
            conj.append(e)

    conj = []
    split_and(on)
    roff = right_binding.offset
    for c in conj:
        if isinstance(c, BinOp) and c.op == "=" and isinstance(c.left, Col) and isinstance(c.right, Col) \
                and not c.left.path and not c.right.path \
                and not c.left.outer and not c.right.outer:
            li, ri = c.left.idx, c.right.idx
            if li < roff <= ri:
                eq_pairs.append((li, ri - roff))
                continue
            if ri < roff <= li:
                eq_pairs.append((ri, li - roff))
                continue
        residual.append(c)
    ev = Evaluator(ctx)

    def hkey(v):
        if is_num(v):
            return ("n", v)
        if isinstance(v, str):
            n = try_number(v)
            if n is not None:
                return ("n", n)
            return ("s", v)
        return ("o", v)

    right_matched = [False] * len(rrows)
    if eq_pairs:
        index = {}
        for ri, r in enumerate(rrows):
            key = []
            ok = True
            for _, rc in eq_pairs:
                v = r[rc]
                if v is None:
                    ok = False
                    break
                key.append(hkey(v))
            if ok:
                index.setdefault(tuple(key), []).append(ri)
    for l in left_rows:
        matched = False
        if eq_pairs:
            key = []
            ok = True
            for lc, _ in eq_pairs:
                v = l[lc]
                if v is None:
                    ok = False
                    break
                key.append(hkey(v))
            cands = index.get(tuple(key), []) if ok else []
        else:
            cands = range(len(rrows))
        for ri in cands:
            combined = l + rrows[ri]
            good = True
            for c in residual:
                if not truthy(ev.eval(c, combined)):
                    good = False
                    break
            if good:
                matched = True
                right_matched[ri] = True
                out.append(combined)
        if not matched and kind in ("LEFT", "FULL"):
            out.append(l + rnull)
    if kind in ("RIGHT", "FULL"):
        for ri, r in enumerate(rrows):
            if not right_matched[ri]:
                out.append(lnull + r)
    return out


def stmt_table_refs(stmt, out):
    """Collect (lower-cased) table names referenced anywhere in a statement."""
    if stmt is None:
        return out
    if stmt.ctes:
        for d in stmt.ctes:
            stmt_table_refs(d.query, out)
    if isinstance(stmt, Compound):
        for p in stmt.parts:
            stmt_table_refs(p, out)
        exprs = [e for e, _, _ in stmt.order_by]
    else:
        exprs = []
        for tref in [stmt.table] + [j.table for j in stmt.joins]:
            if tref is None:
                continue
            if tref.subquery is not None:
                stmt_table_refs(tref.subquery, out)
            else:
                out.add(tref.name.lower())
        exprs += [it.expr for it in stmt.items if not it.star]
        exprs += [j.on for j in stmt.joins if j.on is not None]
        exprs += [stmt.where, stmt.having] + list(stmt.group_by) + [e for e, _, _ in stmt.order_by]
    for e in exprs:
        if e is None:
            continue
        for n in walk(e):
            if isinstance(n, (SubqueryExpr, Exists, InSubquery)):
                stmt_table_refs(n.query, out)
    return out


def apply_cte_columns(d, names):
    if d.columns is None:
        return names
    if len(d.columns) != len(names):
        raise CteError("INVALID_CTE_SYNTAX",
                       "CTE %s has %d columns available but %d columns specified"
                       % (d.name, len(names), len(d.columns)))
    return list(d.columns)


def eval_ctes(stmt, ctx):
    """Materialize the WITH list of ``stmt``; returns the new CTE environment."""
    env = dict(ctx.ctes)
    defs = {d.name.lower(): d for d in stmt.ctes}
    deps = {}
    for key, d in defs.items():
        deps[key] = stmt_table_refs(d.query, set()) & set(defs)
        if key in deps[key] and not stmt.recursive:
            raise CteError("CYCLIC_REFERENCE",
                           "CTE %s references itself but WITH RECURSIVE was not specified" % d.name)
    order = []
    state = {}

    def visit(key, path):
        st = state.get(key)
        if st == 2:
            return
        if st == 1:
            cyc = path[path.index(key):] + [key]
            raise CteError("CYCLIC_REFERENCE", "Cyclic reference between CTEs: %s"
                           % " -> ".join(defs[k].name for k in cyc))
        state[key] = 1
        for dep in sorted(deps[key]):
            if dep != key:
                visit(dep, path + [key])
        state[key] = 2
        order.append(key)

    for d in stmt.ctes:
        visit(d.name.lower(), [])
    for key in order:
        d = defs[key]
        if key in deps[key]:
            env[key] = eval_recursive_cte(d, ctx, env)
        else:
            names, rows = execute_stmt(d.query, ctx.sibling(env))
            env[key] = ResultTable(d.name, apply_cte_columns(d, names), rows)
    return env


def eval_recursive_cte(d, ctx, env):
    q = d.query
    key = d.name.lower()
    if not isinstance(q, Compound) or q.ctes:
        raise CteError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s must be of the form anchor UNION [ALL] recursive_term"
                       % d.name)
    refs = [key in stmt_table_refs(p, set()) for p in q.parts]
    if refs[0]:
        raise CteError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s must start with a non-recursive anchor member" % d.name)
    nanchor = refs.index(True)
    if any(not r for r in refs[nanchor:]):
        raise CteError("INVALID_CTE_SYNTAX",
                       "Non-recursive members of CTE %s must precede recursive members" % d.name)
    if q.order_by or q.limit is not None or q.offset is not None:
        raise CteError("INVALID_CTE_SYNTAX",
                       "ORDER BY/LIMIT is not allowed in recursive CTE %s" % d.name)
    distinct = not all(q.alls)
    seen = set()
    rows = []
    names = None

    def add(rs, target):
        for r in rs:
            if len(r) != len(names):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Members of recursive CTE %s have different column counts" % d.name)
            if distinct:
                k = tuple(hashable(v) for v in r)
                if k in seen:
                    continue
                seen.add(k)
            target.append(list(r))

    for p in q.parts[:nanchor]:
        pn, prow = execute_stmt(p, ctx.sibling(env))
        if names is None:
            names = apply_cte_columns(d, pn)
        add(prow, rows)
    work = list(rows)
    depth = 0
    while work:
        depth += 1
        if depth > MAX_RECURSION_DEPTH or len(rows) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE %s exceeded maximum recursion depth of %d"
                           % (d.name, MAX_RECURSION_DEPTH))
        env2 = dict(env)
        env2[key] = ResultTable(d.name, names, work)
        new = []
        for p in q.parts[nanchor:]:
            _, prow = execute_stmt(p, ctx.sibling(env2))
            add(prow, new)
        rows.extend(new)
        work = new
    return ResultTable(d.name, names, rows)


def execute_stmt(stmt, ctx):
    """Execute a Query or Compound statement (with optional WITH list)."""
    if stmt.ctes:
        ctx = ctx.sibling(eval_ctes(stmt, ctx))
    if not isinstance(stmt, Compound):
        return execute(stmt, ctx)
    names = None
    rows = []
    for i, p in enumerate(stmt.parts):
        pn, prow = execute(p, ctx.sibling())
        if names is None:
            names = pn
        elif len(pn) != len(names):
            raise SqlError("Each UNION query must have the same number of columns")
        if i == 0:
            rows = list(prow)
        else:
            rows.extend(prow)
            if not stmt.alls[i - 1]:
                seen = set()
                uniq = []
                for r in rows:
                    k = tuple(hashable(v) for v in r)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(r)
                rows = uniq
    specs = []
    for e, desc, nf in stmt.order_by:
        idx = None
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(names):
                raise SqlError("ORDER BY position %d is out of range" % e.value)
            idx = e.value - 1
        elif isinstance(e, Col):
            m = [i for i, n in enumerate(names) if n == e.name]
            if not m:
                m = [i for i, n in enumerate(names) if n.lower() == e.name.lower()]
            if m:
                idx = m[0]
        if idx is None:
            raise SqlError("ORDER BY term of a UNION must be an output column name or position")
        specs.append((idx, desc, nf))
    for idx, desc, nf in reversed(specs):
        if nf is None:
            rows.sort(key=lambda r: sort_key(r[idx]), reverse=desc)
        else:
            nonnull = [r for r in rows if r[idx] is not None]
            nulls = [r for r in rows if r[idx] is None]
            nonnull.sort(key=lambda r: sort_key(r[idx]), reverse=desc)
            rows = nulls + nonnull if nf else nonnull + nulls
    start = stmt.offset or 0
    rows = rows[start:]
    if stmt.limit is not None:
        rows = rows[:stmt.limit]
    return names, rows


def source_table(tref, ctx):
    if tref.subquery is not None:
        names, rows = execute_stmt(tref.subquery, ctx.sibling())
        return ResultTable(tref.alias or "subquery", names, [list(r) for r in rows], derived=True)
    t = ctx.ctes.get(tref.name.lower())
    if t is not None:
        return t
    try:
        return lookup_table(ctx.tables, tref.name)
    except SqlError as e:
        if ctx.ctes and str(e).startswith("Unknown table"):
            raise CteError("CTE_NOT_FOUND", "Table or CTE not found: %s" % tref.name)
        raise


def binding_name(tref):
    return tref.alias or tref.name or "subquery"


def execute(q, ctx):
    scope = Scope(ctx)
    ctx.scope = scope
    if q.table is None:
        rows = [[]]
    else:
        base = source_table(q.table, ctx)
        scope.add(binding_name(q.table), base)
        rows = [list(r) for r in base.rows]
    for j in q.joins:
        t = source_table(j.table, ctx)
        left_width = scope.width
        b = scope.add(binding_name(j.table), t)
        if j.on is not None:
            resolve_expr(j.on, scope, False, "JOIN ON")
        rows = do_join(rows, left_width, t, j.kind, j.on, scope, b, ctx)

    # Expand select list
    items = []
    for it in q.items:
        if it.star:
            if it.star_qual is not None:
                bs = [scope.find_binding(it.star_qual)]
            else:
                bs = scope.bindings
            for b in bs:
                for ci, cname in enumerate(b.table.columns):
                    c = Col(b.name, cname)
                    c.idx = b.offset + ci
                    items.append(SelectItem(expr=c, alias=None))
        else:
            items.append(it)
    for it in items:
        resolve_expr(it.expr, scope, True, "SELECT")
    names = [output_name(it) for it in items]

    if q.where is not None:
        resolve_expr(q.where, scope, False, "WHERE")
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            continue
        resolve_expr(g, scope, False, "GROUP BY")

    # resolve GROUP BY positional / alias references
    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(items):
                raise SqlError("GROUP BY position %d is out of range" % pos)
            ge = items[pos - 1].expr
            if contains_agg(ge):
                raise SqlError("Cannot GROUP BY an aggregate")
            group_exprs.append(ge)
        else:
            group_exprs.append(g)

    # ORDER BY: map to select item index or expression
    order_specs = []  # (kind, payload, desc, nulls_first)
    for (e, desc, nf) in q.order_by:
        target = None
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(items):
                raise SqlError("ORDER BY position %d is out of range" % e.value)
            target = ("item", e.value - 1)
        elif isinstance(e, Col) and e.qual is None:
            matches = [i for i, it in enumerate(items) if it.alias is not None and it.alias == e.name]
            if not matches:
                matches = [i for i, it in enumerate(items)
                           if it.alias is not None and it.alias.lower() == e.name.lower()]
            if len(matches) == 1:
                target = ("item", matches[0])
            elif len(matches) > 1:
                raise SqlError("Ambiguous ORDER BY reference: %s" % e.name)
        if target is None:
            # match by expression text to select items (e.g. ORDER BY SUM(x))
            try:
                resolve_expr(e, scope, True, "ORDER BY")
            except SqlError:
                matches = [i for i, it in enumerate(items) if names[i] == e.name] \
                    if isinstance(e, Col) and e.qual is None else []
                if len(matches) == 1:
                    target = ("item", matches[0])
                else:
                    raise
            if target is None:
                ek = e.key()
                for i, it in enumerate(items):
                    if it.expr.key() == ek:
                        target = ("item", i)
                        break
            if target is None:
                target = ("expr", e)
        order_specs.append((target, desc, nf))

    is_agg = bool(group_exprs) or q.having is not None or \
        any(contains_agg(it.expr) for it in items) or \
        any(t[0] == "expr" and contains_agg(t[1]) for t, _, _ in order_specs)

    if q.having is not None:
        # HAVING may reference select aliases
        q.having = substitute_aliases(q.having, items, scope)
        resolve_expr(q.having, scope, True, "HAVING")

    ev = Evaluator(ctx)
    if q.where is not None:
        rows = [r for r in rows if truthy(ev.eval(q.where, r))]

    results = []  # list of (values, order_keys)
    if is_agg:
        gkeys = set(g.key() for g in group_exprs)

        def check(e, clause):
            if isinstance(e, Agg):
                return
            if e.key() in gkeys:
                return
            if isinstance(e, Col):
                raise SqlError("Column '%s' must appear in the GROUP BY clause or be used in "
                               "an aggregate function (%s)" % (
                                   (e.qual + "." if e.qual else "") + e.name, clause))
            for ch in children(e):
                check(ch, clause)

        for it in items:
            check(it.expr, "SELECT")
        if q.having is not None:
            check(q.having, "HAVING")
        for t, _, _ in order_specs:
            if t[0] == "expr":
                check(t[1], "ORDER BY")

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                k = tuple(hashable(ev.eval(g, r)) for g in group_exprs)
                lst = groups.get(k)
                if lst is None:
                    groups[k] = lst = []
                    order.append(k)
                lst.append(r)
            if not q.order_by:
                order.sort(key=lambda k: tuple(sort_key(unhash(v)) for v in k))
        else:
            groups[()] = rows
            order.append(())
        ctxs = []
        for k in order:
            grows = groups[k]
            gev = Evaluator(ctx)
            gev.group_rows = grows
            rep = grows[0] if grows else [None] * scope.width
            if q.having is not None and not truthy(gev.eval(q.having, rep)):
                continue
            ctxs.append((gev, rep))
    else:
        ctxs = [(ev, r) for r in rows]

    windows = []
    seen_w = set()
    for e in [it.expr for it in items] + [t[1] for t, _, _ in order_specs if t[0] == "expr"]:
        for n in walk(e):
            if isinstance(n, Window) and id(n) not in seen_w:
                seen_w.add(id(n))
                windows.append(n)
    win_vals = [dict() for _ in ctxs]
    if windows:
        compute_windows(windows, ctxs, win_vals)
    for i, (cev, r) in enumerate(ctxs):
        cev.win = win_vals[i]
        vals = [cev.eval(it.expr, r) for it in items]
        okeys = [vals[t[1]] if t[0] == "item" else cev.eval(t[1], r)
                 for t, _, _ in order_specs]
        results.append((vals, okeys))

    if q.distinct:
        seen = set()
        uniq = []
        for vals, okeys in results:
            k = tuple(hashable(v) for v in vals)
            if k not in seen:
                seen.add(k)
                uniq.append((vals, okeys))
        results = uniq

    for i in range(len(order_specs) - 1, -1, -1):
        _, desc, nf = order_specs[i]
        if nf is None:
            results.sort(key=lambda x: sort_key(x[1][i]), reverse=desc)
        else:
            nonnull = [x for x in results if x[1][i] is not None]
            nulls = [x for x in results if x[1][i] is None]
            nonnull.sort(key=lambda x: sort_key(x[1][i]), reverse=desc)
            results = nulls + nonnull if nf else nonnull + nulls

    start = q.offset or 0
    results = results[start:]
    if q.limit is not None:
        results = results[:q.limit]
    return names, [vals for vals, _ in results]


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

_AVG15 = None


def round15(v):
    """Round a computed average to 15 significant digits (double precision
    style output, e.g. 966.666666666667)."""
    global _AVG15
    if _AVG15 is None:
        import decimal
        _AVG15 = decimal.Context(prec=15)
    r = _AVG15.create_decimal(v).normalize()
    if r == r.to_integral_value():
        return int(r)
    return r


def _cmp_sk(a, b):
    return (a > b) - (a < b)


def _order_cmp(order):
    """Comparator over (pkeys, okeys) tuples; NULLs last unless NULLS FIRST."""
    def cmp(x, y):
        for a, b in zip(x[0], y[0]):
            c = _cmp_sk(sort_key(a), sort_key(b))
            if c:
                return c
        for i, (_, desc, nf) in enumerate(order):
            a, b = x[1][i], y[1][i]
            if a is None or b is None:
                if a is None and b is None:
                    continue
                c = 1 if a is None else -1
                return -c if nf else c
            c = _cmp_sk(sort_key(a), sort_key(b))
            if c:
                return -c if desc else c
        return 0
    return cmp


def _num(v, func):
    if isinstance(v, bool):
        return int(v)
    if is_num(v):
        return v
    n = try_number(v) if isinstance(v, str) else None
    if n is None:
        raise SqlError("%s requires a numeric column" % func)
    return n


class _AggState:
    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = None
        self.best = None

    def add(self, v, is_star=False):
        if is_star:
            self.count += 1
            return
        if v is None:
            return
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            n = _num(v, f)
            self.total = n if self.total is None else self.total + n
        elif f == "MIN":
            if self.best is None or sort_key(v) < sort_key(self.best):
                self.best = v
        elif f == "MAX":
            if self.best is None or sort_key(v) > sort_key(self.best):
                self.best = v

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if f == "SUM":
            return None if self.total is None else float_like(self.total)
        if f == "AVG":
            if self.total is None or self.count == 0:
                return None
            return round15(Decimal(self.total) / Decimal(self.count))
        return self.best


def _frame_bounds(w, n, peers_start, peers_end, ovals):
    """Return list of (lo, hi) inclusive frame indices for positions 0..n-1."""
    if w.frame is None:
        if not w.order:
            return [(0, n - 1)] * n
        return [(0, peers_end[j]) for j in range(n)]
    mode, start, end = w.frame
    out = []
    if mode == "ROWS":
        for j in range(n):
            out.append((_rows_bound(start, j, n), _rows_bound(end, j, n)))
        return out
    # RANGE
    desc = w.order[0][1] if w.order else False
    for j in range(n):
        out.append((_range_bound(start, j, n, peers_start, peers_end, ovals, desc, True),
                    _range_bound(end, j, n, peers_start, peers_end, ovals, desc, False)))
    return out


def _rows_bound(b, j, n):
    k, off = b
    if k == "UP":
        return 0
    if k == "UF":
        return n - 1
    if k == "CR":
        return j
    if k == "NP":
        return j - off
    return j + off


def _range_bound(b, j, n, ps, pe, ovals, desc, is_start):
    k, off = b
    if k == "UP":
        return 0
    if k == "UF":
        return n - 1
    if k == "CR":
        return ps[j] if is_start else pe[j]
    # numeric offset on the single ORDER BY key
    v = ovals[j]
    if v is None:
        return ps[j] if is_start else pe[j]
    v = _num(v, "RANGE")
    sign = -1 if k == "NP" else 1
    if desc:
        sign = -sign
    target = v + sign * off

    def before(x):  # x sorts strictly before target in the window order
        if x is None:
            return False
        x = _num(x, "RANGE")
        return x > target if desc else x < target

    def after(x):
        if x is None:
            return True
        x = _num(x, "RANGE")
        return x < target if desc else x > target

    if is_start:
        i = 0
        while i < n and before(ovals[i]):
            i += 1
        return i
    i = n - 1
    while i >= 0 and after(ovals[i]):
        i -= 1
    return i


def compute_windows(windows, ctxs, win_vals):
    import functools
    n = len(ctxs)
    perm = list(range(n))  # current processing order (carried between windows)
    for w in windows:
        pk = [tuple(cev.eval(p, r) for p in w.partition) for cev, r in ctxs]
        ok = [tuple(cev.eval(o[0], r) for o in w.order) for cev, r in ctxs]
        if w.partition or w.order:
            cmp = _order_cmp(w.order)
            perm.sort(key=functools.cmp_to_key(lambda a, b: cmp((pk[a], ok[a]), (pk[b], ok[b]))))
        # split into partitions
        parts = []
        cur = []
        curk = None
        for idx in perm:
            k = tuple(hashable(v) for v in pk[idx])
            if cur and k != curk:
                parts.append(cur)
                cur = []
            curk = k
            cur.append(idx)
        if cur:
            parts.append(cur)
        okey_cmp = _order_cmp(w.order)
        for P in parts:
            m = len(P)
            # peer groups
            ps = [0] * m
            pe = [0] * m
            g = 0
            for j in range(1, m + 1):
                if j == m or okey_cmp(((), ok[P[j]]), ((), ok[P[j - 1]])) != 0:
                    for t in range(g, j):
                        ps[t] = g
                        pe[t] = j - 1
                    g = j
            if w.func in RANK_FUNCS:
                dense = 0
                for j in range(m):
                    if j == 0 or ps[j] == j:
                        dense += 1
                    if w.func == "ROW_NUMBER":
                        v = j + 1
                    elif w.func == "RANK":
                        v = ps[j] + 1
                    else:
                        v = dense
                    win_vals[P[j]][id(w)] = v
                continue
            star = w.arg is None
            vals = [None] * m if star else [ctxs[i][0].eval(w.arg, ctxs[i][1]) for i in P]
            ovals = [ok[i][0] if ok[i] else None for i in P]
            bounds = _frame_bounds(w, m, ps, pe, ovals)
            if all(lo <= 0 for lo, _ in bounds) and \
                    all(bounds[j][1] <= bounds[j + 1][1] for j in range(m - 1)):
                st = _AggState(w.func)
                upto = -1
                for j in range(m):
                    hi = min(bounds[j][1], m - 1)
                    while upto < hi:
                        upto += 1
                        st.add(vals[upto], star)
                    win_vals[P[j]][id(w)] = st.result()
            else:
                cache = {}
                for j in range(m):
                    lo, hi = max(bounds[j][0], 0), min(bounds[j][1], m - 1)
                    key = (lo, hi)
                    if key not in cache:
                        st = _AggState(w.func)
                        for t in range(lo, hi + 1):
                            st.add(vals[t], star)
                        cache[key] = st.result()
                    win_vals[P[j]][id(w)] = cache[key]


def substitute_aliases(e, items, scope):
    """Replace bare column references in HAVING that refer to select aliases
    (and are not real columns) with the aliased expression."""
    if isinstance(e, Col) and e.qual is None:
        try:
            scope.resolve(e)
            return e
        except SqlError:
            for it in items:
                if it.alias is not None and it.alias.lower() == e.name.lower():
                    return it.expr
            resolve_col(e, scope)
            return e
    for attr in ("left", "right", "operand", "expr", "pattern", "lo", "hi"):
        if hasattr(e, attr) and isinstance(getattr(e, attr), Node):
            setattr(e, attr, substitute_aliases(getattr(e, attr), items, scope))
    if isinstance(e, InList):
        e.items = [substitute_aliases(i, items, scope) for i in e.items]
    return e


def hashable(v):
    if is_num(v):
        return ("n", v)
    return ("o", v)


def unhash(v):
    return v[1]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def cell(v):
        s = format_value(v)
        if s is None:
            s = "NULL"
        return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    header = [n.replace("|", "\\|") for n in names]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max([len(header[i])] + [len(r[i]) for r in body] + [1]) for i in range(len(names))]
    lines = ["| " + " | ".join(header[i].ljust(widths[i]) for i in range(len(names))) + " |",
             "|" + "|".join("-" * (widths[i] + 2) for i in range(len(names))) + "|"]
    for r in body:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(len(names))) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8-sig") as f:
                return f.read()
    except (OSError, ValueError):
        pass
    return arg


def run(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over data files (CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2).")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path for CSV output")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge all files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")

    try:
        if args.data is not None and not os.path.isdir(args.data):
            raise SqlError("Data directory not found: %s" % args.data)
        shards = []
        for spec in args.sharded:
            name, sep, pattern = spec.partition("=")
            name = name.strip()
            if not sep or not name or not pattern:
                raise SqlError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
            shards.append((name, pattern))
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise SqlError("Empty query")
        q = Parser(sql).parse()
        tables = discover_tables(args.data) if args.data is not None else {}
        for name, pattern in shards:
            lname = name.lower()
            for k in [k for k in tables if k.lower() == lname]:
                del tables[k]
            tables[name] = [ShardedTable(name, pattern)]
        names, rows = execute_stmt(q, Ctx(tables, {}, []))
    except GROUPED_ERRORS as e:
        sys.stderr.write("Error: %s (%s): %s\n" % (e.group, e.kind, e))
        return e.code
    except SqlError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: query is too deeply nested\n")
        return 1

    sys.stdout.write(to_markdown(names, rows) + "\n")
    if args.out:
        try:
            write_csv(args.out, names, rows)
        except OSError as e:
            sys.stderr.write("Error: cannot write output: %s\n" % e)
            return 1
    return 0


if __name__ == "__main__":
    rc = run()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        rc = rc or 1
    if _PQ is not None:
        # Skip interpreter/C++ static teardown once pyarrow was loaded: its
        # thread pools can abort ("terminate called ...") during shutdown.
        os._exit(rc)
    sys.exit(rc)
