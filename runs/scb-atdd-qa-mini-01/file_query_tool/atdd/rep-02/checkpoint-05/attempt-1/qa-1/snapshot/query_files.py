#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV,
Parquet, JSON, JSONL; optionally gz/bz2 compressed)."""
import argparse
import bz2
import csv
import decimal
import functools
import glob
import gzip
import io
import json
import math
import os
import re
import sys


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""

    code = 3

    def __init__(self, kind, msg):
        super().__init__(f"WINDOW_ERROR {kind}: {msg}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""

    code = 4

    def __init__(self, kind, msg):
        super().__init__(f"CTE_ERROR {kind}: {msg}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""

    code = 5

    def __init__(self, kind, msg):
        super().__init__(f"SUBQUERY_ERROR {kind}: {msg}")
        self.kind = kind


class UnknownColumn(QueryError):
    pass


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# ============================================================== tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "CROSS", "TRUE", "FALSE", "WITH", "UNION",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<id>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><=|>=|<>|!=|==|=|<|>)
  | (?P<punct>[(),.*;+/%-])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "num":
            toks.append(Tok("num", float(text) if "." in text else int(text), pos))
        elif kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), pos))
        elif kind == "qid":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            toks.append(Tok("id", inner, pos))
        elif kind == "id":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), pos))
            else:
                toks.append(Tok("id", text, pos))
        elif kind == "op":
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            toks.append(Tok("op", text, pos))
        elif kind == "punct":
            toks.append(Tok("punct", text, pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# ============================================================== AST

class Lit:
    def __init__(self, value):
        self.value = value


class Col:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier  # str or None
        self.name = name


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class Agg:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # upper-case
        self.arg = arg  # Star or expression
        self.distinct = distinct
        self.filter = filter  # None or condition expression


class Subquery:
    """Scalar subquery."""

    def __init__(self, query):
        self.query = query


class Exists:
    def __init__(self, query):
        self.query = query


class InSubquery:
    def __init__(self, expr, query, negated):
        self.expr = expr
        self.query = query
        self.negated = negated


class Window:
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # upper-case
        self.arg = arg  # Star, expression or None (ranking functions)
        self.partition = partition  # list of expressions
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, (start_kind, n), (end_kind, n))


def contains_window(e):
    if isinstance(e, Window):
        return True
    if isinstance(e, Agg):
        return contains_window(e.arg)
    if isinstance(e, BinOp):
        return contains_window(e.left) or contains_window(e.right)
    if isinstance(e, (Not, Neg)):
        return contains_window(e.expr)
    if isinstance(e, Like):
        return contains_window(e.expr) or contains_window(e.pattern)
    if isinstance(e, IsNull):
        return contains_window(e.expr)
    if isinstance(e, InList):
        return contains_window(e.expr) or any(contains_window(i) for i in e.items)
    if isinstance(e, InSubquery):
        return contains_window(e.expr)
    return False


def collect_windows(e, out):
    if isinstance(e, Window):
        out.append(e)
    elif isinstance(e, BinOp):
        collect_windows(e.left, out)
        collect_windows(e.right, out)
    elif isinstance(e, (Not, Neg)):
        collect_windows(e.expr, out)
    elif isinstance(e, Like):
        collect_windows(e.expr, out)
        collect_windows(e.pattern, out)
    elif isinstance(e, IsNull):
        collect_windows(e.expr, out)
    elif isinstance(e, InList):
        collect_windows(e.expr, out)
        for i in e.items:
            collect_windows(i, out)
    elif isinstance(e, InSubquery):
        collect_windows(e.expr, out)
    return out


class BinOp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Not:
    def __init__(self, expr):
        self.expr = expr


class Like:
    def __init__(self, expr, pattern, negated):
        self.expr = expr
        self.pattern = pattern
        self.negated = negated


class InList:
    def __init__(self, expr, items, negated):
        self.expr = expr
        self.items = items
        self.negated = negated


class IsNull:
    def __init__(self, expr, negated):
        self.expr = expr
        self.negated = negated


class Neg:
    def __init__(self, expr):
        self.expr = expr


def expr_text(e):
    if isinstance(e, Lit):
        if e.value is None:
            return "NULL"
        if isinstance(e.value, str):
            return "'" + e.value.replace("'", "''") + "'"
        return str(e.value)
    if isinstance(e, Col):
        return e.name
    if isinstance(e, Star):
        return "*"
    if isinstance(e, Agg):
        inner = "*" if isinstance(e.arg, Star) else expr_text_full(e.arg)
        text = f"{e.func}({'DISTINCT ' if e.distinct else ''}{inner})"
        if e.filter is not None:
            text += f" FILTER (WHERE {expr_text_full(e.filter)})"
        return text
    if isinstance(e, Window):
        if e.arg is None:
            inner = ""
        elif isinstance(e.arg, Star):
            inner = "*"
        else:
            inner = expr_text_full(e.arg)
        return f"{e.func}({inner}) OVER (...)"
    return expr_text_full(e)


def expr_text_full(e):
    if isinstance(e, Col):
        return f"{e.qualifier}.{e.name}" if e.qualifier else e.name
    if isinstance(e, BinOp):
        return f"{expr_text_full(e.left)} {e.op} {expr_text_full(e.right)}"
    if isinstance(e, Not):
        return f"NOT {expr_text_full(e.expr)}"
    if isinstance(e, Neg):
        return f"-{expr_text_full(e.expr)}"
    if isinstance(e, Like):
        return f"{expr_text_full(e.expr)} {'NOT ' if e.negated else ''}LIKE {expr_text_full(e.pattern)}"
    if isinstance(e, IsNull):
        return f"{expr_text_full(e.expr)} IS {'NOT ' if e.negated else ''}NULL"
    if isinstance(e, InList):
        items = ", ".join(expr_text_full(i) for i in e.items)
        return f"{expr_text_full(e.expr)} {'NOT ' if e.negated else ''}IN ({items})"
    if isinstance(e, InSubquery):
        return f"{expr_text_full(e.expr)} {'NOT ' if e.negated else ''}IN (SELECT ...)"
    if isinstance(e, Subquery):
        return "(SELECT ...)"
    if isinstance(e, Exists):
        return "EXISTS (SELECT ...)"
    if isinstance(e, (Lit, Star, Agg, Window)):
        return expr_text(e)
    return "?"


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, BinOp):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, (Not, Neg)):
        return contains_agg(e.expr)
    if isinstance(e, Like):
        return contains_agg(e.expr) or contains_agg(e.pattern)
    if isinstance(e, IsNull):
        return contains_agg(e.expr)
    if isinstance(e, InList):
        return contains_agg(e.expr) or any(contains_agg(i) for i in e.items)
    if isinstance(e, InSubquery):
        return contains_agg(e.expr)
    return False


def iter_cols_outside_agg(e):
    if isinstance(e, Col):
        yield e
    elif isinstance(e, BinOp):
        yield from iter_cols_outside_agg(e.left)
        yield from iter_cols_outside_agg(e.right)
    elif isinstance(e, (Not, Neg)):
        yield from iter_cols_outside_agg(e.expr)
    elif isinstance(e, Like):
        yield from iter_cols_outside_agg(e.expr)
        yield from iter_cols_outside_agg(e.pattern)
    elif isinstance(e, IsNull):
        yield from iter_cols_outside_agg(e.expr)
    elif isinstance(e, InList):
        yield from iter_cols_outside_agg(e.expr)
        for i in e.items:
            yield from iter_cols_outside_agg(i)
    elif isinstance(e, InSubquery):
        yield from iter_cols_outside_agg(e.expr)


# ============================================================== parser

class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias or None)
        self.from_table = None  # (name, alias, subquery or None) or None
        self.joins = []  # (kind, (name, alias, subquery), on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None
        self.ctes = None  # None or list of CteDef
        self.recursive = False


class SetQuery:
    """A chain of SELECTs combined with UNION [ALL]."""

    def __init__(self, parts, alls):
        self.parts = parts  # list of Query
        self.alls = alls  # list of bool, len(parts) - 1
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = None
        self.recursive = False


class CteDef:
    def __init__(self, name, columns, query):
        self.name = name
        self.columns = columns  # None or list of names
        self.query = query


CLAUSE_STOP = {"FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "OFFSET",
               "INNER", "LEFT", "RIGHT", "FULL", "JOIN", "ON", "CROSS", "OUTER"}

NON_ALIAS_WORDS = {"FILTER", "EXCEPT", "INTERSECT"}


class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    # helpers
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *words, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in words

    def accept_kw(self, *words):
        if self.is_kw(*words):
            return self.next().value
        return None

    def expect_kw(self, word):
        if not self.is_kw(word):
            self.error(f"Expected {word}")
        return self.next()

    def is_punct(self, p, k=0):
        t = self.peek(k)
        return t.kind == "punct" and t.value == p

    def accept_punct(self, p):
        if self.is_punct(p):
            self.next()
            return True
        return False

    def expect_punct(self, p):
        if not self.accept_punct(p):
            self.error(f"Expected '{p}'")

    def error(self, msg):
        t = self.peek()
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError(f"Syntax error: {msg}, got {got}")

    def cte_error(self, msg):
        t = self.peek()
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise CteError("INVALID_CTE_SYNTAX", f"{msg}, got {got}")

    def ident(self):
        t = self.peek()
        if t.kind == "id":
            self.next()
            return t.value
        self.error("Expected identifier")

    def alias_follows(self):
        t = self.peek()
        return t.kind == "id" and t.value.upper() not in NON_ALIAS_WORDS

    def starts_query(self, k=0):
        return self.is_kw("SELECT", "WITH", k=k)

    # grammar
    def parse(self):
        q = self.query_expr()
        while self.accept_punct(";"):
            pass
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return q

    def query_expr(self):
        ctes = None
        recursive = False
        if self.accept_kw("WITH"):
            recursive = self.accept_word("RECURSIVE")
            ctes = []
            names = set()
            while True:
                if self.peek().kind != "id":
                    self.cte_error("Expected CTE name")
                name = self.next().value
                if name.lower() in names:
                    raise CteError("INVALID_CTE_SYNTAX", f"Duplicate CTE name: {name}")
                names.add(name.lower())
                cols = None
                if self.accept_punct("("):
                    cols = []
                    while True:
                        if self.peek().kind != "id":
                            self.cte_error("Expected column name in CTE column list")
                        cols.append(self.next().value)
                        if not self.accept_punct(","):
                            break
                    if not self.accept_punct(")"):
                        self.cte_error("Expected ')' after CTE column list")
                if not self.accept_kw("AS"):
                    self.cte_error(f"Expected AS after CTE name {name}")
                if not self.accept_punct("("):
                    self.cte_error("Expected '(' before CTE query")
                if not self.starts_query():
                    self.cte_error("Expected SELECT in CTE body")
                body = self.query_expr()
                if not self.accept_punct(")"):
                    self.cte_error("Expected ')' after CTE query")
                ctes.append(CteDef(name, cols, body))
                if not self.accept_punct(","):
                    break
            if not self.starts_query():
                self.cte_error("Expected main query after WITH clause")
        q = self.set_expr()
        if ctes is not None:
            if q.ctes is not None:
                # nested WITH in main query: merge (inner shadows outer)
                q.ctes = ctes + q.ctes
                q.recursive = q.recursive or recursive
            else:
                q.ctes = ctes
                q.recursive = recursive
        return q

    def set_expr(self):
        if self.is_kw("WITH"):
            return self.query_expr()
        parts = [self.select_core()]
        alls = []
        while self.accept_kw("UNION"):
            alls.append(self.accept_word("ALL"))
            if not self.is_kw("SELECT"):
                self.error("Expected SELECT after UNION")
            parts.append(self.select_core())
        target = parts[0] if len(parts) == 1 else SetQuery(parts, alls)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            target.order_by.append(self.order_item())
            while self.accept_punct(","):
                target.order_by.append(self.order_item())
        while self.is_kw("LIMIT", "OFFSET"):
            which = self.next().value
            t = self.next()
            if t.kind != "num" or not isinstance(t.value, int):
                raise QueryError(f"{which} requires a nonnegative integer")
            if which == "LIMIT":
                if target.limit is not None:
                    self.error("Duplicate LIMIT")
                target.limit = t.value
            else:
                if target.offset is not None:
                    self.error("Duplicate OFFSET")
                target.offset = t.value
        return target

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select.append(self.select_item())
        while self.accept_punct(","):
            q.select.append(self.select_item())
        if not self.accept_kw("FROM"):
            if self.is_kw("WHERE", "GROUP", "HAVING", "JOIN", "INNER", "LEFT",
                          "RIGHT", "FULL", "CROSS"):
                self.error("Expected FROM")
            return q
        q.from_table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER"):
                self.next()
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            elif self.is_kw("CROSS"):
                self.next()
                self.expect_kw("JOIN")
                q.joins.append(("CROSS", self.table_ref(), None))
                continue
            else:
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            self.expect_kw("ON")
            on = self.expr()
            q.joins.append((kind, tref, on))
        if self.accept_kw("WHERE"):
            q.where = self.expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_punct(","):
                q.group_by.append(self.expr())
        if self.accept_kw("HAVING"):
            q.having = self.expr()
        return q

    def select_item(self):
        if self.is_punct("*"):
            self.next()
            return (Star(), None)
        if self.peek().kind == "id" and self.is_punct(".", 1):
            # possibly qualified star: a.b.*
            j = self.i
            parts = []
            while self.peek().kind == "id" and self.is_punct(".", 1):
                parts.append(self.next().value)
                self.next()
            if self.is_punct("*"):
                self.next()
                return (Star(".".join(parts)), None)
            self.i = j
        e = self.expr()
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind not in ("id", "str"):
                self.error("Expected alias")
            alias = t.value
        elif self.alias_follows():
            alias = self.next().value
        return (e, alias)

    def table_ref(self):
        if self.is_punct("(") and self.starts_query(1):
            self.next()
            sub = self.query_expr()
            self.expect_punct(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.alias_follows():
                alias = self.next().value
            if alias is None:
                return ("subquery", None, sub)
            return (alias, alias, sub)
        parts = [self.ident()]
        while self.accept_punct("."):
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.alias_follows():
            alias = self.next().value
        return (name, alias, None)

    def order_item(self):
        e = self.expr()
        desc = False
        d = self.accept_kw("ASC", "DESC")
        if d == "DESC":
            desc = True
        return (e, desc)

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
            return Not(self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        while True:
            t = self.peek()
            if t.kind == "op":
                self.next()
                left = BinOp(t.value, left, self.additive())
            elif self.is_kw("LIKE"):
                self.next()
                left = Like(left, self.additive(), False)
            elif self.is_kw("NOT") and self.is_kw("LIKE", k=1):
                self.next()
                self.next()
                left = Like(left, self.additive(), True)
            elif self.is_in_kw(0):
                self.next()
                left = self.in_rhs(left, False)
            elif self.is_kw("NOT") and self.is_in_kw(1):
                self.next()
                self.next()
                left = self.in_rhs(left, True)
            elif self.is_kw("IS"):
                self.next()
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
            else:
                return left

    def is_in_kw(self, k):
        t = self.peek(k)
        return (t.kind in ("id", "kw") and isinstance(t.value, str)
                and t.value.upper() == "IN" and self.is_punct("(", k + 1))

    def in_rhs(self, left, negated):
        if self.is_punct("(") and self.starts_query(1):
            self.next()
            sub = self.query_expr()
            self.expect_punct(")")
            return InSubquery(left, sub, negated)
        return InList(left, self.in_items(), negated)

    def in_items(self):
        self.expect_punct("(")
        items = [self.expr()]
        while self.accept_punct(","):
            items.append(self.expr())
        self.expect_punct(")")
        return items

    def additive(self):
        left = self.multiplicative()
        while self.is_punct("+") or self.is_punct("-"):
            op = self.next().value
            left = BinOp(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_punct("*") or self.is_punct("/") or self.is_punct("%"):
            op = self.next().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        if self.accept_punct("-"):
            return Neg(self.unary())
        if self.accept_punct("+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.peek()
        if t.kind == "num":
            self.next()
            return Lit(t.value)
        if t.kind == "str":
            self.next()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.next()
            return Lit(t.value == "TRUE")
        if self.is_punct("(") and self.starts_query(1):
            self.next()
            sub = self.query_expr()
            self.expect_punct(")")
            return Subquery(sub)
        if self.accept_punct("("):
            e = self.expr()
            self.expect_punct(")")
            return e
        if t.kind == "id" and t.value.upper() == "EXISTS" and self.is_punct("(", 1):
            self.next()
            self.next()
            if not self.starts_query():
                self.error("Expected SELECT in EXISTS")
            sub = self.query_expr()
            self.expect_punct(")")
            return Exists(sub)
        if t.kind == "id":
            if t.value.upper() in RANKING and self.is_punct("(", 1):
                func = self.next().value.upper()
                self.next()
                if not self.is_punct(")"):
                    raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
                self.next()
                if not self.is_over():
                    raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
                return self.window_spec(func, None)
            if t.value.upper() in AGGREGATES and self.is_punct("(", 1):
                func = self.next().value.upper()
                self.next()
                distinct = bool(self.accept_kw("DISTINCT"))
                if self.is_punct("*"):
                    if func != "COUNT":
                        self.error(f"{func}(*) is not allowed")
                    self.next()
                    arg = Star()
                else:
                    arg = self.expr()
                    if contains_window(arg):
                        raise WindowError("NESTED_WINDOW_ERROR",
                                          "Window functions cannot be nested")
                self.expect_punct(")")
                filt = None
                if self.is_word("FILTER") and self.is_punct("(", 1):
                    self.next()
                    self.next()
                    self.expect_kw("WHERE")
                    filt = self.expr()
                    self.expect_punct(")")
                    if contains_agg(filt):
                        raise QueryError("Aggregate functions are not allowed in FILTER")
                    if contains_window(filt):
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "Window functions are not allowed in FILTER")
                if self.is_over():
                    if filt is not None:
                        raise QueryError("FILTER is not supported with window functions")
                    if distinct:
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "DISTINCT is not supported in window functions")
                    return self.window_spec(func, arg)
                if not isinstance(arg, Star) and contains_agg(arg):
                    raise QueryError("Nested aggregate calls are not allowed")
                return Agg(func, arg, distinct, filt)
            if t.value.upper() == "OVER" and self.is_punct("(", 1):
                raise WindowError("INVALID_WINDOW_SPEC", "OVER must follow a window function")
            if self.is_punct("(", 1):
                raise QueryError(f"Unsupported function: {t.value}")
            parts = [self.next().value]
            while self.is_punct(".") and self.peek(1).kind == "id":
                self.next()
                parts.append(self.next().value)
            if len(parts) == 1:
                return Col(None, parts[0])
            return Col(".".join(parts[:-1]), parts[-1])
        self.error("Expected expression")

    # window functions
    def is_over(self):
        t = self.peek()
        return t.kind == "id" and t.value.upper() == "OVER"

    def is_word(self, word, k=0):
        t = self.peek(k)
        return t.kind in ("id", "kw") and isinstance(t.value, str) and t.value.upper() == word

    def accept_word(self, word):
        if self.is_word(word):
            self.next()
            return True
        return False

    def window_spec(self, func, arg):
        self.next()  # OVER
        if not self.accept_punct("("):
            raise WindowError("INVALID_WINDOW_SPEC", "Expected '(' after OVER")
        partition = []
        order = []
        frame = None
        try:
            if self.accept_word("PARTITION"):
                self.expect_kw("BY")
                partition.append(self.expr())
                while self.accept_punct(","):
                    partition.append(self.expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_punct(","):
                    order.append(self.order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in partition + [o for o, _ in order]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
        if self.is_word("ROWS") or self.is_word("RANGE"):
            frame = self.frame_clause()
        if not self.accept_punct(")"):
            t = self.peek()
            got = "end of query" if t.kind == "eof" else repr(t.value)
            raise WindowError("INVALID_WINDOW_SPEC", f"Unexpected {got} in window specification")
        return Window(func, arg, partition, order, frame)

    def frame_bound(self):
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("UP", None)
            if self.accept_word("FOLLOWING"):
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_word("CURRENT"):
            if not self.accept_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            return ("CR", 0)
        t = self.peek()
        if t.kind == "num":
            self.next()
            if not isinstance(t.value, int):
                raise WindowError("FRAME_ERROR", "Frame offset must be a nonnegative integer")
            if self.accept_word("PRECEDING"):
                return ("P", t.value)
            if self.accept_word("FOLLOWING"):
                return ("F", t.value)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound")

    def frame_clause(self):
        mode = self.next().value.upper()
        if self.accept_word("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CR", 0)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")

        def rank(b):
            k, n = b
            if k == "UP":
                return float("-inf")
            if k == "UF":
                return float("inf")
            if k == "P":
                return -n
            if k == "F":
                return n
            return 0

        if rank(start) > rank(end) or (start[0] == "CR" and end[0] == "P") or (
                start[0] == "F" and end[0] in ("CR", "P")):
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        return (mode, start, end)


# ============================================================== data loading

def convert_value(s):
    if s is None:
        return None
    if s == "":
        return None
    t = s.strip()
    if re.fullmatch(r"[+-]?\d+", t):
        try:
            return int(t)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", t):
        try:
            return float(t)
        except ValueError:
            pass
    return s


FORMATS = ("csv", "tsv", "parquet", "jsonl", "json")
COMPRESSIONS = ("gz", "bz2")


def split_data_filename(fn):
    """Return (stem, format, compression) or None if unsupported."""
    lower = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if lower.endswith("." + c):
            comp = c
            fn = fn[: -(len(c) + 1)]
            lower = lower[: -(len(c) + 1)]
            break
    for f in FORMATS:
        if lower.endswith("." + f) and len(lower) > len(f) + 1:
            return fn[: -(len(f) + 1)], f, comp
    return None


def open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def native_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        if math.isnan(v):
            return None
        return v
    if isinstance(v, (int, str)):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, decimal.Decimal):
        return float(v) if v != v.to_integral_value() else int(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    return str(v)


def read_delimited(raw, path, delimiter):
    text = raw.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError(f"Invalid file (missing header): {path}")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise QueryError(f"Invalid file (missing header): {path}")
    rows = []
    n = len(header)
    for rec in reader:
        if not rec:
            continue
        vals = [None if v.strip().upper() == "NULL" else convert_value(v)
                for v in rec[:n]]
        if len(vals) < n:
            vals += [None] * (n - len(vals))
        rows.append(vals)
    return header, rows


def records_to_table(records, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError(f"Invalid JSON records in {path}")
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[native_value(r.get(c)) for c in header] for r in records]
    return header, rows


def read_json(raw, path, lines):
    text = raw.decode("utf-8-sig")
    if not lines:
        try:
            data = json.loads(text)
        except ValueError:
            lines = True  # fall back to JSON lines
    if lines:
        records = []
        for i, line in enumerate(text.splitlines()):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError as e:
                raise QueryError(f"Invalid JSON in {path} line {i + 1}: {e}")
        return records_to_table(records, path)
    if isinstance(data, list):
        return records_to_table(data, path)
    if isinstance(data, dict):
        if not data:
            raise QueryError(f"Invalid JSON file (no columns): {path}")
        if all(isinstance(v, dict) for v in data.values()):
            # pandas-style {"col": {"0": v, ...}}
            keys = []
            kseen = set()
            for v in data.values():
                for k in v:
                    if k not in kseen:
                        kseen.add(k)
                        keys.append(k)
            header = list(data.keys())
            rows = [[native_value(data[c].get(k)) for c in header] for k in keys]
            return header, rows
        if all(isinstance(v, list) for v in data.values()):
            header = list(data.keys())
            n = max(len(v) for v in data.values())
            rows = [
                [native_value(data[c][i]) if i < len(data[c]) else None for c in header]
                for i in range(n)
            ]
            return header, rows
        # a single record
        return records_to_table([data], path)
    raise QueryError(f"Unsupported JSON structure in {path}")


_PYARROW_LOADED = [False]


def read_parquet(raw, path):
    try:
        import pyarrow.parquet as pq
        _PYARROW_LOADED[0] = True
    except ImportError:
        raise QueryError("Reading parquet files requires the 'pyarrow' package")
    try:
        table = pq.read_table(io.BytesIO(raw), use_threads=False)
    except Exception as e:
        raise QueryError(f"Invalid parquet file {path}: {e}")
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(len(header))]
    rows = [[native_value(c[i]) for c in cols] for i in range(table.num_rows)]
    return header, rows


def read_data_file(path, fmt, comp, allow_empty=False):
    try:
        with open_binary(path, comp) as f:
            raw = f.read()
    except (OSError, EOFError) as e:
        raise QueryError(f"Cannot read file {path}: {e}")
    if allow_empty and not raw.strip().lstrip(b"\xef\xbb\xbf").strip():
        return None
    try:
        if fmt == "csv":
            return read_delimited(raw, path, ",")
        if fmt == "tsv":
            return read_delimited(raw, path, "\t")
        if fmt == "json":
            return read_json(raw, path, lines=False)
        if fmt == "jsonl":
            return read_json(raw, path, lines=True)
        if fmt == "parquet":
            return read_parquet(raw, path)
    except UnicodeDecodeError as e:
        raise QueryError(f"Cannot decode file {path}: {e}")
    raise QueryError(f"Unsupported file format: {path}")


class Table:
    def __init__(self, name, allow_empty_sources=False):
        self.name = name
        # Sharded tables tolerate completely empty shard files (no rows,
        # no header); they contribute nothing to the table.
        self.allow_empty_sources = allow_empty_sources
        self.sources = []  # (path, fmt, comp)
        self._loaded = False
        self.columns = None
        self.rows = None

    def add_source(self, path, fmt, comp):
        self.sources.append((path, fmt, comp))

    def load(self):
        if self._loaded:
            return
        columns = None
        first = None
        rows = []
        for path, fmt, comp in self.sources:
            res = read_data_file(path, fmt, comp, self.allow_empty_sources)
            if res is None:
                continue
            header, frows = res
            if columns is None:
                columns, first = header, path
            elif header != columns:
                raise QueryError(
                    f"Column mismatch for table '{self.name}': {first} has "
                    f"columns {columns} but {path} has columns {header}"
                )
            rows.extend(frows)
        self.columns = columns if columns is not None else []
        self.rows = rows
        self._loaded = True


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError(f"Data directory not found: {data_dir}")
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            full = os.path.join(root, fn)
            rel_dir = os.path.relpath(root, data_dir)
            parts = [] if rel_dir == "." else rel_dir.split(os.sep)
            parts.append(stem)
            name = ".".join(p.replace(".", "_") for p in parts)
            key = name.lower()
            if key not in tables:
                tables[key] = Table(name)
            tables[key].add_source(full, fmt, comp)
    return tables


def parse_sharded_spec(spec):
    if "=" not in spec:
        raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
    name, pattern = spec.split("=", 1)
    name = name.strip()
    if not name or not pattern:
        raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
    return name, pattern


def sharded_table(name, pattern):
    table = Table(name, allow_empty_sources=True)
    matches = [p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p)]
    for path in sorted(matches):
        info = split_data_filename(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        table.add_source(path, fmt, comp)
    return table


def add_sharded_tables(tables, specs):
    for spec in specs or []:
        name, pattern = parse_sharded_spec(spec)
        tables[name.lower()] = sharded_table(name, pattern)
    return tables


# ============================================================== evaluation

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        nb = convert_value(b)
        if is_num(nb):
            return a, nb
        return str(a), b
    if isinstance(a, str) and is_num(b):
        na = convert_value(a)
        if is_num(na):
            return na, b
        return a, str(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return a, b
    return a, b


def compare(op, a, b):
    if a is None or b is None:
        return None
    a, b = coerce_pair(a, b)
    try:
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
    except TypeError:
        a, b = str(a), str(b)
        return compare(op, a, b)
    raise QueryError(f"Unknown operator {op}")


_like_cache = {}


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    pattern = str(pattern)
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        for ch in pattern:
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(format_value(value)) is not None


def arith(op, l, r):
    if op == "+":
        return l + r
    if op == "-":
        return l - r
    if op == "*":
        v = l * r
        return round(v, 10) if isinstance(v, float) else v
    if r == 0:
        raise QueryError("Division by zero")
    if op == "%":
        if isinstance(l, int) and isinstance(r, int):
            return int(math.fmod(l, r))
        return math.fmod(l, r)
    if isinstance(l, int) and isinstance(r, int) and l % r == 0:
        return l // r
    return float(format(l / r, ".15g"))


def truthy(v):
    if v is None:
        return None
    return bool(v)


class Scope:
    """Resolves column references for a FROM/JOIN source."""

    def __init__(self):
        self.sources = []  # list of (alias, table_name, columns, offset)
        self.width = 0

    def add(self, alias, table_name, columns):
        self.sources.append((alias, table_name, columns, self.width))
        self.width += len(columns)

    def resolve(self, col):
        name = col.name.lower()
        matches = []
        for alias, tname, columns, off in self.sources:
            if col.qualifier is not None:
                q = col.qualifier.lower()
                names = {alias.lower(), tname.lower()} if alias else {tname.lower()}
                if alias is None:
                    names.add(tname.split(".")[-1].lower())
                if q not in names:
                    continue
            for idx, c in enumerate(columns):
                if c.lower() == name:
                    matches.append((off + idx, c))
        if not matches:
            # exact case match fallback not needed; report
            ref = f"{col.qualifier}.{col.name}" if col.qualifier else col.name
            raise UnknownColumn(f"Unknown column: {ref}")
        if len(matches) > 1:
            ref = f"{col.qualifier}.{col.name}" if col.qualifier else col.name
            raise QueryError(f"Ambiguous column reference: {ref}")
        return matches[0]

    def star_columns(self, qualifier):
        out = []
        found = False
        for alias, tname, columns, off in self.sources:
            if qualifier is not None:
                q = qualifier.lower()
                names = {alias.lower(), tname.lower()} if alias else {tname.lower()}
                if alias is None:
                    names.add(tname.split(".")[-1].lower())
                if q not in names:
                    continue
            found = True
            for idx, c in enumerate(columns):
                out.append((off + idx, c))
        if qualifier is not None and not found:
            raise QueryError(f"Unknown table: {qualifier}")
        return out


class Ctx:
    """Execution context: visible tables and enclosing query rows."""

    def __init__(self, tables, outer=(), in_subquery=False, with_ctes=False):
        self.tables = tables
        self.outer = outer  # tuple of (scope, row), innermost first
        self.in_subquery = in_subquery
        self.with_ctes = with_ctes

    def derive(self, **kw):
        c = Ctx(self.tables, self.outer, self.in_subquery, self.with_ctes)
        for k, v in kw.items():
            setattr(c, k, v)
        return c


class Evaluator:
    def __init__(self, scope, ctx=None):
        self.scope = scope
        self.ctx = ctx if ctx is not None else Ctx({})
        self._col_cache = {}
        self.window_values = None
        self.cur_index = 0
        self.max_outer = 0  # deepest enclosing query referenced (0 = none)
        self._sub_cache = {}

    def col_ref(self, col):
        key = id(col)
        r = self._col_cache.get(key)
        if r is None:
            if isinstance(col, _IndexCol):
                r = (0, col.idx)
            else:
                try:
                    r = (0, self.scope.resolve(col)[0])
                except UnknownColumn as err:
                    r = None
                    for depth, (sc, _row) in enumerate(self.ctx.outer, 1):
                        try:
                            r = (depth, sc.resolve(col)[0])
                        except UnknownColumn:
                            continue
                        break
                    if r is None:
                        if self.ctx.in_subquery:
                            raise SubqueryError("INVALID_SUBQUERY_REFERENCE", str(err))
                        raise
                    if r[0] > self.max_outer:
                        self.max_outer = r[0]
            self._col_cache[key] = r
        return r

    def col_index(self, col):
        d, idx = self.col_ref(col)
        return idx if d == 0 else (d, idx)

    def run_subquery(self, q, row):
        key = id(q)
        hit = self._sub_cache.get(key)
        if hit is not None:
            return hit
        ctx2 = self.ctx.derive(outer=((self.scope, row),) + tuple(self.ctx.outer),
                               in_subquery=True)
        headers, rows, mo = execute_query(q, ctx2)
        if mo - 1 > self.max_outer:
            self.max_outer = mo - 1
        if mo == 0:
            self._sub_cache[key] = (headers, rows)
        return headers, rows

    def single_column(self, q, row, what):
        headers, rows = self.run_subquery(q, row)
        if len(headers) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"{what} must return exactly one column, got {len(headers)}")
        return rows

    def check(self, e, allow_agg, allow_window=False):
        """Validate column references and aggregate/window placement."""
        if isinstance(e, Col):
            self.col_index(e)
        elif isinstance(e, Window):
            if not allow_window:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are not allowed here")
            if e.arg is not None and not isinstance(e.arg, Star):
                self.check(e.arg, allow_agg)
            for p in e.partition:
                self.check(p, allow_agg)
            for o, _ in e.order:
                self.check(o, allow_agg)
        elif isinstance(e, Agg):
            if not allow_agg:
                raise QueryError("Aggregate functions are not allowed here")
            if not isinstance(e.arg, Star):
                self.check(e.arg, False)
            if e.filter is not None:
                self.check(e.filter, False)
        elif isinstance(e, BinOp):
            self.check(e.left, allow_agg, allow_window)
            self.check(e.right, allow_agg, allow_window)
        elif isinstance(e, (Not, Neg)):
            self.check(e.expr, allow_agg, allow_window)
        elif isinstance(e, Like):
            self.check(e.expr, allow_agg, allow_window)
            self.check(e.pattern, allow_agg, allow_window)
        elif isinstance(e, IsNull):
            self.check(e.expr, allow_agg, allow_window)
        elif isinstance(e, InList):
            self.check(e.expr, allow_agg, allow_window)
            for i in e.items:
                self.check(i, allow_agg, allow_window)
        elif isinstance(e, InSubquery):
            self.check(e.expr, allow_agg, allow_window)

    def eval(self, e, row, group=None):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            d, idx = self.col_ref(e)
            if d:
                orow = self.ctx.outer[d - 1][1]
                return None if orow is None else orow[idx]
            if row is None:
                return None
            return row[idx]
        if isinstance(e, Subquery):
            rows = self.single_column(e.query, row, "Scalar subquery")
            if not rows:
                return None
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    f"Scalar subquery returned {len(rows)} rows")
            return rows[0][0]
        if isinstance(e, Exists):
            _, rows = self.run_subquery(e.query, row)
            return len(rows) > 0
        if isinstance(e, InSubquery):
            v = self.eval(e.expr, row, group)
            rows = self.single_column(e.query, row, "IN subquery")
            if v is None:
                return None if rows else (True if e.negated else False)
            saw_null = False
            for r in rows:
                c = compare("=", v, r[0])
                if c is True:
                    return False if e.negated else True
                if c is None:
                    saw_null = True
            if saw_null:
                return None
            return True if e.negated else False
        if isinstance(e, Agg):
            if group is None:
                raise QueryError("Aggregate functions are not allowed here")
            return self.aggregate(e, group)
        if isinstance(e, Window):
            vals = self.window_values.get(id(e)) if self.window_values else None
            if vals is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed here")
            return vals[self.cur_index]
        if isinstance(e, BinOp):
            op = e.op
            if op == "AND":
                l = truthy(self.eval(e.left, row, group))
                if l is False:
                    return False
                r = truthy(self.eval(e.right, row, group))
                if r is False:
                    return False
                if l is None or r is None:
                    return None
                return True
            if op == "OR":
                l = truthy(self.eval(e.left, row, group))
                if l is True:
                    return True
                r = truthy(self.eval(e.right, row, group))
                if r is True:
                    return True
                if l is None or r is None:
                    return None
                return False
            l = self.eval(e.left, row, group)
            r = self.eval(e.right, row, group)
            if op in ("+", "-", "*", "/", "%"):
                if l is None or r is None:
                    return None
                l, r = coerce_pair(l, r)
                if not (is_num(l) and is_num(r)):
                    raise QueryError(f"Arithmetic on non-numeric values: {l!r} {op} {r!r}")
                return arith(op, l, r)
            return compare(op, l, r)
        if isinstance(e, Not):
            v = truthy(self.eval(e.expr, row, group))
            return None if v is None else not v
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            v = convert_value(v) if isinstance(v, str) else v
            if not is_num(v):
                raise QueryError("Cannot negate non-numeric value")
            return -v
        if isinstance(e, Like):
            m = like_match(self.eval(e.expr, row, group), self.eval(e.pattern, row, group))
            if m is None:
                return None
            return (not m) if e.negated else m
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negated else (v is None)
        if isinstance(e, InList):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            saw_null = False
            for item in e.items:
                r = compare("=", v, self.eval(item, row, group))
                if r is True:
                    return False if e.negated else True
                if r is None:
                    saw_null = True
            if saw_null:
                return None
            return True if e.negated else False
        raise QueryError("Unsupported expression")

    def aggregate(self, e, group):
        if e.filter is not None:
            group = [r for r in group if self.eval(e.filter, r) is True]
        if isinstance(e.arg, Star):
            return len(group)
        vals = [self.eval(e.arg, r) for r in group]
        vals = [v for v in vals if v is not None]
        if e.distinct:
            seen = []
            seen_set = set()
            for v in vals:
                k = (type(v).__name__ if not is_num(v) else "num", v)
                if k not in seen_set:
                    seen_set.add(k)
                    seen.append(v)
            vals = seen
        return agg_func(e.func, vals)


def numeric_value(func, v):
    if isinstance(v, str):
        nv = convert_value(v)
        if not is_num(nv):
            raise QueryError(f"{func} requires numeric values, got {v!r}")
        return nv
    if isinstance(v, bool) or not is_num(v):
        raise QueryError(f"{func} requires numeric values, got {v!r}")
    return v


def finish_avg(total, count):
    if count == 0:
        return None
    r = total / count
    r = float(format(r, ".15g"))
    if r.is_integer() and abs(r) < 1e15:
        return int(r)
    return r


def agg_func(func, vals):
    """Aggregate a list of non-null values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func == "AVG":
        return finish_avg(sum(numeric_value(func, v) for v in vals), len(vals))
    if func == "SUM":
        total = 0
        for v in vals:
            total += numeric_value(func, v)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    if func in ("MIN", "MAX"):
        key = functools.cmp_to_key(cmp_values)
        return min(vals, key=key) if func == "MIN" else max(vals, key=key)
    raise QueryError(f"Unsupported aggregate {func}")


def cmp_values(a, b):
    """Total ordering for non-null values."""
    a2, b2 = coerce_pair(a, b)
    try:
        if a2 < b2:
            return -1
        if a2 > b2:
            return 1
        return 0
    except TypeError:
        ra = 0 if is_num(a) else 1
        rb = 0 if is_num(b) else 1
        if ra != rb:
            return ra - rb
        sa, sb = str(a), str(b)
        return (sa > sb) - (sa < sb)


def same_expr(a, b, scope_eval):
    """Structural equality used for GROUP BY validation."""
    if type(a) is not type(b):
        return False
    if isinstance(a, Col):
        return scope_eval.col_index(a) == scope_eval.col_index(b)
    if isinstance(a, Lit):
        return a.value == b.value and type(a.value) is type(b.value)
    if isinstance(a, Star):
        return True
    if isinstance(a, Agg):
        if (a.filter is None) != (b.filter is None):
            return False
        if a.filter is not None and not same_expr(a.filter, b.filter, scope_eval):
            return False
        return a.func == b.func and a.distinct == b.distinct and same_expr(a.arg, b.arg, scope_eval)
    if isinstance(a, (Subquery, Exists)):
        return a is b
    if isinstance(a, InSubquery):
        return a is b
    if isinstance(a, BinOp):
        return a.op == b.op and same_expr(a.left, b.left, scope_eval) and same_expr(a.right, b.right, scope_eval)
    if isinstance(a, (Not, Neg)):
        return same_expr(a.expr, b.expr, scope_eval)
    if isinstance(a, Like):
        return a.negated == b.negated and same_expr(a.expr, b.expr, scope_eval) and same_expr(a.pattern, b.pattern, scope_eval)
    if isinstance(a, IsNull):
        return a.negated == b.negated and same_expr(a.expr, b.expr, scope_eval)
    if isinstance(a, InList):
        return (a.negated == b.negated and len(a.items) == len(b.items)
                and same_expr(a.expr, b.expr, scope_eval)
                and all(same_expr(x, y, scope_eval) for x, y in zip(a.items, b.items)))
    return False


def hash_key(values):
    out = []
    for v in values:
        if is_num(v):
            out.append(("n", float(v) if isinstance(v, float) and not v.is_integer() else v))
        elif v is None:
            out.append(("z", None))
        else:
            out.append((type(v).__name__, v))
    return tuple(out)


class MemTable:
    """An in-memory result set usable as a table (CTEs, derived tables)."""

    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = list(columns)
        self.rows = rows

    def load(self):
        pass


def query_table_refs(q, out=None):
    """Collect lower-cased table names referenced anywhere in a query."""
    if out is None:
        out = set()
    if isinstance(q, SetQuery):
        for part in q.parts:
            query_table_refs(part, out)
        for e, _ in q.order_by:
            expr_table_refs(e, out)
    else:
        trefs = []
        if q.from_table is not None:
            trefs.append(q.from_table)
        trefs.extend(t for _, t, _ in q.joins)
        for name, _alias, sub in trefs:
            if sub is not None:
                query_table_refs(sub, out)
            else:
                out.add(name.lower())
        exprs = [e for e, _ in q.select] + [q.where, q.having] + list(q.group_by)
        exprs += [e for e, _ in q.order_by] + [on for _, _, on in q.joins]
        for e in exprs:
            expr_table_refs(e, out)
    if q.ctes:
        for c in q.ctes:
            query_table_refs(c.query, out)
    return out


def expr_table_refs(e, out):
    if e is None:
        return
    if isinstance(e, (Subquery, Exists)):
        query_table_refs(e.query, out)
    elif isinstance(e, InSubquery):
        expr_table_refs(e.expr, out)
        query_table_refs(e.query, out)
    elif isinstance(e, BinOp):
        expr_table_refs(e.left, out)
        expr_table_refs(e.right, out)
    elif isinstance(e, (Not, Neg, IsNull)):
        expr_table_refs(e.expr, out)
    elif isinstance(e, Like):
        expr_table_refs(e.expr, out)
        expr_table_refs(e.pattern, out)
    elif isinstance(e, InList):
        expr_table_refs(e.expr, out)
        for i in e.items:
            expr_table_refs(i, out)
    elif isinstance(e, Agg):
        if not isinstance(e.arg, Star):
            expr_table_refs(e.arg, out)
        expr_table_refs(e.filter, out)
    elif isinstance(e, Window):
        if e.arg is not None and not isinstance(e.arg, Star):
            expr_table_refs(e.arg, out)


class LazyCte:
    """A CTE materialized on first use."""

    def __init__(self, cte, recursive, ctx):
        self.cte = cte
        self.name = cte.name
        self.recursive = recursive
        self.ctx = ctx  # set up after all CTEs are created
        self.columns = None
        self.rows = None
        self._state = 0  # 0 = pending, 1 = running, 2 = done

    def load(self):
        if self._state == 2:
            return
        if self._state == 1:
            raise CteError("CYCLIC_REFERENCE",
                           f"CTE '{self.name}' references itself through other CTEs")
        self._state = 1
        if self.recursive and self.name.lower() in query_table_refs(self.cte.query):
            headers, rows = run_recursive_cte(self.cte, self.ctx)
        else:
            headers, rows, _ = execute_query(self.cte.query, self.ctx)
            headers = apply_cte_columns(self.cte, headers)
        self.columns = headers
        self.rows = rows
        self._state = 2


def apply_cte_columns(cte, headers):
    if cte.columns is None:
        return list(headers)
    if len(cte.columns) != len(headers):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE '{cte.name}' has {len(headers)} columns but "
                       f"{len(cte.columns)} column names were specified")
    return list(cte.columns)


def run_recursive_cte(cte, ctx):
    q = cte.query
    me = cte.name.lower()
    if not isinstance(q, SetQuery):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"Recursive CTE '{cte.name}' must be of the form "
                       f"anchor UNION [ALL] recursive_member")
    anchors, recs = [], []
    for part in q.parts:
        (recs if me in query_table_refs(part) else anchors).append(part)
    if not anchors:
        raise CteError("INVALID_CTE_SYNTAX",
                       f"Recursive CTE '{cte.name}' has no non-recursive anchor member")
    dedup = not all(q.alls)
    # the anchor must not see the CTE itself
    anchor_ctx = ctx.derive(tables=dict(ctx.tables))
    anchor_ctx.tables.pop(me, None)
    headers = None
    result = []
    for part in anchors:
        h, rows, _ = execute_query(part, anchor_ctx)
        if headers is None:
            headers = h
        elif len(h) != len(headers):
            raise CteError("INVALID_CTE_SYNTAX",
                           "UNION members must have the same number of columns")
        result.extend(rows)
    headers = apply_cte_columns(cte, headers)
    seen = set()
    if dedup:
        uniq = []
        for r in result:
            k = hash_key(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        result = uniq
    working = result
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"Recursive CTE '{cte.name}' exceeded {MAX_RECURSION_DEPTH} iterations")
        rctx = ctx.derive(tables=dict(ctx.tables))
        rctx.tables[me] = MemTable(cte.name, headers, working)
        new = []
        for part in recs:
            h, rows, _ = execute_query(part, rctx)
            if len(h) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Recursive member must return the same number of "
                               "columns as the anchor member")
            new.extend(rows)
        if dedup:
            uniq = []
            for r in new:
                k = hash_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            new = uniq
        result.extend(new)
        if len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"Recursive CTE '{cte.name}' produced too many rows")
        working = new
    return headers, result


def bind_ctes(q, ctx):
    """Return a context in which the query's CTEs are visible."""
    base = ctx.tables
    env = dict(base)
    lazies = []
    for c in q.ctes:
        lz = LazyCte(c, q.recursive, None)
        env[c.name.lower()] = lz
        lazies.append(lz)
    for lz in lazies:
        own = dict(env)
        if not q.recursive:
            # a non-recursive CTE cannot see itself; the name refers to
            # whatever it meant outside this WITH clause
            if lz.name.lower() in base:
                own[lz.name.lower()] = base[lz.name.lower()]
            else:
                own.pop(lz.name.lower(), None)
        lz.ctx = Ctx(own, ctx.outer, ctx.in_subquery, True)
    return ctx.derive(tables=env, with_ctes=True)


def execute(q, tables):
    headers, rows, _ = execute_query(q, Ctx(tables))
    return headers, rows


def execute_query(q, ctx):
    """Run a query; return (headers, rows, max_outer_depth_referenced)."""
    if q.ctes:
        ctx = bind_ctes(q, ctx)
    if isinstance(q, SetQuery):
        return execute_set(q, ctx)
    return execute_select(q, ctx)


def execute_set(q, ctx):
    headers = None
    result = []
    max_outer = 0
    for i, part in enumerate(q.parts):
        h, rows, mo = execute_query(part, ctx)
        max_outer = max(max_outer, mo)
        if headers is None:
            headers = h
        elif len(h) != len(headers):
            raise QueryError("UNION members must have the same number of columns")
        result.extend(rows)
        if i > 0 and not q.alls[i - 1]:
            seen = set()
            uniq = []
            for r in result:
                k = hash_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            result = uniq
    if q.order_by:
        lower = [h.lower() for h in headers]
        specs = []
        for e, desc in q.order_by:
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if e.value < 1 or e.value > len(headers):
                    raise QueryError(f"ORDER BY position {e.value} is out of range")
                specs.append((e.value - 1, desc))
            elif isinstance(e, Col) and e.name.lower() in lower:
                specs.append((lower.index(e.name.lower()), desc))
            else:
                raise QueryError("ORDER BY on a UNION must reference an output column")

        def cmp_rows(x, y):
            for idx, desc in specs:
                c = _cmp_nulls_last(x[idx], y[idx], desc)
                if c:
                    return c
            return 0

        result.sort(key=functools.cmp_to_key(cmp_rows))
    start = q.offset or 0
    if q.limit is not None:
        result = result[start:start + q.limit]
    else:
        result = result[start:]
    return headers, result, max_outer


def execute_select(q, ctx):
    tables = ctx.tables

    def get_table(name):
        t = tables.get(name.lower())
        if t is None:
            if ctx.with_ctes:
                raise CteError("CTE_NOT_FOUND", f"Unknown table or CTE: {name}")
            raise QueryError(f"Unknown table: {name}")
        t.load()
        return t

    scope = Scope()
    ev = Evaluator(scope, ctx)

    def source(tref):
        name, alias, sub = tref
        if sub is None:
            return get_table(name), alias
        h, rows, mo = execute_query(sub, ctx.derive(in_subquery=True))
        if mo > ev.max_outer:
            ev.max_outer = mo
        return MemTable(alias or name, h, rows), alias

    if q.from_table is None:
        rows = [[]]
    else:
        base, base_alias = source(q.from_table)
        scope.add(base_alias, base.name, base.columns)
        rows = [list(r) for r in base.rows]

    for kind, tref, on in q.joins:
        t, talias = source(tref)
        left_width = scope.width
        scope.add(talias, t.name, t.columns)
        if on is not None:
            ev.check(on, False)
        right_rows = t.rows
        rw = len(t.columns)
        new_rows = []
        right_matched = [False] * len(right_rows)
        for lr in rows:
            matched = False
            for j, rr in enumerate(right_rows):
                combined = lr + list(rr)
                if on is None or ev.eval(on, combined) is True:
                    new_rows.append(combined)
                    matched = True
                    right_matched[j] = True
            if not matched and kind in ("LEFT", "FULL"):
                new_rows.append(lr + [None] * rw)
        if kind in ("RIGHT", "FULL"):
            for j, rr in enumerate(right_rows):
                if not right_matched[j]:
                    new_rows.append([None] * left_width + list(rr))
        rows = new_rows

    # expand select list
    select_items = []  # (expr, header)
    for e, alias in q.select:
        if isinstance(e, Star):
            for idx, cname in scope.star_columns(e.qualifier):
                c = _IndexCol(idx, cname)
                select_items.append((c, cname))
        else:
            ev.check(e, True, True)
            select_items.append((e, alias if alias is not None else expr_text(e)))

    if q.where is not None:
        ev.check(q.where, False)
        rows = [r for r in rows if ev.eval(q.where, r) is True]

    for g in q.group_by:
        ev.check(g, False)
    if q.having is not None:
        ev.check(q.having, True)

    # order by resolution: alias / output name / ordinal / expression
    aliases = {}
    for i, (e, alias) in enumerate(q.select):
        if alias is not None:
            aliases.setdefault(alias.lower(), i)
    order_specs = []  # (kind, value, desc) kind in ('out', 'expr')
    for e, desc in q.order_by:
        if isinstance(e, Col) and e.qualifier is None and e.name.lower() in aliases:
            order_specs.append(("out", _select_pos(q, aliases[e.name.lower()], scope), desc))
        elif isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            n = e.value
            if n < 1 or n > len(select_items):
                raise QueryError(f"ORDER BY position {n} is out of range")
            order_specs.append(("out", n - 1, desc))
        else:
            ev.check(e, True, True)
            order_specs.append(("expr", e, desc))

    aggregated = bool(q.group_by) or q.having is not None or any(
        contains_agg(e) for e, _ in select_items
    ) or any(k == "expr" and contains_agg(v) for k, v, _ in order_specs)

    results = []  # (out_values, sort_keys)
    contexts = []  # (representative row, group or None) per output row
    if aggregated:
        group_exprs = q.group_by

        def validate(e, where):
            for c in iter_cols_outside_agg(e):
                if not any(same_expr(c, g, ev) for g in group_exprs):
                    # allow if expression itself equals a group expr
                    raise QueryError(
                        f"Column '{expr_text_full(c)}' in {where} must appear in the "
                        f"GROUP BY clause or be used in an aggregate function"
                    )

        for e, _ in select_items:
            if any(same_expr(e, g, ev) for g in group_exprs):
                continue
            if isinstance(e, _IndexCol):
                raise QueryError("SELECT * is not allowed with GROUP BY or aggregates")
            validate(e, "SELECT list")
        if q.having is not None:
            validate(q.having, "HAVING")
        for k, v, _ in order_specs:
            if k == "expr" and not any(same_expr(v, g, ev) for g in group_exprs):
                validate(v, "ORDER BY")

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                key = hash_key([ev.eval(g, r) for g in group_exprs])
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(r)
        else:
            groups[()] = rows
            order.append(())
        for key in order:
            grp = groups[key]
            rep = grp[0] if grp else None
            if q.having is not None and ev.eval(q.having, rep, grp) is not True:
                continue
            contexts.append((rep, grp))
    else:
        contexts = [(r, None) for r in rows]

    windows = []
    for e, _ in select_items:
        collect_windows(e, windows)
    for k, v, _ in order_specs:
        if k == "expr":
            collect_windows(v, windows)
    if windows:
        ev.window_values = compute_windows(windows, contexts, ev)

    for i, (rep, grp) in enumerate(contexts):
        ev.cur_index = i
        out = [ev.eval(e, rep, grp) for e, _ in select_items]
        sk = [out[v] if k == "out" else ev.eval(v, rep, grp) for k, v, _ in order_specs]
        results.append((out, sk))

    if q.distinct:
        seen = set()
        uniq = []
        for out, sk in results:
            k = hash_key(out)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((out, sk))
        results = uniq

    if order_specs:
        descs = [d for _, _, d in order_specs]

        def cmp_rows(x, y):
            for i, desc in enumerate(descs):
                a, b = x[1][i], y[1][i]
                if a is None and b is None:
                    continue
                if a is None:
                    return 1  # NULLs last
                if b is None:
                    return -1
                c = cmp_values(a, b)
                if c:
                    return -c if desc else c
            return 0

        results.sort(key=functools.cmp_to_key(cmp_rows))

    start = q.offset or 0
    if q.limit is not None:
        results = results[start:start + q.limit]
    else:
        results = results[start:]

    headers = [h for _, h in select_items]
    return headers, [out for out, _ in results], ev.max_outer


# ============================================================== window functions

def _cmp_nulls_last(a, b, desc):
    if a is None and b is None:
        return 0
    if a is None:
        return 1
    if b is None:
        return -1
    c = cmp_values(a, b)
    return -c if desc else c


def compute_windows(windows, contexts, ev):
    """Return {id(window): [value per context]}.

    Windows are evaluated in order of appearance; each one re-sorts a shared
    working order (stably) so that a window without ORDER BY sees rows in
    the order established by the previous window.
    """
    values = {}
    work = list(range(len(contexts)))
    for w in windows:
        if id(w) in values:
            continue
        vals, work = _compute_window(w, contexts, ev, work)
        values[id(w)] = vals
    return values


def _compute_window(w, contexts, ev, work):
    def ev_at(expr, i):
        rep, grp = contexts[i]
        return ev.eval(expr, rep, grp)

    partitions = {}
    porder = []
    for i in work:
        key = hash_key([ev_at(p, i) for p in w.partition])
        if key not in partitions:
            partitions[key] = []
            porder.append(key)
        partitions[key].append(i)

    descs = [d for _, d in w.order]
    okeys = {}
    if w.order:
        for i in work:
            okeys[i] = [ev_at(o, i) for o, _ in w.order]

    def cmp_keys(ka, kb):
        for a, b, d in zip(ka, kb, descs):
            c = _cmp_nulls_last(a, b, d)
            if c:
                return c
        return 0

    result = [None] * len(contexts)
    new_work = []
    for key in porder:
        part = partitions[key]
        if w.order:
            part = sorted(part, key=functools.cmp_to_key(lambda x, y: cmp_keys(okeys[x], okeys[y])))
        new_work.extend(part)
        n = len(part)
        # peer groups
        peer_start = [0] * n
        peer_end = [0] * n
        dense = [0] * n
        g = 0
        start = 0
        for pos in range(n):
            if pos > 0 and (not w.order or cmp_keys(okeys[part[pos - 1]], okeys[part[pos]]) != 0):
                for k in range(start, pos):
                    peer_end[k] = pos - 1
                start = pos
                g += 1
            if not w.order and pos > 0:
                g = 0
            peer_start[pos] = start
            dense[pos] = g + 1
        for k in range(start, n):
            peer_end[k] = n - 1

        if w.func in RANKING:
            for pos, i in enumerate(part):
                if w.func == "ROW_NUMBER":
                    result[i] = pos + 1
                elif w.func == "RANK":
                    result[i] = peer_start[pos] + 1
                else:
                    result[i] = dense[pos]
            continue

        # aggregate window functions
        if isinstance(w.arg, Star):
            avals = [1] * n
        else:
            avals = [ev_at(w.arg, i) for i in part]
        frames = [_frame_bounds(w, pos, n, peer_start, peer_end, part, okeys) for pos in range(n)]
        if all(lo == 0 for lo, _ in frames):
            prefix = _prefix_aggregates(w.func, avals)
            for pos, i in enumerate(part):
                hi = frames[pos][1]
                result[i] = prefix[hi + 1] if hi >= 0 else agg_func(w.func, [])
        else:
            cache = {}
            for pos, i in enumerate(part):
                lo, hi = frames[pos]
                if (lo, hi) not in cache:
                    vs = [v for v in avals[lo:hi + 1] if v is not None] if lo <= hi else []
                    cache[(lo, hi)] = agg_func(w.func, vs)
                result[i] = cache[(lo, hi)]
    return result, new_work


def _prefix_aggregates(func, avals):
    """prefix[k] = aggregate over the first k values."""
    out = [agg_func(func, [])]
    cnt = 0
    total = 0
    best = None
    key = functools.cmp_to_key(cmp_values)
    for v in avals:
        if v is not None:
            cnt += 1
            if func in ("SUM", "AVG"):
                total += numeric_value(func, v)
            elif func in ("MIN", "MAX"):
                if best is None:
                    best = v
                elif func == "MIN" and key(v) < key(best):
                    best = v
                elif func == "MAX" and key(v) > key(best):
                    best = v
        if func == "COUNT":
            out.append(cnt)
        elif cnt == 0:
            out.append(None)
        elif func == "SUM":
            out.append(round(total, 10) if isinstance(total, float) else total)
        elif func == "AVG":
            out.append(finish_avg(total, cnt))
        else:
            out.append(best)
    return out


def _frame_bounds(w, pos, n, peer_start, peer_end, part, okeys):
    """Inclusive [lo, hi] frame positions within the partition."""
    frame = w.frame
    if frame is None:
        if w.order:
            return 0, peer_end[pos]
        return 0, n - 1
    mode, start, end = frame
    if mode == "ROWS":
        def bound(b, is_start):
            k, off = b
            if k == "UP":
                return 0
            if k == "UF":
                return n - 1
            if k == "CR":
                return pos
            return pos - off if k == "P" else pos + off
        lo = max(0, bound(start, True))
        hi = min(n - 1, bound(end, False))
        return lo, hi
    # RANGE
    if not w.order:
        return 0, n - 1
    needs_value = start[0] in ("P", "F") or end[0] in ("P", "F")
    if needs_value and len(w.order) != 1:
        raise WindowError("FRAME_ERROR",
                          "RANGE with an offset requires exactly one ORDER BY column")

    def rbound(b, is_start):
        k, off = b
        if k == "UP":
            return 0
        if k == "UF":
            return n - 1
        if k == "CR":
            return peer_start[pos] if is_start else peer_end[pos]
        cur = okeys[part[pos]][0]
        if cur is None:
            return peer_start[pos] if is_start else peer_end[pos]
        cur = numeric_value("RANGE", cur)
        desc = w.order[0][1]
        delta = -off if k == "P" else off
        if desc:
            delta = -delta
        target = cur + delta
        if is_start:
            for p in range(n):
                v = okeys[part[p]][0]
                if v is None:
                    return n
                v = numeric_value("RANGE", v)
                if (v >= target) if not desc else (v <= target):
                    return p
            return n
        last = -1
        for p in range(n):
            v = okeys[part[p]][0]
            if v is None:
                break
            v = numeric_value("RANGE", v)
            if (v <= target) if not desc else (v >= target):
                last = p
            else:
                break
        return last

    return rbound(start, True), rbound(end, False)


def _select_pos(q, select_index, scope):
    """Map an index in the raw select list to an index in the expanded list."""
    pos = 0
    for i, (e, _) in enumerate(q.select):
        if i == select_index:
            return pos
        if isinstance(e, Star):
            pos += len(scope.star_columns(e.qualifier))
        else:
            pos += 1
    return pos


class _IndexCol(Col):
    """A column reference resolved directly to a row index (from SELECT *)."""

    def __init__(self, idx, name):
        super().__init__(None, name)
        self.idx = idx




# ============================================================== output

def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        r = v
        s = repr(r)
        digits = sum(ch.isdigit() for ch in s.lstrip("-0."))
        if "e" not in s and "E" not in s and digits > 15:
            # at most 15 significant digits (hides binary float noise)
            r = float(format(v, ".15g"))
            s = repr(r)
        if "e" in s or "E" in s:
            s = format(r, "f").rstrip("0").rstrip(".")
        return s
    return str(v)


def to_markdown(headers, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in headers]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def esc(s):
        return s.replace("|", "\\|")

    lines = ["| " + " | ".join(esc(h).ljust(widths[i]) for i, h in enumerate(headers)) + " |"]
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in cells:
        lines.append("| " + " | ".join(esc(c).ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow([format_value(v) for v in r])


# ============================================================== CLI

def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument(
        "--sharded", action="append", default=[], metavar="TABLE=GLOB",
        help="Merge all files matching GLOB into table TABLE (repeatable)",
    )
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        tables = discover_tables(args.data)
        add_sharded_tables(tables, args.sharded)
        headers, rows = execute(q, tables)
        if args.out:
            write_csv(args.out, headers, rows)
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except QueryError as e:
        sys.stderr.write(f"Error: {e}\n")
        return e.code
    except OSError as e:
        sys.stderr.write(f"Error: {e}\n")
        return 1
    return 0


def _run_and_exit():
    code = main()
    if _PYARROW_LOADED[0]:
        # pyarrow's native thread pools can stall interpreter teardown on
        # some platforms; output is complete, so flush and exit directly.
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code)
    sys.exit(code)


if __name__ == "__main__":
    _run_and_exit()
