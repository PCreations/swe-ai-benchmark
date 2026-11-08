#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/JSON/JSONL/Parquet files (optionally .gz/.bz2)."""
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
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    exit_code = 1
    group = None
    etype = None

    def render(self):
        if self.group:
            return "%s: %s: %s" % (self.group, self.etype, self)
        return str(self)


class WindowError(QueryError):
    exit_code = 3
    group = "WINDOW_ERROR"

    def __init__(self, etype, msg):
        QueryError.__init__(self, msg)
        self.etype = etype


class CTEError(QueryError):
    exit_code = 4
    group = "CTE_ERROR"

    def __init__(self, etype, msg):
        QueryError.__init__(self, msg)
        self.etype = etype


class SubqueryError(QueryError):
    exit_code = 5
    group = "SUBQUERY_ERROR"

    def __init__(self, etype, msg):
        QueryError.__init__(self, msg)
        self.etype = etype


class AmbiguousError(QueryError):
    pass


def win_spec_error(msg):
    return WindowError("INVALID_WINDOW_SPEC", msg)


def frame_error(msg):
    return WindowError("FRAME_ERROR", msg)


def nested_window_error(msg="Window functions cannot be nested"):
    return WindowError("NESTED_WINDOW_ERROR", msg)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "CROSS",
    "WITH", "UNION", "INTERSECT", "EXCEPT", "ALL", "EXISTS", "IN", "CASE", "WHEN",
    "THEN", "ELSE", "END", "BETWEEN",
}


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # 'kw', 'ident', 'qident', 'str', 'num', 'op', 'eof'
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
    i, n = 0, len(sql)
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
        start = i
        if c == "'":
            buf = []
            i += 1
            while True:
                if i >= n:
                    raise QueryError("Unterminated string literal")
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        buf.append("'")
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            toks.append(Tok("str", "".join(buf), start, i))
            continue
        if c in "\"`[":
            close = {'"': '"', "`": "`", "[": "]"}[c]
            buf = []
            i += 1
            while True:
                if i >= n:
                    raise QueryError("Unterminated quoted identifier")
                if sql[i] == close:
                    if close != "]" and i + 1 < n and sql[i + 1] == close:
                        buf.append(close)
                        i += 2
                        continue
                    i += 1
                    break
                buf.append(sql[i])
                i += 1
            toks.append(Tok("qident", "".join(buf), start, i))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()
                           and not (toks and toks[-1].kind in ("ident", "qident"))):
            m = re.compile(r"\d*\.?\d+(?:[eE][+-]?\d+)?|\d+\.?").match(sql, i)
            text = m.group(0)
            i = m.end()
            toks.append(Tok("num", text, start, i))
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] in "_$"):
                j += 1
            word = sql[i:j]
            i = j
            if word.upper() in KEYWORDS:
                toks.append(Tok("kw", word.upper(), start, i))
            else:
                toks.append(Tok("ident", word, start, i))
            continue
        two = sql[i:i + 2]
        if two in ("!=", "<>", "<=", ">=", "==", "||"):
            toks.append(Tok("op", {"<>": "!=", "==": "="}.get(two, two), start, i + 2))
            i += 2
            continue
        if c in "=<>(),.*+-/;%":
            toks.append(Tok("op", c, start, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok("eof", None, n, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Node:
    text = None
    _fields = ()


class Lit(Node):
    def __init__(self, value):
        self.value = value


class Col(Node):
    def __init__(self, parts):
        self.parts = parts  # list of identifier strings
        self.ti = None  # resolved table index
        self.name = None  # resolved column name
        self.depth = 0  # 0 = local scope, k = k-th enclosing scope

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None

    @property
    def column(self):
        return self.parts[-1]


class Star(Node):
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class Agg(Node):
    _fields = ("arg", "filter")

    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # COUNT SUM MIN MAX AVG
        self.arg = arg  # None for COUNT(*)
        self.distinct = distinct
        self.filter = filter


class WinFunc(Node):
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # COUNT SUM MIN MAX AVG ROW_NUMBER RANK DENSE_RANK
        self.arg = arg  # None for COUNT(*) and ranking functions
        self.partition = partition  # list of exprs
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, start, end); bound = (kind, n)

    def children(self):
        out = []
        if self.arg is not None:
            out.append(self.arg)
        out.extend(self.partition)
        out.extend(o.expr for o in self.order)
        return out


class BinOp(Node):
    _fields = ("left", "right")

    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Not(Node):
    _fields = ("expr",)

    def __init__(self, expr):
        self.expr = expr


class Like(Node):
    _fields = ("expr", "pattern")

    def __init__(self, expr, pattern, negate):
        self.expr = expr
        self.pattern = pattern
        self.negate = negate


class IsNull(Node):
    _fields = ("expr",)

    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class Neg(Node):
    _fields = ("expr",)

    def __init__(self, expr):
        self.expr = expr


class ScalarSub(Node):
    def __init__(self, stmt):
        self.stmt = stmt


class Exists(Node):
    def __init__(self, stmt):
        self.stmt = stmt


class InSub(Node):
    _fields = ("expr",)

    def __init__(self, expr, stmt, negate):
        self.expr = expr
        self.stmt = stmt
        self.negate = negate


class Quantified(Node):
    _fields = ("expr",)

    def __init__(self, op, expr, quant, stmt):
        self.op = op
        self.expr = expr
        self.quant = quant  # ANY / ALL
        self.stmt = stmt


class InList(Node):
    _fields = ("expr", "items")

    def __init__(self, expr, items, negate):
        self.expr = expr
        self.items = items
        self.negate = negate


class Between(Node):
    _fields = ("expr", "lo", "hi")

    def __init__(self, expr, lo, hi, negate):
        self.expr = expr
        self.lo = lo
        self.hi = hi
        self.negate = negate


class Case(Node):
    _fields = ("operand", "conds", "results", "else_")

    def __init__(self, operand, conds, results, else_):
        self.operand = operand
        self.conds = conds
        self.results = results
        self.else_ = else_


class Func(Node):
    _fields = ("args",)

    def __init__(self, name, args):
        self.name = name
        self.args = args


class Cast(Node):
    _fields = ("expr",)

    def __init__(self, expr, typ):
        self.expr = expr
        self.typ = typ


SUBQUERY_NODES = (ScalarSub, Exists, InSub, Quantified)


def kids(e):
    if isinstance(e, WinFunc):
        return e.children()
    out = []
    for f in e._fields:
        v = getattr(e, f)
        if v is None:
            continue
        if isinstance(v, list):
            out.extend(v)
        else:
            out.append(v)
    return out


def map_kids(e, fn):
    import copy
    c = copy.copy(e)
    for f in e._fields:
        v = getattr(e, f)
        if v is None:
            continue
        if isinstance(v, list):
            setattr(c, f, [fn(x) for x in v])
        else:
            setattr(c, f, fn(v))
    return c


class TableRef:
    def __init__(self, name, alias, subquery=None, col_aliases=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery
        self.col_aliases = col_aliases


class Join:
    def __init__(self, kind, table, on):
        self.kind = kind
        self.table = table
        self.on = on


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr = expr
        self.alias = alias
        self.text = text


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
        self.ctes = None
        self.recursive = False


class Compound:
    def __init__(self, parts, ops):
        self.parts = parts
        self.ops = ops  # list of (op, all)
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = None
        self.recursive = False


class CteSpec:
    def __init__(self, name, cols, stmt):
        self.name = name
        self.cols = cols
        self.stmt = stmt


AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
SCALAR_FUNCS = {  # name -> (min args, max args)
    "COALESCE": (1, None), "NULLIF": (2, 2), "ABS": (1, 1), "ROUND": (1, 2),
    "UPPER": (1, 1), "LOWER": (1, 1), "LENGTH": (1, 1), "CONCAT": (1, None),
    "TRIM": (1, 1), "IFNULL": (2, 2), "GREATEST": (1, None), "LEAST": (1, None),
}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.pos = 0
        self.sub_depth = 0
        self.inner_aliases = set()

    def peek(self, k=0):
        return self.toks[min(self.pos + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.pos]
        if t.kind != "eof":
            self.pos += 1
        return t

    def is_kw(self, *words, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in words

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, *words):
        if self.is_kw(*words):
            return self.next()
        return None

    def accept_op(self, *ops):
        if self.is_op(*ops):
            return self.next()
        return None

    def expect_kw(self, word):
        t = self.next()
        if t.kind != "kw" or t.value != word:
            raise QueryError("Expected %s but found %s" % (word, self.describe(t)))
        return t

    def expect_op(self, op):
        t = self.next()
        if t.kind != "op" or t.value != op:
            raise QueryError("Expected '%s' but found %s" % (op, self.describe(t)))
        return t

    @staticmethod
    def describe(t):
        if t.kind == "eof":
            return "end of query"
        return repr(t.value)

    def ident(self):
        t = self.next()
        if t.kind in ("ident", "qident"):
            return t.value
        raise QueryError("Expected identifier but found %s" % self.describe(t))

    def parse(self):
        stmt = self.statement()
        while self.accept_op(";"):
            pass
        t = self.peek()
        if t.kind != "eof":
            raise QueryError("Unexpected token %s" % self.describe(t))
        return stmt

    def starts_select(self, k=0):
        return self.is_kw("SELECT", "WITH", k=k)

    def statement(self):
        ctes = None
        recursive = False
        if self.accept_kw("WITH"):
            recursive, ctes = self.with_clause()
            if not (self.is_kw("SELECT") or (self.is_op("(") and self.starts_select(1))):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Expected SELECT after WITH clause but found %s"
                               % self.describe(self.peek()))
        body = self.compound()
        if ctes is not None:
            if body.ctes is not None:
                body = self._wrap(body)
            body.ctes = ctes
            body.recursive = recursive
        return body

    @staticmethod
    def _wrap(stmt):
        c = Compound([stmt], [])
        return c

    def with_clause(self):
        recursive = False
        if self.is_word("RECURSIVE"):
            self.next()
            recursive = True
        ctes = []
        names = set()
        while True:
            try:
                t = self.next()
                if t.kind not in ("ident", "qident"):
                    raise QueryError("Expected CTE name but found %s" % self.describe(t))
                name = t.value
                cols = None
                if self.accept_op("("):
                    cols = [self.ident()]
                    while self.accept_op(","):
                        cols.append(self.ident())
                    self.expect_op(")")
                self.expect_kw("AS")
                if not self.is_op("("):
                    raise QueryError("Expected '(' after AS in CTE %s" % name)
                self.next()
                if not self.starts_select():
                    raise QueryError("Expected SELECT in CTE %s" % name)
                body = self.statement()
                self.expect_op(")")
            except QueryError as e:
                if type(e) is QueryError:
                    raise CTEError("INVALID_CTE_SYNTAX", str(e))
                raise
            if name.lower() in names:
                raise CTEError("INVALID_CTE_SYNTAX", "Duplicate CTE name: %s" % name)
            if cols is not None and len(set(c.lower() for c in cols)) != len(cols):
                raise CTEError("INVALID_CTE_SYNTAX", "Duplicate column name in CTE %s" % name)
            names.add(name.lower())
            ctes.append(CteSpec(name, cols, body))
            if not self.accept_op(","):
                break
        return recursive, ctes

    def compound(self):
        parts = [self.core()]
        ops = []
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.next().value
            all_ = bool(self.accept_kw("ALL"))
            if not all_:
                self.accept_kw("DISTINCT")
            ops.append((op, all_))
            parts.append(self.core())
        target = parts[0] if not ops else Compound(parts, ops)
        if self.is_kw("ORDER", "LIMIT", "OFFSET") and (target.order_by or target.limit is not None
                                                       or target.offset is not None):
            target = self._wrap(target)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            target.order_by.append(self.order_item())
            while self.accept_op(","):
                target.order_by.append(self.order_item())
        for _ in range(2):
            if target.limit is None and self.accept_kw("LIMIT"):
                target.limit = self.nonneg_int("LIMIT")
            elif target.offset is None and self.accept_kw("OFFSET"):
                target.offset = self.nonneg_int("OFFSET")
        return target

    def core(self):
        if self.is_op("(") and self.starts_select(1):
            self.next()
            s = self.statement()
            self.expect_op(")")
            return s
        return self.select_core()

    def subquery(self):
        """Parse '(' statement ')' for an expression subquery."""
        self.expect_op("(")
        self.sub_depth += 1
        s = self.statement()
        self.sub_depth -= 1
        self.expect_op(")")
        return s

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.items.append(self.select_item())
        while self.accept_op(","):
            q.items.append(self.select_item())
        if not self.accept_kw("FROM"):
            if self.is_kw("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "GROUP", "HAVING"):
                raise QueryError("Expected FROM but found %s" % self.describe(self.peek()))
            if self.is_kw("WHERE"):
                self.next()
                q.where = self.expr()
            return q
        q.table = self.table_ref()
        while True:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
            elif self.is_kw("INNER") and self.is_kw("JOIN", k=1):
                self.next()
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
            elif self.is_kw("CROSS"):
                self.next()
                kind = "CROSS"
            elif self.accept_op(","):
                q.joins.append(Join("CROSS", self.table_ref(), None))
                continue
            if kind is None:
                break
            self.expect_kw("JOIN")
            table = self.table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.expr()
            q.joins.append(Join(kind, table, on))
        if self.accept_kw("WHERE"):
            q.where = self.expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
        if self.accept_kw("HAVING"):
            q.having = self.expr()
        return q

    def nonneg_int(self, what):
        t = self.next()
        if t.kind != "num" or not t.value.isdigit():
            raise QueryError("%s expects a non-negative integer" % what)
        return int(t.value)

    def table_ref(self):
        if self.is_op("("):
            if not self.starts_select(1):
                raise QueryError("Expected subquery after '(' in FROM clause")
            self.next()
            self.sub_depth += 1
            sub = self.statement()
            self.sub_depth -= 1
            self.expect_op(")")
            alias = self.opt_alias()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table (subquery in FROM) must have an alias")
            cols = None
            if self.accept_op("("):
                cols = [self.ident()]
                while self.accept_op(","):
                    cols.append(self.ident())
                self.expect_op(")")
            if self.sub_depth:
                self.inner_aliases.add(alias.lower())
            return TableRef(alias, alias, sub, cols)
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        name = ".".join(parts)
        alias = self.opt_alias()
        if self.sub_depth:
            self.inner_aliases.add((alias or name).lower())
        return TableRef(name, alias)

    def opt_alias(self):
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind in ("ident", "qident", "str"):
                return t.value
            raise QueryError("Expected alias after AS")
        if self.peek().kind in ("ident", "qident"):
            return self.next().value
        return None

    def select_item(self):
        start_tok = self.peek()
        if self.is_op("*"):
            self.next()
            return SelectItem(Star(), None, "*")
        if (self.peek().kind in ("ident", "qident")):
            # qualified star: a.b.*
            k = 0
            parts = []
            while self.peek(k).kind in ("ident", "qident") and self.is_op(".", k=k + 1):
                parts.append(self.peek(k).value)
                k += 2
                if self.is_op("*", k=k):
                    for _ in range(k + 1):
                        self.next()
                    return SelectItem(Star(".".join(parts)), None, ".".join(parts) + ".*")
        expr = self.expr()
        end_tok = self.toks[self.pos - 1]
        text = self.sql[start_tok.start:end_tok.end]
        alias = self.opt_alias()
        return SelectItem(expr, alias, text)

    def order_item(self):
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(e, desc)

    # expressions -----------------------------------------------------------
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
        t = self.peek()
        if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.next()
            if (self.is_word("ANY", "SOME") or self.is_kw("ALL")) and self.is_op("(", k=1) \
                    and self.starts_select(2):
                quant = self.next().value.upper()
                quant = "ANY" if quant == "SOME" else quant
                return Quantified(t.value, left, quant, self.subquery())
            return BinOp(t.value, left, self.additive())
        negate = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
            self.next()
            negate = True
        if self.accept_kw("LIKE"):
            return Like(left, self.additive(), negate)
        if self.accept_kw("IN"):
            if self.is_op("(") and self.starts_select(1):
                return InSub(left, self.subquery(), negate)
            self.expect_op("(")
            items = [self.expr()]
            while self.accept_op(","):
                items.append(self.expr())
            self.expect_op(")")
            return InList(left, items, negate)
        if self.accept_kw("BETWEEN"):
            lo = self.additive()
            self.expect_kw("AND")
            hi = self.additive()
            return Between(left, lo, hi, negate)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-", "||"):
            op = self.next().value
            left = BinOp(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        if self.accept_op("-"):
            e = self.unary()
            if isinstance(e, Lit) and isinstance(e.value, (int, Decimal)):
                return Lit(-e.value)
            return Neg(e)
        if self.accept_op("+"):
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.peek()
        if t.kind == "op" and t.value == "(":
            if self.starts_select(1):
                return ScalarSub(self.subquery())
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "kw" and t.value == "EXISTS":
            self.next()
            if not (self.is_op("(") and self.starts_select(1)):
                raise QueryError("Expected subquery after EXISTS")
            return Exists(self.subquery())
        if t.kind == "kw" and t.value == "CASE":
            self.next()
            return self.case_expr()
        if t.kind == "str":
            self.next()
            return Lit(t.value)
        if t.kind == "num":
            self.next()
            return Lit(parse_number_literal(t.value))
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "ident" and t.value.upper() in ("TRUE", "FALSE") and not self.is_op("(", k=1) \
                and not self.is_op(".", k=1):
            self.next()
            return Lit(t.value.upper() == "TRUE")
        if t.kind in ("ident", "qident"):
            if t.kind == "ident" and self.is_op("(", k=1):
                fname = t.value.upper()
                if fname == "CAST":
                    self.next()
                    self.next()
                    e = self.expr()
                    self.expect_kw("AS")
                    typ = self.ident().upper()
                    while self.peek().kind == "ident":
                        self.next()
                    if self.accept_op("("):
                        while not self.is_op(")") and self.peek().kind != "eof":
                            self.next()
                        self.expect_op(")")
                    self.expect_op(")")
                    return Cast(e, typ)
                if fname in SCALAR_FUNCS:
                    self.next()
                    self.next()
                    args = []
                    if not self.is_op(")"):
                        args.append(self.expr())
                        while self.accept_op(","):
                            args.append(self.expr())
                    self.expect_op(")")
                    lo, hi = SCALAR_FUNCS[fname]
                    if len(args) < lo or (hi is not None and len(args) > hi):
                        raise QueryError("Wrong number of arguments for %s" % fname)
                    return Func(fname, args)
                if fname not in AGG_FUNCS and fname not in RANK_FUNCS:
                    raise QueryError("Unsupported function %s" % t.value)
                self.next()
                self.next()
                if fname in RANK_FUNCS:
                    if not self.is_op(")"):
                        raise win_spec_error("%s() does not take arguments" % fname)
                    self.next()
                    if not self.is_word("OVER"):
                        raise win_spec_error("%s() requires an OVER clause" % fname)
                    self.next()
                    return self.window_spec(fname, None)
                if fname == "COUNT" and self.is_op("*"):
                    self.next()
                    self.expect_op(")")
                    flt = self.agg_filter()
                    if self.is_word("OVER"):
                        self.next()
                        if flt is not None:
                            raise win_spec_error("FILTER is not supported in window functions")
                        return self.window_spec("COUNT", None)
                    return Agg("COUNT", None, False, flt)
                distinct = bool(self.accept_kw("DISTINCT"))
                arg = self.expr()
                self.expect_op(")")
                flt = self.agg_filter()
                if self.is_word("OVER"):
                    self.next()
                    if distinct:
                        raise win_spec_error("DISTINCT is not supported in window functions")
                    if flt is not None:
                        raise win_spec_error("FILTER is not supported in window functions")
                    if contains_window(arg):
                        raise nested_window_error()
                    return self.window_spec(fname, arg)
                if contains_window(arg):
                    raise nested_window_error(
                        "Window functions are not allowed inside aggregate functions")
                return Agg(fname, arg, distinct, flt)
            parts = [self.next().value]
            while self.is_op(".") and self.peek(1).kind in ("ident", "qident"):
                self.next()
                parts.append(self.next().value)
            return Col(parts)
        raise QueryError("Unexpected %s in expression" % self.describe(t))

    def agg_filter(self):
        if not (self.is_word("FILTER") and self.is_op("(", k=1)):
            return None
        self.next()
        self.next()
        self.expect_kw("WHERE")
        cond = self.expr()
        self.expect_op(")")
        if contains_agg(cond):
            raise QueryError("Aggregate functions are not allowed in FILTER")
        if contains_window(cond):
            raise win_spec_error("Window functions are not allowed in FILTER")
        return cond

    def case_expr(self):
        operand = None
        if not self.is_kw("WHEN"):
            operand = self.expr()
        conds, results = [], []
        while self.accept_kw("WHEN"):
            conds.append(self.expr())
            self.expect_kw("THEN")
            results.append(self.expr())
        if not conds:
            raise QueryError("CASE requires at least one WHEN clause")
        else_ = None
        if self.accept_kw("ELSE"):
            else_ = self.expr()
        self.expect_kw("END")
        return Case(operand, conds, results, else_)

    # window functions -------------------------------------------------------
    def is_word(self, *words, k=0):
        t = self.peek(k)
        return t.kind == "ident" and t.value.upper() in words

    def window_spec(self, fname, arg):
        if not self.is_op("("):
            raise win_spec_error("Expected '(' after OVER (named windows are not supported)")
        self.next()
        partition, order, frame = [], [], None
        try:
            if self.is_word("PARTITION"):
                self.next()
                self.expect_kw("BY")
                partition.append(self.expr())
                while self.accept_op(","):
                    partition.append(self.expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise win_spec_error("Invalid window specification: %s" % e)
        for e in partition + [o.expr for o in order]:
            if contains_window(e):
                raise nested_window_error()
        if self.is_word("ROWS", "RANGE", "GROUPS"):
            frame = self.frame_clause()
        if not self.is_op(")"):
            t = self.peek()
            if t.kind == "ident" and t.value.upper() in ("EXCLUDE",):
                raise frame_error("Frame exclusion is not supported")
            raise win_spec_error("Invalid window specification near %s" % self.describe(t))
        self.next()
        return WinFunc(fname, arg, partition, order, frame)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.next()
            if self.is_word("PRECEDING"):
                self.next()
                return ("UP", None)
            if self.is_word("FOLLOWING"):
                self.next()
                return ("UF", None)
            raise frame_error("Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.next()
            if not self.is_word("ROW"):
                raise frame_error("Expected ROW after CURRENT")
            self.next()
            return ("C", None)
        t = self.peek()
        if t.kind == "num":
            self.next()
            n = parse_number_literal(t.value)
            if self.is_word("PRECEDING"):
                self.next()
                return ("P", n)
            if self.is_word("FOLLOWING"):
                self.next()
                return ("F", n)
            raise frame_error("Expected PRECEDING or FOLLOWING after frame offset")
        if t.kind == "op" and t.value == "-":
            raise frame_error("Frame offset must be a non-negative number")
        raise frame_error("Invalid frame bound near %s" % self.describe(t))

    def frame_clause(self):
        mode = self.next().value.upper()
        if mode == "GROUPS":
            raise frame_error("GROUPS frames are not supported")
        if self.is_word("BETWEEN") or self.is_kw("BETWEEN"):
            self.next()
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise frame_error("Expected AND in frame clause")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("C", None)
            if start[0] in ("F", "UF"):
                raise frame_error("Frame start cannot be FOLLOWING without BETWEEN")
        rank = {"UP": 0, "P": 1, "C": 2, "F": 3, "UF": 4}
        if start[0] == "UF":
            raise frame_error("Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise frame_error("Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise frame_error("Frame start cannot be after frame end")
        for b in (start, end):
            if b[1] is not None:
                if b[1] < 0:
                    raise frame_error("Frame offset must be non-negative")
                if mode == "ROWS" and not isinstance(b[1], int):
                    raise frame_error("ROWS frame offset must be an integer")
        return (mode, start, end)


def parse_number_literal(text):
    if re.fullmatch(r"\d+", text):
        return int(text)
    return Decimal(text)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


FORMATS = (".parquet", ".csv", ".tsv", ".jsonl", ".json")
COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fname):
    """Return (stem, format, compression) or None if unsupported."""
    low = fname.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[:-len(c)]
            fname = fname[:-len(c)]
            break
    for f in FORMATS:
        if low.endswith(f) and len(low) > len(f):
            return fname[:-len(f)], f, comp
    return None


def discover_tables(data_dir):
    tables = {}
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            full = os.path.join(root, f)
            rel = os.path.relpath(full, data_dir)
            parts = rel.split(os.sep)
            parts[-1] = info[0]
            name = ".".join(p.replace(".", "_") for p in parts)
            tables.setdefault(name, []).append((full, info[1], info[2]))
    return tables


def _open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_bytes(path, comp):
    try:
        with _open_binary(path, comp) as fh:
            return fh.read()
    except (OSError, EOFError, ValueError) as e:
        raise QueryError("Cannot read file %s: %s" % (path, e))


def _decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _to_raw(v):
    """Normalize a native value to string-or-None for type inference."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return None
        return repr(v)
    if isinstance(v, (int, str)):
        return str(v)
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, bytes):
        return _decode(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str, ensure_ascii=False)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def _read_delimited(path, comp, delim, name):
    text = _decode(_read_bytes(path, comp))
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    if not rows or not any(h.strip() for h in rows[0]):
        raise QueryError("Invalid file for table %s: missing header" % name)
    header = [h.strip() for h in rows[0]]
    ncol = len(header)
    raw = []
    for r in rows[1:]:
        if not r or (len(r) == 1 and r[0].strip() == "" and ncol > 1):
            continue
        r = list(r[:ncol]) + [""] * (ncol - len(r))
        raw.append([None if v.strip() == "" else v for v in r])
    return header, raw


def _records_to_raw(records, name):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON data for table %s" % name)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[_to_raw(rec.get(h)) for h in header] for rec in records]
    return header, raw


def _columns_to_raw(cols, name):
    header = list(cols.keys())
    lists = []
    for h in header:
        v = cols[h]
        if isinstance(v, dict):
            lists.append(list(v.values()))
        elif isinstance(v, list):
            lists.append(v)
        else:
            lists.append([v])
    n = max((len(l) for l in lists), default=0)
    raw = []
    for i in range(n):
        raw.append([_to_raw(l[i]) if i < len(l) else None for l in lists])
    return header, raw


def _read_json(path, comp, name):
    text = _decode(_read_bytes(path, comp))
    try:
        obj = json.loads(text)
    except ValueError:
        # maybe JSON lines
        return _read_jsonl_text(text, name)
    if isinstance(obj, list):
        return _records_to_raw(obj, name)
    if isinstance(obj, dict):
        if isinstance(obj.get("columns"), list) and isinstance(obj.get("data"), list):
            header = [str(c) for c in obj["columns"]]
            raw = []
            for r in obj["data"]:
                if not isinstance(r, list):
                    raise QueryError("Invalid JSON data for table %s" % name)
                r = list(r[:len(header)]) + [None] * (len(header) - len(r))
                raw.append([_to_raw(v) for v in r])
            return header, raw
        if obj and all(isinstance(v, (list, dict)) for v in obj.values()):
            return _columns_to_raw(obj, name)
        return _records_to_raw([obj], name)
    raise QueryError("Invalid JSON data for table %s" % name)


def _read_jsonl_text(text, name):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError("Invalid JSON in table %s (line %d): %s" % (name, ln, e))
    return _records_to_raw(records, name)


def _read_parquet(path, comp, name):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("pyarrow is required to read Parquet files")
    data = _read_bytes(path, comp)
    try:
        tbl = pq.read_table(io.BytesIO(data))
    except Exception as e:
        raise QueryError("Invalid Parquet file for table %s: %s" % (name, e))
    header = list(tbl.column_names)
    cols = [tbl.column(i).to_pylist() for i in range(len(header))]
    raw = [[_to_raw(c[i]) for c in cols] for i in range(tbl.num_rows)]
    return header, raw


def _read_file(path, fmt_, comp, name):
    if fmt_ == ".csv":
        return _read_delimited(path, comp, ",", name)
    if fmt_ == ".tsv":
        return _read_delimited(path, comp, "\t", name)
    if fmt_ == ".json":
        return _read_json(path, comp, name)
    if fmt_ == ".jsonl":
        return _read_jsonl_text(_decode(_read_bytes(path, comp)), name)
    if fmt_ == ".parquet":
        return _read_parquet(path, comp, name)
    raise QueryError("Unsupported file format: %s" % path)


class ShardSources(list):
    """Marker list for tables defined via --sharded."""
    sharded = True


def _is_blank_file(path, comp):
    return not _read_bytes(path, comp).strip()


def parse_sharded(specs):
    tables = {}
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        srcs = tables.setdefault(name, ShardSources())
        for p in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(p):
                continue
            info = split_data_name(os.path.basename(p))
            if info is None:
                continue
            srcs.append((p, info[1], info[2]))
    return tables


def load_table(sources, name):
    sharded = getattr(sources, "sharded", False)
    header = None
    raw = []
    first_path = None
    for path, fmt_, comp in sources:
        if sharded and _is_blank_file(path, comp):
            continue
        h, r = _read_file(path, fmt_, comp, name)
        if sharded and not h:
            continue
        if header is None:
            header, first_path = h, path
        elif sharded and list(h) != list(header) and len(h) == len(header) \
                and set(h) == set(header):
            idx = [h.index(c) for c in header]
            r = [[row[i] for i in idx] for row in r]
        elif list(h) != list(header):
            raise QueryError(
                "Column mismatch for table %s: %s has columns [%s] but %s has columns [%s]"
                % (name, first_path, ", ".join(header), path, ", ".join(h)))
        raw.extend(r)
    if not header:
        if sharded:
            return [], []
        raise QueryError("Invalid file for table %s: missing header" % name)
    ncol = len(header)
    # infer column types
    conv = []
    for ci in range(ncol):
        vals = [r[ci] for r in raw if r[ci] is not None and r[ci].strip() != ""]
        if vals and all(INT_RE.match(v.strip()) for v in vals):
            conv.append("int")
        elif vals and all(NUM_RE.match(v.strip()) for v in vals):
            conv.append("dec")
        else:
            conv.append("str")
    data = []
    for r in raw:
        d = {}
        for ci, col in enumerate(header):
            v = r[ci]
            if v is None or (conv[ci] != "str" and v.strip() == ""):
                d[col] = None
            elif conv[ci] == "int":
                d[col] = int(v.strip())
            elif conv[ci] == "dec":
                d[col] = Decimal(v.strip())
            else:
                d[col] = v
        data.append(d)
    return header, data


# ---------------------------------------------------------------------------
# Evaluation helpers
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str) and NUM_RE.match(v.strip()):
        s = v.strip()
        return int(s) if INT_RE.match(s) else Decimal(s)
    return None


def compare(a, b):
    """Return -1/0/1, or None if either is NULL."""
    if a is None or b is None:
        return None
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
        sa, sb = fmt(a), fmt(b)
        return (sa > sb) - (sa < sb)
    sa, sb = fmt(a), fmt(b)
    return (sa > sb) - (sa < sb)


def fmt(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


_like_cache = {}


def like_match(value, pattern):
    rx = _like_cache.get(pattern)
    if rx is None:
        out = []
        i = 0
        while i < len(pattern):
            c = pattern[i]
            if c == "\\" and i + 1 < len(pattern):
                out.append(re.escape(pattern[i + 1]))
                i += 2
                continue
            if c == "%":
                out.append(".*")
            elif c == "_":
                out.append(".")
            else:
                out.append(re.escape(c))
            i += 1
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(value) is not None


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt(a) + fmt(b)
    na, nb = to_num(a), to_num(b)
    if na is None or nb is None:
        raise QueryError("Arithmetic on non-numeric value")
    if op == "+":
        return na + nb
    if op == "-":
        return na - nb
    if op == "*":
        return na * nb
    if op == "/":
        if nb == 0:
            return None
        if isinstance(na, int) and isinstance(nb, int):
            return na // nb if (na % nb == 0) else Decimal(na) / Decimal(nb)
        return Decimal(na) / Decimal(nb)
    if op == "%":
        if nb == 0:
            return None
        return na % nb
    raise QueryError("Unknown operator %s" % op)


def contains_window(e):
    if isinstance(e, WinFunc):
        return True
    if isinstance(e, (ScalarSub, Exists)):
        return False
    return any(contains_window(k) for k in kids(e))


def collect_windows(e, out):
    if isinstance(e, WinFunc):
        if id(e) not in {id(w) for w in out}:
            out.append(e)
    elif isinstance(e, Agg):
        return
    else:
        for k in kids(e):
            collect_windows(k, out)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    return any(contains_agg(k) for k in kids(e))


def iter_cols(e):
    if isinstance(e, Col):
        yield e
        return
    for k in kids(e):
        yield from iter_cols(k)


def iter_subqueries(e):
    """Yield statements of subqueries contained in an expression (not nested ones)."""
    if isinstance(e, SUBQUERY_NODES):
        yield e.stmt
    for k in kids(e):
        yield from iter_subqueries(k)


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    if isinstance(v, str):
        return v != ""
    return bool(v)


class Scope:
    def __init__(self, bindings, parent=None):
        self.bindings = bindings
        self.parent = parent
        self.row = None
        self.correlated = False


def _cmp_op(op, c):
    return {"=": c == 0, "!=": c != 0, "<": c < 0,
            "<=": c <= 0, ">": c > 0, ">=": c >= 0}[op]


def _cast(v, typ):
    if v is None:
        return None
    if typ in ("INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "LONG"):
        n = to_num(v)
        if n is None:
            raise QueryError("Cannot cast %r to %s" % (fmt(v), typ))
        return int(n)
    if typ in ("DECIMAL", "NUMERIC", "FLOAT", "REAL", "DOUBLE"):
        n = to_num(v)
        if n is None:
            raise QueryError("Cannot cast %r to %s" % (fmt(v), typ))
        return Decimal(n)
    if typ in ("VARCHAR", "TEXT", "CHAR", "STRING", "NVARCHAR"):
        return fmt(v)
    if typ in ("BOOLEAN", "BOOL"):
        return truth(v)
    raise QueryError("Unsupported CAST type %s" % typ)


class Evaluator:
    """Evaluates expressions either on a single row or on a group of rows."""

    def __init__(self, env=None, scope=None):
        self.env = env
        self.scope = scope
        self.win = None  # id(WinFunc) -> value for the current output row

    def eval_ctx(self, e, ctx):
        if ctx[0] == "g":
            return self.eval_group(e, ctx[1], None)
        return self.eval_row(e, ctx[1])

    def eval_row(self, e, row):
        return self._eval(e, row, None)

    def eval_group(self, e, rows, keymap):
        rep = rows[0] if rows else None
        return self._eval(e, rep, (rows, keymap))

    def _subquery(self, node, row):
        cache = self.env.sub_cache
        key = id(node)
        if key in cache:
            return cache[key]
        self.scope.row = row
        sub = Scope([], self.scope)
        res = run_statement(node.stmt, self.env, sub)
        if not sub.correlated:
            cache[key] = res
        return res

    def _single_col(self, node, row, what):
        names, rows = self._subquery(node, row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "%s must return exactly one column (got %d)" % (what, len(names)))
        return [r[0] for r in rows]

    def _eval(self, e, row, group):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            if e.ti is None:
                raise QueryError("Unknown column %s" % ".".join(e.parts))
            if e.depth:
                s = self.scope
                for _ in range(e.depth):
                    s = s.parent
                orow = s.row
                if orow is None:
                    return None
                r = orow[e.ti]
                return None if r is None else r.get(e.name)
            if row is None:
                return None
            r = row[e.ti]
            return None if r is None else r.get(e.name)
        if isinstance(e, Agg):
            if group is None:
                raise QueryError("Aggregate functions are not allowed here")
            return self._agg(e, group[0])
        if isinstance(e, WinFunc):
            if self.win is None or id(e) not in self.win:
                raise win_spec_error("Window functions are not allowed here")
            return self.win[id(e)]
        if isinstance(e, BinOp):
            if e.op == "AND":
                a = truth(self._eval(e.left, row, group))
                if a is False:
                    return False
                b = truth(self._eval(e.right, row, group))
                if b is False:
                    return False
                if a is None or b is None:
                    return None
                return True
            if e.op == "OR":
                a = truth(self._eval(e.left, row, group))
                if a is True:
                    return True
                b = truth(self._eval(e.right, row, group))
                if b is True:
                    return True
                if a is None or b is None:
                    return None
                return False
            a = self._eval(e.left, row, group)
            b = self._eval(e.right, row, group)
            if e.op in ("+", "-", "*", "/", "%", "||"):
                return arith(e.op, a, b)
            c = compare(a, b)
            if c is None:
                return None
            return _cmp_op(e.op, c)
        if isinstance(e, Not):
            v = truth(self._eval(e.expr, row, group))
            return None if v is None else not v
        if isinstance(e, Neg):
            v = self._eval(e.expr, row, group)
            if v is None:
                return None
            n = to_num(v)
            if n is None:
                raise QueryError("Cannot negate non-numeric value")
            return -n
        if isinstance(e, Like):
            v = self._eval(e.expr, row, group)
            p = self._eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            r = like_match(fmt(v), fmt(p))
            return (not r) if e.negate else r
        if isinstance(e, IsNull):
            v = self._eval(e.expr, row, group)
            return (v is not None) if e.negate else (v is None)
        if isinstance(e, ScalarSub):
            names, rows = self._subquery(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Scalar subquery must return exactly one column (got %d)"
                                    % len(names))
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(rows))
            return rows[0][0] if rows else None
        if isinstance(e, Exists):
            names, rows = self._subquery(e, row)
            return bool(rows)
        if isinstance(e, (InSub, InList)):
            v = self._eval(e.expr, row, group)
            if isinstance(e, InSub):
                cands = self._single_col(e, row, "IN subquery")
            else:
                cands = [self._eval(x, row, group) for x in e.items]
            if v is None:
                return None if cands else e.negate
            found, saw_null = False, False
            for x in cands:
                c = compare(v, x)
                if c is None:
                    saw_null = True
                elif c == 0:
                    found = True
                    break
            res = True if found else (None if saw_null else False)
            if e.negate:
                return None if res is None else not res
            return res
        if isinstance(e, Quantified):
            v = self._eval(e.expr, row, group)
            cands = self._single_col(e, row, "Quantified subquery")
            if not cands:
                return e.quant == "ALL"
            if v is None:
                return None
            saw_null = False
            for x in cands:
                c = compare(v, x)
                if c is None:
                    saw_null = True
                    continue
                r = _cmp_op(e.op, c)
                if e.quant == "ANY" and r:
                    return True
                if e.quant == "ALL" and not r:
                    return False
            if saw_null:
                return None
            return e.quant == "ALL"
        if isinstance(e, Between):
            v = self._eval(e.expr, row, group)
            lo = self._eval(e.lo, row, group)
            hi = self._eval(e.hi, row, group)
            a, b = compare(v, lo), compare(v, hi)
            r1 = None if a is None else a >= 0
            r2 = None if b is None else b <= 0
            if r1 is False or r2 is False:
                res = False
            elif r1 is None or r2 is None:
                res = None
            else:
                res = True
            if e.negate:
                return None if res is None else not res
            return res
        if isinstance(e, Case):
            if e.operand is not None:
                ov = self._eval(e.operand, row, group)
                for c, r in zip(e.conds, e.results):
                    if compare(ov, self._eval(c, row, group)) == 0:
                        return self._eval(r, row, group)
            else:
                for c, r in zip(e.conds, e.results):
                    if truth(self._eval(c, row, group)) is True:
                        return self._eval(r, row, group)
            return None if e.else_ is None else self._eval(e.else_, row, group)
        if isinstance(e, Cast):
            return _cast(self._eval(e.expr, row, group), e.typ)
        if isinstance(e, Func):
            return self._func(e, row, group)
        raise QueryError("Unsupported expression")

    def _func(self, e, row, group):
        f = e.name
        if f in ("COALESCE", "IFNULL"):
            for a in e.args:
                v = self._eval(a, row, group)
                if v is not None:
                    return v
            return None
        args = [self._eval(a, row, group) for a in e.args]
        if f == "CONCAT":
            return "".join(fmt(a) for a in args if a is not None)
        if f in ("GREATEST", "LEAST"):
            vals = [a for a in args if a is not None]
            if not vals:
                return None
            best = vals[0]
            for v in vals[1:]:
                c = compare(v, best)
                if (f == "GREATEST" and c > 0) or (f == "LEAST" and c < 0):
                    best = v
            return best
        if f == "NULLIF":
            return None if compare(args[0], args[1]) == 0 else args[0]
        v = args[0]
        if v is None:
            return None
        if f == "ABS":
            return abs(_to_numeric(v, f))
        if f == "ROUND":
            n = _to_numeric(v, f)
            d = 0 if len(args) < 2 or args[1] is None else int(_to_numeric(args[1], f))
            r = Decimal(n).quantize(Decimal(1).scaleb(-d), rounding="ROUND_HALF_UP") \
                if d >= 0 else Decimal(n).scaleb(d).quantize(Decimal(1),
                                                              rounding="ROUND_HALF_UP").scaleb(-d)
            if isinstance(n, int) or d <= 0:
                return int(r)
            return r
        if f == "UPPER":
            return fmt(v).upper()
        if f == "LOWER":
            return fmt(v).lower()
        if f == "LENGTH":
            return len(fmt(v))
        if f == "TRIM":
            return fmt(v).strip()
        raise QueryError("Unsupported function %s" % f)

    def _agg(self, e, rows):
        if e.filter is not None:
            rows = [r for r in rows if truth(self._eval(e.filter, r, None)) is True]
        if e.func == "COUNT" and e.arg is None:
            return len(rows)
        vals = []
        for r in rows:
            v = self._eval(e.arg, r, None)
            if v is not None:
                vals.append(v)
        if e.distinct:
            seen = set()
            uniq = []
            for v in vals:
                k = (0, v) if is_num(v) else (1, v)
                if k not in seen:
                    seen.add(k)
                    uniq.append(v)
            vals = uniq
        if e.func == "COUNT":
            return len(vals)
        if not vals:
            return None
        if e.func in ("SUM", "AVG"):
            nums = []
            for v in vals:
                n = to_num(v)
                if n is None:
                    raise QueryError("%s requires numeric values" % e.func)
                nums.append(n)
            total = sum(nums) if any(isinstance(n, Decimal) for n in nums) else sum(nums)
            if e.func == "SUM":
                return total
            return Decimal(total) / Decimal(len(nums))
        best = vals[0]
        for v in vals[1:]:
            c = compare(v, best)
            if (e.func == "MIN" and c < 0) or (e.func == "MAX" and c > 0):
                best = v
        return best


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Binding:
    def __init__(self, ref, header, kind="table"):
        self.ref = ref
        self.header = header
        self.kind = kind  # table / cte / derived
        names = set()
        if ref.alias:
            names.add(ref.alias)
        else:
            names.add(ref.name)
            names.add(ref.name.split(".")[-1])
            names.add(ref.name.replace(".", "_"))
        self.names = names

    def matches(self, qualifier, ci=False):
        if ci:
            return qualifier.lower() in {n.lower() for n in self.names}
        return qualifier in self.names

    def find_col(self, col):
        if col in self.header:
            return col
        low = [h for h in self.header if h.lower() == col.lower()]
        if len(low) == 1:
            return low[0]
        return None


def resolve_table_name(name, tables, quiet=False):
    if name in tables:
        return name
    alt = name.replace("/", ".")
    if alt in tables:
        return alt
    low = [t for t in tables if t.lower() == name.lower()]
    if len(low) == 1:
        return low[0]
    # allow underscore form of a nested name
    us = [t for t in tables if t.replace(".", "_").lower() == name.replace(".", "_").lower()]
    if len(us) == 1:
        return us[0]
    if quiet:
        return None
    raise QueryError("Unknown table: %s" % name)


def resolve_in(bindings, col, allowed=None):
    allowed = range(len(bindings)) if allowed is None else allowed
    q = col.qualifier
    name = col.column
    if q is not None:
        cands = [i for i in allowed if bindings[i].matches(q)]
        if not cands:
            cands = [i for i in allowed if bindings[i].matches(q, ci=True)]
        if not cands:
            raise QueryError("Unknown table or alias: %s" % q)
        if len(cands) > 1:
            raise AmbiguousError("Ambiguous table reference: %s" % q)
        ti = cands[0]
        cn = bindings[ti].find_col(name)
        if cn is None:
            raise QueryError("Unknown column: %s" % ".".join(col.parts))
        return ti, cn
    hits = []
    for i in allowed:
        cn = bindings[i].find_col(name)
        if cn is not None:
            hits.append((i, cn))
    exact = [h for h in hits if h[1] == name]
    if len(exact) == 1:
        hits = exact
    if not hits:
        raise QueryError("Unknown column: %s" % name)
    if len(hits) > 1:
        raise AmbiguousError("Ambiguous column: %s" % name)
    return hits[0]


class Resolver:
    def __init__(self, bindings, scope=None, env=None):
        self.bindings = bindings
        self.scope = scope
        self.env = env

    def resolve(self, col, allowed=None, outer=True):
        try:
            col.ti, col.name = resolve_in(self.bindings, col, allowed)
            col.depth = 0
            return
        except AmbiguousError:
            raise
        except QueryError as err:
            if not outer:
                raise
            first_err = err
        s = self.scope.parent if self.scope is not None else None
        d = 1
        while s is not None:
            try:
                ti, cn = resolve_in(s.bindings, col)
            except AmbiguousError:
                raise
            except QueryError:
                s = s.parent
                d += 1
                continue
            col.ti, col.name, col.depth = ti, cn, d
            m = self.scope
            for _ in range(d):
                m.correlated = True
                m = m.parent
            return
        raise self.classify(col, first_err)

    def classify(self, col, err):
        q = col.qualifier
        in_sub = self.scope is not None and self.scope.parent is not None
        if in_sub:
            return SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                 "Cannot resolve column reference %s in subquery: %s"
                                 % (".".join(col.parts), err))
        inner = self.env.root().inner_aliases if self.env is not None else set()
        if q is not None and q.lower() in inner and \
                not any(b.matches(q, ci=True) for b in self.bindings):
            return SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                 "Table alias %s is only visible inside its subquery" % q)
        derived = [b for b in self.bindings if b.kind == "derived"]
        if derived:
            if q is None or any(b.matches(q, ci=True) for b in derived):
                return SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                     "Column %s is not provided by the derived table: %s"
                                     % (".".join(col.parts), err))
        return err

    def resolve_expr(self, e, allowed=None):
        for c in iter_cols(e):
            self.resolve(c, allowed)

def hash_key(v):
    if v is None:
        return None
    if is_num(v):
        return ("n", v)
    return ("s", v)


def do_join(left_rows, nleft, right_rows, join, evaluator):
    kind = join.kind
    on = join.on
    rt = nleft  # index of right table in the combined tuple
    # detect simple equi-join for hashing
    lcol = rcol = None
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) \
            and isinstance(on.right, Col) and not on.left.depth and not on.right.depth:
        a, b = on.left, on.right
        if a.ti < rt and b.ti == rt:
            lcol, rcol = a, b
        elif b.ti < rt and a.ti == rt:
            lcol, rcol = b, a
    null_left = tuple([None] * nleft)
    out = []
    if kind == "CROSS":
        for l in left_rows:
            for r in right_rows:
                out.append(l + (r,))
        return out

    def matches_for(l):
        if lcol is not None:
            lv = l[lcol.ti]
            lv = None if lv is None else lv.get(lcol.name)
            k = hash_key(lv)
            if k is None:
                return []
            idx = index.get(k)
            if idx is None and isinstance(lv, str):
                n = to_num(lv)
                if n is not None:
                    idx = index.get(("n", n))
            return idx or []
        res = []
        for ri, r in enumerate(right_rows):
            if truth(evaluator.eval_row(on, l + (r,))) is True:
                res.append(ri)
        return res

    index = {}
    if lcol is not None:
        for ri, r in enumerate(right_rows):
            k = hash_key(r.get(rcol.name))
            if k is None:
                continue
            index.setdefault(k, []).append(ri)
            if k[0] == "s":
                n = to_num(k[1])
                if n is not None:
                    index.setdefault(("n", n), []).append(ri)

    if kind == "RIGHT":
        # iterate right side to preserve its order
        per_right = [[] for _ in right_rows]
        for li, l in enumerate(left_rows):
            for ri in matches_for(l):
                per_right[ri].append(li)
        for ri, r in enumerate(right_rows):
            if per_right[ri]:
                for li in per_right[ri]:
                    out.append(left_rows[li] + (r,))
            else:
                out.append(null_left + (r,))
        return out

    matched_right = set()
    for l in left_rows:
        ms = matches_for(l)
        if ms:
            for ri in ms:
                matched_right.add(ri)
                out.append(l + (right_rows[ri],))
        elif kind in ("LEFT", "FULL"):
            out.append(l + (None,))
    if kind == "FULL":
        for ri, r in enumerate(right_rows):
            if ri not in matched_right:
                out.append(null_left + (r,))
    return out


def expr_key(e):
    """Structural key used to compare expressions (e.g. GROUP BY vs SELECT)."""
    if isinstance(e, Col):
        return ("col", e.depth, e.ti, e.name)
    if isinstance(e, Lit):
        return ("lit", repr(e.value))
    if isinstance(e, Agg):
        return ("agg", e.func, e.distinct, expr_key(e.arg) if e.arg is not None else None,
                expr_key(e.filter) if e.filter is not None else None)
    if isinstance(e, WinFunc):
        return ("win", e.func, expr_key(e.arg) if e.arg is not None else None,
                tuple(expr_key(p) for p in e.partition),
                tuple((expr_key(o.expr), o.desc) for o in e.order), repr(e.frame))
    if isinstance(e, (ScalarSub, Exists, InSub, Quantified)):
        return ("sub", id(e))
    if isinstance(e, Node):
        extra = tuple(sorted((k, repr(v)) for k, v in e.__dict__.items()
                             if k not in e._fields and k != "text"))
        parts = []
        for f in e._fields:
            v = getattr(e, f)
            if isinstance(v, list):
                parts.append(tuple(expr_key(x) for x in v))
            else:
                parts.append(None if v is None else expr_key(v))
        return (type(e).__name__, extra, tuple(parts))
    return ("?", id(e))


def sort_val(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (0, int(v))
    if is_num(v):
        return (0, v)
    return (1, v)


def check_grouped(e, group_keys, where):
    """Ensure non-aggregated column refs are part of GROUP BY."""
    if expr_key(e) in group_keys:
        return
    if isinstance(e, Agg):
        if (e.arg is not None and contains_agg(e.arg)) or \
                (e.filter is not None and contains_agg(e.filter)):
            raise QueryError("Nested aggregate functions are not allowed")
        return
    if isinstance(e, Col):
        if e.depth:
            return
        raise QueryError(
            "Column %s must appear in the GROUP BY clause or be used in an aggregate function (%s)"
            % (".".join(e.parts), where))
    if isinstance(e, (ScalarSub, Exists)):
        return
    for k in kids(e):
        check_grouped(k, group_keys, where)


def substitute_aliases(e, alias_map, resolver):
    """Replace unqualified column refs that don't resolve to a column but match a
    select alias with the aliased expression."""
    if isinstance(e, Col):
        if e.qualifier is None:
            try:
                resolver.resolve(e, outer=False)
                return e
            except AmbiguousError:
                raise
            except QueryError:
                if e.column in alias_map:
                    return alias_map[e.column]
                low = {k.lower(): v for k, v in alias_map.items()}
                if e.column.lower() in low:
                    return low[e.column.lower()]
                resolver.resolve(e)
                return e
        resolver.resolve(e)
        return e
    if isinstance(e, (Agg, WinFunc)):
        resolver.resolve_expr(e)
        return e
    if isinstance(e, (ScalarSub, Exists)):
        return e
    return map_kids(e, lambda k: substitute_aliases(k, alias_map, resolver))


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def _cmp_nulls_last(a, b, desc=False):
    if a is None and b is None:
        return 0
    if a is None:
        return 1
    if b is None:
        return -1
    c = compare(a, b)
    return -c if desc else c


def _peer_equal(a, b):
    if a is None or b is None:
        return a is None and b is None
    return compare(a, b) == 0


def win_avg(total, n):
    v = Decimal(total) / Decimal(n)
    if v == v.to_integral_value():
        return int(v)
    s = format(v, ".15g")
    if "e" in s or "E" in s:
        return v
    d = Decimal(s)
    return d.normalize() if d != d.to_integral_value() else int(d)


def _to_numeric(v, func):
    n = to_num(v)
    if n is None:
        raise QueryError("%s requires numeric values" % func)
    return n


def compute_window(w, ctxs, order_idx, ev):
    """Compute window function w for each context. order_idx is the current
    processing order (list of indexes); returns (values, new_order)."""
    n = len(ctxs)
    pkeys = [[ev.eval_ctx(p, c) for p in w.partition] for c in ctxs]
    okeys = [[ev.eval_ctx(o.expr, c) for o in w.order] for c in ctxs]
    descs = [o.desc for o in w.order]
    is_rank = w.func in RANK_FUNCS
    args = None
    if not is_rank and w.arg is not None:
        args = [ev.eval_ctx(w.arg, c) for c in ctxs]

    import functools

    def cmp(i, j):
        for a, b in zip(pkeys[i], pkeys[j]):
            c = _cmp_nulls_last(a, b)
            if c:
                return c
        for a, b, d in zip(okeys[i], okeys[j], descs):
            c = _cmp_nulls_last(a, b, d)
            if c:
                return c
        return 0

    new_order = sorted(order_idx, key=functools.cmp_to_key(cmp)) if (w.partition or w.order) \
        else list(order_idx)

    parts = {}
    plist = []
    for i in new_order:
        k = tuple(hash_key(v) for v in pkeys[i])
        if k not in parts:
            parts[k] = []
            plist.append(parts[k])
        parts[k].append(i)

    out = [None] * n
    for prt in plist:
        m = len(prt)
        # peer groups
        peer_start = [0] * m
        peer_end = [0] * m  # exclusive
        s = 0
        for p in range(1, m + 1):
            if p == m or not all(_peer_equal(a, b) for a, b in zip(okeys[prt[p]], okeys[prt[p - 1]])):
                for q in range(s, p):
                    peer_start[q] = s
                    peer_end[q] = p
                s = p
        if is_rank:
            dense = 0
            for p in range(m):
                if peer_start[p] == p:
                    dense += 1
                if w.func == "ROW_NUMBER":
                    out[prt[p]] = p + 1
                elif w.func == "RANK":
                    out[prt[p]] = peer_start[p] + 1
                else:
                    out[prt[p]] = dense
            continue

        # frame bounds [lo, hi) per position
        frame = w.frame
        if frame is None:
            frame = ("RANGE", ("UP", None), ("C", None)) if w.order else \
                ("ROWS", ("UP", None), ("UF", None))
        mode, start, end = frame
        if mode == "RANGE" and not w.order:
            # every row is a peer of every other row
            peer_start = [0] * m
            peer_end = [m] * m
        offs_range = mode == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F"))
        if offs_range:
            if len(w.order) != 1:
                raise frame_error("RANGE with offset requires exactly one ORDER BY expression")
            for p in range(m):
                v = okeys[prt[p]][0]
                if v is not None and to_num(v) is None:
                    raise frame_error("RANGE with offset requires a numeric ORDER BY expression")
        desc0 = descs[0] if descs else False

        def bound(p, b, is_start):
            kind, off = b
            if kind == "UP":
                return 0
            if kind == "UF":
                return m
            if mode == "ROWS":
                if kind == "C":
                    return p if is_start else p + 1
                if kind == "P":
                    return max(0, p - off) if is_start else max(0, p - off + 1)
                return min(m, p + off) if is_start else min(m, p + off + 1)
            if kind == "C":
                return peer_start[p] if is_start else peer_end[p]
            # RANGE offset
            v = okeys[prt[p]][0]
            if v is None:
                return peer_start[p] if is_start else peer_end[p]
            v = to_num(v)
            delta = off if kind == "F" else -off
            target = v - delta if desc0 else v + delta  # boundary value in sort direction

            def before(x):  # row x sorts strictly before the boundary
                xv = okeys[prt[x]][0]
                if xv is None:
                    return False
                xv = to_num(xv)
                return xv > target if desc0 else xv < target

            def not_after(x):  # row x is at or before the boundary
                xv = okeys[prt[x]][0]
                if xv is None:
                    return False
                xv = to_num(xv)
                return xv >= target if desc0 else xv <= target
            pred = before if is_start else not_after
            # rows satisfying pred form a prefix
            lo_, hi_ = 0, m
            while lo_ < hi_:
                mid = (lo_ + hi_) // 2
                if pred(mid):
                    lo_ = mid + 1
                else:
                    hi_ = mid
            return lo_

        los = [bound(p, start, True) for p in range(m)]
        his = [bound(p, end, False) for p in range(m)]

        pvals = None if args is None else [args[i] for i in prt]
        func = w.func
        if func in ("COUNT", "SUM", "AVG"):
            # prefix sums
            cnt = [0] * (m + 1)
            tot = [0] * (m + 1)
            for p in range(m):
                v = None if pvals is None else pvals[p]
                present = pvals is None or v is not None
                cnt[p + 1] = cnt[p] + (1 if present else 0)
                if func != "COUNT" and v is not None:
                    tot[p + 1] = tot[p] + _to_numeric(v, func)
                else:
                    tot[p + 1] = tot[p]
            for p in range(m):
                lo, hi = los[p], his[p]
                if hi < lo:
                    hi = lo
                c = cnt[hi] - cnt[lo]
                if func == "COUNT":
                    res = c
                elif c == 0:
                    res = None
                elif func == "SUM":
                    res = tot[hi] - tot[lo]
                else:
                    res = win_avg(tot[hi] - tot[lo], c)
                out[prt[p]] = res
        else:  # MIN / MAX
            want = -1 if func == "MIN" else 1
            running = all(lo == 0 for lo in los) and all(
                his[p] <= his[p + 1] for p in range(m - 1))
            best = None
            upto = 0
            for p in range(m):
                lo, hi = los[p], his[p]
                if running:
                    while upto < hi:
                        v = pvals[upto]
                        if v is not None and (best is None or compare(v, best) == want):
                            best = v
                        upto += 1
                    out[prt[p]] = best
                else:
                    b = None
                    for x in range(lo, hi):
                        v = pvals[x]
                        if v is not None and (b is None or compare(v, b) == want):
                            b = v
                    out[prt[p]] = b
    return out, new_order


def compute_windows(windows, ctxs, ev):
    wins = [dict() for _ in ctxs]
    order = list(range(len(ctxs)))
    for w in windows:
        vals, order = compute_window(w, ctxs, order, ev)
        for i, v in enumerate(vals):
            wins[i][id(w)] = v
    return wins


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


class CteDef:
    def __init__(self, spec, index, scope_env):
        self.name = spec.name
        self.cols = spec.cols
        self.stmt = spec.stmt
        self.index = index
        self.scope = scope_env  # Env in which the WITH clause lives
        self.header = None
        self.data = None
        self.state = None


class Env:
    def __init__(self, tables, parent=None, ctes=None, recursive=False, body_of=None):
        self.tables = tables
        self.parent = parent
        self.ctes = ctes if ctes is not None else {}
        self.recursive = recursive
        self.body_of = body_of
        self.file_cache = parent.file_cache if parent is not None else {}
        self.sub_cache = {}
        self.inner_aliases = set()

    def root(self):
        e = self
        while e.parent is not None:
            e = e.parent
        return e

    def any_ctes(self):
        e = self
        while e is not None:
            if e.ctes:
                return True
            e = e.parent
        return False


def rows_to_dicts(header, rows):
    out = []
    for r in rows:
        d = {}
        for h, v in zip(header, r):
            if h not in d:
                d[h] = v
        out.append(d)
    return out


def lookup_table(name, env):
    """Return (header, data, kind) for a table name visible from env."""
    key = name.lower()
    bodies = []
    deferred = None
    e = env
    while e is not None:
        if e.body_of is not None:
            bodies.append(e.body_of)
        d = e.ctes.get(key)
        if d is not None:
            c = None
            for b in bodies:
                if b.scope is e:
                    c = b
                    break
            if c is None:
                return materialize_cte(d) + ("cte",)
            if e.recursive:
                if d is c:
                    raise CTEError("INVALID_CTE_SYNTAX",
                                   "Recursive reference to CTE %s is not allowed here" % d.name)
                return materialize_cte(d) + ("cte",)
            if d.index < c.index:
                return materialize_cte(d) + ("cte",)
            if deferred is None:
                deferred = (d, c)
        e = e.parent
    tables = env.tables
    tname = resolve_table_name(name, tables, quiet=True)
    if tname is not None:
        cache = env.file_cache
        if tname not in cache:
            cache[tname] = load_table(tables[tname], tname)
        h, data = cache[tname]
        return h, data, "table"
    if deferred is not None:
        d, c = deferred
        if d is c:
            raise CTEError("CYCLIC_REFERENCE",
                           "CTE %s references itself (use WITH RECURSIVE)" % d.name)
        return materialize_cte(d) + ("cte",)
    if env.any_ctes():
        raise CTEError("CTE_NOT_FOUND", "Unknown table or CTE: %s" % name)
    raise QueryError("Unknown table: %s" % name)


def stmt_tables(stmt, out):
    """Collect (lower-cased) table names referenced anywhere in a statement."""
    if stmt.ctes:
        for c in stmt.ctes:
            stmt_tables(c.stmt, out)
    if isinstance(stmt, Compound):
        for p in stmt.parts:
            stmt_tables(p, out)
        return out
    exprs = [it.expr for it in stmt.items] + list(stmt.group_by) + [o.expr for o in stmt.order_by]
    exprs += [stmt.where, stmt.having]
    refs = []
    if stmt.table is not None:
        refs.append(stmt.table)
    for j in stmt.joins:
        refs.append(j.table)
        exprs.append(j.on)
    for r in refs:
        if r.subquery is not None:
            stmt_tables(r.subquery, out)
        else:
            out.add(r.name.lower())
    for e in exprs:
        if e is None or isinstance(e, Star):
            continue
        for sub in iter_subqueries(e):
            stmt_tables(sub, out)
    return out


def _check_cols(d, names):
    if d.cols is not None:
        if len(d.cols) != len(names):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "CTE %s has %d column names but its query returns %d columns"
                           % (d.name, len(d.cols), len(names)))
        return list(d.cols)
    return list(names)


def materialize_cte(d):
    if d.data is not None:
        return d.header, d.data
    if d.state == "running":
        raise CTEError("CYCLIC_REFERENCE", "Cyclic reference involving CTE %s" % d.name)
    d.state = "running"
    body_env = Env(d.scope.tables, parent=d.scope, body_of=d)
    key = d.name.lower()
    if d.scope.recursive and key in stmt_tables(d.stmt, set()):
        header, rows = eval_recursive_cte(d, body_env)
    else:
        names, rows = run_statement(d.stmt, body_env, None)
        header = _check_cols(d, names)
    d.header = header
    d.data = rows_to_dicts(header, rows)
    d.state = "done"
    return d.header, d.data


def eval_recursive_cte(d, body_env):
    stmt = d.stmt
    key = d.name.lower()
    if not isinstance(stmt, Compound) or not stmt.ops or \
            any(op != "UNION" for op, _a in stmt.ops):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s must have the form anchor UNION [ALL] recursive_member"
                       % d.name)
    if stmt.ctes:
        raise CTEError("INVALID_CTE_SYNTAX", "Nested WITH in recursive CTE %s is not supported"
                       % d.name)
    anchors, recs = [], []
    for part in stmt.parts:
        (recs if key in stmt_tables(part, set()) else anchors).append(part)
    if not anchors:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s requires a non-recursive anchor member" % d.name)
    if anchors and recs and stmt.parts.index(recs[0]) < stmt.parts.index(anchors[-1]) \
            and stmt.parts.index(recs[0]) == 0:
        raise CTEError("INVALID_CTE_SYNTAX",
                       "Anchor member of recursive CTE %s must come first" % d.name)
    distinct = any(not a for _op, a in stmt.ops)
    rows = []
    header = None
    for a in anchors:
        names, r = run_statement(a, body_env, None)
        if header is None:
            header = _check_cols(d, names)
        elif len(names) != len(header):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "Members of recursive CTE %s return different column counts" % d.name)
        rows.extend(r)
    seen = set()
    if distinct:
        uniq = []
        for r in rows:
            k = tuple(hash_key(v) for v in r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        rows = uniq
    working = rows
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH:
            raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE %s exceeded maximum recursion depth of %d"
                           % (d.name, MAX_RECURSION_DEPTH))
        wdef = CteDef(CteSpec(d.name, header, None), -1, None)
        wdef.header = header
        wdef.data = rows_to_dicts(header, working)
        wenv = Env(body_env.tables, parent=body_env, ctes={key: wdef})
        new = []
        for rm in recs:
            names, r = run_statement(rm, wenv, None)
            if len(names) != len(header):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Members of recursive CTE %s return different column counts"
                               % d.name)
            new.extend(r)
        if distinct:
            uniq = []
            for r in new:
                k = tuple(hash_key(v) for v in r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            new = uniq
        rows.extend(new)
        if len(rows) > MAX_RECURSIVE_ROWS:
            raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                           "Recursive CTE %s produced too many rows" % d.name)
        working = new
    return header, rows


def make_env(stmt, env):
    if not stmt.ctes:
        return env
    new = Env(env.tables, parent=env, recursive=stmt.recursive)
    for i, spec in enumerate(stmt.ctes):
        new.ctes[spec.name.lower()] = CteDef(spec, i, new)
    return new


def sort_results(results, specs):
    """specs: list of (keyfunc, desc); stable multi-key sort with NULLs last."""
    for g, desc in reversed(specs):
        keyed = [(g(item), item) for item in results]

        def k(pair, desc=desc):
            v = pair[0]
            isnull = v is None
            return ((0 if isnull else 1) if desc else (1 if isnull else 0), sort_val(v))
        try:
            keyed.sort(key=k, reverse=desc)
        except TypeError:
            keyed.sort(key=lambda p, desc=desc: (
                ((0 if p[0] is None else 1) if desc else (1 if p[0] is None else 0)),
                fmt(p[0])), reverse=desc)
        results = [p[1] for p in keyed]
    return results


def run_statement(stmt, env, outer):
    env = make_env(stmt, env)
    if isinstance(stmt, Query):
        return execute(stmt, env, outer)
    names, rows = run_statement(stmt.parts[0], env, outer)
    for (op, all_), part in zip(stmt.ops, stmt.parts[1:]):
        n2, r2 = run_statement(part, env, outer)
        if len(n2) != len(names):
            raise QueryError("Each %s query must have the same number of columns" % op)
        keyf = lambda r: tuple(hash_key(v) for v in r)
        if op == "UNION":
            rows = rows + r2
            if not all_:
                rows = _dedupe(rows)
        elif op == "INTERSECT":
            counts = {}
            for r in r2:
                counts[keyf(r)] = counts.get(keyf(r), 0) + 1
            out = []
            for r in (rows if all_ else _dedupe(rows)):
                k = keyf(r)
                if counts.get(k, 0) > 0:
                    out.append(r)
                    if all_:
                        counts[k] -= 1
            rows = out
        else:  # EXCEPT
            counts = {}
            for r in r2:
                counts[keyf(r)] = counts.get(keyf(r), 0) + 1
            out = []
            for r in (rows if all_ else _dedupe(rows)):
                k = keyf(r)
                if counts.get(k, 0) > 0:
                    if all_:
                        counts[k] -= 1
                    continue
                out.append(r)
            rows = out
    if stmt.order_by:
        specs = []
        for oi in stmt.order_by:
            e = oi.expr
            idx = None
            if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if not 1 <= e.value <= len(names):
                    raise QueryError("ORDER BY position %d is out of range" % e.value)
                idx = e.value - 1
            elif isinstance(e, Col):
                cands = [i for i, n in enumerate(names) if n == e.column]
                if not cands:
                    cands = [i for i, n in enumerate(names) if n.lower() == e.column.lower()]
                if cands:
                    idx = cands[0]
            if idx is None:
                raise QueryError("ORDER BY on a set operation must reference an output column")
            specs.append(((lambda r, i=idx: r[i]), oi.desc))
        rows = sort_results(rows, specs)
    if stmt.offset:
        rows = rows[stmt.offset:]
    if stmt.limit is not None:
        rows = rows[:stmt.limit]
    return names, rows


def _dedupe(rows):
    seen = set()
    out = []
    for r in rows:
        k = tuple(hash_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def execute(q, env, outer=None):
    # load tables
    refs = ([q.table] if q.table is not None else []) + [j.table for j in q.joins]
    bindings = []
    datas = []
    for ref in refs:
        if ref.subquery is not None:
            names, rows = run_statement(ref.subquery, env, outer)
            header = list(names)
            if ref.col_aliases is not None:
                if len(ref.col_aliases) != len(header):
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                        "Derived table %s has %d columns but %d aliases given"
                                        % (ref.alias, len(header), len(ref.col_aliases)))
                header = list(ref.col_aliases)
            data = rows_to_dicts(header, rows)
            kind = "derived"
        else:
            header, data, kind = lookup_table(ref.name, env)
        bindings.append(Binding(ref, header, kind))
        datas.append(data)
    seen_names = {}
    for i, b in enumerate(bindings):
        if b.ref.alias:
            if b.ref.alias in seen_names:
                raise QueryError("Duplicate table alias: %s" % b.ref.alias)
            seen_names[b.ref.alias] = i
    scope = Scope(bindings, outer)
    resolver = Resolver(bindings, scope, env)
    ev = Evaluator(env, scope)

    # FROM / JOIN
    if not refs:
        rows = [()]
    else:
        rows = [(r,) for r in datas[0]]
    for ji, j in enumerate(q.joins):
        if j.on is not None:
            resolver.resolve_expr(j.on, allowed=range(ji + 2))
            if contains_window(j.on):
                raise win_spec_error("Window functions are not allowed in JOIN conditions")
            if contains_agg(j.on):
                raise QueryError("Aggregate functions are not allowed in JOIN conditions")
        rows = do_join(rows, ji + 1, datas[ji + 1], j, ev)

    # expand select list
    items = []
    for it in q.items:
        if isinstance(it.expr, Star):
            if it.expr.qualifier is None:
                tis = range(len(bindings))
            else:
                tis = [i for i, b in enumerate(bindings) if b.matches(it.expr.qualifier)]
                if not tis:
                    tis = [i for i, b in enumerate(bindings) if b.matches(it.expr.qualifier, ci=True)]
                if not tis:
                    raise QueryError("Unknown table or alias: %s" % it.expr.qualifier)
            for ti in tis:
                for h in bindings[ti].header:
                    c = Col([h])
                    c.ti, c.name = ti, h
                    items.append(SelectItem(c, None, h))
        else:
            resolver.resolve_expr(it.expr)
            items.append(it)
    out_names = []
    for it in items:
        if it.alias is not None:
            out_names.append(it.alias)
        elif isinstance(it.expr, Col):
            out_names.append(it.expr.name)
        else:
            out_names.append(it.text)
    alias_map = {}
    for it in items:
        if it.alias is not None:
            alias_map.setdefault(it.alias, it.expr)

    # WHERE
    if q.where is not None:
        if contains_window(q.where):
            raise win_spec_error("Window functions are not allowed in WHERE")
        if contains_agg(q.where):
            raise QueryError("Aggregate functions are not allowed in WHERE")
        resolver.resolve_expr(q.where)
        rows = [r for r in rows if truth(ev.eval_row(q.where, r)) is True]

    # GROUP BY
    group_exprs = [substitute_aliases(g, alias_map, resolver) for g in q.group_by]
    for g in group_exprs:
        if contains_window(g):
            raise win_spec_error("Window functions are not allowed in GROUP BY")
        if contains_agg(g):
            raise QueryError("Aggregate functions are not allowed in GROUP BY")
    having = None
    if q.having is not None:
        having = substitute_aliases(q.having, alias_map, resolver)
        if contains_window(having):
            raise win_spec_error("Window functions are not allowed in HAVING")

    grouped = bool(group_exprs) or any(contains_agg(it.expr) for it in items) or having is not None

    # ORDER BY specs: ('out', idx) or ('expr', expr)
    order_specs = []
    for oi in q.order_by:
        e = oi.expr
        spec = None
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if 1 <= e.value <= len(items):
                spec = ("out", e.value - 1)
            else:
                raise QueryError("ORDER BY position %d is out of range" % e.value)
        elif isinstance(e, Col) and e.qualifier is None:
            if e.column in alias_map or e.column in out_names:
                cands = [i for i, n in enumerate(out_names) if n == e.column]
                spec = ("out", cands[0])
            else:
                lowc = [i for i, n in enumerate(out_names) if n.lower() == e.column.lower()]
                try:
                    resolver.resolve(e)
                    spec = ("expr", e)
                except QueryError:
                    if lowc:
                        spec = ("out", lowc[0])
                    else:
                        raise
        if spec is None:
            e2 = substitute_aliases(e, alias_map, resolver)
            spec = ("expr", e2)
            k = expr_key(e2)
            for i, it in enumerate(items):
                if expr_key(it.expr) == k:
                    spec = ("out", i)
                    break
        order_specs.append((spec, oi.desc))

    # produce result rows: list of (values, context)
    results = []
    ctxs = []
    if grouped:
        gkeys = {expr_key(g) for g in group_exprs}
        for it in items:
            check_grouped(it.expr, gkeys, "SELECT")
        if having is not None:
            check_grouped(having, gkeys, "HAVING")
        for (spec, _d) in order_specs:
            if spec[0] == "expr":
                check_grouped(spec[1], gkeys, "ORDER BY")
        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                key = tuple(hash_key(ev.eval_row(g, r)) for g in group_exprs)
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(r)

            def gsort(key):
                return tuple((1, (0, 0)) if k is None else (0, (0 if k[0] == "n" else 1, k[1]))
                             for k in key)
            try:
                order.sort(key=gsort)
            except TypeError:
                pass
        else:
            groups[()] = rows
            order.append(())
        for key in order:
            grows = groups[key]
            if having is not None and truth(ev.eval_group(having, grows, None)) is not True:
                continue
            ctxs.append(("g", grows))
    else:
        ctxs = [("r", r) for r in rows]
    windows = []
    for it in items:
        collect_windows(it.expr, windows)
    for (spec, _d) in order_specs:
        if spec[0] == "expr":
            collect_windows(spec[1], windows)
    wins = compute_windows(windows, ctxs, ev) if windows else [None] * len(ctxs)
    for ctx, wv in zip(ctxs, wins):
        ev.win = wv
        vals = [ev.eval_ctx(it.expr, ctx) for it in items]
        results.append((vals, (ctx[0], ctx[1], wv)))
    ev.win = None

    # DISTINCT
    if q.distinct:
        seen = set()
        uniq = []
        for vals, ctx in results:
            k = tuple(hash_key(v) for v in vals)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((vals, ctx))
        results = uniq

    # ORDER BY
    if order_specs:
        def getter(spec):
            if spec[0] == "out":
                idx = spec[1]
                return lambda item: item[0][idx]
            expr = spec[1]

            def f(item):
                ctx = item[1]
                ev.win = ctx[2]
                if ctx[0] == "g":
                    return ev.eval_group(expr, ctx[1], None)
                return ev.eval_row(expr, ctx[1])
            return f

        results = sort_results(results, [(getter(spec), desc) for spec, desc in order_specs])

    # OFFSET / LIMIT
    if q.offset:
        results = results[q.offset:]
    if q.limit is not None:
        results = results[:q.limit]

    return out_names, [vals for vals, _ in results]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    srows = [[fmt(v) for v in r] for r in rows]
    names = [n.replace("|", "\\|") for n in names]
    srows = [[c.replace("|", "\\|").replace("\n", " ") for c in r] for r in srows]
    widths = [len(n) for n in names]
    for r in srows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(n.ljust(widths[i]) for i, n in enumerate(names)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in srows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow(["" if v is None else fmt(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, "r", encoding="utf-8-sig") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV/TSV/JSON/JSONL/Parquet files (optionally .gz/.bz2).")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Define a table from shard files: <table>=<glob>")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        parser = Parser(sql)
        query = parser.parse()
        tables = discover_tables(args.data)
        tables.update(parse_sharded(args.sharded))
        env = Env(tables)
        env.inner_aliases = parser.inner_aliases
        names, rows = run_statement(query, env, None)
        if args.out:
            write_csv(args.out, names, rows)
        sys.stdout.write(to_markdown(names, rows) + "\n")
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e.render())
        return e.exit_code
    except (OSError, csv.Error, InvalidOperation, RecursionError) as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
