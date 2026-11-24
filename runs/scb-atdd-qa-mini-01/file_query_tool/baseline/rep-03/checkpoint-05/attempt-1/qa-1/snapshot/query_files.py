#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2 compressed).

Usage:
    python query_files.py --data <dir> --sql <query or path> [--out <file.csv>]
"""
import argparse
import glob
import bz2
import csv
import datetime
import functools
import gzip
import io
import json
import math
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


class CodedError(QueryError):
    exit_code = 1
    group = "ERROR"

    def __init__(self, kind, msg):
        QueryError.__init__(self, msg)
        self.kind = kind


class WindowError(CodedError):
    """Errors in window function usage (exit code 3)."""
    exit_code = 3
    group = "WINDOW_ERROR"


class CTEError(CodedError):
    """INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND, CYCLIC_REFERENCE."""
    exit_code = 4
    group = "CTE_ERROR"


class SubqueryError(CodedError):
    """SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE, CORRELATED_SUBQUERY_ERROR."""
    exit_code = 5
    group = "SUBQUERY_ERROR"


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 2000000


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "TRUE", "FALSE", "IN", "CROSS", "NULLS", "FIRST", "LAST", "ALL",
    "WITH", "UNION", "INTERSECT", "EXCEPT", "EXISTS",
}

AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
WINDOW_AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # KW, IDENT, QIDENT, STRING, NUMBER, OP, EOF
        self.value = value
        self.start = start
        self.end = end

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
            tokens.append(Token("QIDENT", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()
                           and not (tokens and tokens[-1].kind in ("IDENT", "QIDENT"))):
            if tokens and tokens[-1].kind == "OP" and tokens[-1].value == "." and len(tokens) > 1 \
                    and tokens[-2].kind in ("IDENT", "QIDENT", "KW", "NUMBER"):
                m2 = re.compile(r"\d+").match(sql, i)  # path segment, e.g. items.0.name
            else:
                m2 = re.compile(r"\d+\.\d*(?:[eE][+-]?\d+)?|\d+(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?").match(sql, i)
            text = m2.group(0)
            j = i + len(text)
            if j < n and (sql[j].isalpha() or sql[j] == "_"):
                # identifier starting with digits, e.g. 2020_sales
                m3 = re.compile(r"[A-Za-z0-9_]+").match(sql, i)
                text = m3.group(0)
                tokens.append(Token("IDENT", text, i, i + len(text)))
                i += len(text)
                continue
            tokens.append(Token("NUMBER", text, i, j))
            i = j
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z0-9_$]+").match(sql, i)
            text = m.group(0)
            j = i + len(text)
            if text.upper() in KEYWORDS:
                tokens.append(Token("KW", text.upper(), i, j))
            else:
                tokens.append(Token("IDENT", text, i, j))
            i = j
            continue
        two = sql[i:i + 2]
        if two in ("!=", "<>", "<=", ">=", "=="):
            tokens.append(Token("OP", {"<>": "!=", "==": "="}.get(two, two), i, i + 2))
            i += 2
            continue
        if c in "=<>(),.*;+-/%":
            tokens.append(Token("OP", c, i, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Node:
    pass


class Col(Node):
    def __init__(self, parts):
        self.parts = parts  # list of identifier parts; last one is column
        self.index = None
        self.path = None  # nested-field path inside a JSON/struct value

    @property
    def name(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None


class Lit(Node):
    def __init__(self, value):
        self.value = value


class Agg(Node):
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter


class OuterCol(Node):
    """Reference to a column of an enclosing query (correlated subquery)."""

    def __init__(self, level, index, path, parts):
        self.level = level
        self.index = index
        self.path = path
        self.parts = parts


class SubqueryNode(Node):
    validated = False

    def _init_sub(self, stmt):
        self.stmt = stmt
        self.flag = {"c": False}
        self.scopes = None
        self.forbid = None


class ScalarSub(SubqueryNode):
    def __init__(self, stmt):
        self._init_sub(stmt)


class Exists(SubqueryNode):
    def __init__(self, stmt):
        self._init_sub(stmt)


class InSub(SubqueryNode):
    def __init__(self, expr, stmt, negate):
        self._init_sub(stmt)
        self.expr = expr
        self.negate = negate


class QuantCmp(SubqueryNode):
    def __init__(self, op, quant, left, stmt):
        self._init_sub(stmt)
        self.op = op
        self.quant = quant  # 'ANY' or 'ALL'
        self.left = left


class Window(Node):
    def __init__(self, func, arg, distinct, partition, order, frame, filter=None):
        self.filter = filter
        self.func = func
        self.arg = arg  # None for '*' and ranking functions
        self.distinct = distinct
        self.partition = partition  # list of exprs
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, start_bound, end_bound)


class Cmp(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Arith(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Neg(Node):
    def __init__(self, expr):
        self.expr = expr


class And(Node):
    def __init__(self, left, right):
        self.left = left
        self.right = right


class Or(Node):
    def __init__(self, left, right):
        self.left = left
        self.right = right


class Not(Node):
    def __init__(self, expr):
        self.expr = expr


class Like(Node):
    def __init__(self, expr, pattern, negate):
        self.expr = expr
        self.pattern = pattern
        self.negate = negate
        self._regex = None


class IsNull(Node):
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class InList(Node):
    def __init__(self, expr, items, negate):
        self.expr = expr
        self.items = items
        self.negate = negate


class Star(Node):
    def __init__(self, qualifier):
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


class DerivedRef(TableRef):
    def __init__(self, stmt, alias):
        TableRef.__init__(self, alias or "subquery", alias)
        self.stmt = stmt


class CTEDef:
    def __init__(self, name, columns, stmt):
        self.name = name
        self.columns = columns
        self.stmt = stmt


class With:
    def __init__(self, recursive, ctes, body):
        self.recursive = recursive
        self.ctes = ctes
        self.body = body


class Compound:
    def __init__(self, parts, ops):
        self.parts = parts
        self.ops = ops  # list of (op, is_all)
        self.order_by = []
        self.limit = None
        self.offset = None


class Join:
    def __init__(self, kind, table, cond):
        self.kind = kind
        self.table = table
        self.cond = cond


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr = expr
        self.desc = desc
        self.nulls_first = nulls_first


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


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    def peek(self, k=0):
        return self.tokens[min(self.pos + k, len(self.tokens) - 1)]

    def next(self):
        t = self.tokens[self.pos]
        if t.kind != "EOF":
            self.pos += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "KW" and t.value in kws

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "OP" and t.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.next()
        return None

    def accept_op(self, op):
        if self.at_op(op):
            return self.next()
        return None

    def expect_kw(self, kw):
        t = self.accept_kw(kw)
        if t is None:
            raise QueryError("Expected %s but found %s" % (kw, self.describe(self.peek())))
        return t

    def expect_op(self, op):
        t = self.accept_op(op)
        if t is None:
            raise QueryError("Expected '%s' but found %s" % (op, self.describe(self.peek())))
        return t

    @staticmethod
    def describe(t):
        if t.kind == "EOF":
            return "end of query"
        return repr(t.value)

    def ident(self, what="identifier"):
        t = self.peek()
        if t.kind in ("IDENT", "QIDENT"):
            self.next()
            return t.value
        raise QueryError("Expected %s but found %s" % (what, self.describe(t)))

    # -- query --------------------------------------------------------------
    def parse(self):
        stmt = self.parse_statement()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            raise QueryError("Unexpected token %s" % self.describe(self.peek()))
        return stmt

    def at_query_start(self, k=0):
        t = self.peek(k)
        return t.kind == "KW" and t.value in ("SELECT", "WITH")

    def parse_statement(self):
        if self.at_kw("WITH"):
            return self.parse_with()
        return self.parse_compound()

    def parse_with(self):
        self.expect_kw("WITH")
        recursive = False
        if self.at_ident("RECURSIVE"):
            self.next()
            recursive = True
        ctes = []
        seen = set()

        def bad(msg):
            raise CTEError("INVALID_CTE_SYNTAX", msg)

        while True:
            t = self.peek()
            if t.kind not in ("IDENT", "QIDENT"):
                bad("Expected CTE name but found %s" % self.describe(t))
            name = self.next().value
            if name.lower() in seen:
                bad("CTE name '%s' specified more than once" % name)
            seen.add(name.lower())
            cols = None
            if self.accept_op("("):
                cols = []
                while True:
                    t = self.peek()
                    if t.kind not in ("IDENT", "QIDENT"):
                        bad("Expected column name in CTE column list but found %s"
                            % self.describe(t))
                    cols.append(self.next().value)
                    if self.accept_op(")"):
                        break
                    if not self.accept_op(","):
                        bad("Expected ',' or ')' in CTE column list but found %s"
                            % self.describe(self.peek()))
                if len(set(c.lower() for c in cols)) != len(cols):
                    bad("Duplicate column name in CTE column list for '%s'" % name)
            if not self.accept_kw("AS"):
                bad("Expected AS after CTE name '%s' but found %s"
                    % (name, self.describe(self.peek())))
            if not self.accept_op("("):
                bad("Expected '(' after AS in CTE '%s' but found %s"
                    % (name, self.describe(self.peek())))
            if not self.at_query_start():
                bad("Expected SELECT in definition of CTE '%s' but found %s"
                    % (name, self.describe(self.peek())))
            body = self.parse_statement()
            if not self.accept_op(")"):
                bad("Expected ')' to close CTE '%s' but found %s"
                    % (name, self.describe(self.peek())))
            ctes.append(CTEDef(name, cols, body))
            if not self.accept_op(","):
                break
        if not self.at_kw("SELECT"):
            bad("Expected SELECT after WITH clause but found %s" % self.describe(self.peek()))
        body = self.parse_compound()
        return With(recursive, ctes, body)

    def parse_compound(self):
        parts = [self.parse_core()]
        ops = []
        while self.at_kw("UNION", "INTERSECT", "EXCEPT"):
            prev = parts[-1]
            if prev.order_by or prev.limit is not None or prev.offset is not None:
                raise QueryError("ORDER BY/LIMIT must come after the last query of a %s"
                                 % self.peek().value)
            op = self.next().value
            is_all = bool(self.accept_kw("ALL"))
            if not is_all:
                self.accept_kw("DISTINCT")
            ops.append((op, is_all))
            parts.append(self.parse_core())
        if len(parts) == 1:
            return parts[0]
        c = Compound(parts, ops)
        last = parts[-1]
        c.order_by, c.limit, c.offset = last.order_by, last.limit, last.offset
        last.order_by, last.limit, last.offset = [], None, None
        return c

    def parse_subquery_body(self):
        """Parse a statement after '(' and consume the closing ')'."""
        stmt = self.parse_statement()
        self.expect_op(")")
        return stmt

    def parse_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select = self.parse_select_list()
        if not self.accept_kw("FROM"):
            q.table = None
            if self.at_kw("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS"):
                raise QueryError("Expected FROM but found %s" % self.describe(self.peek()))
            self.parse_tail(q)
            return q
        q.table = self.parse_table_ref()
        self.parse_tail(q)
        return q

    def parse_tail(self, q):
        while True:
            kind = None
            if self.at_kw("JOIN"):
                kind = "INNER"
            elif self.at_kw("INNER"):
                self.next()
                kind = "INNER"
            elif self.at_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            elif self.at_kw("CROSS"):
                self.next()
                self.expect_kw("JOIN")
                q.joins.append(Join("CROSS", self.parse_table_ref(), None))
                continue
            if kind is None:
                break
            self.expect_kw("JOIN")
            tref = self.parse_table_ref()
            self.expect_kw("ON")
            cond = self.parse_expr()
            q.joins.append(Join(kind, tref, cond))
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_expr())
            while self.accept_op(","):
                q.group_by.append(self.parse_expr())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.parse_nonneg_int("LIMIT")
                if self.accept_op(","):
                    # LIMIT offset, count
                    q.offset, q.limit = q.limit, self.parse_nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.parse_nonneg_int("OFFSET")
        return q

    def parse_nonneg_int(self, what):
        t = self.next()
        if t.kind != "NUMBER" or not re.fullmatch(r"\d+", t.value):
            raise QueryError("%s requires a non-negative integer" % what)
        return int(t.value)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.accept_op(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        start = self.peek().start
        if self.at_op("*"):
            self.next()
            return SelectItem(Star(None), None, "*")
        # qualified star: a.* or a.b.*
        k = 0
        parts = []
        while self.peek(k).kind in (("IDENT", "QIDENT") if k == 0 else ("IDENT", "QIDENT", "KW", "NUMBER")) \
                and self.peek(k + 1).kind == "OP" and self.peek(k + 1).value == ".":
            pt = self.peek(k)
            parts.append(self.sql[pt.start:pt.end] if pt.kind == "KW" else pt.value)
            k += 2
            if self.peek(k).kind == "OP" and self.peek(k).value == "*":
                self.pos += k + 1
                return SelectItem(Star(".".join(parts)), None, self.sql[start:self.tokens[self.pos - 1].end])
        expr = self.parse_expr()
        end = self.tokens[self.pos - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind in ("IDENT", "QIDENT", "STRING"):
                alias = t.value
            else:
                raise QueryError("Expected alias after AS")
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.next().value
        return SelectItem(expr, alias, text)

    def parse_table_ref(self):
        if self.at_op("("):
            if not self.at_query_start(1):
                raise QueryError("Expected subquery after '(' in FROM clause")
            self.next()
            stmt = self.parse_subquery_body()
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident("subquery alias")
            elif self.peek().kind in ("IDENT", "QIDENT"):
                alias = self.next().value
            return DerivedRef(stmt, alias)
        parts = [self.ident("table name")]
        while self.at_op(".") and self.peek(1).kind in ("IDENT", "QIDENT", "NUMBER"):
            self.next()
            parts.append(self.next().value)
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident("table alias")
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.next().value
        return TableRef(name, alias)

    def parse_order_item(self):
        expr = self.parse_expr()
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
        return OrderItem(expr, desc, nulls_first)

    # -- expressions ----------------------------------------------------------
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = Or(left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = And(left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self):
        left = self.parse_additive()
        while True:
            if self.peek().kind == "OP" and self.peek().value in ("=", "!=", "<", "<=", ">", ">="):
                op = self.next().value
                quant = None
                if self.at_kw("ALL"):
                    quant = "ALL"
                elif self.at_ident("ANY") or self.at_ident("SOME"):
                    quant = "ANY"
                if quant is not None and self.peek(1).kind == "OP" and self.peek(1).value == "(" \
                        and self.at_query_start(2):
                    self.next()
                    self.next()
                    left = QuantCmp(op, quant, left, self.parse_subquery_body())
                    continue
                left = Cmp(op, left, self.parse_additive())
                continue
            negate = False
            if self.at_kw("NOT") and self.peek(1).kind == "KW" and self.peek(1).value in ("LIKE", "IN"):
                self.next()
                negate = True
            if self.accept_kw("LIKE"):
                left = Like(left, self.parse_additive(), negate)
                continue
            if self.accept_kw("IN"):
                self.expect_op("(")
                if self.at_query_start():
                    left = InSub(left, self.parse_subquery_body(), negate)
                    continue
                items = [self.parse_additive()]
                while self.accept_op(","):
                    items.append(self.parse_additive())
                self.expect_op(")")
                left = InList(left, items, negate)
                continue
            if self.accept_kw("IS"):
                neg = bool(self.accept_kw("NOT"))
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            return left

    def parse_additive(self):
        left = self.parse_mult()
        while self.at_op("+", "-"):
            op = self.next().value
            left = Arith(op, left, self.parse_mult())
        return left

    def parse_mult(self):
        left = self.parse_unary()
        while self.at_op("*", "/", "%"):
            op = self.next().value
            left = Arith(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.accept_op("-"):
            inner = self.parse_unary()
            if isinstance(inner, Lit) and isinstance(inner.value, (int, Decimal)):
                return Lit(-inner.value)
            return Neg(inner)
        if self.accept_op("+"):
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.kind == "OP" and t.value == "(" and self.at_query_start(1):
            self.next()
            return ScalarSub(self.parse_subquery_body())
        if t.kind == "KW" and t.value == "EXISTS":
            self.next()
            if not (self.at_op("(") and self.at_query_start(1)):
                raise QueryError("Expected subquery after EXISTS")
            self.next()
            return Exists(self.parse_subquery_body())
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "STRING":
            self.next()
            return Lit(t.value)
        if t.kind == "NUMBER":
            self.next()
            if re.fullmatch(r"\d+", t.value):
                return Lit(int(t.value))
            return Lit(Decimal(t.value))
        if t.kind == "KW" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.next()
            return Lit(t.value == "TRUE")
        if t.kind == "IDENT" and self.peek(1).kind == "OP" and self.peek(1).value == "(":
            return self.parse_function()
        if t.kind in ("IDENT", "QIDENT"):
            parts = [self.next().value]
            while self.at_op(".") and self.peek(1).kind in ("IDENT", "QIDENT", "KW", "NUMBER"):
                self.next()
                pt = self.next()
                parts.append(self.sql[pt.start:pt.end] if pt.kind == "KW" else pt.value)
            if self.at_over():
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "OVER can only follow a window function call")
            return Col(parts)
        raise QueryError("Unexpected %s in expression" % self.describe(t))

    # -- functions / window functions -----------------------------------------
    def at_ident(self, word, k=0):
        t = self.peek(k)
        return t.kind == "IDENT" and t.value.upper() == word

    def at_over(self):
        return self.at_ident("OVER") and self.peek(1).kind == "OP" and self.peek(1).value == "("

    def parse_function(self):
        t = self.next()
        func = t.value.upper()
        known = func in AGG_FUNCS or func in WINDOW_AGG_FUNCS or func in RANK_FUNCS
        if not known:
            # find matching parenthesis to see whether OVER follows
            depth = 0
            k = 0
            while True:
                tk = self.peek(k)
                if tk.kind == "EOF":
                    break
                if tk.kind == "OP" and tk.value == "(":
                    depth += 1
                elif tk.kind == "OP" and tk.value == ")":
                    depth -= 1
                    if depth == 0:
                        if self.at_ident("OVER", k + 1):
                            raise WindowError("INVALID_WINDOW_SPEC",
                                              "Unsupported window function: %s" % t.value)
                        break
                k += 1
            raise QueryError("Unsupported function: %s" % t.value)
        self.expect_op("(")
        arg = None
        distinct = False
        if func in RANK_FUNCS:
            if not self.accept_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", "%s() does not take arguments" % func)
        elif self.accept_op("*"):
            if func != "COUNT":
                raise QueryError("%s(*) is not allowed" % func)
            self.expect_op(")")
        else:
            distinct = bool(self.accept_kw("DISTINCT"))
            arg = self.parse_expr()
            self.expect_op(")")
        filt = None
        if self.at_ident("FILTER") and self.peek(1).kind == "OP" and self.peek(1).value == "(":
            if func in RANK_FUNCS:
                raise WindowError("INVALID_WINDOW_SPEC", "FILTER is not allowed for %s()" % func)
            self.next()
            self.next()
            self.expect_kw("WHERE")
            filt = self.parse_expr()
            self.expect_op(")")
        if self.at_ident("OVER"):
            if not self.at_over():
                nt = self.peek(1)
                if func in RANK_FUNCS or nt.kind in ("IDENT", "QIDENT"):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "Expected '(' after OVER but found %s" % self.describe(nt))
            else:
                self.next()
                partition, order, frame = self.parse_window_spec()
                return Window(func, arg, distinct, partition, order, frame, filt)
        if func in RANK_FUNCS:
            raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
        if func not in AGG_FUNCS:
            raise QueryError("Unsupported function: %s" % t.value)
        return Agg(func, arg, distinct, filt)

    def parse_window_spec(self):
        self.expect_op("(")
        partition = []
        order = []
        frame = None
        try:
            if self.at_ident("PARTITION"):
                self.next()
                self.expect_kw("BY")
                partition.append(self.parse_expr())
                while self.accept_op(","):
                    partition.append(self.parse_expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.parse_order_item())
                while self.accept_op(","):
                    order.append(self.parse_order_item())
            if self.at_ident("ROWS") or self.at_ident("RANGE") or self.at_ident("GROUPS"):
                frame = self.parse_frame()
            if not self.accept_op(")"):
                raise QueryError("Expected ')' to close window specification but found %s"
                                 % self.describe(self.peek()))
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        return partition, order, frame

    def parse_frame(self):
        mode = self.next().value.upper()
        if mode == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.at_ident("BETWEEN"):
            self.next()
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause but found %s"
                                  % self.describe(self.peek()))
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CURRENT", 0)
        if self.at_ident("EXCLUDE"):
            raise WindowError("FRAME_ERROR", "EXCLUDE clauses are not supported")
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]] or \
                (start[0] == end[0] == "PRECEDING" and start[1] < end[1]) or \
                (start[0] == end[0] == "FOLLOWING" and start[1] > end[1]):
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        return (mode, start, end)

    def parse_frame_bound(self):
        if self.at_ident("UNBOUNDED"):
            self.next()
            if self.at_ident("PRECEDING"):
                self.next()
                return ("UNBOUNDED_PRECEDING", 0)
            if self.at_ident("FOLLOWING"):
                self.next()
                return ("UNBOUNDED_FOLLOWING", 0)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_ident("CURRENT"):
            self.next()
            if not self.at_ident("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.next()
            return ("CURRENT", 0)
        t = self.peek()
        neg = False
        if t.kind == "OP" and t.value == "-":
            neg = True
            self.next()
            t = self.peek()
        if t.kind == "NUMBER":
            self.next()
            if neg:
                raise WindowError("FRAME_ERROR", "Frame offset must be non-negative")
            if re.fullmatch(r"\d+", t.value):
                n = int(t.value)
            else:
                try:
                    n = Decimal(t.value)
                except InvalidOperation:
                    raise WindowError("FRAME_ERROR", "Invalid frame offset: %s" % t.value)
            if self.at_ident("PRECEDING"):
                self.next()
                return ("PRECEDING", n)
            if self.at_ident("FOLLOWING"):
                self.next()
                return ("FOLLOWING", n)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound: %s" % self.describe(t))


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

INT_RE = re.compile(r"[+-]?\d+")
NUM_RE = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?")


FORMATS = ("csv", "tsv", "parquet", "json", "jsonl")
COMPRESSIONS = ("gz", "bz2")
TEXT_FORMATS = ("csv", "tsv")


def split_data_filename(fname):
    """Return (stem, format, compression) or None if not a supported file."""
    base = fname
    comp = None
    low = base.lower()
    for c in COMPRESSIONS:
        if low.endswith("." + c):
            comp = c
            base = base[:-(len(c) + 1)]
            low = base.lower()
            break
    for f in FORMATS:
        if low.endswith("." + f) and len(base) > len(f) + 1:
            return base[:-(len(f) + 1)], f, comp
    return None


def table_name_for(rel_path):
    parts = rel_path.replace(os.sep, "/").split("/")
    info = split_data_filename(parts[-1])
    stem = info[0] if info else parts[-1]
    parts = parts[:-1] + [stem]
    return ".".join(p.replace(".", "_") for p in parts)


class DataFile:
    def __init__(self, path, fmt, comp):
        self.path = path
        self.fmt = fmt
        self.comp = comp


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_filename(f)
            if info is None:
                continue
            full = os.path.join(root, f)
            rel = os.path.relpath(full, data_dir)
            tables.setdefault(table_name_for(rel), []).append(DataFile(full, info[1], info[2]))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def open_binary(df):
    if df.comp == "gz":
        return gzip.open(df.path, "rb")
    if df.comp == "bz2":
        return bz2.open(df.path, "rb")
    return open(df.path, "rb")


def read_bytes(df):
    try:
        with open_binary(df) as fh:
            return fh.read()
    except (OSError, EOFError, ValueError) as e:
        raise QueryError("Could not read file %s: %s" % (df.path, e))


def decode_text(df, data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError("Could not decode file: %s" % df.path)


def read_delimited(df):
    """Return (header, raw string rows) for a CSV/TSV file."""
    text = decode_text(df, read_bytes(df))
    delim = "\t" if df.fmt == "tsv" else ","
    kind = df.fmt.upper()
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
        header = None
        for row in reader:
            if row and any(c.strip() for c in row):
                header = row
                break
        if header is None:
            raise QueryError("Invalid %s file (missing header): %s" % (kind, df.path))
        header = [h.strip() for h in header]
        if any(h == "" for h in header):
            raise QueryError("Invalid %s file (empty column name in header): %s" % (kind, df.path))
        if len(set(header)) != len(header):
            raise QueryError("Invalid %s file (duplicate column name): %s" % (kind, df.path))
        width = len(header)
        raw = []
        for row in reader:
            if not row:
                continue
            if len(row) < width:
                row = row + [""] * (width - len(row))
            elif len(row) > width:
                if any(c.strip() for c in row[width:]):
                    raise QueryError("Row has more fields than header in %s" % df.path)
                row = row[:width]
            raw.append(row)
    except csv.Error as e:
        raise QueryError("Malformed %s file %s: %s" % (kind, df.path, e))
    return header, raw


def infer_text_columns(width, raw):
    converters = []
    for ci in range(width):
        kind = "int"
        seen = False
        for row in raw:
            v = row[ci].strip()
            if v == "" or v.upper() == "NULL":
                continue
            seen = True
            if kind == "int" and not INT_RE.fullmatch(v):
                kind = "num"
            if kind == "num" and not NUM_RE.fullmatch(v):
                kind = "str"
                break
        if not seen:
            kind = "str"
        converters.append(kind)
    rows = []
    for row in raw:
        out = []
        for ci in range(width):
            v = row[ci]
            sv = v.strip()
            if sv == "" or sv.upper() == "NULL":
                out.append(None)
            elif converters[ci] == "int":
                out.append(int(sv))
            elif converters[ci] == "num":
                out.append(Decimal(sv))
            else:
                out.append(v)
        rows.append(out)
    return rows


class JsonStr(str):
    """String rendering of a nested JSON/struct value that keeps the parsed object."""

    def __new__(cls, obj):
        s = str.__new__(cls, json.dumps(obj, default=str, ensure_ascii=False))
        s.obj = obj
        return s


def extract_path(v, path):
    if v is None:
        return None
    if isinstance(v, JsonStr):
        obj = v.obj
    elif isinstance(v, str):
        try:
            obj = json.loads(v)
        except ValueError:
            return None
    else:
        return None
    for key in path:
        if isinstance(obj, dict):
            if key in obj:
                obj = obj[key]
            else:
                low = [k for k in obj if isinstance(k, str) and k.lower() == key.lower()]
                if len(low) != 1:
                    return None
                obj = obj[low[0]]
        elif isinstance(obj, (list, tuple)):
            if not re.fullmatch(r"\d+", key) or int(key) >= len(obj):
                return None
            obj = obj[int(key)]
        else:
            return None
        if obj is None:
            return None
    return normalize_value(obj)


def normalize_value(v):
    """Convert a natively-typed value (JSON/Parquet) into the engine's representation."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        if not v.is_finite():
            return None
        return v
    if isinstance(v, str):
        return None if v == "" else v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat(sep=" ") if isinstance(v, datetime.datetime) else v.isoformat()
    if isinstance(v, (list, tuple, dict)):
        return JsonStr(v)
    return str(v)


def records_to_table(records, path):
    columns = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError("Invalid JSON file (expected objects as records): %s" % path)
        for k in r:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[normalize_value(r.get(c)) for c in columns] for r in records]
    return columns, rows


def parse_json_structure(obj, path):
    if isinstance(obj, list):
        if obj and all(isinstance(x, list) for x in obj):
            header = obj[0]
            if not all(isinstance(h, str) for h in header):
                raise QueryError("Invalid JSON file (unsupported layout): %s" % path)
            rows = []
            for r in obj[1:]:
                if len(r) > len(header):
                    raise QueryError("Invalid JSON file (row width mismatch): %s" % path)
                rows.append([normalize_value(v) for v in r] + [None] * (len(header) - len(r)))
            return list(header), rows
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if not obj:
            return [], []
        if "columns" in obj and "data" in obj and isinstance(obj["columns"], list) \
                and isinstance(obj["data"], list):
            cols = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                if not isinstance(r, list) or len(r) != len(cols):
                    raise QueryError("Invalid JSON file (row width mismatch): %s" % path)
                rows.append([normalize_value(v) for v in r])
            return cols, rows
        vals = list(obj.values())
        if all(isinstance(v, list) for v in vals):
            if len(obj) == 1 and vals[0] and all(isinstance(x, dict) for x in vals[0]):
                return records_to_table(vals[0], path)
            n = len(vals[0])
            if any(len(v) != n for v in vals):
                raise QueryError("Invalid JSON file (columns have different lengths): %s" % path)
            cols = list(obj.keys())
            rows = [[normalize_value(obj[c][i]) for c in cols] for i in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            cols = list(obj.keys())
            rows = [[normalize_value(obj[c].get(i)) for c in cols] for i in index]
            return cols, rows
        return records_to_table([obj], path)
    raise QueryError("Invalid JSON file (unsupported layout): %s" % path)


def read_json(df):
    text = decode_text(df, read_bytes(df))
    if df.fmt == "json":
        try:
            obj = json.loads(text)
            return parse_json_structure(obj, df.path)
        except json.JSONDecodeError:
            pass  # maybe it's actually line-delimited
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise QueryError("Invalid JSON in %s (line %d): %s" % (df.path, lineno, e))
    if len(records) == 1 and not isinstance(records[0], dict):
        return parse_json_structure(records[0], df.path)
    return records_to_table(records, df.path)


def read_parquet(df):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if df.comp is None:
            tbl = pq.read_table(df.path)
        else:
            tbl = pq.read_table(io.BytesIO(read_bytes(df)))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Could not read Parquet file %s: %s" % (df.path, e))
    cols = list(tbl.column_names)
    data = [tbl.column(c).to_pylist() for c in cols]
    rows = [[normalize_value(col[i]) for col in data] for i in range(tbl.num_rows)]
    return cols, rows


def is_empty_file(df):
    try:
        return not read_bytes(df).strip()
    except QueryError:
        return False


def load_table(name, files, skip_empty=False):
    if skip_empty:
        files = [df for df in files if not is_empty_file(df)]
        if not files:
            return Table(name, [], [])
    parts = []  # (DataFile, columns, rows, is_text)
    for df in files:
        if df.fmt in TEXT_FORMATS:
            cols, raw = read_delimited(df)
            parts.append((df, cols, raw, True))
        elif df.fmt == "parquet":
            cols, rows = read_parquet(df)
            parts.append((df, cols, rows, False))
        else:
            cols, rows = read_json(df)
            parts.append((df, cols, rows, False))
    for df, cols, _, _ in parts:
        if len(set(cols)) != len(cols):
            raise QueryError("Duplicate column names in %s" % df.path)
        if not cols:
            raise QueryError("File has no columns: %s" % df.path)
    columns = list(parts[0][1])
    first = parts[0][0]
    for df, cols, _, _ in parts[1:]:
        if set(cols) != set(columns):
            raise QueryError(
                "Files for table '%s' have different columns: %s has [%s] but %s has [%s]"
                % (name, first.path, ", ".join(columns), df.path, ", ".join(cols)))
    # Infer types for all text-based files of this table together.
    text_raw = []
    for df, cols, raw, is_text in parts:
        if is_text:
            perm = [cols.index(c) for c in columns]
            text_raw.extend([[r[i] for i in perm] for r in raw])
    text_rows = iter(infer_text_columns(len(columns), text_raw))
    rows = []
    for df, cols, data, is_text in parts:
        if is_text:
            for _ in data:
                rows.append(next(text_rows))
        else:
            perm = [cols.index(c) for c in columns]
            rows.extend([[r[i] for i in perm] for r in data])
    return Table(name, columns, rows)


# --------------------------------------------------------------------------
# Evaluation helpers
# --------------------------------------------------------------------------

def trim_decimal(v):
    """Drop insignificant trailing zeros of a computed decimal (29.50 -> 29.5),
    keeping at least one fractional digit (30.00 -> 30.0), like float output."""
    if not isinstance(v, Decimal) or not v.is_finite():
        return v
    exp = v.as_tuple().exponent
    if exp >= -1:
        return v
    n = v.normalize()
    if n.as_tuple().exponent >= 0:
        return v.quantize(Decimal("0.1"))
    return n


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.fullmatch(s):
            return int(s)
        if NUM_RE.fullmatch(s):
            return Decimal(s)
    return None


def compare_values(a, b):
    """Return -1/0/1, or None when either is NULL."""
    if a is None or b is None:
        return None
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
        a, b = str(a), str(b)
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = str(a), str(b)
    return (a > b) - (a < b)


def like_to_regex(pattern):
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


def contains_agg(expr):
    if isinstance(expr, Agg):
        return True
    for child in children(expr):
        if contains_agg(child):
            return True
    return False


def children(expr):
    if isinstance(expr, (Cmp, Arith, And, Or)):
        return [expr.left, expr.right]
    if isinstance(expr, (Not, Neg)):
        return [expr.expr]
    if isinstance(expr, Like):
        return [expr.expr, expr.pattern]
    if isinstance(expr, IsNull):
        return [expr.expr]
    if isinstance(expr, InList):
        return [expr.expr] + list(expr.items)
    if isinstance(expr, Agg):
        out = [expr.arg] if expr.arg is not None else []
        return out + ([expr.filter] if expr.filter is not None else [])
    if isinstance(expr, Window):
        out = [expr.arg] if expr.arg is not None else []
        if expr.filter is not None:
            out.append(expr.filter)
        return out + list(expr.partition) + [o.expr for o in expr.order]
    if isinstance(expr, InSub):
        return [expr.expr]
    if isinstance(expr, QuantCmp):
        return [expr.left]
    return []


def contains_window(expr):
    if isinstance(expr, Window):
        return True
    for child in children(expr):
        if contains_window(child):
            return True
    return False


def collect_windows(expr, out):
    if isinstance(expr, Window):
        if not any(w is expr for w in out):
            out.append(expr)
        return
    for child in children(expr):
        collect_windows(child, out)


def iter_cols_outside_agg(expr):
    if isinstance(expr, Col):
        yield expr
        return
    if isinstance(expr, Agg):
        return
    for c in children(expr):
        for x in iter_cols_outside_agg(c):
            yield x


class Scope:
    """Columns available in the combined (joined) row."""

    def __init__(self, env=None, parents=None, flag=None, forbid=None):
        self.entries = []  # (alias, table_name, column_name)
        self.tables = []  # (alias, table_name)
        self.env = env
        self.parents = list(parents or [])  # enclosing query scopes, nearest first
        self.flag = flag if flag is not None else {"c": False}
        self.forbid = forbid  # parents at level >= forbid may not be referenced

    def add_table(self, alias, table_name, columns):
        self.tables.append((alias, table_name))
        for c in columns:
            self.entries.append((alias, table_name, c))

    def qualifier_matches(self, qual, alias, table_name):
        if alias is not None:
            if qual == alias:
                return True
            if qual.lower() == alias.lower():
                return True
        if qual == table_name or qual.lower() == table_name.lower():
            return True
        return False

    def has_qualifier(self, qual):
        return any(self.qualifier_matches(qual, a, t) for a, t, _ in self.entries)

    def resolve(self, col):
        idx = self._resolve(col.qualifier, col.name, ".".join(col.parts))
        if idx is not None or len(col.parts) < 2:
            return idx
        parts = col.parts
        # Try column names containing dots, then nested-field access.
        for qn in range(len(parts) - 1, -1, -1):
            qual = ".".join(parts[:qn]) if qn else None
            if qual is not None and not self.has_qualifier(qual):
                continue
            rest = parts[qn:]
            for cn in range(len(rest), 0, -1):
                if qn == len(parts) - 1 and cn == 1:
                    continue  # plain qualified lookup already tried
                idx = self._resolve(qual, ".".join(rest[:cn]), ".".join(parts))
                if idx is not None:
                    col.path = rest[cn:] or None
                    return idx
        return None

    def _resolve(self, qual, name, full):
        cands = []
        for i, (alias, tname, cname) in enumerate(self.entries):
            if qual is not None and not self.qualifier_matches(qual, alias, tname):
                continue
            if cname == name:
                cands.append(i)
        if not cands:
            for i, (alias, tname, cname) in enumerate(self.entries):
                if qual is not None and not self.qualifier_matches(qual, alias, tname):
                    continue
                if cname.lower() == name.lower():
                    cands.append(i)
        if not cands:
            return None
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference: %s" % full)
        return cands[0]


def cmp_result(op, c):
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


class Evaluator:
    def __init__(self, env=None, outer_rows=None):
        self.env = env
        self.outer_rows = outer_rows or []
        self.sub_cache = {}
        self.win_vals = {}
        self.cur = 0

    def eval(self, expr, row, group=None):
        t = type(expr)
        if t is Col:
            if row is None:
                return None
            if expr.path:
                return extract_path(row[expr.index], expr.path)
            return row[expr.index]
        if t is Lit:
            return expr.value
        if t is Cmp:
            a = self.eval(expr.left, row, group)
            b = self.eval(expr.right, row, group)
            c = compare_values(a, b)
            if c is None:
                return None
            op = expr.op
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
        if t is And:
            a = self.eval(expr.left, row, group)
            if a is not None and not truthy(a):
                return False
            b = self.eval(expr.right, row, group)
            if b is not None and not truthy(b):
                return False
            if a is None or b is None:
                return None
            return True
        if t is Or:
            a = self.eval(expr.left, row, group)
            if a is not None and truthy(a):
                return True
            b = self.eval(expr.right, row, group)
            if b is not None and truthy(b):
                return True
            if a is None or b is None:
                return None
            return False
        if t is Not:
            v = self.eval(expr.expr, row, group)
            if v is None:
                return None
            return not truthy(v)
        if t is Like:
            v = self.eval(expr.expr, row, group)
            p = self.eval(expr.pattern, row, group)
            if v is None or p is None:
                return None
            if isinstance(expr.pattern, Lit):
                if expr._regex is None:
                    expr._regex = like_to_regex(str(p))
                rx = expr._regex
            else:
                rx = like_to_regex(str(p))
            res = rx.fullmatch(format_value(v)) is not None
            return (not res) if expr.negate else res
        if t is IsNull:
            v = self.eval(expr.expr, row, group)
            res = v is None
            return (not res) if expr.negate else res
        if t is InList:
            v = self.eval(expr.expr, row, group)
            if v is None:
                return None
            saw_null = False
            for it in expr.items:
                w = self.eval(it, row, group)
                c = compare_values(v, w)
                if c is None:
                    saw_null = True
                elif c == 0:
                    return not expr.negate
            if saw_null:
                return None
            return expr.negate
        if t is Arith:
            a = self.eval(expr.left, row, group)
            b = self.eval(expr.right, row, group)
            if a is None or b is None:
                return None
            na, nb = to_num(a), to_num(b)
            if na is None or nb is None:
                raise QueryError("Arithmetic on non-numeric value")
            if expr.op == "+":
                return trim_decimal(na + nb)
            if expr.op == "-":
                return trim_decimal(na - nb)
            if expr.op == "*":
                return trim_decimal(na * nb)
            if nb == 0:
                return None
            if expr.op == "/":
                if isinstance(na, int) and isinstance(nb, int):
                    q = abs(na) // abs(nb)
                    return q if (na >= 0) == (nb >= 0) else -q
                return Decimal(na) / Decimal(nb)
            return na % nb
        if t is Neg:
            v = self.eval(expr.expr, row, group)
            if v is None:
                return None
            nv = to_num(v)
            if nv is None:
                raise QueryError("Cannot negate non-numeric value")
            return -nv
        if t is OuterCol:
            outer = self.outer_rows[expr.level] if expr.level < len(self.outer_rows) else None
            if outer is None:
                return None
            if expr.path:
                return extract_path(outer[expr.index], expr.path)
            return outer[expr.index]
        if t is Window:
            return self.win_vals[id(expr)][self.cur]
        if t is Agg:
            if group is None:
                raise QueryError("Aggregate used outside of an aggregation context")
            return self.eval_agg(expr, group)
        if t is ScalarSub:
            rows = self.run_subquery(expr, row)
            if not rows:
                return None
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned more than one row (%d rows)"
                                    % len(rows))
            return rows[0][0]
        if t is Exists:
            return bool(self.run_subquery(expr, row))
        if t is InSub:
            v = self.eval(expr.expr, row, group)
            rows = self.run_subquery(expr, row)
            if not rows:
                return expr.negate
            if v is None:
                return None
            saw_null = False
            for r in rows:
                c = compare_values(v, r[0])
                if c is None:
                    saw_null = True
                elif c == 0:
                    return not expr.negate
            if saw_null:
                return None
            return expr.negate
        if t is QuantCmp:
            v = self.eval(expr.left, row, group)
            rows = self.run_subquery(expr, row)
            if not rows:
                return expr.quant == "ALL"
            if v is None:
                return None
            saw_null = False
            for r in rows:
                c = compare_values(v, r[0])
                if c is None:
                    saw_null = True
                    continue
                res = cmp_result(expr.op, c)
                if expr.quant == "ANY" and res:
                    return True
                if expr.quant == "ALL" and not res:
                    return False
            if saw_null:
                return None
            return expr.quant == "ALL"
        raise QueryError("Cannot evaluate expression")

    def run_subquery(self, node, row):
        outer = [row] + list(self.outer_rows)
        key = id(node)
        if node.flag["c"]:
            parts = [key]
            for level, idx, path in sorted(node.flag.get("deps", ()), key=repr):
                r = outer[level] if level < len(outer) else None
                v = None
                if r is not None:
                    v = extract_path(r[idx], list(path)) if path else r[idx]
                parts.append(hash_key(v))
            key = tuple(parts)
        if key in self.sub_cache:
            return self.sub_cache[key]
        _, rows = execute_stmt(node.stmt, self.env, node.scopes, outer, node.flag,
                               False, node.forbid)
        self.sub_cache[key] = rows
        return rows

    def eval_agg(self, expr, rows):
        if expr.filter is not None:
            rows = [r for r in rows if truthy(self.eval(expr.filter, r, None))]
        if expr.arg is None:
            return len(rows)
        vals = []
        for r in rows:
            v = self.eval(expr.arg, r, None)
            if v is not None:
                vals.append(v)
        if expr.distinct:
            uniq = []
            keys = set()
            for v in vals:
                k = hash_key(v)
                if k in keys:
                    continue
                keys.add(k)
                uniq.append(v)
            vals = uniq
        f = expr.func
        if f == "COUNT":
            return len(vals)
        if not vals:
            return None
        if f in ("SUM", "AVG"):
            total = 0
            all_int = True
            for v in vals:
                n = to_num(v)
                if n is None:
                    raise QueryError("%s requires numeric values, got %r" % (f, v))
                if not isinstance(n, int):
                    all_int = False
                total = total + n
            if f == "AVG":
                return avg_value(total, len(vals), all_int)
            return trim_decimal(total)
        best = vals[0]
        for v in vals[1:]:
            c = compare_values(v, best)
            if (f == "MIN" and c < 0) or (f == "MAX" and c > 0):
                best = v
        return best


def hash_key(v):
    if is_num(v):
        return ("n", v)
    if v is None:
        return ("z",)
    return ("s", v)


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def bind(expr, scope, allow_agg, context, aliases=None, allow_window=False):
    """Resolve Col nodes to indices in place. Returns (possibly replaced) expr."""
    aw = allow_window
    if isinstance(expr, Window):
        if not allow_window:
            if context in ("aggregate argument", "window function"):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside %s" % (
                                      "an aggregate function" if context == "aggregate argument"
                                      else "another window function"))
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window functions are not allowed in %s" % context)
        for sub in children(expr):
            if contains_window(sub):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside another window function")
        if expr.func in RANK_FUNCS:
            pass
        elif expr.arg is not None:
            expr.arg = bind(expr.arg, scope, allow_agg, "window function")
        if expr.filter is not None:
            expr.filter = bind(expr.filter, scope, allow_agg, "window function")
        expr.partition = [bind(p, scope, allow_agg, "window function") for p in expr.partition]
        for o in expr.order:
            o.expr = bind(o.expr, scope, allow_agg, "window function")
        if expr.frame is not None:
            mode, start, end = expr.frame
            if mode == "ROWS":
                for b in (start, end):
                    if not isinstance(b[1], int):
                        raise WindowError("FRAME_ERROR", "ROWS frame offsets must be integers")
            elif start[0] in ("PRECEDING", "FOLLOWING") or end[0] in ("PRECEDING", "FOLLOWING"):
                if len(expr.order) != 1:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with an offset requires exactly one ORDER BY expression")
        return expr
    if isinstance(expr, Col):
        idx = scope.resolve(expr)
        if idx is None:
            if aliases is not None and expr.qualifier is None:
                for alias, aexpr in aliases:
                    if alias is not None and alias.lower() == expr.name.lower():
                        if contains_window(aexpr) and not allow_window:
                            raise WindowError("INVALID_WINDOW_SPEC",
                                              "Window functions are not allowed in %s" % context)
                        if contains_agg(aexpr) and not allow_agg:
                            raise QueryError("Aggregate not allowed in %s" % context)
                        return aexpr
            for level, ps in enumerate(scope.parents):
                pidx = ps.resolve(expr)
                if pidx is None:
                    continue
                if scope.forbid is not None and level >= scope.forbid:
                    raise SubqueryError(
                        "CORRELATED_SUBQUERY_ERROR",
                        "Column '%s' of an outer query cannot be referenced from a derived "
                        "table or CTE" % ".".join(expr.parts))
                path = tuple(expr.path) if expr.path else None
                scope.flag["c"] = True
                scope.flag.setdefault("deps", set()).add((level, pidx, path))
                for i in range(level):
                    scope.parents[i].flag["c"] = True
                    scope.parents[i].flag.setdefault("deps", set()).add(
                        (level - i - 1, pidx, path))
                return OuterCol(level, pidx, expr.path, expr.parts)
            if scope.parents:
                if expr.qualifier is not None and not scope.has_qualifier(expr.qualifier) \
                        and not any(p.has_qualifier(expr.qualifier) for p in scope.parents):
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                        "Unknown table or alias in subquery: %s" % expr.qualifier)
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Unknown column in subquery: %s" % ".".join(expr.parts))
            if expr.qualifier is not None and not scope.has_qualifier(expr.qualifier):
                raise QueryError("Unknown table or alias: %s" % expr.qualifier)
            raise QueryError("Unknown column: %s" % ".".join(expr.parts))
        expr.index = idx
        return expr
    if isinstance(expr, OuterCol):
        return expr
    if isinstance(expr, SubqueryNode):
        if isinstance(expr, InSub):
            expr.expr = bind(expr.expr, scope, allow_agg, context, aliases, aw)
        elif isinstance(expr, QuantCmp):
            expr.left = bind(expr.left, scope, allow_agg, context, aliases, aw)
        if not expr.validated:
            expr.scopes = [scope] + scope.parents
            expr.forbid = None if scope.forbid is None else scope.forbid + 1
            names, _ = execute_stmt(expr.stmt, scope.env, expr.scopes, None, expr.flag,
                                    True, expr.forbid)
            if not isinstance(expr, Exists) and len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery must return exactly one column (got %d)"
                                    % len(names))
            expr.validated = True
        return expr
    if isinstance(expr, Agg):
        if not allow_agg:
            raise QueryError("Aggregate functions are not allowed in %s" % context)
        if expr.arg is not None:
            if contains_window(expr.arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside an aggregate function")
            if contains_agg(expr.arg):
                raise QueryError("Nested aggregate functions are not allowed")
            expr.arg = bind(expr.arg, scope, False, "aggregate argument")
        if expr.filter is not None:
            if contains_window(expr.filter):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed in FILTER")
            if contains_agg(expr.filter):
                raise QueryError("Aggregate functions are not allowed in FILTER")
            expr.filter = bind(expr.filter, scope, False, "FILTER")
        return expr
    if isinstance(expr, (Cmp, Arith, And, Or)):
        expr.left = bind(expr.left, scope, allow_agg, context, aliases, aw)
        expr.right = bind(expr.right, scope, allow_agg, context, aliases, aw)
    elif isinstance(expr, (Not, Neg, IsNull)):
        expr.expr = bind(expr.expr, scope, allow_agg, context, aliases, aw)
    elif isinstance(expr, Like):
        expr.expr = bind(expr.expr, scope, allow_agg, context, aliases, aw)
        expr.pattern = bind(expr.pattern, scope, allow_agg, context, aliases, aw)
    elif isinstance(expr, InList):
        expr.expr = bind(expr.expr, scope, allow_agg, context, aliases, aw)
        expr.items = [bind(i, scope, allow_agg, context, aliases, aw) for i in expr.items]
    return expr


def sort_cmp(a, b):
    if a is None and b is None:
        return 0
    c = compare_values(a, b)
    if c is None:
        return 0
    return c


def find_table(name, tables):
    if name in tables:
        return name
    low = [t for t in tables if t.lower() == name.lower()]
    if len(low) == 1:
        return low[0]
    alt = name.replace("/", ".")
    if alt in tables:
        return alt
    raise QueryError("Unknown table: %s" % name)


def resolve_sharded(specs):
    """Parse '<table>=<glob>' specs into {table: [DataFile, ...]}."""
    result = {}
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        if name in result:
            raise QueryError("Duplicate --sharded table name: %s" % name)
        files = []
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_filename(os.path.basename(path))
            if info is None:
                continue
            files.append(DataFile(path, info[1], info[2]))
        result[name] = files
    return result


class CTEEntry:
    def __init__(self, cte, recursive):
        self.cte = cte
        self.recursive = recursive
        self.state = "pending"  # pending, running, working, done
        self.table = None
        self.working = None
        self.used = False


class Env:
    """Table namespace: data files plus (nested) CTE definitions."""

    def __init__(self, parent=None, tables=None, shard_tables=None):
        self.parent = parent
        self.ctes = {}
        self.cte_parents = []
        self.cte_forbid = 0
        if parent is None:
            self.tables = tables or {}
            self.shard_tables = shard_tables or {}
            self.loaded = {}
            self.mat_stack = []
            self.root = self
        else:
            self.root = parent.root

    def has_ctes(self):
        e = self
        while e is not None:
            if e.ctes:
                return True
            e = e.parent
        return False

    def lookup(self, name):
        low = name.lower()
        selfref = False
        e = self
        while e is not None:
            ent = e.ctes.get(low)
            if ent is not None:
                if ent.state == "done":
                    return ent.table
                if ent.state == "working":
                    stack = self.root.mat_stack
                    if stack and stack[-1] is not ent:
                        raise CTEError("CYCLIC_REFERENCE",
                                       "Cyclic reference between CTEs involving '%s'"
                                       % ent.cte.name)
                    ent.used = True
                    return ent.working
                if ent.state == "pending":
                    e.materialize(ent)
                    return ent.table
                # running
                stack = self.root.mat_stack
                if ent.recursive:
                    if stack and stack[-1] is ent:
                        raise CTEError("INVALID_CTE_SYNTAX",
                                       "Recursive reference to '%s' must appear in the recursive "
                                       "member of a UNION [ALL]" % ent.cte.name)
                    raise CTEError("CYCLIC_REFERENCE",
                                   "Cyclic reference between CTEs involving '%s'" % ent.cte.name)
                if stack and stack[-1] is ent:
                    selfref = True
                    e = e.parent
                    continue
                raise CTEError("CYCLIC_REFERENCE",
                               "Cyclic reference between CTEs involving '%s'" % ent.cte.name)
            e = e.parent
        root = self.root
        try:
            key = find_table(name, root.tables)
        except QueryError:
            if selfref:
                raise CTEError("CYCLIC_REFERENCE",
                               "CTE '%s' references itself (use WITH RECURSIVE)" % name)
            if self.has_ctes():
                raise CTEError("CTE_NOT_FOUND", "Unknown table or CTE: %s" % name)
            raise
        if key not in root.loaded:
            root.loaded[key] = load_table(key, root.tables[key],
                                          skip_empty=key in root.shard_tables)
        return root.loaded[key]

    def get_table(self, tref, scope, bind_only):
        if isinstance(tref, DerivedRef):
            names, rows = execute_stmt(tref.stmt, self, [scope] + scope.parents, None, None,
                                       bind_only, 0)
            return Table(tref.name, names, rows)
        return self.lookup(tref.name)

    def run_cte_stmt(self, stmt):
        return execute_stmt(stmt, self, self.cte_parents, None, None, False, self.cte_forbid)

    def materialize(self, ent):
        cte = ent.cte
        stack = self.root.mat_stack
        ent.state = "running"
        stack.append(ent)
        try:
            body = cte.stmt
            if ent.recursive and isinstance(body, Compound) and \
                    all(op == "UNION" for op, _ in body.ops):
                names, rows = self.run_cte_stmt(body.parts[0])
                names = self.cte_columns(cte, names)
                distinct = any(not is_all for _, is_all in body.ops)
                rows = self.recursive_iterate(ent, names, rows, body.parts[1:], distinct)
                if body.order_by or body.limit is not None or body.offset:
                    rows = order_compound(body, names, rows)
            else:
                names, rows = self.run_cte_stmt(body)
                names = self.cte_columns(cte, names)
            ent.table = Table(cte.name, names, rows)
            ent.state = "done"
        except Exception:
            ent.state = "pending"
            raise
        finally:
            stack.pop()

    @staticmethod
    def cte_columns(cte, names):
        if cte.columns is None:
            return list(names)
        if len(cte.columns) != len(names):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "CTE '%s' has %d columns but its column list specifies %d"
                           % (cte.name, len(names), len(cte.columns)))
        return list(cte.columns)

    def recursive_iterate(self, ent, names, rows, rec_parts, distinct):
        name = ent.cte.name
        seen = set()
        if distinct:
            rows = dedupe_rows(rows, seen)
        result = list(rows)
        working = list(rows)
        iteration = 0
        while working:
            iteration += 1
            if iteration > MAX_RECURSION_DEPTH:
                raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE '%s' exceeded the maximum recursion depth of %d"
                               % (name, MAX_RECURSION_DEPTH))
            ent.working = Table(name, names, working)
            ent.state = "working"
            ent.used = False
            new_rows = []
            try:
                for part in rec_parts:
                    n2, r2 = self.run_cte_stmt(part)
                    if len(n2) != len(names):
                        raise CTEError("INVALID_CTE_SYNTAX",
                                       "Recursive member of CTE '%s' returns %d columns but the "
                                       "anchor member returns %d" % (name, len(n2), len(names)))
                    new_rows.extend(r2)
            finally:
                ent.state = "running"
            if distinct:
                new_rows = dedupe_rows(new_rows, seen)
            result.extend(new_rows)
            if not ent.used:
                break
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE '%s' produced too many rows" % name)
            working = new_rows
        return result


def dedupe_rows(rows, seen):
    out = []
    for r in rows:
        k = tuple(hash_key(v) for v in r)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def order_compound(c, names, rows):
    """Apply ORDER BY / OFFSET / LIMIT of a compound query to its combined rows."""
    if c.order_by:
        scope = Scope()
        scope.add_table(None, "", names)
        ev = Evaluator()
        specs = []
        for oi in c.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if e.value < 1 or e.value > len(names):
                    raise QueryError("ORDER BY position %d out of range" % e.value)
                c2 = Col([names[e.value - 1]])
                c2.index = e.value - 1
                specs.append((c2, oi))
                continue
            if contains_agg(e) or contains_window(e):
                raise QueryError("ORDER BY of a set operation must use output columns")
            specs.append((bind(e, scope, False, "ORDER BY"), oi))
        keyed = [([ev.eval(e, r) for e, _ in specs], r) for r in rows]

        def rcmp(a, b):
            for i, (_, oi) in enumerate(specs):
                x = null_cmp(a[0][i], b[0][i], oi.desc, oi.nulls_first)
                if x:
                    return x
            return 0
        keyed.sort(key=functools.cmp_to_key(rcmp))
        rows = [r for _, r in keyed]
    if c.offset:
        rows = rows[c.offset:]
    if c.limit is not None:
        rows = rows[:c.limit]
    return rows


def execute_stmt(stmt, env, parents, outer_rows, flag, bind_only, forbid):
    if isinstance(stmt, With):
        child = Env(env)
        child.cte_parents = list(parents or [])
        child.cte_forbid = 0
        for cte in stmt.ctes:
            child.ctes[cte.name.lower()] = CTEEntry(cte, stmt.recursive)
        for cte in stmt.ctes:
            ent = child.ctes[cte.name.lower()]
            if ent.state == "pending":
                child.materialize(ent)
        return execute_stmt(stmt.body, child, parents, outer_rows, flag, bind_only, forbid)
    if isinstance(stmt, Compound):
        names, rows = execute_stmt(stmt.parts[0], env, parents, outer_rows, flag, bind_only,
                                   forbid)
        rows = list(rows)
        for (op, is_all), part in zip(stmt.ops, stmt.parts[1:]):
            n2, r2 = execute_stmt(part, env, parents, outer_rows, flag, bind_only, forbid)
            if len(n2) != len(names):
                raise QueryError("Each %s query must have the same number of columns" % op)
            if op == "UNION":
                rows = rows + list(r2)
                if not is_all:
                    rows = dedupe_rows(rows, set())
            elif op == "INTERSECT":
                if is_all:
                    counts = {}
                    for r in r2:
                        k = tuple(hash_key(v) for v in r)
                        counts[k] = counts.get(k, 0) + 1
                    out = []
                    for r in rows:
                        k = tuple(hash_key(v) for v in r)
                        if counts.get(k, 0) > 0:
                            counts[k] -= 1
                            out.append(r)
                    rows = out
                else:
                    keys = set(tuple(hash_key(v) for v in r) for r in r2)
                    rows = [r for r in dedupe_rows(rows, set())
                            if tuple(hash_key(v) for v in r) in keys]
            else:  # EXCEPT
                if is_all:
                    counts = {}
                    for r in r2:
                        k = tuple(hash_key(v) for v in r)
                        counts[k] = counts.get(k, 0) + 1
                    out = []
                    for r in rows:
                        k = tuple(hash_key(v) for v in r)
                        if counts.get(k, 0) > 0:
                            counts[k] -= 1
                        else:
                            out.append(r)
                    rows = out
                else:
                    keys = set(tuple(hash_key(v) for v in r) for r in r2)
                    rows = [r for r in dedupe_rows(rows, set())
                            if tuple(hash_key(v) for v in r) not in keys]
        if bind_only:
            return names, []
        return names, order_compound(stmt, names, rows)
    return execute_core(stmt, env, parents, outer_rows, flag, bind_only, forbid)


def execute(q, data_dir, sharded=None):
    tables = discover_tables(data_dir) if data_dir else {}
    shard_tables = resolve_sharded(sharded)
    for name in shard_tables:
        for existing in [t for t in tables if t.lower() == name.lower()]:
            del tables[existing]
        tables[name] = shard_tables[name]
    env = Env(tables=tables, shard_tables=shard_tables)
    return execute_stmt(q, env, [], None, None, False, None)


def execute_core(q, env, parents, outer_rows, flag, bind_only, forbid):
    scope = Scope(env, parents, flag, forbid)
    used_names = set()

    def register(tref, table):
        label = (tref.alias or table.name).lower()
        if label in used_names:
            raise QueryError("Duplicate table name or alias: %s" % (tref.alias or table.name))
        used_names.add(label)
        scope.add_table(tref.alias, table.name, table.columns)

    if q.table is None:
        rows = [[]]
        width = 0
    else:
        base = env.get_table(q.table, scope, bind_only)
        register(q.table, base)
        rows = [list(r) for r in base.rows]
        width = len(base.columns)
    if bind_only:
        rows = []

    ev = Evaluator(env, outer_rows)

    for j in q.joins:
        rt = env.get_table(j.table, scope, bind_only)
        left_width = width
        register(j.table, rt)
        right_width = len(rt.columns)
        width = left_width + right_width
        cond = None
        if j.cond is not None:
            cond = bind(j.cond, scope, False, "JOIN condition")
        if bind_only:
            continue
        # hash join for simple equality
        lkey = rkey = None
        if isinstance(cond, Cmp) and cond.op == "=" and isinstance(cond.left, Col) \
                and isinstance(cond.right, Col):
            li, ri = cond.left.index, cond.right.index
            if li < left_width <= ri:
                lkey, rkey = li, ri - left_width
            elif ri < left_width <= li:
                lkey, rkey = ri, li - left_width
        new_rows = []
        right_matched = [False] * len(rt.rows)
        null_right = [None] * right_width
        null_left = [None] * left_width
        if lkey is not None:
            index = {}
            for ridx, rr in enumerate(rt.rows):
                v = rr[rkey]
                if v is None:
                    continue
                index.setdefault(hash_key(v), []).append(ridx)
            # string/number mismatch fallback via compare_values handled by key
            for lr in rows:
                v = lr[lkey]
                matched = False
                if v is not None:
                    cands = index.get(hash_key(v))
                    if cands is None and not is_num(v):
                        nv = to_num(v)
                        if nv is not None:
                            cands = index.get(hash_key(nv))
                    if cands is None and is_num(v):
                        cands = index.get(("s", format_value(v)))
                    for ridx in cands or ():
                        new_rows.append(lr + rt.rows[ridx])
                        right_matched[ridx] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    new_rows.append(lr + null_right)
        else:
            for lr in rows:
                matched = False
                for ridx, rr in enumerate(rt.rows):
                    combined = lr + rr
                    if cond is None or truthy(ev.eval(cond, combined)):
                        new_rows.append(combined)
                        right_matched[ridx] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    new_rows.append(lr + null_right)
        if j.kind in ("RIGHT", "FULL"):
            for ridx, rr in enumerate(rt.rows):
                if not right_matched[ridx]:
                    new_rows.append(null_left + list(rr))
        rows = new_rows

    # WHERE
    if q.where is not None:
        where = bind(q.where, scope, False, "WHERE")
        rows = [r for r in rows if truthy(ev.eval(where, r))]

    # SELECT list expansion
    select_items = []  # (expr, name)
    for it in q.select:
        if isinstance(it.expr, Star):
            qual = it.expr.qualifier
            found = False
            for i, (alias, tname, cname) in enumerate(scope.entries):
                if qual is None or scope.qualifier_matches(qual, alias, tname):
                    c = Col([cname])
                    c.index = i
                    select_items.append((c, cname))
                    found = True
            if not found and qual is not None and not any(
                    scope.qualifier_matches(qual, al, tn) for al, tn in scope.tables):
                raise QueryError("Unknown table or alias: %s" % qual)
            continue
        expr = bind(it.expr, scope, True, "SELECT", allow_window=True)
        if it.alias is not None:
            name = it.alias
        elif isinstance(it.expr, Col):
            name = it.expr.name
        else:
            name = it.text
        select_items.append((expr, name))

    alias_map = [(name, expr) for expr, name in select_items]

    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(select_items):
                raise QueryError("GROUP BY position %d out of range" % pos)
            e = select_items[pos - 1][0]
            if contains_window(e):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are not allowed in GROUP BY")
            if contains_agg(e):
                raise QueryError("Cannot GROUP BY an aggregate")
            group_exprs.append(e)
            continue
        group_exprs.append(bind(g, scope, False, "GROUP BY", alias_map))

    having = None
    if q.having is not None:
        having = bind(q.having, scope, True, "HAVING", alias_map)

    # ORDER BY binding
    order_specs = []  # (kind, payload, desc, nulls_first) kind: 'out' index or 'expr'
    out_names = [n for _, n in select_items]
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(select_items):
                raise QueryError("ORDER BY position %d out of range" % e.value)
            order_specs.append(("out", e.value - 1, oi))
            continue
        if isinstance(e, Col) and e.qualifier is None:
            # Output column names / aliases take precedence in ORDER BY.
            alias_matches = [i for i, it in enumerate(select_items) if it[1] == e.name]
            if not alias_matches:
                alias_matches = [i for i, it in enumerate(select_items)
                                 if it[1].lower() == e.name.lower()]
            if alias_matches:
                order_specs.append(("out", alias_matches[0], oi))
                continue
        be = bind(e, scope, True, "ORDER BY", alias_map, allow_window=True)
        order_specs.append(("expr", be, oi))

    is_agg = bool(group_exprs) or having is not None or \
        any(contains_agg(e) for e, _ in select_items) or \
        any(k == "expr" and contains_agg(p) for k, p, _ in order_specs)

    contexts = []  # (representative row, group rows or None)
    if is_agg:
        group_idx = set()
        for g in group_exprs:
            if isinstance(g, Col) and not g.path:
                group_idx.add(g.index)

        def check(expr, where_):
            for c in iter_cols_outside_agg(expr):
                if c.index not in group_idx:
                    if any(expr_equal(expr, g) or expr_equal(c, g) for g in group_exprs):
                        continue
                    raise QueryError(
                        "Column '%s' must appear in the GROUP BY clause or be used in an "
                        "aggregate function (%s)" % (".".join(c.parts), where_))

        for e, _ in select_items:
            if any(expr_equal(e, g) for g in group_exprs):
                continue
            check(e, "SELECT")
        if having is not None:
            check(having, "HAVING")
        for k, p, _ in order_specs:
            if k == "expr" and not any(expr_equal(p, g) for g in group_exprs):
                check(p, "ORDER BY")
        if bind_only:
            return out_names, []

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                key = tuple(hash_key(ev.eval(g, r)) for g in group_exprs)
                bucket = groups.get(key)
                if bucket is None:
                    bucket = []
                    groups[key] = bucket
                    order.append(key)
                bucket.append(r)
            group_list = [groups[k] for k in order]
            # Deterministic default order: sort groups by their key values.
            if not q.order_by:
                def gcmp(ga, gb):
                    for g in group_exprs:
                        c = null_cmp(ev.eval(g, ga[0]), ev.eval(g, gb[0]), False, None)
                        if c:
                            return c
                    return 0
                group_list.sort(key=functools.cmp_to_key(gcmp))
        else:
            group_list = [rows]

        for grp in group_list:
            rep = grp[0] if grp else None
            if having is not None and not truthy(ev.eval(having, rep, grp)):
                continue
            contexts.append((rep, grp))
    else:
        if bind_only:
            return out_names, []
        contexts = [(r, None) for r in rows]

    windows = []
    for e, _ in select_items:
        collect_windows(e, windows)
    for k, p, _ in order_specs:
        if k == "expr":
            collect_windows(p, windows)
    ev.win_vals = {}
    if windows:
        compute_windows(windows, contexts, ev)

    out_rows = []  # (values, sort_values)
    for i, (rep, grp) in enumerate(contexts):
        ev.cur = i
        vals = [ev.eval(e, rep, grp) for e, _ in select_items]
        skeys = []
        for k, p, _ in order_specs:
            skeys.append(vals[p] if k == "out" else ev.eval(p, rep, grp))
        out_rows.append((vals, skeys))

    if q.distinct:
        seen = set()
        uniq = []
        for vals, sk in out_rows:
            key = tuple(hash_key(v) for v in vals)
            if key in seen:
                continue
            seen.add(key)
            uniq.append((vals, sk))
        out_rows = uniq

    if order_specs:
        specs = [oi for _, _, oi in order_specs]

        def rcmp(a, b):
            for i, oi in enumerate(specs):
                c = null_cmp(a[1][i], b[1][i], oi.desc, oi.nulls_first)
                if c:
                    return c
            return 0
        out_rows.sort(key=functools.cmp_to_key(rcmp))

    result = [v for v, _ in out_rows]
    if q.offset:
        result = result[q.offset:]
    if q.limit is not None:
        result = result[:q.limit]
    return out_names, result


# --------------------------------------------------------------------------
# Window functions
# --------------------------------------------------------------------------

def window_aggregate(func, vals, distinct, star_count):
    """Aggregate non-NULL values `vals` (star_count is the frame size for COUNT(*))."""
    if func == "COUNT" and star_count is not None:
        return star_count
    if distinct:
        uniq = []
        keys = set()
        for v in vals:
            k = hash_key(v)
            if k not in keys:
                keys.add(k)
                uniq.append(v)
        vals = uniq
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        all_int = True
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError("%s requires numeric values, got %r" % (func, v))
            if not isinstance(n, int):
                all_int = False
            total = total + n
        if func == "SUM":
            return trim_decimal(total)
        return avg_value(total, len(vals), all_int)
    best = vals[0]
    for v in vals[1:]:
        c = compare_values(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


def avg_value(total, count, all_int):
    q = Decimal(total) / Decimal(count)
    q = Decimal(format(q, ".15g"))
    if q == q.to_integral_value():
        if all_int:
            return int(q)
        return Decimal(int(q)).quantize(Decimal("0.1"))
    return q.normalize() if q.as_tuple().exponent < 0 else q


class _RunningAgg:
    """Incrementally maintained aggregate for frames starting at the partition start."""

    def __init__(self, func, distinct):
        self.func = func
        self.distinct = distinct
        self.rows = 0
        self.count = 0
        self.total = 0
        self.all_int = True
        self.best = None
        self.keys = set()

    def add(self, v):
        self.rows += 1
        if v is None:
            return
        if self.distinct:
            k = hash_key(v)
            if k in self.keys:
                return
            self.keys.add(k)
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            n = to_num(v)
            if n is None:
                raise QueryError("%s requires numeric values, got %r" % (f, v))
            if not isinstance(n, int):
                self.all_int = False
            self.total = self.total + n
        elif f in ("MIN", "MAX"):
            if self.best is None:
                self.best = v
            else:
                c = compare_values(v, self.best)
                if (f == "MIN" and c < 0) or (f == "MAX" and c > 0):
                    self.best = v

    def value(self, star):
        f = self.func
        if f == "COUNT":
            return self.rows if star else self.count
        if self.count == 0:
            return None
        if f == "SUM":
            return trim_decimal(self.total)
        if f == "AVG":
            return avg_value(self.total, self.count, self.all_int)
        return self.best


def _range_offset(v, n, sign):
    nv = to_num(v)
    if nv is None:
        raise WindowError("FRAME_ERROR", "RANGE with an offset requires a numeric ORDER BY value")
    return nv + sign * n


def compute_windows(windows, contexts, ev):
    n = len(contexts)
    cur_order = list(range(n))
    for w in windows:
        pkeys = [[ev.eval(p, rep, grp) for p in w.partition] for rep, grp in contexts]
        okeys = [[ev.eval(o.expr, rep, grp) for o in w.order] for rep, grp in contexts]
        order_items = w.order

        def ocmp(i, j):
            for o, a, b in zip(order_items, okeys[i], okeys[j]):
                c = null_cmp(a, b, o.desc, o.nulls_first if o.nulls_first is not None else False)
                if c:
                    return c
            return 0

        def pcmp(i, j):
            for a, b in zip(pkeys[i], pkeys[j]):
                c = null_cmp(a, b, False, False)
                if c:
                    return c
            return 0

        def full_cmp(i, j):
            return pcmp(i, j) or ocmp(i, j)

        if w.partition or w.order:
            cur_order = sorted(cur_order, key=functools.cmp_to_key(full_cmp))
        args = None
        if w.func not in RANK_FUNCS and w.arg is not None:
            args = [ev.eval(w.arg, rep, grp) for rep, grp in contexts]
        has_filter = w.func not in RANK_FUNCS and w.filter is not None
        if has_filter:
            keep = [truthy(ev.eval(w.filter, rep, grp)) for rep, grp in contexts]
            if args is None:
                args = [1 if k else None for k in keep]
            else:
                args = [a if k else None for a, k in zip(args, keep)]
        result = [None] * n
        # split into partitions
        parts = []
        start = 0
        for k in range(1, n + 1):
            if k == n or pcmp(cur_order[k - 1], cur_order[k]) != 0:
                parts.append(cur_order[start:k])
                start = k
        for part in parts:
            m = len(part)
            # peer groups: peer_start[i], peer_end[i] (inclusive)
            peer_start = [0] * m
            peer_end = [0] * m
            if w.order:
                s0 = 0
                for i in range(1, m + 1):
                    if i == m or ocmp(part[i - 1], part[i]) != 0:
                        for x in range(s0, i):
                            peer_start[x] = s0
                            peer_end[x] = i - 1
                        s0 = i
            else:
                for x in range(m):
                    peer_start[x] = 0
                    peer_end[x] = m - 1
            if w.func in RANK_FUNCS:
                dense = 0
                for i in range(m):
                    if peer_start[i] == i:
                        dense += 1
                    if w.func == "ROW_NUMBER":
                        result[part[i]] = i + 1
                    elif w.func == "RANK":
                        result[part[i]] = peer_start[i] + 1
                    else:
                        result[part[i]] = dense
                continue
            # frame bounds
            if w.frame is None:
                if w.order:
                    frame = ("RANGE", ("UNBOUNDED_PRECEDING", 0), ("CURRENT", 0))
                else:
                    frame = ("ROWS", ("UNBOUNDED_PRECEDING", 0), ("UNBOUNDED_FOLLOWING", 0))
            else:
                frame = w.frame
            mode, sb, eb = frame
            star = w.arg is None and not has_filter

            def bound(i, b, is_start):
                kind, off = b
                if kind == "UNBOUNDED_PRECEDING":
                    return 0
                if kind == "UNBOUNDED_FOLLOWING":
                    return m - 1
                if mode == "ROWS":
                    if kind == "CURRENT":
                        return i
                    return i - off if kind == "PRECEDING" else i + off
                if kind == "CURRENT":
                    return peer_start[i] if is_start else peer_end[i]
                # RANGE with numeric offset on a single ORDER BY key
                o = order_items[0]
                v = okeys[part[i]][0]
                if v is None:
                    return peer_start[i] if is_start else peer_end[i]
                sign = -1 if kind == "PRECEDING" else 1
                if o.desc:
                    sign = -sign
                lim = _range_offset(v, off, sign)
                if is_start:
                    j = 0
                    while j < m:
                        x = okeys[part[j]][0]
                        if x is not None:
                            c = compare_values(x, lim)
                            if (c >= 0) if not o.desc else (c <= 0):
                                break
                        j += 1
                    return j
                j = m - 1
                while j >= 0:
                    x = okeys[part[j]][0]
                    if x is not None:
                        c = compare_values(x, lim)
                        if (c <= 0) if not o.desc else (c >= 0):
                            break
                    j -= 1
                return j

            if sb[0] == "UNBOUNDED_PRECEDING":
                # running aggregate: frame end is monotonic non-decreasing
                ra = _RunningAgg(w.func, w.distinct)
                added = 0
                for i in range(m):
                    hi = min(bound(i, eb, False), m - 1)
                    while added <= hi:
                        ra.add(args[part[added]] if args is not None else None)
                        added += 1
                    if hi < 0:
                        result[part[i]] = 0 if w.func == "COUNT" else None
                    else:
                        result[part[i]] = ra.value(star)
                continue
            for i in range(m):
                lo = max(bound(i, sb, True), 0)
                hi = min(bound(i, eb, False), m - 1)
                if lo > hi:
                    result[part[i]] = 0 if w.func == "COUNT" else None
                    continue
                idxs = part[lo:hi + 1]
                if star:
                    result[part[i]] = window_aggregate(w.func, [], False, len(idxs))
                else:
                    vals = [args[x] for x in idxs if args[x] is not None]
                    result[part[i]] = window_aggregate(w.func, vals, w.distinct, None)
        ev.win_vals[id(w)] = result


def null_cmp(a, b, desc, nulls_first):
    """Comparison for sorting. NULLs sort last ascending, first descending by default."""
    if nulls_first is None:
        nulls_first = desc
    if a is None or b is None:
        if a is None and b is None:
            return 0
        if a is None:
            return -1 if nulls_first else 1
        return 1 if nulls_first else -1
    c = sort_cmp(a, b)
    return -c if desc else c


def expr_equal(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, Col):
        return a.index == b.index and (a.path or None) == (b.path or None)
    if isinstance(a, Lit):
        return a.value == b.value and type(a.value) is type(b.value)
    if isinstance(a, OuterCol):
        return a.level == b.level and a.index == b.index and (a.path or None) == (b.path or None)
    if isinstance(a, Agg):
        if a.func != b.func or a.distinct != b.distinct:
            return False
        if (a.filter is None) != (b.filter is None):
            return False
        if a.filter is not None and not expr_equal(a.filter, b.filter):
            return False
        if a.arg is None or b.arg is None:
            return a.arg is None and b.arg is None
        return expr_equal(a.arg, b.arg)
    if isinstance(a, (Cmp, Arith)):
        return a.op == b.op and expr_equal(a.left, b.left) and expr_equal(a.right, b.right)
    if isinstance(a, (And, Or)):
        return expr_equal(a.left, b.left) and expr_equal(a.right, b.right)
    if isinstance(a, (Not, Neg)):
        return expr_equal(a.expr, b.expr)
    if isinstance(a, IsNull):
        return a.negate == b.negate and expr_equal(a.expr, b.expr)
    if isinstance(a, Like):
        return a.negate == b.negate and expr_equal(a.expr, b.expr) and \
            expr_equal(a.pattern, b.pattern)
    if isinstance(a, InList):
        return a.negate == b.negate and expr_equal(a.expr, b.expr) and \
            len(a.items) == len(b.items) and all(expr_equal(x, y) for x, y in zip(a.items, b.items))
    return False


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def format_value(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        if v == v.to_integral_value() and v.as_tuple().exponent > 0:
            return str(int(v))
        s = format(v, "f")
        return s
    return str(v)


def to_markdown(columns, rows):
    def cell(v):
        s = "NULL" if v is None else format_value(v)
        return s.replace("\\", "\\\\").replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    header = [cell(c) for c in columns]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in body:
        for i, s in enumerate(r):
            widths[i] = max(widths[i], len(s))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(s.ljust(widths[i]) for i, s in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, columns, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(columns)
        for r in rows:
            w.writerow([format_value(v) for v in r])


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over data files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path for the CSV result")
    args = ap.parse_args(argv)

    try:
        if args.data is None and not args.sharded:
            raise QueryError("--data is required unless --sharded is given")
        if args.data is not None and not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty SQL query")
        query = Parser(sql).parse()
        columns, rows = execute(query, args.data, args.sharded)
        print(to_markdown(columns, rows))
        if args.out:
            write_csv(args.out, columns, rows)
    except CodedError as e:
        print("Error: %s: %s: %s" % (e.group, e.kind, e), file=sys.stderr)
        return e.exit_code
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except RecursionError:
        print("Error: query is too deeply nested", file=sys.stderr)
        return 1
    except OSError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
