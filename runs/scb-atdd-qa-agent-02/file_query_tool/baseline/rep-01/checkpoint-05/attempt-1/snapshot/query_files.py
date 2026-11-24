#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files.

Usage:
    python query_files.py --data <dir> --sql <query or path> [--out <file.csv>]
"""
import argparse
import glob
import bisect
import bz2
import csv
import functools
import gzip
import io
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation, localcontext


class QueryError(Exception):
    exit_code = 1


class CTEError(QueryError):
    """Errors related to common table expressions (exit code 4)."""
    exit_code = 4
    group = "CTE_ERROR"

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


class SubqueryError(QueryError):
    """Errors related to subqueries (exit code 5)."""
    exit_code = 5
    group = "SUBQUERY_ERROR"

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""
    exit_code = 3
    group = "WINDOW_ERROR"

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "ALL", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "CROSS", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER",
    "ASC", "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "BETWEEN", "TRUE", "FALSE", "UNION",
    "INTERSECT", "EXCEPT", "INSERT", "UPDATE", "DELETE", "DROP", "CREATE",
    "ALTER", "WITH",
}

AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # KW, IDENT, QIDENT, STR, NUM, OP, EOF
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return "Token(%s, %r)" % (self.kind, self.value)


_OPS = ["||", "<=", ">=", "!=", "<>", "=", "<", ">", "(", ")", ",", ".", "*", ";", "-", "+",
        "/", "%"]


def tokenize(sql):
    tokens = []
    i, n = 0, len(sql)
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
            tokens.append(Token("STR", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = sql.find(close, i + 1)
            if j == -1:
                raise QueryError("Unterminated quoted identifier")
            tokens.append(Token("QIDENT", sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()
                           and not (tokens and tokens[-1].kind in ("IDENT", "QIDENT"))):
            m = re.compile(r"\d*\.?\d+(?:[eE][+-]?\d+)?|\d+\.").match(sql, i)
            text = m.group(0)
            tokens.append(Token("NUM", text, i, m.end()))
            i = m.end()
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            word = m.group(0)
            after_dot = bool(tokens) and tokens[-1].kind == "OP" and tokens[-1].value == "."
            if word.upper() in KEYWORDS and not after_dot:
                tokens.append(Token("KW", word.upper(), i, m.end()))
            else:
                tokens.append(Token("IDENT", word, i, m.end()))
            i = m.end()
            continue
        for op in _OPS:
            if sql.startswith(op, i):
                tokens.append(Token("OP", "!=" if op == "<>" else op, i, i + len(op)))
                i += len(op)
                break
        else:
            raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Col:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier  # str or None
        self.name = name


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # upper-case name
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter  # optional FILTER (WHERE ...) condition


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Neg:
    def __init__(self, arg):
        self.arg = arg


class Case:
    def __init__(self, base, whens, default):
        self.base, self.whens, self.default = base, whens, default


class SubqueryExpr:
    """Scalar subquery."""
    def __init__(self, stmt):
        self.stmt = stmt


class Exists:
    def __init__(self, stmt):
        self.stmt = stmt


class InSub:
    def __init__(self, arg, stmt, negated):
        self.arg, self.stmt, self.negated = arg, stmt, negated


class Quant:
    """<expr> <op> ANY/ALL (subquery)."""
    def __init__(self, op, left, stmt, is_all):
        self.op, self.left, self.stmt, self.is_all = op, left, stmt, is_all


class CTEDef:
    def __init__(self, name, columns, stmt):
        self.name, self.columns, self.stmt = name, columns, stmt


class WithClause:
    def __init__(self, recursive, ctes):
        self.recursive, self.ctes = recursive, ctes


class Compound:
    def __init__(self, parts):
        self.parts = parts  # list of (op, Query); first op is None
        self.order_by = []
        self.limit = None
        self.offset = None
        self.with_ = None


class WindowSpec:
    def __init__(self, partition_by, order_by, frame):
        self.partition_by = partition_by  # list of exprs
        self.order_by = order_by  # list of OrderItem
        self.frame = frame  # None or (mode, start_bound, end_bound)


class WinFunc:
    def __init__(self, func, arg, distinct, spec):
        self.func = func  # upper-case name
        self.arg = arg  # None for '*' or ranking functions
        self.distinct = distinct
        self.spec = spec
        self.filter = None


class Cmp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Logic:
    def __init__(self, op, args):
        self.op, self.args = op, args  # AND / OR


class Not:
    def __init__(self, arg):
        self.arg = arg


class Like:
    def __init__(self, arg, pattern, negated):
        self.arg, self.pattern, self.negated = arg, pattern, negated


class IsNull:
    def __init__(self, arg, negated):
        self.arg, self.negated = arg, negated


class InList:
    def __init__(self, arg, items, negated):
        self.arg, self.items, self.negated = arg, items, negated


class Between:
    def __init__(self, arg, low, high, negated):
        self.arg, self.low, self.high, self.negated = arg, low, high, negated


class Star:
    def __init__(self, qualifier):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias, subquery=None, columns=None):
        self.name, self.alias = name, alias
        self.subquery = subquery  # statement for derived tables
        self.columns = columns  # optional column alias list


class Join:
    def __init__(self, kind, table, on):
        self.kind, self.table, self.on = kind, table, on


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr, self.desc, self.nulls_first = expr, desc, nulls_first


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
        self.with_ = None


def walk(expr):
    yield expr
    if isinstance(expr, WinFunc):
        parts = []
        if expr.arg is not None:
            parts.append(expr.arg)
        if getattr(expr, "filter", None) is not None:
            parts.append(expr.filter)
        parts.extend(expr.spec.partition_by)
        parts.extend(o.expr for o in expr.spec.order_by)
        for p in parts:
            for e in walk(p):
                yield e
    elif isinstance(expr, Agg):
        for p in (expr.arg, expr.filter):
            if p is not None:
                for e in walk(p):
                    yield e
    elif isinstance(expr, (BinOp, Cmp)):
        for e in walk(expr.left):
            yield e
        for e in walk(expr.right):
            yield e
    elif isinstance(expr, (Neg, InSub)):
        for e in walk(expr.arg):
            yield e
    elif isinstance(expr, Quant):
        for e in walk(expr.left):
            yield e
    elif isinstance(expr, Case):
        parts = [expr.base] if expr.base is not None else []
        for w, t in expr.whens:
            parts.extend((w, t))
        if expr.default is not None:
            parts.append(expr.default)
        for p in parts:
            for e in walk(p):
                yield e
    elif isinstance(expr, Cmp):
        for e in walk(expr.left):
            yield e
        for e in walk(expr.right):
            yield e
    elif isinstance(expr, Logic):
        for a in expr.args:
            for e in walk(a):
                yield e
    elif isinstance(expr, (Not,)):
        for e in walk(expr.arg):
            yield e
    elif isinstance(expr, Like):
        for e in walk(expr.arg):
            yield e
        for e in walk(expr.pattern):
            yield e
    elif isinstance(expr, IsNull):
        for e in walk(expr.arg):
            yield e
    elif isinstance(expr, InList):
        for e in walk(expr.arg):
            yield e
        for it in expr.items:
            for e in walk(it):
                yield e
    elif isinstance(expr, Between):
        for part in (expr.arg, expr.low, expr.high):
            for e in walk(part):
                yield e


def contains_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


def contains_window(expr):
    return any(isinstance(e, WinFunc) for e in walk(expr))


def stmt_queries(stmt):
    if isinstance(stmt, Compound):
        return [q for _, q in stmt.parts]
    return [stmt]


def stmt_table_refs(stmt, out=None):
    """Collect (lower-cased) names of all plain table references in a statement,
    including nested subqueries, derived tables and inner WITH bodies."""
    if out is None:
        out = set()
    if stmt.with_ is not None:
        for c in stmt.with_.ctes:
            stmt_table_refs(c.stmt, out)
    for q in stmt_queries(stmt):
        refs = ([q.table] if q.table is not None else []) + [j.table for j in q.joins]
        for r in refs:
            if r.subquery is not None:
                stmt_table_refs(r.subquery, out)
            else:
                out.add(r.name.lower())
        exprs = [it.expr for it in q.items if not isinstance(it.expr, Star)]
        exprs += [j.on for j in q.joins if j.on is not None]
        exprs += [q.where, q.having] + list(q.group_by) + [o.expr for o in q.order_by]
        for ex in exprs:
            if ex is None:
                continue
            for e in walk(ex):
                if isinstance(e, (SubqueryExpr, Exists, InSub, Quant)):
                    stmt_table_refs(e.stmt, out)
    return out


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    # -- helpers
    def peek(self, k=0):
        return self.tokens[min(self.pos + k, len(self.tokens) - 1)]

    def advance(self):
        tok = self.tokens[self.pos]
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def is_kw(self, *words, k=0):
        tok = self.peek(k)
        return tok.kind == "KW" and tok.value in words

    def is_op(self, *ops, k=0):
        tok = self.peek(k)
        return tok.kind == "OP" and tok.value in ops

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
        tok = self.peek()
        if tok.kind == "EOF":
            where = "end of query"
        else:
            where = "%r (position %d)" % (self.sql[tok.start:tok.end], tok.start)
        raise QueryError("Syntax error: %s near %s" % (msg, where))

    def ident(self):
        tok = self.peek()
        if tok.kind in ("IDENT", "QIDENT"):
            self.advance()
            return tok.value
        self.error("Expected identifier")

    def is_ident(self, k=0):
        return self.peek(k).kind in ("IDENT", "QIDENT")

    # -- grammar
    def parse(self):
        self.depth = 0
        self.sub_aliases = set()
        if not self.is_kw("SELECT", "WITH"):
            if self.peek().kind == "KW":
                raise QueryError("Only SELECT queries are supported (got %s)" % self.peek().value)
            self.error("Expected SELECT")
        q = self.parse_statement()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            self.error("Unexpected token")
        return q

    def cte_error(self, msg):
        tok = self.peek()
        if tok.kind == "EOF":
            where = "end of query"
        else:
            where = "%r (position %d)" % (self.sql[tok.start:tok.end], tok.start)
        raise CTEError("INVALID_CTE_SYNTAX", "%s near %s" % (msg, where))

    def parse_statement(self):
        """[WITH ...] select [UNION|INTERSECT|EXCEPT select ...] [ORDER BY ...]"""
        with_ = None
        if self.is_kw("WITH"):
            with_ = self.parse_with()
        stmt = self.parse_compound()
        stmt.with_ = with_
        return stmt

    def parse_with(self):
        self.expect_kw("WITH")
        recursive = False
        if self.is_word("RECURSIVE") and self.peek().kind == "IDENT":
            self.advance()
            recursive = True
        ctes = []
        seen = set()
        while True:
            if not self.is_ident():
                self.cte_error("Expected CTE name")
            name = self.ident()
            if name.lower() in seen:
                raise CTEError("INVALID_CTE_SYNTAX", "CTE name '%s' specified more than once" % name)
            seen.add(name.lower())
            columns = None
            if self.accept_op("("):
                columns = []
                while True:
                    if not self.is_ident():
                        self.cte_error("Expected column name in CTE column list")
                    columns.append(self.ident())
                    if self.accept_op(")"):
                        break
                    if not self.accept_op(","):
                        self.cte_error("Expected ',' or ')' in CTE column list")
                if len(set(c.lower() for c in columns)) != len(columns):
                    raise CTEError("INVALID_CTE_SYNTAX", "Duplicate column name in CTE '%s'" % name)
            if not self.accept_kw("AS"):
                self.cte_error("Expected AS after CTE name")
            if not self.accept_op("("):
                self.cte_error("Expected '(' after AS")
            if not self.is_kw("SELECT", "WITH"):
                self.cte_error("Expected SELECT in CTE body")
            self.depth += 1
            try:
                body = self.parse_statement()
            except CTEError:
                raise
            except QueryError as e:
                if type(e) is QueryError and str(e).startswith("Syntax error"):
                    raise CTEError("INVALID_CTE_SYNTAX", "in CTE '%s': %s" % (name, e))
                raise
            self.depth -= 1
            if not self.accept_op(")"):
                self.cte_error("Expected ')' to close CTE '%s'" % name)
            ctes.append(CTEDef(name, columns, body))
            if not self.accept_op(","):
                break
        if not self.is_kw("SELECT"):
            self.cte_error("Expected SELECT after WITH clause")
        return WithClause(recursive, ctes)

    def parse_compound(self):
        first = self.parse_select()
        parts = [(None, first)]
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value
            if self.accept_kw("ALL"):
                op += " ALL"
            else:
                self.accept_kw("DISTINCT")
            prev = parts[-1][1]
            if prev.order_by or prev.limit is not None or prev.offset is not None:
                self.error("ORDER BY / LIMIT must come after the last SELECT of a compound query")
            parts.append((op, self.parse_select()))
        if len(parts) == 1:
            return first
        comp = Compound(parts)
        last = parts[-1][1]
        comp.order_by, comp.limit, comp.offset = last.order_by, last.limit, last.offset
        last.order_by, last.limit, last.offset = [], None, None
        return comp

    def parse_subquery_body(self):
        """Parse a parenthesised statement; the '(' has been consumed."""
        self.depth += 1
        stmt = self.parse_statement()
        self.depth -= 1
        self.expect_op(")")
        return stmt

    def parse_select(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items.append(self.parse_select_item())
        while self.accept_op(","):
            q.items.append(self.parse_select_item())
        if not self.accept_kw("FROM"):
            if self.is_kw("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS"):
                self.error("Expected FROM")
            q.table = None
            self._parse_select_tail(q)
            return q
        q.table = self.parse_table_ref()
        while True:
            kind = None
            if self.accept_kw("INNER"):
                kind = "INNER"
            elif self.accept_kw("LEFT"):
                self.accept_kw("OUTER")
                kind = "LEFT"
            elif self.accept_kw("RIGHT"):
                self.accept_kw("OUTER")
                kind = "RIGHT"
            elif self.accept_kw("FULL"):
                self.accept_kw("OUTER")
                kind = "FULL"
            elif self.accept_kw("CROSS"):
                kind = "CROSS"
            elif self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_op(","):
                self.error("Comma joins are not supported; use JOIN ... ON")
            if kind is None:
                break
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.parse_expr()
            q.joins.append(Join(kind, table, on))
        self._parse_select_tail(q)
        return q

    def _parse_select_tail(self, q):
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
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int("OFFSET")
        if q.limit is None and self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        return q

    def parse_nonneg_int(self, what):
        tok = self.peek()
        if tok.kind != "NUM" or not tok.value.isdigit():
            self.error("%s requires a non-negative integer" % what)
        self.advance()
        return int(tok.value)

    def parse_select_item(self):
        start = self.peek().start
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(None), None, "*")
        # qualifier.* ?
        k = 0
        while self.is_ident(k) and self.is_op(".", k=k + 1):
            k += 2
        if k > 0 and self.is_op("*", k=k):
            parts = []
            for _ in range(k // 2):
                parts.append(self.ident())
                self.advance()
            self.advance()
            return SelectItem(Star(".".join(parts)), None, self.sql[start:self.tokens[self.pos - 1].end])
        expr = self.parse_expr()
        end = self.tokens[self.pos - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            tok = self.peek()
            if tok.kind in ("IDENT", "QIDENT", "STR"):
                self.advance()
                alias = tok.value
            else:
                self.error("Expected alias")
        elif self.is_ident():
            alias = self.ident()
        return SelectItem(expr, alias, text)

    def parse_table_ref(self):
        if self.is_op("("):
            self.advance()
            if not self.is_kw("SELECT", "WITH"):
                self.error("Expected SELECT in derived table")
            stmt = self.parse_subquery_body()
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.is_ident():
                alias = self.ident()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in FROM must have an alias")
            columns = None
            if self.accept_op("("):
                columns = [self.ident()]
                while self.accept_op(","):
                    columns.append(self.ident())
                self.expect_op(")")
            if self.depth > 0:
                self.sub_aliases.add(alias.lower())
            return TableRef(alias, alias, stmt, columns)
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.is_ident():
            alias = self.ident()
        if self.depth > 0:
            self.sub_aliases.add((alias or parts[-1]).lower())
        return TableRef(".".join(parts), alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls_first = None
        tok, nxt = self.peek(), self.peek(1)
        if (tok.kind == "IDENT" and tok.value.upper() == "NULLS"
                and nxt.kind == "IDENT" and nxt.value.upper() in ("FIRST", "LAST")):
            self.advance()
            self.advance()
            nulls_first = nxt.value.upper() == "FIRST"
        return OrderItem(expr, desc, nulls_first)

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        args = [self.parse_and()]
        while self.accept_kw("OR"):
            args.append(self.parse_and())
        return args[0] if len(args) == 1 else Logic("OR", args)

    def parse_and(self):
        args = [self.parse_not()]
        while self.accept_kw("AND"):
            args.append(self.parse_not())
        return args[0] if len(args) == 1 else Logic("AND", args)

    def parse_not(self):
        if self.accept_kw("NOT"):
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self):
        left = self.parse_additive()
        tok = self.peek()
        if tok.kind == "OP" and tok.value in ("=", "!=", "<", "<=", ">", ">="):
            self.advance()
            if ((self.is_kw("ALL") or self.is_word("ANY") or self.is_word("SOME"))
                    and self.is_op("(", k=1) and self.is_kw("SELECT", "WITH", k=2)):
                is_all = self.advance().value.upper() == "ALL"
                self.advance()
                stmt = self.parse_subquery_body()
                return Quant(tok.value, left, stmt, is_all)
            right = self.parse_additive()
            return Cmp(tok.value, left, right)
        negated = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            return Like(left, self.parse_additive(), negated)
        if self.accept_kw("IN"):
            self.expect_op("(")
            if self.is_kw("SELECT", "WITH"):
                stmt = self.parse_subquery_body()
                return InSub(left, stmt, negated)
            items = [self.parse_additive()]
            while self.accept_op(","):
                items.append(self.parse_additive())
            self.expect_op(")")
            return InList(left, items, negated)
        if self.accept_kw("BETWEEN"):
            low = self.parse_additive()
            self.expect_kw("AND")
            high = self.parse_additive()
            return Between(left, low, high, negated)
        if negated:
            self.error("Expected LIKE, IN or BETWEEN after NOT")
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_additive(self):
        left = self.parse_multiplicative()
        while self.is_op("+", "-", "||"):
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
        if self.is_op("-", "+") and self.peek(1).kind != "NUM":
            op = self.advance().value
            arg = self.parse_unary()
            return Neg(arg) if op == "-" else arg
        return self.parse_primary()

    def parse_case(self):
        self.advance()  # CASE
        base = None
        if not self.is_word("WHEN"):
            base = self.parse_expr()
        whens = []
        while self.is_word("WHEN") and self.peek().kind == "IDENT":
            self.advance()
            cond = self.parse_expr()
            if not self.is_word("THEN"):
                self.error("Expected THEN")
            self.advance()
            whens.append((cond, self.parse_expr()))
        if not whens:
            self.error("Expected WHEN")
        default = None
        if self.is_word("ELSE"):
            self.advance()
            default = self.parse_expr()
        if not self.is_word("END"):
            self.error("Expected END")
        self.advance()
        return Case(base, whens, default)

    def parse_primary(self):
        tok = self.peek()
        if tok.kind == "OP" and tok.value == "(":
            self.advance()
            if self.is_kw("SELECT", "WITH"):
                return SubqueryExpr(self.parse_subquery_body())
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if (tok.kind == "IDENT" and tok.value.upper() == "EXISTS" and self.is_op("(", k=1)):
            self.advance()
            self.advance()
            if not self.is_kw("SELECT", "WITH"):
                self.error("Expected SELECT in EXISTS")
            return Exists(self.parse_subquery_body())
        if (tok.kind == "IDENT" and tok.value.upper() == "CASE"
                and not self.is_op("(", ".", ",", ")", k=1)):
            return self.parse_case()
        if tok.kind == "STR":
            self.advance()
            return Lit(tok.value)
        if tok.kind == "OP" and tok.value in ("-", "+") and self.peek(1).kind == "NUM":
            self.advance()
            num = self.advance()
            v = parse_number_literal(num.value)
            return Lit(-v if tok.value == "-" else v)
        if tok.kind == "NUM":
            self.advance()
            return Lit(parse_number_literal(tok.value))
        if tok.kind == "KW" and tok.value == "NULL":
            self.advance()
            return Lit(None)
        if tok.kind == "KW" and tok.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(tok.value == "TRUE")
        if tok.kind in ("IDENT", "QIDENT"):
            if tok.kind == "IDENT" and self.is_op("(", k=1):
                return self.parse_function()
            parts = [self.ident()]
            while self.is_op(".") and self.is_ident(1):
                self.advance()
                parts.append(self.ident())
            if len(parts) == 1:
                return Col(None, parts[0])
            return Col(".".join(parts[:-1]), parts[-1])
        self.error("Expected expression")

    def parse_function(self):
        name_tok = self.advance()
        fname = name_tok.value.upper()
        if fname in RANKING:
            self.expect_op("(")
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "%s() does not take arguments" % fname)
            self.advance()
            if not self.is_over():
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "%s() requires an OVER clause" % fname)
            spec = self.parse_over()
            return WinFunc(fname, None, False, spec)
        if fname not in AGGREGATES:
            raise QueryError("Unsupported function: %s" % name_tok.value)
        self.expect_op("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.is_op("*"):
            if fname != "COUNT" or distinct:
                self.error("'*' is only allowed in COUNT(*)")
            self.advance()
            arg = None
        else:
            arg = self.parse_expr()
        self.expect_op(")")
        if arg is not None and contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions cannot be nested inside %s()" % fname)
        filt = None
        if self.is_word("FILTER") and self.peek().kind == "IDENT" and self.is_op("(", k=1):
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.parse_expr()
            self.expect_op(")")
            if contains_agg(filt) or contains_window(filt):
                raise QueryError("Aggregate or window functions are not allowed in FILTER")
        if self.is_over():
            spec = self.parse_over()
            w = WinFunc(fname, arg, distinct, spec)
            w.filter = filt
            return w
        if arg is not None and contains_agg(arg):
            raise QueryError("Nested aggregate functions are not allowed")
        return Agg(fname, arg, distinct, filt)

    # -- window specifications
    def is_word(self, word, k=0):
        tok = self.peek(k)
        return tok.kind in ("IDENT", "KW") and str(tok.value).upper() == word

    def is_over(self):
        return self.is_word("OVER") and self.peek().kind == "IDENT"

    def win_error(self, msg, kind="INVALID_WINDOW_SPEC"):
        tok = self.peek()
        if tok.kind == "EOF":
            where = "end of query"
        else:
            where = "%r (position %d)" % (self.sql[tok.start:tok.end], tok.start)
        raise WindowError(kind, "%s near %s" % (msg, where))

    def parse_over(self):
        self.advance()  # OVER
        if not self.is_op("("):
            self.win_error("Expected '(' after OVER")
        self.advance()
        partition_by, order_by, frame = [], [], None
        if self.is_word("PARTITION"):
            self.advance()
            if not self.is_kw("BY"):
                self.win_error("Expected BY after PARTITION")
            self.advance()
            partition_by.append(self.parse_window_expr())
            while self.accept_op(","):
                partition_by.append(self.parse_window_expr())
        if self.is_kw("ORDER"):
            self.advance()
            if not self.is_kw("BY"):
                self.win_error("Expected BY after ORDER")
            self.advance()
            order_by.append(self.parse_window_order_item())
            while self.accept_op(","):
                order_by.append(self.parse_window_order_item())
        if self.is_word("ROWS") or self.is_word("RANGE") or self.is_word("GROUPS"):
            frame = self.parse_frame()
        if not self.is_op(")"):
            self.win_error("Invalid window specification")
        self.advance()
        spec = WindowSpec(partition_by, order_by, frame)
        validate_frame(spec)
        return spec

    def parse_window_expr(self):
        if self.is_op(")") or self.is_op(",") or self.peek().kind == "EOF":
            self.win_error("Expected expression in window specification")
        e = self.parse_expr()
        if contains_window(e):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions are not allowed inside a window specification")
        return e

    def parse_window_order_item(self):
        if self.is_op(")") or self.is_op(",") or self.peek().kind == "EOF":
            self.win_error("Expected expression in window ORDER BY")
        o = self.parse_order_item()
        if contains_window(o.expr):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions are not allowed inside a window specification")
        return o

    def parse_frame(self):
        mode = str(self.advance().value).upper()
        if mode == "GROUPS":
            self.win_error("GROUPS frames are not supported", "FRAME_ERROR")
        if self.is_kw("BETWEEN"):
            self.advance()
            start = self.parse_frame_bound()
            if not self.is_kw("AND"):
                self.win_error("Expected AND in frame clause", "FRAME_ERROR")
            self.advance()
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CR", None)
        if self.is_word("EXCLUDE"):
            self.win_error("EXCLUDE is not supported in frame clauses", "FRAME_ERROR")
        return (mode, start, end)

    def parse_frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return ("UP", None)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("UF", None)
            self.win_error("Expected PRECEDING or FOLLOWING", "FRAME_ERROR")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                self.win_error("Expected ROW after CURRENT", "FRAME_ERROR")
            self.advance()
            return ("CR", None)
        tok = self.peek()
        if tok.kind == "OP" and tok.value == "-" and self.peek(1).kind == "NUM":
            self.win_error("Frame offsets must be non-negative", "FRAME_ERROR")
        if tok.kind == "NUM":
            self.advance()
            n = parse_number_literal(tok.value)
            if self.is_word("PRECEDING"):
                self.advance()
                return ("P", n)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("F", n)
            self.win_error("Expected PRECEDING or FOLLOWING", "FRAME_ERROR")
        self.win_error("Invalid frame bound", "FRAME_ERROR")


_BOUND_RANK = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}


def validate_frame(spec):
    if spec.frame is None:
        return
    mode, start, end = spec.frame
    if start[0] == "UF":
        raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
    if end[0] == "UP":
        raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
    if _BOUND_RANK[start[0]] > _BOUND_RANK[end[0]]:
        raise WindowError("FRAME_ERROR", "Frame start cannot come after frame end")
    for b in (start, end):
        if b[0] in ("P", "F"):
            if mode == "ROWS" and not isinstance(b[1], int):
                raise WindowError("FRAME_ERROR", "ROWS frame offsets must be non-negative integers")
            if mode == "RANGE":
                if len(spec.order_by) != 1:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with an offset requires exactly one ORDER BY column")


def parse_number_literal(text):
    if re.fullmatch(r"\d+", text):
        return int(text)
    return Decimal(text)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

_INT_RE = re.compile(r"[+-]?\d+")
_NUM_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def _has_leading_zero(s):
    s = s.lstrip("+-")
    return len(s) > 1 and s[0] == "0" and s[1].isdigit()


def infer_column(values):
    """Convert a list of raw strings (None for empty) into typed values."""
    non_null = [v for v in values if v is not None]
    if not non_null:
        return values
    if all(_INT_RE.fullmatch(v) and not _has_leading_zero(v) for v in non_null):
        return [None if v is None else int(v) for v in values]
    if all(_NUM_RE.fullmatch(v) and not _has_leading_zero(v) for v in non_null):
        try:
            return [None if v is None else Decimal(v) for v in values]
        except InvalidOperation:
            return values
    return values


_FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
_COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fn):
    """Return (base, fmt, compression) for a supported data file, else None."""
    low = fn.lower()
    comp = None
    for c in _COMPRESSIONS:
        if low.endswith(c):
            comp = c
            fn = fn[:-len(c)]
            low = low[:-len(c)]
            break
    for f in _FORMATS:
        if low.endswith(f) and len(fn) > len(f):
            return fn[:-len(f)], f, comp
    return None


def _open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_text(path, comp):
    with _open_binary(path, comp) as f:
        data = f.read()
    return data.decode("utf-8-sig")


def _raw_str(v):
    """Convert a value from a typed source into the raw string form used by CSV."""
    if v is None:
        return None
    if isinstance(v, float):
        if v != v:
            return None
        if v in (float("inf"), float("-inf")):
            return str(v)
        return repr(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, Decimal)):
        return str(v)
    if isinstance(v, str):
        return None if v.strip() == "" else v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if isinstance(v, (dict, list, tuple)):
        try:
            return json.dumps(v, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(v)
    return str(v)


def _read_delimited(path, comp, delim):
    text = _read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    raw_rows = []
    for rec in reader:
        if header is None:
            if not rec or all(not c.strip() for c in rec):
                continue
            header = [c.strip() for c in rec]
            continue
        if not rec:
            continue
        raw_rows.append(rec)
    if header is None or any(h == "" for h in header):
        raise QueryError("Invalid %s file (missing header): %s"
                         % ("CSV" if delim == "," else "TSV", path))
    ncols = len(header)
    rows = []
    for rec in raw_rows:
        row = []
        for i in range(ncols):
            v = rec[i] if i < len(rec) else ""
            row.append(None if v.strip() == "" else v)
        rows.append(row)
    return header, rows


def _records_to_table(records, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError("Invalid JSON data (expected objects): %s" % path)
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_raw_str(r.get(k)) for k in header] for r in records]
    return header, rows


def _columns_to_table(obj, path):
    header = list(obj.keys())
    cols = []
    for k in header:
        v = obj[k]
        if isinstance(v, dict):
            v = list(v.values())
        elif not isinstance(v, list):
            v = [v]
        cols.append(v)
    n = max((len(c) for c in cols), default=0)
    rows = [[_raw_str(c[i]) if i < len(c) else None for c in cols] for i in range(n)]
    return header, rows


def _read_json(path, comp, lines):
    text = _read_text(path, comp)
    try:
        if lines:
            records = []
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
            return _records_to_table(records, path)
        obj = json.loads(text)
    except ValueError as e:
        # Maybe a JSON-lines document stored with a .json suffix.
        if not lines:
            try:
                records = [json.loads(l) for l in text.splitlines() if l.strip()]
                return _records_to_table(records, path)
            except ValueError:
                pass
        raise QueryError("Invalid JSON file %s: %s" % (path, e))
    if isinstance(obj, list):
        return _records_to_table(obj, path)
    if isinstance(obj, dict):
        if (isinstance(obj.get("columns"), list) and isinstance(obj.get("data"), list)
                and set(obj.keys()) <= {"columns", "data", "index"}):
            cols = obj["columns"]
            rows = [[_raw_str(r[i]) if isinstance(r, list) and i < len(r) else None
                     for i in range(len(cols))] for r in obj["data"]]
            return [str(c) for c in cols], rows
        if obj and all(not isinstance(v, (list, dict)) for v in obj.values()):
            return _records_to_table([obj], path)
        return _columns_to_table(obj, path)
    raise QueryError("Invalid JSON data: %s" % path)


def _read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    try:
        if comp:
            with _open_binary(path, comp) as f:
                buf = io.BytesIO(f.read())
            tbl = pq.read_table(buf)
        else:
            tbl = pq.read_table(path)
    except Exception as e:  # pyarrow raises a variety of errors
        raise QueryError("Could not read parquet file %s: %s" % (path, e))
    header = [str(c) for c in tbl.column_names]
    # Drop pandas index columns that may have been serialized.
    keep = [i for i, h in enumerate(header) if not re.fullmatch(r"__index_level_\d+__", h)]
    cols = [tbl.column(i).to_pylist() for i in keep]
    header = [header[i] for i in keep]
    rows = [[_raw_str(c[r]) for c in cols] for r in range(tbl.num_rows)]
    return header, rows


def read_data_file(path, fmt, comp):
    try:
        if fmt == ".csv":
            return _read_delimited(path, comp, ",")
        if fmt == ".tsv":
            return _read_delimited(path, comp, "\t")
        if fmt == ".jsonl":
            return _read_json(path, comp, True)
        if fmt == ".json":
            return _read_json(path, comp, False)
        if fmt == ".parquet":
            return _read_parquet(path, comp)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise QueryError("Could not read %s: %s" % (path, e))
    raise QueryError("Unsupported file format: %s" % path)


class Table:
    def __init__(self, name, path, fmt=".csv", comp=None, allow_empty=False):
        self.name = name
        self.sources = [(path, fmt, comp)] if path is not None else []
        self.allow_empty = allow_empty
        self._loaded = False
        self.columns = None
        self.rows = None

    @property
    def path(self):
        return self.sources[0][0]

    def add_source(self, path, fmt, comp):
        self.sources.append((path, fmt, comp))

    def load(self):
        if self._loaded:
            return
        header = None
        all_rows = []
        for path, fmt, comp in self.sources:
            if self.allow_empty and _is_empty_file(path, comp):
                continue
            h, rows = read_data_file(path, fmt, comp)
            if self.allow_empty and not h and not rows:
                continue
            if header is None:
                header = h
                header_set = set(h)
                if len(header_set) != len(h):
                    raise QueryError("Duplicate column names in %s" % path)
                first_path = path
            else:
                if h != header:
                    if set(h) != header_set or len(h) != len(header):
                        raise QueryError(
                            "Files for table '%s' have different columns: %s %s vs %s %s"
                            % (self.name, first_path, header, path, h))
                    pos = [h.index(c) for c in header]
                    rows = [[r[i] for i in pos] for r in rows]
            all_rows.extend(rows)
        if header is None:
            header = []
        ncols = len(header)
        cols = [[r[i] for r in all_rows] for i in range(ncols)]
        cols = [infer_column(c) for c in cols]
        self.columns = header
        self.rows = list(zip(*cols)) if all_rows else []
        self._loaded = True


def _is_empty_file(path, comp):
    """True if the (decompressed) file contains nothing but whitespace."""
    try:
        with _open_binary(path, comp) as f:
            data = f.read(1 << 16)
            while data:
                if data.strip():
                    return False
                data = f.read(1 << 16)
    except (OSError, EOFError):
        return False
    return True


def sharded_table(spec):
    """Build a Table from a '<name>=<glob>' specification."""
    if "=" not in spec:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    name, pattern = spec.split("=", 1)
    name = name.strip()
    pattern = pattern.strip()
    if not name or not pattern:
        raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    table = Table(name, None, allow_empty=True)
    for p in paths:
        info = split_data_name(os.path.basename(p))
        if info is None:
            continue
        _, fmt, comp = info
        table.add_source(p, fmt, comp)
    return table


def table_name_for(rel_base):
    parts = re.split(r"[\\/]+", rel_base)
    return ".".join(p.replace(".", "_") for p in parts if p)


_FMT_ORDER = {f: i for i, f in enumerate((".csv", ".tsv", ".json", ".jsonl", ".parquet"))}


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    found = []
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_data_name(fn)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, fn)
            rel_dir = os.path.relpath(root, data_dir)
            rel_base = base if rel_dir == "." else os.path.join(rel_dir, base)
            name = table_name_for(rel_base)
            found.append((name, full, fmt, comp))
    # Deterministic ordering: a table's files are concatenated in alphabetical
    # order of file name.
    found.sort(key=lambda t: (t[0].lower(), os.path.basename(t[1]), t[1]))
    tables = {}
    for name, full, fmt, comp in found:
        key = name.lower()
        if key in tables:
            tables[key].add_source(full, fmt, comp)
        else:
            tables[key] = Table(name, full, fmt, comp)
    return tables


# ---------------------------------------------------------------------------
# Value semantics
# ---------------------------------------------------------------------------

def _is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def _to_num(s):
    try:
        if _NUM_RE.fullmatch(s.strip()):
            return Decimal(s.strip())
    except InvalidOperation:
        pass
    return None


def compare(a, b):
    """Three-way comparison of two non-null values."""
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = (int(a) if isinstance(a, bool) else a), (int(b) if isinstance(b, bool) else b)
    if _is_num(a) and _is_num(b):
        return (a > b) - (a < b)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    # mixed: try numeric coercion of the string side
    if _is_num(a):
        nb = _to_num(b)
        if nb is not None:
            return (a > nb) - (a < nb)
        a = fmt_value(a)
    else:
        na = _to_num(a)
        if na is not None:
            return (na > b) - (na < b)
        b = fmt_value(b)
    return (a > b) - (a < b)


def sql_cmp(op, a, b):
    if a is None or b is None:
        return None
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


_like_cache = {}


def like_regex(pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        i = 0
        while i < len(pattern):
            ch = pattern[i]
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
            i += 1
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx


def fmt_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = str(v)
        if "E" in s or "e" in s:
            s = format(v, "f")
        return s
    return str(v)


def norm_key(v):
    """Normalize a value for hashing (grouping / joins / distinct)."""
    if isinstance(v, str):
        return ("s", v)
    if isinstance(v, bool):
        return ("b", v)
    if _is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else v)
    return ("z", None)


def join_key(v):
    if isinstance(v, str):
        n = _to_num(v)
        if n is not None:
            return ("n", n.normalize())
        return ("s", v)
    if _is_num(v):
        return ("n", Decimal(v).normalize())
    return ("o", v)


# ---------------------------------------------------------------------------
# Scope / compilation
# ---------------------------------------------------------------------------

class Binding:
    def __init__(self, alias, table, offset):
        self.alias = alias
        self.table = table
        self.offset = offset

    def matches(self, qualifier):
        q = qualifier.lower()
        if self.alias is not None:
            return self.alias.lower() == q
        tn = self.table.name.lower()
        return tn == q or tn.split(".")[-1] == q


class MemTable:
    """An in-memory result set usable as a table (CTEs, derived tables)."""

    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = list(columns)
        self.rows = rows

    def load(self):
        pass


class SubInfo:
    """Collects facts about one subquery execution (e.g. correlation)."""

    def __init__(self):
        self.correlated = False
        self.refs = set()  # (id(holder scope), column index) of outer references
        self.holders = {}
        self.runners = []  # states of subquery runners compiled during this execution

    def certain(self):
        """True if every nested subquery was compiled/executed at least once, so
        that all outer references are known."""
        return all(st["ran"] and st["certain"] for st in self.runners)


class Scope:
    def __init__(self, env=None, parent=None, info=None, in_subquery=False, forbidden=None):
        self.bindings = []
        self.width = 0
        self.env = env
        self.parent = parent
        self.info = info if info is not None else SubInfo()
        self.in_subquery = in_subquery
        self.forbidden = forbidden or set()
        self.ctx_row = None  # current outer row while running a subquery
        self.ctx_group = None  # set of grouped column indexes in grouped context

    def add(self, alias, table):
        b = Binding(alias, table, self.width)
        self.bindings.append(b)
        self.width += len(table.columns)
        return b

    def try_local(self, col):
        """Local lookup: index, or None if not found here. Raises on ambiguity."""
        bindings = self.bindings
        if col.qualifier is not None:
            bindings = [b for b in self.bindings if b.matches(col.qualifier)]
            if not bindings:
                return None
        name = col.name.lower()
        matches = []
        for b in bindings:
            for i, c in enumerate(b.table.columns):
                if c.lower() == name:
                    matches.append(b.offset + i)
                    break
        if not matches:
            return None
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % col.name)
        return matches[0]

    def outer_key(self):
        key = []
        s = self.parent
        while s is not None:
            key.append(s.ctx_row)
            s = s.parent
        return tuple(key)

    def resolve_any(self, col):
        """Return (holder, idx); holder is None for a local column or the outer
        scope that provides the column for correlated references."""
        idx = self.try_local(col)
        if idx is not None:
            return None, idx
        chain = [self]
        s = self.parent
        while s is not None:
            idx = s.try_local(col)
            if idx is not None:
                if s.ctx_group is not None and idx not in s.ctx_group:
                    raise SubqueryError(
                        "CORRELATED_SUBQUERY_ERROR",
                        "Outer column %s referenced in a subquery must appear in the outer "
                        "query's GROUP BY clause or be used in an aggregate function" % _col_text(col))
                for c in chain:
                    c.info.correlated = True
                    c.info.refs.add((id(s), idx))
                    c.info.holders[id(s)] = s
                return s, idx
            chain.append(s)
            s = s.parent
        full = _col_text(col)
        qual = col.qualifier.lower() if col.qualifier is not None else None
        if qual is not None and (qual in self.forbidden or qual.split(".")[-1] in self.forbidden):
            raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                "Subquery in FROM/WITH cannot reference outer column %s" % full)
        if self.in_subquery:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Unknown column referenced in subquery: %s" % full)
        if (qual is not None and self.env is not None and qual in self.env.sub_aliases
                and not any(b.matches(col.qualifier) for b in self.bindings)):
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Table alias %s is only visible inside its subquery" % col.qualifier)
        if qual is not None and not any(b.matches(col.qualifier) for b in self.bindings):
            raise QueryError("Unknown table or alias: %s" % col.qualifier)
        if qual is not None and any(b.matches(col.qualifier) and getattr(b.table, "derived", False)
                                    for b in self.bindings):
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Derived table %s has no column %s" % (col.qualifier, col.name))
        raise QueryError("Unknown column: %s" % full)

    def resolve(self, col):
        holder, idx = self.resolve_any(col)
        if holder is not None:
            raise QueryError("Outer column reference %s is not allowed here" % _col_text(col))
        return idx

    def column_name(self, idx):
        for b in self.bindings:
            if b.offset <= idx < b.offset + len(b.table.columns):
                return b.table.columns[idx - b.offset]
        raise AssertionError


def _col_text(col):
    return col.name if col.qualifier is None else "%s.%s" % (col.qualifier, col.name)


def _window_lookup(expr, win, context):
    if win is None:
        raise WindowError("INVALID_WINDOW_SPEC",
                          "Window functions are not allowed in %s" % context)
    return win.lookup(expr)


def compile_row(expr, scope, context, win=None):
    """Compile an expression evaluated against a single row tuple."""
    if isinstance(expr, WinFunc):
        return _window_lookup(expr, win, context)
    if isinstance(expr, Agg):
        raise QueryError("Aggregate functions are not allowed in %s" % context)
    return _compile(expr, lambda e: compile_row(e, scope, context, win), scope, row_mode=True)


def compile_group(expr, scope, group_idx, context, win=None):
    """Compile an expression evaluated against a list of rows (a group)."""
    if isinstance(expr, WinFunc):
        return _window_lookup(expr, win, context)
    if isinstance(expr, Agg):
        if expr.arg is not None and contains_window(expr.arg):
            raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested in aggregates")
        return compile_agg(expr, scope)
    if isinstance(expr, Col):
        holder, idx = scope.resolve_any(expr)
        if holder is not None:
            return lambda rows: holder.ctx_row[idx]
        if idx not in group_idx:
            full = expr.name if expr.qualifier is None else "%s.%s" % (expr.qualifier, expr.name)
            raise QueryError("Column %s must appear in the GROUP BY clause or be used in an aggregate function (%s)"
                             % (full, context))
        return lambda rows: rows[0][idx] if rows else None
    return _compile(expr, lambda e: compile_group(e, scope, group_idx, context, win), scope,
                    row_mode=False, gset=group_idx)


def compile_agg(expr, scope):
    func = expr.func
    filt = None
    if expr.filter is not None:
        ff = compile_row(expr.filter, scope, "FILTER")
        filt = lambda rows: [r for r in rows if ff(r) is True]
    if expr.arg is None:
        if filt is not None:
            return lambda rows: len(filt(rows))
        return lambda rows: len(rows)
    if contains_agg(expr.arg):
        raise QueryError("Nested aggregate functions are not allowed")
    argf = compile_row(expr.arg, scope, "aggregate function")
    distinct = expr.distinct

    def values(rows):
        if filt is not None:
            rows = filt(rows)
        vals = [v for v in (argf(r) for r in rows) if v is not None]
        if distinct:
            seen = set()
            out = []
            for v in vals:
                k = norm_key(v)
                if k not in seen:
                    seen.add(k)
                    out.append(v)
            vals = out
        return vals

    return lambda rows: aggregate_values(func, values(rows))


def _agg_num(v, func):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str):
        n = _to_num(v)
        if n is None:
            raise QueryError("%s requires a numeric column" % func)
        return n
    return v


def _tidy_decimal(total):
    if isinstance(total, Decimal):
        total = total.normalize()
        if total == total.to_integral_value():
            total = int(total)
    return total


def _finish_avg(total, count):
    if not count:
        return None
    with localcontext() as ctx:
        ctx.prec = 15
        res = Decimal(total) / Decimal(count)
    return _tidy_decimal(res)


def aggregate_values(func, vals):
    """Apply an aggregate to a list of non-null values."""
    if func == "COUNT":
        return len(vals)
    if func in ("SUM", "AVG"):
        if not vals:
            return None
        total = 0
        for v in vals:
            total += _agg_num(v, func)
        if func == "AVG":
            return _finish_avg(total, len(vals))
        return _tidy_decimal(total)
    if func in ("MIN", "MAX"):
        sign = -1 if func == "MIN" else 1
        best = None
        for v in vals:
            if best is None or compare(v, best) * sign > 0:
                best = v
        return best
    raise QueryError("Unsupported aggregate: %s" % func)


def _arith_num(v, op):
    if isinstance(v, bool):
        return int(v)
    if _is_num(v):
        return v
    if isinstance(v, str):
        n = _to_num(v)
        if n is not None:
            return int(n) if n == n.to_integral_value() and re.fullmatch(r"\s*[+-]?\d+\s*", v) else n
    raise QueryError("Operator '%s' requires numeric operands (got %r)" % (op, fmt_value(v)))


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt_value(a) + fmt_value(b)
    a, b = _arith_num(a, op), _arith_num(b, op)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None
    if op == "/":
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        with localcontext() as ctx:
            ctx.prec = 15
            res = Decimal(a) / Decimal(b)
        return res.normalize() if res == res.to_integral_value() else res
    # modulo, with the sign of the dividend
    if isinstance(a, int) and isinstance(b, int):
        r = abs(a) % abs(b)
        return -r if a < 0 else r
    return Decimal(a) % Decimal(b)


def _sub_runner(stmt, scope, row_mode, gset):
    """Build a function evaluating a subquery for the current outer row/group.

    Uncorrelated subqueries are evaluated once; correlated ones are cached per
    outer row."""
    state = {"fixed": None, "refs": None, "ran": False, "certain": True}
    scope.info.runners.append(state)
    cache = {}

    def run(r):
        if state["fixed"] is not None:
            return state["fixed"]
        if row_mode:
            row = r
        else:
            row = r[0] if r else (None,) * scope.width
        key = None
        if state["refs"] is not None:
            refs, holders = state["refs"]
            key = tuple(norm_key(row[i] if h == id(scope) else holders[h].ctx_row[i])
                        for h, i in refs)
            hit = cache.get(key)
            if hit is not None:
                return hit
        old = scope.ctx_row, scope.ctx_group
        scope.ctx_row = row
        scope.ctx_group = None if row_mode else set(gset or ())
        info = SubInfo()
        try:
            res = run_statement(stmt, scope.env, parent=scope, info=info, in_subquery=True)
        finally:
            scope.ctx_row, scope.ctx_group = old
        res = (res[0], res[1], info.correlated)
        state["ran"] = True
        if not info.certain():
            state["certain"] = False
            return res
        if not info.correlated:
            state["fixed"] = res
        else:
            if state["refs"] is None:
                refs = sorted(info.refs)
                state["refs"] = (refs, dict(info.holders))
                key = tuple(norm_key(row[i] if h == id(scope) else info.holders[h].ctx_row[i])
                            for h, i in refs)
            cache[key] = res
        return res
    return run


def _single_column(names, kind):
    if len(names) != 1:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "%s subquery must return exactly one column (got %d)" % (kind, len(names)))


def _is_avg_item(stmt):
    return (isinstance(stmt, Query) and len(stmt.items) == 1
            and isinstance(stmt.items[0].expr, Agg) and stmt.items[0].expr.func == "AVG")


def _compile(expr, sub, scope, row_mode, gset=None):
    if isinstance(expr, Lit):
        v = expr.value
        return lambda r: v
    if isinstance(expr, Col):
        holder, idx = scope.resolve_any(expr)
        if holder is not None:
            return lambda r: holder.ctx_row[idx]
        return lambda r: r[idx]
    if isinstance(expr, BinOp):
        lf, rf, op = sub(expr.left), sub(expr.right), expr.op
        return lambda r: arith(op, lf(r), rf(r))
    if isinstance(expr, Neg):
        g = sub(expr.arg)

        def f(r):
            v = g(r)
            return None if v is None else -_arith_num(v, "-")
        return f
    if isinstance(expr, Case):
        base = sub(expr.base) if expr.base is not None else None
        whens = [(sub(w), sub(t)) for w, t in expr.whens]
        default = sub(expr.default) if expr.default is not None else (lambda r: None)

        def f(r):
            bv = base(r) if base is not None else None
            for w, t in whens:
                if base is not None:
                    hit = sql_cmp("=", bv, w(r)) is True
                else:
                    hit = w(r) is True
                if hit:
                    return t(r)
            return default(r)
        return f
    if isinstance(expr, SubqueryExpr):
        run = _sub_runner(expr.stmt, scope, row_mode, gset)
        avg_item = _is_avg_item(expr.stmt)

        def f(r):
            names, rows, correlated = run(r)
            _single_column(names, "Scalar")
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(rows))
            if not rows:
                return None
            v = rows[0][0]
            if correlated and avg_item and isinstance(v, int) and not isinstance(v, bool):
                v = Decimal(str(v) + ".0")
            return v
        return f
    if isinstance(expr, Exists):
        run = _sub_runner(expr.stmt, scope, row_mode, gset)
        return lambda r: len(run(r)[1]) > 0
    if isinstance(expr, InSub):
        g, neg = sub(expr.arg), expr.negated
        run = _sub_runner(expr.stmt, scope, row_mode, gset)

        def f(r):
            v = g(r)
            names, rows, _ = run(r)
            _single_column(names, "IN")
            if not rows:
                return neg
            if v is None:
                return None
            saw_null = False
            for row in rows:
                res = sql_cmp("=", v, row[0])
                if res is True:
                    return not neg
                if res is None:
                    saw_null = True
            return None if saw_null else neg
        return f
    if isinstance(expr, Quant):
        g, op, is_all = sub(expr.left), expr.op, expr.is_all
        run = _sub_runner(expr.stmt, scope, row_mode, gset)

        def f(r):
            v = g(r)
            names, rows, _ = run(r)
            _single_column(names, "ALL" if is_all else "ANY")
            saw_null = False
            for row in rows:
                res = sql_cmp(op, v, row[0])
                if res is None:
                    saw_null = True
                elif res != is_all:
                    return res
            return None if saw_null else is_all
        return f
    if isinstance(expr, Cmp):
        lf, rf, op = sub(expr.left), sub(expr.right), expr.op
        return lambda r: sql_cmp(op, lf(r), rf(r))
    if isinstance(expr, Logic):
        fs = [sub(a) for a in expr.args]
        if expr.op == "AND":
            def f(r):
                res = True
                for g in fs:
                    v = g(r)
                    if v is False:
                        return False
                    if v is None:
                        res = None
                return res
        else:
            def f(r):
                res = False
                for g in fs:
                    v = g(r)
                    if v is True:
                        return True
                    if v is None:
                        res = None
                return res
        return f
    if isinstance(expr, Not):
        g = sub(expr.arg)

        def f(r):
            v = g(r)
            return None if v is None else not v
        return f
    if isinstance(expr, Like):
        g, p, neg = sub(expr.arg), sub(expr.pattern), expr.negated

        def f(r):
            v, pat = g(r), p(r)
            if v is None or pat is None:
                return None
            m = like_regex(fmt_value(pat)).fullmatch(fmt_value(v)) is not None
            return m != neg
        return f
    if isinstance(expr, IsNull):
        g, neg = sub(expr.arg), expr.negated
        return lambda r: (g(r) is None) != neg
    if isinstance(expr, InList):
        g, items, neg = sub(expr.arg), [sub(i) for i in expr.items], expr.negated

        def f(r):
            v = g(r)
            if v is None:
                return None
            saw_null = False
            for it in items:
                res = sql_cmp("=", v, it(r))
                if res is True:
                    return not neg
                if res is None:
                    saw_null = True
            return None if saw_null else neg
        return f
    if isinstance(expr, Between):
        g, lo, hi, neg = sub(expr.arg), sub(expr.low), sub(expr.high), expr.negated

        def f(r):
            v = g(r)
            a, b = sql_cmp(">=", v, lo(r)), sql_cmp("<=", v, hi(r))
            if a is False or b is False:
                res = False
            elif a is None or b is None:
                return None
            else:
                res = True
            return res != neg
        return f
    raise QueryError("Unsupported expression")


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

class WindowSlots:
    """Holds precomputed window function values, indexed by unit position."""

    def __init__(self):
        self.cur = 0
        self.values = {}

    def lookup(self, node):
        key = id(node)
        return lambda u: self.values[key][self.cur]


def collect_windows(exprs):
    nodes, seen = [], set()
    for expr in exprs:
        for e in walk(expr):
            if isinstance(e, WinFunc) and id(e) not in seen:
                seen.add(id(e))
                nodes.append(e)
    return nodes


def compute_windows(nodes, units, compile_fn, slots):
    """Evaluate every window function node over the list of units.

    Units are processed in a "current order" that each window leaves sorted by
    its own partition/order keys, so that a window without ORDER BY sees rows in
    the order established by the previous window (stable sorting)."""
    order = list(range(len(units)))
    for node in nodes:
        vals, order = compute_window(node, units, compile_fn, order)
        slots.values[id(node)] = vals


def _range_value(v):
    if isinstance(v, bool):
        return int(v)
    if _is_num(v):
        return v
    if isinstance(v, str):
        n = _to_num(v)
        if n is not None:
            return n
    raise WindowError("FRAME_ERROR", "RANGE with an offset requires a numeric ORDER BY column")


def compute_window(node, units, compile_fn, order):
    spec = node.spec
    pfns = [compile_fn(e) for e in spec.partition_by]
    ofns = [compile_fn(o.expr) for o in spec.order_by]
    dirs = [(o.desc, o.nulls_first) for o in spec.order_by]
    argf = compile_fn(node.arg) if node.arg is not None else None
    filtf = compile_fn(node.filter) if getattr(node, "filter", None) is not None else None

    pkeys = [tuple(f(u) for f in pfns) for u in units]
    okeys = [tuple(f(u) for f in ofns) for u in units]

    parts = {}
    porder = []
    for i in order:
        k = tuple(norm_key(v) for v in pkeys[i])
        p = parts.get(k)
        if p is None:
            p = parts[k] = []
            porder.append(k)
        p.append(i)
    partitions = [parts[k] for k in porder]
    if pfns:
        pcmp = make_sort_cmp([(False, None)] * len(pfns))
        partitions.sort(key=functools.cmp_to_key(lambda a, b: pcmp(pkeys[a[0]], pkeys[b[0]])))
    ocmp = make_sort_cmp(dirs)

    result = [None] * len(units)
    new_order = []
    for idxs in partitions:
        if ofns:
            idxs.sort(key=functools.cmp_to_key(lambda a, b: ocmp(okeys[a], okeys[b])))
        new_order.extend(idxs)
        m = len(idxs)
        # peer groups
        group_of = [0] * m
        g = 0
        for p in range(1, m):
            if ofns and ocmp(okeys[idxs[p]], okeys[idxs[p - 1]]) != 0:
                g += 1
            group_of[p] = g
        peer_start = [0] * m
        peer_end = [0] * m
        p = 0
        while p < m:
            q = p
            while q + 1 < m and group_of[q + 1] == group_of[p]:
                q += 1
            for r in range(p, q + 1):
                peer_start[r] = p
                peer_end[r] = q
            p = q + 1

        if node.func in RANKING:
            for p in range(m):
                if node.func == "ROW_NUMBER":
                    v = p + 1
                elif node.func == "RANK":
                    v = peer_start[p] + 1
                else:
                    v = group_of[p] + 1
                result[idxs[p]] = v
            continue

        vals = [argf(units[i]) if argf is not None else 1 for i in idxs]
        if filtf is not None:
            vals = [v if filtf(units[i]) is True else None for v, i in zip(vals, idxs)]
        bounds = _frame_bounds(spec, idxs, okeys, peer_start, peer_end)
        _aggregate_frames(node, vals, bounds, idxs, result)
    return result, new_order


def _frame_bounds(spec, idxs, okeys, peer_start, peer_end):
    m = len(idxs)
    if spec.frame is None:
        mode, start, end = "RANGE", ("UP", None), ("CR", None)
    else:
        mode, start, end = spec.frame

    svals = None
    if mode == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
        desc = spec.order_by[0].desc
        raw = [okeys[i][0] for i in idxs]
        nn = [j for j in range(m) if raw[j] is not None]
        a = nn[0] if nn else 0
        b = nn[-1] + 1 if nn else 0
        svals = []
        for j in range(a, b):
            v = _range_value(raw[j])
            svals.append(-v if desc else v)


    out = []
    for p in range(m):
        if mode == "ROWS":
            lo = {"UP": 0, "CR": p}.get(start[0])
            if lo is None:
                lo = p - start[1] if start[0] == "P" else p + start[1]
            hi = {"UF": m - 1, "CR": p}.get(end[0])
            if hi is None:
                hi = p - end[1] if end[0] == "P" else p + end[1]
        else:
            null_row = svals is not None and not (a <= p < b)
            if start[0] == "UP":
                lo = 0
            elif start[0] == "CR" or null_row:
                lo = peer_start[p]
            else:
                t = svals[p - a] + (-start[1] if start[0] == "P" else start[1])
                lo = a + bisect.bisect_left(svals, t)
            if end[0] == "UF":
                hi = m - 1
            elif end[0] == "CR" or null_row:
                hi = peer_end[p]
            else:
                t = svals[p - a] + (-end[1] if end[0] == "P" else end[1])
                hi = a + bisect.bisect_right(svals, t) - 1
        out.append((max(lo, 0), min(hi, m - 1)))
    return out


def _aggregate_frames(node, vals, bounds, idxs, result):
    func, distinct = node.func, node.distinct
    incremental = not distinct and all(lo == 0 for lo, _ in bounds)
    if incremental:
        his = [hi for _, hi in bounds]
        incremental = all(his[i] <= his[i + 1] for i in range(len(his) - 1))
    if incremental:
        count, total, best = 0, 0, None
        sign = -1 if func == "MIN" else 1
        ptr = 0
        for p, (lo, hi) in enumerate(bounds):
            while ptr <= hi:
                v = vals[ptr]
                ptr += 1
                if v is None:
                    continue
                count += 1
                if func in ("SUM", "AVG"):
                    total += _agg_num(v, func)
                elif func in ("MIN", "MAX"):
                    if best is None or compare(v, best) * sign > 0:
                        best = v
            if func == "COUNT":
                res = count
            elif func == "SUM":
                res = _tidy_decimal(total) if count else None
            elif func == "AVG":
                res = _finish_avg(total, count)
            else:
                res = best
            result[idxs[p]] = res
        return
    cache = {}
    for p, (lo, hi) in enumerate(bounds):
        key = (lo, hi)
        if key not in cache:
            frame = [v for v in vals[lo:hi + 1] if v is not None] if lo <= hi else []
            if distinct:
                seen, uniq = set(), []
                for v in frame:
                    k = norm_key(v)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(v)
                frame = uniq
            cache[key] = aggregate_values(func, frame)
        result[idxs[p]] = cache[key]


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


class Env:
    """Name resolution environment: data tables plus CTEs in scope."""

    def __init__(self, tables, ctes=None, has_with=False, sub_aliases=()):
        self.tables = tables
        self.ctes = ctes or {}
        self.has_with = has_with
        self.sub_aliases = set(sub_aliases)

    def child(self, ctes):
        merged = dict(self.ctes)
        merged.update(ctes)
        return Env(self.tables, merged, True, self.sub_aliases)


class CTEEntry:
    def __init__(self, cte, recursive_self):
        self.cte = cte
        self.recursive_self = recursive_self
        self.env = None  # set after the WITH environment is built
        self.state = None
        self.table = None

    def get(self):
        if self.state == "done":
            return self.table
        if self.state == "running":
            raise CTEError("CYCLIC_REFERENCE", "CTE '%s' references itself" % self.cte.name)
        self.state = "running"
        try:
            if self.recursive_self:
                names, rows = eval_recursive_cte(self.cte, self.env)
            else:
                names, rows = run_statement(self.cte.stmt, self.env)
                names = _cte_names(self.cte, names)
        finally:
            if self.state == "running":
                self.state = None
        self.table = MemTable(self.cte.name, names, rows)
        self.state = "done"
        return self.table


class FixedEntry:
    def __init__(self, table):
        self.table = table

    def get(self):
        return self.table


def _cte_names(cte, names):
    if cte.columns is None:
        return names
    if len(cte.columns) != len(names):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "CTE '%s' has %d columns but its column list names %d"
                       % (cte.name, len(names), len(cte.columns)))
    return list(cte.columns)


def build_with_env(with_, env):
    names = {c.name.lower() for c in with_.ctes}
    deps = {}
    entries = {}
    shadow = set()
    for c in with_.ctes:
        key = c.name.lower()
        refs = stmt_table_refs(c.stmt) & names
        self_ref = key in refs
        if self_ref and not with_.recursive:
            if key in env.ctes or key in env.tables:
                # refers to the outer table / CTE of the same name
                shadow.add(key)
                self_ref = False
            else:
                raise CTEError("CYCLIC_REFERENCE",
                               "CTE '%s' references itself; use WITH RECURSIVE" % c.name)
        refs.discard(key)
        deps[key] = refs
        entries[key] = CTEEntry(c, self_ref)
    # detect cycles between distinct CTEs
    color = {}

    def visit(k, path):
        color[k] = 1
        for d in deps[k]:
            if color.get(d) == 1:
                raise CTEError("CYCLIC_REFERENCE", "Cyclic reference between CTEs: %s"
                               % " -> ".join(path + [d]))
            if color.get(d) is None:
                visit(d, path + [d])
        color[k] = 2

    for c in with_.ctes:
        if color.get(c.name.lower()) is None:
            visit(c.name.lower(), [c.name.lower()])
    new_env = env.child(entries)
    for key, e in entries.items():
        if key in shadow:
            # non-recursive CTE reading from the outer table / CTE it shadows
            outer = dict(new_env.ctes)
            if key in env.ctes:
                outer[key] = env.ctes[key]
            else:
                outer.pop(key, None)
            e.env = Env(env.tables, outer, True, env.sub_aliases)
        else:
            e.env = new_env
    return new_env


def _dedupe(rows, seen=None):
    seen = set() if seen is None else seen
    out = []
    for r in rows:
        k = tuple(norm_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def eval_recursive_cte(cte, env):
    stmt = cte.stmt
    key = cte.name.lower()
    if not isinstance(stmt, Compound):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE '%s' must have the form anchor UNION [ALL] recursive_member"
                       % cte.name)
    parts = stmt.parts
    k = 0
    while k < len(parts) and key not in stmt_table_refs(parts[k][1]):
        k += 1
    if k == 0:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE '%s' must start with a non-recursive anchor member" % cte.name)
    for op, q in parts[k:]:
        if key not in stmt_table_refs(q):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "Non-recursive member after recursive member in CTE '%s'" % cte.name)
        if op not in ("UNION", "UNION ALL"):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "Recursive CTE '%s' must use UNION or UNION ALL" % cte.name)
    if k == len(parts):
        raise CTEError("INVALID_CTE_SYNTAX", "Recursive CTE '%s' has no recursive member" % cte.name)
    if k == 1:
        anchor = parts[0][1]
    else:
        anchor = Compound(parts[:k])
    names, rows = run_statement(anchor, env)
    names = _cte_names(cte, names)
    width = len(names)
    distinct = parts[k][0] == "UNION"
    seen = set()
    if distinct:
        rows = _dedupe(rows, seen)
    total = list(rows)
    working = rows
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH:
            raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE '%s' exceeded the maximum recursion depth of %d"
                           % (cte.name, MAX_RECURSION_DEPTH))
        env2 = env.child({key: FixedEntry(MemTable(cte.name, names, working))})
        new = []
        for op, q in parts[k:]:
            n2, r2 = run_statement(q, env2)
            if len(n2) != width:
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Recursive member of CTE '%s' returns %d columns, expected %d"
                               % (cte.name, len(n2), width))
            new.extend(r2)
        if distinct:
            new = _dedupe(new, seen)
        total.extend(new)
        if len(total) > MAX_RECURSIVE_ROWS:
            raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE '%s' produced too many rows" % cte.name)
        working = new
    return names, total


def run_statement(stmt, env, parent=None, info=None, in_subquery=False, forbidden=None):
    if stmt.with_ is not None:
        env = build_with_env(stmt.with_, env)
    if isinstance(stmt, Compound):
        return run_compound(stmt, env, parent, info, in_subquery, forbidden)
    return execute(stmt, env, parent, info, in_subquery, forbidden)


def run_compound(stmt, env, parent, info, in_subquery, forbidden):
    names, rows = None, None
    for op, q in stmt.parts:
        n2, r2 = execute(q, env, parent, info, in_subquery, forbidden)
        if names is None:
            names, rows = n2, list(r2)
            continue
        if len(n2) != len(names):
            raise QueryError("Each %s query must have the same number of columns (%d vs %d)"
                             % (op.split()[0], len(names), len(n2)))
        if op == "UNION ALL":
            rows.extend(r2)
        elif op == "UNION":
            rows = _dedupe(rows + list(r2))
        elif op in ("INTERSECT", "INTERSECT ALL"):
            other = {tuple(norm_key(v) for v in r) for r in r2}
            rows = [r for r in rows if tuple(norm_key(v) for v in r) in other]
            if op == "INTERSECT":
                rows = _dedupe(rows)
        else:  # EXCEPT
            other = {tuple(norm_key(v) for v in r) for r in r2}
            rows = [r for r in rows if tuple(norm_key(v) for v in r) not in other]
            if op == "EXCEPT":
                rows = _dedupe(rows)
    if stmt.order_by:
        keys = []
        for o in stmt.order_by:
            e = o.expr
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if not 1 <= e.value <= len(names):
                    raise QueryError("ORDER BY position %d is out of range" % e.value)
                keys.append(e.value - 1)
                continue
            if isinstance(e, Col):
                hits = [i for i, n in enumerate(names) if n.lower() == e.name.lower()]
                if hits:
                    keys.append(hits[0])
                    continue
            raise QueryError("ORDER BY of a compound query must reference output columns")
        cmpf = make_sort_cmp([(o.desc, o.nulls_first) for o in stmt.order_by])
        rows.sort(key=functools.cmp_to_key(
            lambda a, b: cmpf(tuple(a[i] for i in keys), tuple(b[i] for i in keys))))
    if stmt.offset:
        rows = rows[stmt.offset:]
    if stmt.limit is not None:
        rows = rows[:stmt.limit]
    return names, rows


def get_table(env, ref, scope=None, forbidden=None):
    if ref.subquery is not None:
        parent = scope.parent if scope is not None else None
        info = scope.info if scope is not None else None
        in_sub = True
        names, rows = run_statement(ref.subquery, env, parent=parent, info=info,
                                    in_subquery=in_sub, forbidden=forbidden)
        if ref.columns is not None:
            if len(ref.columns) != len(names):
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table %s has %d columns but %d column aliases"
                                    % (ref.alias, len(names), len(ref.columns)))
            names = ref.columns
        t = MemTable(ref.alias, names, rows)
        t.derived = True
        return t
    key = ref.name.lower()
    if "." not in key and key in env.ctes:
        return env.ctes[key].get()
    tables = env.tables
    t = tables.get(key)
    if t is None:
        alt = key.replace(".", "_")
        t = tables.get(alt)
    if t is None:
        if env.has_with:
            raise CTEError("CTE_NOT_FOUND", "Unknown table or CTE: %s" % ref.name)
        raise QueryError("Unknown table: %s" % ref.name)
    t.load()
    return t


def _split_and(expr):
    if isinstance(expr, Logic) and expr.op == "AND":
        out = []
        for a in expr.args:
            out.extend(_split_and(a))
        return out
    return [expr]


def _cols_in(expr):
    return [e for e in walk(expr) if isinstance(e, Col)]


def do_join(left_rows, left_width, right_rows, right_width, kind, on, scope):
    null_left = (None,) * left_width
    null_right = (None,) * right_width
    if on is None:
        return [l + r for l in left_rows for r in right_rows]
    cond = compile_row(on, scope, "JOIN ON")

    # try to extract equi-join keys for a hash join
    left_keys, right_keys = [], []
    hashable = True
    for part in _split_and(on):
        if not (isinstance(part, Cmp) and part.op == "="):
            hashable = False
            break
        sides = []
        for side in (part.left, part.right):
            cols = _cols_in(side)
            if not cols or not isinstance(side, Col):
                sides.append(None)
                continue
            holder, idx = scope.resolve_any(side)
            sides.append(idx if holder is None else None)
        if None in sides:
            hashable = False
            break
        a, b = sides
        if a < left_width <= b:
            left_keys.append(a)
            right_keys.append(b - left_width)
        elif b < left_width <= a:
            left_keys.append(b)
            right_keys.append(a - left_width)
        else:
            hashable = False
            break

    result = []
    if hashable and left_keys:
        def keyof(row, idxs):
            vals = []
            for i in idxs:
                v = row[i]
                if v is None:
                    return None
                vals.append(join_key(v))
            return tuple(vals)

        if kind == "RIGHT":
            index = {}
            for li, l in enumerate(left_rows):
                k = keyof(l, left_keys)
                if k is not None:
                    index.setdefault(k, []).append(l)
            for r in right_rows:
                k = keyof(r, right_keys)
                matches = index.get(k, []) if k is not None else []
                if matches:
                    for l in matches:
                        result.append(l + r)
                else:
                    result.append(null_left + r)
            return result
        index = {}
        for ri, r in enumerate(right_rows):
            k = keyof(r, right_keys)
            if k is not None:
                index.setdefault(k, []).append((ri, r))
        matched_right = set()
        for l in left_rows:
            k = keyof(l, left_keys)
            matches = index.get(k, []) if k is not None else []
            if matches:
                for ri, r in matches:
                    result.append(l + r)
                    matched_right.add(ri)
            elif kind in ("LEFT", "FULL"):
                result.append(l + null_right)
        if kind == "FULL":
            for ri, r in enumerate(right_rows):
                if ri not in matched_right:
                    result.append(null_left + r)
        return result

    # nested-loop join
    if kind == "RIGHT":
        for r in right_rows:
            found = False
            for l in left_rows:
                if cond(l + r) is True:
                    result.append(l + r)
                    found = True
            if not found:
                result.append(null_left + r)
        return result
    matched_right = set()
    for l in left_rows:
        found = False
        for ri, r in enumerate(right_rows):
            if cond(l + r) is True:
                result.append(l + r)
                matched_right.add(ri)
                found = True
        if not found and kind in ("LEFT", "FULL"):
            result.append(l + null_right)
    if kind == "FULL":
        for ri, r in enumerate(right_rows):
            if ri not in matched_right:
                result.append(null_left + r)
    return result


def make_sort_cmp(directions):
    """directions: list of (desc, nulls_first)."""
    def cmp(a, b):
        for (desc, nulls_first), x, y in zip(directions, a, b):
            if x is None and y is None:
                continue
            if x is None or y is None:
                nf = False if nulls_first is None else nulls_first
                if x is None:
                    return -1 if nf else 1
                return 1 if nf else -1
            c = compare(x, y)
            if c:
                return -c if desc else c
        return 0
    return cmp


def execute(query, env, parent=None, info=None, in_subquery=False, forbidden=None):
    if isinstance(env, dict):
        env = Env(env)
    scope = Scope(env, parent, info, in_subquery, forbidden)
    from_names = set()
    for r in ([query.table] if query.table is not None else []) + [j.table for j in query.joins]:
        from_names.add((r.alias or r.name).lower())
        from_names.add(r.name.lower().split(".")[-1])
    if query.table is None:
        rows = [()]
    else:
        base = get_table(env, query.table, scope, from_names)
        scope.add(query.table.alias, base)
        rows = list(base.rows)

    for j in query.joins:
        t = get_table(env, j.table, scope, from_names)
        left_width = scope.width
        scope.add(j.table.alias, t)
        rows = do_join(rows, left_width, t.rows, len(t.columns), j.kind, j.on, scope)

    if query.where is not None:
        pred = compile_row(query.where, scope, "WHERE")
        rows = [r for r in rows if pred(r) is True]

    # Expand select list
    out_exprs = []  # list of (expr, name)
    for item in query.items:
        if isinstance(item.expr, Star):
            bindings = scope.bindings
            if item.expr.qualifier is not None:
                bindings = [b for b in scope.bindings if b.matches(item.expr.qualifier)]
                if not bindings:
                    raise QueryError("Unknown table or alias: %s" % item.expr.qualifier)
            for b in bindings:
                for i, c in enumerate(b.table.columns):
                    out_exprs.append((Col(None, c), c, b.offset + i))
        else:
            if item.alias is not None:
                name = item.alias
            elif isinstance(item.expr, Col):
                name = item.expr.name
            else:
                name = item.text
            out_exprs.append((item.expr, name, None))

    out_names = [n for _, n, _ in out_exprs]

    def idx_expr(i):
        return lambda r: r[i]

    is_grouped = bool(query.group_by) or query.having is not None or any(
        e is not None and not isinstance(e, Col) and contains_agg(e) for e, _, _ in out_exprs
    ) or any(contains_agg(o.expr) for o in query.order_by)

    # ORDER BY: map to output column index or expression
    def order_target(o):
        e = o.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if 1 <= e.value <= len(out_names):
                return ("out", e.value - 1)
            raise QueryError("ORDER BY position %d is out of range" % e.value)
        if isinstance(e, Col) and e.qualifier is None:
            hits = [i for i, n in enumerate(out_names) if n.lower() == e.name.lower()]
            if len(hits) == 1:
                return ("out", hits[0])
        return ("expr", e)

    order_targets = [order_target(o) for o in query.order_by]
    directions = [(o.desc, o.nulls_first) for o in query.order_by]

    win_nodes = collect_windows([e for e, _, d in out_exprs if d is None]
                                + [t for kind, t in order_targets if kind == "expr"])
    win_slots = WindowSlots()

    results = []  # list of (output_tuple, sort_key_tuple)
    if is_grouped:
        group_idx = []
        for g in query.group_by:
            if contains_window(g):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in GROUP BY")
            if contains_agg(g):
                raise QueryError("Aggregate functions are not allowed in GROUP BY")
            if not isinstance(g, Col):
                raise QueryError("GROUP BY supports column references only")
            try:
                group_idx.append(scope.resolve(g))
            except QueryError:
                # allow grouping by a select alias that refers to a column
                hits = [ex for ex, n, _ in out_exprs if g.qualifier is None and n.lower() == g.name.lower()
                        and isinstance(ex, Col)]
                if len(hits) != 1:
                    raise
                group_idx.append(scope.resolve(hits[0]))
        gset = set(group_idx)
        sel_fns = []
        for e, name, direct in out_exprs:
            if direct is not None:
                if direct not in gset:
                    raise QueryError("Column %s must appear in the GROUP BY clause or be used in an aggregate function"
                                     % name)
                sel_fns.append((lambda i: (lambda rows: rows[0][i] if rows else None))(direct))
            else:
                sel_fns.append(compile_group(e, scope, gset, "SELECT", win_slots))
        having = compile_group(query.having, scope, gset, "HAVING") if query.having is not None else None
        ord_fns = []
        for kind, t in order_targets:
            if kind == "out":
                ord_fns.append(("out", t))
            else:
                ord_fns.append(("fn", compile_group(t, scope, gset, "ORDER BY", win_slots)))

        groups = {}
        order = []
        if query.group_by:
            for r in rows:
                k = tuple(norm_key(r[i]) for i in group_idx)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order.append(k)
                g.append(r)
            group_list = [groups[k] for k in order]
            if not query.order_by:
                cmpf = make_sort_cmp([(False, None)] * len(group_idx))
                group_list.sort(key=functools.cmp_to_key(
                    lambda a, b: cmpf(tuple(a[0][i] for i in group_idx), tuple(b[0][i] for i in group_idx))))
        else:
            group_list = [rows]
        if having is not None:
            group_list = [g for g in group_list if having(g) is True]
        if win_nodes:
            compute_windows(win_nodes, group_list,
                            lambda e: compile_group(e, scope, gset, "window specification"), win_slots)
        for gi, g in enumerate(group_list):
            win_slots.cur = gi
            out = tuple(f(g) for f in sel_fns)
            key = tuple(out[t] if kind == "out" else t(g) for kind, t in ord_fns)
            results.append((out, key))
    else:
        sel_fns = []
        for e, name, direct in out_exprs:
            if direct is not None:
                sel_fns.append(idx_expr(direct))
            else:
                sel_fns.append(compile_row(e, scope, "SELECT", win_slots))
        ord_fns = []
        for kind, t in order_targets:
            if kind == "out":
                ord_fns.append(("out", t))
            else:
                ord_fns.append(("fn", compile_row(t, scope, "ORDER BY", win_slots)))
        if win_nodes:
            compute_windows(win_nodes, rows,
                            lambda e: compile_row(e, scope, "window specification"), win_slots)
        for ri, r in enumerate(rows):
            win_slots.cur = ri
            out = tuple(f(r) for f in sel_fns)
            key = tuple(out[t] if kind == "out" else t(r) for kind, t in ord_fns)
            results.append((out, key))

    if query.distinct:
        seen = set()
        deduped = []
        for out, key in results:
            k = tuple(norm_key(v) for v in out)
            if k not in seen:
                seen.add(k)
                deduped.append((out, key))
        results = deduped

    if query.order_by:
        cmpf = make_sort_cmp(directions)
        results.sort(key=functools.cmp_to_key(lambda a, b: cmpf(a[1], b[1])))

    out_rows = [o for o, _ in results]
    if query.offset:
        out_rows = out_rows[query.offset:]
    if query.limit is not None:
        out_rows = out_rows[:query.limit]
    return out_names, out_rows


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def cell(v):
        s = "NULL" if v is None else fmt_value(v)
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    header = [n.replace("|", "\\|") for n in names]
    body = [[cell(v) for v in r] for r in rows]
    widths = [max(1, len(h)) for h in header]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Merge files matching a glob into one table: <table>=<glob>")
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
        for spec in args.sharded:
            t = sharded_table(spec)
            tables[t.name.lower()] = t
        names, rows = run_statement(query, Env(tables, sub_aliases=parser.sub_aliases))
        print(to_markdown(names, rows))
        if args.out:
            try:
                write_csv(args.out, names, rows)
            except OSError as e:
                raise QueryError("Could not write output file: %s" % e)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return e.exit_code
    except RecursionError:
        print("Error: query is too deeply nested", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
