#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2 compressed)."""

import argparse
import csv
import os
import re
import sys


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""
    code = 3

    def __init__(self, kind, msg):
        self.kind = kind  # INVALID_WINDOW_SPEC / FRAME_ERROR / NESTED_WINDOW_ERROR
        super().__init__(f"WINDOW_ERROR ({kind}): {msg}")


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""
    code = 4

    def __init__(self, kind, msg):
        self.kind = kind  # INVALID_CTE_SYNTAX / RECURSIVE_DEPTH_EXCEEDED / CTE_NOT_FOUND / CYCLIC_REFERENCE
        super().__init__(f"CTE_ERROR ({kind}): {msg}")


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""
    code = 5

    def __init__(self, kind, msg):
        self.kind = kind  # SCALAR_SUBQUERY_MULTIPLE_ROWS / INVALID_SUBQUERY_REFERENCE / CORRELATED_SUBQUERY_ERROR
        super().__init__(f"SUBQUERY_ERROR ({kind}): {msg}")


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "WITH", "UNION", "ALL", "EXISTS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<ident>""" + _IDENT + r""")
  | (?P<op><=|>=|!=|<>|==|=|<|>|\(|\)|,|\*|\.|;|-|\+|/|%)
    """,
    re.VERBOSE,
)


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return f"Token({self.kind}, {self.value!r})"


def tokenize(sql):
    tokens = []
    pos = 0
    n = len(sql)
    while pos < n:
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character at position {pos}: {sql[pos]!r}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "number":
            val = float(text) if "." in text else int(text)
            tokens.append(Token("number", val, m.start(), m.end()))
        elif kind == "string":
            tokens.append(Token("string", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qident":
            if text[0] == '"':
                val = text[1:-1].replace('""', '"')
            else:
                val = text[1:-1]
            tokens.append(Token("ident", val, m.start(), m.end()))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                tokens.append(Token("kw", up, m.start(), m.end()))
            else:
                tokens.append(Token("ident", text, m.start(), m.end()))
        else:
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            tokens.append(Token("op", text, m.start(), m.end()))
        pos = m.end()
    tokens.append(Token("eof", None, n, n))
    return tokens


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Literal:
    def __init__(self, value):
        self.value = value


class ColumnRef:
    def __init__(self, parts):
        self.parts = parts  # list of identifier parts
        self.resolved = None  # (binding index, column name)

    @property
    def column(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None


class Aggregate:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None for COUNT(*), else expression
        self.distinct = distinct
        self.filter = filter  # FILTER (WHERE ...) condition or None


class WindowFunc:
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # ROW_NUMBER/RANK/DENSE_RANK/COUNT/SUM/AVG/MIN/MAX
        self.arg = arg  # None for COUNT(*) and ranking functions
        self.partition = partition  # list of ColumnRef
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, (kind, n), (kind, n))
        self.filter = None


class Compare:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Like:
    def __init__(self, left, pattern, negate):
        self.left = left
        self.pattern = pattern
        self.negate = negate
        self._regex_cache = {}


class IsNull:
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class BoolOp:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items


class Not:
    def __init__(self, expr):
        self.expr = expr


class Negate:
    def __init__(self, expr):
        self.expr = expr


class BinOp:
    def __init__(self, op, left, right):
        self.op = op  # + - * / %
        self.left = left
        self.right = right


class SubqueryExpr:
    """Scalar subquery."""
    def __init__(self, query):
        self.query = query


class Exists:
    def __init__(self, query):
        self.query = query


class InSubquery:
    def __init__(self, left, query):
        self.left = left
        self.query = query


SUBQUERY_NODES = (SubqueryExpr, Exists, InSubquery)


class Star:
    pass


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr = expr
        self.alias = alias
        self.text = text


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # derived table statement, or None


class Join:
    def __init__(self, kind, table, on):
        self.kind = kind
        self.table = table
        self.on = on


class OrderItem:
    def __init__(self, expr, desc):
        self.expr = expr
        self.desc = desc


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
        self.ctes = None  # WithClause or None


class Compound:
    """SELECT ... UNION [ALL] SELECT ..."""
    def __init__(self, parts, alls):
        self.parts = parts  # list of Query
        self.alls = alls  # alls[i]: UNION ALL between parts[i] and parts[i+1]
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = None


class CTE:
    def __init__(self, name, columns, body):
        self.name = name
        self.columns = columns  # list of names or None
        self.body = body


class WithClause:
    def __init__(self, recursive, ctes):
        self.recursive = recursive
        self.ctes = ctes


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.i = 0

    def peek(self, k=0):
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def next(self):
        t = self.tokens[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "op" and t.value in ops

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
            raise QueryError(f"Expected {kw} but found {self._desc(self.peek())}")
        return t

    def expect_op(self, op):
        t = self.accept_op(op)
        if t is None:
            raise QueryError(f"Expected '{op}' but found {self._desc(self.peek())}")
        return t

    @staticmethod
    def _desc(tok):
        if tok.kind == "eof":
            return "end of query"
        return repr(tok.value)

    def expect_ident(self):
        t = self.peek()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {self._desc(t)}")
        return self.next().value

    def dotted_name(self):
        parts = [self.expect_ident()]
        while self.at_op(".") and self.peek(1).kind == "ident":
            self.next()
            parts.append(self.next().value)
        return parts

    # ---- statement ----
    def parse(self):
        stmt = self.statement()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self._desc(self.peek())}")
        return stmt

    def at_query_start(self, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def statement(self):
        with_clause = None
        if self.at_kw("WITH"):
            with_clause = self.with_clause()
            if not self.at_kw("SELECT"):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"Expected SELECT after WITH clause but found {self._desc(self.peek())}")
        stmt = self.compound()
        stmt.ctes = with_clause
        return stmt

    def with_clause(self):
        bad = "INVALID_CTE_SYNTAX"
        self.expect_kw("WITH")
        recursive = False
        if self.at_word("RECURSIVE"):
            self.next()
            recursive = True
        ctes = []
        while True:
            t = self.peek()
            if t.kind != "ident":
                raise CteError(bad, f"Expected CTE name but found {self._desc(t)}")
            name = self.next().value
            columns = None
            if self.accept_op("("):
                columns = []
                while True:
                    t = self.peek()
                    if t.kind != "ident":
                        raise CteError(bad, f"Expected column name in CTE column list but found {self._desc(t)}")
                    columns.append(self.next().value)
                    if not self.accept_op(","):
                        break
                if not self.accept_op(")"):
                    raise CteError(bad, f"Expected ')' after CTE column list but found {self._desc(self.peek())}")
            if not self.accept_kw("AS"):
                raise CteError(bad, f"Expected AS after CTE name but found {self._desc(self.peek())}")
            if not self.accept_op("("):
                raise CteError(bad, f"Expected '(' after AS but found {self._desc(self.peek())}")
            if not self.at_query_start():
                raise CteError(bad, f"Expected SELECT in CTE body but found {self._desc(self.peek())}")
            body = self.statement()
            if not self.accept_op(")"):
                raise CteError(bad, f"Expected ')' after CTE body but found {self._desc(self.peek())}")
            ctes.append(CTE(name, columns, body))
            if not self.accept_op(","):
                break
        return WithClause(recursive, ctes)

    def compound(self):
        parts = [self.select_core()]
        alls = []
        while self.accept_kw("UNION"):
            alls.append(bool(self.accept_kw("ALL")))
            parts.append(self.select_core())
        stmt = parts[0] if len(parts) == 1 else Compound(parts, alls)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            stmt.order_by.append(self.order_item())
            while self.accept_op(","):
                stmt.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            stmt.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            stmt.offset = self.nonneg_int("OFFSET")
        return stmt

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items = self.select_list()
        if self.accept_kw("FROM"):
            q.table = self.table_ref()
            while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
                q.joins.append(self.join())
        if self.accept_kw("WHERE"):
            q.where = self.expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.accept_op(","):
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.expr()
        return q

    def subquery(self):
        """Parse `( statement )` (the '(' is the current token)."""
        self.expect_op("(")
        stmt = self.statement()
        self.expect_op(")")
        return stmt

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return self.next().value

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        start = self.peek().start
        if self.at_op("*"):
            self.next()
            return SelectItem(Star(), None, "*")
        expr = self.expr()
        end = self.tokens[self.i - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("ident", "string"):
                alias = self.next().value
            else:
                raise QueryError("Expected alias after AS")
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias, text)

    def table_ref(self):
        if self.at_op("(") and self.at_query_start(1):
            sub = self.subquery()
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_ident()
            elif self.peek().kind == "ident":
                alias = self.next().value
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table subquery requires an alias")
            return TableRef(alias, alias, sub)
        name = ".".join(self.dotted_name())
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def join(self):
        kind = "INNER"
        if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
            kind = self.next().value
            if kind != "INNER":
                self.accept_kw("OUTER")
        self.expect_kw("JOIN")
        table = self.table_ref()
        self.expect_kw("ON")
        on = self.expr()
        return Join(kind, table, on)

    def order_item(self):
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(e, desc)

    def column_ref(self):
        return ColumnRef(self.dotted_name())

    # ---- expressions ----
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        if self.at_kw("EXISTS"):
            self.next()
            if not (self.at_op("(") and self.at_query_start(1)):
                raise QueryError(f"Expected subquery after EXISTS but found {self._desc(self.peek())}")
            return Exists(self.subquery())
        return self.comparison()

    def comparison(self):
        left = self.additive()
        if self.at_op("=", "!=", "<", "<=", ">", ">="):
            op = self.next().value
            right = self.additive()
            return Compare(op, left, right)
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.next()
            self.next()
            return Like(left, self.additive(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.additive(), False)
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "IN":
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

    def in_list(self, left):
        """Parse `( literal [, literal ...] )`; desugar to OR of equalities.
        `( SELECT ... )` yields an IN-subquery."""
        if self.at_op("(") and self.at_query_start(1):
            return InSubquery(left, self.subquery())
        self.expect_op("(")
        items = []
        while True:
            t = self.peek()
            if t.kind == "op" and t.value == "-" and self.peek(1).kind == "number":
                self.next()
                items.append(Literal(-self.next().value))
            elif t.kind in ("number", "string"):
                self.next()
                items.append(Literal(t.value))
            elif t.kind == "kw" and t.value == "NULL":
                self.next()
                items.append(Literal(None))
            else:
                raise QueryError(f"Expected literal in IN list but found {self._desc(t)}")
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return BoolOp("OR", [Compare("=", left, lit) for lit in items])

    def additive(self):
        left = self.term()
        while self.at_op("+", "-"):
            op = self.next().value
            left = BinOp(op, left, self.term())
        return left

    def term(self):
        left = self.operand()
        while self.at_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.operand())
        return left

    def operand(self):
        t = self.peek()
        if t.kind == "op" and t.value in ("-", "+"):
            self.next()
            nt = self.peek()
            if t.value == "+":
                return self.operand()
            if nt.kind == "number":
                self.next()
                return Literal(-nt.value)
            return Negate(self.operand())
        if t.kind == "op" and t.value == "(" and self.at_query_start(1):
            return SubqueryExpr(self.subquery())
        if t.kind == "kw" and t.value == "EXISTS":
            self.next()
            if not (self.at_op("(") and self.at_query_start(1)):
                raise QueryError(f"Expected subquery after EXISTS but found {self._desc(self.peek())}")
            return Exists(self.subquery())
        if t.kind == "number":
            self.next()
            return Literal(t.value)
        if t.kind == "string":
            self.next()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "ident":
            if self.peek(1).kind == "op" and self.peek(1).value == "(":
                up = t.value.upper()
                if up in AGGREGATES:
                    return self.aggregate()
                if up in RANKING:
                    return self.ranking()
            return self.column_ref()
        raise QueryError(f"Unexpected token {self._desc(t)}")

    def aggregate(self):
        func = self.next().value.upper()
        self.expect_op("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.at_op("*"):
            if func != "COUNT" or distinct:
                raise QueryError(f"{func}(*) is not allowed")
            self.next()
            arg = None
        elif self.peek().kind == "ident" and self.at_op_k(1, "(") \
                and self.peek().value.upper() in (AGGREGATES | RANKING):
            arg = self.operand()
            if contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
            raise QueryError("Nested aggregates are not allowed")
        else:
            arg = self.expr()
            if contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
            if contains_aggregate(arg):
                raise QueryError("Nested aggregates are not allowed")
        self.expect_op(")")
        flt = None
        if self.at_word("FILTER") and self.at_op_k(1, "("):
            self.next()
            self.next()
            self.expect_kw("WHERE")
            flt = self.expr()
            self.expect_op(")")
            if contains_aggregate(flt) or contains_window(flt):
                raise QueryError("Aggregates are not allowed in FILTER")
        if self.at_word("OVER"):
            self.next()
            if distinct:
                raise WindowError("INVALID_WINDOW_SPEC", "DISTINCT is not supported in window functions")
            partition, order, frame = self.window_spec()
            w = WindowFunc(func, arg, partition, order, frame)
            w.filter = flt
            return w
        return Aggregate(func, arg, distinct, flt)

    # ---- window functions ----
    def at_op_k(self, k, op):
        t = self.peek(k)
        return t.kind == "op" and t.value == op

    def at_word(self, *words):
        t = self.peek()
        return t.kind in ("ident", "kw") and isinstance(t.value, str) and t.value.upper() in words

    def expect_word(self, word, kind, msg=None):
        if not self.at_word(word):
            raise WindowError(kind, msg or f"Expected {word} but found {self._desc(self.peek())}")
        return self.next()

    def ranking(self):
        func = self.next().value.upper()
        self.expect_op("(")
        if not self.at_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
        self.next()
        if not self.at_word("OVER"):
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
        self.next()
        partition, order, frame = self.window_spec()
        return WindowFunc(func, None, partition, order, frame)

    def window_spec(self):
        bad = "INVALID_WINDOW_SPEC"
        if not self.at_op("("):
            raise WindowError(bad, f"Expected '(' after OVER but found {self._desc(self.peek())}")
        self.next()
        partition, order, frame = [], [], None
        try:
            if self.at_word("PARTITION"):
                self.next()
                self.expect_word("BY", bad)
                partition.append(self.column_ref())
                while self.accept_op(","):
                    partition.append(self.column_ref())
            if self.at_kw("ORDER"):
                self.next()
                self.expect_word("BY", bad)
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError(bad, str(e))
        for oi in order:
            if contains_window(oi.expr):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
            if contains_aggregate(oi.expr):
                raise WindowError(bad, "Aggregates are not supported in window ORDER BY")
        if self.at_word("ROWS", "RANGE"):
            frame = self.frame_clause()
        if not self.at_op(")"):
            raise WindowError(bad, f"Expected ')' in window specification but found {self._desc(self.peek())}")
        self.next()
        return partition, order, frame

    def frame_bound(self):
        fe = "FRAME_ERROR"
        if self.at_word("UNBOUNDED"):
            self.next()
            if self.at_word("PRECEDING"):
                self.next()
                return ("UNBOUNDED_PRECEDING", None)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("UNBOUNDED_FOLLOWING", None)
            raise WindowError(fe, "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_word("CURRENT"):
            self.next()
            self.expect_word("ROW", fe)
            return ("CURRENT", 0)
        t = self.peek()
        if t.kind == "number":
            self.next()
            if t.value < 0:
                raise WindowError(fe, "Frame offset must be non-negative")
            if self.at_word("PRECEDING"):
                self.next()
                return ("PRECEDING", t.value)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("FOLLOWING", t.value)
            raise WindowError(fe, "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError(fe, f"Invalid frame bound {self._desc(t)}")

    def frame_clause(self):
        fe = "FRAME_ERROR"
        mode = self.next().value.upper()
        if self.at_word("BETWEEN"):
            self.next()
            start = self.frame_bound()
            if not self.at_kw("AND"):
                raise WindowError(fe, f"Expected AND in frame clause but found {self._desc(self.peek())}")
            self.next()
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CURRENT", 0)
        order = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                 "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError(fe, "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError(fe, "Frame end cannot be UNBOUNDED PRECEDING")
        if order[start[0]] > order[end[0]]:
            raise WindowError(fe, "Frame start cannot come after frame end")
        return (mode, start, end)


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


FORMATS = ("csv", "tsv", "parquet", "json", "jsonl")
COMPRESSIONS = ("gz", "bz2")


def split_data_filename(fname):
    """Return (base, format, compression) for a supported data file, else None."""
    parts = fname.split(".")
    if len(parts) < 2:
        return None
    comp = None
    if parts[-1].lower() in COMPRESSIONS:
        comp = parts.pop().lower()
        if len(parts) < 2:
            return None
    fmt = parts.pop().lower()
    if fmt not in FORMATS:
        return None
    base = ".".join(parts)
    if base == "":
        return None
    return base, fmt, comp


def parse_sharded(specs):
    """Parse --sharded NAME=GLOB values into name -> sorted list of sources."""
    import glob
    result = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
        sources = result.setdefault(name, [])
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_filename(os.path.basename(path))
            if info is None:
                raise QueryError(f"Unsupported shard file format: {path}")
            sources.append((path, info[1], info[2]))
    return result


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression), sorted by filename."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            info = split_data_filename(fname)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, fname)
            rel = os.path.relpath(root, data_dir)
            parts = [] if rel == os.curdir else rel.split(os.sep)
            parts.append(base)
            name = ".".join(p.replace(".", "_") for p in parts)
            tables.setdefault(name, []).append((full, fmt, comp))
            if name.lower() != name:
                tables.setdefault(name.lower(), tables[name])
    return tables


def convert_column(values):
    """Infer numeric types for string values; native (non-str) values are kept."""
    non_null = [v for v in values if v is not None]
    if not non_null:
        return values
    strs = [v for v in non_null if isinstance(v, str)]
    others = [v for v in non_null if not isinstance(v, str)]
    if not strs:
        return values
    if others and not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                          for v in others):
        return [None if v is None else value_to_text(v) for v in values]
    if all(_INT_RE.match(v) for v in strs) and not any(isinstance(v, float) for v in others):
        return [int(v) if isinstance(v, str) else v for v in values]
    if all(_FLOAT_RE.match(v) or _INT_RE.match(v) for v in strs):
        if others or not any(re.match(r"^[+-]?0\d", v) for v in strs):
            return [float(v) if isinstance(v, str) else v for v in values]
    if others:
        return [None if v is None else value_to_text(v) for v in values]
    return values


def _open_bytes(path, comp):
    if comp == "gz":
        import gzip
        return gzip.open(path, "rb")
    if comp == "bz2":
        import bz2
        return bz2.open(path, "rb")
    return open(path, "rb")


def _open_text(path, comp):
    import io
    return io.TextIOWrapper(_open_bytes(path, comp), encoding="utf-8-sig", newline="")


def _native(v):
    """Normalise a value coming from JSON / parquet into int/float/str/bool/None."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if v != v else v
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, ensure_ascii=False)
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def _read_delimited(path, comp, delim):
    try:
        with _open_text(path, comp) as f:
            reader = csv.reader(f, delimiter=delim)
            try:
                header = next(reader)
            except StopIteration:
                raise QueryError(f"Invalid file (missing header): {path}")
            header = [h.strip() for h in header]
            if not header or all(h == "" for h in header):
                raise QueryError(f"Invalid file (missing header): {path}")
            raw = []
            width = len(header)
            for row in reader:
                if not row or (len(row) == 1 and row[0] == "" and width > 1):
                    continue
                if len(row) < width:
                    row = row + [""] * (width - len(row))
                elif len(row) > width:
                    row = row[:width]
                # An empty cell or a cell whose text is exactly NULL is SQL NULL.
                raw.append([None if v == "" or v == "NULL" else v for v in row])
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise QueryError(f"Cannot read {path}: {e}")
    return header, raw


def _records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON record in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[_native(rec.get(k)) for k in header] for rec in records]
    return header, raw


def _read_json(path, comp, lines):
    import json
    try:
        with _open_text(path, comp) as f:
            text = f.read()
        if lines:
            records = [json.loads(l) for l in text.splitlines() if l.strip()]
            return _records_to_table(records, path)
        data = json.loads(text)
    except (OSError, EOFError, UnicodeDecodeError, ValueError) as e:
        raise QueryError(f"Cannot read {path}: {e}")
    if isinstance(data, list):
        return _records_to_table(data, path)
    if isinstance(data, dict):
        if data and all(isinstance(v, list) for v in data.values()):
            header = [str(k) for k in data]
            n = max(len(v) for v in data.values())
            cols = [list(v) + [None] * (n - len(v)) for v in data.values()]
            return header, [[_native(c[i]) for c in cols] for i in range(n)]
        if data and all(isinstance(v, dict) for v in data.values()):
            # pandas "columns" orientation: {col: {index: value}}
            header = [str(k) for k in data]
            index = []
            seen = set()
            for v in data.values():
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            return header, [[_native(data[c].get(i)) for c in data] for i in index]
        if not data:
            raise QueryError(f"Invalid JSON table (no columns): {path}")
        return _records_to_table([data], path)
    raise QueryError(f"Invalid JSON table: {path}")


def _read_parquet(path, comp):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading parquet files requires the 'pyarrow' package")
    try:
        if comp:
            with _open_bytes(path, comp) as f:
                table = pq.read_table(pa.BufferReader(f.read()))
        else:
            table = pq.read_table(path)
    except Exception as e:
        raise QueryError(f"Cannot read {path}: {e}")
    header = [str(n) for n in table.column_names]
    cols = [[_native(v) for v in table.column(i).to_pylist()] for i in range(len(header))]
    return header, [[c[j] for c in cols] for j in range(table.num_rows)]


def read_file(path, fmt, comp):
    if fmt == "csv":
        return _read_delimited(path, comp, ",")
    if fmt == "tsv":
        return _read_delimited(path, comp, "\t")
    if fmt == "json":
        return _read_json(path, comp, False)
    if fmt == "jsonl":
        return _read_json(path, comp, True)
    if fmt == "parquet":
        return _read_parquet(path, comp)
    raise QueryError(f"Unsupported format: {fmt}")


def _is_empty_file(path, comp):
    """True if the file has no content (0 bytes, or only whitespace / BOM)."""
    try:
        if not comp:
            if os.path.getsize(path) == 0:
                return True
            if os.path.getsize(path) > 64:
                return False
        with _open_bytes(path, comp) as f:
            chunk = f.read(65)
        if len(chunk) > 64:
            return False
        return chunk.replace(b"\xef\xbb\xbf", b"").strip() == b""
    except (OSError, EOFError):
        return False


def load_table(sources, skip_empty=False):
    header = None
    raw = []
    first = None
    for path, fmt, comp in sources:
        if skip_empty and _is_empty_file(path, comp):
            # An empty shard contributes no rows and no schema.
            continue
        h, rows = read_file(path, fmt, comp)
        if header is None:
            header, first = h, path
        elif h != header:
            raise QueryError(
                f"Column mismatch between {os.path.basename(first)} {header} "
                f"and {os.path.basename(path)} {h}"
            )
        raw.extend(rows)
    if header is None:
        return [], []
    width = len(header)
    cols = [convert_column([r[i] for r in raw]) for i in range(width)]
    rows = [tuple(cols[i][j] for i in range(width)) for j in range(len(raw))]
    return header, rows


# --------------------------------------------------------------------------
# Evaluation helpers
# --------------------------------------------------------------------------

def _to_number(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        if _INT_RE.match(s):
            return int(s)
        if _FLOAT_RE.match(s):
            return float(s)
    return None


def compare_values(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str) and isinstance(b, str):
        x, y = a, b
    elif isinstance(a, str) or isinstance(b, str):
        na, nb = _to_number(a), _to_number(b)
        if na is not None and nb is not None:
            x, y = na, nb
        else:
            x, y = str(a), str(b)
    else:
        x, y = a, b
    if op == "=":
        return x == y
    if op == "!=":
        return x != y
    if op == "<":
        return x < y
    if op == "<=":
        return x <= y
    if op == ">":
        return x > y
    if op == ">=":
        return x >= y
    raise QueryError(f"Unknown operator {op}")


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


def value_to_text(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return "NULL"
        r = round(v, 9)
        if r == int(r) and abs(r) < 1e15:
            return str(int(r))
        return "%.15g" % v
    return str(v)


def _children(e):
    """Direct sub-expressions evaluated in the same scope (subquery bodies,
    aggregate and window arguments are not included)."""
    if isinstance(e, (Compare, BinOp)):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.left, e.pattern]
    if isinstance(e, IsNull):
        return [e.expr]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, (Not, Negate)):
        return [e.expr]
    if isinstance(e, InSubquery):
        return [e.left]
    return []


def windows_in(e):
    if isinstance(e, WindowFunc):
        yield e
        return
    for c in _children(e):
        yield from windows_in(c)


def contains_window(e):
    return any(True for _ in windows_in(e))


def aggregates_in(e):
    if isinstance(e, Aggregate):
        yield e
        return
    for c in _children(e):
        yield from aggregates_in(c)


def contains_aggregate(e):
    return any(True for _ in aggregates_in(e))


def column_refs(e, include_agg_args=False):
    """Yield column refs in expression (outside aggregates unless asked)."""
    if isinstance(e, ColumnRef):
        yield e
    elif isinstance(e, Aggregate):
        if include_agg_args:
            if e.arg is not None:
                yield from column_refs(e.arg, True)
            if e.filter is not None:
                yield from column_refs(e.filter, True)
    elif isinstance(e, WindowFunc):
        if include_agg_args:
            if e.arg is not None:
                yield from column_refs(e.arg, True)
            if e.filter is not None:
                yield from column_refs(e.filter, True)
            for p in e.partition:
                yield p
            for oi in e.order:
                yield from column_refs(oi.expr, True)
    else:
        for c in _children(e):
            yield from column_refs(c, include_agg_args)


def _all_exprs_of_expr(e):
    """Every expression node reachable without entering subquery bodies."""
    yield e
    kids = list(_children(e))
    if isinstance(e, Aggregate):
        kids += [x for x in (e.arg, e.filter) if x is not None]
    elif isinstance(e, WindowFunc):
        kids += [x for x in (e.arg, e.filter) if x is not None]
        kids += list(e.partition) + [oi.expr for oi in e.order]
    for c in kids:
        yield from _all_exprs_of_expr(c)


def stmt_parts(stmt):
    """Yield (expressions, table refs, nested statements) components of a statement."""
    if isinstance(stmt, Compound):
        for p in stmt.parts:
            yield from stmt_parts(p)
        for oi in stmt.order_by:
            yield ("expr", oi.expr)
    else:
        for it in stmt.items:
            if not isinstance(it.expr, Star):
                yield ("expr", it.expr)
        for x in [stmt.where, stmt.having] + list(stmt.group_by) + [oi.expr for oi in stmt.order_by]:
            if x is not None:
                yield ("expr", x)
        if stmt.table is not None:
            yield ("table", stmt.table)
        for j in stmt.joins:
            yield ("table", j.table)
            yield ("expr", j.on)
    if stmt.ctes is not None:
        for c in stmt.ctes.ctes:
            yield ("stmt", c.body)


def nested_statements(stmt):
    """Directly nested statements (subqueries, derived tables, CTE bodies)."""
    for kind, x in stmt_parts(stmt):
        if kind == "stmt":
            yield x
        elif kind == "table":
            if x.subquery is not None:
                yield x.subquery
        else:
            for n in _all_exprs_of_expr(x):
                if isinstance(n, SUBQUERY_NODES):
                    yield n.query


def has_nested(stmt):
    cached = getattr(stmt, "_has_nested", None)
    if cached is None:
        cached = stmt._has_nested = any(True for _ in nested_statements(stmt))
    return cached


def referenced_tables(stmt):
    """Lower-cased names of all tables referenced anywhere in a statement."""
    out = set()
    for kind, x in stmt_parts(stmt):
        if kind == "table" and x.subquery is None:
            out.add(x.name.lower())
    for sub in nested_statements(stmt):
        out |= referenced_tables(sub)
    return out


class Binding:
    def __init__(self, table_name, alias, header, rows, offset):
        self.table_name = table_name
        self.alias = alias
        self.header = header
        self.rows = rows
        self.offset = offset  # column offset in combined row
        self.col_index = {}
        for i, h in enumerate(header):
            self.col_index.setdefault(h, i)
            self.col_index.setdefault(h.lower(), i)

    def qualifiers(self):
        names = {self.table_name, self.table_name.lower()}
        if self.alias:
            names.add(self.alias)
            names.add(self.alias.lower())
        # Allow last component of nested table name when not aliased.
        return names

    def find(self, col):
        if col in self.col_index:
            return self.col_index[col]
        return self.col_index.get(col.lower())


class Engine:
    def __init__(self, data_dir, sharded=None):
        if not os.path.isdir(data_dir):
            raise QueryError(f"Data directory not found: {data_dir}")
        self.tables = discover_tables(data_dir)
        self.sharded_ids = set()
        for name, sources in (sharded or {}).items():
            self.tables[name] = sources
            self.sharded_ids.add(id(sources))
            if name.lower() != name:
                self.tables[name.lower()] = sources
        self.table_cache = {}
        self._init_scope(None, {})

    def _init_scope(self, outer, ctes):
        self.bindings = []
        self.win_values = {}
        self.win_idx = None
        self.outer = outer  # enclosing executor (correlated subqueries)
        self.ctes = ctes  # lower-cased name -> (header, rows)
        self.cur_row = None  # row currently being evaluated (seen by subqueries)
        self.uses_outer = False
        self.sub_cache = {}
        self.lateral_parent = None

    def sub(self, outer=None, ctes=None):
        """New executor sharing loaded data, with its own query state."""
        e = object.__new__(Engine)
        e.tables = self.tables
        e.sharded_ids = self.sharded_ids
        e.table_cache = self.table_cache
        e._init_scope(outer, self.ctes if ctes is None else ctes)
        return e

    def get_table(self, name):
        key = name.lower()
        if key in self.ctes:
            return self.ctes[key]
        path = self.tables.get(name) or self.tables.get(key)
        if path is None:
            if self.ctes:
                raise CteError("CTE_NOT_FOUND", f"Unknown table or CTE: {name}")
            raise QueryError(f"Unknown table: {name}")
        cached = self.table_cache.get(id(path))
        if cached is None:
            cached = self.table_cache[id(path)] = load_table(
                path, skip_empty=id(path) in self.sharded_ids)
        return cached

    def get_source(self, tref):
        if tref.subquery is not None:
            # A derived table may reference the enclosing query's outer scope
            # (when it is itself inside a subquery), but not sibling FROM items.
            d = self.sub(self.outer, self.ctes)
            d.lateral_parent = self
            result = d.run(tref.subquery)
            if d.uses_outer:
                self.uses_outer = True
            return result
        return self.get_table(tref.name)

    # ---- column resolution ----
    def _resolve_local(self, ref):
        """Index of ref among this executor's bindings, or None if not found."""
        qual = ref.qualifier
        col = ref.column
        if qual is not None:
            matches = [b for b in self.bindings if qual in b.qualifiers() or qual.lower() in b.qualifiers()]
            if not matches:
                return None
            b = matches[0]
            idx = b.find(col)
            if idx is None:
                return None
            return b.offset + idx
        found = []
        for b in self.bindings:
            idx = b.find(col)
            if idx is not None:
                found.append(b.offset + idx)
        if not found:
            return None
        if len(found) > 1:
            raise QueryError(f"Ambiguous column: {col}")
        return found[0]

    def resolve(self, ref):
        if ref.resolved is not None:
            return ref.resolved
        idx = self._resolve_local(ref)
        if idx is not None:
            ref.resolved = idx
            return idx
        e, depth = self.outer, 1
        while e is not None:
            idx = e._resolve_local(ref)
            if idx is not None:
                x = self
                for _ in range(depth):
                    x.uses_outer = True
                    x = x.outer
                ref.resolved = ("outer", depth, idx)
                return ref.resolved
            e, depth = e.outer, depth + 1
        name = ".".join(ref.parts)
        lp = self.lateral_parent
        while lp is not None:
            try:
                found = lp._resolve_local(ref)
            except QueryError:
                found = None
            if found is not None:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    f"Derived table cannot reference outer column {name}")
            lp = lp.lateral_parent
        if self.outer is not None:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"Unknown column in subquery: {name}")
        qual = ref.qualifier
        if qual is not None and not any(
                qual in b.qualifiers() or qual.lower() in b.qualifiers() for b in self.bindings):
            raise QueryError(f"Unknown table or alias: {qual}")
        raise QueryError(f"Unknown column: {name}")

    def run_subquery(self, node, row):
        cached = self.sub_cache.get(id(node))
        if cached is not None:
            return cached
        self.cur_row = row
        sub = self.sub(self, self.ctes)
        result = sub.run(node.query)
        # Column refs are resolved once (cached on the AST), so correlation is
        # only observable on the first execution of this subquery node.
        if getattr(node, "correlated", None) is None:
            node.correlated = sub.uses_outer or has_nested(node.query)
        if not node.correlated:
            self.sub_cache[id(node)] = result
        return result

    def resolve_all(self, e):
        for ref in column_refs(e, include_agg_args=True):
            self.resolve(ref)

    # ---- expression evaluation ----
    def eval(self, e, row, group=None):
        if isinstance(e, Literal):
            return e.value
        if isinstance(e, ColumnRef):
            r = self.resolve(e)
            if type(r) is int:
                return row[r]
            x = self
            for _ in range(r[1]):
                x = x.outer
            return x.cur_row[r[2]]
        if isinstance(e, BinOp):
            return arith(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, SubqueryExpr):
            names, rows = self.run_subquery(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Scalar subquery must return exactly one column")
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned more than one row")
            return rows[0][0] if rows else None
        if isinstance(e, Exists):
            names, rows = self.run_subquery(e, row)
            return bool(rows)
        if isinstance(e, InSubquery):
            v = self.eval(e.left, row, group)
            names, rows = self.run_subquery(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "IN subquery must return exactly one column")
            if v is None:
                return None if rows else False
            saw_null = False
            for r in rows:
                c = compare_values("=", v, r[0])
                if c is True:
                    return True
                if c is None:
                    saw_null = True
            return None if saw_null else False
        if isinstance(e, Aggregate):
            if group is None:
                raise QueryError("Aggregate not allowed here")
            return self.eval_aggregate(e, group)
        if isinstance(e, WindowFunc):
            vals = self.win_values.get(id(e))
            if vals is None or self.win_idx is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed here")
            return vals[self.win_idx]
        if isinstance(e, Compare):
            return compare_values(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, Like):
            v = self.eval(e.left, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = value_to_text(p)
            rx = e._regex_cache.get(p)
            if rx is None:
                rx = e._regex_cache[p] = like_regex(p)
            res = rx.fullmatch(value_to_text(v)) is not None
            return (not res) if e.negate else res
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negate else (v is None)
        if isinstance(e, BoolOp):
            if e.op == "AND":
                result = True
                for x in e.items:
                    v = truth(self.eval(x, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for x in e.items:
                v = truth(self.eval(x, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.expr, row, group))
            return None if v is None else not v
        if isinstance(e, Negate):
            v = _to_number(self.eval(e.expr, row, group))
            return None if v is None else -v
        raise QueryError("Unsupported expression")

    def eval_aggregate(self, agg, group):
        if agg.filter is not None:
            group = [r for r in group if truth(self.eval(agg.filter, r)) is True]
        if agg.arg is None:
            return len(group)
        vals = [self.eval(agg.arg, r) for r in group]
        vals = [v for v in vals if v is not None]
        if agg.distinct:
            seen = []
            keys = set()
            for v in vals:
                k = norm_key(v)
                if k not in keys:
                    keys.add(k)
                    seen.append(v)
            vals = seen
        f = agg.func
        if f == "COUNT":
            return len(vals)
        if not vals:
            return None
        if f == "SUM":
            nums = []
            for v in vals:
                n = _to_number(v)
                if n is None:
                    raise QueryError("SUM requires numeric values")
                nums.append(n)
            total = sum(nums)
            if isinstance(total, float):
                total = round(total, 9)
            return total
        if f == "AVG":
            nums = []
            for v in vals:
                n = _to_number(v)
                if n is None:
                    raise QueryError("AVG requires numeric values")
                nums.append(n)
            return sum(nums) / len(nums)
        key = sort_key
        if f == "MIN":
            return min(vals, key=key)
        if f == "MAX":
            return max(vals, key=key)
        raise QueryError(f"Unknown aggregate {f}")

    # ---- execution ----
    def execute(self, stmt):
        return self.run(stmt)

    def run(self, stmt):
        """Execute a statement (optionally with a WITH clause) -> (names, rows)."""
        if stmt.ctes is not None:
            ctes = dict(self.ctes)
            self.materialize_ctes(stmt.ctes, ctes)
            self.ctes = ctes
        if isinstance(stmt, Compound):
            return self.execute_compound(stmt)
        return self.execute_select(stmt)

    def _run_part(self, part, ctes=None):
        sub = self.sub(self.outer, self.ctes if ctes is None else ctes)
        result = sub.execute_select(part)
        if sub.uses_outer:
            self.uses_outer = True
        return result

    def execute_compound(self, stmt):
        names = None
        result = []
        for i, part in enumerate(stmt.parts):
            n, rows = self._run_part(part)
            if names is None:
                names = n
            elif len(n) != len(names):
                raise QueryError("Each UNION query must have the same number of columns")
            result.extend(rows)
            if i > 0 and not stmt.alls[i - 1]:
                result = dedupe_rows(result)
        if stmt.order_by:
            lower = {}
            for i, nm in enumerate(names):
                lower.setdefault(str(nm).lower(), i)
            keys = []
            for oi in stmt.order_by:
                ex = oi.expr
                if isinstance(ex, Literal) and isinstance(ex.value, int) and 1 <= ex.value <= len(names):
                    idx = ex.value - 1
                elif isinstance(ex, ColumnRef) and ex.column.lower() in lower:
                    idx = lower[ex.column.lower()]
                else:
                    raise QueryError("ORDER BY on UNION must reference an output column")
                keys.append((idx, oi.desc))
            for idx, desc in reversed(keys):
                result.sort(key=lambda r, i=idx: order_sort_key(r[i]), reverse=desc)
        start = stmt.offset or 0
        if stmt.limit is not None:
            result = result[start:start + stmt.limit]
        else:
            result = result[start:]
        return names, result

    # ---- CTEs ----
    def materialize_ctes(self, wc, ctes):
        defined = {}
        for c in wc.ctes:
            key = c.name.lower()
            if key in defined:
                raise CteError("INVALID_CTE_SYNTAX", f"CTE name '{c.name}' specified more than once")
            defined[key] = c
        deps = {}
        for key, c in defined.items():
            refs = referenced_tables(c.body) & set(defined)
            if not wc.recursive and key in refs:
                # Without RECURSIVE the name inside the body means a base
                # table; if there is none, the CTE refers to itself.
                if key not in self.ctes and not (self.tables.get(c.name) or self.tables.get(key)):
                    raise CteError("CYCLIC_REFERENCE",
                                   f"CTE '{c.name}' references itself without WITH RECURSIVE")
                refs.discard(key)
            deps[key] = refs
        # Order by dependencies (cycles between distinct CTEs are errors).
        order, state = [], {}

        def visit(k, path):
            st = state.get(k)
            if st == 2:
                return
            if st == 1:
                cyc = path[path.index(k):] + [k]
                raise CteError("CYCLIC_REFERENCE",
                               "Cyclic reference between CTEs: " + " -> ".join(defined[x].name for x in cyc))
            state[k] = 1
            for d in sorted(deps[k] - {k}, key=lambda x: list(defined).index(x)):
                visit(d, path + [k])
            state[k] = 2
            order.append(k)

        for k in defined:
            visit(k, [])
        for k in order:
            c = defined[k]
            if wc.recursive and k in deps[k]:
                header, rows = self.recursive_cte(c, ctes)
            else:
                header, rows = self.sub(None, dict(ctes)).run(c.body)
                header = self.cte_columns(c, header)
            ctes[k] = (header, rows)

    @staticmethod
    def cte_columns(c, header):
        if c.columns is None:
            return list(header)
        if len(c.columns) != len(header):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE '{c.name}' has {len(c.columns)} column names but its query "
                           f"returns {len(header)} columns")
        return list(c.columns)

    def recursive_cte(self, c, ctes):
        key = c.name.lower()
        body = c.body
        if not isinstance(body, Compound):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Recursive CTE '{c.name}' must be of the form anchor UNION [ALL] recursive_member")
        n_anchor = 0
        for part in body.parts:
            if key in referenced_tables(part):
                break
            n_anchor += 1
        if n_anchor == 0:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Recursive CTE '{c.name}' requires a non-recursive anchor member")
        anchors = body.parts[:n_anchor]
        members = body.parts[n_anchor:]
        if any(key not in referenced_tables(p) for p in members):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Non-recursive member after recursive member in CTE '{c.name}'")
        if body.order_by or body.limit is not None or body.offset is not None:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"ORDER BY/LIMIT not allowed in recursive CTE '{c.name}'")
        distinct = not all(body.alls)
        anchor_ctes = dict(ctes)
        anchor_ctes.pop(key, None)
        header = None
        result = []
        for i, part in enumerate(anchors):
            n, rows = self.sub(None, anchor_ctes).execute_select(part)
            if header is None:
                header = n
            elif len(n) != len(header):
                raise QueryError("Each UNION query must have the same number of columns")
            result.extend(rows)
        header = self.cte_columns(c, header)
        seen = set()
        if distinct:
            uniq = []
            for r in result:
                k = row_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            result = uniq
        working = result
        iterations = 0
        while working:
            iterations += 1
            if iterations > MAX_RECURSION_DEPTH:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"Recursive CTE '{c.name}' exceeded {MAX_RECURSION_DEPTH} iterations")
            iter_ctes = dict(ctes)
            iter_ctes[key] = (header, working)
            new = []
            for part in members:
                n, rows = self.sub(None, iter_ctes).execute_select(part)
                if len(n) != len(header):
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"Recursive member of '{c.name}' returns {len(n)} columns, "
                                   f"expected {len(header)}")
                for r in rows:
                    if distinct:
                        k = row_key(r)
                        if k in seen:
                            continue
                        seen.add(k)
                    new.append(r)
            result.extend(new)
            if len(result) > MAX_RECURSION_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"Recursive CTE '{c.name}' produced more than {MAX_RECURSION_ROWS} rows")
            working = new
        return header, result

    def execute_select(self, q):
        # FROM + JOIN
        if q.table is None:
            header, rows = [], [()]
            base = Binding("", None, header, rows, 0)
        else:
            header, rows = self.get_source(q.table)
            base = Binding(q.table.name, q.table.alias, header, rows, 0)
        self.bindings = [base] if q.table is not None else []
        self.check_duplicate_aliases()
        current = list(rows)
        width = len(header)
        for j in q.joins:
            h, r = self.get_source(j.table)
            b = Binding(j.table.name, j.table.alias, h, r, width)
            self.bindings.append(b)
            self.check_duplicate_aliases()
            if contains_aggregate(j.on):
                raise QueryError("Aggregates not allowed in ON clause")
            if contains_window(j.on):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in ON")
            self.resolve_all(j.on)
            current = self.do_join(j.kind, current, width, r, len(h), j.on, b)
            width += len(h)

        # Validate & resolve
        for item in q.items:
            if not isinstance(item.expr, Star):
                self.resolve_all(item.expr)
                for a in aggregates_in(item.expr):
                    if a.arg is not None and contains_aggregate(a.arg):
                        raise QueryError("Nested aggregates are not allowed")
        if q.where is not None:
            if contains_aggregate(q.where):
                raise QueryError("Aggregates are not allowed in WHERE")
            if contains_window(q.where):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in WHERE")
            self.resolve_all(q.where)
        for g in q.group_by:
            self.resolve(g)
        if q.having is not None:
            if contains_window(q.having):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")
            self.resolve_all(q.having)
        for oi in q.order_by:
            self.resolve_window_refs(oi.expr)

        # WHERE
        if q.where is not None:
            current = [r for r in current if truth(self.eval(q.where, r)) is True]

        # Expand select list
        items = []
        for item in q.items:
            if isinstance(item.expr, Star):
                for b in self.bindings:
                    for i, h in enumerate(b.header):
                        ref = ColumnRef([h])
                        ref.resolved = b.offset + i
                        items.append(SelectItem(ref, None, h))
            else:
                items.append(item)
        names = [it.alias if it.alias is not None else
                 (it.expr.column if isinstance(it.expr, ColumnRef) else it.text)
                 for it in items]

        grouped = bool(q.group_by) or any(contains_aggregate(it.expr) for it in items) \
            or (q.having is not None)

        alias_map = {}
        for i, it in enumerate(items):
            if it.alias is not None:
                alias_map.setdefault(it.alias, i)
                alias_map.setdefault(it.alias.lower(), i)

        # Base rows feeding the select list: (row, group)
        bases = []
        if grouped:
            group_idx = [self.resolve(g) for g in q.group_by]
            group_set = set(group_idx)
            for it in items:
                for ref in column_refs(it.expr):
                    if type(self.resolve(ref)) is int and self.resolve(ref) not in group_set:
                        raise QueryError(
                            f"Column '{'.'.join(ref.parts)}' must appear in GROUP BY or be used in an aggregate")
            if q.having is not None:
                for ref in column_refs(q.having):
                    if type(self.resolve(ref)) is int and self.resolve(ref) not in group_set:
                        raise QueryError(
                            f"Column '{'.'.join(ref.parts)}' in HAVING must appear in GROUP BY")
            groups = {}
            order = []
            for r in current:
                k = tuple(norm_key(r[i]) for i in group_idx)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order.append(k)
                g.append(r)
            if not group_idx:
                order = [()]
                groups = {(): current}
            else:
                order.sort(key=lambda k: tuple(sort_key(v) for v in k))
            for k in order:
                grp = groups[k]
                rep = grp[0] if grp else tuple([None] * width)
                if q.having is not None and truth(self.eval(q.having, rep, grp)) is not True:
                    continue
                bases.append((rep, grp))
        else:
            bases = [(r, None) for r in current]

        # Window functions (computed after WHERE / GROUP BY / HAVING)
        wins = []
        for it in items:
            wins.extend(windows_in(it.expr))
        for oi in q.order_by:
            wins.extend(windows_in(oi.expr))
        self.win_values = {}
        for w in wins:
            # A ROWS frame without ORDER BY has no defined row order; reuse the
            # ordering of a sibling window over the same partition, if any.
            w.phys_order = w.order
            if not w.order and w.frame is not None and w.frame[0] == "ROWS":
                pkey = [tuple(x.lower() for x in p.parts) for p in w.partition]
                for o in wins:
                    if o.order and [tuple(x.lower() for x in p.parts) for p in o.partition] == pkey:
                        w.phys_order = o.order
                        break
        for w in wins:
            if id(w) not in self.win_values:
                self.win_values[id(w)] = self.compute_window(w, bases)

        # Each result entry: (output tuple, row, group, base index)
        results = []
        for idx, (r, grp) in enumerate(bases):
            self.win_idx = idx
            out = tuple(self.eval(it.expr, r, grp) for it in items)
            results.append((out, r, grp, idx))
        self.win_idx = None

        if q.distinct:
            seen = set()
            uniq = []
            for entry in results:
                k = tuple(norm_key(v) for v in entry[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(entry)
            results = uniq

        # ORDER BY
        if q.order_by:
            keyfuncs = []
            for oi in q.order_by:
                keyfuncs.append((self.order_key_func(oi.expr, items, alias_map, grouped), oi.desc))
            for kf, desc in reversed(keyfuncs):
                results.sort(key=lambda e, kf=kf: order_sort_key(kf(e)), reverse=desc)

        start = q.offset or 0
        if q.limit is not None:
            results = results[start:start + q.limit]
        else:
            results = results[start:]
        return names, [e[0] for e in results]

    def resolve_window_refs(self, e):
        for w in windows_in(e):
            self.resolve_all(w)

    def compute_window(self, w, bases):
        """Return the window function value for every base row (same order)."""
        n = len(bases)
        part_idx = {}
        parts = []
        for i, (r, g) in enumerate(bases):
            k = tuple(norm_key(self.eval(p, r, g)) for p in w.partition)
            lst = part_idx.get(k)
            if lst is None:
                lst = part_idx[k] = []
                parts.append(lst)
            lst.append(i)
        sort_items = getattr(w, "phys_order", None) or w.order
        skeys = [[self.eval(oi.expr, r, g) for oi in sort_items] for (r, g) in bases]
        okeys = skeys if sort_items is w.order else \
            [[self.eval(oi.expr, r, g) for oi in w.order] for (r, g) in bases]
        out = [None] * n
        for members in parts:
            members = list(members)
            for j in reversed(range(len(sort_items))):
                desc = sort_items[j].desc
                members.sort(key=lambda i, j=j: sort_key(skeys[i][j]), reverse=desc)
                members.sort(key=lambda i, j=j: skeys[i][j] is None)  # NULLs last
            self._compute_partition(w, bases, members, okeys, out)
        return out

    def _compute_partition(self, w, bases, members, okeys, out):
        m = len(members)
        # peer groups: [start, end] positions of rows with equal ORDER BY keys
        peer_start = [0] * m
        peer_end = [0] * m
        if w.order:
            pk = [tuple(norm_key(v) for v in okeys[i]) for i in members]
        else:
            pk = [()] * m
        s = 0
        while s < m:
            e = s
            while e + 1 < m and pk[e + 1] == pk[s]:
                e += 1
            for p in range(s, e + 1):
                peer_start[p], peer_end[p] = s, e
            s = e + 1

        f = w.func
        if f in RANKING:
            dense = 0
            for p in range(m):
                if peer_start[p] == p:
                    dense += 1
                if f == "ROW_NUMBER":
                    v = p + 1
                elif f == "RANK":
                    v = peer_start[p] + 1
                else:
                    v = dense
                out[members[p]] = v
            return

        if w.frame is None:
            frame = ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", 0))
        else:
            frame = w.frame
        mode, start, end = frame
        if mode == "RANGE" and (start[0] in ("PRECEDING", "FOLLOWING")
                                or end[0] in ("PRECEDING", "FOLLOWING")):
            if len(w.order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with offset requires exactly one ORDER BY column")
        agg = Aggregate(f, w.arg, False, w.filter)
        rows = [bases[i][0] for i in members]

        def range_offset_bound(p, bound, is_start):
            kind, off = bound
            cur = _to_number(okeys[members[p]][0])
            if okeys[members[p]][0] is None:
                return peer_start[p] if is_start else peer_end[p]
            if cur is None:
                raise WindowError("FRAME_ERROR", "RANGE with offset requires a numeric ORDER BY column")
            desc = w.order[0].desc
            sign = -1 if kind == "PRECEDING" else 1
            if desc:
                sign = -sign
            target = cur + sign * off
            idxs = []
            for q in range(m):
                v = okeys[members[q]][0]
                if v is None:
                    continue
                nv = _to_number(v)
                if nv is None:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset requires a numeric ORDER BY column")
                if is_start:
                    ok = nv >= target if not desc else nv <= target
                else:
                    ok = nv <= target if not desc else nv >= target
                if ok:
                    idxs.append(q)
            if not idxs:
                return m if is_start else -1
            return min(idxs) if is_start else max(idxs)

        def bound_pos(p, bound, is_start):
            kind, off = bound
            if kind == "UNBOUNDED_PRECEDING":
                return 0
            if kind == "UNBOUNDED_FOLLOWING":
                return m - 1
            if mode == "ROWS":
                if kind == "CURRENT":
                    return p
                return p - off if kind == "PRECEDING" else p + off
            if kind == "CURRENT":
                return peer_start[p] if is_start else peer_end[p]
            return range_offset_bound(p, bound, is_start)

        for p in range(m):
            lo = max(0, bound_pos(p, start, True))
            hi = min(m - 1, bound_pos(p, end, False))
            frame_rows = rows[lo:hi + 1] if lo <= hi else []
            out[members[p]] = self.eval_aggregate(agg, frame_rows)

    def check_duplicate_aliases(self):
        seen = set()
        for b in self.bindings:
            key = (b.alias or b.table_name).lower()
            if key in seen:
                raise QueryError(f"Duplicate table alias: {key}")
            seen.add(key)

    def order_key_func(self, expr, items, alias_map, grouped):
        if isinstance(expr, Literal) and isinstance(expr.value, int):
            pos = expr.value
            if pos < 1 or pos > len(items):
                raise QueryError(f"ORDER BY position {pos} out of range")
            return lambda e, p=pos - 1: e[0][p]
        if isinstance(expr, ColumnRef) and expr.qualifier is None:
            idx = alias_map.get(expr.column)
            if idx is None:
                idx = alias_map.get(expr.column.lower())
            if idx is not None:
                return lambda e, p=idx: e[0][p]
        # Match select item expressions textually by column
        self.resolve_all(expr)
        if not grouped and contains_aggregate(expr):
            raise QueryError("Aggregate in ORDER BY requires grouping")

        def key(e):
            self.win_idx = e[3]
            try:
                return self.eval(expr, e[1], e[2])
            finally:
                self.win_idx = None
        return key

    def do_join(self, kind, left_rows, left_width, right_rows, right_width, on, rbinding):
        left_null = tuple([None] * left_width)
        right_null = tuple([None] * right_width)
        lo, hi = left_width, left_width + right_width

        # Try hash join on simple equality of columns from each side.
        lkey = rkey = None
        if isinstance(on, Compare) and on.op == "=" and isinstance(on.left, ColumnRef) \
                and isinstance(on.right, ColumnRef):
            a, b = on.left.resolved, on.right.resolved
            if type(a) is not int or type(b) is not int:
                pass
            elif a < lo <= b < hi:
                lkey, rkey = a, b - lo
            elif b < lo <= a < hi:
                lkey, rkey = b, a - lo

        result = []
        right_matched = [False] * len(right_rows)
        if lkey is not None:
            index = {}
            for i, r in enumerate(right_rows):
                v = r[rkey]
                if v is None:
                    continue
                index.setdefault(join_key(v), []).append(i)
            for l in left_rows:
                v = l[lkey]
                matches = index.get(join_key(v), []) if v is not None else []
                if matches:
                    for i in matches:
                        right_matched[i] = True
                        result.append(l + right_rows[i])
                elif kind in ("LEFT", "FULL"):
                    result.append(l + right_null)
        else:
            for l in left_rows:
                matched = False
                for i, r in enumerate(right_rows):
                    combined = l + r
                    if truth(self.eval(on, combined)) is True:
                        matched = True
                        right_matched[i] = True
                        result.append(combined)
                if not matched and kind in ("LEFT", "FULL"):
                    result.append(l + right_null)
        if kind in ("RIGHT", "FULL"):
            for i, r in enumerate(right_rows):
                if not right_matched[i]:
                    result.append(left_null + r)
        return result


MAX_RECURSION_DEPTH = 1000
MAX_RECURSION_ROWS = 1000000


def row_key(r):
    return tuple(norm_key(join_key(v)) for v in r)


def dedupe_rows(rows):
    seen = set()
    out = []
    for r in rows:
        k = row_key(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def arith(op, a, b):
    if a is None or b is None:
        return None
    x, y = _to_number(a), _to_number(b)
    if x is None or y is None:
        raise QueryError(f"Arithmetic '{op}' requires numeric operands")
    if op == "+":
        r = x + y
    elif op == "-":
        r = x - y
    elif op == "*":
        r = x * y
    elif op == "/":
        if y == 0:
            return None
        if isinstance(x, int) and isinstance(y, int) and x % y == 0:
            return x // y
        r = x / y
    elif op == "%":
        if y == 0:
            return None
        r = x % y
    else:
        raise QueryError(f"Unknown operator {op}")
    if isinstance(r, float):
        r = round(r, 9)
    return r


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        n = _to_number(v)
        return bool(n) if n is not None else False
    return bool(v)


def norm_key(v):
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


def join_key(v):
    if isinstance(v, str):
        n = _to_number(v)
        if n is not None:
            v = n
    return norm_key(v)


def sort_key(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (1, v)
    return (2, str(v))


def order_sort_key(v):
    """ORDER BY key: NULL sorts after every non-NULL value (last in ASC,
    first in DESC)."""
    if v is None:
        return (3, 0)
    return sort_key(v)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def md_escape(s):
    return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def to_markdown(names, rows):
    head = [md_escape(str(n)) for n in names]
    body = [[md_escape(value_to_text(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in head]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(head)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow([value_to_text(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV/TSV/Parquet/JSON files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument("--out", help="Optional output CSV path")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB (lexicographic order) into TABLE; repeatable")
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        sharded = parse_sharded(args.sharded)
        engine = Engine(args.data, sharded)
        names, rows = engine.execute(query)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.code
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    print(to_markdown(names, rows))
    if args.out:
        try:
            write_csv(args.out, names, rows)
        except OSError as e:
            print(f"Error writing output: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
