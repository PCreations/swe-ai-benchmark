#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of CSV files."""

from __future__ import annotations

import argparse
import bz2
import csv
import functools
import glob
import datetime
import decimal
import gzip
import io
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class QueryError(Exception):
    """Any user-facing error (parse, binding, data)."""

    exit_code = 1


class KindError(QueryError):
    """Error with a type tag, reported as '<KIND>: message'."""

    def __init__(self, kind: str, msg: str):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class WindowError(KindError):
    """Errors in window function usage (exit code 3)."""

    exit_code = 3


class CteError(KindError):
    """Errors in common table expressions (exit code 4)."""

    exit_code = 4


class SubqueryError(KindError):
    """Errors in subqueries (exit code 5)."""

    exit_code = 5


class UnresolvedError(QueryError):
    """A column or qualifier could not be found in the current scope."""


# =========================================================================== lexer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN", "BETWEEN",
    "TRUE", "FALSE", "CROSS",
}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<op><=|>=|!=|<>|==|=|<|>|\(|\)|,|\.|\*|;|\+|-|/|%)
    """,
    re.VERBOSE | re.DOTALL,
)


@dataclass
class Token:
    kind: str  # 'kw', 'ident', 'string', 'number', 'op', 'eof'
    value: Any
    pos: int


def tokenize(sql: str) -> list[Token]:
    tokens: list[Token] = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "string":
            tokens.append(Token("string", text[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            tokens.append(Token("ident", inner, pos))
        elif kind == "number":
            val: Any = float(text) if any(c in text for c in ".eE") else int(text)
            tokens.append(Token("number", val, pos))
        elif kind == "ident":
            if text.upper() in KEYWORDS:
                tokens.append(Token("kw", text.upper(), pos))
            else:
                tokens.append(Token("ident", text, pos))
        else:
            if text == "==":
                text = "="
            elif text == "<>":
                text = "!="
            tokens.append(Token("op", text, pos))
        pos = m.end()
    tokens.append(Token("eof", None, pos))
    return tokens


# =========================================================================== AST


@dataclass
class Literal:
    value: Any


@dataclass
class ColumnRef:
    qualifier: str | None
    name: str
    key: tuple[str, str] | None = None  # resolved (source_alias, column_name)
    depth: int = 0  # 0 = current query, n = n-th enclosing query (correlated)

    def text(self) -> str:
        return f"{self.qualifier}.{self.name}" if self.qualifier else self.name


@dataclass
class OutputRef:
    """Reference to an already computed SELECT output column."""
    index: int


@dataclass
class Aggregate:
    func: str
    arg: Any  # expression or None for '*'
    distinct: bool = False
    slot: int = -1
    filter: Any = None


@dataclass
class FrameBound:
    kind: str  # 'UNBOUNDED PRECEDING', 'PRECEDING', 'CURRENT ROW', 'FOLLOWING', 'UNBOUNDED FOLLOWING'
    offset: Any = None


BOUND_RANK = {"UNBOUNDED PRECEDING": 0, "PRECEDING": 1, "CURRENT ROW": 2,
              "FOLLOWING": 3, "UNBOUNDED FOLLOWING": 4}


@dataclass
class Frame:
    mode: str  # 'ROWS' or 'RANGE'
    start: FrameBound
    end: FrameBound


@dataclass
class WindowSpec:
    partition: list
    order: list  # list of OrderItem
    frame: Frame | None = None


@dataclass
class WindowFunc:
    func: str
    arg: Any  # expression, or None for '*' / ranking functions
    distinct: bool
    spec: WindowSpec
    slot: int = -1


@dataclass
class BinOp:
    op: str
    left: Any
    right: Any


@dataclass
class UnaryOp:
    op: str  # 'NOT', '-'
    operand: Any


@dataclass
class Like:
    expr: Any
    pattern: Any
    negate: bool = False


@dataclass
class IsNull:
    expr: Any
    negate: bool = False


@dataclass
class InList:
    expr: Any
    items: list
    negate: bool = False


@dataclass
class Between:
    expr: Any
    low: Any
    high: Any
    negate: bool = False


@dataclass
class Star:
    qualifier: str | None = None


@dataclass
class SelectItem:
    expr: Any
    alias: str | None
    source_text: str


@dataclass
class TableRef:
    name: str
    alias: str | None
    subquery: Any = None  # Statement for derived tables


@dataclass
class ScalarSubquery:
    stmt: Any
    prepared: Any = None
    cache: Any = None


@dataclass
class Exists:
    stmt: Any
    prepared: Any = None
    cache: Any = None


@dataclass
class InSubquery:
    expr: Any
    stmt: Any
    negate: bool = False
    prepared: Any = None
    cache: Any = None


@dataclass
class Join:
    kind: str  # INNER, LEFT, RIGHT, FULL, CROSS
    table: TableRef
    on: Any


@dataclass
class OrderItem:
    expr: Any
    desc: bool


@dataclass
class Query:
    distinct: bool
    items: list[SelectItem]
    table: TableRef
    joins: list[Join] = field(default_factory=list)
    where: Any = None
    group_by: list[Any] = field(default_factory=list)
    having: Any = None
    order_by: list[OrderItem] = field(default_factory=list)
    limit: int | None = None
    offset: int | None = None


@dataclass
class Compound:
    parts: list  # list[Query]
    ops: list  # 'UNION' / 'UNION ALL' between consecutive parts


@dataclass
class CTE:
    name: str
    columns: list | None
    body: Any  # Statement


@dataclass
class Statement:
    ctes: list
    recursive: bool
    body: Compound


RESERVED_WORDS = {"UNION", "EXCEPT", "INTERSECT"}

AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
COMPARE_OPS = {"=", "!=", "<", "<=", ">", ">="}


# =========================================================================== parser


class Parser:
    def __init__(self, sql: str):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.i = 0

    @property
    def tok(self) -> Token:
        return self.tokens[self.i]

    def peek(self, k: int = 1) -> Token:
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def advance(self) -> Token:
        t = self.tokens[self.i]
        self.i += 1
        return t

    def is_kw(self, *names: str) -> bool:
        return self.tok.kind == "kw" and self.tok.value in names

    def is_op(self, *ops: str) -> bool:
        return self.tok.kind == "op" and self.tok.value in ops

    def accept_kw(self, *names: str) -> bool:
        if self.is_kw(*names):
            self.advance()
            return True
        return False

    def accept_op(self, op: str) -> bool:
        if self.is_op(op):
            self.advance()
            return True
        return False

    def expect_kw(self, name: str) -> None:
        if not self.accept_kw(name):
            self.error(f"expected {name}")

    def expect_op(self, op: str) -> None:
        if not self.accept_op(op):
            self.error(f"expected {op!r}")

    def error(self, msg: str):
        t = self.tok
        near = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError(f"syntax error: {msg} near {near} (position {t.pos})")

    def is_word(self, *words: str) -> bool:
        """Match a non-reserved word (identifier token), case-insensitively."""
        return self.tok.kind == "ident" and self.tok.value.upper() in words

    def accept_word(self, *words: str) -> bool:
        if self.is_word(*words):
            self.advance()
            return True
        return False

    def ident(self) -> str:
        if self.tok.kind == "ident":
            return self.advance().value
        self.error("expected identifier")

    # -- statement
    def parse(self) -> Statement:
        stmt = self.statement()
        while self.accept_op(";"):
            pass
        if self.tok.kind != "eof":
            self.error("unexpected token")
        return stmt

    def starts_statement(self) -> bool:
        return self.is_kw("SELECT") or self.is_word("WITH")

    def statement(self) -> Statement:
        ctes: list[CTE] = []
        recursive = False
        if self.accept_word("WITH"):
            recursive = self.accept_word("RECURSIVE")
            while True:
                ctes.append(self.cte())
                if not self.accept_op(","):
                    break
            if not self.is_kw("SELECT"):
                self.cte_error("expected SELECT after WITH clause")
            names = [c.name.lower() for c in ctes]
            if len(set(names)) != len(names):
                raise CteError("INVALID_CTE_SYNTAX", "duplicate CTE name in WITH clause")
        return Statement(ctes, recursive, self.compound())

    def cte_error(self, msg: str):
        t = self.tok
        near = "end of query" if t.kind == "eof" else repr(t.value)
        raise CteError("INVALID_CTE_SYNTAX", f"{msg} near {near} (position {t.pos})")

    def cte(self) -> CTE:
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
                if not self.accept_op(","):
                    break
            if not self.accept_op(")"):
                self.cte_error("expected ')' after CTE column list")
        if not self.accept_kw("AS"):
            self.cte_error(f"expected AS after CTE name {name!r}")
        if not self.accept_op("("):
            self.cte_error(f"expected '(' after AS in CTE {name!r}")
        if not self.starts_statement():
            self.cte_error(f"expected SELECT in body of CTE {name!r}")
        body = self.statement()
        if not self.accept_op(")"):
            self.cte_error(f"expected ')' to close CTE {name!r}")
        return CTE(name, columns, body)

    def compound(self) -> Compound:
        parts = [self.query()]
        ops = []
        while self.is_word("UNION"):
            self.advance()
            ops.append("UNION ALL" if self.accept_word("ALL") else "UNION")
            self.accept_kw("DISTINCT")
            parts.append(self.query())
        if self.is_word("EXCEPT", "INTERSECT"):
            self.error(f"{self.tok.value.upper()} is not supported")
        return Compound(parts, ops)

    def subquery_stmt(self) -> Statement:
        """Parse '<statement> )' after an opening parenthesis was consumed."""
        stmt = self.statement()
        self.expect_op(")")
        return stmt

    def query(self) -> Query:
        self.expect_kw("SELECT")
        distinct = self.accept_kw("DISTINCT")
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        self.expect_kw("FROM")
        table = self.table_ref()
        q = Query(distinct=distinct, items=items, table=table)
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER", "CROSS"):
                kind = self.advance().value
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            if kind is None:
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
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
            if self.accept_kw("OFFSET"):
                q.offset = self.nonneg_int("OFFSET")
        elif self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int("OFFSET")
            if self.accept_kw("LIMIT"):
                q.limit = self.nonneg_int("LIMIT")
        return q

    def nonneg_int(self, what: str) -> int:
        t = self.tok
        if t.kind == "number" and isinstance(t.value, int):
            self.advance()
            return t.value
        self.error(f"{what} requires a non-negative integer")

    def select_item(self) -> SelectItem:
        start = self.tok.pos
        if self.accept_op("*"):
            return SelectItem(Star(), None, "*")
        # qualified star: a.* or a.b.*
        j = self.i
        parts = []
        while self.tokens[j].kind in ("ident", "number") and self.tokens[j + 1].kind == "op" \
                and self.tokens[j + 1].value == ".":
            parts.append(str(self.tokens[j].value))
            j += 2
        if parts and self.tokens[j].kind == "op" and self.tokens[j].value == "*":
            self.i = j + 1
            return SelectItem(Star(".".join(parts)), None, ".".join(parts) + ".*")
        expr = self.expr()
        end = self.tok.pos
        text = self.sql[start:end].strip()
        alias = None
        if self.accept_kw("AS"):
            if self.tok.kind in ("ident", "string"):
                alias = self.advance().value
            else:
                self.error("expected alias after AS")
        elif self.tok.kind == "ident" and self.tok.value.upper() not in RESERVED_WORDS:
            alias = self.advance().value
        return SelectItem(expr, alias, text)

    def table_alias(self) -> str | None:
        if self.accept_kw("AS"):
            return self.ident()
        if self.tok.kind == "ident" and self.tok.value.upper() not in RESERVED_WORDS:
            return self.advance().value
        return None

    def table_ref(self) -> TableRef:
        if self.accept_op("("):
            if not self.starts_statement():
                self.error("expected SELECT in derived table")
            stmt = self.subquery_stmt()
            alias = self.table_alias()
            return TableRef(alias or "subquery", alias, stmt)
        parts = [self.table_part()]
        while self.is_op("."):
            self.advance()
            parts.append(self.table_part())
        name = ".".join(parts)
        return TableRef(name, self.table_alias())

    def table_part(self) -> str:
        t = self.tok
        if t.kind == "ident":
            self.advance()
            return t.value
        if t.kind == "number" and isinstance(t.value, int):
            self.advance()
            text = str(t.value)
            nxt = self.tok
            # allow names such as 2024_q1 (number immediately followed by identifier)
            if nxt.kind == "ident" and nxt.pos == t.pos + len(text):
                self.advance()
                text += nxt.value
            return text
        self.error("expected table name")

    def order_item(self) -> OrderItem:
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(e, desc)

    # -- expressions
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
            return UnaryOp("NOT", self.not_expr())
        return self.predicate()

    def predicate(self):
        left = self.additive()
        while True:
            if self.tok.kind == "op" and self.tok.value in COMPARE_OPS:
                op = self.advance().value
                left = BinOp(op, left, self.additive())
                continue
            save = self.i
            negate = self.accept_kw("NOT")
            if self.accept_kw("LIKE"):
                left = Like(left, self.additive(), negate)
                continue
            if self.accept_kw("IN"):
                self.expect_op("(")
                if self.starts_statement():
                    left = InSubquery(left, self.subquery_stmt(), negate)
                    continue
                items = [self.expr()]
                while self.accept_op(","):
                    items.append(self.expr())
                self.expect_op(")")
                left = InList(left, items, negate)
                continue
            if self.accept_kw("BETWEEN"):
                low = self.additive()
                self.expect_kw("AND")
                high = self.additive()
                left = Between(left, low, high, negate)
                continue
            if negate:
                self.i = save
                break
            if self.accept_kw("IS"):
                neg = self.accept_kw("NOT")
                self.expect_kw("NULL")
                left = IsNull(left, neg)
                continue
            break
        return left

    def additive(self):
        left = self.term()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        if self.accept_op("-"):
            operand = self.unary()
            if isinstance(operand, Literal) and isinstance(operand.value, (int, float)):
                return Literal(-operand.value)
            return UnaryOp("-", operand)
        if self.accept_op("+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.tok
        if t.kind in ("number", "string"):
            self.advance()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Literal(t.value == "TRUE")
        if self.accept_op("("):
            if self.starts_statement():
                return ScalarSubquery(self.subquery_stmt())
            e = self.expr()
            self.expect_op(")")
            return e
        if self.is_word("EXISTS") and self.peek().kind == "op" and self.peek().value == "(":
            self.advance()
            self.advance()
            if not self.starts_statement():
                self.error("expected SELECT after EXISTS (")
            return Exists(self.subquery_stmt())
        if t.kind == "ident":
            nxt = self.peek()
            if nxt.kind == "op" and nxt.value == "(":
                fname = t.value.upper()
                if fname in RANK_FUNCS:
                    self.advance()
                    self.advance()
                    self.expect_op(")")
                    if not self.accept_word("OVER"):
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          f"{fname}() requires an OVER clause")
                    return WindowFunc(fname, None, False, self.window_spec())
                if fname not in AGG_FUNCS:
                    raise QueryError(f"unsupported function {t.value!r}")
                self.advance()
                self.advance()
                distinct = self.accept_kw("DISTINCT")
                if self.is_op("*"):
                    if fname != "COUNT" or distinct:
                        self.error(f"{fname}(*) is not allowed")
                    self.advance()
                    arg = None
                else:
                    arg = self.expr()
                self.expect_op(")")
                if arg is not None and contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      f"window functions cannot be nested inside {fname}()")
                flt = None
                if self.is_word("FILTER") and self.peek().kind == "op" \
                        and self.peek().value == "(":
                    self.advance()
                    self.advance()
                    self.expect_kw("WHERE")
                    flt = self.expr()
                    self.expect_op(")")
                if self.accept_word("OVER"):
                    if flt is not None:
                        self.error("FILTER is not supported for window functions")
                    return WindowFunc(fname, arg, distinct, self.window_spec())
                return Aggregate(fname, arg, distinct, filter=flt)
            parts = [self.advance().value]
            while self.is_op(".") and self.peek().kind in ("ident", "number"):
                self.advance()
                parts.append(self.table_part())
            if len(parts) == 1:
                return ColumnRef(None, parts[0])
            return ColumnRef(".".join(parts[:-1]), parts[-1])
        self.error("expected expression")

    # -- window specification
    def window_spec(self) -> WindowSpec:
        if not self.accept_op("("):
            raise WindowError("INVALID_WINDOW_SPEC", "expected '(' after OVER")
        spec = WindowSpec([], [])
        if self.accept_word("PARTITION"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after PARTITION")
            spec.partition.append(self.expr())
            while self.accept_op(","):
                spec.partition.append(self.expr())
        if self.accept_kw("ORDER"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after ORDER")
            spec.order.append(self.order_item())
            while self.accept_op(","):
                spec.order.append(self.order_item())
        if self.is_word("ROWS", "RANGE"):
            spec.frame = self.frame_clause()
        if not self.accept_op(")"):
            t = self.tok
            if self.is_word("PARTITION") or self.is_kw("ORDER") or self.is_word("ROWS", "RANGE"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"window clause {str(t.value).upper()} is out of order "
                                  f"(expected PARTITION BY, ORDER BY, frame)")
            near = "end of query" if t.kind == "eof" else repr(t.value)
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"unexpected token in window specification near {near}")
        exprs = list(spec.partition) + [o.expr for o in spec.order]
        if any(contains_window(e) for e in exprs):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions are not allowed in a window specification")
        return spec

    def frame_clause(self) -> Frame:
        mode = self.advance().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "expected AND in frame BETWEEN clause")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = FrameBound("CURRENT ROW")
        if start.kind == "UNBOUNDED FOLLOWING":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if end.kind == "UNBOUNDED PRECEDING":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if BOUND_RANK[start.kind] > BOUND_RANK[end.kind]:
            raise WindowError("FRAME_ERROR", "frame end cannot be before frame start")
        if mode == "ROWS":
            for b in (start, end):
                if b.offset is not None and not isinstance(b.offset, int):
                    raise WindowError("FRAME_ERROR", "ROWS frame offsets must be integers")
        return Frame(mode, start, end)

    def frame_bound(self) -> FrameBound:
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return FrameBound("UNBOUNDED PRECEDING")
            if self.accept_word("FOLLOWING"):
                return FrameBound("UNBOUNDED FOLLOWING")
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_word("CURRENT"):
            if not self.accept_word("ROW"):
                raise WindowError("FRAME_ERROR", "expected ROW after CURRENT")
            return FrameBound("CURRENT ROW")
        t = self.tok
        if t.kind == "number":
            self.advance()
            if self.accept_word("PRECEDING"):
                return FrameBound("PRECEDING", t.value)
            if self.accept_word("FOLLOWING"):
                return FrameBound("FOLLOWING", t.value)
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after frame offset")
        near = "end of query" if t.kind == "eof" else repr(t.value)
        raise WindowError("FRAME_ERROR", f"invalid frame bound near {near}")


# =========================================================================== data loading


def _parse_number(text: str):
    try:
        return int(text)
    except ValueError:
        pass
    try:
        f = float(text)
    except ValueError:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return f


COMPRESSIONS = (".gz", ".bz2")
FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")


def split_data_name(fname: str) -> tuple[str, str, str | None] | None:
    """Return (stem, format, compression) for a supported data file name, else None."""
    lower = fname.lower()
    compression = None
    for comp in COMPRESSIONS:
        if lower.endswith(comp):
            compression = comp
            lower = lower[: -len(comp)]
            fname = fname[: -len(comp)]
            break
    for fmt in FORMATS:
        if lower.endswith(fmt) and len(lower) > len(fmt):
            return fname[: -len(fmt)], fmt, compression
    return None


def _open_binary(path: Path, compression: str | None):
    if compression == ".gz":
        return gzip.open(path, "rb")
    if compression == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_text(path: Path, compression: str | None) -> str:
    with _open_binary(path, compression) as fh:
        data = fh.read()
    return data.decode("utf-8-sig")


def _plain_value(v):
    """Convert a value from a typed source (JSON / Parquet) to an engine value."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if v != v else v
    if isinstance(v, decimal.Decimal):
        return float(v) if v == v else None
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def _load_delimited(path: Path, compression: str | None, delimiter: str):
    text = _read_text(path, compression)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None)
    raw = list(reader)
    if not header or all(not h.strip() for h in header):
        raise QueryError(f"file {path} has no header")
    header = [h.strip() for h in header]
    ncol = len(header)
    rows: list[list[Any]] = []
    for r in raw:
        if not r:
            continue
        if len(r) < ncol:
            r = r + [""] * (ncol - len(r))
        elif len(r) > ncol:
            r = r[:ncol]
        rows.append([None if v == "" else v for v in r])
    # infer numeric columns: a column is numeric if every non-null value parses
    for c in range(ncol):
        values = [row[c] for row in rows if row[c] is not None]
        if values and all(_parse_number(v.strip()) is not None for v in values):
            for row in rows:
                if row[c] is not None:
                    row[c] = _parse_number(row[c].strip())
    return header, rows


def _records_to_table(records: list, path: Path):
    columns: list[str] = []
    seen: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"file {path}: expected JSON objects as records")
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[_plain_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def _load_json(path: Path, compression: str | None):
    text = _read_text(path, compression)
    try:
        data = json.loads(text)
    except ValueError:
        # tolerate JSON-lines content in a .json file
        return _load_jsonl_text(text, path)
    if isinstance(data, list):
        columns, rows = _records_to_table(data, path)
    elif isinstance(data, dict):
        values = list(data.values())
        if values and all(isinstance(v, list) for v in values):
            n = max(len(v) for v in values)
            columns = list(data.keys())
            rows = [
                [_plain_value(data[c][i]) if i < len(data[c]) else None for c in columns]
                for i in range(n)
            ]
        else:
            columns, rows = _records_to_table([data], path)
    else:
        raise QueryError(f"file {path}: unsupported JSON layout")
    if not columns:
        raise QueryError(f"file {path} has no columns")
    return columns, rows


def _load_jsonl_text(text: str, path: Path):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as exc:
            raise QueryError(f"file {path}: invalid JSON on line {lineno}: {exc}")
    columns, rows = _records_to_table(records, path)
    if not columns:
        raise QueryError(f"file {path} has no columns")
    return columns, rows


def _load_jsonl(path: Path, compression: str | None):
    return _load_jsonl_text(_read_text(path, compression), path)


def _load_parquet(path: Path, compression: str | None):
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:  # pragma: no cover
        raise QueryError("reading parquet files requires the 'pyarrow' package")
    with _open_binary(path, compression) as fh:
        data = fh.read()
    try:
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        table = pq.read_table(pa.BufferReader(data), use_threads=False, pre_buffer=False)
    except Exception as exc:  # pyarrow raises various error types
        raise QueryError(f"cannot read {path}: {exc}")
    columns = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = [[_plain_value(col[i]) for col in cols] for i in range(table.num_rows)]
    return columns, rows


LOADERS = {
    ".csv": lambda p, c: _load_delimited(p, c, ","),
    ".tsv": lambda p, c: _load_delimited(p, c, "\t"),
    ".json": _load_json,
    ".jsonl": _load_jsonl,
    ".parquet": _load_parquet,
}


@dataclass
class Source:
    path: Path
    fmt: str
    compression: str | None
    skip_if_empty: bool = False


def _is_blank_source(src: Source) -> bool:
    try:
        with _open_binary(src.path, src.compression) as fh:
            chunk = fh.read(4096)
            while chunk:
                if chunk.strip():
                    return False
                chunk = fh.read(4096)
    except (OSError, EOFError):
        return False
    return True


@dataclass
class Table:
    name: str
    sources: list[Source] = field(default_factory=list)
    columns: list[str] | None = None
    rows: list[list[Any]] | None = None
    invalid: str | None = None

    def load(self) -> None:
        if self.rows is not None or self.invalid:
            return
        try:
            self._load()
        except QueryError as exc:
            self.invalid = str(exc)
        except (OSError, EOFError, UnicodeDecodeError, csv.Error, ValueError) as exc:
            self.invalid = f"cannot read table {self.name}: {exc}"

    def _load(self) -> None:
        columns: list[str] | None = None
        first_path: Path | None = None
        rows: list[list[Any]] = []
        for src in self.sources:
            if src.skip_if_empty and _is_blank_source(src):
                continue
            cols, src_rows = LOADERS[src.fmt](src.path, src.compression)
            if len(set(cols)) != len(cols):
                raise QueryError(f"file {src.path} has duplicate column names")
            if columns is None:
                columns, first_path = cols, src.path
                rows.extend(src_rows)
                continue
            if cols == columns:
                rows.extend(src_rows)
            elif sorted(cols) == sorted(columns):
                order = [cols.index(c) for c in columns]
                rows.extend([r[i] for i in order] for r in src_rows)
            else:
                raise QueryError(
                    f"table {self.name}: files {first_path} and {src.path} "
                    f"have different columns ({', '.join(columns)} vs {', '.join(cols)})"
                )
        self.columns = columns or []
        self.rows = rows


def table_name_for(rel: Path, stem: str) -> str:
    parts = list(rel.parts)
    parts[-1] = stem
    return ".".join(p.replace(".", "_") for p in parts)


def discover_tables(data_dir: Path) -> dict[str, Table]:
    if not data_dir.is_dir():
        raise QueryError(f"data directory not found: {data_dir}")
    tables: dict[str, Table] = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            parsed = split_data_name(fname)
            if parsed is None:
                continue
            stem, fmt, compression = parsed
            path = Path(root) / fname
            name = table_name_for(path.relative_to(data_dir), stem)
            tables.setdefault(name, Table(name)).sources.append(Source(path, fmt, compression))
    return tables


def parse_sharded_spec(spec: str) -> tuple[str, str]:
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern.strip():
        raise QueryError(f"invalid --sharded value (expected <table>=<glob>): {spec}")
    return name, pattern.strip()


def sharded_table(name: str, pattern: str) -> Table:
    table = Table(name)
    matches = sorted(p for p in glob.glob(os.path.expanduser(pattern), recursive=True)
                     if os.path.isfile(p))
    for m in matches:
        path = Path(m)
        parsed = split_data_name(path.name)
        if parsed is None:
            continue
        _, fmt, compression = parsed
        table.sources.append(Source(path, fmt, compression, skip_if_empty=True))
    if not table.sources:
        table.columns, table.rows = [], []
    return table


def add_sharded_tables(tables: dict[str, Table], specs: list[str]) -> None:
    for spec in specs:
        name, pattern = parse_sharded_spec(spec)
        for existing in [k for k in tables if k.lower() == name.lower()]:
            del tables[existing]
        tables[name] = sharded_table(name, pattern)


def lookup_table(tables: dict[str, Table], name: str) -> Table:
    if name in tables:
        return tables[name]
    lowered = {k.lower(): v for k, v in tables.items()}
    if name.lower() in lowered:
        return lowered[name.lower()]
    raise QueryError(f"unknown table: {name}")


# =========================================================================== values


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def coerce_pair(a, b):
    """Bring two non-null values to comparable types."""
    if isinstance(a, bool):
        a = int(a)
    if isinstance(b, bool):
        b = int(b)
    if is_num(a) and is_num(b):
        return a, b
    if is_num(a):
        n = _parse_number(str(b).strip())
        return (a, n) if n is not None else (format_value(a), str(b))
    if is_num(b):
        n = _parse_number(str(a).strip())
        return (n, b) if n is not None else (str(a), format_value(b))
    return str(a), str(b)


def compare(op: str, a, b):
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
    raise QueryError(f"unknown operator {op}")


def truthy(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    n = _parse_number(str(v).strip())
    return bool(n) if n is not None else False


_LIKE_CACHE: dict[str, re.Pattern] = {}


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    pattern = str(pattern)
    rx = _LIKE_CACHE.get(pattern)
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
        _LIKE_CACHE[pattern] = rx
    return rx.fullmatch(format_value(value)) is not None


def to_number(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    n = _parse_number(str(v).strip())
    if n is None:
        raise QueryError(f"cannot use non-numeric value {v!r} in arithmetic")
    return n


def sort_key(v):
    """Total ordering: NULL < numbers < strings."""
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if is_num(v):
        return (1, v)
    return (2, str(v))


def format_value(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        r = round(v, 10)
        if r == int(r) and abs(r) < 1e16:
            return str(int(r))
        return repr(r)
    return str(v)


def hash_key(v):
    """Equality key consistent with `compare` for grouping/joining/distinct."""
    if v is None:
        return None
    if is_num(v) or isinstance(v, bool):
        return ("n", float(v))
    n = _parse_number(v.strip())
    if n is not None:
        return ("n", float(n))
    return ("s", v)


# =========================================================================== planning / binding


class Scope:
    """Columns available from FROM/JOIN sources."""

    def __init__(self):
        self.sources: list[tuple[str, Table, set[str]]] = []  # (alias, table, qualifier names)

    def add(self, alias: str, table: Table, names: set[str]):
        lowered = {n.lower() for n in names}
        for a, _, ns in self.sources:
            if lowered & {n.lower() for n in ns}:
                raise QueryError(f"duplicate table name or alias: {alias}")
        self.sources.append((alias, table, names))

    @staticmethod
    def _matches(qualifier: str, names: set[str]) -> bool:
        return qualifier in names or qualifier.lower() in {n.lower() for n in names}

    def resolve(self, ref: ColumnRef) -> tuple[str, str]:
        if ref.qualifier is not None and not any(
                self._matches(ref.qualifier, ns) for _, _, ns in self.sources):
            raise UnresolvedError(f"unknown table or alias: {ref.qualifier}")
        matches = []
        for alias, table, names in self.sources:
            if ref.qualifier is not None and not self._matches(ref.qualifier, names):
                continue
            col = self._find_col(table, ref.name)
            if col is not None:
                matches.append((alias, col))
        if not matches:
            raise UnresolvedError(f"unknown column: {ref.text()}")
        if len(matches) > 1:
            raise QueryError(f"ambiguous column: {ref.text()}")
        return matches[0]

    @staticmethod
    def _find_col(table: Table, name: str) -> str | None:
        if name in table.columns:
            return name
        hits = [c for c in table.columns if c.lower() == name.lower()]
        return hits[0] if len(hits) == 1 else None


def walk(expr):
    yield expr
    if isinstance(expr, BinOp):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, UnaryOp):
        yield from walk(expr.operand)
    elif isinstance(expr, Like):
        yield from walk(expr.expr)
        yield from walk(expr.pattern)
    elif isinstance(expr, IsNull):
        yield from walk(expr.expr)
    elif isinstance(expr, InList):
        yield from walk(expr.expr)
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, InSubquery):
        yield from walk(expr.expr)
    elif isinstance(expr, Between):
        yield from walk(expr.expr)
        yield from walk(expr.low)
        yield from walk(expr.high)
    elif isinstance(expr, Aggregate):
        if expr.arg is not None:
            yield from walk(expr.arg)
        if expr.filter is not None:
            yield from walk(expr.filter)
    elif isinstance(expr, WindowFunc):
        if expr.arg is not None:
            yield from walk(expr.arg)
        for p in expr.spec.partition:
            yield from walk(p)
        for o in expr.spec.order:
            yield from walk(o.expr)


def contains_window(expr) -> bool:
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def map_children(expr, fn):
    """Return expr with its direct children replaced by fn(child)."""
    if isinstance(expr, BinOp):
        return BinOp(expr.op, fn(expr.left), fn(expr.right))
    if isinstance(expr, UnaryOp):
        return UnaryOp(expr.op, fn(expr.operand))
    if isinstance(expr, Like):
        return Like(fn(expr.expr), fn(expr.pattern), expr.negate)
    if isinstance(expr, IsNull):
        return IsNull(fn(expr.expr), expr.negate)
    if isinstance(expr, InList):
        return InList(fn(expr.expr), [fn(i) for i in expr.items], expr.negate)
    if isinstance(expr, InSubquery):
        return InSubquery(fn(expr.expr), expr.stmt, expr.negate, expr.prepared)
    if isinstance(expr, Between):
        return Between(fn(expr.expr), fn(expr.low), fn(expr.high), expr.negate)
    return expr


def same_expr(a, b) -> bool:
    if type(a) is not type(b):
        return False
    if isinstance(a, ColumnRef):
        return a.key == b.key and a.depth == b.depth
    if isinstance(a, Literal):
        return a.value == b.value and type(a.value) is type(b.value)
    if isinstance(a, Aggregate):
        def same_opt(x, y):
            return (x is None and y is None) or (
                x is not None and y is not None and same_expr(x, y))
        return a.func == b.func and a.distinct == b.distinct and \
            same_opt(a.arg, b.arg) and same_opt(a.filter, b.filter)
    if isinstance(a, BinOp):
        return a.op == b.op and same_expr(a.left, b.left) and same_expr(a.right, b.right)
    if isinstance(a, UnaryOp):
        return a.op == b.op and same_expr(a.operand, b.operand)
    if isinstance(a, OutputRef):
        return a.index == b.index
    return False


@dataclass
class Plan:
    sources: list
    joins: list
    where: Any
    group_by: list
    grouped: bool
    aggregates: list
    select: list
    names: list
    having: Any
    order: list
    distinct: bool
    limit: int | None
    offset: int | None
    windows: list = field(default_factory=list)


class Planner:
    def __init__(self, query: Query, tables: dict[str, Table], parent: "Planner | None" = None):
        self.q = query
        self.tables = tables
        self.parent = parent
        self.correlated = False
        self.scope = Scope()
        self.aggregates: list[Aggregate] = []
        self.windows: list[WindowFunc] = []

    def source(self, tref: TableRef) -> tuple[str, Table]:
        if tref.subquery is not None:
            names, rows = Prepared(tref.subquery, self.tables).execute()
            table = Table(tref.alias or "subquery", columns=list(names), rows=rows)
            alias = tref.alias or "subquery"
            self.scope.add(alias, table, {alias})
            return alias, table
        try:
            table = lookup_table(self.tables, tref.name)
        except QueryError as exc:
            if isinstance(self.tables, CteEnv):
                raise CteError("CTE_NOT_FOUND", f"no CTE or table named {tref.name!r}") from exc
            raise
        table.load()
        if table.invalid:
            raise QueryError(table.invalid)
        if tref.alias:
            alias, names = tref.alias, {tref.alias}
        else:
            alias = tref.name
            names = {tref.name, table.name, tref.name.split(".")[-1]}
        self.scope.add(alias, table, names)
        return alias, table

    def bind(self, expr, allow_agg: bool, out_aliases: dict[str, int] | None = None,
             in_agg: bool = False, allow_window: bool = False):
        if isinstance(expr, ColumnRef):
            try:
                expr.key = self.scope.resolve(expr)
                expr.depth = 0
                return expr
            except QueryError as exc:
                if out_aliases is not None and expr.qualifier is None and not in_agg:
                    idx = self._alias_index(out_aliases, expr.name)
                    if idx is not None:
                        return OutputRef(idx)
                if not isinstance(exc, UnresolvedError) or self.parent is None:
                    raise
                self.resolve_outer(expr, exc)
                return expr
        if isinstance(expr, (ScalarSubquery, Exists)):
            expr.prepared = Prepared(expr.stmt, self.tables, parent=self)
            if isinstance(expr, ScalarSubquery) and len(expr.prepared.names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "scalar subquery must return exactly one column")
            return expr
        if isinstance(expr, InSubquery):
            left = self.bind(expr.expr, allow_agg, out_aliases, in_agg, allow_window)
            prepared = Prepared(expr.stmt, self.tables, parent=self)
            if len(prepared.names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "subquery used with IN must return exactly one column")
            return InSubquery(left, expr.stmt, expr.negate, prepared)
        if isinstance(expr, Star):
            raise QueryError("'*' is not allowed here")
        if isinstance(expr, WindowFunc):
            if not allow_window:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "window functions are only allowed in SELECT and ORDER BY")
            if in_agg:
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested inside aggregates")
            # window arguments / specs may use aggregates (evaluated per group)
            sub = lambda e: self.bind(e, allow_agg, None, False, allow_window=False)
            if expr.arg is not None:
                expr.arg = sub(expr.arg)
            expr.spec.partition = [sub(p) for p in expr.spec.partition]
            expr.spec.order = [OrderItem(sub(o.expr), o.desc) for o in expr.spec.order]
            validate_window(expr)
            expr.slot = len(self.windows)
            self.windows.append(expr)
            return expr
        if isinstance(expr, Aggregate):
            if not allow_agg:
                raise QueryError("aggregate functions are not allowed in this clause")
            if in_agg:
                raise QueryError("nested aggregate functions are not allowed")
            if expr.arg is not None:
                expr.arg = self.bind(expr.arg, allow_agg, None, in_agg=True)
            if expr.filter is not None:
                expr.filter = self.bind(expr.filter, allow_agg, None, in_agg=True)
            for existing in self.aggregates:
                if same_expr(existing, expr):
                    return existing
            expr.slot = len(self.aggregates)
            self.aggregates.append(expr)
            return expr
        return map_children(
            expr, lambda c: self.bind(c, allow_agg, out_aliases, in_agg, allow_window))

    def resolve_outer(self, ref: ColumnRef, original: QueryError) -> None:
        """Resolve `ref` against enclosing queries (correlated reference)."""
        chain = [self]
        p, depth = self.parent, 1
        while p is not None:
            try:
                ref.key = p.scope.resolve(ref)
            except UnresolvedError:
                chain.append(p)
                p, depth = p.parent, depth + 1
                continue
            except QueryError as exc:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR", str(exc))
            ref.depth = depth
            for c in chain:
                c.correlated = True
            return
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE", str(original))

    @staticmethod
    def _alias_index(out_aliases: dict[str, int], name: str):
        if name in out_aliases:
            return out_aliases[name]
        hits = {v for k, v in out_aliases.items() if k.lower() == name.lower()}
        return hits.pop() if len(hits) == 1 else None

    def plan(self) -> Plan:
        q = self.q
        sources = [self.source(q.table)]
        joins = []
        for j in q.joins:
            alias, table = self.source(j.table)
            on = self.bind(j.on, allow_agg=False) if j.on is not None else None
            joins.append((j.kind, alias, table, on))

        # expand stars
        items: list[SelectItem] = []
        for it in q.items:
            if isinstance(it.expr, Star):
                matched = False
                for alias, table, names in self.scope.sources:
                    if it.expr.qualifier is not None and \
                            not Scope._matches(it.expr.qualifier, names):
                        continue
                    matched = True
                    for col in table.columns:
                        items.append(SelectItem(ColumnRef(alias, col, (alias, col)), col, col))
                if not matched:
                    raise QueryError(f"unknown table or alias: {it.expr.qualifier}")
            else:
                items.append(it)

        where = self.bind(q.where, allow_agg=False) if q.where is not None else None
        group_by = [self.bind(g, allow_agg=False) for g in q.group_by]

        select_exprs, names = [], []
        for it in items:
            e = it.expr
            if not (isinstance(e, ColumnRef) and e.key is not None):
                e = self.bind(e, allow_agg=True, allow_window=True)
            select_exprs.append(e)
            if it.alias is not None:
                names.append(it.alias)
            elif isinstance(e, ColumnRef):
                names.append(e.name)
            else:
                names.append(it.source_text)

        out_aliases = {it.alias: i for i, it in enumerate(items) if it.alias is not None}
        having = (self.bind(q.having, allow_agg=True, out_aliases=out_aliases)
                  if q.having is not None else None)
        if having is not None:
            for sub in walk(having):
                if isinstance(sub, OutputRef) and contains_window(select_exprs[sub.index]):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "window function results cannot be used in HAVING")

        order = []
        for o in q.order_by:
            e = o.expr
            if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if not 1 <= e.value <= len(select_exprs):
                    raise QueryError(f"ORDER BY position {e.value} is out of range")
                order.append((OutputRef(e.value - 1), o.desc))
                continue
            if isinstance(e, ColumnRef) and e.qualifier is None:
                idx = self._alias_index(out_aliases, e.name)
                if idx is not None:
                    order.append((OutputRef(idx), o.desc))
                    continue
            order.append((self.bind(e, allow_agg=True, out_aliases=out_aliases,
                                    allow_window=True), o.desc))

        grouped = bool(group_by) or bool(self.aggregates) or having is not None
        if grouped:
            def check(expr, clause):
                if isinstance(expr, (Aggregate, OutputRef, Literal, ScalarSubquery, Exists)):
                    return
                if isinstance(expr, ColumnRef) and expr.depth > 0:
                    return
                if any(same_expr(expr, g) for g in group_by):
                    return
                if isinstance(expr, ColumnRef):
                    raise QueryError(
                        f"column {expr.text()!r} in {clause} must appear in GROUP BY "
                        f"or be used in an aggregate function")
                if isinstance(expr, WindowFunc):
                    if expr.arg is not None:
                        check(expr.arg, clause)
                    for p in expr.spec.partition:
                        check(p, clause)
                    for o in expr.spec.order:
                        check(o.expr, clause)
                    return
                map_children(expr, lambda c: (check(c, clause), c)[1])

            for e in select_exprs:
                check(e, "SELECT")
            if having is not None:
                check(having, "HAVING")
            for e, _ in order:
                check(e, "ORDER BY")

        return Plan(
            sources=sources, joins=joins, where=where, group_by=group_by,
            grouped=grouped, aggregates=self.aggregates, select=select_exprs,
            names=names, having=having, order=order, distinct=q.distinct,
            limit=q.limit, offset=q.offset, windows=self.windows,
        )


# =========================================================================== execution


class Context:
    __slots__ = ("row", "aggs", "outputs", "wins")

    def __init__(self, row: dict, aggs: list | None = None):
        self.row = row
        self.aggs = aggs
        self.outputs: list | None = None
        self.wins: list | None = None


def _bool_result(r, negate):
    if r is None:
        return None
    return (not r) if negate else r


OUTER_ROWS: list[dict] = []  # rows of enclosing queries while running subqueries


def run_subquery(node, ctx: Context):
    if node.cache is not None and not node.prepared.correlated:
        return node.cache
    OUTER_ROWS.append(ctx.row)
    try:
        _, rows = node.prepared.execute()
    finally:
        OUTER_ROWS.pop()
    if not node.prepared.correlated:
        node.cache = rows
    return rows


def evaluate(expr, ctx: Context):
    if isinstance(expr, ColumnRef):
        if expr.depth:
            return OUTER_ROWS[-expr.depth].get(expr.key)
        return ctx.row.get(expr.key)
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, Aggregate):
        if ctx.aggs is None:
            raise QueryError("aggregate used outside of an aggregate context")
        return ctx.aggs[expr.slot]
    if isinstance(expr, OutputRef):
        return ctx.outputs[expr.index]
    if isinstance(expr, WindowFunc):
        return None if ctx.wins is None else ctx.wins[expr.slot]
    if isinstance(expr, BinOp):
        op = expr.op
        if op == "AND":
            a = truthy(evaluate(expr.left, ctx))
            if a is False:
                return False
            b = truthy(evaluate(expr.right, ctx))
            if b is False:
                return False
            return None if (a is None or b is None) else True
        if op == "OR":
            a = truthy(evaluate(expr.left, ctx))
            if a is True:
                return True
            b = truthy(evaluate(expr.right, ctx))
            if b is True:
                return True
            return None if (a is None or b is None) else False
        a = evaluate(expr.left, ctx)
        b = evaluate(expr.right, ctx)
        if op in COMPARE_OPS:
            return compare(op, a, b)
        if a is None or b is None:
            return None
        a, b = to_number(a), to_number(b)
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if op == "/":
            return None if b == 0 else a / b
        if op == "%":
            return None if b == 0 else a % b
        raise QueryError(f"unknown operator {op}")
    if isinstance(expr, UnaryOp):
        v = evaluate(expr.operand, ctx)
        if expr.op == "NOT":
            t = truthy(v)
            return None if t is None else not t
        return None if v is None else -to_number(v)
    if isinstance(expr, Like):
        return _bool_result(like_match(evaluate(expr.expr, ctx), evaluate(expr.pattern, ctx)),
                            expr.negate)
    if isinstance(expr, IsNull):
        return _bool_result(evaluate(expr.expr, ctx) is None, expr.negate)
    if isinstance(expr, InList):
        v = evaluate(expr.expr, ctx)
        if v is None:
            return None
        saw_null = False
        for it in expr.items:
            r = compare("=", v, evaluate(it, ctx))
            if r is True:
                return not expr.negate
            if r is None:
                saw_null = True
        return None if saw_null else expr.negate
    if isinstance(expr, Between):
        v = evaluate(expr.expr, ctx)
        lo = compare(">=", v, evaluate(expr.low, ctx))
        hi = compare("<=", v, evaluate(expr.high, ctx))
        if lo is False or hi is False:
            r = False
        elif lo is None or hi is None:
            r = None
        else:
            r = True
        return _bool_result(r, expr.negate)
    if isinstance(expr, ScalarSubquery):
        rows = run_subquery(expr, ctx)
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery returned {len(rows)} rows")
        return rows[0][0] if rows else None
    if isinstance(expr, Exists):
        return bool(run_subquery(expr, ctx))
    if isinstance(expr, InSubquery):
        rows = run_subquery(expr, ctx)
        if not rows:
            return expr.negate
        v = evaluate(expr.expr, ctx)
        if v is None:
            return None
        saw_null = False
        for r in rows:
            c = compare("=", v, r[0])
            if c is True:
                return not expr.negate
            if c is None:
                saw_null = True
        return None if saw_null else expr.negate
    raise QueryError(f"cannot evaluate expression {expr!r}")


def compute_aggregate(agg: Aggregate, rows: list[dict]):
    if agg.filter is not None:
        rows = [r for r in rows if truthy(evaluate(agg.filter, Context(r))) is True]
    if agg.arg is None:  # COUNT(*)
        return len(rows)
    values = []
    for r in rows:
        v = evaluate(agg.arg, Context(r))
        if v is not None:
            values.append(v)
    return aggregate_values(agg.func, values, agg.distinct)


def aggregate_values(f: str, values: list, distinct: bool = False):
    """Aggregate a list of non-NULL values."""
    if distinct:
        seen, uniq = set(), []
        for v in values:
            k = hash_key(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        values = uniq
    if f == "COUNT":
        return len(values)
    if not values:
        return None
    if f in ("SUM", "AVG"):
        nums = []
        for v in values:
            n = v if is_num(v) else _parse_number(str(v).strip())
            if n is None:
                raise QueryError(f"{f} requires numeric values, got {v!r}")
            nums.append(n)
        total = sum(nums)
        if f == "AVG":
            return total / len(nums)
        return round(total, 10) if isinstance(total, float) else total
    if f == "MIN":
        return min(values, key=sort_key)
    if f == "MAX":
        return max(values, key=sort_key)
    raise QueryError(f"unsupported aggregate {f}")


DEFAULT_FRAME = Frame("RANGE", FrameBound("UNBOUNDED PRECEDING"), FrameBound("CURRENT ROW"))


def validate_window(w: WindowFunc) -> None:
    frame = w.spec.frame
    if frame is None or frame.mode != "RANGE":
        return
    if any(b.offset is not None for b in (frame.start, frame.end)) and len(w.spec.order) != 1:
        raise WindowError("FRAME_ERROR",
                          "RANGE frames with an offset require exactly one ORDER BY column")


def _window_order_cmp(desc_flags: list[bool]):
    """Compare lists of ORDER BY values; NULLs sort last regardless of direction."""
    def cmp(a, b) -> int:
        for v1, v2, desc in zip(a, b, desc_flags):
            if v1 is None or v2 is None:
                if v1 is None and v2 is None:
                    continue
                return 1 if v1 is None else -1
            k1, k2 = sort_key(v1), sort_key(v2)
            if k1 == k2:
                continue
            r = -1 if k1 < k2 else 1
            return -r if desc else r
        return 0
    return cmp


def compute_windows(windows: list[WindowFunc], contexts: list) -> None:
    """Fill ctx.wins for every context. Each window re-sorts the current row order
    stably, so a window without ORDER BY sees rows in the order left by the
    previous window (matching sequential window evaluation in SQL engines)."""
    for ctx in contexts:
        ctx.wins = [None] * len(windows)
    order = list(range(len(contexts)))
    for w in windows:
        spec = w.spec
        parts: dict[tuple, list[int]] = {}
        for idx in order:
            ctx = contexts[idx]
            key = tuple(hash_key(evaluate(p, ctx)) for p in spec.partition)
            parts.setdefault(key, []).append(idx)
        cmp = _window_order_cmp([o.desc for o in spec.order])
        new_order: list[int] = []
        for members in parts.values():
            ovals = None
            if spec.order:
                okeys = {i: [evaluate(o.expr, contexts[i]) for o in spec.order] for i in members}
                members = sorted(members,
                                 key=functools.cmp_to_key(lambda a, b: cmp(okeys[a], okeys[b])))
                ovals = [okeys[i] for i in members]
            new_order.extend(members)
            results = _window_partition(w, contexts, members, ovals, cmp)
            for i, r in zip(members, results):
                contexts[i].wins[w.slot] = r
        order = new_order


def _window_partition(w: WindowFunc, contexts: list, members: list[int], ovals, cmp) -> list:
    m = len(members)
    peer_start = [0] * m
    peer_end = [m - 1] * m
    if ovals is not None:
        s = 0
        for i in range(1, m + 1):
            if i == m or cmp(ovals[i], ovals[i - 1]) != 0:
                for j in range(s, i):
                    peer_start[j], peer_end[j] = s, i - 1
                s = i

    f = w.func
    if f == "ROW_NUMBER":
        return [i + 1 for i in range(m)]
    if f == "RANK":
        return [peer_start[i] + 1 for i in range(m)]
    if f == "DENSE_RANK":
        out, dr = [], 0
        for i in range(m):
            if peer_start[i] == i:
                dr += 1
            out.append(dr)
        return out

    # aggregate window functions
    if w.arg is None:  # COUNT(*)
        vals = [1] * m
    else:
        vals = [evaluate(w.arg, contexts[i]) for i in members]
    if f in ("SUM", "AVG"):
        conv = []
        for v in vals:
            if v is None:
                conv.append(None)
                continue
            n = v if is_num(v) else _parse_number(str(v).strip())
            if n is None:
                raise QueryError(f"{f} requires numeric values, got {v!r}")
            conv.append(n)
        vals = conv

    frame = w.spec.frame or DEFAULT_FRAME
    bounds = [_frame_bounds(frame, i, m, peer_start, peer_end, ovals, w.spec.order)
              for i in range(m)]

    if not w.distinct and all(s == 0 for s, _ in bounds):
        prefix = _prefix_aggregates(f, vals)
        return [prefix[e + 1] if e >= 0 else prefix[0] for _, e in bounds]
    out = []
    for s, e in bounds:
        window_vals = [v for v in vals[s:e + 1] if v is not None] if s <= e else []
        out.append(aggregate_values(f, window_vals, w.distinct))
    return out


def _prefix_aggregates(f: str, vals: list) -> list:
    """prefix[k] = aggregate over vals[:k] (NULLs ignored)."""
    res = [0 if f == "COUNT" else None]
    count, total, best = 0, 0, None
    for v in vals:
        if v is not None:
            count += 1
            if f in ("SUM", "AVG"):
                total += v
            elif f == "MIN":
                if best is None or sort_key(v) < sort_key(best):
                    best = v
            elif f == "MAX":
                if best is None or sort_key(v) > sort_key(best):
                    best = v
        if f == "COUNT":
            res.append(count)
        elif count == 0:
            res.append(None)
        elif f == "SUM":
            res.append(round(total, 10) if isinstance(total, float) else total)
        elif f == "AVG":
            res.append(total / count)
        else:
            res.append(best)
    return res


def _frame_bounds(frame: Frame, i: int, m: int, peer_start, peer_end, ovals, order_items):
    """Return inclusive (start, end) partition indices of the frame for row i."""
    if frame.mode == "ROWS":
        def pos(b: FrameBound) -> int:
            if b.kind == "UNBOUNDED PRECEDING":
                return 0
            if b.kind == "UNBOUNDED FOLLOWING":
                return m - 1
            if b.kind == "CURRENT ROW":
                return i
            return i - b.offset if b.kind == "PRECEDING" else i + b.offset
        s, e = max(pos(frame.start), 0), min(pos(frame.end), m - 1)
        return s, e

    # RANGE
    start_b, end_b = frame.start, frame.end
    has_offset = start_b.offset is not None or end_b.offset is not None
    dist = None
    if has_offset:
        cur = ovals[i][0]
        if cur is None:
            dist = None
        else:
            desc = order_items[0].desc
            cur_n = _range_number(cur)

            def dist(j):
                v = ovals[j][0]
                if v is None:
                    return float("inf")
                d = _range_number(v) - cur_n
                return -d if desc else d

    def lo_index(b: FrameBound) -> int:
        if b.kind == "UNBOUNDED PRECEDING":
            return 0
        if b.kind == "CURRENT ROW" or dist is None:
            return peer_start[i]
        limit = -b.offset if b.kind == "PRECEDING" else b.offset
        for j in range(m):
            if dist(j) >= limit:
                return j
        return m

    def hi_index(b: FrameBound) -> int:
        if b.kind == "UNBOUNDED FOLLOWING":
            return m - 1
        if b.kind == "CURRENT ROW" or dist is None:
            return peer_end[i]
        limit = -b.offset if b.kind == "PRECEDING" else b.offset
        for j in range(m - 1, -1, -1):
            if dist(j) <= limit:
                return j
        return -1

    return lo_index(start_b), hi_index(end_b)


def _range_number(v):
    n = v if is_num(v) else _parse_number(str(v).strip())
    if n is None:
        raise WindowError("FRAME_ERROR", f"RANGE offset requires a numeric ORDER BY value, got {v!r}")
    return n


def table_rows(alias: str, table: Table) -> list[dict]:
    keys = [(alias, c) for c in table.columns]
    return [dict(zip(keys, r)) for r in table.rows]


def equi_join_keys(on, left_aliases: set[str], right_alias: str):
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, ColumnRef) \
            and isinstance(on.right, ColumnRef):
        l, r = on.left, on.right
        if l.depth or r.depth:
            return None
        if l.key[0] in left_aliases and r.key[0] == right_alias:
            return l, r
        if r.key[0] in left_aliases and l.key[0] == right_alias:
            return r, l
    return None


def do_join(left_rows, left_null, left_aliases, kind, alias, table, on):
    right_rows = table_rows(alias, table)
    right_null = {(alias, c): None for c in table.columns}
    result = []
    if kind == "CROSS":
        return [{**lr, **rr} for lr in left_rows for rr in right_rows]

    right_matched = [False] * len(right_rows)
    eq = equi_join_keys(on, left_aliases, alias)
    index = None
    if eq is not None:
        index = {}
        for i, rr in enumerate(right_rows):
            k = hash_key(rr[eq[1].key])
            if k is not None:
                index.setdefault(k, []).append(i)

    for lr in left_rows:
        matched = False
        if index is not None:
            k = hash_key(lr[eq[0].key])
            for i in (index.get(k, []) if k is not None else []):
                matched = True
                right_matched[i] = True
                result.append({**lr, **right_rows[i]})
        else:
            for i, rr in enumerate(right_rows):
                merged = {**lr, **rr}
                if truthy(evaluate(on, Context(merged))) is True:
                    matched = True
                    right_matched[i] = True
                    result.append(merged)
        if not matched and kind in ("LEFT", "FULL"):
            result.append({**lr, **right_null})
    if kind in ("RIGHT", "FULL"):
        for i, rr in enumerate(right_rows):
            if not right_matched[i]:
                result.append({**left_null, **rr})
    return result


def execute(plan: Plan) -> tuple[list[str], list[list[Any]]]:
    alias0, table0 = plan.sources[0]
    rows = table_rows(alias0, table0)
    aliases = {alias0}
    null_template = {(alias0, c): None for c in table0.columns}
    for kind, alias, table, on in plan.joins:
        rows = do_join(rows, dict(null_template), aliases, kind, alias, table, on)
        aliases.add(alias)
        for c in table.columns:
            null_template[(alias, c)] = None

    if plan.where is not None:
        rows = [r for r in rows if truthy(evaluate(plan.where, Context(r))) is True]

    if plan.grouped:
        groups: dict[tuple, list[dict]] = {}
        if plan.group_by:
            for r in rows:
                ctx = Context(r)
                key = tuple(hash_key(evaluate(g, ctx)) for g in plan.group_by)
                groups.setdefault(key, []).append(r)
        else:
            groups[()] = rows
        contexts = []
        for grows in groups.values():
            aggs = [compute_aggregate(a, grows) for a in plan.aggregates]
            rep = grows[0] if grows else dict(null_template)
            contexts.append(Context(rep, aggs))
    else:
        contexts = [Context(r) for r in rows]

    if plan.having is not None:
        for ctx in contexts:
            ctx.outputs = [evaluate(e, ctx) for e in plan.select]
        contexts = [c for c in contexts if truthy(evaluate(plan.having, c)) is True]

    if plan.windows:
        compute_windows(plan.windows, contexts)

    for ctx in contexts:
        ctx.outputs = [evaluate(e, ctx) for e in plan.select]

    if plan.distinct:
        seen, uniq = set(), []
        for c in contexts:
            k = tuple(hash_key(v) for v in c.outputs)
            if k not in seen:
                seen.add(k)
                uniq.append(c)
        contexts = uniq

    if plan.order:
        keyed = [(c, [evaluate(e, c) for e, _ in plan.order]) for c in contexts]
        # stable multi-key sort: apply from the last key to the first
        for idx in range(len(plan.order) - 1, -1, -1):
            keyed.sort(key=lambda kv: sort_key(kv[1][idx]), reverse=plan.order[idx][1])
        contexts = [c for c, _ in keyed]

    start = plan.offset or 0
    end = None if plan.limit is None else start + plan.limit
    contexts = contexts[start:end]
    return plan.names, [c.outputs for c in contexts]


# =========================================================================== statements / CTEs

MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class CteEnv(dict):
    """Table environment that includes CTE definitions."""


def dedupe_rows(rows: list, seen: set | None = None) -> list:
    seen = set() if seen is None else seen
    out = []
    for r in rows:
        k = tuple(hash_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def combine_results(results: list, ops: list) -> tuple[list, list]:
    names, rows = results[0]
    rows = list(rows)
    for op, (n2, r2) in zip(ops, results[1:]):
        if len(n2) != len(names):
            raise QueryError("each UNION query must have the same number of columns")
        rows.extend(r2)
        if op == "UNION":
            rows = dedupe_rows(rows)
    return names, rows


class Prepared:
    """A planned statement that can be executed (repeatedly)."""

    def __init__(self, stmt: Statement, tables: dict, parent: Planner | None = None):
        env = build_env(stmt, tables)
        self.planners = [Planner(q, env, parent) for q in stmt.body.parts]
        self.plans = [p.plan() for p in self.planners]
        self.ops = stmt.body.ops
        self.names = self.plans[0].names
        for plan in self.plans[1:]:
            if len(plan.names) != len(self.names):
                raise QueryError("each UNION query must have the same number of columns")

    @property
    def correlated(self) -> bool:
        return any(p.correlated for p in self.planners)

    def execute(self) -> tuple[list, list]:
        return combine_results([execute(p) for p in self.plans], self.ops)


def _with_name(env: dict, name: str, table: Table | None) -> CteEnv:
    out = CteEnv(env)
    for k in [k for k in out if k.lower() == name.lower()]:
        del out[k]
    if table is not None:
        out[name] = table
    return out


def build_env(stmt: Statement, tables: dict) -> dict:
    if not stmt.ctes:
        return tables
    env = CteEnv(tables)
    ctes = []
    for cte in stmt.ctes:
        base = None
        try:
            base = lookup_table(tables, cte.name)
        except QueryError:
            pass
        t = CteTable(cte, stmt.recursive, base)
        ctes.append(t)
        env = _with_name(env, cte.name, t)
    for t in ctes:
        # a non-recursive CTE referencing its own name sees the underlying table
        t.env = env if t.recursive else _with_name(env, t.cte.name, t.base)
    return env


def references_table(node, name: str) -> bool:
    lname = name.lower()

    def visit(n) -> bool:
        if isinstance(n, TableRef):
            if n.subquery is None and n.name.lower() == lname:
                return True
            return n.subquery is not None and visit(n.subquery)
        if isinstance(n, Statement):
            if any(c.name.lower() == lname for c in n.ctes):
                return False  # shadowed
            return any(visit(c.body) for c in n.ctes) or visit(n.body)
        if isinstance(n, (list, tuple)):
            return any(visit(x) for x in n)
        if hasattr(n, "__dataclass_fields__") and not isinstance(n, (Table, Prepared)):
            return any(visit(getattr(n, f)) for f in n.__dataclass_fields__
                       if f not in ("prepared", "cache"))
        return False

    return visit(node)


class CteTable(Table):
    """A table whose rows come from a CTE, materialised on first use."""

    def __init__(self, cte: CTE, recursive: bool, base: Table | None):
        super().__init__(cte.name)
        self.cte = cte
        self.recursive = recursive and references_table(cte.body.body, cte.name)
        self.base = base
        self.env: dict = {}
        self.loading = False

    def load(self) -> None:
        if self.rows is not None:
            return
        if self.loading:
            raise CteError("CYCLIC_REFERENCE",
                           f"CTE {self.cte.name!r} references itself through a cycle")
        self.loading = True
        try:
            if self.recursive:
                names, rows = self._run_recursive()
            else:
                names, rows = Prepared(self.cte.body, self.env).execute()
                names = self._rename(names)
        finally:
            self.loading = False
        self.columns, self.rows = list(names), [list(r) for r in rows]

    def _rename(self, names: list) -> list:
        cols = self.cte.columns
        if cols is None:
            return list(names)
        if len(cols) != len(names):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE {self.cte.name!r} has {len(cols)} column names "
                           f"but its query returns {len(names)} columns")
        return list(cols)

    def _run_recursive(self) -> tuple[list, list]:
        body = self.cte.body
        if body.ctes:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {self.cte.name!r} cannot have a nested WITH clause")
        parts = body.body.parts
        name = self.cte.name
        refs = [references_table(q, name) for q in parts]
        if refs[0] or all(refs) or not body.body.ops:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {name!r} must be '<anchor> UNION [ALL] <recursive>'")
        distinct = "UNION" in body.body.ops
        anchor_env = _with_name(self.env, name, self.base)
        anchor_parts = [q for q, r in zip(parts, refs) if not r]
        rec_parts = [q for q, r in zip(parts, refs) if r]
        anchor_results = [execute(Planner(q, anchor_env).plan()) for q in anchor_parts]
        names, rows = combine_results(anchor_results, ["UNION ALL"] * (len(anchor_parts) - 1))
        names = self._rename(names)
        seen: set = set()
        if distinct:
            rows = dedupe_rows(rows, seen)
        work = Table(name, columns=list(names), rows=[])
        rec_env = _with_name(self.env, name, work)
        rec_plans = [Planner(q, rec_env).plan() for q in rec_parts]
        for plan in rec_plans:
            if len(plan.names) != len(names):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"recursive member of CTE {name!r} returns "
                               f"{len(plan.names)} columns, expected {len(names)}")
        result = list(rows)
        working = rows
        iterations = 0
        while working:
            iterations += 1
            if iterations > MAX_RECURSION_DEPTH or len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"recursive CTE {name!r} exceeded the maximum recursion "
                               f"depth of {MAX_RECURSION_DEPTH}")
            work.rows = [list(r) for r in working]
            new = []
            for plan in rec_plans:
                new.extend(execute(plan)[1])
            if distinct:
                new = dedupe_rows(new, seen)
            result.extend(new)
            working = new
        return names, result


# =========================================================================== output


def to_markdown(header: list[str], rows: list[list[Any]]) -> str:
    def esc(s: str) -> str:
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    head = [esc(h) for h in header]
    body = [[esc(format_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in head]
    for r in body:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(head, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(v.ljust(w) for v, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path: Path, header: list[str], rows: list[list[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


# =========================================================================== CLI


def read_sql_arg(arg: str) -> str:
    candidate = arg.strip()
    if candidate and "\n" not in candidate and len(candidate) < 4096:
        try:
            p = Path(candidate)
            if p.is_file():
                return p.read_text(encoding="utf-8")
        except (OSError, ValueError):
            pass
    return arg


def run(data: str, sql_arg: str, out: str | None, sharded: list[str] | None = None) -> int:
    sql = read_sql_arg(sql_arg)
    if not sql.strip():
        raise QueryError("empty query")
    stmt = Parser(sql).parse()
    tables = discover_tables(Path(data))
    add_sharded_tables(tables, sharded or [])
    header, rows = Prepared(stmt, tables).execute()
    sys.stdout.write(to_markdown(header, rows) + "\n")
    if out:
        write_csv(Path(out), header, rows)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run read-only SQL over a directory of CSV files.")
    parser.add_argument("--data", required=True, help="directory containing CSV files")
    parser.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    parser.add_argument("--out", help="optional path to write the result as CSV")
    parser.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                        help="merge files matching GLOB (lexicographic order) into TABLE; repeatable")
    args = parser.parse_args(argv)
    try:
        return run(args.data, args.sql, args.out, args.sharded)
    except QueryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.exit_code
    except RecursionError:
        print("Error: query is too deeply nested", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
