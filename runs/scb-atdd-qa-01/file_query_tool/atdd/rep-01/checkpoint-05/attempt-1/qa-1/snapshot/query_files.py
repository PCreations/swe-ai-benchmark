#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally .gz/.bz2 compressed).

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
from collections import OrderedDict


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3): INVALID_WINDOW_SPEC, FRAME_ERROR,
    NESTED_WINDOW_ERROR."""
    code = 3

    def __init__(self, kind, msg):
        super().__init__(f"WINDOW_ERROR ({kind}): {msg}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4): INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED,
    CTE_NOT_FOUND, CYCLIC_REFERENCE."""
    code = 4

    def __init__(self, kind, msg):
        super().__init__(f"CTE_ERROR ({kind}): {msg}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5): SCALAR_SUBQUERY_MULTIPLE_ROWS,
    INVALID_SUBQUERY_REFERENCE, CORRELATED_SUBQUERY_ERROR."""
    code = 5

    def __init__(self, kind, msg):
        super().__init__(f"SUBQUERY_ERROR ({kind}): {msg}")
        self.kind = kind


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "WITH", "UNION", "ALL", "EXISTS",
}
AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<arith>[-+/%])
  | (?P<punct>[(),.*;])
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
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), m.start()))
        elif kind == "qident":
            if text[0] == '"':
                toks.append(Tok("ident", text[1:-1].replace('""', '"'), m.start()))
            else:
                toks.append(Tok("ident", text[1:-1], m.start()))
        elif kind == "number":
            val = float(text) if "." in text else int(text)
            toks.append(Tok("number", val, m.start()))
        elif kind == "ident":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), m.start()))
            else:
                toks.append(Tok("ident", text, m.start()))
        elif kind == "arith":
            toks.append(Tok("arith", text, m.start()))
        elif kind == "op":
            toks.append(Tok("op", "!=" if text == "<>" else text, m.start()))
        else:
            toks.append(Tok("punct", text, m.start()))
    # drop trailing semicolons
    while toks and toks[-1].kind == "punct" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, len(sql)))
    return toks


# --------------------------------------------------------------------------- AST

class ColumnRef:
    def __init__(self, qualifier, name):
        self.qualifier = qualifier
        self.name = name
        self.resolved = None  # (source_index, column_name)
        self.outer = None  # (levels_up, source_index, column_name) for correlated refs

    def text(self):
        return f"{self.qualifier}.{self.name}" if self.qualifier else self.name


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        return "NULL" if self.value is None else str(self.value)


class Aggregate:
    def __init__(self, func, arg, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # expression or None for '*'
        self.filter = filter  # optional FILTER (WHERE ...) condition

    def text(self):
        return f"{self.func}({'*' if self.arg is None else self.arg.text()})"


class WindowFunc:
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # aggregate or ranking function name
        self.arg = arg  # ColumnRef or None
        self.partition = partition  # list of ColumnRef
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, start, end)
        self.values = None  # computed per result index
        self.filter = None

    def text(self):
        if self.func in RANKING:
            inner = ""
        else:
            inner = "*" if self.arg is None else self.arg.text()
        return f"{self.func}({inner}) OVER (...)"


class Arith:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right

    def text(self):
        return f"{self.left.text()} {self.op} {self.right.text()}"


class Neg:
    def __init__(self, item):
        self.item = item

    def text(self):
        return f"-{self.item.text()}"


class Subquery:
    """Scalar subquery used as a value."""
    def __init__(self, query):
        self.query = query

    def text(self):
        return "(SELECT ...)"


class Exists:
    def __init__(self, query):
        self.query = query


class InSubquery:
    def __init__(self, left, query, negate):
        self.left, self.query, self.negate = left, query, negate


class SetOp:
    def __init__(self, left, right, all_):
        self.left, self.right, self.all = left, right, all_


class CteDef:
    def __init__(self, name, columns, query):
        self.name, self.columns, self.query = name, columns, query


class With:
    def __init__(self, recursive, ctes, body):
        self.recursive, self.ctes, self.body = recursive, ctes, body


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, operand, negate):
        self.operand, self.negate = operand, negate


class BoolOp:
    def __init__(self, op, items):
        self.op, self.items = op, items


class Not:
    def __init__(self, item):
        self.item = item


class SelectItem:
    def __init__(self, expr, alias):
        self.expr, self.alias = expr, alias


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name, self.alias, self.subquery = name, alias, subquery


class Join:
    def __init__(self, kind, table, left, right):
        self.kind, self.table, self.left, self.right = kind, table, left, right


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


# --------------------------------------------------------------------------- parser

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_punct(self, p):
        t = self.peek()
        return t.kind == "punct" and t.value == p

    def expect_kw(self, kw):
        t = self.next()
        if t.kind != "kw" or t.value != kw:
            raise QueryError(f"Expected {kw} but found {t.value!r}")
        return t

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "punct" or t.value != p:
            raise QueryError(f"Expected {p!r} but found {t.value!r}")

    def ident(self):
        t = self.next()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {t.value!r}")
        return t.value

    def parse(self):
        node = self.query()
        t = self.peek()
        if t.kind != "eof":
            raise QueryError(f"Unexpected token {t.value!r}")
        return node

    def at_query_start(self, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def query(self):
        if self.at_kw("WITH"):
            return self.with_query()
        return self.compound()

    def with_query(self):
        self.next()
        recursive = False
        if self.at_word("RECURSIVE"):
            self.next()
            recursive = True
        ctes = []
        names = set()
        while True:
            t = self.next()
            if t.kind != "ident":
                raise CteError("INVALID_CTE_SYNTAX", f"Expected CTE name but found {t.value!r}")
            name = t.value
            if name.lower() in names:
                raise CteError("INVALID_CTE_SYNTAX", f"CTE {name!r} is defined more than once")
            names.add(name.lower())
            cols = None
            if self.at_punct("("):
                self.next()
                cols = []
                while True:
                    c = self.next()
                    if c.kind != "ident":
                        raise CteError("INVALID_CTE_SYNTAX",
                                       f"Expected column name in CTE {name!r} column list")
                    cols.append(c.value)
                    if self.at_punct(","):
                        self.next()
                        continue
                    break
                if not self.at_punct(")"):
                    raise CteError("INVALID_CTE_SYNTAX", f"Expected ')' after CTE column list")
                self.next()
            if not self.at_kw("AS"):
                raise CteError("INVALID_CTE_SYNTAX", f"Expected AS after CTE name {name!r}")
            self.next()
            if not self.at_punct("("):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"CTE {name!r} body must be enclosed in parentheses")
            self.next()
            if not self.at_query_start():
                raise CteError("INVALID_CTE_SYNTAX", f"CTE {name!r} body must be a SELECT")
            body = self.query()
            if not self.at_punct(")"):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"Expected ')' after CTE {name!r} body but found {self.peek().value!r}")
            self.next()
            ctes.append(CteDef(name, cols, body))
            if self.at_punct(","):
                self.next()
                continue
            break
        if not self.at_query_start():
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Expected main query after WITH clause but found {self.peek().value!r}")
        return With(recursive, ctes, self.query())

    def compound(self):
        left = self.select_core()
        while self.at_kw("UNION"):
            self.next()
            all_ = False
            if self.at_kw("ALL"):
                self.next()
                all_ = True
            left = SetOp(left, self.select_core(), all_)
        return left

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.at_kw("DISTINCT"):
            self.next()
            q.distinct = True
        q.select.append(self.select_item())
        while self.at_punct(","):
            self.next()
            q.select.append(self.select_item())
        if self.at_kw("FROM"):
            self.next()
            q.table = self.table_ref()
        while q.table is not None and self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if not self.at_kw("JOIN"):
                kind = self.next().value
                if self.at_kw("OUTER"):
                    if kind == "INNER":
                        raise QueryError("INNER OUTER JOIN is invalid")
                    self.next()
            self.expect_kw("JOIN")
            table = self.table_ref()
            self.expect_kw("ON")
            left = self.operand()
            t = self.next()
            if t.kind != "op" or t.value != "=":
                raise QueryError("JOIN condition must be an equality predicate")
            right = self.operand()
            if not isinstance(left, ColumnRef) or not isinstance(right, ColumnRef):
                raise QueryError("JOIN condition must compare two columns")
            q.joins.append(Join(kind, table, left, right))
        if self.at_kw("WHERE"):
            self.next()
            q.where = self.bool_expr()
        if self.at_kw("GROUP"):
            self.next()
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.at_punct(","):
                self.next()
                q.group_by.append(self.column_ref())
        if self.at_kw("HAVING"):
            self.next()
            q.having = self.bool_expr()
        if self.at_kw("ORDER"):
            self.next()
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.at_punct(","):
                self.next()
                q.order_by.append(self.order_item())
        if self.at_kw("LIMIT"):
            self.next()
            q.limit = self.nonneg_int("LIMIT")
        if self.at_kw("OFFSET"):
            self.next()
            q.offset = self.nonneg_int("OFFSET")
        return q

    def nonneg_int(self, what):
        t = self.next()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return t.value

    def select_item(self):
        if self.at_punct("*"):
            self.next()
            return SelectItem(Star(), None)
        if (self.peek().kind == "ident" and self.peek(1).kind == "punct"
                and self.peek(1).value == "." and self.peek(2).kind == "punct"
                and self.peek(2).value == "*"):
            q = self.next().value
            self.next()
            self.next()
            return SelectItem(Star(q), None)
        expr = self.operand()
        alias = None
        if self.at_kw("AS"):
            self.next()
            t = self.next()
            if t.kind not in ("ident", "string"):
                raise QueryError("Expected alias after AS")
            alias = t.value
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias)

    def table_ref(self):
        if self.at_punct("("):
            self.next()
            if not self.at_query_start():
                raise QueryError(f"Expected subquery but found {self.peek().value!r}")
            sub = self.query()
            self.expect_punct(")")
            alias = None
            if self.at_kw("AS"):
                self.next()
                alias = self.ident()
            elif self.peek().kind == "ident":
                alias = self.next().value
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table subquery requires an alias")
            return TableRef(alias, alias, sub)
        parts = [self.ident()]
        while self.at_punct("."):
            self.next()
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.at_kw("AS"):
            self.next()
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def column_ref(self):
        parts = [self.ident()]
        while self.at_punct("."):
            self.next()
            parts.append(self.ident())
        if len(parts) == 1:
            return ColumnRef(None, parts[0])
        return ColumnRef(".".join(parts[:-1]), parts[-1])

    def operand(self):
        left = self.term()
        while self.peek().kind == "arith" and self.peek().value in "+-":
            op = self.next().value
            left = Arith(op, left, self.term())
        return left

    def term(self):
        left = self.factor()
        while (self.peek().kind == "arith" and self.peek().value in "/%") or self.at_punct("*"):
            op = self.next().value
            left = Arith(op, left, self.factor())
        return left

    def factor(self):
        t = self.peek()
        if t.kind == "arith" and t.value in "+-":
            self.next()
            inner = self.factor()
            if t.value == "+":
                return inner
            if isinstance(inner, Literal) and is_num(inner.value):
                return Literal(-inner.value)
            return Neg(inner)
        if self.at_punct("("):
            self.next()
            if self.at_query_start():
                sub = self.query()
                self.expect_punct(")")
                return Subquery(sub)
            e = self.operand()
            self.expect_punct(")")
            return e
        return self.primary()

    def primary(self):
        t = self.peek()
        if t.kind == "string":
            self.next()
            return Literal(t.value)
        if t.kind == "number":
            self.next()
            return Literal(t.value)
        if t.kind == "op" and t.value == "-" :
            raise QueryError("Unexpected '-'")
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if (t.kind == "ident" and t.value.upper() in AGGREGATES | RANKING
                and self.peek(1).kind == "punct" and self.peek(1).value == "("):
            return self.function_call()
        if t.kind == "ident":
            return self.column_ref()
        raise QueryError(f"Unexpected token {t.value!r}")

    def at_word(self, *words):
        t = self.peek()
        return t.kind in ("ident", "kw") and str(t.value).upper() in words

    def expect_word(self, word, kind="INVALID_WINDOW_SPEC"):
        t = self.next()
        if t.kind not in ("ident", "kw") or str(t.value).upper() != word:
            raise WindowError(kind, f"Expected {word} but found {t.value!r}")

    def function_call(self):
        func = self.next().value.upper()
        self.expect_punct("(")
        arg = None
        if func in RANKING:
            if not self.at_punct(")"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
        elif self.at_punct("*"):
            if func != "COUNT":
                raise QueryError(f"{func}(*) is not allowed")
            self.next()
        else:
            arg = self.operand()
            found = []
            collect_windows(arg, found)
            if found:
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested")
            if contains_agg(arg):
                raise QueryError("Aggregate functions cannot be nested")
        self.expect_punct(")")
        filt = None
        if self.at_word("FILTER") and self.peek(1).kind == "punct" and self.peek(1).value == "(":
            if func in RANKING:
                raise QueryError(f"FILTER is not allowed with {func}()")
            self.next()
            self.next()
            self.expect_kw("WHERE")
            filt = self.bool_expr()
            self.expect_punct(")")
        is_over = (self.at_word("OVER") and self.peek(1).kind == "punct"
                   and self.peek(1).value == "(")
        if not is_over:
            if func in RANKING:
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            return Aggregate(func, arg, filt)
        self.next()
        partition, order, frame = self.window_spec()
        w = WindowFunc(func, arg, partition, order, frame)
        w.filter = filt
        return w

    def window_spec(self):
        self.expect_punct("(")
        partition, order, frame = [], [], None
        if self.at_word("PARTITION"):
            self.next()
            self.expect_word("BY")
            partition.append(self.window_column())
            while self.at_punct(","):
                self.next()
                partition.append(self.window_column())
        if self.at_word("ORDER"):
            self.next()
            self.expect_word("BY")
            order.append(self.window_order_item())
            while self.at_punct(","):
                self.next()
                order.append(self.window_order_item())
        if self.at_word("ROWS", "RANGE"):
            frame = self.frame_clause()
        if not self.at_punct(")"):
            t = self.peek()
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Unexpected token {t.value!r} in window specification")
        self.next()
        return partition, order, frame

    def window_column(self):
        if self.peek().kind != "ident":
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Expected column reference but found {self.peek().value!r}")
        return self.column_ref()

    def window_order_item(self):
        expr = self.operand()
        if isinstance(expr, WindowFunc):
            raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
        if not isinstance(expr, ColumnRef):
            raise WindowError("INVALID_WINDOW_SPEC", "Window ORDER BY requires column references")
        desc = False
        if self.at_kw("ASC", "DESC"):
            desc = self.next().value == "DESC"
        return (expr, desc)

    def frame_clause(self):
        mode = self.next().value.upper()
        if self.at_word("BETWEEN"):
            self.next()
            start = self.frame_bound()
            self.expect_word("AND", "FRAME_ERROR")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CR", 0)
        rank = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        if mode == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
            raise WindowError("FRAME_ERROR", "RANGE frames with offsets are not supported")
        return (mode, start, end)

    def frame_bound(self):
        t = self.peek()
        if self.at_word("UNBOUNDED"):
            self.next()
            if self.at_word("PRECEDING"):
                self.next()
                return ("UP", 0)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("UF", 0)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_word("CURRENT"):
            self.next()
            self.expect_word("ROW", "FRAME_ERROR")
            return ("CR", 0)
        if t.kind == "number":
            if not isinstance(t.value, int) or t.value < 0:
                raise WindowError("FRAME_ERROR", "Frame offset must be a non-negative integer")
            self.next()
            if self.at_word("PRECEDING"):
                self.next()
                return ("P", t.value)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("F", t.value)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING")
        raise WindowError("FRAME_ERROR", f"Invalid frame bound {t.value!r}")

    def order_item(self):
        t = self.peek()
        if t.kind == "number" and isinstance(t.value, int):
            self.next()
            expr = ("pos", t.value)
        else:
            expr = self.operand()
        desc = False
        if self.at_kw("ASC", "DESC"):
            desc = self.next().value == "DESC"
        return (expr, desc)

    # boolean expressions
    def bool_expr(self):
        items = [self.and_expr()]
        while self.at_kw("OR"):
            self.next()
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.at_kw("AND"):
            self.next()
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.at_kw("NOT"):
            self.next()
            return Not(self.not_expr())
        if self.at_kw("EXISTS"):
            self.next()
            self.expect_punct("(")
            if not self.at_query_start():
                raise QueryError("EXISTS requires a subquery")
            sub = self.query()
            self.expect_punct(")")
            return Exists(sub)
        if self.at_punct("(") and not self.at_query_start(1):
            save = self.i
            try:
                self.next()
                e = self.bool_expr()
                self.expect_punct(")")
                t = self.peek()
                if not (t.kind in ("op", "arith") or (t.kind == "punct" and t.value == "*")
                        or (t.kind == "kw" and t.value in ("IS", "IN", "LIKE", "NOT"))):
                    return e
            except WindowError:
                raise
            except QueryError:
                pass
            self.i = save
        return self.predicate()

    def predicate(self):
        left = self.operand()
        if self.at_kw("IS"):
            self.next()
            neg = False
            if self.at_kw("NOT"):
                self.next()
                neg = True
            self.expect_kw("NULL")
            return IsNull(left, neg)
        neg = False
        if self.at_kw("NOT"):
            self.next()
            neg = True
            if not self.at_kw("LIKE", "IN"):
                raise QueryError("Expected LIKE or IN after NOT")
        if self.at_kw("IN"):
            self.next()
            self.expect_punct("(")
            if self.at_query_start():
                sub = self.query()
                self.expect_punct(")")
                return InSubquery(left, sub, neg)
            values = [self.operand()]
            while self.at_punct(","):
                self.next()
                values.append(self.operand())
            self.expect_punct(")")
            items = [Compare("=", left, v) for v in values]
            expr = items[0] if len(items) == 1 else BoolOp("OR", items)
            return Not(expr) if neg else expr
        if self.at_kw("LIKE"):
            self.next()
            return Like(left, self.operand(), neg)
        t = self.next()
        if t.kind != "op":
            raise QueryError(f"Expected comparison operator but found {t.value!r}")
        return Compare(t.value, left, self.operand())


# --------------------------------------------------------------------------- data loading

FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
COMPRESSIONS = (".gz", ".bz2")


def split_ext(fn):
    """Return (stem, format, compression) for a supported file name, else None."""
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


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_ext(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            rel = os.path.relpath(root, data_dir)
            parts = [] if rel in (".", "") else rel.split(os.sep)
            name = ".".join([p.replace(".", "_") for p in parts] + [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, fn), fmt, comp))
    return tables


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


def open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def open_text(path, comp):
    return io.TextIOWrapper(open_binary(path, comp), encoding="utf-8-sig", newline="")


def invalid(name, path, why):
    return QueryError(f"Table {name!r} is invalid ({os.path.basename(path)}): {why}")


NULL_TOKENS = ("", "NULL", "null")


def is_null_token(v):
    """Empty cells and the literal NULL token denote missing values in delimited files."""
    return v.strip() in NULL_TOKENS


def load_delimited(path, comp, name, delimiter):
    with open_text(path, comp) as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        try:
            header = next(reader)
        except StopIteration:
            raise invalid(name, path, "missing header")
        header = [h.strip() for h in header]
        if not header or all(h == "" for h in header):
            raise invalid(name, path, "missing header")
        raw = []
        for row in reader:
            if not row or all(c == "" for c in row) and len(row) <= 1:
                continue
            row = list(row) + [""] * (len(header) - len(row))
            raw.append(row[: len(header)])
    # per-column type inference
    columns = []
    for ci in range(len(header)):
        vals = [r[ci] for r in raw if not is_null_token(r[ci])]
        kind = "int"
        for v in vals:
            n = parse_number(v.strip())
            if n is None:
                kind = "str"
                break
            if isinstance(n, float):
                kind = "float"
        columns.append(kind)
    rows = []
    for r in raw:
        out = {}
        for ci, h in enumerate(header):
            v = r[ci]
            if is_null_token(v):
                out[h] = None
            elif columns[ci] == "int":
                out[h] = int(v.strip())
            elif columns[ci] == "float":
                out[h] = float(v.strip())
            else:
                out[h] = v
        rows.append(out)
    return header, rows


def norm_value(v):
    """Normalize a value coming from a typed source (JSON / Parquet)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        return None if v.strip() == "" else v
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (list, dict)):
        return json.dumps(v, default=str)
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(records, name, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise invalid(name, path, "expected JSON objects")
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [{h: norm_value(r.get(h)) for h in header} for r in records]
    return header, rows


def load_json(path, comp, name):
    try:
        with open_text(path, comp) as fh:
            data = json.load(fh)
    except (ValueError, OSError, EOFError) as e:
        raise invalid(name, path, f"bad JSON: {e}")
    if isinstance(data, list):
        return records_to_table(data, name, path)
    if not isinstance(data, dict):
        raise invalid(name, path, "unsupported JSON layout")
    header = [str(k) for k in data]
    cols = []
    for k in data:
        v = data[k]
        if isinstance(v, list):
            cols.append(v)
        elif isinstance(v, dict):
            # pandas-style {column: {index: value}}
            cols.append(list(v.values()))
        else:
            cols.append([v])
    n = max((len(c) for c in cols), default=0)
    rows = []
    for i in range(n):
        rows.append({h: norm_value(c[i] if i < len(c) else None) for h, c in zip(header, cols)})
    return header, rows


def load_jsonl(path, comp, name):
    records = []
    try:
        with open_text(path, comp) as fh:
            for line in fh:
                if line.strip():
                    records.append(json.loads(line))
    except (ValueError, OSError, EOFError) as e:
        raise invalid(name, path, f"bad JSON line: {e}")
    return records_to_table(records, name, path)


def load_parquet(path, comp, name):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
        table = pq.read_table(pa.BufferReader(data), use_threads=False)
    except Exception as e:
        raise invalid(name, path, f"bad Parquet: {e}")
    header = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = []
    for i in range(table.num_rows):
        rows.append({h: norm_value(c[i]) for h, c in zip(header, cols)})
    return header, rows


def load_file(path, fmt, comp, name):
    try:
        if fmt == ".csv":
            return load_delimited(path, comp, name, ",")
        if fmt == ".tsv":
            return load_delimited(path, comp, name, "\t")
        if fmt == ".json":
            return load_json(path, comp, name)
        if fmt == ".jsonl":
            return load_jsonl(path, comp, name)
        if fmt == ".parquet":
            return load_parquet(path, comp, name)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise invalid(name, path, str(e))
    raise invalid(name, path, "unsupported format")


def resolve_sharded(specs):
    """Parse ``name=glob`` specs into table name -> list of (path, format, compression)."""
    tables = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value {spec!r}; expected <table_name>=<glob path>")
        files = tables.setdefault(name, [])
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_ext(os.path.basename(path))
            if info is None:
                continue  # unsupported files are ignored, as in --data discovery
            files.append((path, info[1], info[2]))
    return tables


def is_blank_file(path, comp):
    """True when the file (after decompression) has no content at all, or only whitespace."""
    try:
        if os.path.getsize(path) == 0:
            return True
        with open_binary(path, comp) as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    return True
                if chunk.strip(b" \t\r\n\xef\xbb\xbf"):
                    return False
    except (OSError, EOFError):
        return False  # let the real loader report the problem


def load_table(files, name):
    if not files:
        return [], []
    header = None
    rows = []
    for path, fmt, comp in files:
        # A completely empty file (e.g. an empty shard) contributes no rows and no schema.
        if is_blank_file(path, comp):
            continue
        h, r = load_file(path, fmt, comp, name)
        if header is None:
            header = h
        elif list(h) != list(header):
            raise QueryError(
                f"Table {name!r}: files have different columns "
                f"({', '.join(header)}) vs ({', '.join(h)}) in {os.path.basename(path)}"
            )
        rows.extend(r)
    if header is None:
        return [], []
    return header, rows


# --------------------------------------------------------------------------- evaluation helpers

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        n = parse_number(b.strip())
        if n is not None:
            return a, n
        return str(a), b
    if isinstance(a, str) and is_num(b):
        n = parse_number(a.strip())
        if n is not None:
            return n, b
        return a, str(b)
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


def like_regex(pattern):
    r = _like_cache.get(pattern)
    if r is None:
        parts = []
        for ch in pattern:
            if ch == "%":
                parts.append(".*")
            elif ch == "_":
                parts.append(".")
            else:
                parts.append(re.escape(ch))
        r = re.compile("^" + "".join(parts) + "$", re.DOTALL)
        _like_cache[pattern] = r
    return r


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    return (2, str(v))


def order_key(v, desc):
    """ORDER BY key: NULLs sort last for both ASC and DESC (sort is reversed for DESC)."""
    null_rank = 0 if desc else 1
    if v is None:
        return (null_rank, (0, 0))
    return (1 - null_rank, sort_key(v))


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, float):
        v = float("%.15g" % v)
        if v == int(v) and abs(v) < 1e15:
            return str(int(v))
        return "%.15g" % v
    return str(v)


# --------------------------------------------------------------------------- engine

def walk(node):
    """Yield every AST node (and nested query node) reachable from ``node``."""
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, (list, tuple)):
            stack.extend(n)
            continue
        if n is None or not hasattr(n, "__dict__") or isinstance(n, type):
            continue
        yield n
        for k, v in vars(n).items():
            if k in ("resolved", "outer", "values"):
                continue
            if isinstance(v, (list, tuple)) or hasattr(v, "__dict__"):
                stack.append(v)


def referenced_tables(node):
    return {n.name.lower() for n in walk(node) if isinstance(n, TableRef) and n.subquery is None}


def rows_to_table(names, rows):
    return list(names), [dict(zip(names, r)) for r in rows]


class Shared:
    """State shared by every (sub)query execution of one statement."""

    def __init__(self, data_dir, sharded=None):
        self.data_dir = data_dir
        self.tables = discover_tables(data_dir)
        self.tables.update(sharded or {})
        self.table_cache = {}
        self.subq_cache = {}
        self.correlated = {}

    def find_table(self, name):
        path = self.tables.get(name)
        key = name
        if path is None:
            # allow case-insensitive match as a fallback
            matches = [k for k in self.tables if k.lower() == name.lower()]
            if len(matches) == 1:
                key = matches[0]
                path = self.tables[key]
        if path is None:
            return None
        if key not in self.table_cache:
            self.table_cache[key] = load_table(path, name)
        return self.table_cache[key]


class CteScope:
    def __init__(self, entries, parent, recursive, exclude=None):
        self.entries = entries  # lower name -> CteEntry
        self.parent = parent
        self.recursive = recursive
        self.exclude = exclude

    def lookup(self, name):
        sc = self
        while sc is not None:
            e = sc.entries.get(name.lower())
            if e is not None and e is not sc.exclude:
                return e
            sc = sc.parent
        return None

    def excluded_names(self):
        out = set()
        sc = self
        while sc is not None:
            if sc.exclude is not None:
                out.add(sc.exclude.name.lower())
            sc = sc.parent
        return out


class CteEntry:
    def __init__(self, cte, scope):
        self.cte = cte
        self.name = cte.name
        self.scope = scope
        self.state = "new"
        self.header = None
        self.rows = None
        self.working = None

    def get_table(self, shared):
        if self.state == "iter":
            return self.header, self.working
        if self.state == "done":
            return self.header, self.rows
        if self.state == "running":
            raise CteError("CYCLIC_REFERENCE",
                           f"CTE {self.name!r} references itself (cyclic reference)")
        self.state = "running"
        self.compute(shared)
        self.state = "done"
        return self.header, self.rows

    def rename(self, names):
        cols = self.cte.columns
        if cols is None:
            return list(names)
        if len(cols) != len(names):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE {self.name!r} has {len(cols)} column names "
                           f"but its query returns {len(names)} columns")
        return list(cols)

    def compute(self, shared):
        q = self.cte.query
        if self.scope.recursive and self.name.lower() in referenced_tables(q):
            self.compute_recursive(shared)
            return
        body_scope = CteScope(self.scope.entries, self.scope.parent, self.scope.recursive,
                              exclude=self)
        names, rows = run(shared, q, body_scope, None)
        self.header, self.rows = rows_to_table(self.rename(names), rows)

    def compute_recursive(self, shared):
        branches = []

        def flatten(n):
            if isinstance(n, SetOp):
                flatten(n.left)
                flatten(n.right)
                if not n.all:
                    flags.append(False)
            else:
                branches.append(n)

        flags = []
        if not isinstance(self.cte.query, SetOp):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Recursive CTE {self.name!r} must have the form "
                           f"anchor UNION [ALL] recursive_member")
        flatten(self.cte.query)
        distinct = bool(flags)
        me = self.name.lower()
        anchors = [b for b in branches if me not in referenced_tables(b)]
        recs = [b for b in branches if me in referenced_tables(b)]
        if not anchors:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Recursive CTE {self.name!r} has no non-recursive anchor member")
        names = None
        all_rows = []
        seen = set()

        def add(rows, width, out):
            for r in rows:
                if len(r) != width:
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"Members of recursive CTE {self.name!r} return "
                                   f"different numbers of columns")
                if distinct:
                    key = tuple(group_key_value(v) for v in r)
                    if key in seen:
                        continue
                    seen.add(key)
                out.append(list(r))

        for a in anchors:
            n, rows = run(shared, a, self.scope, None)
            if names is None:
                names = self.rename(n)
            add(rows, len(names), all_rows)
        self.header = names
        working = list(all_rows)
        depth = 0
        while working:
            depth += 1
            if depth > MAX_RECURSION_DEPTH or len(all_rows) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"Recursive CTE {self.name!r} exceeded the maximum recursion "
                               f"depth of {MAX_RECURSION_DEPTH}")
            self.state = "iter"
            self.working = [dict(zip(names, r)) for r in working]
            shared.subq_cache.clear()
            new = []
            try:
                for b in recs:
                    _, rows = run(shared, b, self.scope, None)
                    add(rows, len(names), new)
            finally:
                self.state = "running"
            all_rows.extend(new)
            working = new
        self.working = None
        shared.subq_cache.clear()
        self.rows = [dict(zip(names, r)) for r in all_rows]


def run(shared, node, ctes, parent):
    """Execute any query node; returns (column names, list of row value lists)."""
    if isinstance(node, With):
        entries = OrderedDict()
        scope = CteScope(entries, ctes, node.recursive)
        for c in node.ctes:
            entries[c.name.lower()] = CteEntry(c, scope)
        return run(shared, node.body, scope, parent)
    if isinstance(node, SetOp):
        ln, lrows = run(shared, node.left, ctes, parent)
        rn, rrows = run(shared, node.right, ctes, parent)
        if len(ln) != len(rn):
            raise QueryError("UNION operands must have the same number of columns")
        rows = list(lrows) + list(rrows)
        if not node.all:
            seen = set()
            uniq = []
            for r in rows:
                key = tuple(group_key_value(v) for v in r)
                if key not in seen:
                    seen.add(key)
                    uniq.append(r)
            rows = uniq
        return ln, rows
    return Engine(shared, ctes, parent).execute(node)


class Engine:
    def __init__(self, shared, ctes=None, parent=None):
        self.shared = shared
        self.ctes = ctes
        self.parent = parent
        self.cur_row = None
        self.cur_group = None
        self.sources = []

    def get_source(self, tr):
        if tr.subquery is not None:
            names, rows = run(self.shared, tr.subquery, self.ctes, None)
            return rows_to_table(names, rows)
        if self.ctes is not None:
            e = self.ctes.lookup(tr.name)
            if e is not None:
                return e.get_table(self.shared)
        t = self.shared.find_table(tr.name)
        if t is not None:
            return t
        if self.ctes is not None:
            if tr.name.lower() in self.ctes.excluded_names():
                raise CteError("CYCLIC_REFERENCE",
                               f"CTE {tr.name!r} references itself; use WITH RECURSIVE")
            raise CteError("CTE_NOT_FOUND", f"Unknown table or CTE {tr.name!r}")
        raise QueryError(f"Unknown table {tr.name!r}")

    # --- subqueries
    def run_sub(self, query, row, group):
        self.cur_row, self.cur_group = row, group
        key = id(query)
        cache = self.shared.subq_cache
        if key in cache:
            return cache[key]
        res = run(self.shared, query, self.ctes, self)
        corr = self.shared.correlated.get(key)
        if corr is None:
            corr = any(isinstance(n, ColumnRef) and n.outer is not None for n in walk(query))
            self.shared.correlated[key] = corr
        if not corr:
            cache[key] = res
        return res

    def scalar_sub(self, node, row, group):
        names, rows = self.run_sub(node.query, row, group)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"Scalar subquery must return exactly one column, got {len(names)}")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"Scalar subquery returned {len(rows)} rows")
        return rows[0][0] if rows else None

    # --- resolution
    def setup_sources(self, q):
        self.sources = []  # list of (names set, header)
        if q.table is None:
            return []
        refs = [q.table] + [j.table for j in q.joins]
        data = []
        for tr in refs:
            header, rows = self.get_source(tr)
            names = {tr.alias} if tr.alias else {tr.name}
            if tr.alias is None:
                names.add(tr.name.split(".")[-1])
            else:
                names.add(tr.name)
            self.sources.append((names, header, tr))
            data.append(rows)
        seen = set()
        for tr in refs:
            a = tr.alias or tr.name
            if a in seen:
                raise QueryError(f"Duplicate table alias {a!r}")
            seen.add(a)
        return data

    def resolve(self, ref):
        if ref.resolved is not None:
            return ref.resolved
        if ref.outer is not None:
            return None
        cands = self.find_local(ref)
        if not cands:
            p, level = self.parent, 1
            while p is not None:
                pc = p.find_local(ref)
                if pc:
                    if len({c[0] for c in pc}) > 1:
                        raise QueryError(f"Ambiguous column {ref.text()!r}")
                    ref.outer = (level,) + pc[0]
                    return None
                p, level = p.parent, level + 1
            if self.parent is not None:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    f"Unknown column {ref.text()!r} in subquery")
            raise QueryError(f"Unknown column {ref.text()!r}")
        if len({c[0] for c in cands}) > 1:
            raise QueryError(f"Ambiguous column {ref.text()!r}")
        ref.resolved = cands[0]
        return ref.resolved

    def find_local(self, ref):
        cands = []
        for si, (names, header, tr) in enumerate(self.sources):
            if ref.qualifier is not None:
                primary = tr.alias or tr.name
                if ref.qualifier != primary and ref.qualifier not in names:
                    continue
            for h in header:
                if h == ref.name:
                    cands.append((si, h))
        if not cands:
            # case-insensitive fallback
            for si, (names, header, tr) in enumerate(self.sources):
                if ref.qualifier is not None:
                    lower = {n.lower() for n in names}
                    if ref.qualifier.lower() not in lower:
                        continue
                for h in header:
                    if h.lower() == ref.name.lower():
                        cands.append((si, h))
        return cands

    def resolve_all(self, node, allow_agg, allow_window=False):
        if node is None:
            return
        if isinstance(node, ColumnRef):
            self.resolve(node)
        elif isinstance(node, Aggregate):
            if not allow_agg:
                raise QueryError("Aggregate functions are not allowed here")
            self.resolve_all(node.arg, False)
            self.resolve_all(node.filter, False)
        elif isinstance(node, WindowFunc):
            if not allow_window:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are only allowed in SELECT and ORDER BY")
            self.resolve_all(node.arg, False)
            self.resolve_all(node.filter, False)
            for c in node.partition:
                self.resolve(c)
            for e, _ in node.order:
                self.resolve(e)
        elif isinstance(node, Compare):
            self.resolve_all(node.left, allow_agg)
            self.resolve_all(node.right, allow_agg)
        elif isinstance(node, Like):
            self.resolve_all(node.left, allow_agg)
            self.resolve_all(node.pattern, allow_agg)
        elif isinstance(node, IsNull):
            self.resolve_all(node.operand, allow_agg)
        elif isinstance(node, BoolOp):
            for it in node.items:
                self.resolve_all(it, allow_agg)
        elif isinstance(node, Not):
            self.resolve_all(node.item, allow_agg)
        elif isinstance(node, Arith):
            self.resolve_all(node.left, allow_agg, allow_window)
            self.resolve_all(node.right, allow_agg, allow_window)
        elif isinstance(node, Neg):
            self.resolve_all(node.item, allow_agg, allow_window)
        elif isinstance(node, InSubquery):
            self.resolve_all(node.left, allow_agg)

    # --- evaluation
    def value(self, node, row, group):
        if isinstance(node, Literal):
            return node.value
        if isinstance(node, ColumnRef):
            if node.outer is not None:
                level, si, col = node.outer
                e = self
                for _ in range(level):
                    e = e.parent
                src = e.cur_row[si] if e.cur_row is not None else None
                return None if src is None else src.get(col)
            si, col = node.resolved
            src = row[si]
            return None if src is None else src.get(col)
        if isinstance(node, Arith):
            return arith(node.op, self.value(node.left, row, group),
                         self.value(node.right, row, group))
        if isinstance(node, Neg):
            v = to_number(self.value(node.item, row, group), "-")
            return None if v is None else -v
        if isinstance(node, Subquery):
            return self.scalar_sub(node, row, group)
        if isinstance(node, Aggregate):
            if group is None:
                raise QueryError("Aggregate functions are not allowed here")
            return self.aggregate(node, group)
        if isinstance(node, WindowFunc):
            if node.values is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window function used out of context")
            return node.values[self.cur_idx]
        raise QueryError("Unsupported expression")

    def aggregate(self, agg, rows):
        if agg.filter is not None:
            rows = [r for r in rows if self.truth(agg.filter, r, None) is True]
        if agg.arg is None:
            return len(rows)
        vals = [self.value(agg.arg, r, None) for r in rows]
        return aggregate_values(agg.func, vals, agg.arg.text())

    # --- window functions
    def compute_windows(self, wins, ctxs):
        """Compute each window function's value for every result context."""
        n = len(ctxs)
        inherited = []  # row order of the most recent window that had an ORDER BY
        for w in wins:
            # A window without ORDER BY has an unspecified row order; reuse the
            # order of the previous ordered window (all rows remain peers).
            sort_order = w.order or inherited
            if w.order:
                inherited = w.order
            parts = OrderedDict()
            for i, (row, grp) in enumerate(ctxs):
                key = tuple(group_key_value(self.value(c, row, grp)) for c in w.partition)
                parts.setdefault(key, []).append(i)
            okeys = [[self.value(e, row, grp) for e, _ in sort_order] for row, grp in ctxs]
            args = None
            if w.arg is not None:
                args = [self.value(w.arg, row, grp) for row, grp in ctxs]
            if w.filter is not None:
                mask = [self.truth(w.filter, row, grp) is True for row, grp in ctxs]
                if args is None:
                    args = [1 if m else None for m in mask]
                else:
                    args = [a if m else None for a, m in zip(args, mask)]
            values = [None] * n
            for idxs in parts.values():
                idxs = list(idxs)
                for k in range(len(sort_order) - 1, -1, -1):
                    desc = sort_order[k][1]
                    idxs.sort(key=lambda i: order_key(okeys[i][k], desc), reverse=desc)
                if w.order:
                    peer_key = [tuple(group_key_value(v) for v in okeys[i]) for i in idxs]
                else:
                    peer_key = [()] * len(idxs)
                m = len(idxs)
                # peer group boundaries
                pstart = [0] * m
                pend = [0] * m
                for j in range(m):
                    pstart[j] = j if j == 0 or peer_key[j] != peer_key[j - 1] else pstart[j - 1]
                for j in range(m - 1, -1, -1):
                    pend[j] = j if j == m - 1 or peer_key[j] != peer_key[j + 1] else pend[j + 1]
                if w.func in RANKING:
                    dense = 0
                    for j in range(m):
                        if pstart[j] == j:
                            dense += 1
                        if w.func == "ROW_NUMBER":
                            values[idxs[j]] = j + 1
                        elif w.func == "RANK":
                            values[idxs[j]] = pstart[j] + 1
                        else:
                            values[idxs[j]] = dense
                    continue
                pvals = None if args is None else [args[i] for i in idxs]
                label = w.arg.text() if w.arg is not None else "*"
                for j in range(m):
                    lo, hi = frame_bounds(w, j, m, pstart, pend)
                    if lo > hi:
                        frame_vals = []
                    elif pvals is None:
                        frame_vals = [1] * (hi - lo + 1)
                    else:
                        frame_vals = pvals[lo:hi + 1]
                    if w.arg is None and w.filter is None:
                        values[idxs[j]] = len(frame_vals)
                    elif w.arg is None:
                        values[idxs[j]] = aggregate_values("COUNT", frame_vals, label)
                    else:
                        values[idxs[j]] = aggregate_values(w.func, frame_vals, label)
            w.values = values

    def truth(self, node, row, group):
        if isinstance(node, BoolOp):
            if node.op == "AND":
                result = True
                for it in node.items:
                    v = self.truth(it, row, group)
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for it in node.items:
                v = self.truth(it, row, group)
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(node, Not):
            v = self.truth(node.item, row, group)
            return None if v is None else not v
        if isinstance(node, Compare):
            return compare(node.op, self.value(node.left, row, group),
                           self.value(node.right, row, group))
        if isinstance(node, Like):
            a = self.value(node.left, row, group)
            p = self.value(node.pattern, row, group)
            if a is None or p is None:
                return None
            m = bool(like_regex(str(p)).match(format_value(a) if not isinstance(a, str) else a))
            return (not m) if node.negate else m
        if isinstance(node, IsNull):
            v = self.value(node.operand, row, group) is None
            return (not v) if node.negate else v
        if isinstance(node, Exists):
            _, rows = self.run_sub(node.query, row, group)
            return bool(rows)
        if isinstance(node, InSubquery):
            left = self.value(node.left, row, group)
            names, rows = self.run_sub(node.query, row, group)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    f"IN subquery must return exactly one column, got {len(names)}")
            if not rows:
                result = False
            elif left is None:
                result = None
            else:
                result = False
                for r in rows:
                    c = compare("=", left, r[0])
                    if c is True:
                        result = True
                        break
                    if c is None:
                        result = None
            if result is None:
                return None
            return (not result) if node.negate else result
        if isinstance(node, (ColumnRef, Literal, Subquery, Arith)):
            v = self.value(node, row, group)
            if v is None:
                return None
            return bool(v) if not isinstance(v, str) else v.lower() in ("true", "t", "1")
        raise QueryError("Invalid boolean expression")

    # --- execution
    def execute(self, q):
        data = self.setup_sources(q)

        # expand select list
        items = []
        for it in q.select:
            if isinstance(it.expr, Star):
                matched = False
                for si, (names, header, tr) in enumerate(self.sources):
                    if it.expr.qualifier is not None and it.expr.qualifier not in names \
                            and it.expr.qualifier != (tr.alias or tr.name):
                        continue
                    matched = True
                    for h in header:
                        ref = ColumnRef(None, h)
                        ref.resolved = (si, h)
                        items.append(SelectItem(ref, None))
                if not matched:
                    if it.expr.qualifier is None:
                        raise QueryError("SELECT * requires a FROM clause")
                    raise QueryError(f"Unknown table {it.expr.qualifier!r}")
            else:
                items.append(it)

        for it in items:
            self.resolve_all(it.expr, True, True)
        for ji, j in enumerate(q.joins, start=1):
            self.resolve(j.left)
            self.resolve(j.right)
            sides = sorted((j.left.resolved[0], j.right.resolved[0]))
            if sides[1] != ji or sides[0] >= ji:
                raise QueryError("JOIN condition must reference both tables")
        self.resolve_all(q.where, False)
        for g in q.group_by:
            self.resolve(g)
        self.resolve_all(q.having, True)

        out_names = []
        for it in items:
            if it.alias is not None:
                out_names.append(it.alias)
            elif isinstance(it.expr, ColumnRef):
                out_names.append(it.expr.resolved[1] if it.expr.resolved is not None
                                 else it.expr.outer[2])
            else:
                out_names.append(it.expr.text())

        # order-by resolution: position, output alias, or expression
        order_specs = []
        for expr, desc in q.order_by:
            if isinstance(expr, tuple):
                pos = expr[1]
                if pos < 1 or pos > len(items):
                    raise QueryError(f"ORDER BY position {pos} out of range")
                order_specs.append(("out", pos - 1, desc))
                continue
            if isinstance(expr, ColumnRef) and expr.qualifier is None:
                idx = [i for i, it in enumerate(items) if it.alias == expr.name]
                if len(idx) == 1:
                    order_specs.append(("out", idx[0], desc))
                    continue
            if isinstance(expr, Literal):
                raise QueryError("Cannot ORDER BY a literal")
            self.resolve_all(expr, True, True)
            order_specs.append(("expr", expr, desc))

        # FROM / JOIN
        rows = [(r,) for r in data[0]] if data else [()]
        for ji, j in enumerate(q.joins, start=1):
            rows = self.join(rows, data[ji], j, ji)

        # WHERE
        if q.where is not None:
            rows = [r for r in rows if self.truth(q.where, r, None) is True]

        has_agg = any(contains_agg(it.expr) for it in items) or q.having is not None \
            or any(s[0] == "expr" and contains_agg(s[1]) for s in order_specs)
        grouped = bool(q.group_by) or has_agg

        results = []  # (out_values, row_ctx, group_ctx)
        if grouped:
            group_keys = {g.resolved for g in q.group_by}
            for it in items:
                check_grouped(it.expr, group_keys)
            for s in order_specs:
                if s[0] == "expr":
                    check_grouped(s[1], group_keys)
            if q.having is not None:
                check_grouped(q.having, group_keys)
            groups = OrderedDict()
            if q.group_by:
                for r in rows:
                    key = tuple(group_key_value(self.value(g, r, None)) for g in q.group_by)
                    groups.setdefault(key, []).append(r)
            else:
                groups[()] = rows
            for grp in groups.values():
                rep = grp[0] if grp else tuple(None for _ in self.sources)
                if q.having is not None and self.truth(q.having, rep, grp) is not True:
                    continue
                results.append((None, rep, grp))
        else:
            for r in rows:
                results.append((None, r, None))

        wins = []
        for it in items:
            collect_windows(it.expr, wins)
        for s in order_specs:
            if s[0] == "expr":
                collect_windows(s[1], wins)
        if wins:
            self.compute_windows(wins, [(r, g) for _, r, g in results])
        evaluated = []
        for i, (_, r, g) in enumerate(results):
            self.cur_idx = i
            evaluated.append(([self.value(it.expr, r, g) for it in items], r, g, i))
        results = evaluated

        if q.distinct:
            seen = set()
            uniq = []
            for res in results:
                key = tuple(group_key_value(v) for v in res[0])
                if key not in seen:
                    seen.add(key)
                    uniq.append(res)
            results = uniq

        for kind, ref, desc in reversed(order_specs):
            if kind == "out":
                keyf = (lambda i, d: lambda res: order_key(res[0][i], d))(ref, desc)
            else:
                keyf = (lambda e, d: lambda res: order_key(self.eval_at(e, res), d))(ref, desc)
            results.sort(key=keyf, reverse=desc)

        out = [res[0] for res in results]
        start = q.offset or 0
        out = out[start:]
        if q.limit is not None:
            out = out[: q.limit]
        return out_names, out

    def eval_at(self, expr, res):
        self.cur_idx = res[3]
        return self.value(expr, res[1], res[2])

    def join(self, left_rows, right_rows, j, ri_src):
        lref, rref = j.left, j.right
        if lref.resolved[0] == ri_src:
            lref, rref = rref, lref
        lsrc, lcol = lref.resolved
        rcol = rref.resolved[1]
        index = {}
        for ri, r in enumerate(right_rows):
            k = join_key(r.get(rcol))
            if k is not None:
                index.setdefault(k, []).append(ri)
        out = []
        matched_right = set()
        for l in left_rows:
            ls = l[lsrc]
            k = join_key(None if ls is None else ls.get(lcol))
            hits = index.get(k, []) if k is not None else []
            for ri in hits:
                out.append(l + (right_rows[ri],))
                matched_right.add(ri)
            if not hits and j.kind in ("LEFT", "FULL"):
                out.append(l + (None,))
        if j.kind in ("RIGHT", "FULL"):
            for ri, r in enumerate(right_rows):
                if ri not in matched_right:
                    out.append((None,) * ri_src + (r,))
        return out


def to_number(v, op):
    if v is None or is_num(v):
        return v
    if isinstance(v, str):
        n = parse_number(v.strip())
        if n is not None:
            return n
    raise QueryError(f"Operator {op!r} requires numeric operands, got {v!r}")


def arith(op, a, b):
    a, b = to_number(a, op), to_number(b, op)
    if a is None or b is None:
        return None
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
    else:  # %
        if b == 0:
            return None
        r = a % b
    if isinstance(r, float):
        r = round(r, 10)
    return r


def join_key(v):
    if v is None:
        return None
    if is_num(v):
        return ("n", float(v))
    n = parse_number(v.strip())
    if n is not None:
        return ("n", float(n))
    return ("s", v)


def group_key_value(v):
    if is_num(v):
        return ("n", float(v))
    return ("s", v)


def aggregate_values(func, vals, label):
    vals = [v for v in vals if v is not None]
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        if not all(is_num(v) for v in vals):
            raise QueryError(f"{func} requires a numeric column: {label}")
        total = sum(vals)
        if func == "AVG":
            return total / len(vals)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    keyed = sorted(vals, key=sort_key)
    return keyed[0] if func == "MIN" else keyed[-1]


def frame_bounds(w, j, m, pstart, pend):
    """Inclusive [lo, hi] frame for row j of an ordered partition of size m."""
    if w.frame is None:
        if not w.order:
            return 0, m - 1
        return 0, pend[j]
    mode, start, end = w.frame

    def bound(b, is_start):
        kind, n = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return m - 1
        if kind == "CR":
            if mode == "RANGE":
                return pstart[j] if is_start else pend[j]
            return j
        if kind == "P":
            return j - n
        return j + n

    lo = max(bound(start, True), 0)
    hi = min(bound(end, False), m - 1)
    return lo, hi


def collect_windows(node, out):
    if isinstance(node, WindowFunc):
        out.append(node)
    elif isinstance(node, Compare):
        collect_windows(node.left, out)
        collect_windows(node.right, out)
    elif isinstance(node, Like):
        collect_windows(node.left, out)
        collect_windows(node.pattern, out)
    elif isinstance(node, IsNull):
        collect_windows(node.operand, out)
    elif isinstance(node, BoolOp):
        for i in node.items:
            collect_windows(i, out)
    elif isinstance(node, Not):
        collect_windows(node.item, out)
    elif isinstance(node, Arith):
        collect_windows(node.left, out)
        collect_windows(node.right, out)
    elif isinstance(node, Neg):
        collect_windows(node.item, out)


def contains_agg(node):
    if isinstance(node, Aggregate):
        return True
    if isinstance(node, (Compare,)):
        return contains_agg(node.left) or contains_agg(node.right)
    if isinstance(node, Like):
        return contains_agg(node.left) or contains_agg(node.pattern)
    if isinstance(node, IsNull):
        return contains_agg(node.operand)
    if isinstance(node, BoolOp):
        return any(contains_agg(i) for i in node.items)
    if isinstance(node, Not):
        return contains_agg(node.item)
    if isinstance(node, Arith):
        return contains_agg(node.left) or contains_agg(node.right)
    if isinstance(node, Neg):
        return contains_agg(node.item)
    if isinstance(node, InSubquery):
        return contains_agg(node.left)
    return False


def check_grouped(node, group_keys):
    if isinstance(node, WindowFunc):
        for c in ([node.arg] if node.arg is not None else []) + node.partition \
                + [e for e, _ in node.order]:
            check_grouped(c, group_keys)
    elif isinstance(node, ColumnRef):
        if node.outer is None and node.resolved not in group_keys:
            raise QueryError(
                f"Column {node.text()!r} must appear in the GROUP BY clause "
                f"or be used in an aggregate function")
    elif isinstance(node, Compare):
        check_grouped(node.left, group_keys)
        check_grouped(node.right, group_keys)
    elif isinstance(node, Like):
        check_grouped(node.left, group_keys)
        check_grouped(node.pattern, group_keys)
    elif isinstance(node, IsNull):
        check_grouped(node.operand, group_keys)
    elif isinstance(node, BoolOp):
        for i in node.items:
            check_grouped(i, group_keys)
    elif isinstance(node, Not):
        check_grouped(node.item, group_keys)
    elif isinstance(node, Arith):
        check_grouped(node.left, group_keys)
        check_grouped(node.right, group_keys)
    elif isinstance(node, Neg):
        check_grouped(node.item, group_keys)
    elif isinstance(node, InSubquery):
        check_grouped(node.left, group_keys)


# --------------------------------------------------------------------------- output

def to_markdown(header, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    widths = [max([len(h)] + [len(r[i]) for r in cells]) for i, h in enumerate(header)]

    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ")

    hdr = [esc(h) for h in header]
    cells = [[esc(c) for c in r] for r in cells]
    widths = [max([len(hdr[i])] + [len(r[i]) for r in cells]) for i in range(len(hdr))]
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in cells:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow(["NULL" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8") as fh:
                return fh.read()
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        if not os.path.isdir(args.data):
            raise QueryError(f"Data directory not found: {args.data}")
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(tokenize(sql)).parse()
        sharded = resolve_sharded(args.sharded)
        header, rows = run(Shared(args.data, sharded), query, None, None)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.code
    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as e:
            print(f"Error: cannot write output: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    code = main()
    if "pyarrow" in sys.modules:
        # pyarrow's background thread pools can occasionally deadlock during
        # interpreter shutdown; all work is done, so flush and exit directly.
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code or 0)
    sys.exit(code)
