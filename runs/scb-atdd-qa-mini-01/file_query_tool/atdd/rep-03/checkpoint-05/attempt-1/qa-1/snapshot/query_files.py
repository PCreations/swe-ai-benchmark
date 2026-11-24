#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV, TSV, JSON, JSONL and Parquet files (optionally gz/bz2 compressed)."""
import argparse
import bz2
import csv
import datetime
import glob
import decimal
import gzip
import io
import json
import os
import re
import sys


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""
    code = 3

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""
    code = 4

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""
    code = 5

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "CROSS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
# words that are never taken as implicit aliases
RESERVED_WORDS = {"UNION", "INTERSECT", "EXCEPT", "WITH"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+\.\d*|\.\d+|\d+)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+/%-])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "text")

    def __init__(self, kind, value, text):
        self.kind = kind
        self.value = value
        self.text = text

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character {sql[pos]!r} at position {pos}")
        pos = m.end()
        kind = m.lastgroup
        text = m.group()
        if kind == "ws":
            continue
        if kind == "number":
            value = float(text) if "." in text else int(text)
            toks.append(Tok("number", value, text))
        elif kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), text))
        elif kind == "qident":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            toks.append(Tok("ident", inner, text))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, text))
            else:
                toks.append(Tok("ident", text, text))
        else:
            toks.append(Tok("op", "!=" if text == "<>" else ("=" if text == "==" else text), text))
    toks.append(Tok("eof", None, ""))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Col:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier
        self.name = name

    def label(self):
        return self.name

    def text(self):
        return f"{self.qualifier}.{self.name}" if self.qualifier else self.name


class Lit:
    def __init__(self, value, raw):
        self.value = value
        self.raw = raw

    def label(self):
        return self.raw

    def text(self):
        return self.raw


class Agg:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter  # optional FILTER (WHERE ...) condition

    def label(self):
        return self.text()

    def text(self):
        inner = "*" if self.arg is None else self.arg.text()
        if self.distinct:
            inner = "DISTINCT " + inner
        s = f"{self.func}({inner})"
        if self.filter is not None:
            s += f" FILTER (WHERE {self.filter.text()})"
        return s


class Subquery:
    """A parenthesised SELECT used as a scalar value."""

    def __init__(self, stmt, raw):
        self.stmt = stmt
        self.raw = raw

    def label(self):
        return self.raw

    def text(self):
        return self.raw


class Exists:
    def __init__(self, stmt, raw):
        self.stmt = stmt
        self.raw = raw

    def label(self):
        return self.raw

    def text(self):
        return self.raw


class InSub:
    """expr IN (SELECT ...)."""

    def __init__(self, expr, stmt, raw):
        self.expr = expr
        self.stmt = stmt
        self.raw = raw

    def label(self):
        return self.text()

    def text(self):
        return f"{self.expr.text()} IN ({self.raw})"


class SetOp:
    """left UNION [ALL] right."""

    def __init__(self, left, right, all_):
        self.left = left
        self.right = right
        self.all = all_


class CteDef:
    def __init__(self, name, columns, body):
        self.name = name
        self.columns = columns
        self.body = body


class WithStmt:
    def __init__(self, recursive, ctes, body):
        self.recursive = recursive
        self.ctes = ctes
        self.body = body


class BinOp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def label(self):
        return self.text()

    def text(self):
        return f"{self.left.text()} {self.op} {self.right.text()}"


class Not:
    def __init__(self, expr):
        self.expr = expr

    def label(self):
        return self.text()

    def text(self):
        return f"NOT {self.expr.text()}"


class Like:
    def __init__(self, expr, pattern, negate):
        self.expr = expr
        self.pattern = pattern
        self.negate = negate

    def label(self):
        return self.text()

    def text(self):
        return f"{self.expr.text()} {'NOT ' if self.negate else ''}LIKE {self.pattern.text()}"


class IsNull:
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate

    def label(self):
        return self.text()

    def text(self):
        return f"{self.expr.text()} IS {'NOT ' if self.negate else ''}NULL"


class Window:
    """A window function call: func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, distinct, partition, order, frame, raw):
        self.func = func
        self.arg = arg  # None means '*' or no argument (ranking)
        self.distinct = distinct
        self.partition = partition  # list of exprs
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, start, end); bound = (kind, n)
        self.raw = raw

    def label(self):
        return self.raw

    def text(self):
        return self.raw


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias) or (Star, None)
        self.from_table = None  # (table_name, alias)
        self.joins = []  # (kind, table_name, alias, on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.i = 0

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
            self.i += 1
            return True
        return False

    def accept_op(self, op):
        if self.is_op(op):
            self.i += 1
            return True
        return False

    def expect_kw(self, name):
        if not self.accept_kw(name):
            raise QueryError(f"Expected {name} but found {self.peek().text or 'end of query'!r}")

    def expect_op(self, op):
        if not self.accept_op(op):
            raise QueryError(f"Expected {op!r} but found {self.peek().text or 'end of query'!r}")

    def expect_ident(self):
        t = self.peek()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {t.text or 'end of query'!r}")
        self.i += 1
        return t.value

    def parse(self):
        stmt = self.parse_statement()
        self.accept_op(";")
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.peek().text!r}")
        return stmt

    def starts_select(self, k=0):
        return self.is_kw("SELECT", k=k) or self.is_word("WITH", k=k)

    def raw_text(self, start, end):
        return " ".join(t.text for t in self.toks[start:end])

    def parse_statement(self):
        if self.is_word("WITH"):
            return self.parse_with()
        return self.parse_compound()

    def parse_compound(self):
        left = self.parse_select()
        while self.is_word("UNION"):
            self.i += 1
            all_ = self.accept_word("ALL")
            if not self.is_kw("SELECT"):
                raise QueryError(f"Expected SELECT after UNION but found "
                                 f"{self.peek().text or 'end of query'!r}")
            left = SetOp(left, self.parse_select(), all_)
        return left

    def parse_with(self):
        def bad(msg):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"{msg} but found {self.peek().text or 'end of query'!r}")
        self.i += 1  # WITH
        recursive = self.accept_word("RECURSIVE")
        ctes = []
        while True:
            if self.peek().kind != "ident":
                bad("Expected CTE name")
            name = self.next().value
            if any(c.name.lower() == name.lower() for c in ctes):
                raise CteError("INVALID_CTE_SYNTAX", f"CTE {name!r} is defined more than once")
            cols = None
            if self.accept_op("("):
                cols = []
                while True:
                    if self.peek().kind != "ident":
                        bad("Expected column name in CTE column list")
                    cols.append(self.next().value)
                    if not self.accept_op(","):
                        break
                if not self.accept_op(")"):
                    bad("Expected ')' after CTE column list")
            if not self.accept_kw("AS"):
                bad(f"Expected AS after CTE name {name!r}")
            if not self.accept_op("("):
                bad(f"Expected '(' after AS in CTE {name!r}")
            if not self.starts_select():
                bad(f"Expected SELECT in CTE {name!r}")
            body = self.parse_statement()
            if not self.accept_op(")"):
                bad(f"Expected ')' to close CTE {name!r}")
            ctes.append(CteDef(name, cols, body))
            if not self.accept_op(","):
                break
        if not self.starts_select():
            bad("Expected main query after WITH clause")
        return WithStmt(recursive, ctes, self.parse_statement())

    def parse_select(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select.append(self.parse_select_item())
        while self.accept_op(","):
            q.select.append(self.parse_select_item())
        self.expect_kw("FROM")
        q.from_table = self.parse_table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER") and self.is_kw("JOIN", k=1):
                kind = "INNER"
                self.i += 1
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
                if not self.is_kw("JOIN"):
                    raise QueryError(f"Expected JOIN after {kind}")
            if kind is None:
                break
            self.expect_kw("JOIN")
            name, alias = self.parse_table_ref()
            self.expect_kw("ON")
            on = self.parse_expr()
            q.joins.append((kind, name, alias, on))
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
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.parse_nonneg_int("OFFSET")
        return q

    def parse_nonneg_int(self, what):
        t = self.next()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return t.value

    def parse_select_item(self):
        if self.accept_op("*"):
            return (Star(), None)
        if self.peek().kind == "ident" and self.is_op(".", k=1) and self.is_op("*", k=2):
            q = self.next().value
            self.i += 2
            return (Star(q), None)
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind not in ("ident", "string", "kw"):
                raise QueryError("Expected alias after AS")
            alias = t.value if t.kind != "kw" else t.text
        elif self.peek().kind in ("ident", "string") and not self.is_reserved():
            alias = self.next().value
        return (expr, alias)

    def is_reserved(self, k=0):
        t = self.peek(k)
        return (t.kind == "ident" and t.text.upper() in RESERVED_WORDS)

    def parse_table_ref(self):
        if self.is_op("(") and self.starts_select(1):
            self.i += 1
            stmt = self.parse_statement()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_ident()
            elif self.peek().kind == "ident" and not self.is_reserved():
                alias = self.next().value
            return (stmt, alias)
        parts = [self.expect_ident()]
        while self.is_op(".") and self.peek(1).kind == "ident":
            self.i += 1
            parts.append(self.next().value)
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident" and not self.is_reserved():
            alias = self.next().value
        return (name, alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    # boolean / value expressions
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

    def is_in_kw(self, k):
        t = self.peek(k)
        return (t.kind == "ident" and t.text.upper() == "IN"
                and not t.text.startswith(('"', '`', '['))
                and self.is_op("(", k=k + 1))

    def parse_comparison(self):
        left = self.parse_additive()
        t = self.peek()
        if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.i += 1
            return BinOp(t.value, left, self.parse_additive())
        if self.is_in_kw(0) or (self.is_kw("NOT") and self.is_in_kw(1)):
            neg = self.accept_kw("NOT")
            self.i += 1  # IN
            self.expect_op("(")
            if self.starts_select():
                start = self.i
                stmt = self.parse_statement()
                expr = InSub(left, stmt, self.raw_text(start, self.i))
                self.expect_op(")")
                return Not(expr) if neg else expr
            items = [self.parse_additive()]
            while self.accept_op(","):
                items.append(self.parse_additive())
            self.expect_op(")")
            expr = BinOp("=", left, items[0])
            for it in items[1:]:
                expr = BinOp("OR", expr, BinOp("=", left, it))
            return Not(expr) if neg else expr
        if self.is_kw("NOT") and self.is_kw("LIKE", k=1):
            self.i += 2
            return Like(left, self.parse_additive(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.parse_additive(), False)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_additive(self):
        left = self.parse_mul()
        while self.is_op("+", "-"):
            op = self.next().value
            left = BinOp(op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("-") and self.peek(1).kind != "number":
            self.i += 1
            return BinOp("-", Lit(0, "0"), self.parse_unary())
        if self.is_op("+"):
            self.i += 1
        return self.parse_operand()

    def parse_operand(self):
        t = self.peek()
        if self.is_op("(") and self.starts_select(1):
            start = self.i
            self.i += 1
            stmt = self.parse_statement()
            self.expect_op(")")
            return Subquery(stmt, self.raw_text(start, self.i))
        if (t.kind == "ident" and t.text.upper() == "EXISTS" and self.is_op("(", k=1)
                and self.starts_select(2)):
            start = self.i
            self.i += 2
            stmt = self.parse_statement()
            self.expect_op(")")
            return Exists(stmt, self.raw_text(start, self.i))
        if self.accept_op("("):
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "number":
            self.i += 1
            return Lit(t.value, t.text)
        if t.kind == "op" and t.value == "-" and self.peek(1).kind == "number":
            self.i += 1
            n = self.next()
            return Lit(-n.value, "-" + n.text)
        if t.kind == "string":
            self.i += 1
            return Lit(t.value, t.text)
        if t.kind == "kw" and t.value == "NULL":
            self.i += 1
            return Lit(None, "NULL")
        if t.kind == "ident":
            if t.value.upper() in AGGREGATES and self.is_op("(", k=1):
                return self.parse_aggregate()
            if t.value.upper() in RANKING and self.is_op("(", k=1):
                return self.parse_ranking()
            self.i += 1
            if self.is_op(".") and self.peek(1).kind == "ident":
                self.i += 1
                name = self.next().value
                return Col(t.value, name)
            return Col(None, t.value)
        raise QueryError(f"Unexpected token {t.text or 'end of query'!r}")

    def parse_aggregate(self):
        start = self.i
        func = self.next().value.upper()
        self.expect_op("(")
        distinct = self.accept_kw("DISTINCT")
        if self.accept_op("*"):
            if func != "COUNT":
                raise QueryError(f"{func}(*) is not allowed")
            arg = None
        else:
            arg = self.parse_additive()
            if self.contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside another function")
        self.expect_op(")")
        flt = None
        if self.is_word("FILTER") and self.is_op("(", k=1):
            self.i += 2
            self.expect_kw("WHERE")
            flt = self.parse_expr()
            self.expect_op(")")
        if self.is_word("OVER"):
            if flt is not None:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "FILTER is not supported on window functions")
            return self.parse_over(func, arg, distinct, start)
        return Agg(func, arg, distinct, flt)

    # -- window functions --
    def is_word(self, word, k=0):
        t = self.peek(k)
        if t.kind == "kw":
            return t.value == word
        return (t.kind == "ident" and t.text.upper() == word)

    def accept_word(self, word):
        if self.is_word(word):
            self.i += 1
            return True
        return False

    def expect_word(self, word, kind="INVALID_WINDOW_SPEC"):
        if not self.accept_word(word):
            raise WindowError(kind, f"Expected {word} but found "
                                    f"{self.peek().text or 'end of query'!r}")

    @staticmethod
    def contains_window(expr):
        if isinstance(expr, Window):
            return True
        if isinstance(expr, BinOp):
            return Parser.contains_window(expr.left) or Parser.contains_window(expr.right)
        if isinstance(expr, (Not, IsNull)):
            return Parser.contains_window(expr.expr)
        if isinstance(expr, Like):
            return Parser.contains_window(expr.expr) or Parser.contains_window(expr.pattern)
        if isinstance(expr, Agg):
            return expr.arg is not None and Parser.contains_window(expr.arg)
        return False

    def parse_ranking(self):
        start = self.i
        func = self.next().value.upper()
        self.expect_op("(")
        if not self.accept_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
        if not self.is_word("OVER"):
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
        return self.parse_over(func, None, False, start)

    def _wrap(self, fn):
        try:
            return fn()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))

    def parse_over(self, func, arg, distinct, start):
        self.expect_word("OVER")
        if not self.accept_op("("):
            raise WindowError("INVALID_WINDOW_SPEC", "Expected '(' after OVER")
        partition, order, frame = [], [], None
        if self.accept_word("PARTITION"):
            self.expect_word("BY")
            partition.append(self._wrap(self.parse_expr))
            while self.accept_op(","):
                partition.append(self._wrap(self.parse_expr))
        if self.accept_word("ORDER"):
            self.expect_word("BY")
            order.append(self._wrap(self.parse_order_item))
            while self.accept_op(","):
                order.append(self._wrap(self.parse_order_item))
        if self.is_word("ROWS") or self.is_word("RANGE"):
            frame = self.parse_frame()
        if not self.accept_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Unexpected token {self.peek().text or 'end of query'!r} in OVER clause")
        for e in partition + [e for e, _ in order]:
            if self.contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested in a window specification")
        raw = " ".join(t.text for t in self.toks[start:self.i])
        raw = raw.replace("( ", "(").replace(" )", ")").replace(" (", "(").replace(" ,", ",")
        raw = raw.replace(")OVER(", ") OVER (")
        return Window(func, arg, distinct, partition, order, frame, raw)

    def parse_bound(self):
        t = self.peek()
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("UNBOUNDED_PRECEDING", None)
            if self.accept_word("FOLLOWING"):
                return ("UNBOUNDED_FOLLOWING", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_word("CURRENT"):
            self.expect_word("ROW", "FRAME_ERROR")
            return ("CURRENT_ROW", 0)
        if t.kind == "number":
            self.i += 1
            if self.accept_word("PRECEDING"):
                return ("PRECEDING", t.value)
            if self.accept_word("FOLLOWING"):
                return ("FOLLOWING", t.value)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", f"Invalid frame bound {t.text or 'end of query'!r}")

    def parse_frame(self):
        mode = self.next().text.upper()
        if self.accept_word("BETWEEN"):
            start = self.parse_bound()
            self.expect_word("AND", "FRAME_ERROR")
            end = self.parse_bound()
        else:
            start = self.parse_bound()
            end = ("CURRENT_ROW", 0)
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if bound_rank(start) > bound_rank(end):
            raise WindowError("FRAME_ERROR", "Frame start cannot come after frame end")
        return (mode, start, end)


def bound_rank(b):
    kind, n = b
    if kind == "UNBOUNDED_PRECEDING":
        return float("-inf")
    if kind == "PRECEDING":
        return -n
    if kind == "CURRENT_ROW":
        return 0
    if kind == "FOLLOWING":
        return n
    return float("inf")


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

FORMATS = (".parquet", ".jsonl", ".json", ".csv", ".tsv")
COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(fname):
    """Return (stem, format, compression) or None if not a supported file."""
    low = fname.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[: -len(c)]
            fname = fname[: -len(c)]
            break
    for fmt in FORMATS:
        if low.endswith(fmt) and len(low) > len(fmt):
            return fname[: -len(fmt)], fmt, comp
    return None


def table_name_for(rel_dir, stem):
    dirs = [] if rel_dir in ("", ".") else rel_dir.split(os.sep)
    return ".".join(dirs + [stem.replace(".", "_")])


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_filename(f)
            if info is None:
                continue
            stem, fmt, comp = info
            full = os.path.join(root, f)
            rel_dir = os.path.relpath(root, data_dir)
            tables.setdefault(table_name_for(rel_dir, stem), []).append((full, fmt, comp))
    # deterministic ordering: files of a table are read in file-name order
    for name, lst in tables.items():
        lst.sort(key=lambda t: os.path.basename(t[0]))
    return tables


def parse_sharded(specs):
    """Map table name -> list of (path, format, compression) from
    ``<table>=<glob>`` specs. Files are taken in lexicographic path order."""
    tables = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value {spec!r}; expected <table>=<glob>")
        files = []
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_filename(os.path.basename(path))
            if info is None:
                raise QueryError(f"Unsupported file format for shard {path}")
            _, fmt, comp = info
            files.append((path, fmt, comp))
        tables.setdefault(name, []).extend(files)
    return tables


def _parse_int(s):
    try:
        if re.fullmatch(r"[+-]?\d+", s):
            return int(s)
    except ValueError:
        pass
    return None


def _parse_float(s):
    try:
        return float(s)
    except ValueError:
        return None


_NULL_TEXTS = ("", "NULL", "null")


def _is_null_text(cell):
    """Empty CSV/TSV cells and the literal NULL marker are SQL NULL."""
    return cell.strip() in _NULL_TEXTS


class Text(str):
    """Marker for raw text cells (from CSV/TSV) that need type inference."""


def _open_bytes(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_text(path, comp):
    try:
        with _open_bytes(path, comp) as f:
            data = f.read()
    except (OSError, EOFError) as e:
        raise QueryError(f"Cannot read file {path}: {e}")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError(f"File {path} is not valid UTF-8 text")


def _load_delimited(path, comp, delimiter):
    text = _read_text(path, comp)
    if text.strip() == "":
        # empty file (e.g. an empty shard): no schema, no rows
        return [], []
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        return [], []
    except csv.Error as e:
        raise QueryError(f"Cannot parse {path}: {e}")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise QueryError(f"File {path} has no header")
    rows = []
    try:
        for r in reader:
            if not r or all(c.strip() == "" for c in r) and len(r) <= 1:
                continue
            r = list(r) + [""] * (len(header) - len(r))
            rows.append([Text(c) for c in r[: len(header)]])
    except csv.Error as e:
        raise QueryError(f"Cannot parse {path}: {e}")
    return header, rows


def _json_scalar(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return v


def _records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Unsupported JSON structure in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_json_scalar(rec.get(k)) for k in header] for rec in records]
    return header, rows


def _load_json(path, comp):
    text = _read_text(path, comp)
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise QueryError(f"Invalid JSON in {path}: {e}")
    if isinstance(obj, list):
        return _records_to_table(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, list) for v in obj.values()):
            header = list(obj.keys())
            n = max(len(v) for v in obj.values())
            cols = [list(v) + [None] * (n - len(v)) for v in obj.values()]
            rows = [[_json_scalar(cols[c][i]) for c in range(len(header))] for i in range(n)]
            return header, rows
        if not obj:
            raise QueryError(f"File {path} has no columns")
        return _records_to_table([obj], path)
    raise QueryError(f"Unsupported JSON structure in {path}")


def _load_jsonl(path, comp):
    text = _read_text(path, comp)
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError(f"Invalid JSON on line {lineno} of {path}: {e}")
    return _records_to_table(records, path)


def _parquet_value(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    return str(v)


def _load_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        if comp is None:
            table = pq.read_table(path)
        else:
            with _open_bytes(path, comp) as f:
                table = pq.read_table(io.BytesIO(f.read()))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError(f"Cannot read Parquet file {path}: {e}")
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(len(header))]
    rows = [[_parquet_value(c[i]) for c in cols] for i in range(table.num_rows)]
    return header, rows


def load_file(path, fmt, comp):
    if fmt == ".csv":
        return _load_delimited(path, comp, ",")
    if fmt == ".tsv":
        return _load_delimited(path, comp, "\t")
    if fmt == ".json":
        return _load_json(path, comp)
    if fmt == ".jsonl":
        return _load_jsonl(path, comp)
    if fmt == ".parquet":
        return _load_parquet(path, comp)
    raise QueryError(f"Unsupported file format {fmt}")


def load_table(files):
    header = None
    raw_rows = []
    first_path = None
    for path, fmt, comp in files:
        h, rows = load_file(path, fmt, comp)
        if not h and not rows:
            # empty file contributes neither schema nor rows
            continue
        if header is None:
            header, first_path = h, path
        elif h != header:
            raise QueryError(
                f"Files {first_path} and {path} define the same table with different columns"
            )
        raw_rows.extend(rows)
    if header is None:
        # no files (e.g. a shard glob matching nothing): empty table, no schema
        return [], []
    ncols = len(header)
    converters = []
    for ci in range(ncols):
        vals = [r[ci].strip() for r in raw_rows
                if isinstance(r[ci], Text) and not _is_null_text(r[ci])]
        if vals and all(_parse_int(v) is not None for v in vals):
            converters.append(int)
        elif vals and all(_parse_float(v) is not None for v in vals):
            converters.append(float)
        else:
            converters.append(None)
    rows = []
    for r in raw_rows:
        row = []
        for ci in range(ncols):
            cell = r[ci]
            if isinstance(cell, Text):
                if _is_null_text(cell):
                    cell = None
                elif converters[ci] is not None:
                    cell = converters[ci](cell.strip())
                else:
                    cell = str(cell)
            row.append(cell)
        rows.append(row)
    return header, rows


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

class Source:
    def __init__(self, index, table, alias, columns):
        self.index = index
        self.table = table
        self.alias = alias
        self.columns = columns
        self.colmap = {}
        for i, c in enumerate(columns):
            self.colmap.setdefault(c.lower(), i)

    def names(self):
        names = {self.table.lower(), self.table.split(".")[-1].lower()}
        if self.alias:
            names = {self.alias.lower()}
            names.add(self.table.lower())
        return names


class Context:
    """Shared state for one query run: data files and loaded-table cache."""

    def __init__(self, tables):
        self.tables = tables
        self.lower = {k.lower(): v for k, v in tables.items()}
        self.cache = {}
        self.accessed = set()

    def load(self, name):
        files = self.tables.get(name)
        if files is None:
            files = self.lower.get(name.lower())
        if files is None:
            return None
        key = name.lower()
        if key not in self.cache:
            self.cache[key] = load_table(files)
        return self.cache[key]


PENDING = object()  # CTE defined later in the same WITH clause
SELF = object()     # the (non-recursive) CTE currently being defined


def _dedupe(rows, seen=None):
    seen = set() if seen is None else seen
    out = []
    for r in rows:
        k = tuple(hashable(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def _rename(cte, header):
    if cte.columns is None:
        return list(header)
    if len(cte.columns) != len(header):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE {cte.name!r} has {len(cte.columns)} column names but its "
                       f"query returns {len(header)} columns")
    return list(cte.columns)


def run_statement(stmt, ctx, env, outer=None):
    """Execute a statement; return (header, rows, used_outer)."""
    if isinstance(stmt, WithStmt):
        env = dict(env)
        used = False
        names = [c.name.lower() for c in stmt.ctes]
        for i, cte in enumerate(stmt.ctes):
            h, rows, u = materialize_cte(cte, stmt.recursive, ctx, env, outer, names[i + 1:])
            env[cte.name.lower()] = (h, rows)
            used = used or u
        h, rows, u = run_statement(stmt.body, ctx, env, outer)
        return h, rows, used or u
    if isinstance(stmt, SetOp):
        hl, rl, ul = run_statement(stmt.left, ctx, env, outer)
        hr, rr, ur = run_statement(stmt.right, ctx, env, outer)
        if len(hl) != len(hr):
            raise QueryError("Each UNION query must have the same number of columns")
        rows = rl + rr
        if not stmt.all:
            rows = _dedupe(rows)
        return hl, rows, ul or ur
    ex = Executor(stmt, ctx, env, outer)
    h, rows = ex.run()
    return h, rows, ex.used_outer


def materialize_cte(cte, recursive, ctx, env, outer, later):
    name = cte.name.lower()
    base = dict(env)
    for n in later:
        # a CTE from an enclosing WITH keeps priority; otherwise mark as pending
        if not isinstance(env.get(n), tuple):
            base[n] = PENDING
    base[name] = SELF
    if not (recursive and isinstance(cte.body, SetOp)):
        h, rows, used = run_statement(cte.body, ctx, base, outer)
        return _rename(cte, h), rows, used

    h, rows, used = run_statement(cte.body.left, ctx, base, outer)
    header = _rename(cte, h)
    all_ = cte.body.all
    seen = set()
    if not all_:
        rows = _dedupe(rows, seen)
    total = list(rows)
    working = rows
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"Recursive CTE {cte.name!r} exceeded {MAX_RECURSION_DEPTH} iterations")
        step_env = dict(base)
        step_env[name] = (header, working)
        ctx.accessed.discard(name)
        h2, new, u = run_statement(cte.body.right, ctx, step_env, outer)
        used = used or u
        self_ref = name in ctx.accessed
        if len(h2) != len(header):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Recursive member of CTE {cte.name!r} returns {len(h2)} columns, "
                           f"expected {len(header)}")
        if not all_:
            new = _dedupe(new, seen)
        total.extend(new)
        if len(total) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"Recursive CTE {cte.name!r} produced more than "
                           f"{MAX_RECURSIVE_ROWS} rows")
        if not self_ref:
            break
        working = new
    return header, total, used


class Executor:
    def __init__(self, query, ctx, env=None, outer=None):
        self.q = query
        self.ctx = ctx
        self.env = env or {}
        self.outer = outer  # (outer executor, outer row) or None
        self.used_outer = False
        self.sub_cache = {}
        self.sources = []
        self.win_ok = False
        self.windows = []
        self.win_values = {}
        self.cur_idx = None

    # -- column resolution --
    def resolve(self, col):
        """Return (source_index, column_index) for a Col node, or ("o", pos)
        for a reference to a column of an enclosing query."""
        pos, err = self.resolve_local(col)
        if pos is not None:
            return pos
        if self.outer is not None:
            try:
                p = self.outer[0].resolve(col)
            except QueryError:
                p = None
            if p is not None:
                self.used_outer = True
                return ("o", p)
        raise err

    def resolve_local(self, col):
        name = col.name.lower()
        if col.qualifier is not None:
            qual = col.qualifier.lower()
            matches = [s for s in self.sources if s.alias and s.alias.lower() == qual]
            if not matches:
                matches = [s for s in self.sources if qual in s.names()]
            if not matches:
                return None, QueryError(f"Unknown table or alias {col.qualifier!r}")
            if len(matches) > 1:
                raise QueryError(f"Ambiguous table reference {col.qualifier!r}")
            s = matches[0]
            if name not in s.colmap:
                raise QueryError(f"Unknown column {col.text()!r}")
            return (s.index, s.colmap[name]), None
        found = [(s.index, s.colmap[name]) for s in self.sources if name in s.colmap]
        if not found:
            return None, QueryError(f"Unknown column {col.name!r}")
        if len(found) > 1:
            raise QueryError(f"Ambiguous column {col.name!r}")
        return found[0], None

    def fetch(self, pos, row):
        if pos[0] == "o":
            oex, orow = self.outer
            return oex.fetch(pos[1], orow)
        si, ci = pos
        part = row[si] if row is not None else None
        return None if part is None else part[ci]

    def lookup_table(self, name):
        lname = name.lower()
        self.ctx.accessed.add(lname)
        v = self.env.get(lname)
        if isinstance(v, tuple):
            return v
        t = self.ctx.load(name)
        if t is not None:
            return t
        if v is PENDING:
            raise CteError("CTE_NOT_FOUND",
                           f"CTE {name!r} is referenced before it is defined")
        if v is SELF:
            raise CteError("CYCLIC_REFERENCE",
                           f"CTE {name!r} references itself; use WITH RECURSIVE")
        raise QueryError(f"Unknown table {name!r}")

    def sub_result(self, node, row):
        key = id(node)
        if key in self.sub_cache:
            return self.sub_cache[key]
        h, rows, used = run_statement(node.stmt, self.ctx, self.env, (self, row))
        if not used:
            self.sub_cache[key] = (h, rows)
        return h, rows

    def bind(self, expr, allow_agg, in_agg=False):
        """Validate expression, annotate column refs with resolved positions."""
        if isinstance(expr, Col):
            expr.pos = self.resolve(expr)
        elif isinstance(expr, Agg):
            if not allow_agg:
                raise QueryError("Aggregate functions are not allowed here")
            if in_agg:
                raise QueryError("Nested aggregate functions are not allowed")
            if expr.arg is not None:
                self.bind(expr.arg, allow_agg, True)
            if expr.filter is not None:
                if self.has_agg(expr.filter):
                    raise QueryError("Aggregate functions are not allowed in FILTER")
                self.bind(expr.filter, False)
        elif isinstance(expr, InSub):
            self.bind(expr.expr, allow_agg, in_agg)
        elif isinstance(expr, Window):
            if not self.win_ok:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are only allowed in SELECT and ORDER BY")
            if in_agg:
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside aggregates")
            saved, self.win_ok = self.win_ok, False
            try:
                for e in [expr.arg] + expr.partition + [e for e, _ in expr.order]:
                    if e is None:
                        continue
                    if isinstance(e, Window):
                        raise WindowError("NESTED_WINDOW_ERROR",
                                          "Window functions cannot be nested")
                    self.bind(e, allow_agg, in_agg)
            finally:
                self.win_ok = saved
            if not any(w is expr for w in self.windows):
                self.windows.append(expr)
        elif isinstance(expr, BinOp):
            self.bind(expr.left, allow_agg, in_agg)
            self.bind(expr.right, allow_agg, in_agg)
        elif isinstance(expr, Not):
            self.bind(expr.expr, allow_agg, in_agg)
        elif isinstance(expr, Like):
            self.bind(expr.expr, allow_agg, in_agg)
            self.bind(expr.pattern, allow_agg, in_agg)
        elif isinstance(expr, IsNull):
            self.bind(expr.expr, allow_agg, in_agg)

    @staticmethod
    def has_agg(expr):
        if isinstance(expr, Agg):
            return True
        if isinstance(expr, BinOp):
            return Executor.has_agg(expr.left) or Executor.has_agg(expr.right)
        if isinstance(expr, Not):
            return Executor.has_agg(expr.expr)
        if isinstance(expr, Like):
            return Executor.has_agg(expr.expr) or Executor.has_agg(expr.pattern)
        if isinstance(expr, (IsNull, InSub)):
            return Executor.has_agg(expr.expr)
        return False

    @staticmethod
    def bare_cols(expr, out):
        """Collect column refs not inside aggregates."""
        if isinstance(expr, Col):
            out.append(expr)
        elif isinstance(expr, Window):
            for e in [expr.arg] + expr.partition + [e for e, _ in expr.order]:
                if e is not None:
                    Executor.bare_cols(e, out)
        elif isinstance(expr, BinOp):
            Executor.bare_cols(expr.left, out)
            Executor.bare_cols(expr.right, out)
        elif isinstance(expr, Not):
            Executor.bare_cols(expr.expr, out)
        elif isinstance(expr, Like):
            Executor.bare_cols(expr.expr, out)
            Executor.bare_cols(expr.pattern, out)
        elif isinstance(expr, (IsNull, InSub)):
            Executor.bare_cols(expr.expr, out)
        return out

    # -- evaluation --
    def eval(self, expr, row, group=None):
        if isinstance(expr, Col):
            return self.fetch(expr.pos, row)
        if isinstance(expr, Subquery):
            h, rows = self.sub_result(expr, row)
            if len(h) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    f"Scalar subquery must return exactly one column, got {len(h)}")
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    f"Scalar subquery returned {len(rows)} rows")
            return rows[0][0] if rows else None
        if isinstance(expr, Exists):
            _, rows = self.sub_result(expr, row)
            return bool(rows)
        if isinstance(expr, InSub):
            h, rows = self.sub_result(expr, row)
            if len(h) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    f"IN subquery must return exactly one column, got {len(h)}")
            if not rows:
                return False
            v = self.eval(expr.expr, row, group)
            if v is None:
                return None
            unknown = False
            for r in rows:
                c = compare("=", v, r[0])
                if c is True:
                    return True
                if c is None:
                    unknown = True
            return None if unknown else False
        if isinstance(expr, Lit):
            return expr.value
        if isinstance(expr, Agg):
            if group is None:
                raise QueryError("Aggregate used outside of grouping context")
            return self.eval_agg(expr, group)
        if isinstance(expr, Window):
            vals = self.win_values.get(id(expr))
            if vals is None or self.cur_idx is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window function used out of context")
            return vals[self.cur_idx]
        if isinstance(expr, BinOp):
            if expr.op == "AND":
                l = to_bool(self.eval(expr.left, row, group))
                if l is False:
                    return False
                r = to_bool(self.eval(expr.right, row, group))
                if r is False:
                    return False
                if l is None or r is None:
                    return None
                return True
            if expr.op == "OR":
                l = to_bool(self.eval(expr.left, row, group))
                if l is True:
                    return True
                r = to_bool(self.eval(expr.right, row, group))
                if r is True:
                    return True
                if l is None or r is None:
                    return None
                return False
            if expr.op in ARITH_OPS:
                return arith(expr.op, self.eval(expr.left, row, group),
                             self.eval(expr.right, row, group))
            return compare(expr.op, self.eval(expr.left, row, group),
                           self.eval(expr.right, row, group))
        if isinstance(expr, Not):
            v = to_bool(self.eval(expr.expr, row, group))
            return None if v is None else not v
        if isinstance(expr, Like):
            v = self.eval(expr.expr, row, group)
            p = self.eval(expr.pattern, row, group)
            if v is None or p is None:
                return None
            res = like_match(format_value(v), format_value(p))
            return (not res) if expr.negate else res
        if isinstance(expr, IsNull):
            v = self.eval(expr.expr, row, group)
            return (v is not None) if expr.negate else (v is None)
        raise QueryError("Unsupported expression")

    def eval_agg(self, agg, group):
        if agg.filter is not None:
            group = [r for r in group if to_bool(self.eval(agg.filter, r)) is True]
        if agg.arg is None:
            return len(group)
        vals = [self.eval(agg.arg, r) for r in group]
        return compute_agg(agg.func, vals, agg.distinct)

    # -- window functions --
    def compute_windows(self, contexts):
        n = len(contexts)
        # Rows are processed in the order left by the previously evaluated window;
        # a window without ORDER BY sees its partition rows in that order.
        current = list(range(n))
        for w in self.windows:
            def ev(e, i):
                rep, g = contexts[i]
                return self.eval(e, rep, g)
            parts = {}
            porder = []
            for i in current:
                key = tuple(hashable(ev(e, i)) for e in w.partition)
                if key not in parts:
                    parts[key] = []
                    porder.append(key)
                parts[key].append(i)
            result = [None] * n
            args = None
            if w.arg is not None:
                args = [ev(w.arg, i) for i in range(n)]
            new_order = []
            for key in porder:
                idxs = parts[key]
                okeys = {i: [ev(e, i) for e, _ in w.order] for i in idxs}
                for k in range(len(w.order) - 1, -1, -1):
                    desc = w.order[k][1]
                    idxs = sorted(idxs, key=lambda i: sort_key(okeys[i][k]), reverse=desc)
                    idxs = ([i for i in idxs if okeys[i][k] is not None]
                            + [i for i in idxs if okeys[i][k] is None])
                new_order.extend(idxs)
                pkeys = [tuple(hashable(v) for v in okeys[i]) for i in idxs]
                # peer groups: [start, end) positions sharing the same ORDER BY key
                peer_start, peer_end = [0] * len(idxs), [0] * len(idxs)
                p = 0
                while p < len(idxs):
                    q = p
                    while q + 1 < len(idxs) and pkeys[q + 1] == pkeys[p]:
                        q += 1
                    for r in range(p, q + 1):
                        peer_start[r], peer_end[r] = p, q + 1
                    p = q + 1
                if w.func in RANKING:
                    dense = 0
                    for pos, i in enumerate(idxs):
                        if pos == 0 or peer_start[pos] == pos:
                            dense += 1
                        if w.func == "ROW_NUMBER":
                            result[i] = pos + 1
                        elif w.func == "RANK":
                            result[i] = peer_start[pos] + 1
                        else:
                            result[i] = dense
                    continue
                for pos, i in enumerate(idxs):
                    lo, hi = self.frame_bounds(w, pos, len(idxs), peer_start, peer_end,
                                               okeys, idxs)
                    frame = idxs[lo:hi] if hi > lo else []
                    if w.arg is None:
                        result[i] = len(frame)
                    else:
                        result[i] = compute_agg(w.func, [args[j] for j in frame], w.distinct)
            self.win_values[id(w)] = result
            if w.order:
                current = new_order

    @staticmethod
    def frame_bounds(w, pos, size, peer_start, peer_end, okeys, idxs):
        frame = w.frame
        if frame is None:
            if not w.order:
                return 0, size
            frame = ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT_ROW", 0))
        mode, start, end = frame
        if mode == "ROWS":
            def at(b, is_start):
                kind, k = b
                if kind == "UNBOUNDED_PRECEDING":
                    return 0
                if kind == "UNBOUNDED_FOLLOWING":
                    return size
                off = {"PRECEDING": -int(k), "FOLLOWING": int(k), "CURRENT_ROW": 0}[kind]
                v = pos + off
                return v if is_start else v + 1
            lo, hi = at(start, True), at(end, False)
            return max(0, lo), min(size, hi)

        # RANGE
        def at(b, is_start):
            kind, k = b
            if kind == "UNBOUNDED_PRECEDING":
                return 0
            if kind == "UNBOUNDED_FOLLOWING":
                return size
            if kind == "CURRENT_ROW" or not w.order:
                return peer_start[pos] if is_start else peer_end[pos]
            if len(w.order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with an offset requires exactly one ORDER BY item")
            desc = w.order[0][1]
            cur = okeys[idxs[pos]][0]
            if cur is None:
                return peer_start[pos] if is_start else peer_end[pos]
            cur = _num(cur)
            if cur is None:
                raise WindowError("FRAME_ERROR", "RANGE with an offset requires a numeric ORDER BY")
            off = -k if kind == "PRECEDING" else k
            target = cur - off if desc else cur + off
            positions = []
            for r in range(size):
                v = okeys[idxs[r]][0]
                v = None if v is None else _num(v)
                if v is None:
                    continue
                if is_start:
                    ok = v <= target if desc else v >= target
                else:
                    ok = v >= target if desc else v <= target
                if ok:
                    positions.append(r)
            if not positions:
                return size if is_start else 0
            return positions[0] if is_start else positions[-1] + 1
        lo, hi = at(start, True), at(end, False)
        return max(0, lo), min(size, hi)

    # -- main --
    def run(self):
        q = self.q
        specs = [(q.from_table, None, None)] + [((n, a), k, on) for k, n, a, on in q.joins]
        data = []
        for idx, ((name, alias), _, _) in enumerate(specs):
            if isinstance(name, str):
                header, rows = self.lookup_table(name)
            else:
                header, rows, _ = run_statement(name, self.ctx, self.env, None)
                name = alias or "subquery"
            self.sources.append(Source(idx, name, alias, header))
            data.append(rows)

        # joins
        rows = [[r] for r in data[0]]
        width = 1
        for idx in range(1, len(specs)):
            kind, on = specs[idx][1], specs[idx][2]
            saved = self.sources
            self.sources = saved[: idx + 1]
            self.bind(on, allow_agg=False)
            self.sources = saved
            right = data[idx]
            right_matched = [False] * len(right)
            new_rows = []
            for lrow in rows:
                matched = False
                for ri, rrow in enumerate(right):
                    combined = lrow + [rrow]
                    if to_bool(self.eval(on, combined)) is True:
                        new_rows.append(combined)
                        matched = True
                        right_matched[ri] = True
                if not matched and kind in ("LEFT", "FULL"):
                    new_rows.append(lrow + [None])
            if kind in ("RIGHT", "FULL"):
                for ri, rrow in enumerate(right):
                    if not right_matched[ri]:
                        new_rows.append([None] * width + [rrow])
            rows = new_rows
            width += 1

        if q.where is not None:
            self.bind(q.where, allow_agg=False)
            rows = [r for r in rows if to_bool(self.eval(q.where, r)) is True]

        # expand select list
        items = []
        for expr, alias in q.select:
            if isinstance(expr, Star):
                srcs = self.sources
                if expr.qualifier is not None:
                    qual = expr.qualifier.lower()
                    srcs = [s for s in self.sources if s.alias and s.alias.lower() == qual] or \
                        [s for s in self.sources if qual in s.names()]
                    if not srcs:
                        raise QueryError(f"Unknown table or alias {expr.qualifier!r}")
                for s in srcs:
                    for ci, c in enumerate(s.columns):
                        col = Col(s.alias or s.table, c)
                        col.pos = (s.index, ci)
                        items.append((col, c))
            else:
                self.win_ok = True
                self.bind(expr, allow_agg=True)
                self.win_ok = False
                items.append((expr, alias if alias is not None else expr.label()))
        out_names = [a for _, a in items]

        grouped = bool(q.group_by) or any(self.has_agg(e) for e, _ in items) or \
            (q.having is not None)
        for e in q.group_by:
            if self.has_agg(e):
                raise QueryError("Aggregate functions are not allowed in GROUP BY")
            self.bind(e, allow_agg=False)
        if q.having is not None:
            self.bind(q.having, allow_agg=True)

        # order by binding: alias / position / expression
        alias_map = {}
        for i, n in enumerate(out_names):
            alias_map.setdefault(n.lower(), i)
        order_specs = []
        for expr, desc in q.order_by:
            if isinstance(expr, Lit) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
                if not 1 <= expr.value <= len(items):
                    raise QueryError(f"ORDER BY position {expr.value} is out of range")
                order_specs.append(("out", expr.value - 1, desc))
                continue
            if isinstance(expr, Col) and expr.qualifier is None and expr.name.lower() in alias_map:
                order_specs.append(("out", alias_map[expr.name.lower()], desc))
                continue
            self.win_ok = True
            self.bind(expr, allow_agg=grouped)
            self.win_ok = False
            order_specs.append(("expr", expr, desc))

        if grouped:
            group_keys = [e.pos if isinstance(e, Col) else None for e in q.group_by]
            allowed = set(k for k in group_keys if k is not None)

            def check(expr, where):
                for c in self.bare_cols(expr, []):
                    if c.pos[0] != "o" and c.pos not in allowed:
                        raise QueryError(
                            f"Column {c.text()!r} must appear in the GROUP BY clause "
                            f"or be used in an aggregate function ({where})")
            for e, _ in items:
                check(e, "SELECT")
            if q.having is not None:
                check(q.having, "HAVING")
            for kind, e, _ in order_specs:
                if kind == "expr":
                    check(e, "ORDER BY")

            groups = {}
            order = []
            for r in rows:
                key = tuple(hashable(self.eval(e, r)) for e in q.group_by)
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(r)
            if not q.group_by and not groups:
                groups[()] = []
                order.append(())
            contexts = []
            for key in order:
                g = groups[key]
                rep = g[0] if g else [None] * len(self.sources)
                contexts.append((rep, g))
            if q.having is not None:
                contexts = [(r, g) for r, g in contexts
                            if to_bool(self.eval(q.having, r, g)) is True]
        else:
            contexts = [(r, None) for r in rows]

        if self.windows:
            self.compute_windows(contexts)
        results = []
        for ci, (rep, g) in enumerate(contexts):
            self.cur_idx = ci
            out = [self.eval(e, rep, g) for e, _ in items]
            keys = []
            for kind, e, _ in order_specs:
                keys.append(out[e] if kind == "out" else self.eval(e, rep, g))
            results.append((out, keys))
        self.cur_idx = None

        if q.distinct:
            seen = set()
            uniq = []
            for out, keys in results:
                k = tuple(hashable(v) for v in out)
                if k not in seen:
                    seen.add(k)
                    uniq.append((out, keys))
            results = uniq

        for i in range(len(order_specs) - 1, -1, -1):
            desc = order_specs[i][2]
            results.sort(key=lambda t: sort_key(t[1][i]), reverse=desc)
            # NULLs always sort last (NULLS LAST), keeping the sort stable.
            results = ([t for t in results if t[1][i] is not None]
                       + [t for t in results if t[1][i] is None])

        start = q.offset or 0
        results = results[start:]
        if q.limit is not None:
            results = results[: q.limit]
        return out_names, [out for out, _ in results]


# --------------------------------------------------------------------------
# Value helpers
# --------------------------------------------------------------------------

def compute_agg(func, vals, distinct=False):
    vals = [v for v in vals if v is not None]
    if distinct:
        seen = []
        for v in vals:
            if v not in seen:
                seen.append(v)
        vals = seen
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            if isinstance(v, bool):
                v = int(v)
            elif isinstance(v, str):
                n = _num(v)
                if n is None:
                    raise QueryError(f"Cannot {func} non-numeric value {v!r}")
                v = n
            total += v
        if func == "AVG":
            return total / len(vals)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    if func == "MIN":
        return min(vals, key=sort_key)
    return max(vals, key=sort_key)


ARITH_OPS = {"+", "-", "*", "/", "%"}


def arith(op, a, b):
    if a is None or b is None:
        return None
    na, nb = _num(a), _num(b)
    if na is None or nb is None:
        raise QueryError(f"Cannot apply {op!r} to non-numeric values {a!r} and {b!r}")
    if op == "+":
        r = na + nb
    elif op == "-":
        r = na - nb
    elif op == "*":
        r = na * nb
    elif op == "/":
        if nb == 0:
            return None
        if isinstance(na, int) and isinstance(nb, int) and na % nb == 0:
            return na // nb
        r = na / nb
    else:
        if nb == 0:
            return None
        if isinstance(na, int) and isinstance(nb, int):
            r = abs(na) % abs(nb)
            return -r if na < 0 else r
        import math
        r = math.fmod(na, nb)
    if isinstance(r, float):
        r = round(r, 10)
    return r


def hashable(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def to_bool(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    return bool(v)


def _num(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    n = _parse_int(v.strip()) if isinstance(v, str) else None
    if n is not None:
        return n
    return _parse_float(v) if isinstance(v, str) else None


def compare(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str) != isinstance(b, str):
        na, nb = _num(a), _num(b)
        if na is not None and nb is not None:
            a, b = na, nb
        else:
            a, b = format_value(a), format_value(b)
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


def like_match(value, pattern):
    regex = ""
    for ch in pattern:
        if ch == "%":
            regex += ".*"
        elif ch == "_":
            regex += "."
        else:
            regex += re.escape(ch)
    return re.fullmatch(regex, value, re.DOTALL) is not None


def sort_key(v):
    # Numbers before strings (ORDER BY moves NULLs last separately).
    if v is None:
        return (0, 0)
    if isinstance(v, (int, float)):
        return (1, v)
    return (2, str(v))


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return repr(v)
        r = float("%.15g" % v)
        if r.is_integer():
            return str(int(r))
        return repr(r)
    return str(v)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def to_markdown(header, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in cells:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def esc(s):
        return s.replace("|", "\\|")

    lines = ["| " + " | ".join(esc(h).ljust(widths[i]) for i, h in enumerate(header)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in cells:
        lines.append("| " + " | ".join(esc(c).ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8") as f:
                return f.read()
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)

    try:
        if not os.path.isdir(args.data):
            raise QueryError(f"Data directory {args.data!r} does not exist")
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(tokenize(sql)).parse()
        tables = discover_tables(args.data)
        tables.update(parse_sharded(args.sharded))
        header, rows, _ = run_statement(query, Context(tables), {})
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.code

    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as e:
            print(f"Error: cannot write output file: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
