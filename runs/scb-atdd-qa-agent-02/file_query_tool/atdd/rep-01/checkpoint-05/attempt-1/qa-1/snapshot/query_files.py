#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally .gz/.bz2).

Usage:
    python query_files.py --data <dir> --sql <query or .sql file> [--out <file.csv>]
"""
import argparse
import glob
import bz2
import csv
import gzip
import io
import json
import os
import re
import sys
from pathlib import Path


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group: INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR."""
    exit_code = 3

    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class CteError(WindowError):
    """CTE_ERROR group: INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND, CYCLIC_REFERENCE."""
    exit_code = 4


class SubqueryError(WindowError):
    """SUBQUERY_ERROR group: SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE,
    CORRELATED_SUBQUERY_ERROR."""
    exit_code = 5


class UnknownColumn(QueryError):
    pass


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "IN", "IS", "NULL", "CROSS",
    "WITH", "RECURSIVE", "UNION", "ALL", "EXISTS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+/%-])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos", "end")

    def __init__(self, kind, value, pos, end):
        self.kind, self.value, self.pos, self.end = kind, value, pos, end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    i = 0
    while i < len(sql):
        m = TOKEN_RE.match(sql, i)
        if not m:
            raise QueryError(f"Unexpected character {sql[i]!r} at position {i}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "number":
            toks.append(Tok("number", float(text) if "." in text else int(text), m.start(), m.end()))
        elif kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qident":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            toks.append(Tok("ident", inner, m.start(), m.end()))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, m.start(), m.end()))
            else:
                toks.append(Tok("ident", text, m.start(), m.end()))
        else:
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            toks.append(Tok("op", text, m.start(), m.end()))
        i = m.end()
    toks.append(Tok("eof", None, len(sql), len(sql)))
    return toks


# --------------------------------------------------------------------------- AST

class Col:
    def __init__(self, qual, name):
        self.qual, self.name = qual, name


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, text, filter=None):
        self.func, self.arg, self.text = func, arg, text  # arg None => COUNT(*)
        self.filter = filter  # optional FILTER (WHERE ...) condition


class Arith:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class ScalarSubquery:
    def __init__(self, query):
        self.query = query


class Exists:
    def __init__(self, query):
        self.query = query


class InSubquery:
    def __init__(self, expr, query):
        self.expr, self.query = expr, query


class Compound:
    """query UNION [ALL] query ...; ops[i] is True for UNION ALL between parts i and i+1."""
    def __init__(self, parts, ops):
        self.parts, self.ops = parts, ops
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = []
        self.recursive = False


class Cte:
    def __init__(self, name, columns, query):
        self.name, self.columns, self.query = name, columns, query


class Window:
    def __init__(self, func, arg, partition, order, frame, text):
        # arg None => COUNT(*) or ranking function; frame = (mode, start, end) or None
        self.func, self.arg, self.partition, self.order = func, arg, partition, order
        self.frame, self.text = frame, text


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, expr):
        self.expr = expr


class Neg:
    def __init__(self, expr):
        self.expr = expr


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class Star:
    def __init__(self, qual=None):
        self.qual = qual


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias, query=None):
        self.name, self.alias, self.query = name, alias, query  # query => derived table


class Join:
    def __init__(self, kind, table, on):
        self.kind, self.table, self.on = kind, table, on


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
        self.ctes = []
        self.recursive = False


# --------------------------------------------------------------------------- parser

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0
        self.fn_depth = 0  # >0 while parsing function arguments / window specs

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *names, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in names

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, name):
        if self.is_kw(name):
            return self.next()
        return None

    def expect_kw(self, name):
        if not self.is_kw(name):
            raise QueryError(f"Expected {name} but found {self.desc(self.peek())}")
        return self.next()

    def expect_op(self, op):
        if not self.is_op(op):
            raise QueryError(f"Expected '{op}' but found {self.desc(self.peek())}")
        return self.next()

    def expect_ident(self):
        t = self.peek()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {self.desc(t)}")
        return self.next().value

    @staticmethod
    def desc(t):
        return "end of query" if t.kind == "eof" else repr(t.value)

    def parse(self):
        q = self.query_expr()
        while self.is_op(";"):
            self.next()
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.desc(self.peek())}")
        return q

    def cte_error(self, msg):
        return CteError("INVALID_CTE_SYNTAX", msg)

    def with_clause(self):
        self.expect_kw("WITH")
        recursive = bool(self.accept_kw("RECURSIVE"))
        ctes = []
        while True:
            t = self.peek()
            if t.kind != "ident":
                raise self.cte_error(f"Expected CTE name but found {self.desc(t)}")
            name = self.next().value
            columns = None
            if self.is_op("("):
                self.next()
                columns = []
                while True:
                    t = self.peek()
                    if t.kind != "ident":
                        raise self.cte_error(f"Expected column name but found {self.desc(t)}")
                    columns.append(self.next().value)
                    if self.is_op(","):
                        self.next()
                        continue
                    break
                if not self.is_op(")"):
                    raise self.cte_error(f"Expected ')' but found {self.desc(self.peek())}")
                self.next()
            if not self.is_kw("AS"):
                raise self.cte_error(f"Expected AS after CTE name but found {self.desc(self.peek())}")
            self.next()
            if not self.is_op("("):
                raise self.cte_error(f"Expected '(' after AS but found {self.desc(self.peek())}")
            self.next()
            if not self.is_kw("SELECT", "WITH"):
                raise self.cte_error(f"Expected SELECT in CTE body but found {self.desc(self.peek())}")
            body = self.query_expr()
            if not self.is_op(")"):
                raise self.cte_error(f"Expected ')' after CTE body but found {self.desc(self.peek())}")
            self.next()
            if any(c.name.lower() == name.lower() for c in ctes):
                raise self.cte_error(f"CTE '{name}' defined more than once")
            ctes.append(Cte(name, columns, body))
            if self.is_op(","):
                self.next()
                continue
            break
        if not self.is_kw("SELECT"):
            raise self.cte_error(f"Expected main query after WITH but found {self.desc(self.peek())}")
        return recursive, ctes

    def query_expr(self):
        """[WITH ...] select [UNION [ALL] select ...] [ORDER BY] [LIMIT] [OFFSET]"""
        recursive, ctes = False, []
        if self.is_kw("WITH"):
            recursive, ctes = self.with_clause()
        first = self.select_core()
        if self.is_kw("UNION"):
            parts, ops = [first], []
            while self.accept_kw("UNION"):
                ops.append(bool(self.accept_kw("ALL")))
                if self.is_op("("):
                    self.next()
                    parts.append(self.query_expr())
                    self.expect_op(")")
                else:
                    parts.append(self.select_core())
            q = Compound(parts, ops)
        else:
            q = first
        self.tail_clauses(q)
        q.ctes, q.recursive = ctes, recursive
        return q

    def tail_clauses(self, q):
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.is_op(","):
                self.next()
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int("OFFSET")

    def subquery(self):
        """Parse '( query )' and return the query (the '(' is the current token)."""
        self.expect_op("(")
        saved = self.fn_depth
        self.fn_depth = 0
        try:
            q = self.query_expr()
        finally:
            self.fn_depth = saved
        self.expect_op(")")
        return q

    def is_subquery_start(self, k=0):
        return self.is_op("(", k=k) and self.is_kw("SELECT", "WITH", k=k + 1)

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items.append(self.select_item())
        while self.is_op(","):
            self.next()
            q.items.append(self.select_item())
        if not self.accept_kw("FROM"):
            return q
        q.table = self.table_ref()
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
            if kind is None:
                break
            self.expect_kw("JOIN")
            tref = self.table_ref()
            self.expect_kw("ON")
            on = self.bool_expr()
            q.joins.append(Join(kind, tref, on))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.is_op(","):
                self.next()
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return self.next().value

    def select_item(self):
        start = self.peek().pos
        if self.is_op("*"):
            self.next()
            return SelectItem(Star(), None, "*")
        if self.peek().kind == "ident" and self.is_op(".", k=1) and self.is_op("*", k=2):
            qual = self.next().value
            self.next()
            self.next()
            return SelectItem(Star(qual), None, f"{qual}.*")
        expr = self.value_expr()
        text = self.sql[start:self.toks[self.i - 1].end]
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind not in ("ident", "string"):
                raise QueryError("Expected alias after AS")
            alias = self.next().value
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias, text)

    def table_ref(self):
        if self.is_subquery_start():
            sub = self.subquery()
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_ident()
            elif self.peek().kind == "ident":
                alias = self.next().value
            return TableRef(alias or "subquery", alias or "subquery", sub)
        parts = [self.expect_ident()]
        while self.is_op("."):
            self.next()
            parts.append(self.expect_ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def column_ref(self):
        name = self.expect_ident()
        if self.is_op("."):
            self.next()
            return Col(name, self.expect_ident())
        return Col(None, name)

    def order_item(self):
        expr = self.value_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return expr, desc

    # boolean expressions
    def bool_expr(self):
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
        return self.predicate()

    def predicate(self):
        if self.accept_kw("EXISTS"):
            if not self.is_subquery_start():
                raise QueryError("EXISTS requires a subquery")
            return Exists(self.subquery())
        if self.is_op("(") and not self.is_subquery_start():
            # Could be a parenthesised boolean expr or a parenthesised value.
            save = self.i
            self.next()
            inner = self.bool_expr()
            self.expect_op(")")
            if not (self.is_op("=", "!=", "<", "<=", ">", ">=", "+", "-", "*", "/", "%")
                    or self.is_kw("LIKE", "IS", "IN")
                    or (self.is_kw("NOT") and self.is_kw("LIKE", "IN", k=1))):
                return inner
            self.i = save
        left = self.value_expr()
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.next().value
            return BinOp(op, left, self.value_expr())
        if self.is_kw("NOT") and self.is_kw("LIKE", k=1):
            self.next()
            self.next()
            return Not(BinOp("LIKE", left, self.value_expr()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.value_expr())
        if self.is_kw("NOT") and self.is_kw("IN", k=1):
            self.next()
            self.next()
            return Not(self.in_list(left))
        if self.accept_kw("IN"):
            return self.in_list(left)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def is_over(self):
        t = self.peek()
        return t.kind == "ident" and t.value.upper() == "OVER" and self.is_op("(", k=1)

    def is_word(self, word, k=0):
        t = self.peek(k)
        return t.kind in ("ident", "kw") and str(t.value).upper() == word

    def expect_word(self, word, kind="INVALID_WINDOW_SPEC"):
        if not self.is_word(word):
            raise WindowError(kind, f"Expected {word} but found {self.desc(self.peek())}")
        return self.next()

    def window(self, func, arg, start):
        if self.fn_depth > 0:
            raise WindowError("NESTED_WINDOW_ERROR", "window functions cannot be nested")
        self.next()  # OVER
        self.expect_op("(")
        self.fn_depth += 1
        try:
            partition, order, frame = [], [], None
            if self.is_word("PARTITION"):
                self.next()
                self.expect_word("BY")
                while True:
                    e = self.window_operand()
                    if not isinstance(e, Col):
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "PARTITION BY requires column references")
                    partition.append(e)
                    if not self.is_op(","):
                        break
                    self.next()
            if self.is_word("ORDER"):
                self.next()
                self.expect_word("BY")
                while True:
                    order.append(self.order_item())
                    if not self.is_op(","):
                        break
                    self.next()
            if self.is_word("ROWS") or self.is_word("RANGE"):
                frame = self.frame_clause(bool(order))
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"Unexpected {self.desc(self.peek())} in window specification")
            end = self.next().end
        finally:
            self.fn_depth -= 1
        return Window(func, arg, partition, order, frame, self.sql[start:end])

    def window_operand(self):
        if self.peek().kind in ("eof",) or self.is_op(")", ","):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Expected expression but found {self.desc(self.peek())}")
        return self.value_expr()

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.next()
            if self.is_word("PRECEDING"):
                self.next()
                return float("-inf")
            if self.is_word("FOLLOWING"):
                self.next()
                return float("inf")
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.next()
            self.expect_word("ROW", "FRAME_ERROR")
            return 0
        t = self.peek()
        if t.kind == "number" and isinstance(t.value, int):
            self.next()
            if self.is_word("PRECEDING"):
                self.next()
                return -t.value
            if self.is_word("FOLLOWING"):
                self.next()
                return t.value
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after offset")
        raise WindowError("FRAME_ERROR", f"Invalid frame bound {self.desc(t)}")

    def frame_clause(self, has_order):
        mode = self.next().value.upper()
        if self.is_word("BETWEEN"):
            self.next()
            lo = self.frame_bound()
            self.expect_word("AND", "FRAME_ERROR")
            hi = self.frame_bound()
        else:
            lo = self.frame_bound()
            hi = 0
        if lo == float("inf"):
            raise WindowError("FRAME_ERROR", "frame cannot start at UNBOUNDED FOLLOWING")
        if hi == float("-inf"):
            raise WindowError("FRAME_ERROR", "frame cannot end at UNBOUNDED PRECEDING")
        if lo > hi:
            raise WindowError("FRAME_ERROR", "frame start cannot be after frame end")
        if mode == "RANGE" and any(b not in (0, float("inf"), float("-inf")) for b in (lo, hi)):
            raise WindowError("FRAME_ERROR", "RANGE frames support only UNBOUNDED and CURRENT ROW bounds")
        return (mode, lo, hi)

    def in_list(self, left):
        # x IN (a, b, ...) is equivalent to (x = a OR x = b OR ...).
        if self.is_subquery_start():
            return InSubquery(left, self.subquery())
        self.expect_op("(")
        items = []
        while True:
            t = self.peek()
            if t.kind == "op" and t.value == "-" and self.peek(1).kind == "number":
                self.next()
                items.append(Neg(Lit(self.next().value)))
            elif t.kind in ("number", "string"):
                self.next()
                items.append(Lit(t.value))
            elif t.kind == "kw" and t.value == "NULL":
                self.next()
                items.append(Lit(None))
            else:
                raise QueryError("IN list must contain only literals")
            if self.is_op(","):
                self.next()
                continue
            break
        self.expect_op(")")
        expr = None
        for item in items:
            eq = BinOp("=", left, item)
            expr = eq if expr is None else BinOp("OR", expr, eq)
        return expr

    def value_expr(self):
        left = self.term()
        while self.is_op("+", "-"):
            op = self.next().value
            left = Arith(op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.next().value
            left = Arith(op, left, self.unary())
        return left

    def unary(self):
        t = self.peek()
        if t.kind == "op" and t.value == "-":
            self.next()
            return Neg(self.unary())
        if t.kind == "op" and t.value == "+":
            self.next()
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.peek()
        if self.is_subquery_start():
            return ScalarSubquery(self.subquery())
        if t.kind == "kw" and t.value == "EXISTS":
            self.next()
            if not self.is_subquery_start():
                raise QueryError("EXISTS requires a subquery")
            return Exists(self.subquery())
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if t.kind == "number":
            self.next()
            return Lit(t.value)
        if t.kind == "string":
            self.next()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "ident" and t.value.upper() in RANKING and self.is_op("(", k=1):
            start = t.pos
            func = self.next().value.upper()
            self.next()
            self.expect_op(")")
            if not self.is_over():
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            return self.window(func, None, start)
        if t.kind == "ident" and t.value.upper() in AGGREGATES and self.is_op("(", k=1):
            start = t.pos
            func = self.next().value.upper()
            self.next()
            if self.is_op("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not allowed")
                self.next()
                arg = None
            else:
                self.fn_depth += 1
                try:
                    arg = self.value_expr()
                finally:
                    self.fn_depth -= 1
                if contains_agg(arg):
                    raise QueryError(f"Aggregate calls cannot be nested in {func}")
            end = self.expect_op(")").end
            filt = None
            if self.is_word("FILTER") and self.is_op("(", k=1):
                self.next()
                self.next()
                if not self.accept_kw("WHERE"):
                    raise QueryError(f"Expected WHERE in FILTER but found {self.desc(self.peek())}")
                self.fn_depth += 1
                try:
                    filt = self.bool_expr()
                finally:
                    self.fn_depth -= 1
                if contains_agg(filt):
                    raise QueryError("Aggregates are not allowed in FILTER")
                end = self.expect_op(")").end
            if self.is_over():
                if filt is not None:
                    raise WindowError("INVALID_WINDOW_SPEC", "FILTER is not supported for window functions")
                return self.window(func, arg, start)
            return Agg(func, arg, self.sql[start:end], filt)
        if t.kind == "ident":
            return self.column_ref()
        raise QueryError(f"Unexpected token {self.desc(t)}")


# --------------------------------------------------------------------------- data loading

FORMATS = (".csv", ".tsv", ".jsonl", ".json", ".parquet")
COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(fn):
    """Return (stem, format, compression) for a supported data file, else None."""
    low = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[: -len(c)]
            fn = fn[: -len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(low) > len(f):
            return fn[: -len(f)], f, comp
    return None


def table_name_for(rel_dir_parts, stem):
    parts = list(rel_dir_parts) + [stem]
    return ".".join(p.replace(".", "_") for p in parts)


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression), sorted by filename."""
    tables = {}
    root = Path(data_dir)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = Path(dirpath).relative_to(root).parts
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = table_name_for(rel, stem)
            tables.setdefault(name, []).append((Path(dirpath) / fn, fmt, comp))
    return tables


def resolve_sharded(spec):
    """Parse '<table>=<glob>' into (table_name, sorted list of (path, fmt, comp))."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
    files = []
    for match in sorted(glob.glob(pattern, recursive=True)):
        path = Path(match)
        if not path.is_file():
            continue
        info = split_data_filename(path.name)
        if info is None:
            continue
        if _is_empty_shard(path, info[2]):
            # An empty shard contributes zero rows (and no schema); skip it.
            continue
        files.append((path, info[1], info[2]))
    return name, files


def _is_empty_shard(path, comp):
    try:
        if path.stat().st_size == 0:
            return True
    except OSError:
        return False
    if comp:
        try:
            data = read_bytes(path, comp)
        except QueryError:
            return False
        return data.strip() == b""
    return False


def parse_number(s):
    try:
        return int(s)
    except ValueError:
        pass
    try:
        f = float(s)
    except ValueError:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


def read_bytes(path, comp):
    try:
        if comp == ".gz":
            with gzip.open(path, "rb") as fh:
                return fh.read()
        if comp == ".bz2":
            with bz2.open(path, "rb") as fh:
                return fh.read()
        with open(path, "rb") as fh:
            return fh.read()
    except (OSError, EOFError, ValueError) as exc:
        raise QueryError(f"Cannot read file {path}: {exc}")


def read_text(path, comp):
    data = read_bytes(path, comp)
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError(f"File is not valid UTF-8: {path}")


class Text(str):
    """Marker for raw cell text coming from a delimited file (type inferred later)."""


def _is_null_text(v):
    """An empty cell, or a cell whose text is exactly NULL, is a null value."""
    return v == "" or v.strip() == "NULL"


def load_delimited(path, comp, delimiter):
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError(f"Invalid file (missing header): {path}")
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise QueryError(f"Invalid file (missing header): {path}")
    rows = []
    try:
        for rec in reader:
            if not rec:
                continue
            rec = rec + [""] * (len(header) - len(rec))
            rows.append({h: Text(v) for h, v in zip(header, rec[: len(header)])})
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    return header, rows


def py_value(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        if v != v:
            return None
        return v
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    return str(v)


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON record in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [{h: py_value(rec.get(h)) for h in header} for rec in records]
    return header, rows


def columns_to_table(obj, path):
    header = list(obj.keys())
    cols = []
    for h in header:
        v = obj[h]
        if isinstance(v, dict):
            v = list(v.values())
        elif not isinstance(v, list):
            v = [v]
        cols.append(v)
    n = max((len(c) for c in cols), default=0)
    rows = []
    for i in range(n):
        rows.append({h: py_value(c[i]) if i < len(c) else None for h, c in zip(header, cols)})
    return header, rows


def load_jsonl(path, comp):
    text = read_text(path, comp)
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            raise QueryError(f"Invalid JSON on line {lineno} of {path}")
    return records_to_table(records, path)


def load_json(path, comp):
    text = read_text(path, comp)
    try:
        obj = json.loads(text)
    except ValueError:
        # Fall back to JSON Lines content stored with a .json suffix.
        return load_jsonl(path, comp)
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, (list, dict)) for v in obj.values()):
            return columns_to_table(obj, path)
        return records_to_table([obj], path)
    raise QueryError(f"Unsupported JSON structure in {path}")


def load_parquet(path, comp):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if comp is None:
            table = pq.read_table(str(path))
        else:
            table = pq.read_table(pa.BufferReader(read_bytes(path, comp)))
    except QueryError:
        raise
    except Exception as exc:
        raise QueryError(f"Invalid Parquet file {path}: {exc}")
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(len(header))]
    rows = [{h: py_value(c[i]) for h, c in zip(header, cols)} for i in range(table.num_rows)]
    return header, rows


def load_file(path, fmt, comp):
    if fmt == ".csv":
        return load_delimited(path, comp, ",")
    if fmt == ".tsv":
        return load_delimited(path, comp, "\t")
    if fmt == ".jsonl":
        return load_jsonl(path, comp)
    if fmt == ".json":
        return load_json(path, comp)
    return load_parquet(path, comp)


def load_table(files):
    """Load and concatenate all files of one table; columns must match exactly."""
    header = None
    rows = []
    if not files:
        return [], []
    for path, fmt, comp in files:
        h, r = load_file(path, fmt, comp)
        if header is None:
            header = h
        elif set(h) != set(header) or len(h) != len(header):
            raise QueryError(
                f"Files for the same table have different columns: "
                f"{files[0][0].name} {header} vs {path.name} {h}"
            )
        rows.extend(r)
    # Per-column type inference for delimited text: numeric if every
    # non-empty text value in the column is numeric.
    numeric = {h: True for h in header}
    is_float = {h: False for h in header}
    for row in rows:
        for h in header:
            v = row[h]
            if type(v) is Text and not _is_null_text(v) and numeric[h]:
                n = parse_number(v.strip())
                if n is None:
                    numeric[h] = False
                elif isinstance(n, float):
                    is_float[h] = True
    for row in rows:
        for h in header:
            v = row[h]
            if type(v) is not Text:
                continue
            if _is_null_text(v):
                row[h] = None
            elif numeric[h]:
                n = parse_number(v.strip())
                row[h] = float(n) if is_float[h] else n
            else:
                row[h] = str(v)
    return header, rows


# --------------------------------------------------------------------------- evaluation

class Source:
    def __init__(self, alias, table_name, header, rows):
        self.alias, self.table_name, self.header, self.rows = alias, table_name, header, rows


class Context:
    def __init__(self, sources):
        self.sources = sources

    def resolve(self, col):
        """Return (source_index, column_name) for a column reference."""
        if col.qual is not None:
            matches = [i for i, s in enumerate(self.sources) if s.alias == col.qual]
            if not matches:
                matches = [i for i, s in enumerate(self.sources)
                           if s.alias.lower() == col.qual.lower()
                           or s.table_name == col.qual
                           or s.table_name.split(".")[-1] == col.qual]
            if not matches:
                raise UnknownColumn(f"Unknown table or alias '{col.qual}'")
            if len(matches) > 1:
                raise QueryError(f"Ambiguous table reference '{col.qual}'")
            src = self.sources[matches[0]]
            name = self._find_col(src, col.name)
            if name is None:
                raise UnknownColumn(f"Unknown column '{col.qual}.{col.name}'")
            return matches[0], name
        found = []
        for i, s in enumerate(self.sources):
            name = self._find_col(s, col.name)
            if name is not None:
                found.append((i, name))
        if not found:
            raise UnknownColumn(f"Unknown column '{col.name}'")
        if len(found) > 1:
            raise QueryError(f"Ambiguous column '{col.name}'")
        return found[0]

    @staticmethod
    def _find_col(src, name):
        if name in src.header:
            return name
        low = [h for h in src.header if h.lower() == name.lower()]
        return low[0] if len(low) == 1 else None


def coerce_pair(a, b):
    na, nb = isinstance(a, (int, float)), isinstance(b, (int, float))
    if na and nb:
        return a, b
    if na and isinstance(b, str):
        n = parse_number(b.strip())
        return (a, n) if n is not None else (str(a), b)
    if nb and isinstance(a, str):
        n = parse_number(a.strip())
        return (n, b) if n is not None else (a, str(b))
    return a, b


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
    raise QueryError(f"Unknown operator {op}")


_like_cache = {}


def like(value, pattern):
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
    return rx.fullmatch(format_value(value) if not isinstance(value, str) else value) is not None


def truthy(v):
    return v is True or (v is not None and v is not False and bool(v))


class Scope:
    """One level of query nesting; links a subquery to the row of its outer query."""
    def __init__(self, env, parent=None, parent_row=None):
        self.env, self.parent, self.parent_row = env, parent, parent_row
        self.ctx = None
        self.outer_used = False


class Env:
    """Per-statement environment: data files, loaded tables and visible CTEs."""
    def __init__(self, tables, ctes=None, shared=None):
        self.tables = tables
        self.ctes = ctes or {}  # lower name -> Source-like (header, rows) or pending marker
        self.shared = shared if shared is not None else {"tables": {}, "subq": {}}

    def child(self):
        return Env(self.tables, dict(self.ctes), self.shared)


class Evaluator:
    def __init__(self, ctx, scope=None):
        self.ctx = ctx
        self.scope = scope
        self.cache = {}
        self.window_values = {}  # id(Window) -> {id(row): value}

    def col_key(self, col):
        k = id(col)
        r = self.cache.get(k)
        if r is None:
            try:
                r = self.ctx.resolve(col)
            except UnknownColumn:
                r = self._resolve_outer(col)
                if r is None:
                    if self.scope is not None and self.scope.parent is not None:
                        raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                            f"cannot resolve column reference "
                                            f"'{(col.qual + '.') if col.qual else ''}{col.name}' "
                                            f"in subquery or its outer queries")
                    raise
            self.cache[k] = r
        return r

    def _resolve_outer(self, col):
        s = self.scope
        depth = 0
        while s is not None and s.parent is not None:
            depth += 1
            outer = s.parent
            if outer.ctx is not None:
                try:
                    i, name = outer.ctx.resolve(col)
                except UnknownColumn:
                    s = outer
                    continue
                m = self.scope
                for _ in range(depth):
                    m.outer_used = True
                    m = m.parent
                return ("o", depth, i, name)
            s = outer
        return None

    def get(self, col, row):
        key = self.col_key(col)
        if key[0] == "o":
            _, depth, i, name = key
            s = self.scope
            for _ in range(depth - 1):
                s = s.parent
            row = s.parent_row
            part = row[i] if row is not None else None
            return None if part is None else part.get(name)
        i, name = key
        part = row[i]
        return None if part is None else part.get(name)

    def run_subquery(self, node, row):
        env = self.scope.env
        cached = env.shared["subq"].get(id(node))
        if cached is not None:
            return cached
        sub_scope = Scope(env, self.scope, row)
        res = run_query(node.query, env, sub_scope)
        if not sub_scope.outer_used:
            env.shared["subq"][id(node)] = res
        return res

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            return self.get(e, row)
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise QueryError(f"Aggregate {e.text} not allowed here")
            return self.aggregate(e, group)
        if isinstance(e, Window):
            vals = self.window_values.get(id(e))
            if vals is None:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"Window function {e.text} not allowed here")
            return vals[id(row)]
        if isinstance(e, BinOp):
            if e.op == "AND":
                l = self.eval(e.left, row, group)
                if l is not None and not truthy(l):
                    return False
                r = self.eval(e.right, row, group)
                if r is not None and not truthy(r):
                    return False
                if l is None or r is None:
                    return None
                return True
            if e.op == "OR":
                l = self.eval(e.left, row, group)
                if l is not None and truthy(l):
                    return True
                r = self.eval(e.right, row, group)
                if r is not None and truthy(r):
                    return True
                if l is None or r is None:
                    return None
                return False
            l = self.eval(e.left, row, group)
            r = self.eval(e.right, row, group)
            if e.op == "LIKE":
                return like(l, r)
            return compare(e.op, l, r)
        if isinstance(e, Not):
            v = self.eval(e.expr, row, group)
            return None if v is None else not truthy(v)
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            if not isinstance(v, (int, float)):
                raise QueryError("Unary minus requires a number")
            return -v
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negate else (v is None)
        if isinstance(e, Arith):
            return arith(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, ScalarSubquery):
            header, rows = self.run_subquery(e, row)
            if len(header) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "scalar subquery must return exactly one column")
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "scalar subquery returned more than one row")
            return rows[0][0] if rows else None
        if isinstance(e, Exists):
            _, rows = self.run_subquery(e, row)
            return bool(rows)
        if isinstance(e, InSubquery):
            header, rows = self.run_subquery(e, row)
            if len(header) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "IN subquery must return exactly one column")
            v = self.eval(e.expr, row, group)
            if v is None:
                return None if rows else False
            saw_null = False
            for (x,) in rows:
                if x is None:
                    saw_null = True
                elif compare("=", v, x):
                    return True
            return None if saw_null else False
        raise QueryError("Unsupported expression")

    def aggregate(self, e, group):
        if e.filter is not None:
            group = [r for r in group if truthy(self.eval(e.filter, r))]
        if e.arg is None:
            return len(group)
        vals = [v for v in (self.eval(e.arg, r) for r in group) if v is not None]
        return aggregate_values(e.func, vals, e.text)


def arith(op, a, b):
    if a is None or b is None:
        return None
    a, b = coerce_pair(a, b)
    if isinstance(a, bool) or isinstance(b, bool) or not (
            isinstance(a, (int, float)) and isinstance(b, (int, float))):
        raise QueryError(f"Operator {op} requires numeric operands")
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    elif op == "/":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        r = a / b
    else:
        if b == 0:
            return None
        r = a % b
    if isinstance(r, float):
        r = round(r, 10)
    return r


def to_number(v, func, text):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    n = parse_number(str(v).strip())
    if n is None:
        raise QueryError(f"{func} requires numeric values in {text}")
    return n


def aggregate_values(func, vals, text):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        nums = [to_number(v, func, text) for v in vals]
        total = sum(nums)
        if func == "AVG":
            return total / len(nums)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    if all(isinstance(v, (int, float)) for v in vals):
        return min(vals) if func == "MIN" else max(vals)
    svals = [v if isinstance(v, str) else format_value(v) for v in vals]
    return min(svals) if func == "MIN" else max(svals)


def window_children(w):
    if w.arg is not None:
        yield w.arg
    yield from w.partition
    for e, _ in w.order:
        yield e


def iter_windows(e):
    if isinstance(e, Window):
        yield e
    elif isinstance(e, (BinOp, Arith)):
        yield from iter_windows(e.left)
        yield from iter_windows(e.right)
    elif isinstance(e, (Not, Neg, IsNull)):
        yield from iter_windows(e.expr)


def _sort_records(recs, keyfuncs):
    """Stable multi-key sort; keyfuncs = [(func(rec) -> sort key, desc)]."""
    for kf, desc in reversed(keyfuncs):
        recs.sort(key=kf, reverse=desc)


def compute_windows(windows, ev, records):
    """Fill ev.window_values for every window over records [(row, group)].

    Windows are evaluated in order on a shared working row order; each window
    stably re-sorts that order by its partition and ORDER BY keys, so rows
    that tie on all keys keep the order left by the previous window.
    """
    work = list(range(len(records)))
    for w in windows:
        part_vals = [tuple(_hashable(ev.eval(c, records[i][0], records[i][1]))
                           for c in w.partition) for i in range(len(records))]
        ord_vals = [tuple(ev.eval(e, records[i][0], records[i][1]) for e, _ in w.order)
                    for i in range(len(records))]
        keyfuncs = [(lambda i, k=k: sort_key(part_vals[i][k]), False)
                    for k in range(len(w.partition))]
        for k, (_, desc) in enumerate(w.order):
            keyfuncs.append((lambda i, k=k, desc=desc: _window_order_key(ord_vals[i][k], desc),
                             desc))
        _sort_records(work, keyfuncs)
        out = {}
        start = 0
        n = len(work)
        while start < n:
            end = start
            pk = part_vals[work[start]]
            while end < n and part_vals[work[end]] == pk:
                end += 1
            part = work[start:end]
            res = _window_partition(w, ev, records, part,
                                    [tuple(sort_key(v) for v in ord_vals[i]) for i in part])
            for i, v in zip(part, res):
                out[id(records[i][0])] = v
            start = end
        ev.window_values[id(w)] = out


def _prefix_aggregates(func, vals, text):
    out = []
    cnt, total, best = 0, 0, None
    for v in vals:
        if v is not None:
            cnt += 1
            if func in ("SUM", "AVG"):
                total += v
            elif func == "MIN":
                best = v if best is None or v < best else best
            elif func == "MAX":
                best = v if best is None or v > best else best
        if func == "COUNT":
            out.append(cnt)
        elif cnt == 0:
            out.append(None)
        elif func == "SUM":
            out.append(round(total, 10) if isinstance(total, float) else total)
        elif func == "AVG":
            out.append(total / cnt)
        else:
            out.append(best)
    return out


def _window_order_key(v, desc):
    # NULLs sort after all non-NULL values regardless of direction.
    k = sort_key(v)
    if v is None:
        return (0, 0, "") if desc else k
    return k


def _window_partition(w, ev, records, part, okeys):
    n = len(part)
    # peer groups: [first, last] index range for each position
    peer_start = [0] * n
    peer_end = [0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and okeys[j + 1] == okeys[i]:
            j += 1
        for k in range(i, j + 1):
            peer_start[k], peer_end[k] = i, j
        i = j + 1
    if w.func == "ROW_NUMBER":
        return list(range(1, n + 1))
    if w.func == "RANK":
        return [peer_start[k] + 1 for k in range(n)]
    if w.func == "DENSE_RANK":
        res, d = [], 0
        for k in range(n):
            if k == 0 or peer_start[k] == k:
                d += 1
            res.append(d)
        return res
    # aggregate window
    if w.arg is None:
        vals = [1] * n  # COUNT(*): every row counts
    else:
        vals = [ev.eval(w.arg, records[i][0], records[i][1]) for i in part]
    func = "COUNT" if w.arg is None else w.func
    frame = w.frame
    if frame is None:
        frame = ("RANGE", float("-inf"), 0) if w.order else ("RANGE", float("-inf"), float("inf"))
    mode, lo, hi = frame
    if mode == "RANGE" and not w.order:
        # Without ORDER BY every row is a peer of every other row.
        lo = float("-inf") if lo == float("-inf") else lo
        hi_all = True
    else:
        hi_all = False
    prefix = None
    if lo == float("-inf") and (func == "COUNT" or all(
            v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)) for v in vals)):
        prefix = _prefix_aggregates(func, vals, w.text)
    res = []
    cache = {}
    for k in range(n):
        if mode == "ROWS":
            a = 0 if lo == float("-inf") else max(0, k + int(lo)) if lo != float("inf") else n
            b = n - 1 if hi == float("inf") else min(n - 1, k + int(hi))
        else:
            if hi_all:
                a = 0 if lo == float("-inf") else 0
                b = n - 1
            else:
                a = 0 if lo == float("-inf") else peer_start[k]
                b = n - 1 if hi == float("inf") else peer_end[k]
        if prefix is not None and a == 0:
            res.append(prefix[b] if b >= 0 else aggregate_values(func, [], w.text))
            continue
        key = (a, b)
        if key not in cache:
            if a > b:
                frame_vals = []
            else:
                frame_vals = [v for v in vals[a:b + 1] if v is not None]
            cache[key] = aggregate_values(func, frame_vals, w.text)
        res.append(cache[key])
    return res


def contains_window(e):
    return next(iter_windows(e), None) is not None


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, (BinOp, Arith)):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, (Not, Neg, IsNull)):
        return contains_agg(e.expr)
    return False


def iter_cols(e):
    if isinstance(e, Col):
        yield e
    elif isinstance(e, Window):
        for c in window_children(e):
            yield from iter_cols(c)
    elif isinstance(e, (BinOp, Arith)):
        yield from iter_cols(e.left)
        yield from iter_cols(e.right)
    elif isinstance(e, (Not, Neg, IsNull)):
        yield from iter_cols(e.expr)


def sort_key(v):
    if v is None:
        # NULLs sort after every non-NULL value in ascending order
        # (and therefore first in descending order, as in PostgreSQL).
        return (2, 0, "")
    if isinstance(v, bool):
        return (1, 0, int(v))
    if isinstance(v, (int, float)):
        return (1, 0, v)
    return (1, 1, str(v))


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        text = "%.15g" % v
        if "e" in text or "n" in text:
            return repr(round(v, 10))
        return text
    return str(v)


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class PendingCte:
    """Placeholder for a CTE of the current WITH clause that is not yet materialized."""
    def __init__(self, cte, ctes):
        self.cte, self.ctes = cte, ctes


def referenced_tables(q, out=None):
    """Statically collect (lower-cased) table names referenced anywhere in q."""
    if out is None:
        out = set()
    if isinstance(q, Compound):
        for c in q.ctes:
            referenced_tables(c.query, out)
        for part in q.parts:
            referenced_tables(part, out)
        for e, _ in q.order_by:
            _expr_tables(e, out)
        return out
    for c in q.ctes:
        referenced_tables(c.query, out)
    trefs = ([q.table] if q.table is not None else []) + [j.table for j in q.joins]
    for t in trefs:
        if t.query is not None:
            referenced_tables(t.query, out)
        else:
            out.add(t.name.lower())
    exprs = [it.expr for it in q.items] + [j.on for j in q.joins] + [q.where, q.having]
    exprs += [e for e, _ in q.order_by]
    for e in exprs:
        _expr_tables(e, out)
    return out


def _expr_tables(e, out):
    if e is None:
        return
    if isinstance(e, (ScalarSubquery, Exists)):
        referenced_tables(e.query, out)
    elif isinstance(e, InSubquery):
        _expr_tables(e.expr, out)
        referenced_tables(e.query, out)
    elif isinstance(e, (BinOp, Arith)):
        _expr_tables(e.left, out)
        _expr_tables(e.right, out)
    elif isinstance(e, (Not, Neg, IsNull)):
        _expr_tables(e.expr, out)
    elif isinstance(e, Agg):
        _expr_tables(e.arg, out)
        _expr_tables(e.filter, out)
    elif isinstance(e, Window):
        for c in window_children(e):
            _expr_tables(c, out)


def rows_to_source_data(header, rows):
    return header, [dict(zip(header, r)) for r in rows]


def _sub_scope(env, scope):
    return Scope(env, scope.parent, scope.parent_row)


def _run_in(q, env, scope):
    """Run q in a fresh scope sharing scope's outer row; propagate outer usage."""
    sub = _sub_scope(env, scope)
    res = run_query(q, env, sub)
    if sub.outer_used:
        scope.outer_used = True
    return res


def materialize_ctes(q, env, scope):
    env = env.child()
    for c in q.ctes:
        env.ctes[c.name.lower()] = PendingCte(c, q.ctes)
    for c in q.ctes:
        key = c.name.lower()
        self_ref = key in referenced_tables(c.query)
        if self_ref and not q.recursive:
            raise CteError("CYCLIC_REFERENCE",
                           f"CTE '{c.name}' references itself; use WITH RECURSIVE")
        if self_ref:
            header, rows = run_recursive_cte(c, env, scope)
        else:
            header, rows = _run_in(c.query, env, scope)
            header = cte_header(c, header)
        env.ctes[key] = rows_to_source_data(header, rows)
        env.shared["subq"].clear()
    return env


def cte_header(c, header):
    if c.columns is None:
        return list(header)
    if len(c.columns) != len(header):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE '{c.name}' has {len(header)} columns but {len(c.columns)} names were given")
    return list(c.columns)


def run_recursive_cte(c, env, scope):
    key = c.name.lower()
    body = c.query
    if not isinstance(body, Compound):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"recursive CTE '{c.name}' must have the form anchor UNION [ALL] recursive")
    anchors = [p for p in body.parts if key not in referenced_tables(p)]
    recs = [p for p in body.parts if key in referenced_tables(p)]
    if not anchors:
        raise CteError("INVALID_CTE_SYNTAX", f"recursive CTE '{c.name}' has no non-recursive term")
    distinct = not all(body.ops)
    seen = set()

    def dedup(rows):
        if not distinct:
            return list(rows)
        out = []
        for r in rows:
            k = tuple(_hashable(v) for v in r)
            if k not in seen:
                seen.add(k)
                out.append(r)
        return out

    header = None
    working = []
    for p in anchors:
        h, rows = _run_in(p, env, scope)
        if header is None:
            header = cte_header(c, h)
        elif len(h) != len(header):
            raise CteError("INVALID_CTE_SYNTAX", "UNION members must have the same number of columns")
        working.extend(dedup(rows))
    result = list(working)
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH or len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"recursive CTE '{c.name}' exceeded {MAX_RECURSION_DEPTH} iterations")
        env.ctes[key] = rows_to_source_data(header, working)
        env.shared["subq"].clear()
        new = []
        for p in recs:
            h, rows = _run_in(p, env, scope)
            if len(h) != len(header):
                raise CteError("INVALID_CTE_SYNTAX",
                               "UNION members must have the same number of columns")
            new.extend(dedup(rows))
        result.extend(new)
        working = new
    return header, result


def run_query(q, env, scope):
    """Run a (possibly compound / WITH-prefixed) query; returns (header, rows)."""
    if q.ctes:
        env = materialize_ctes(q, env, scope)
        inner = Scope(env, scope.parent, scope.parent_row)
    else:
        inner = scope
    if isinstance(q, Compound):
        res = run_compound(q, env, inner)
    else:
        res = execute(q, env, inner)
    if inner.outer_used:
        scope.outer_used = True
    return res


def run_compound(q, env, scope):
    header = None
    out = []
    for idx, part in enumerate(q.parts):
        sub = Scope(env, scope.parent, scope.parent_row)
        h, rows = run_query(part, env, sub)
        if sub.outer_used:
            scope.outer_used = True
        if header is None:
            header = list(h)
        elif len(h) != len(header):
            raise QueryError("UNION members must have the same number of columns")
        out.extend(rows)
        if idx > 0 and not q.ops[idx - 1]:
            seen = set()
            uniq = []
            for r in out:
                k = tuple(_hashable(v) for v in r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            out = uniq
    if q.order_by:
        low = [h.lower() for h in header]
        keys = []
        for e, desc in q.order_by:
            if isinstance(e, Lit) and isinstance(e.value, int) and 1 <= e.value <= len(header):
                keys.append((e.value - 1, desc))
            elif isinstance(e, Col) and e.name.lower() in low:
                keys.append((low.index(e.name.lower()), desc))
            else:
                raise QueryError("ORDER BY of a UNION must reference output columns")
        for idx, desc in reversed(keys):
            out.sort(key=lambda r: sort_key(r[idx]), reverse=desc)
    start = q.offset or 0
    out = out[start:start + q.limit] if q.limit is not None else out[start:]
    return header, out


def execute(q, env, scope):
    tables = env.tables

    def load(tref):
        if tref.query is not None:
            sub = Scope(env, scope.parent, scope.parent_row)
            header, rows = run_query(tref.query, env, sub)
            if sub.outer_used:
                scope.outer_used = True
            header, rows = rows_to_source_data(header, rows)
            return Source(tref.alias, tref.alias, header, rows)
        cte = env.ctes.get(tref.name.lower())
        if isinstance(cte, PendingCte):
            if find_table(tref.name) is None:
                deps = referenced_tables(cte.cte.query)
                for c in cte.ctes:
                    if c.name.lower() in deps and c is not cte.cte:
                        raise CteError("CYCLIC_REFERENCE",
                                       f"CTE '{cte.cte.name}' is referenced before it is defined "
                                       f"(cyclic reference)")
                raise CteError("CTE_NOT_FOUND",
                               f"CTE '{tref.name}' is referenced before it is defined")
            cte = None
        if cte is not None:
            header, rows = cte
            return Source(tref.alias or tref.name, tref.name, header, rows)
        name = find_table(tref.name)
        if name is None:
            raise QueryError(f"Unknown table '{tref.name}'")
        cache = env.shared["tables"]
        if name not in cache:
            cache[name] = load_table(tables[name])
        header, rows = cache[name]
        return Source(tref.alias or name, name, header, rows)

    def find_table(name):
        if name in tables:
            return name
        lowered = {k.lower(): k for k in tables}
        return lowered.get(name.lower())

    sources = [load(q.table)] if q.table is not None else []
    for j in q.joins:
        sources.append(load(j.table))
    aliases = [s.alias for s in sources]
    if len(set(aliases)) != len(aliases):
        raise QueryError("Duplicate table alias in query")
    scope.ctx = Context(sources)

    # Build joined rows (each row is a list aligned with sources; None = null-extended)
    rows = [[r] for r in sources[0].rows] if sources else [[]]
    for k, j in enumerate(q.joins, start=1):
        if contains_agg(j.on):
            raise QueryError("Aggregates are not allowed in ON")
        sub_ctx = Context(sources[: k + 1])
        ev = Evaluator(sub_ctx, scope)
        right_rows = sources[k].rows
        new_rows = []
        right_matched = [False] * len(right_rows)
        width = k
        for lr in rows:
            matched = False
            for ri, rr in enumerate(right_rows):
                cand = lr + [rr]
                if truthy(ev.eval(j.on, cand)):
                    new_rows.append(cand)
                    matched = True
                    right_matched[ri] = True
            if not matched and j.kind in ("LEFT", "FULL"):
                new_rows.append(lr + [None])
        if j.kind in ("RIGHT", "FULL"):
            for ri, rr in enumerate(right_rows):
                if not right_matched[ri]:
                    new_rows.append([None] * width + [rr])
        rows = new_rows

    ctx = scope.ctx
    ev = Evaluator(ctx, scope)

    # Expand select list
    items = []  # (header, expr)
    for it in q.items:
        if isinstance(it.expr, Star):
            idxs = range(len(sources))
            if it.expr.qual is not None:
                idxs = [i for i, s in enumerate(sources) if s.alias == it.expr.qual
                        or s.table_name == it.expr.qual]
                if not idxs:
                    raise QueryError(f"Unknown table or alias '{it.expr.qual}'")
            for i in idxs:
                for h in sources[i].header:
                    items.append((h, Col(sources[i].alias, h)))
        else:
            if it.alias is not None:
                name = it.alias
            elif isinstance(it.expr, Col):
                name = it.expr.name
            else:
                name = it.text
            items.append((name, it.expr))

    # Validate column references early
    for _, e in items:
        for c in iter_cols(e):
            ev.col_key(c)
        if isinstance(e, Agg) and e.arg is not None:
            for c in iter_cols(e.arg):
                ev.col_key(c)

    for e in [q.where, q.having] + [j.on for j in q.joins]:
        if e is not None and contains_window(e):
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window functions are not allowed in WHERE, HAVING or ON")

    if q.where is not None:
        if contains_agg(q.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        rows = [r for r in rows if truthy(ev.eval(q.where, r))]

    has_agg = any(contains_agg(e) for _, e in items) or (
        q.having is not None and contains_agg(q.having))
    grouped = bool(q.group_by) or has_agg or q.having is not None

    out_names = [n for n, _ in items]
    output_alias_map = {}
    for n, e in items:
        output_alias_map.setdefault(n, e)
        output_alias_map.setdefault(n.lower(), e)

    def order_expr(e):
        # Unqualified identifiers that match an output alias refer to it.
        if isinstance(e, Col) and e.qual is None:
            try:
                ctx.resolve(e)
                for n, ie in items:
                    if n == e.name and not (isinstance(ie, Col) and ctx.resolve(ie) == ctx.resolve(e)):
                        return ie
                return e
            except QueryError:
                if e.name in output_alias_map:
                    return output_alias_map[e.name]
                if e.name.lower() in output_alias_map:
                    return output_alias_map[e.name.lower()]
                raise
        return e

    order_items = [(order_expr(e), d) for e, d in q.order_by]

    # records: (rep_row, group_or_None)
    if grouped:
        group_keys = [ev.col_key(c) for c in q.group_by]
        key_set = set(group_keys)

        def check_grouped(e, where):
            if isinstance(e, Agg):
                return
            for c in iter_cols(e):
                k = ev.col_key(c)
                if k[0] != "o" and k not in key_set:
                    raise QueryError(
                        f"Column '{(c.qual + '.') if c.qual else ''}{c.name}' must appear in "
                        f"GROUP BY or be used in an aggregate ({where})")

        def check_tree(e, where):
            if isinstance(e, Agg):
                return
            if isinstance(e, Window):
                for c in window_children(e):
                    check_tree(c, where)
                return
            if isinstance(e, Col):
                check_grouped(e, where)
            elif isinstance(e, (BinOp, Arith)):
                check_tree(e.left, where)
                check_tree(e.right, where)
            elif isinstance(e, (Not, Neg, IsNull)):
                check_tree(e.expr, where)

        for _, e in items:
            check_tree(e, "SELECT")
        if q.having is not None:
            check_tree(q.having, "HAVING")
        for e, _ in order_items:
            check_tree(e, "ORDER BY")

        groups = {}
        order = []
        for r in rows:
            key = tuple(_hashable(None if r[i] is None else r[i].get(n))
                        for i, n in group_keys)
            g = groups.get(key)
            if g is None:
                g = []
                groups[key] = g
                order.append(key)
            g.append(r)
        if not q.group_by:
            records = [(rows[0] if rows else [None] * len(sources), rows)]
        else:
            # Deterministic default ordering for grouped output: by group key.
            order.sort(key=lambda k: tuple(sort_key(v) for v in k))
            records = [(groups[k][0], groups[k]) for k in order]
        if q.having is not None:
            records = [(r, g) for r, g in records if truthy(ev.eval(q.having, r, g))]
    else:
        for e, _ in order_items:
            if contains_agg(e):
                raise QueryError("Aggregates in ORDER BY require GROUP BY")
        records = [(r, None) for r in rows]

    windows = []
    for e in [e for _, e in items] + [e for e, _ in order_items]:
        for w in iter_windows(e):
            if all(w is not x for x in windows):
                windows.append(w)
    if windows:
        compute_windows(windows, ev, records)

    results = []
    for r, g in records:
        vals = tuple(ev.eval(e, r, g) for _, e in items)
        results.append((vals, r, g))

    if q.distinct:
        seen = set()
        uniq = []
        for rec in results:
            k = tuple(_hashable(v) for v in rec[0])
            if k not in seen:
                seen.add(k)
                uniq.append(rec)
        results = uniq

    if order_items:
        keyed = [(tuple(sort_key(ev.eval(e, r, g)) for e, _ in order_items), vals)
                 for vals, r, g in results]
        for idx in range(len(order_items) - 1, -1, -1):
            keyed.sort(key=lambda kv: kv[0][idx], reverse=order_items[idx][1])
        out_rows = [vals for _, vals in keyed]
    else:
        out_rows = [vals for vals, _, _ in results]

    start = q.offset or 0
    if q.limit is not None:
        out_rows = out_rows[start:start + q.limit]
    else:
        out_rows = out_rows[start:]
    return out_names, out_rows


def _hashable(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# --------------------------------------------------------------------------- output

def to_markdown(header, rows):
    str_rows = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in str_rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in str_rows:
        lines.append("| " + " | ".join(c.replace("|", "\\|").ljust(widths[i])
                                       for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    p = Path(path)
    if p.parent and not p.parent.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        p = Path(arg)
        if len(arg) < 4096 and p.is_file():
            return p.read_text(encoding="utf-8")
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument(
        "--sharded",
        action="append",
        default=[],
        metavar="TABLE=GLOB",
        help="Merge all files matching GLOB into table TABLE (repeatable)",
    )
    ap.add_argument("--out", help="Optional path for the CSV result")
    args = ap.parse_args(argv)

    try:
        if not Path(args.data).is_dir():
            raise QueryError(f"Data directory not found: {args.data}")
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        q = Parser(sql).parse()
        tables = discover_tables(args.data)
        for spec in args.sharded:
            name, files = resolve_sharded(spec)
            tables[name] = files
        env = Env(tables)
        header, rows = run_query(q, env, Scope(env))
    except QueryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.exit_code
    except RecursionError:
        print("Error: query too deeply nested", file=sys.stderr)
        return 1

    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as exc:
            print(f"Error: cannot write output: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
