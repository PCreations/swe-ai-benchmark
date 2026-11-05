#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2 compressed).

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
from decimal import Decimal, InvalidOperation, localcontext


class QueryError(Exception):
    """Any user-facing error (bad SQL, missing table, invalid data...)."""
    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3): INVALID_WINDOW_SPEC, FRAME_ERROR,
    NESTED_WINDOW_ERROR."""
    exit_code = 3

    def __init__(self, kind, msg):
        self.kind = kind
        super().__init__("WINDOW_ERROR (%s): %s" % (kind, msg))


class CTEError(QueryError):
    """CTE_ERROR group (exit code 4): INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED,
    CTE_NOT_FOUND, CYCLIC_REFERENCE."""
    exit_code = 4

    def __init__(self, kind, msg):
        self.kind = kind
        super().__init__("CTE_ERROR (%s): %s" % (kind, msg))


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5): SCALAR_SUBQUERY_MULTIPLE_ROWS,
    INVALID_SUBQUERY_REFERENCE, CORRELATED_SUBQUERY_ERROR."""
    exit_code = 5

    def __init__(self, kind, msg):
        self.kind = kind
        super().__init__("SUBQUERY_ERROR (%s): %s" % (kind, msg))


# =============================================================== tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS",
    "WITH", "RECURSIVE", "UNION", "ALL", "IN", "EXISTS",
}
AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>|\+|-|/|%)
  | (?P<punct>[(),.*;])
    """,
    re.VERBOSE,
)


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # 'kw', 'ident', 'num', 'str', 'op', 'punct', 'eof'
        self.value = value
        self.pos = pos


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise QueryError("Unexpected character %r at position %d" % (text[pos], pos))
        kind = m.lastgroup
        raw = m.group(kind)
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "num":
            tokens.append(Token("num", int(raw) if "." not in raw else Decimal(raw), m.start()))
        elif kind == "str":
            tokens.append(Token("str", raw[1:-1].replace("''", "'"), m.start()))
        elif kind == "qident":
            q = raw[0]
            tokens.append(Token("ident", raw[1:-1].replace(q + q, q), m.start()))
        elif kind == "ident":
            up = raw.upper()
            tokens.append(Token("kw", up, m.start()) if up in KEYWORDS
                          else Token("ident", raw, m.start()))
        elif kind == "op":
            tokens.append(Token("op", "!=" if raw == "<>" else raw, m.start()))
        else:
            tokens.append(Token("punct", raw, m.start()))
    tokens.append(Token("eof", None, len(text)))
    return tokens


# =============================================================== AST

class Column:
    def __init__(self, parts):
        self.parts = parts
        self.index = None
        self.depth = 0  # >0: column of the depth-th enclosing (outer) query

    def text(self):
        return ".".join(self.parts)


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value.replace("'", "''")
        return str(self.value)


class Aggregate:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter  # FILTER (WHERE cond) or None

    def text(self):
        inner = "*" if self.arg is None else self.arg.text()
        if self.distinct:
            inner = "DISTINCT " + inner
        out = "%s(%s)" % (self.func, inner)
        if self.filter is not None:
            out += " FILTER (WHERE %s)" % self.filter.text()
        return out


class Frame:
    """Window frame: mode ROWS/RANGE, bounds are (kind, n) with kind in
    UNBOUNDED_PRECEDING, PRECEDING, CURRENT_ROW, FOLLOWING, UNBOUNDED_FOLLOWING."""
    def __init__(self, mode, start, end):
        self.mode = mode
        self.start = start
        self.end = end


class WindowFunc:
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # COUNT/SUM/AVG/MIN/MAX/ROW_NUMBER/RANK/DENSE_RANK
        self.arg = arg  # None for '*' / ranking functions
        self.partition = partition  # list of exprs
        self.order = order  # list of OrderItem
        self.frame = frame  # Frame or None
        self.values = None  # computed per output unit

    def text(self):
        inner = "*" if (self.arg is None and self.func == "COUNT") else \
            ("" if self.arg is None else self.arg.text())
        spec = []
        if self.partition:
            spec.append("PARTITION BY " + ", ".join(e.text() for e in self.partition))
        if self.order:
            spec.append("ORDER BY " + ", ".join(
                o.expr.text() + (" DESC" if o.desc else "") for o in self.order))
        return "%s(%s) OVER (%s)" % (self.func, inner, " ".join(spec))


def subexprs(expr):
    """Direct child expressions of a node (subquery bodies are not included)."""
    if isinstance(expr, Aggregate):
        out = [] if expr.arg is None else [expr.arg]
        return out + ([] if expr.filter is None else [expr.filter])
    if isinstance(expr, WindowFunc):
        out = [] if expr.arg is None else [expr.arg]
        return out + list(expr.partition) + [o.expr for o in expr.order]
    if isinstance(expr, BinOp):
        return [expr.left, expr.right]
    if isinstance(expr, (Not, IsNull, Neg)):
        return [expr.operand]
    if isinstance(expr, InSubquery):
        return [expr.operand]
    if isinstance(expr, InList):
        return [expr.operand] + list(expr.items)
    return []


def contains_window(expr):
    if isinstance(expr, WindowFunc):
        return True
    return any(contains_window(e) for e in subexprs(expr))


def collect_windows(expr, out):
    if isinstance(expr, WindowFunc):
        out.append(expr)
        return
    for e in subexprs(expr):
        collect_windows(e, out)


class BinOp:
    def __init__(self, op, left, right):
        self.op = op  # AND, OR, =, !=, <, <=, >, >=, LIKE
        self.left = left
        self.right = right

    def text(self):
        return "%s %s %s" % (self.left.text(), self.op, self.right.text())


class Not:
    def __init__(self, operand):
        self.operand = operand

    def text(self):
        return "NOT %s" % self.operand.text()


class IsNull:
    def __init__(self, operand, negated):
        self.operand = operand
        self.negated = negated

    def text(self):
        return "%s IS %sNULL" % (self.operand.text(), "NOT " if self.negated else "")


class Neg:
    def __init__(self, operand):
        self.operand = operand

    def text(self):
        return "-%s" % self.operand.text()


class SubqueryExpr:
    """Base for expressions holding a nested query. `outer_scope` is set when
    the enclosing query is bound."""
    outer_scope = None


class ScalarSubquery(SubqueryExpr):
    def __init__(self, query):
        self.query = query

    def text(self):
        return "(subquery)"


class Exists(SubqueryExpr):
    def __init__(self, query):
        self.query = query

    def text(self):
        return "EXISTS (subquery)"


class InSubquery(SubqueryExpr):
    def __init__(self, operand, query, negated):
        self.operand = operand
        self.query = query
        self.negated = negated

    def text(self):
        return "%s %sIN (subquery)" % (self.operand.text(), "NOT " if self.negated else "")


class InList:
    def __init__(self, operand, items, negated):
        self.operand = operand
        self.items = items
        self.negated = negated

    def text(self):
        return "%s %sIN (%s)" % (self.operand.text(), "NOT " if self.negated else "",
                                 ", ".join(e.text() for e in self.items))


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, parts, alias):
        self.parts = parts
        self.alias = alias


class DerivedTable:
    """A subquery in FROM / JOIN: (SELECT ...) [AS] alias."""
    def __init__(self, query, alias):
        self.query = query
        self.alias = alias


class Join:
    def __init__(self, kind, table, condition):
        self.kind = kind  # INNER/LEFT/RIGHT/FULL
        self.table = table
        self.condition = condition


class OrderItem:
    def __init__(self, expr, desc):
        self.expr = expr
        self.desc = desc


class Query:
    def __init__(self):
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
        self.ctes = []  # list of CteDef (from a WITH clause)


class SetOp:
    """UNION [ALL] of two query bodies; ORDER BY/LIMIT apply to the result."""
    def __init__(self, left, right, all_):
        self.left = left
        self.right = right
        self.all = all_
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = []


class CteDef:
    def __init__(self, name, columns, query, recursive):
        self.name = name
        self.columns = columns  # optional explicit column names
        self.query = query
        self.recursive = recursive


# =============================================================== parser

class Parser:
    def __init__(self, text):
        self.tokens = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.tokens[min(self.i + offset, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.i]
        if tok.kind != "eof":
            self.i += 1
        return tok

    def at_kw(self, *words):
        t = self.peek()
        return t.kind == "kw" and t.value in words

    def at_punct(self, value, offset=0):
        t = self.peek(offset)
        return t.kind == "punct" and t.value == value

    def accept_kw(self, word):
        return self.advance() if self.at_kw(word) else None

    def accept_punct(self, value):
        return self.advance() if self.at_punct(value) else None

    def expect_kw(self, word):
        tok = self.accept_kw(word)
        if tok is None:
            self.error("Expected %s" % word)
        return tok

    def expect_punct(self, value):
        tok = self.accept_punct(value)
        if tok is None:
            self.error("Expected '%s'" % value)
        return tok

    def expect_ident(self):
        if self.peek().kind != "ident":
            self.error("Expected identifier")
        return self.advance().value

    def error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError("%s near %s (position %d)" % (msg, found, t.pos))

    def parse(self):
        q = self.parse_query()
        self.accept_punct(";")
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return q

    def at_query_start(self, offset=0):
        t = self.peek(offset)
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def cte_error(self, msg):
        t = self.peek()
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise CTEError("INVALID_CTE_SYNTAX", "%s near %s (position %d)" % (msg, found, t.pos))

    def parse_query(self):
        """[WITH ...] select_body"""
        ctes = []
        if self.at_kw("WITH"):
            ctes = self.parse_with()
            if not self.at_kw("SELECT"):
                self.cte_error("Expected main query (SELECT) after WITH clause")
        body = self.parse_select_body()
        body.ctes = ctes
        return body

    def parse_with(self):
        self.expect_kw("WITH")
        recursive = bool(self.accept_kw("RECURSIVE"))
        ctes = []
        seen = set()
        while True:
            if self.peek().kind != "ident":
                self.cte_error("Expected CTE name")
            name = self.advance().value
            if name.lower() in seen:
                self.cte_error("Duplicate CTE name %s" % name)
            seen.add(name.lower())
            columns = None
            if self.accept_punct("("):
                columns = []
                while True:
                    if self.peek().kind != "ident":
                        self.cte_error("Expected column name in CTE column list")
                    columns.append(self.advance().value)
                    if not self.accept_punct(","):
                        break
                if not self.accept_punct(")"):
                    self.cte_error("Expected ')' after CTE column list")
                if len({c.lower() for c in columns}) != len(columns):
                    self.cte_error("Duplicate column name in CTE column list")
            if not self.accept_kw("AS"):
                self.cte_error("Expected AS after CTE name")
            if not self.accept_punct("("):
                self.cte_error("Expected '(' before CTE query")
            if not self.at_query_start():
                self.cte_error("Expected SELECT in CTE body")
            body = self.parse_query()
            if not self.accept_punct(")"):
                self.cte_error("Expected ')' after CTE query")
            ctes.append(CteDef(name, columns, body, recursive))
            if not self.accept_punct(","):
                break
        return ctes

    def parse_select_body(self):
        body = self.parse_select_core()
        while self.accept_kw("UNION"):
            all_ = bool(self.accept_kw("ALL"))
            if not all_:
                self.accept_kw("DISTINCT")
            body = SetOp(body, self.parse_select_core(), all_)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            body.order_by.append(self.parse_order_item())
            while self.accept_punct(","):
                body.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            body.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            body.offset = self.parse_nonneg_int("OFFSET")
        return body

    def parse_select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        q.distinct = bool(self.accept_kw("DISTINCT"))
        q.select = [self.parse_select_item()]
        while self.accept_punct(","):
            q.select.append(self.parse_select_item())
        self.expect_kw("FROM")
        q.table = self.parse_table_ref()
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            q.joins.append(self.parse_join())
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_column_ref())
            while self.accept_punct(","):
                q.group_by.append(self.parse_column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        return q

    def parse_nonneg_int(self, what):
        t = self.peek()
        if t.kind != "num" or not isinstance(t.value, int):
            self.error("%s requires a non-negative integer" % what)
        return self.advance().value

    def parse_select_item(self):
        if self.accept_punct("*"):
            return SelectItem(Star(), None)
        # qualified star: a.b.*
        j = 0
        parts = []
        while self.peek(j).kind == "ident" and self.at_punct(".", j + 1):
            parts.append(self.peek(j).value)
            j += 2
            if self.at_punct("*", j):
                self.i += j + 1
                return SelectItem(Star(parts), None)
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            alias = self.parse_alias()
        elif self.peek().kind in ("ident", "str"):
            alias = self.parse_alias()
        return SelectItem(expr, alias)

    def parse_alias(self):
        if self.peek().kind in ("ident", "str"):
            return self.advance().value
        self.error("Expected alias")

    def parse_table_ref(self):
        if self.at_punct("("):
            if not self.at_query_start(1):
                self.error("Expected subquery")
            self.advance()
            sub = self.parse_query()
            self.expect_punct(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_ident()
            elif self.peek().kind == "ident":
                alias = self.advance().value
            return DerivedTable(sub, alias)
        parts = [self.expect_ident()]
        while self.accept_punct("."):
            parts.append(self.expect_ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.advance().value
        return TableRef(parts, alias)

    def parse_join(self):
        kind = "INNER"
        if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
            kind = self.advance().value
            if kind != "INNER":
                self.accept_kw("OUTER")
        self.expect_kw("JOIN")
        table = self.parse_table_ref()
        self.expect_kw("ON")
        return Join(kind, table, self.parse_expr())

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_column_ref(self):
        parts = [self.expect_ident()]
        while self.accept_punct("."):
            parts.append(self.expect_ident())
        return Column(parts)

    # precedence: OR < AND < NOT < comparison < primary
    def parse_expr(self):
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
            return Not(self.parse_not())
        return self.parse_comparison()

    COMPARISONS = ("=", "!=", "<", "<=", ">", ">=")

    def parse_comparison(self):
        left = self.parse_additive()
        t = self.peek()
        if t.kind == "op" and t.value in self.COMPARISONS:
            self.advance()
            return BinOp(t.value, left, self.parse_additive())
        negated = False
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value in ("LIKE", "IN"):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            e = BinOp("LIKE", left, self.parse_additive())
            return Not(e) if negated else e
        if self.accept_kw("IN"):
            self.expect_punct("(")
            if self.at_query_start():
                sub = self.parse_query()
                self.expect_punct(")")
                return InSubquery(left, sub, negated)
            items = [self.parse_expr()]
            while self.accept_punct(","):
                items.append(self.parse_expr())
            self.expect_punct(")")
            return InList(left, items, negated)
        if self.accept_kw("IS"):
            negated = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, negated)
        return left

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "op" and t.value in ops

    def parse_additive(self):
        left = self.parse_multiplicative()
        while self.at_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_multiplicative())
        return left

    def parse_multiplicative(self):
        left = self.parse_unary()
        while self.at_op("/", "%") or self.at_punct("*"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.advance()
            operand = self.parse_unary()
            if isinstance(operand, Literal) and is_num(operand.value):
                return Literal(-operand.value)
            return Neg(operand)
        if self.at_op("+"):
            self.advance()
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.kind == "punct" and t.value == "(" and self.at_query_start(1):
            self.advance()
            sub = self.parse_query()
            self.expect_punct(")")
            return ScalarSubquery(sub)
        if t.kind == "kw" and t.value == "EXISTS":
            self.advance()
            self.expect_punct("(")
            if not self.at_query_start():
                self.error("Expected subquery after EXISTS")
            sub = self.parse_query()
            self.expect_punct(")")
            return Exists(sub)
        if t.kind == "punct" and t.value == "(":
            self.advance()
            e = self.parse_expr()
            self.expect_punct(")")
            return e
        if t.kind in ("num", "str"):
            self.advance()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "ident":
            if t.value.upper() in AGGREGATES and self.at_punct("(", 1):
                return self.parse_aggregate()
            if t.value.upper() in RANKING and self.at_punct("(", 1):
                return self.parse_ranking()
            return self.parse_column_ref()
        self.error("Expected expression")

    def at_word(self, *words, offset=0):
        t = self.peek(offset)
        return t.kind in ("kw", "ident") and isinstance(t.value, str) \
            and t.value.upper() in words

    def accept_word(self, word):
        return self.advance() if self.at_word(word) else None

    def at_over(self):
        return self.at_word("OVER") and self.at_punct("(", 1)

    def parse_aggregate(self):
        func = self.advance().value.upper()
        self.expect_punct("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.accept_punct("*"):
            if func != "COUNT" or distinct:
                self.error("Only COUNT(*) may use '*'")
            arg = None
        else:
            arg = self.parse_expr()
        self.expect_punct(")")
        filt = None
        if self.at_word("FILTER") and self.at_punct("(", 1):
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.parse_expr()
            self.expect_punct(")")
            if contains_aggregate(filt) or contains_window(filt):
                raise QueryError("Aggregate/window functions are not allowed in FILTER")
        if self.at_over():
            if filt is not None:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "FILTER is not supported with window functions")
            if distinct:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "DISTINCT is not supported in window functions")
            if arg is not None and contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested")
            return self.parse_over(func, arg)
        if arg is not None and contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window function not allowed inside aggregate %s" % func)
        if arg is not None and contains_aggregate(arg):
            raise QueryError("Aggregate functions cannot be nested in %s" % func)
        return Aggregate(func, arg, distinct, filt)

    def parse_ranking(self):
        func = self.advance().value.upper()
        self.expect_punct("(")
        self.expect_punct(")")
        if not self.at_over():
            raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
        return self.parse_over(func, None)

    def parse_over(self, func, arg):
        self.advance()  # OVER
        self.expect_punct("(")
        partition, order, frame = [], [], None
        if self.accept_word("PARTITION"):
            self.expect_kw("BY")
            if self.at_punct(")") or self.at_kw("ORDER") or self.at_word("ROWS", "RANGE") \
                    or self.peek().kind == "eof":
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "PARTITION BY requires at least one expression")
            partition.append(self.parse_window_expr())
            while self.accept_punct(","):
                partition.append(self.parse_window_expr())
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            if self.at_punct(")") or self.at_word("ROWS", "RANGE"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "ORDER BY requires at least one expression")
            order.append(self.parse_window_order_item())
            while self.accept_punct(","):
                order.append(self.parse_window_order_item())
        if self.at_word("ROWS", "RANGE"):
            frame = self.parse_frame()
        if not self.accept_punct(")"):
            t = self.peek()
            found = "end of query" if t.kind == "eof" else repr(t.value)
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Invalid window specification near %s (position %d)"
                              % (found, t.pos))
        if func in RANKING and frame is not None:
            frame = None  # ranking functions ignore frames
        return WindowFunc(func, arg, partition, order, frame)

    def parse_window_expr(self):
        e = self.parse_expr()
        if contains_window(e):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions are not allowed inside a window specification")
        return e

    def parse_window_order_item(self):
        oi = self.parse_order_item()
        if contains_window(oi.expr):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions are not allowed inside a window specification")
        return oi

    FRAME_RANK = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT_ROW": 2,
                  "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}

    def parse_frame(self):
        mode = self.advance().value.upper()
        if self.accept_word("BETWEEN"):
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause")
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CURRENT_ROW", 0)
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if self.FRAME_RANK[start[0]] > self.FRAME_RANK[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot come after frame end")
        if mode == "RANGE" and (start[0] in ("PRECEDING", "FOLLOWING")
                                or end[0] in ("PRECEDING", "FOLLOWING")):
            raise WindowError("FRAME_ERROR",
                              "RANGE frames only support UNBOUNDED and CURRENT ROW bounds")
        return Frame(mode, start, end)

    def parse_frame_bound(self):
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("UNBOUNDED_PRECEDING", 0)
            if self.accept_word("FOLLOWING"):
                return ("UNBOUNDED_FOLLOWING", 0)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_word("CURRENT"):
            if not self.accept_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            return ("CURRENT_ROW", 0)
        t = self.peek()
        if t.kind == "num" and isinstance(t.value, int):
            self.advance()
            if self.accept_word("PRECEDING"):
                return ("PRECEDING", t.value)
            if self.accept_word("FOLLOWING"):
                return ("FOLLOWING", t.value)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after %d" % t.value)
        raise WindowError("FRAME_ERROR", "Invalid frame bound")


# =============================================================== values

INT_RE = re.compile(r"[+-]?\d+")
DEC_RE = re.compile(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?")


def number_or_none(s):
    """Parse a string as int/Decimal; return None if not numeric."""
    try:
        if INT_RE.fullmatch(s):
            return int(s)
        if DEC_RE.fullmatch(s):
            return Decimal(s)
    except (ValueError, InvalidOperation):
        pass
    return None


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        return number_or_none(v.strip())
    return None


def coerce_pair(a, b):
    """Make two non-null values comparable (numeric if both can be numbers)."""
    if is_num(a) and is_num(b):
        return a, b
    if is_num(a) or is_num(b):
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            return na, nb
        return format_value(a), format_value(b)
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
    raise QueryError("Unknown operator %s" % op)


_like_cache = {}


def like(value, pattern):
    if value is None or pattern is None:
        return None
    value, pattern = format_value(value), format_value(pattern)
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
    return rx.fullmatch(value) is not None


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
        return s
    return str(v)


def sort_key(v):
    """Total ordering across numbers, strings and NULLs (NULLs sort last)."""
    if v is None:
        return (2, 0)
    if is_num(v):
        return (0, v)
    return (1, v)


class Desc:
    """Wrapper inverting comparison for descending sort keys."""
    __slots__ = ("k",)

    def __init__(self, k):
        self.k = k

    def __lt__(self, other):
        return other.k < self.k

    def __eq__(self, other):
        return self.k == other.k


def hash_key(v):
    """Key for equality-based grouping/joining (numbers by value)."""
    if v is None:
        return None
    n = to_number(v)
    if n is not None:
        return ("n", Decimal(n).normalize())
    return ("s", v)


def truthy(v):
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    raise QueryError("Expected boolean expression, got %r" % v)


# =============================================================== data loading

class Table:
    def __init__(self, name, path, columns, rows):
        self.name = name
        self.path = path
        self.columns = columns
        self.rows = rows


FORMATS = (".parquet", ".jsonl", ".json", ".csv", ".tsv")
COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(fn):
    """Return (stem, format, compression) for a supported data file, else None."""
    low = fn.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c[1:]
            fn, low = fn[: -len(c)], low[: -len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(low) > len(f):
            return fn[: -len(f)], f[1:], comp
    return None


def table_name_for(root, dirpath, stem):
    rel = os.path.relpath(dirpath, root)
    parts = [] if rel == "." else rel.split(os.sep)
    parts.append(stem)
    return ".".join(p.replace(".", "_") for p in parts)


def discover_tables(root):
    """Map lowercased table name -> {exact name: [(path, fmt, comp), ...]}."""
    if not os.path.isdir(root):
        raise QueryError("Data directory not found: %s" % root)
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = table_name_for(root, dirpath, stem)
            found.setdefault(name.lower(), {}).setdefault(name, []).append(
                (os.path.join(dirpath, fn), fmt, comp))
    return found


def read_bytes(path, comp):
    try:
        if comp == "gz":
            with gzip.open(path, "rb") as fh:
                return fh.read()
        if comp == "bz2":
            with bz2.open(path, "rb") as fh:
                return fh.read()
    except (OSError, EOFError, ValueError) as e:
        raise QueryError("Cannot decompress %s: %s" % (path, e))
    with open(path, "rb") as fh:
        return fh.read()


def decode_text(data, path):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError("File is not valid UTF-8: %s" % path)


def native_value(v):
    """Convert a JSON/Parquet value to the engine's value types."""
    if v is None or isinstance(v, (bool, int, str, Decimal)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return Decimal(repr(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def read_delimited(text, path, delimiter):
    """Return (header, raw string rows); typing happens after combining files."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError("Invalid file (no header): %s" % path)
    except csv.Error as e:
        raise QueryError("Invalid file %s: %s" % (path, e))
    header = [h.strip() for h in header]
    if not header or any(h == "" for h in header):
        raise QueryError("Invalid file (missing header): %s" % path)
    rows = []
    try:
        for lineno, rec in enumerate(reader, start=2):
            if not rec:
                continue
            if len(rec) != len(header):
                raise QueryError("Row %d of %s has %d fields, expected %d"
                                 % (lineno, path, len(rec), len(header)))
            rows.append(rec)
    except csv.Error as e:
        raise QueryError("Invalid file %s: %s" % (path, e))
    return header, rows


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON record in %s: expected an object" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [tuple(native_value(rec.get(k)) for k in header) for rec in records]
    return header, rows


def read_json(text, path):
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise QueryError("Invalid JSON file %s: %s" % (path, e))
    if isinstance(doc, list):
        return records_to_table(doc, path)
    if not isinstance(doc, dict):
        raise QueryError("Invalid JSON file %s: expected an object or array" % path)
    header = list(doc.keys())
    if all(isinstance(v, list) for v in doc.values()):
        lengths = {len(v) for v in doc.values()}
        if len(lengths) > 1:
            raise QueryError("Invalid JSON file %s: columns have different lengths" % path)
        n = lengths.pop() if lengths else 0
        rows = [tuple(native_value(doc[k][i]) for k in header) for i in range(n)]
        return header, rows
    # a single record object
    return records_to_table([doc], path)


def read_jsonl(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError("Invalid JSON on line %d of %s: %s" % (lineno, path, e))
    return records_to_table(records, path)


def read_parquet(data, path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("pyarrow is required to read Parquet files: %s" % path)
    try:
        # Single-threaded: avoids thread-pool start-up cost/hangs in restricted envs.
        tbl = pq.read_table(io.BytesIO(data), use_threads=False)
    except Exception as e:  # pyarrow raises a variety of error types
        raise QueryError("Invalid Parquet file %s: %s" % (path, e))
    header = list(tbl.column_names)
    cols = [tbl.column(i).to_pylist() for i in range(len(header))]
    rows = [tuple(native_value(c[r]) for c in cols) for r in range(tbl.num_rows)]
    return header, rows


def read_file(path, fmt, comp, skip_empty=False):
    """Return (header, rows, is_text). Text rows hold raw strings to be typed later.

    With skip_empty, a file with no content returns None instead of failing."""
    data = read_bytes(path, comp)
    if skip_empty and not data.strip():
        return None
    if fmt == "parquet":
        h, r = read_parquet(data, path)
        return h, r, False
    text = decode_text(data, path)
    if fmt in ("csv", "tsv"):
        h, r = read_delimited(text, path, "," if fmt == "csv" else "\t")
        return h, r, True
    h, r = (read_json if fmt == "json" else read_jsonl)(text, path)
    return h, r, False


def type_text_rows(raw_rows, ncols):
    """Per-column typing: numeric when every non-empty cell is numeric."""
    numeric = [True] * ncols
    for rec in raw_rows:
        for c in range(ncols):
            if numeric[c] and rec[c] != "" and number_or_none(rec[c]) is None:
                numeric[c] = False
    return [tuple(None if v == "" else (number_or_none(v) if numeric[c] else v)
                  for c, v in enumerate(rec))
            for rec in raw_rows]


def load_table(name, files, skip_empty=False):
    """Load and combine all files of a table; they must share the exact same columns."""
    header = None
    first_path = None
    parts = []
    for path, fmt, comp in files:
        result = read_file(path, fmt, comp, skip_empty)
        if result is None:
            continue
        h, rows, is_text = result
        if len(set(h)) != len(h):
            raise QueryError("Duplicate column names in %s" % path)
        if header is None:
            header, first_path = h, path
        elif h != header:
            if set(h) != set(header):
                raise QueryError(
                    "Files for table %s have different columns: %s has (%s) but %s has (%s)"
                    % (name, first_path, ", ".join(header), path, ", ".join(h)))
            order = [h.index(c) for c in header]
            rows = [tuple(r[i] for i in order) for r in rows]
        parts.append((rows, is_text))
    if header is None:
        # No (non-empty) files: an empty table with no schema.
        return Table(name, None, [], [])
    # Text cells are typed together so a column gets one consistent type.
    typed = iter(type_text_rows([r for rows, t in parts if t for r in rows], len(header)))
    combined = []
    for rows, is_text in parts:
        if is_text:
            combined.extend(next(typed) for _ in rows)
        else:
            combined.extend(rows)
    return Table(name, first_path, header, combined)


def parse_sharded(spec):
    """Parse '<table>=<glob>' into (table name, glob pattern)."""
    name, sep, pattern = spec.partition("=")
    name, pattern = name.strip(), pattern.strip()
    if not sep or not name or not pattern:
        raise QueryError("Invalid --sharded value %r: expected <table>=<glob>" % spec)
    return name, pattern


def sharded_files(name, pattern):
    """Files matching the glob, in lexicographic path order, as (path, fmt, comp)."""
    paths = sorted(p for p in glob.glob(os.path.expanduser(pattern), recursive=True)
                   if os.path.isfile(p))
    files = []
    for path in paths:
        info = split_data_filename(os.path.basename(path))
        if info is None:
            raise QueryError("Unsupported file format for sharded table %s: %s" % (name, path))
        files.append((path, info[1], info[2]))
    return files


# =============================================================== execution

def numeric_or_fail(func, v):
    n = to_number(v)
    if n is None:
        raise QueryError("%s over non-numeric value %r" % (func, v))
    return n


def average(total, count):
    if count == 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 15
        r = Decimal(total) / Decimal(count)
    if r == r.to_integral_value():
        return int(r)
    return r


def aggregate_values(func, values):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(values)
    if not values:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in values:
            total += numeric_or_fail(func, v)
        return total if func == "SUM" else average(total, len(values))
    if func == "MIN":
        return min(values, key=sort_key)
    if func == "MAX":
        return max(values, key=sort_key)
    raise QueryError("Unknown aggregate %s" % func)


def window_order_key(v, desc):
    """NULLs sort after non-NULLs regardless of direction."""
    if v is None:
        return (1, 0)
    k = sort_key(v)
    return (0, Desc(k) if desc else k)

class Scope:
    """Columns of the (joined) row: list of (qualifier set, column name).

    `parent` is the scope of the enclosing query (for correlated subqueries);
    `env` is the CTE environment visible to this query."""

    def __init__(self, parent=None, env=None, in_subquery=False):
        self.cols = []
        self.parent = parent
        self.env = env
        self.in_subquery = in_subquery
        self.correlated = False  # references a column of an enclosing query

    def add_table(self, table, alias):
        if alias:
            quals = {alias.lower()}
        else:
            quals = {table.name.lower(), table.name.split(".")[-1].lower()}
        for c in table.columns:
            self.cols.append((quals, c))

    def width(self):
        return len(self.cols)

    def try_resolve(self, parts):
        name = parts[-1].lower()
        qual = ".".join(parts[:-1]).lower() if len(parts) > 1 else None
        return [i for i, (quals, c) in enumerate(self.cols)
                if c.lower() == name and (qual is None or qual in quals)]

    def resolve(self, parts):
        matches = self.try_resolve(parts)
        if not matches:
            self.unknown(parts)
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
        return matches[0]

    def unknown(self, parts):
        if self.in_subquery:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Unknown column in subquery: %s" % ".".join(parts))
        raise QueryError("Unknown column: %s" % ".".join(parts))

    def resolve_any(self, parts):
        """Resolve locally, then in enclosing scopes. Returns (depth, index)."""
        chain = []
        sc = self
        depth = 0
        while sc is not None:
            matches = sc.try_resolve(parts)
            if len(matches) > 1:
                raise QueryError("Ambiguous column reference: %s" % ".".join(parts))
            if matches:
                for inner in chain:
                    inner.correlated = True
                return depth, matches[0]
            chain.append(sc)
            sc = sc.parent
            depth += 1
        self.unknown(parts)

    def star_indices(self, qualifier):
        if qualifier is None:
            return list(range(len(self.cols)))
        q = ".".join(qualifier).lower()
        idx = [i for i, (quals, _) in enumerate(self.cols) if q in quals]
        if not idx:
            raise QueryError("Unknown table in %s.*" % ".".join(qualifier))
        return idx


class Env:
    """CTE environment: lowercased name -> CteState (or Table for the working
    table of a recursive CTE), chained to the enclosing environment."""

    def __init__(self, entries, parent):
        self.entries = entries
        self.parent = parent

    def lookup(self, name):
        e = self
        while e is not None:
            if name in e.entries:
                return e.entries[name], e
            e = e.parent
        return None, None


class CteState:
    def __init__(self, cte):
        self.cte = cte
        self.table = None
        self.busy = False


MAX_RECURSION = 1000
MAX_RECURSIVE_ROWS = 1000000


def dedupe(rows, seen):
    out = []
    for r in rows:
        k = tuple(hash_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def arith(op, a, b):
    if a is None or b is None:
        return None
    na, nb = to_number(a), to_number(b)
    if na is None or nb is None:
        raise QueryError("Arithmetic %s on non-numeric value %r"
                         % (op, a if na is None else b))
    if op == "+":
        return na + nb
    if op == "-":
        return na - nb
    if op == "*":
        return na * nb
    if nb == 0:
        raise QueryError("Division by zero")
    with localcontext() as ctx:
        ctx.prec = 28
        r = Decimal(na) / Decimal(nb) if op == "/" else Decimal(na) % Decimal(nb)
    if r == r.to_integral_value():
        return int(r)
    return r.normalize() if op == "/" else r


def contains_aggregate(expr):
    if isinstance(expr, Aggregate):
        return True
    return any(contains_aggregate(e) for e in subexprs(expr))


def iter_columns(expr, inside_agg=False):
    """Yield (Column, inside_aggregate) for each column ref in an expression."""
    if isinstance(expr, Column):
        if expr.depth == 0:
            yield expr, inside_agg
    elif isinstance(expr, Aggregate):
        for e in subexprs(expr):
            yield from iter_columns(e, True)
    else:
        for e in subexprs(expr):
            yield from iter_columns(e, inside_agg)


class Executor:
    def __init__(self, data_dir, sharded=()):
        self.catalog = discover_tables(data_dir)
        self.loaded = {}
        self.sharded = set()
        for spec in sharded:
            name, pattern = parse_sharded(spec)
            # A sharded table replaces any same-named table from --data.
            self.catalog[name.lower()] = {name: sharded_files(name, pattern)}
            self.sharded.add(name)
        self.outer_rows = []  # rows of enclosing queries, innermost last
        self.subquery_cache = {}  # id(node) -> (headers, rows) if uncorrelated
        self.working_hits = set()  # ids of recursive working tables read
        self.cur_unit = None
        self.cte_stack = []  # CTEs currently being evaluated

    # -- sources (tables, CTEs, derived tables)
    def get_source(self, parts, env):
        search = env
        while search is not None and len(parts) == 1:
            entry, owner = search.lookup(parts[0].lower())
            if entry is None:
                break
            if isinstance(entry, CteState) and entry.busy and not entry.cte.recursive \
                    and self.cte_stack and self.cte_stack[-1] is entry:
                # a non-recursive CTE naming itself refers to the outer table
                search = owner.parent
                continue
            return self.cte_table(entry, owner)
        if env is not None and ".".join(parts).lower() not in self.catalog:
            raise CTEError("CTE_NOT_FOUND",
                           "Unknown table or CTE: %s" % ".".join(parts))
        return self.get_table(parts)

    def cte_table(self, entry, env):
        if isinstance(entry, Table):  # working table of a recursive CTE
            self.working_hits.add(id(entry))
            return entry
        if entry.table is not None:
            return entry.table
        if entry.busy:
            raise CTEError("CYCLIC_REFERENCE",
                           "Cyclic reference involving CTE %s" % entry.cte.name)
        entry.busy = True
        self.cte_stack.append(entry)
        try:
            entry.table = self.eval_cte(entry.cte, env)
        finally:
            entry.busy = False
            self.cte_stack.pop()
        return entry.table

    def cte_columns(self, cte, headers):
        if cte.columns is None:
            return list(headers)
        if len(cte.columns) != len(headers):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "CTE %s has %d column names but its query returns %d columns"
                           % (cte.name, len(cte.columns), len(headers)))
        return list(cte.columns)

    def eval_cte(self, cte, env):
        q = cte.query
        if cte.recursive and isinstance(q, SetOp) and not q.ctes:
            return self.eval_recursive(cte, env)
        headers, rows, _ = self.execute_query(q, None, env)
        return Table(cte.name, None, self.cte_columns(cte, headers), rows)

    def eval_recursive(self, cte, env):
        q = cte.query
        headers, rows, _ = self.execute_query(q.left, None, env)
        headers = self.cte_columns(cte, headers)
        distinct = not q.all
        seen = set()
        if distinct:
            rows = dedupe(rows, seen)
        result = list(rows)
        working = rows
        for _ in range(MAX_RECURSION):
            if not working:
                return Table(cte.name, None, headers, result)
            wt = Table(cte.name, None, headers, working)
            sub_env = Env({cte.name.lower(): wt}, env)
            self.subquery_cache.clear()
            rh, new, _ = self.execute_query(q.right, None, sub_env)
            if len(rh) != len(headers):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Recursive member of %s returns %d columns, expected %d"
                               % (cte.name, len(rh), len(headers)))
            self.subquery_cache.clear()
            if distinct:
                new = dedupe(new, seen)
            result.extend(new)
            if id(wt) not in self.working_hits:
                # not actually self-referencing: a plain UNION
                return Table(cte.name, None, headers, result)
            self.working_hits.discard(id(wt))
            if len(result) > MAX_RECURSIVE_ROWS:
                break
            working = new
        raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                       "Recursive CTE %s exceeded the maximum recursion depth (%d)"
                       % (cte.name, MAX_RECURSION))

    def source_table(self, ref, scope):
        if isinstance(ref, DerivedTable):
            headers, rows, corr = self.execute_query(ref.query, scope.parent, scope.env,
                                                     in_subquery=True)
            if corr:
                scope.correlated = True
            return Table(ref.alias or "", None, headers, rows)
        return self.get_source(ref.parts, scope.env)

    # -- subqueries
    def run_subquery(self, node, row):
        key = id(node)
        cached = self.subquery_cache.get(key)
        if cached is not None:
            return cached
        scope = node.outer_scope
        self.outer_rows.append(row)
        saved_unit = self.cur_unit
        try:
            headers, rows, corr = self.execute_query(node.query, scope, scope.env,
                                                     in_subquery=True)
        finally:
            self.outer_rows.pop()
            self.cur_unit = saved_unit
        if not corr:
            self.subquery_cache[key] = (headers, rows)
        return headers, rows

    def single_column(self, headers, what):
        if len(headers) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "%s must return exactly one column, got %d"
                                % (what, len(headers)))

    def eval_subquery(self, expr, row, group):
        headers, rows = self.run_subquery(expr, row)
        if isinstance(expr, Exists):
            return bool(rows)
        if isinstance(expr, ScalarSubquery):
            self.single_column(headers, "Scalar subquery")
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(rows))
            return rows[0][0] if rows else None
        self.single_column(headers, "IN subquery")
        v = self.eval(expr.operand, row, group)
        return self.membership(v, [r[0] for r in rows], expr.negated)

    @staticmethod
    def membership(v, values, negated):
        if v is None:
            return None
        found = False
        saw_null = False
        for x in values:
            if x is None:
                saw_null = True
            elif compare("=", v, x):
                found = True
                break
        res = True if found else (None if saw_null else False)
        if res is None:
            return None
        return (not res) if negated else res

    def get_table(self, parts):
        name = ".".join(parts)
        entries = self.catalog.get(name.lower())
        if not entries:
            raise QueryError("Unknown table: %s" % name)
        if len(entries) > 1 and name not in entries:
            raise QueryError("Ambiguous table name: %s" % name)
        tname = name if name in entries else next(iter(entries))
        if tname not in self.loaded:
            self.loaded[tname] = load_table(tname, entries[tname],
                                            skip_empty=tname in self.sharded)
        return self.loaded[tname]

    # -- binding
    def bind(self, expr, scope, allow_agg, where):
        """Resolve column refs to row indices and validate aggregate placement."""
        if isinstance(expr, Column):
            expr.depth, expr.index = scope.resolve_any(expr.parts)
        elif isinstance(expr, Aggregate):
            if not allow_agg:
                raise QueryError("Aggregate %s not allowed in %s" % (expr.text(), where))
            if expr.arg is not None:
                self.bind(expr.arg, scope, False, "aggregate argument")
            if expr.filter is not None:
                self.bind(expr.filter, scope, False, "FILTER clause")
        elif isinstance(expr, SubqueryExpr):
            expr.outer_scope = scope
            if isinstance(expr, InSubquery):
                self.bind(expr.operand, scope, allow_agg, where)
        elif isinstance(expr, WindowFunc):
            if where not in ("SELECT", "ORDER BY"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window function %s not allowed in %s" % (expr.func, where))
            for e in subexprs(expr):
                self.bind(e, scope, allow_agg, where)
        elif isinstance(expr, BinOp):
            self.bind(expr.left, scope, allow_agg, where)
            self.bind(expr.right, scope, allow_agg, where)
        elif isinstance(expr, (Not, IsNull, Neg)):
            self.bind(expr.operand, scope, allow_agg, where)
        elif isinstance(expr, InList):
            for e in subexprs(expr):
                self.bind(e, scope, allow_agg, where)

    # -- evaluation
    def eval(self, expr, row, group=None):
        """Evaluate expr against `row`; `group` is the list of rows when aggregating."""
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, Column):
            if expr.depth:
                row = self.outer_rows[-expr.depth]
            return row[expr.index] if row is not None else None
        if isinstance(expr, Aggregate):
            if group is None:
                raise QueryError("Aggregate %s not allowed here" % expr.text())
            return self.eval_aggregate(expr, group)
        if isinstance(expr, WindowFunc):
            if expr.values is None:
                raise QueryError("Window function %s not allowed here" % expr.func)
            return expr.values[self.cur_unit]
        if isinstance(expr, BinOp):
            if expr.op in ("AND", "OR"):
                short = expr.op == "OR"  # value that short-circuits
                a = self.eval(expr.left, row, group)
                a = None if a is None else truthy(a)
                if a is short:
                    return short
                b = self.eval(expr.right, row, group)
                b = None if b is None else truthy(b)
                if b is short:
                    return short
                return None if (a is None or b is None) else (not short)
            a = self.eval(expr.left, row, group)
            b = self.eval(expr.right, row, group)
            if expr.op == "LIKE":
                return like(a, b)
            if expr.op in ("+", "-", "*", "/", "%"):
                return arith(expr.op, a, b)
            return compare(expr.op, a, b)
        if isinstance(expr, SubqueryExpr):
            return self.eval_subquery(expr, row, group)
        if isinstance(expr, InList):
            v = self.eval(expr.operand, row, group)
            return self.membership(v, [self.eval(e, row, group) for e in expr.items],
                                   expr.negated)
        if isinstance(expr, Neg):
            v = self.eval(expr.operand, row, group)
            return None if v is None else arith("-", 0, v)
        if isinstance(expr, Not):
            v = self.eval(expr.operand, row, group)
            return None if v is None else (not truthy(v))
        if isinstance(expr, IsNull):
            v = self.eval(expr.operand, row, group)
            return (v is not None) if expr.negated else (v is None)
        raise QueryError("Unsupported expression")

    def eval_aggregate(self, agg, group):
        if agg.filter is not None:
            group = [r for r in group if self.eval(agg.filter, r) is True]
        if agg.arg is None:
            return len(group)
        values = [v for v in (self.eval(agg.arg, r) for r in group) if v is not None]
        if agg.distinct:
            seen = {}
            for v in values:
                seen.setdefault(hash_key(v), v)
            values = list(seen.values())
        if agg.func == "COUNT":
            return len(values)
        if not values:
            return None
        return aggregate_values(agg.func, values)

    # -- joins
    def do_join(self, left_rows, left_width, right_table, join):
        right_rows = right_table.rows
        cond = join.condition
        null_left = (None,) * left_width
        null_right = (None,) * len(right_table.columns)

        # Simple equi-join between one column of each side -> hash join.
        equi = None
        if isinstance(cond, BinOp) and cond.op == "=" and isinstance(cond.left, Column) \
                and isinstance(cond.right, Column) and not cond.left.depth \
                and not cond.right.depth:
            li, ri = cond.left.index, cond.right.index
            if li < left_width <= ri:
                equi = (li, ri - left_width)
            elif ri < left_width <= li:
                equi = (ri, li - left_width)

        result = []
        right_matched = [False] * len(right_rows)
        if equi is not None:
            lidx, ridx = equi
            buckets = {}
            for j, r in enumerate(right_rows):
                k = hash_key(r[ridx])
                if k is not None:
                    buckets.setdefault(k, []).append(j)
        for lrow in left_rows:
            if equi is not None:
                k = hash_key(lrow[lidx])
                candidates = buckets.get(k, []) if k is not None else []
                matches = candidates
            else:
                matches = [j for j, r in enumerate(right_rows)
                           if self.eval(cond, lrow + r) is True]
            for j in matches:
                result.append(lrow + right_rows[j])
                right_matched[j] = True
            if not matches and join.kind in ("LEFT", "FULL"):
                result.append(lrow + null_right)
        if join.kind in ("RIGHT", "FULL"):
            for j, r in enumerate(right_rows):
                if not right_matched[j]:
                    result.append(null_left + r)
        return result

    # -- window functions
    def compute_windows(self, windows, units):
        # Rows keep the physical order left by the previous window's sort, so a
        # window without ORDER BY sees rows in that order (stable sorts).
        phys = list(range(len(units)))
        for w in windows:
            w.values = [None] * len(units)
            parts = {}
            for ui in phys:
                rep, g = units[ui]
                self.cur_unit = ui
                pk = tuple(hash_key(self.eval(e, rep, g)) for e in w.partition)
                parts.setdefault(pk, []).append(ui)
            new_phys = []
            for members in parts.values():
                okeys = {}
                for ui in members:
                    rep, g = units[ui]
                    self.cur_unit = ui
                    okeys[ui] = tuple(window_order_key(self.eval(o.expr, rep, g), o.desc)
                                      for o in w.order)
                members.sort(key=lambda ui: okeys[ui])
                self.compute_partition(w, members, [okeys[ui] for ui in members], units)
                new_phys.extend(members)
            phys = new_phys

    def compute_partition(self, w, members, keys, units):
        m = len(members)
        # peer group boundaries
        peer_start = [0] * m
        peer_end = [0] * m
        i = 0
        while i < m:
            j = i
            while j + 1 < m and keys[j + 1] == keys[i]:
                j += 1
            for k in range(i, j + 1):
                peer_start[k], peer_end[k] = i, j
            i = j + 1
        if w.func in RANKING:
            dense = 0
            for pos in range(m):
                if pos == peer_start[pos]:
                    dense += 1
                if w.func == "ROW_NUMBER":
                    v = pos + 1
                elif w.func == "RANK":
                    v = peer_start[pos] + 1
                else:
                    v = dense
                w.values[members[pos]] = v
            return

        # argument values (None for COUNT(*) -> count every row)
        if w.arg is None:
            vals = [1] * m
        else:
            vals = []
            for ui in members:
                rep, g = units[ui]
                self.cur_unit = ui
                vals.append(self.eval(w.arg, rep, g))

        frame = w.frame
        if frame is None:
            frame = Frame("RANGE", ("UNBOUNDED_PRECEDING", 0), ("CURRENT_ROW", 0)) \
                if w.order else \
                Frame("ROWS", ("UNBOUNDED_PRECEDING", 0), ("UNBOUNDED_FOLLOWING", 0))

        def bound(b, pos, is_start):
            kind, n = b
            if kind == "UNBOUNDED_PRECEDING":
                return 0
            if kind == "UNBOUNDED_FOLLOWING":
                return m - 1
            if kind == "CURRENT_ROW":
                if frame.mode == "RANGE":
                    return peer_start[pos] if is_start else peer_end[pos]
                return pos
            if kind == "PRECEDING":
                return pos - n
            return pos + n

        func = w.func
        nums = None
        if func in ("SUM", "AVG"):
            nums = [None if v is None else numeric_or_fail(func, v) for v in vals]
        cache = {}
        for pos in range(m):
            lo = max(0, bound(frame.start, pos, True))
            hi = min(m - 1, bound(frame.end, pos, False))
            key = (lo, hi)
            if key in cache:
                w.values[members[pos]] = cache[key]
                continue
            if lo > hi:
                res = 0 if func == "COUNT" else None
            elif lo == 0 and pos > 0 and (0, prev_hi) in cache and hi >= prev_hi:
                # incremental extension of a prefix frame
                res = self.extend(func, prev_state, vals, nums, prev_hi + 1, hi)
            else:
                res = self.extend(func, None, vals, nums, lo, hi)
            if lo == 0 and lo <= hi:
                prev_hi, prev_state = hi, self._last_state
            elif pos == 0:
                prev_hi, prev_state = -2, None
            cache[key] = res
            w.values[members[pos]] = res

    def extend(self, func, state, vals, nums, lo, hi):
        """Fold vals[lo..hi] into state (count, acc); return the aggregate result."""
        count, acc = state if state is not None else (0, None)
        for i in range(lo, hi + 1):
            v = vals[i]
            if v is None:
                continue
            count += 1
            if func in ("SUM", "AVG"):
                acc = nums[i] if acc is None else acc + nums[i]
            elif func == "MIN":
                if acc is None or sort_key(v) < sort_key(acc):
                    acc = v
            elif func == "MAX":
                if acc is None or sort_key(v) > sort_key(acc):
                    acc = v
        self._last_state = (count, acc)
        if func == "COUNT":
            return count
        if func == "AVG":
            return None if count == 0 else average(acc, count)
        return acc

    # -- main
    def execute(self, q):
        headers, rows, _ = self.execute_query(q, None, None)
        return headers, rows

    def execute_query(self, q, parent, env, in_subquery=False):
        """Run a query body; returns (headers, rows, correlated)."""
        if q.ctes:
            env = Env({c.name.lower(): CteState(c) for c in q.ctes}, env)
        if isinstance(q, SetOp):
            return self.execute_setop(q, parent, env, in_subquery)
        return self.execute_select(q, parent, env, in_subquery)

    def execute_setop(self, q, parent, env, in_subquery):
        lh, lrows, lc = self.execute_query(q.left, parent, env, in_subquery)
        rh, rrows, rc = self.execute_query(q.right, parent, env, in_subquery)
        if len(lh) != len(rh):
            raise QueryError("UNION operands have different column counts (%d vs %d)"
                             % (len(lh), len(rh)))
        rows = lrows + rrows
        if not q.all:
            rows = dedupe(rows, set())
        if q.order_by:
            lower = [h.lower() for h in lh]
            keys = []
            for oi in q.order_by:
                e = oi.expr
                if isinstance(e, Literal) and isinstance(e.value, int) \
                        and 1 <= e.value <= len(lh):
                    keys.append((e.value - 1, oi.desc))
                elif isinstance(e, Column) and e.parts[-1].lower() in lower:
                    keys.append((lower.index(e.parts[-1].lower()), oi.desc))
                else:
                    raise QueryError("ORDER BY of a UNION must reference an output column")
            rows.sort(key=lambda r: [Desc(sort_key(r[i])) if d else sort_key(r[i])
                                     for i, d in keys])
        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        return lh, rows[start:end], lc or rc

    def execute_select(self, q, parent, env, in_subquery):
        scope = Scope(parent, env, in_subquery)
        base = self.source_table(q.table, scope)
        scope.add_table(base, q.table.alias)
        rows = list(base.rows)
        for join in q.joins:
            width = scope.width()
            t = self.source_table(join.table, scope)
            scope.add_table(t, join.table.alias)
            self.bind(join.condition, scope, False, "JOIN condition")
            rows = self.do_join(rows, width, t, join)

        # SELECT list
        items = []  # (header, expr)
        for it in q.select:
            if isinstance(it.expr, Star):
                for idx in scope.star_indices(it.expr.qualifier):
                    col = Column([scope.cols[idx][1]])
                    col.index = idx
                    items.append((scope.cols[idx][1], col))
                continue
            self.bind(it.expr, scope, True, "SELECT")
            if it.alias is not None:
                header = it.alias
            elif isinstance(it.expr, Column):
                header = scope.cols[it.expr.index][1] if not it.expr.depth \
                    else it.expr.parts[-1]
            else:
                header = it.expr.text()
            items.append((header, it.expr))
        headers_lower = [h.lower() for h, _ in items]

        # WHERE
        if q.where is not None:
            self.bind(q.where, scope, False, "WHERE")
            rows = [r for r in rows if self.eval(q.where, r) is True]

        # GROUP BY (column refs; a select alias of a plain column is tolerated)
        group_indices = []
        for col in q.group_by:
            if not scope.try_resolve(col.parts) and len(col.parts) == 1 \
                    and col.parts[0].lower() in headers_lower:
                target = items[headers_lower.index(col.parts[0].lower())][1]
                if not isinstance(target, Column):
                    raise QueryError("Cannot GROUP BY non-column alias %s" % col.text())
                col.index = target.index
            else:
                col.index = scope.resolve(col.parts)
            group_indices.append(col.index)

        aggregating = bool(q.group_by) or q.having is not None \
            or any(contains_aggregate(e) for _, e in items)
        if q.having is not None:
            self.bind(q.having, scope, True, "HAVING")

        # ORDER BY: output position, select alias, or expression
        order_targets = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Literal) and isinstance(e.value, int):
                if not 1 <= e.value <= len(items):
                    raise QueryError("ORDER BY position %d out of range" % e.value)
                target = ("item", e.value - 1)
            elif isinstance(e, Column) and len(e.parts) == 1 \
                    and e.parts[0].lower() in headers_lower:
                target = ("item", headers_lower.index(e.parts[0].lower()))
            else:
                self.bind(e, scope, aggregating, "ORDER BY")
                target = ("expr", e)
            order_targets.append((target, oi.desc))

        if aggregating:
            gset = set(group_indices)
            to_check = [(e, "SELECT") for _, e in items]
            if q.having is not None:
                to_check.append((q.having, "HAVING"))
            to_check += [(t[1], "ORDER BY") for t, _ in order_targets if t[0] == "expr"]
            for e, where in to_check:
                for col, inside in iter_columns(e):
                    if not inside and col.index not in gset:
                        raise QueryError(
                            "Column %s must appear in GROUP BY or be used in an aggregate (%s)"
                            % (col.text(), where))
            groups = {}
            for r in rows:
                groups.setdefault(tuple(hash_key(r[i]) for i in group_indices), []).append(r)
            if not group_indices and not groups:
                groups[()] = []
            units = []
            for g in groups.values():
                rep = g[0] if g else None
                if q.having is not None and self.eval(q.having, rep, g) is not True:
                    continue
                units.append((rep, g))
        else:
            units = [(r, None) for r in rows]

        # Window functions (computed over the filtered/grouped units)
        windows = []
        for _, e in items:
            collect_windows(e, windows)
        for t, _ in order_targets:
            if t[0] == "expr":
                collect_windows(t[1], windows)
        if windows:
            self.compute_windows(windows, units)

        # Project + compute sort keys
        projected = []
        for ui, (rep, g) in enumerate(units):
            self.cur_unit = ui
            out = tuple(self.eval(e, rep, g) for _, e in items)
            keys = []
            for target, desc in order_targets:
                v = out[target[1]] if target[0] == "item" else self.eval(target[1], rep, g)
                keys.append(Desc(sort_key(v)) if desc else sort_key(v))
            projected.append((out, keys))

        if q.distinct:
            seen = set()
            uniq = []
            for p in projected:
                k = tuple(hash_key(v) for v in p[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(p)
            projected = uniq

        if order_targets:
            projected.sort(key=lambda p: p[1])

        result = [p[0] for p in projected]
        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        return [h for h, _ in items], result[start:end], scope.correlated


# =============================================================== output

def to_markdown(headers, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in headers]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def line(vals):
        return "| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(vals)) + " |"

    out = [line(headers), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out.extend(line(r) for r in cells)
    return "\n".join(out)


def write_csv(path, headers, rows):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# =============================================================== CLI

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def run_query(data_dir, sql_arg, sharded=()):
    sql = read_sql(sql_arg)
    if not sql.strip():
        raise QueryError("Empty query")
    return Executor(data_dir, sharded).execute(Parser(sql).parse())


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Combine all files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        headers, rows = run_query(args.data, args.sql, args.sharded)
        if args.out:
            write_csv(args.out, headers, rows)
    except (QueryError, OSError) as e:
        print("Error: %s" % e, file=sys.stderr)
        return getattr(e, "exit_code", 1)
    print(to_markdown(headers, rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
