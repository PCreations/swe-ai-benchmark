#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files.

Supported formats: CSV, TSV, JSON, JSONL and Parquet, optionally gz/bz2 compressed.

Usage:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
                          [--sharded <table>=<glob> ...]
"""
from __future__ import annotations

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
from decimal import Context, Decimal, InvalidOperation, localcontext
from pathlib import Path


class QueryError(Exception):
    """Any user-facing error (bad query, missing table, invalid data...)."""

    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group: INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR."""

    exit_code = 3

    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group: INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND,
    CYCLIC_REFERENCE."""

    exit_code = 4

    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group: SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE,
    CORRELATED_SUBQUERY_ERROR."""

    exit_code = 5

    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "CROSS",
    "UNION", "IN", "EXISTS",
}
AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><=|>=|!=|<>|=|<|>|\(|\)|,|\.|\*|;|\+|-|/|%)
    """,
    re.VERBOSE | re.DOTALL,
)


class Token:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # 'kw', 'ident', 'string', 'number', 'op', 'eof'
        self.value = value
        self.pos = pos


def tokenize(text: str) -> list[Token]:
    tokens = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise QueryError(f"Unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        raw = m.group(kind)
        if kind == "string":
            tokens.append(Token("string", raw[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            if raw[0] == '"':
                tokens.append(Token("ident", raw[1:-1].replace('""', '"'), pos))
            else:
                tokens.append(Token("ident", raw[1:-1], pos))
        elif kind == "number":
            tokens.append(Token("number", raw, pos))
        elif kind == "ident":
            up = raw.upper()
            if up in KEYWORDS:
                tokens.append(Token("kw", up, pos))
            else:
                tokens.append(Token("ident", raw, pos))
        elif kind == "op":
            tokens.append(Token("op", "!=" if raw == "<>" else raw, pos))
        pos = m.end()
    tokens.append(Token("eof", None, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node:
    pass


class Col(Node):
    def __init__(self, parts):
        self.parts = parts
        self.index = None  # resolved column position in the joined row
        self.name = parts[-1]

    def text(self):
        return ".".join(self.parts)


class Lit(Node):
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        return str(self.value)


class Agg(Node):
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # upper-case
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter  # optional FILTER (WHERE ...) condition

    def text(self):
        inner = "*" if self.arg is None else self.arg.text()
        if self.distinct:
            inner = "DISTINCT " + inner
        return f"{self.func}({inner})" + filter_text(self.filter)


def filter_text(cond):
    return "" if cond is None else f" FILTER (WHERE {cond.text()})"


class Window(Node):
    """A window function call: func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, distinct, partition, order, frame, frame_text,
                 filter=None):
        self.func = func  # upper-case
        self.arg = arg  # None for COUNT(*) and ranking functions
        self.distinct = distinct
        self.filter = filter
        self.partition = partition  # list of expressions
        self.order = order  # list of OrderItem
        self.frame = frame  # (mode, (start_kind, n), (end_kind, n))
        self.frame_text = frame_text
        self.index = None  # position of the computed value in the extended row

    def text(self):
        if self.func in RANK_FUNCS:
            inner = ""
        else:
            inner = "*" if self.arg is None else self.arg.text()
            if self.distinct:
                inner = "DISTINCT " + inner
        spec = []
        if self.partition:
            spec.append("PARTITION BY " + ", ".join(e.text() for e in self.partition))
        if self.order:
            spec.append("ORDER BY " + ", ".join(
                o.expr.text() + (" DESC" if o.desc else "") for o in self.order))
        if self.frame_text:
            spec.append(self.frame_text)
        return f"{self.func}({inner}){filter_text(self.filter)} OVER ({' '.join(spec)})"


class BinOp(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def text(self):
        return f"{self.left.text()} {self.op} {self.right.text()}"


class Neg(Node):
    def __init__(self, operand):
        self.operand = operand

    def text(self):
        return f"-{self.operand.text()}"


class Not(Node):
    def __init__(self, operand):
        self.operand = operand

    def text(self):
        return f"NOT {self.operand.text()}"


class Like(Node):
    def __init__(self, operand, pattern, negate):
        self.operand = operand
        self.pattern = pattern
        self.negate = negate

    def text(self):
        op = "NOT LIKE" if self.negate else "LIKE"
        return f"{self.operand.text()} {op} {self.pattern.text()}"


class IsNull(Node):
    def __init__(self, operand, negate):
        self.operand = operand
        self.negate = negate

    def text(self):
        return f"{self.operand.text()} IS {'NOT ' if self.negate else ''}NULL"


class Star(Node):
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class OuterRef(Node):
    """A column of an enclosing query, referenced from a correlated subquery."""

    def __init__(self, col, depth, index):
        self.col = col
        self.name = col.name
        self.depth = depth  # 1 = immediately enclosing query
        self.index = index

    def text(self):
        return self.col.text()


class InList(Node):
    def __init__(self, operand, items, negate):
        self.operand = operand
        self.items = items
        self.negate = negate

    def text(self):
        op = "NOT IN" if self.negate else "IN"
        return f"{self.operand.text()} {op} ({', '.join(i.text() for i in self.items)})"


class SubqueryNode(Node):
    """Base class for expressions that run a nested query."""

    def __init__(self, query, source):
        self.query = query
        self.source = source  # original SQL text of the subquery
        self.scope = None  # scope of the enclosing query (set during resolution)
        self.correlated = False
        self.deps: set = set()  # (levels up, column index) of referenced outer columns
        self.cache = None  # (catalog, result) for uncorrelated subqueries
        self.memo = None  # (catalog, {outer values: result}) for correlated ones


class ScalarSubquery(SubqueryNode):
    def text(self):
        return f"({self.source})"


class Exists(SubqueryNode):
    def text(self):
        return f"EXISTS ({self.source})"


class InSubquery(SubqueryNode):
    def __init__(self, operand, query, source, negate):
        super().__init__(query, source)
        self.operand = operand
        self.negate = negate

    def text(self):
        op = "NOT IN" if self.negate else "IN"
        return f"{self.operand.text()} {op} ({self.source})"


def children(node):
    if isinstance(node, BinOp):
        return [node.left, node.right]
    if isinstance(node, (Neg, Not, IsNull)):
        return [node.operand]
    if isinstance(node, Like):
        return [node.operand, node.pattern]
    if isinstance(node, Agg):
        out = [node.arg] if node.arg is not None else []
        return out + ([node.filter] if node.filter is not None else [])
    if isinstance(node, Window):
        out = [node.arg] if node.arg is not None else []
        if node.filter is not None:
            out.append(node.filter)
        return out + list(node.partition) + [o.expr for o in node.order]
    if isinstance(node, InList):
        return [node.operand] + list(node.items)
    if isinstance(node, InSubquery):
        return [node.operand]
    return []


def walk(node, inside_agg=False):
    """Yield (node, inside_agg) pairs for the whole tree."""
    yield node, inside_agg
    child_in = inside_agg or isinstance(node, Agg)
    for c in children(node):
        yield from walk(c, child_in)


def contains_agg(node):
    return any(isinstance(n, Agg) for n, _ in walk(node))


def contains_window(node):
    return any(isinstance(n, Window) for n, _ in walk(node))


def find_windows(node, out):
    """Append the distinct Window nodes of an expression to `out`."""
    for n, _ in walk(node):
        if isinstance(n, Window) and all(n is not w for w in out):
            out.append(n)
    return out


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # statement for a derived table


class Join:
    def __init__(self, kind, table, condition):
        self.kind = kind  # INNER / LEFT / RIGHT / FULL / CROSS
        self.table = table
        self.condition = condition


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class OrderItem:
    def __init__(self, expr, desc):
        self.expr = expr
        self.desc = desc


class Query:
    def __init__(self):
        self.distinct = False
        self.items: list[SelectItem] = []
        self.table: TableRef | None = None
        self.joins: list[Join] = []
        self.where = None
        self.group_by: list[Node] = []
        self.having = None
        self.order_by: list[OrderItem] = []
        self.limit = None
        self.offset = None
        self.ctes: list[CTE] = []
        self.recursive = False


class Compound:
    """SELECT ... UNION [ALL] SELECT ... [ORDER BY ...] [LIMIT ...]."""

    def __init__(self, members, ops):
        self.members: list[Query] = members
        self.ops: list[str] = ops  # 'UNION' or 'UNION ALL', len(members) - 1
        self.order_by: list[OrderItem] = []
        self.limit = None
        self.offset = None
        self.ctes: list[CTE] = []
        self.recursive = False


class CTE:
    def __init__(self, name, columns, body):
        self.name = name
        self.columns = columns  # optional list of column names
        self.body = body  # Query or Compound


def statement_parts(stmt):
    """Yield every expression and table reference of a statement, recursively
    including nested subqueries and CTE bodies (used for dependency analysis)."""
    for cte in stmt.ctes:
        yield from statement_parts(cte.body)
    if isinstance(stmt, Compound):
        for m in stmt.members:
            yield from statement_parts(m)
        return
    exprs = [it.expr for it in stmt.items if not isinstance(it.expr, Star)]
    refs = ([stmt.table] if stmt.table is not None else []) + [j.table for j in stmt.joins]
    exprs += [j.condition for j in stmt.joins if j.condition is not None]
    exprs += [e for e in (stmt.where, stmt.having) if e is not None]
    exprs += list(stmt.group_by) + [o.expr for o in stmt.order_by]
    for ref in refs:
        yield ref
        if ref.subquery is not None:
            yield from statement_parts(ref.subquery)
    for e in exprs:
        for n, _ in walk(e):
            yield n
            if isinstance(n, SubqueryNode):
                yield from statement_parts(n.query)


def referenced_tables(stmt):
    return {p.name.lower() for p in statement_parts(stmt)
            if isinstance(p, TableRef) and p.subquery is None}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, text):
        self.text = text
        self.tokens = tokenize(text)
        self.i = 0

    @property
    def tok(self):
        return self.tokens[self.i]

    def peek(self, k=1):
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def advance(self):
        t = self.tokens[self.i]
        if t.kind != "eof":
            self.i += 1
        return t

    def is_kw(self, *names):
        return self.tok.kind == "kw" and self.tok.value in names

    def is_op(self, *ops):
        return self.tok.kind == "op" and self.tok.value in ops

    def accept_kw(self, *names):
        return self.advance() if self.is_kw(*names) else None

    def accept_op(self, *ops):
        return self.advance() if self.is_op(*ops) else None

    def expect_kw(self, name):
        if not self.is_kw(name):
            self.error(f"expected {name}")
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error(f"expected '{op}'")
        return self.advance()

    def error(self, msg):
        t = self.tok
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError(f"Syntax error: {msg} (found {found} at position {t.pos})")

    def expect_ident(self):
        if self.tok.kind != "ident":
            self.error("expected identifier")
        return self.advance().value

    # -- grammar ------------------------------------------------------------
    def parse(self):
        stmt = self.parse_statement()
        while self.accept_op(";"):
            pass
        if self.tok.kind != "eof":
            self.error("unexpected trailing input")
        return stmt

    def cte_error(self, msg):
        t = self.tok
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise CteError("INVALID_CTE_SYNTAX", f"{msg} (found {found} at position {t.pos})")

    def starts_query(self):
        return self.is_kw("SELECT") or (self.is_word("WITH") and self.tok.kind == "ident")

    def parse_statement(self):
        """[WITH ...] select [UNION [ALL] select ...] [ORDER BY] [LIMIT] [OFFSET]."""
        ctes, recursive = [], False
        if self.is_word("WITH") and self.tok.kind == "ident":
            self.advance()
            recursive = bool(self.accept_word("RECURSIVE"))
            ctes.append(self.parse_cte())
            while self.accept_op(","):
                ctes.append(self.parse_cte())
            if not self.is_kw("SELECT"):
                self.cte_error("expected SELECT after WITH clause")
        members, ops = [self.parse_select_core()], []
        while self.accept_kw("UNION"):
            ops.append("UNION ALL" if self.accept_word("ALL") else "UNION")
            if self.accept_op("("):
                members.append(self.parse_select_core())
                self.expect_op(")")
            else:
                members.append(self.parse_select_core())
        stmt = members[0] if len(members) == 1 else Compound(members, ops)
        self.parse_order_limit(stmt)
        stmt.ctes, stmt.recursive = ctes, recursive
        return stmt

    def parse_cte(self):
        if self.tok.kind != "ident":
            self.cte_error("expected CTE name")
        name = self.advance().value
        columns = None
        if self.accept_op("("):
            columns = []
            while True:
                if self.tok.kind != "ident":
                    self.cte_error("expected column name in CTE column list")
                columns.append(self.advance().value)
                if self.accept_op(")"):
                    break
                if not self.accept_op(","):
                    self.cte_error("expected ',' or ')' in CTE column list")
        if not self.accept_kw("AS"):
            self.cte_error(f"expected AS after CTE name {name!r}")
        if not self.accept_op("("):
            self.cte_error(f"expected '(' before the body of CTE {name!r}")
        if not self.starts_query():
            self.cte_error(f"expected SELECT in the body of CTE {name!r}")
        body = self.parse_statement()
        if not self.accept_op(")"):
            self.cte_error(f"expected ')' after the body of CTE {name!r}")
        return CTE(name, columns, body)

    def parse_subquery_body(self):
        """Parse a parenthesised query whose '(' was already consumed."""
        start = self.tok.pos
        stmt = self.parse_statement()
        end = self.tok.pos
        self.expect_op(")")
        return stmt, self.text[start:end].strip()

    def parse_order_limit(self, q):
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.accept_op(","):
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int("OFFSET")

    def parse_select_core(self) -> Query:
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items = [self.parse_select_item()]
        while self.accept_op(","):
            q.items.append(self.parse_select_item())
        if not self.accept_kw("FROM"):
            if self.is_kw("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS"):
                self.error("expected FROM")
            self.parse_where_group(q)
            return q
        q.table = self.parse_table_ref()
        while True:
            if self.accept_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "CROSS"):
                kind = self.advance().value
                if kind in ("LEFT", "RIGHT", "FULL"):
                    self.accept_kw("OUTER")
                self.expect_kw("JOIN")
            else:
                break
            table = self.parse_table_ref()
            cond = None
            if kind != "CROSS":
                self.expect_kw("ON")
                cond = self.parse_expr()
            q.joins.append(Join(kind, table, cond))
        self.parse_where_group(q)
        return q

    def parse_where_group(self, q):
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_expr())
            while self.accept_op(","):
                q.group_by.append(self.parse_expr())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()

    def parse_nonneg_int(self, what):
        t = self.tok
        if t.kind != "number" or not t.value.isdigit():
            self.error(f"{what} requires a non-negative integer")
        self.advance()
        return int(t.value)

    def parse_select_item(self):
        if self.accept_op("*"):
            return SelectItem(Star(), None)
        # qualifier.*
        j = self.i
        parts = []
        while self.tokens[j].kind == "ident" and self.tokens[j + 1].kind == "op" \
                and self.tokens[j + 1].value == ".":
            parts.append(self.tokens[j].value)
            j += 2
        if parts and self.tokens[j].kind == "op" and self.tokens[j].value == "*":
            self.i = j + 1
            return SelectItem(Star(".".join(parts)), None)
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            if self.tok.kind not in ("ident", "string"):
                self.error("expected alias name")
            alias = self.advance().value
        elif self.tok.kind in ("ident", "string"):
            alias = self.advance().value
        return SelectItem(expr, alias)

    def parse_table_ref(self):
        if self.accept_op("("):
            if not self.starts_query():
                self.error("expected SELECT in derived table")
            stmt, _ = self.parse_subquery_body()
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_ident()
            elif self.tok.kind == "ident":
                alias = self.advance().value
            return TableRef(alias or "", alias, stmt)
        parts = [self.parse_name_part()]
        while self.accept_op("."):
            parts.append(self.parse_name_part())
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.tok.kind == "ident":
            alias = self.advance().value
        return TableRef(".".join(parts), alias)

    def parse_name_part(self):
        t = self.tok
        if t.kind == "ident" or (t.kind == "number" and t.value.isdigit()):
            self.advance()
            return t.value
        self.error("expected table name")

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    # -- expressions ----------------------------------------------------------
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

    def parse_comparison(self):
        left = self.parse_additive()
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            return BinOp(op, left, self.parse_additive())
        if self.is_kw("NOT") and self.peek().kind == "kw" and self.peek().value == "LIKE":
            self.advance()
            self.advance()
            return Like(left, self.parse_additive(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.parse_additive(), False)
        if self.is_kw("NOT") and self.peek().kind == "kw" and self.peek().value == "IN":
            self.advance()
            self.advance()
            return self.parse_in(left, True)
        if self.accept_kw("IN"):
            return self.parse_in(left, False)
        if self.accept_kw("IS"):
            negate = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, negate)
        return left

    def parse_in(self, left, negate):
        self.expect_op("(")
        if self.starts_query():
            stmt, src = self.parse_subquery_body()
            return InSubquery(left, stmt, src, negate)
        items = [self.parse_expr()]
        while self.accept_op(","):
            items.append(self.parse_expr())
        self.expect_op(")")
        return InList(left, items, negate)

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
            if isinstance(operand, Lit) and is_num(operand.value):
                return Lit(-operand.value)
            return Neg(operand)
        if self.accept_op("+"):
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        t = self.tok
        if t.kind == "op" and t.value == "(":
            self.advance()
            if self.starts_query():
                stmt, src = self.parse_subquery_body()
                return ScalarSubquery(stmt, src)
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "kw" and t.value == "EXISTS":
            self.advance()
            self.expect_op("(")
            if not self.starts_query():
                self.error("expected SELECT after EXISTS (")
            stmt, src = self.parse_subquery_body()
            return Exists(stmt, src)
        if t.kind == "string":
            self.advance()
            return Lit(t.value)
        if t.kind == "number":
            self.advance()
            return Lit(Decimal(t.value) if "." in t.value else int(t.value))
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Lit(None)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt.kind == "op" and nxt.value == "(":
                return self.parse_function()
            parts = [self.advance().value]
            while self.is_op(".") and self.peek().kind == "ident":
                self.advance()
                parts.append(self.advance().value)
            return Col(parts)
        self.error("expected expression")

    def parse_function(self):
        name = self.advance().value
        func = name.upper()
        if func not in AGG_FUNCS and func not in RANK_FUNCS:
            raise QueryError(f"Unsupported function: {name}")
        self.expect_op("(")
        distinct = False
        arg = None
        if func in RANK_FUNCS:
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"{func}() does not take arguments")
        else:
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.is_op("*"):
                if func != "COUNT" or distinct:
                    self.error(f"{func}(*) is not allowed")
                self.advance()
            else:
                arg = self.parse_expr()
        self.expect_op(")")
        filt = None
        if self.is_word("FILTER") and self.peek().kind == "op" and self.peek().value == "(":
            if func in RANK_FUNCS:
                self.error(f"FILTER is not allowed with {func}()")
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.parse_expr()
            self.expect_op(")")
            if contains_agg(filt) or contains_window(filt):
                raise QueryError("Aggregate and window functions are not allowed in FILTER")
        if self.is_word("OVER") and self.peek().kind == "op" and self.peek().value == "(":
            self.advance()
            if arg is not None and contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested")
            w = self.parse_over(func, arg, distinct)
            w.filter = filt
            return w
        if func in RANK_FUNCS:
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
        if arg is not None and contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions cannot be used inside aggregate functions")
        if arg is not None and contains_agg(arg):
            raise QueryError("Nested aggregate calls are not allowed")
        return Agg(func, arg, distinct, filt)

    # -- window specification -------------------------------------------------
    def is_word(self, *words):
        t = self.tok
        return t.kind in ("ident", "kw") and t.value.upper() in words

    def accept_word(self, *words):
        return self.advance() if self.is_word(*words) else None

    def window_error(self, kind, msg):
        t = self.tok
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise WindowError(kind, f"{msg} (found {found} at position {t.pos})")

    def expect_word(self, word, kind="INVALID_WINDOW_SPEC"):
        if not self.is_word(word):
            self.window_error(kind, f"expected {word}")
        return self.advance()

    def parse_over(self, func, arg, distinct):
        self.expect_op("(")
        partition, order = [], []
        if self.accept_word("PARTITION"):
            self.expect_word("BY")
            partition.append(self.parse_expr())
            while self.accept_op(","):
                partition.append(self.parse_expr())
        if self.accept_kw("ORDER"):
            self.expect_word("BY")
            order.append(self.parse_order_item())
            while self.accept_op(","):
                order.append(self.parse_order_item())
        if any(contains_window(e) for e in partition + [o.expr for o in order]):
            raise WindowError("NESTED_WINDOW_ERROR", "window functions cannot be nested")
        frame, frame_text = None, None
        if self.is_word("ROWS", "RANGE"):
            start_i = self.i
            frame = self.parse_frame()
            frame_text = " ".join(t.value if t.kind == "number" else t.value.upper()
                                  for t in self.tokens[start_i:self.i])
        if not self.is_op(")"):
            self.window_error("INVALID_WINDOW_SPEC", "unexpected token in window specification")
        self.advance()
        if frame is None:
            frame = ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", None))
        return Window(func, arg, distinct, partition, order, frame, frame_text)

    BOUND_ORDER = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                   "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}

    def parse_frame(self):
        mode = self.advance().value.upper()
        if self.accept_word("BETWEEN"):
            start = self.parse_frame_bound()
            if not self.accept_kw("AND"):
                self.window_error("FRAME_ERROR", "expected AND in frame clause")
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CURRENT", None)
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if self.BOUND_ORDER[start[0]] > self.BOUND_ORDER[end[0]]:
            raise WindowError("FRAME_ERROR", "frame cannot start after its end")
        if mode == "RANGE" and (start[1] is not None or end[1] is not None):
            raise WindowError("FRAME_ERROR",
                              "RANGE frames only support UNBOUNDED and CURRENT ROW bounds")
        return (mode, start, end)

    def parse_frame_bound(self):
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("UNBOUNDED_PRECEDING", None)
            if self.accept_word("FOLLOWING"):
                return ("UNBOUNDED_FOLLOWING", None)
            self.window_error("FRAME_ERROR", "expected PRECEDING or FOLLOWING")
        if self.accept_word("CURRENT"):
            self.expect_word("ROW", "FRAME_ERROR")
            return ("CURRENT", None)
        t = self.tok
        if t.kind == "number" and t.value.isdigit():
            self.advance()
            n = int(t.value)
            if self.accept_word("PRECEDING"):
                return ("PRECEDING", n)
            if self.accept_word("FOLLOWING"):
                return ("FOLLOWING", n)
            self.window_error("FRAME_ERROR", "expected PRECEDING or FOLLOWING")
        self.window_error("FRAME_ERROR", "invalid frame bound")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")

FORMATS = ("csv", "tsv", "json", "jsonl", "parquet")
COMPRESSIONS = ("gz", "bz2")


def split_data_filename(fn: str):
    """Return (stem, format, compression) for a supported data file, else None."""
    parts = fn.split(".")
    if len(parts) < 2:
        return None
    compression = None
    if parts[-1].lower() in COMPRESSIONS:
        compression = parts.pop().lower()
        if len(parts) < 2:
            return None
    fmt = parts[-1].lower()
    if fmt not in FORMATS:
        return None
    stem = ".".join(parts[:-1])
    if not stem:
        return None
    return stem, fmt, compression


def discover_tables(root: Path) -> dict[str, list[Path]]:
    """Map table names (dir.sub.file, dots in names -> '_') to their files.

    Files that share a name but differ in format/compression form one table.
    """
    tables: dict[str, list[Path]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel = Path(dirpath).relative_to(root)
        for fn in sorted(filenames):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem = info[0].replace(".", "_")
            parts = [p.replace(".", "_") for p in rel.parts] + [stem]
            tables.setdefault(".".join(parts), []).append(Path(dirpath) / fn)
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def read_bytes(path: Path, compression) -> bytes:
    if compression == "gz":
        with gzip.open(path, "rb") as f:
            return f.read()
    if compression == "bz2":
        with bz2.open(path, "rb") as f:
            return f.read()
    with open(path, "rb") as f:
        return f.read()


def decode_text(data: bytes) -> str:
    return data.decode("utf-8-sig")


def read_delimited(path, text, delimiter):
    """Return (header, rows) with values as strings or None."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None)
    raw_rows = [r for r in reader if r]
    if not header or all(h.strip() == "" for h in header):
        raise QueryError(f"Invalid file (missing header): {path}")
    header = [h.strip() for h in header]
    width = len(header)
    rows = []
    for r in raw_rows:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        rows.append([None if v == "" else v for v in r[:width]])
    return header, rows


def records_to_table(path, records):
    header: list[str] = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON record in {path}: expected an object")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[rec.get(k) for k in header] for rec in records]
    return header, rows


def read_json(path, text):
    try:
        doc = json.loads(text, parse_float=Decimal)
    except ValueError as e:
        raise QueryError(f"Invalid JSON file {path}: {e}")
    if isinstance(doc, list):
        return records_to_table(path, doc)
    if isinstance(doc, dict):
        if doc and all(isinstance(v, list) for v in doc.values()):
            header = list(doc.keys())
            n = max(len(v) for v in doc.values())
            cols = [v + [None] * (n - len(v)) for v in doc.values()]
            return header, [list(t) for t in zip(*cols)]
        return records_to_table(path, [doc])
    raise QueryError(f"Invalid JSON file {path}: expected an object or array")


def read_jsonl(path, text):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError as e:
            raise QueryError(f"Invalid JSON on line {lineno} of {path}: {e}")
    return records_to_table(path, records)


def read_parquet(path, data):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        t = pq.read_table(io.BytesIO(data), use_threads=False)
    except Exception as e:  # pyarrow raises various error types
        raise QueryError(f"Cannot read Parquet file {path}: {e}")
    header = list(t.column_names)
    cols = [t.column(i).to_pylist() for i in range(len(header))]
    return header, [list(r) for r in zip(*cols)]


def read_file(path: Path):
    _, fmt, compression = split_data_filename(path.name)
    try:
        data = read_bytes(path, compression)
        if fmt == "parquet":
            return read_parquet(path, data)
        text = decode_text(data)
    except (OSError, EOFError, UnicodeDecodeError) as e:
        raise QueryError(f"Cannot read {path}: {e}")
    try:
        if fmt == "csv":
            return read_delimited(path, text, ",")
        if fmt == "tsv":
            return read_delimited(path, text, "\t")
    except csv.Error as e:
        raise QueryError(f"Cannot read {path}: {e}")
    if fmt == "json":
        return read_json(path, text)
    return read_jsonl(path, text)


def normalize(v):
    """Map raw values from any format to None / int / Decimal / bool / str."""
    if v is None or isinstance(v, (bool, int, Decimal, str)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    return str(v)


def load_table(name: str, paths: list[Path]) -> Table:
    if not paths:
        # e.g. a sharded glob matching no files: empty table with no schema.
        return Table(name, [], [])
    header = None
    rows = []
    first = None
    for path in paths:
        h, r = read_file(path)
        if len(set(h)) != len(h):
            raise QueryError(f"Duplicate column names in {path}")
        if header is None:
            header, first = h, path
        elif set(h) != set(header):
            raise QueryError(
                f"Files for table '{name}' have different columns: "
                f"{first.name} has {header}, {path.name} has {h}")
        elif h != header:
            pos = {c: j for j, c in enumerate(h)}
            order = [pos[c] for c in header]
            r = [[row[j] for j in order] for row in r]
        rows.extend(r)
    width = len(header)
    cols = [[normalize(row[j]) for row in rows] for j in range(width)]
    # Infer one type per column: int, decimal, or string.
    for j, values in enumerate(cols):
        present = [v for v in values if v is not None]
        if not present:
            continue
        if all(isinstance(v, int) and not isinstance(v, bool)
               or isinstance(v, str) and INT_RE.match(v.strip()) for v in present):
            cols[j] = [None if v is None else int(v.strip()) if isinstance(v, str) else v
                       for v in values]
        elif all(is_num(v) or isinstance(v, str) and NUM_RE.match(v.strip())
                 for v in present):
            cols[j] = [None if v is None else Decimal(v.strip()) if isinstance(v, str) else v
                       for v in values]
        elif any(not isinstance(v, str) for v in present):
            cols[j] = [None if v is None else format_value(v) for v in values]
    rows = [list(t) for t in zip(*cols)] if rows else []
    return Table(name, header, rows)


# ---------------------------------------------------------------------------
# Evaluation helpers
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.match(s):
            return int(s)
        if NUM_RE.match(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        nb = to_num(b)
        return (a, nb) if nb is not None else (str(a), b)
    if isinstance(a, str) and is_num(b):
        na = to_num(a)
        return (na, b) if na is not None else (a, str(b))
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
        raise QueryError(f"Cannot compare {a!r} and {b!r}")
    raise QueryError(f"Unknown operator {op}")


_like_cache: dict[str, re.Pattern] = {}


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    pattern = format_value(pattern)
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
        rx = re.compile("^" + "".join(out) + "$", re.DOTALL)
        _like_cache[pattern] = rx
    return bool(rx.match(format_value(value)))


def arith(op, a, b):
    if a is None or b is None:
        return None
    na, nb = to_num(a), to_num(b)
    if na is None or nb is None:
        raise QueryError(f"Arithmetic on non-numeric values {a!r} {op} {b!r}")
    if op == "+":
        return na + nb
    if op == "-":
        return na - nb
    if op == "*":
        return na * nb
    if nb == 0:
        return None
    if op == "/":
        return Decimal(na) / Decimal(nb)
    return na % nb


def truthy(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


def evaluate(node, row, group=None):
    """Evaluate an expression against a joined row (list).

    `group` is the list of rows of the current group in aggregate context.
    """
    if isinstance(node, Col):
        return None if row is None else row[node.index]
    if isinstance(node, Lit):
        return node.value
    if isinstance(node, BinOp):
        op = node.op
        if op == "AND":
            l = truthy(evaluate(node.left, row, group))
            if l is False:
                return False
            r = truthy(evaluate(node.right, row, group))
            if r is False:
                return False
            return None if (l is None or r is None) else True
        if op == "OR":
            l = truthy(evaluate(node.left, row, group))
            if l is True:
                return True
            r = truthy(evaluate(node.right, row, group))
            if r is True:
                return True
            return None if (l is None or r is None) else False
        l = evaluate(node.left, row, group)
        r = evaluate(node.right, row, group)
        if op in ("+", "-", "*", "/", "%"):
            return arith(op, l, r)
        return compare(op, l, r)
    if isinstance(node, Not):
        v = truthy(evaluate(node.operand, row, group))
        return None if v is None else not v
    if isinstance(node, Neg):
        v = evaluate(node.operand, row, group)
        if v is None:
            return None
        n = to_num(v)
        if n is None:
            raise QueryError(f"Cannot negate non-numeric value {v!r}")
        return -n
    if isinstance(node, Like):
        res = like_match(evaluate(node.operand, row, group),
                         evaluate(node.pattern, row, group))
        if res is None:
            return None
        return (not res) if node.negate else res
    if isinstance(node, IsNull):
        v = evaluate(node.operand, row, group)
        return (v is not None) if node.negate else (v is None)
    if isinstance(node, Agg):
        if group is None:
            raise QueryError("Aggregate used outside of aggregate context")
        return eval_agg(node, group)
    if isinstance(node, Window):
        if node.index is None or row is None:
            raise QueryError("Window function used outside of SELECT or ORDER BY")
        return row[node.index]
    if isinstance(node, OuterRef):
        outer = OUTER_ROWS[-node.depth] if len(OUTER_ROWS) >= node.depth else None
        return None if outer is None else outer[node.index]
    if isinstance(node, InList):
        v = evaluate(node.operand, row, group)
        return in_result(v, (evaluate(i, row, group) for i in node.items), node.negate)
    if isinstance(node, ScalarSubquery):
        names, rows = run_subquery(node, row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"scalar subquery must return one column, got {len(names)}")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery returned {len(rows)} rows: ({node.source})")
        return rows[0][0] if rows else None
    if isinstance(node, Exists):
        _, rows = run_subquery(node, row)
        return bool(rows)
    if isinstance(node, InSubquery):
        v = evaluate(node.operand, row, group)
        names, rows = run_subquery(node, row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"IN subquery must return one column, got {len(names)}")
        return in_result(v, (r[0] for r in rows), node.negate)
    raise QueryError(f"Cannot evaluate expression {node!r}")


def in_result(v, candidates, negate):
    """Three-valued `v [NOT] IN (candidates)`."""
    if v is None:
        return None
    saw_null = False
    found = False
    for c in candidates:
        if c is None:
            saw_null = True
        elif compare("=", v, c):
            found = True
            break
    if found:
        return not negate
    if saw_null:
        return None
    return negate


# Rows of the enclosing queries while a correlated subquery runs (innermost last).
OUTER_ROWS: list = []


def run_subquery(node: SubqueryNode, row):
    """Execute a subquery for the current outer row; uncorrelated results are cached."""
    scope = node.scope
    if scope is None:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE", "subquery used in an invalid context")
    catalog = scope.catalog
    if node.cache is not None and node.cache[0] is catalog:
        return node.cache[1]

    def memo_key():
        key = []
        for up, idx in sorted(node.deps):
            src = row if up == 1 else (OUTER_ROWS[-(up - 1)] if len(OUTER_ROWS) >= up - 1
                                       else None)
            v = None if src is None else src[idx]
            key.append((type(v).__name__, hash_key(v)))
        return tuple(key)

    if node.correlated and node.memo is not None and node.memo[0] is catalog:
        hit = node.memo[1].get(memo_key())
        if hit is not None:
            return hit
    known_deps = len(node.deps)
    OUTER_ROWS.append(row)
    try:
        result = execute_stmt(node.query, catalog, scope, node)
    finally:
        OUTER_ROWS.pop()
    if not node.correlated:
        node.cache = (catalog, result)
    else:
        if node.memo is None or node.memo[0] is not catalog or len(node.deps) != known_deps:
            node.memo = (catalog, {})
        node.memo[1][memo_key()] = result
    return result


def eval_agg(node: Agg, group):
    if node.filter is not None:
        group = [r for r in group if truthy(evaluate(node.filter, r)) is True]
    if node.arg is None:
        return len(group)
    values = [evaluate(node.arg, r) for r in group]
    return aggregate_values(node.func, values, node.distinct)


AVG_CONTEXT = Context(prec=15)


def average(total, count):
    """AVG result, rounded to 15 significant digits like a double."""
    with localcontext(AVG_CONTEXT):
        res = Decimal(total) / Decimal(count)
    if res == res.to_integral_value():
        return int(res)
    return res.normalize()


def aggregate_values(func, values, distinct=False):
    """Apply COUNT/SUM/AVG/MIN/MAX to a list of values (NULLs are ignored)."""
    values = [v for v in values if v is not None]
    if distinct:
        seen, uniq = set(), []
        for v in values:
            k = hash_key(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        values = uniq
    if func == "COUNT":
        return len(values)
    if not values:
        return None
    if func in ("SUM", "AVG"):
        nums = []
        for v in values:
            nv = to_num(v)
            if nv is None:
                raise QueryError(f"{func} over non-numeric value {v!r}")
            nums.append(nv)
        total = sum(nums, 0)
        return total if func == "SUM" else average(total, len(nums))
    if all(is_num(v) for v in values):
        return min(values) if func == "MIN" else max(values)
    strs = [format_value(v) for v in values]
    return min(strs) if func == "MIN" else max(strs)


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = str(v)
        return format(v, "f") if "E" in s else s
    return str(v)


def hash_key(v):
    """Key that treats numerically-equal values (1, 1.0, '1') as equal."""
    if v is None:
        return None
    n = v if is_num(v) else to_num(v)
    if n is not None:
        d = Decimal(n)
        if d == d.to_integral_value():
            return ("n", int(d))
        return ("n", d.normalize())
    return ("s", v)


def sort_key(v):
    # NULLs first, then numbers, then strings.
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    if isinstance(v, bool):
        return (1, int(v))
    return (2, str(v))


class Reverse:
    __slots__ = ("key",)

    def __init__(self, key):
        self.key = key

    def __lt__(self, other):
        return other.key < self.key

    def __eq__(self, other):
        return self.key == other.key


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Scope:
    """Columns of the joined row, with table qualifiers for name resolution."""

    def __init__(self, catalog=None, parent=None, owner=None):
        self.entries = []  # (qualifiers (lowercase), column name, index)
        self.catalog = catalog  # tables visible to subqueries of this query
        self.parent = parent  # scope of the enclosing query (correlated subqueries)
        self.owner = owner  # SubqueryNode this scope belongs to, if any

    def find(self, col: Col):
        """Index of `col` in this scope, None if absent; raises if ambiguous."""
        name = col.parts[-1]
        qual = ".".join(col.parts[:-1]).lower() if len(col.parts) > 1 else None
        cands = [e for e in self.entries if qual is None or qual in e[0]]
        matches = [e for e in cands if e[1] == name]
        if not matches:
            matches = [e for e in cands if e[1].lower() == name.lower()]
        if not matches:
            return None
        if len(matches) > 1:
            raise QueryError(f"Ambiguous column reference: {col.text()}")
        return matches[0][2]

    def resolve_outer(self, col: Col):
        """Resolve `col` against enclosing queries; returns an OuterRef or None."""
        s, depth, inner = self.parent, 1, [self]
        while s is not None:
            idx = s.find(col)
            if idx is not None:
                for k, sc in enumerate(inner):
                    if sc.owner is not None:
                        sc.owner.correlated = True
                        # Seen from that subquery, the column lives `depth - k` levels up.
                        sc.owner.deps.add((depth - k, idx))
                return OuterRef(col, depth, idx)
            inner.append(s)
            s, depth = s.parent, depth + 1
        return None

    def add_table(self, table: Table, ref: TableRef, offset: int):
        if ref.alias:
            quals = {ref.alias.lower()}
        else:
            quals = {table.name.lower(), ref.name.lower(),
                     table.name.split(".")[-1].lower()}
        for j, c in enumerate(table.columns):
            self.entries.append((quals, c, offset + j))

    def resolve(self, col: Col):
        name = col.parts[-1]
        qual = ".".join(col.parts[:-1]).lower() if len(col.parts) > 1 else None
        cands = [e for e in self.entries if qual is None or qual in e[0]]
        if qual is not None and not cands:
            raise QueryError(f"Unknown table or alias '{qual}' in {col.text()}")
        matches = [e for e in cands if e[1] == name]
        if not matches:
            matches = [e for e in cands if e[1].lower() == name.lower()]
        if not matches:
            raise QueryError(f"Unknown column: {col.text()}")
        if len(matches) > 1:
            raise QueryError(f"Ambiguous column reference: {col.text()}")
        col.index = matches[0][2]
        col.name = matches[0][1]
        return col

    def star(self, qualifier=None):
        q = qualifier.lower() if qualifier else None
        out = []
        for quals, name, idx in self.entries:
            if q is None or q in quals:
                c = Col([name])
                c.index = idx
                out.append(c)
        if not out and qualifier is not None:
            raise QueryError(f"Unknown table in {qualifier}.*")
        return out


def resolve(node, scope, aliases=None):
    """Resolve column refs in place; bare unknown names may be select aliases."""
    if isinstance(node, Col):
        if scope.find(node) is not None:
            return scope.resolve(node)
        if aliases and len(node.parts) == 1 and node.parts[0].lower() in aliases:
            return aliases[node.parts[0].lower()]
        outer = scope.resolve_outer(node)
        if outer is not None:
            return outer
        if scope.owner is not None:
            try:
                scope.resolve(node)
            except QueryError as e:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    f"{e} (not found in subquery or any enclosing query)")
        return scope.resolve(node)
    if isinstance(node, SubqueryNode):
        node.scope = scope
        if isinstance(node, InSubquery):
            node.operand = resolve(node.operand, scope, aliases)
        return node
    if isinstance(node, InList):
        node.operand = resolve(node.operand, scope, aliases)
        node.items = [resolve(i, scope, aliases) for i in node.items]
        return node
    if isinstance(node, BinOp):
        node.left = resolve(node.left, scope, aliases)
        node.right = resolve(node.right, scope, aliases)
    elif isinstance(node, (Neg, Not, IsNull)):
        node.operand = resolve(node.operand, scope, aliases)
    elif isinstance(node, Like):
        node.operand = resolve(node.operand, scope, aliases)
        node.pattern = resolve(node.pattern, scope, aliases)
    elif isinstance(node, Agg):
        if node.arg is not None:
            node.arg = resolve(node.arg, scope, aliases)
        if node.filter is not None:
            node.filter = resolve(node.filter, scope)
    elif isinstance(node, Window):
        # Window arguments see table columns only, never output aliases.
        if node.arg is not None:
            node.arg = resolve(node.arg, scope)
        if node.filter is not None:
            node.filter = resolve(node.filter, scope)
        node.partition = [resolve(e, scope) for e in node.partition]
        for o in node.order:
            o.expr = resolve(o.expr, scope)
    return node


def no_agg(node, clause):
    if node is not None and contains_window(node):
        raise WindowError("INVALID_WINDOW_SPEC",
                          f"Window functions are not allowed in {clause}")
    if node is not None and contains_agg(node):
        raise QueryError(f"Aggregate functions are not allowed in {clause}")


def check_grouped(node, group_exprs, clause):
    """Every column outside an aggregate must be a GROUP BY column."""
    group_idx = {g.index for g in group_exprs if isinstance(g, Col)}

    def visit(n):
        if isinstance(n, Agg):
            return
        if any(n is g for g in group_exprs):
            return
        if isinstance(n, Col):
            if n.index not in group_idx:
                raise QueryError(
                    f"Column '{n.text()}' in {clause} must appear in GROUP BY "
                    f"or be used in an aggregate function")
            return
        for c in children(n):
            visit(c)

    visit(node)


def join_rows(left_rows, right_rows, left_width, right_width, kind, cond):
    out = []
    null_left = [None] * left_width
    null_right = [None] * right_width
    right_matched = [False] * len(right_rows)

    # Fast path: hash join on equality between a left and a right column.
    eq = None
    if isinstance(cond, BinOp) and cond.op == "=" and isinstance(cond.left, Col) \
            and isinstance(cond.right, Col):
        a, b = cond.left.index, cond.right.index
        if a < left_width <= b:
            eq = (a, b - left_width)
        elif b < left_width <= a:
            eq = (b, a - left_width)

    if eq is not None:
        li, ri = eq
        index: dict = {}
        for k, r in enumerate(right_rows):
            if r[ri] is not None:
                index.setdefault(hash_key(r[ri]), []).append(k)
        for l in left_rows:
            v = l[li]
            hits = [] if v is None else index.get(hash_key(v), [])
            for k in hits:
                out.append(l + right_rows[k])
                right_matched[k] = True
            if not hits and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    else:
        for l in left_rows:
            matched = False
            for k, r in enumerate(right_rows):
                combined = l + r
                if cond is None or truthy(evaluate(cond, combined)) is True:
                    out.append(combined)
                    right_matched[k] = True
                    matched = True
            if not matched and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for k, r in enumerate(right_rows):
            if not right_matched[k]:
                out.append(null_left + r)
    return out


def output_name(item: SelectItem):
    if item.alias is not None:
        return item.alias
    if isinstance(item.expr, Col):
        return item.expr.name
    return item.expr.text()


def parse_sharded(spec: str):
    """Parse a `<table_name>=<glob>` --sharded value into (name, paths)."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"Invalid --sharded value {spec!r}: expected <table_name>=<glob path>")
    paths = []
    for m in sorted(glob.glob(pattern, recursive=True)):
        p = Path(m)
        if not p.is_file():
            continue
        if split_data_filename(p.name) is None:
            raise QueryError(f"Unsupported file format for sharded table '{name}': {m}")
        paths.append(p)
    return name, paths


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def nulls_last_key(values, descs):
    """Sort key for window ORDER BY / PARTITION BY: NULLs always sort last."""
    return [(v is None, Reverse(sort_key(v)) if desc else sort_key(v))
            for v, desc in zip(values, descs)]


class RunningAgg:
    """Incremental COUNT/SUM/AVG/MIN/MAX matching aggregate_values() results."""

    def __init__(self, func):
        self.func = func
        self.count = 0
        self.total = 0
        self.all_num = True
        self.num_lo = self.num_hi = None
        self.str_lo = self.str_hi = None

    def add(self, v):
        if v is None:
            return
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            nv = to_num(v)
            if nv is None:
                raise QueryError(f"{f} over non-numeric value {v!r}")
            self.total += nv
        elif f in ("MIN", "MAX"):
            if is_num(v):
                if self.num_lo is None or v < self.num_lo:
                    self.num_lo = v
                if self.num_hi is None or v > self.num_hi:
                    self.num_hi = v
            else:
                self.all_num = False
            s = format_value(v)
            if self.str_lo is None or s < self.str_lo:
                self.str_lo = s
            if self.str_hi is None or s > self.str_hi:
                self.str_hi = s

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if f == "SUM":
            return self.total
        if f == "AVG":
            return average(self.total, self.count)
        if self.all_num:
            return self.num_lo if f == "MIN" else self.num_hi
        return self.str_lo if f == "MIN" else self.str_hi


def frame_bounds(frame, pos, m, peer_lo, peer_hi):
    """Half-open [lo, hi) frame for the row at `pos` in a partition of size m."""
    mode, (sk, sn), (ek, en) = frame
    if sk == "UNBOUNDED_PRECEDING":
        lo = 0
    elif sk == "CURRENT":
        lo = peer_lo if mode == "RANGE" else pos
    elif sk == "PRECEDING":
        lo = max(0, pos - sn)
    else:  # FOLLOWING
        lo = pos + sn
    if ek == "UNBOUNDED_FOLLOWING":
        hi = m
    elif ek == "CURRENT":
        hi = peer_hi if mode == "RANGE" else pos + 1
    elif ek == "PRECEDING":
        hi = pos - en + 1
    else:  # FOLLOWING
        hi = pos + en + 1
    return lo, min(hi, m)


def window_partition(w, part, contexts, okeys, out, wi):
    """Compute window `w` for one sorted partition (list of context indexes)."""
    m = len(part)
    # Peer groups: runs of rows with equal ORDER BY values.
    peer_lo = [0] * m
    peer_hi = [m] * m
    peer_no = [1] * m
    if w.order:
        start, group = 0, 1
        for pos in range(1, m + 1):
            if pos == m or okeys[part[pos]] != okeys[part[start]]:
                for k in range(start, pos):
                    peer_lo[k], peer_hi[k], peer_no[k] = start, pos, group
                start, group = pos, group + 1

    if w.func in RANK_FUNCS:
        for pos, i in enumerate(part):
            if w.func == "ROW_NUMBER":
                out[i][wi] = pos + 1
            elif w.func == "RANK":
                out[i][wi] = peer_lo[pos] + 1
            else:
                out[i][wi] = peer_no[pos]
        return

    if w.arg is None:  # COUNT(*): count every row
        vals = [1] * m
    else:
        vals = [evaluate(w.arg, *contexts[i]) for i in part]
    if w.filter is not None:
        vals = [v if truthy(evaluate(w.filter, *contexts[i])) is True else None
                for v, i in zip(vals, part)]
    bounds = [frame_bounds(w.frame, pos, m, peer_lo[pos], peer_hi[pos]) for pos in range(m)]

    if not w.distinct and all(lo == 0 for lo, _ in bounds):
        # Frame grows monotonically: accumulate incrementally.
        acc = RunningAgg(w.func)
        added = 0
        for pos, i in enumerate(part):
            hi = bounds[pos][1]
            while added < hi:
                acc.add(vals[added])
                added += 1
            out[i][wi] = acc.result()
        return

    cache = {}
    for pos, i in enumerate(part):
        lo, hi = bounds[pos]
        key = (lo, hi)
        if key not in cache:
            cache[key] = aggregate_values(w.func, vals[lo:hi] if hi > lo else [], w.distinct)
        out[i][wi] = cache[key]


def compute_windows(windows, contexts):
    """Return each context row extended with the values of all window functions.

    `contexts` is a list of (row, group) pairs; `group` is None outside aggregate mode.
    Windows are evaluated in order, each starting from the row order left by the
    previous one, so windows without ORDER BY see a deterministic sequence.
    """
    n = len(contexts)
    out = [[None] * len(windows) for _ in range(n)]
    order = list(range(n))
    for wi, w in enumerate(windows):
        pvals = [[evaluate(e, *c) for e in w.partition] for c in contexts]
        ovals = [[evaluate(o.expr, *c) for o in w.order] for c in contexts]
        okeys = [tuple(sort_key(v) for v in vs) for vs in ovals]
        parts: dict = {}
        for i in order:
            parts.setdefault(tuple(hash_key(v) for v in pvals[i]), []).append(i)
        part_list = list(parts.values())
        if w.partition:
            pdescs = [False] * len(w.partition)
            part_list.sort(key=lambda p: nulls_last_key(pvals[p[0]], pdescs))
        if w.order:
            odescs = [o.desc for o in w.order]
            for p in part_list:
                p.sort(key=lambda i: nulls_last_key(ovals[i], odescs))
        order = []
        for p in part_list:
            window_partition(w, p, contexts, okeys, out, wi)
            order.extend(p)
    return [list(row) + vals for (row, _), vals in zip(contexts, out)]


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class Catalog:
    """Tables visible to a query: CTEs (innermost WITH first), then data files."""

    def __init__(self, parent=None, files=None):
        self.parent = parent
        self.entries: dict = {}  # lower name -> CteEntry or Table
        if parent is None:
            self.files = files or {}
            self.lower_files = {k.lower(): k for k in self.files}
            self.cache: dict = {}

    @classmethod
    def from_data(cls, data_dir: Path, sharded=None):
        tables = discover_tables(data_dir)
        if sharded:
            # Sharded tables take precedence over same-named tables in --data.
            lower = {k.lower(): k for k in tables}
            for name, paths in sharded.items():
                existing = lower.get(name.lower())
                if existing is not None:
                    del tables[existing]
                tables[name] = paths
                lower[name.lower()] = name
        return cls(files=tables)

    def root(self):
        c = self
        while c.parent is not None:
            c = c.parent
        return c

    def child(self, entries):
        c = Catalog(parent=self)
        c.entries = entries
        return c

    def get(self, ref: TableRef) -> Table:
        if ref.subquery is not None:
            names, rows = execute_stmt(ref.subquery, self)
            return Table(ref.alias or "", list(names), [list(r) for r in rows])
        key = ref.name.lower()
        c, has_ctes = self, False
        while c is not None:
            e = c.entries.get(key)
            if e is not None:
                return e.table() if isinstance(e, CteEntry) else e
            has_ctes = has_ctes or bool(c.entries)
            c = c.parent
        root = self.root()
        name = ref.name if ref.name in root.files else root.lower_files.get(key)
        if name is None:
            if has_ctes:
                raise CteError("CTE_NOT_FOUND",
                               f"'{ref.name}' is neither a CTE in scope nor a table")
            raise QueryError(f"Unknown table: {ref.name}")
        if name not in root.cache:
            root.cache[name] = load_table(name, root.files[name])
        return root.cache[name]

    def with_ctes(self, ctes, recursive):
        entries = {}
        for cte in ctes:
            key = cte.name.lower()
            if key in entries:
                raise CteError("INVALID_CTE_SYNTAX", f"CTE '{cte.name}' is defined twice")
            entries[key] = CteEntry(cte, recursive)
        check_cte_cycles(ctes, entries, recursive)
        for key, e in entries.items():
            # Within its own body a non-recursive CTE name refers to the outer table.
            e.env = self.child({k: v for k, v in entries.items() if k != key})
        return self.child(entries)


def check_cte_cycles(ctes, entries, recursive):
    deps = {}
    for cte in ctes:
        key = cte.name.lower()
        refs = referenced_tables(cte.body) & set(entries)
        refs.discard(key)  # self-reference: recursion or the shadowed outer table
        deps[key] = refs
    state = {}

    def visit(k, path):
        st = state.get(k)
        if st == 1:
            cycle = path[path.index(k):] + [k]
            raise CteError("CYCLIC_REFERENCE",
                           "CTEs reference each other cyclically: "
                           + " -> ".join(entries[c].cte.name for c in cycle))
        if st == 2:
            return
        state[k] = 1
        for d in sorted(deps[k]):
            visit(d, path + [k])
        state[k] = 2

    for k in deps:
        visit(k, [])


class CteEntry:
    """A CTE, materialized on first use."""

    def __init__(self, cte: CTE, recursive: bool):
        self.cte = cte
        self.recursive = recursive
        self.env: Catalog | None = None
        self.result: Table | None = None
        self.busy = False

    def table(self) -> Table:
        if self.result is None:
            if self.busy:
                raise CteError("CYCLIC_REFERENCE", f"CTE '{self.cte.name}' references itself")
            self.busy = True
            try:
                self.result = self.materialize()
            finally:
                self.busy = False
        return self.result

    def rename(self, names):
        cols = self.cte.columns
        if cols is None:
            return list(names)
        if len(cols) != len(names):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE '{self.cte.name}' declares {len(cols)} columns "
                           f"but its query returns {len(names)}")
        return list(cols)

    def materialize(self) -> Table:
        cte, body = self.cte, self.cte.body
        key = cte.name.lower()
        members = body.members if isinstance(body, Compound) else [body]
        self_ref = [key in referenced_tables(m) for m in members]
        if not (self.recursive and any(self_ref)):
            names, rows = execute_stmt(body, self.env)
            return Table(cte.name, self.rename(names), [list(r) for r in rows])

        if not isinstance(body, Compound) or body.order_by or body.limit is not None \
                or body.offset is not None:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE '{cte.name}' must have the form "
                           f"<anchor> UNION [ALL] <recursive member>")
        if body.ctes:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE '{cte.name}' cannot have a nested WITH")
        anchors = [m for m, s in zip(members, self_ref) if not s]
        recs = [m for m, s in zip(members, self_ref) if s]
        if not anchors:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE '{cte.name}' has no non-recursive anchor member")
        distinct = any(op == "UNION" for op in body.ops)

        names, rows = None, []
        for m in anchors:
            n, r = execute(m, self.env)
            if names is None:
                names = self.rename(n)
            elif len(n) != len(names):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"members of recursive CTE '{cte.name}' return "
                               f"different numbers of columns")
            rows.extend(list(x) for x in r)
        seen = set()

        def fresh(candidates):
            if not distinct:
                return candidates
            out = []
            for r in candidates:
                k = tuple(hash_key(v) for v in r)
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            return out

        rows = fresh(rows)
        result = list(rows)
        working = rows
        depth = 0
        while working:
            depth += 1
            if depth > MAX_RECURSION_DEPTH:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"recursive CTE '{cte.name}' exceeded "
                               f"{MAX_RECURSION_DEPTH} iterations")
            env = self.env.child({key: Table(cte.name, names, working)})
            new = []
            for m in recs:
                n, r = execute(m, env)
                if len(n) != len(names):
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"members of recursive CTE '{cte.name}' return "
                                   f"different numbers of columns")
                new.extend(list(x) for x in r)
            working = fresh(new)
            result.extend(working)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"recursive CTE '{cte.name}' produced more than "
                               f"{MAX_RECURSIVE_ROWS} rows")
        return Table(cte.name, names, result)


def execute_stmt(stmt, catalog: Catalog, outer=None, owner=None):
    """Run a Query or Compound statement; returns (column names, rows)."""
    if stmt.ctes:
        catalog = catalog.with_ctes(stmt.ctes, stmt.recursive)
    if isinstance(stmt, Query):
        return execute(stmt, catalog, outer, owner)
    names, rows = None, []
    distinct_upto = 0
    for i, m in enumerate(stmt.members):
        n, r = execute(m, catalog, outer, owner)
        if names is None:
            names = n
        elif len(n) != len(names):
            raise QueryError("Each UNION query must have the same number of columns")
        rows.extend(r)
        if i > 0 and stmt.ops[i - 1] == "UNION":
            distinct_upto = len(rows)
    if distinct_upto:
        seen, uniq = set(), []
        for r in rows[:distinct_upto]:
            k = tuple(hash_key(v) for v in r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        rows = uniq + rows[distinct_upto:]
    if stmt.order_by:
        lower = [n.lower() for n in names]
        specs = []
        for oi in stmt.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if not 1 <= e.value <= len(names):
                    raise QueryError(f"ORDER BY position {e.value} is out of range")
                specs.append((e.value - 1, oi.desc))
            elif isinstance(e, Col) and e.parts[-1].lower() in lower:
                specs.append((lower.index(e.parts[-1].lower()), oi.desc))
            else:
                raise QueryError("ORDER BY on a UNION must reference an output column")
        rows = sorted(rows, key=lambda r: [Reverse(sort_key(r[j])) if d else sort_key(r[j])
                                           for j, d in specs])
    start = stmt.offset or 0
    end = None if stmt.limit is None else start + stmt.limit
    return names, rows[start:end]


def execute(q: Query, catalog: Catalog, outer=None, owner=None):
    """Run a single SELECT. `outer` is the enclosing query's scope (subqueries)."""
    get_table = catalog.get
    scope = Scope(catalog, outer, owner)
    if q.table is None:
        base = Table("", [], [[]])  # SELECT without FROM: a single empty row
    else:
        base = get_table(q.table)
        scope.add_table(base, q.table, 0)
    rows = [list(r) for r in base.rows]
    width = len(base.columns)

    for j in q.joins:
        t = get_table(j.table)
        scope.add_table(t, j.table, width)
        if j.condition is not None:
            no_agg(j.condition, "JOIN ... ON")
            j.condition = resolve(j.condition, scope)
        rows = join_rows(rows, t.rows, width, len(t.columns), j.kind, j.condition)
        width += len(t.columns)

    # SELECT list
    items: list[SelectItem] = []
    for it in q.items:
        if isinstance(it.expr, Star):
            items.extend(SelectItem(c, None) for c in scope.star(it.expr.qualifier))
        else:
            it.expr = resolve(it.expr, scope)
            items.append(it)
    names = [output_name(it) for it in items]
    aliases = {}
    for it in items:
        if it.alias is not None:
            aliases.setdefault(it.alias.lower(), it.expr)

    # WHERE
    if q.where is not None:
        no_agg(q.where, "WHERE")
        where = resolve(q.where, scope)
        rows = [r for r in rows if truthy(evaluate(where, r)) is True]

    # GROUP BY / HAVING
    for g in q.group_by:
        no_agg(g, "GROUP BY")
    group_exprs = [resolve(g, scope, aliases) for g in q.group_by]
    for g in group_exprs:
        no_agg(g, "GROUP BY")
    having = resolve(q.having, scope, aliases) if q.having is not None else None
    if having is not None and contains_window(having):
        raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")

    # ORDER BY: output column (alias/name), position, or expression.
    order_specs = []  # (kind, value, desc), kind in {'out', 'expr'}
    lower_names = [n.lower() for n in names]
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if not 1 <= e.value <= len(items):
                raise QueryError(f"ORDER BY position {e.value} is out of range")
            order_specs.append(("out", e.value - 1, oi.desc))
        elif isinstance(e, Col) and len(e.parts) == 1 and e.parts[0].lower() in lower_names:
            order_specs.append(("out", lower_names.index(e.parts[0].lower()), oi.desc))
        else:
            order_specs.append(("expr", resolve(e, scope, aliases), oi.desc))

    aggregate_mode = (
        bool(group_exprs)
        or having is not None
        or any(contains_agg(it.expr) for it in items)
        or any(k == "expr" and contains_agg(v) for k, v, _ in order_specs)
    )

    windows = []
    for it in items:
        find_windows(it.expr, windows)
    for k, v, _ in order_specs:
        if k == "expr":
            find_windows(v, windows)
    for n, w in enumerate(windows):
        w.index = width + n

    records = []  # (output tuple, order key values)
    if aggregate_mode:
        for it in items:
            check_grouped(it.expr, group_exprs, "SELECT")
        if having is not None:
            check_grouped(having, group_exprs, "HAVING")
        for k, v, _ in order_specs:
            if k == "expr":
                check_grouped(v, group_exprs, "ORDER BY")

        if group_exprs:
            groups: dict = {}
            for r in rows:
                key = tuple(hash_key(evaluate(g, r)) for g in group_exprs)
                groups.setdefault(key, []).append(r)
            group_list = list(groups.values())
        else:
            group_list = [rows]
        contexts = []
        for grp in group_list:
            rep = grp[0] if grp else None
            if having is not None and truthy(evaluate(having, rep, grp)) is not True:
                continue
            contexts.append((rep if rep is not None else [None] * width, grp))
        if windows:
            extended = compute_windows(windows, contexts)
            contexts = [(ext, grp) for ext, (_, grp) in zip(extended, contexts)]
        for rep, grp in contexts:
            out = tuple(evaluate(it.expr, rep, grp) for it in items)
            keys = tuple(out[v] if k == "out" else evaluate(v, rep, grp)
                         for k, v, _ in order_specs)
            records.append((out, keys))
    else:
        if windows:
            rows = compute_windows(windows, [(r, None) for r in rows])
        for r in rows:
            out = tuple(evaluate(it.expr, r) for it in items)
            keys = tuple(out[v] if k == "out" else evaluate(v, r)
                         for k, v, _ in order_specs)
            records.append((out, keys))

    if q.distinct:
        seen = set()
        uniq = []
        for rec in records:
            hk = tuple(hash_key(v) for v in rec[0])
            if hk not in seen:
                seen.add(hk)
                uniq.append(rec)
        records = uniq

    if order_specs:
        def key_fn(rec):
            return [Reverse(sort_key(val)) if desc else sort_key(val)
                    for (_, _, desc), val in zip(order_specs, rec[1])]
        records.sort(key=key_fn)

    result = [out for out, _ in records]
    start = q.offset or 0
    end = None if q.limit is None else start + q.limit
    return names, result[start:end]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\r", " ").replace("\n", " ")

    header = [esc(n) for n in names]
    body = [[esc(format_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in body:
        for j, c in enumerate(r):
            widths[j] = max(widths[j], len(c))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path: Path, names, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(names)
        for r in rows:
            w.writerow([format_value(v) for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql(arg: str) -> str:
    """`--sql` may be a raw query or a path to a file containing one."""
    candidate = arg.strip()
    if candidate and "\n" not in candidate and len(candidate) < 4096:
        try:
            p = Path(candidate)
            if p.is_file():
                return p.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB (lexicographic order) into TABLE; repeatable")
    args = ap.parse_args(argv)

    try:
        data_dir = Path(args.data)
        if not data_dir.is_dir():
            raise QueryError(f"Data directory not found: {args.data}")
        sharded = {}
        for spec in args.sharded:
            name, paths = parse_sharded(spec)
            if name.lower() in {k.lower() for k in sharded}:
                raise QueryError(f"Sharded table '{name}' defined more than once")
            sharded[name] = paths
        sql = read_sql(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        names, rows = execute_stmt(query, Catalog.from_data(data_dir, sharded))
        print(to_markdown(names, rows))
        if args.out:
            write_csv(Path(args.out), names, rows)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.exit_code
    except OSError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    code = main()
    if "pyarrow" in sys.modules:
        # pyarrow's background thread pools can stall interpreter teardown in
        # some sandboxed environments; all output is complete at this point.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    sys.exit(code)
