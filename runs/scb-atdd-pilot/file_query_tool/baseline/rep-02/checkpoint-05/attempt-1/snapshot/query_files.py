#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files."""

import argparse
import csv
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class SqlError(Exception):
    exit_code = 1


class WindowError(SqlError):
    """Errors related to window functions (exit code 3)."""
    exit_code = 3
    group = "WINDOW_ERROR"

    def __init__(self, kind, msg):
        self.kind = kind
        SqlError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


class CteError(WindowError):
    """Errors related to common table expressions (exit code 4)."""
    exit_code = 4
    group = "CTE_ERROR"


class SubqueryError(WindowError):
    """Errors related to subqueries (exit code 5)."""
    exit_code = 5
    group = "SUBQUERY_ERROR"


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1000000


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "JOIN", "INNER", "LEFT", "RIGHT",
    "FULL", "OUTER", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "NULLS", "FIRST", "LAST", "CROSS", "UNION", "TRUE", "FALSE",
    "WITH", "EXISTS", "ALL", "INTERSECT", "EXCEPT", "CASE", "WHEN", "THEN",
    "ELSE", "END", "BETWEEN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
SCALAR_FUNCS = {"COALESCE", "NULLIF", "ABS", "ROUND", "UPPER", "LOWER", "LENGTH",
                "TRIM", "LTRIM", "RTRIM", "IFNULL"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*|/\*.*?\*/)
  | (?P<number>\d+(?:\.\d+)?(?![A-Za-z_0-9])|\.\d+(?![A-Za-z_0-9]))
  | (?P<ident>[A-Za-z0-9_]+)
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<string>'(?:[^']|'')*')
  | (?P<op><=|>=|!=|<>|==|\|\||[=<>(),.*;+\-/%])
    """,
    re.VERBOSE | re.DOTALL,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(text):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise SqlError("Unexpected character %r at position %d" % (text[pos], pos))
        kind = m.lastgroup
        val = m.group(kind)
        if kind == "ident":
            if val.upper() in KEYWORDS:
                toks.append(Tok("kw", val.upper(), pos))
            else:
                toks.append(Tok("ident", val, pos))
        elif kind == "qident":
            if val[0] == '"':
                inner = val[1:-1].replace('""', '"')
            else:
                inner = val[1:-1]
            toks.append(Tok("ident", inner, pos))
        elif kind == "string":
            toks.append(Tok("string", val[1:-1].replace("''", "'"), pos))
        elif kind == "number":
            toks.append(Tok("number", val, pos))
        elif kind == "op":
            if val == "<>":
                val = "!="
            elif val == "==":
                val = "="
            toks.append(Tok("op", val, pos))
        pos = m.end()
    toks.append(Tok("eof", None, n))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Col:
    def __init__(self, parts):
        self.parts = parts  # list of identifier parts; last is column name
        self.resolved = None
        self.depth = 0  # 0 = local; n = n-th enclosing query

    @property
    def name(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None

    def text(self):
        return ".".join(self.parts)


class Lit:
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value.replace("'", "''")
        if isinstance(self.value, bool):
            return "TRUE" if self.value else "FALSE"
        return fmt_number(self.value)


class Agg:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func
        self.arg = arg  # None means '*'
        self.distinct = distinct
        self.filter = filter

    def text(self):
        if self.arg is None:
            t = "%s(*)" % self.func
        else:
            t = "%s(%s%s)" % (self.func, "DISTINCT " if self.distinct else "", self.arg.text())
        if self.filter is not None:
            t += " FILTER (WHERE %s)" % self.filter.text()
        return t


class BinOp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def text(self):
        return "%s %s %s" % (self.left.text(), self.op, self.right.text())


class Func:
    def __init__(self, name, args):
        self.name = name
        self.args = args

    def text(self):
        return "%s(%s)" % (self.name, ", ".join(a.text() for a in self.args))


class Case:
    def __init__(self, operand, whens, else_):
        self.operand = operand
        self.whens = whens  # list of [cond, result]
        self.else_ = else_

    def text(self):
        out = ["CASE"]
        if self.operand is not None:
            out.append(self.operand.text())
        for c, r in self.whens:
            out.append("WHEN %s THEN %s" % (c.text(), r.text()))
        if self.else_ is not None:
            out.append("ELSE " + self.else_.text())
        out.append("END")
        return " ".join(out)


class Between:
    def __init__(self, expr, lo, hi, negated):
        self.expr = expr
        self.lo = lo
        self.hi = hi
        self.negated = negated

    def text(self):
        return "%s %sBETWEEN %s AND %s" % (self.expr.text(), "NOT " if self.negated else "",
                                          self.lo.text(), self.hi.text())


class SubqueryNode:
    def __init__(self, stmt, src):
        self.stmt = stmt
        self.src = src
        self.plan = None
        self.cache = {}


class ScalarSub(SubqueryNode):
    def text(self):
        return "(%s)" % self.src


class Exists(SubqueryNode):
    def text(self):
        return "EXISTS (%s)" % self.src


class InSub(SubqueryNode):
    def __init__(self, expr, stmt, src, negated):
        SubqueryNode.__init__(self, stmt, src)
        self.expr = expr
        self.negated = negated

    def text(self):
        return "%s %sIN (%s)" % (self.expr.text(), "NOT " if self.negated else "", self.src)


class Win:
    """A window function call: func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, partition, order, frame):
        self.func = func
        self.arg = arg  # None for '*' or ranking functions
        self.partition = partition
        self.order = order  # list of OrderItem
        self.frame = frame  # None or (mode, start, end); bounds are (kind, n)

    def children(self):
        out = []
        if self.arg is not None:
            out.append(self.arg)
        out.extend(self.partition)
        out.extend(o.expr for o in self.order)
        return out

    def text(self):
        if self.func in RANKING:
            call = "%s()" % self.func
        elif self.arg is None:
            call = "%s(*)" % self.func
        else:
            call = "%s(%s)" % (self.func, self.arg.text())
        spec = []
        if self.partition:
            spec.append("PARTITION BY " + ", ".join(p.text() for p in self.partition))
        if self.order:
            spec.append("ORDER BY " + ", ".join(
                o.expr.text() + (" DESC" if o.desc else "") for o in self.order))
        if self.frame is not None:
            mode, a, b = self.frame
            spec.append("%s BETWEEN %s AND %s" % (mode, bound_text(a), bound_text(b)))
        return "%s OVER (%s)" % (call, " ".join(spec))


def bound_text(b):
    kind, n = b
    if kind == "UP":
        return "UNBOUNDED PRECEDING"
    if kind == "UF":
        return "UNBOUNDED FOLLOWING"
    if kind == "CUR":
        return "CURRENT ROW"
    return "%s %s" % (fmt_number(n), "PRECEDING" if kind == "P" else "FOLLOWING")


class Cmp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right

    def text(self):
        return "%s %s %s" % (self.left.text(), self.op, self.right.text())


class Logic:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items

    def text(self):
        return "(" + (" %s " % self.op).join(i.text() for i in self.items) + ")"


class Not:
    def __init__(self, expr):
        self.expr = expr

    def text(self):
        return "NOT " + self.expr.text()


class Like:
    def __init__(self, expr, pattern, negated):
        self.expr = expr
        self.pattern = pattern
        self.negated = negated
        self._cache = {}

    def text(self):
        return "%s %sLIKE %s" % (self.expr.text(), "NOT " if self.negated else "", self.pattern.text())


class IsNull:
    def __init__(self, expr, negated):
        self.expr = expr
        self.negated = negated

    def text(self):
        return "%s IS %sNULL" % (self.expr.text(), "NOT " if self.negated else "")


class InList:
    def __init__(self, expr, items, negated):
        self.expr = expr
        self.items = items
        self.negated = negated

    def text(self):
        return "%s %sIN (%s)" % (self.expr.text(), "NOT " if self.negated else "",
                                 ", ".join(i.text() for i in self.items))


class Neg:
    def __init__(self, expr):
        self.expr = expr

    def text(self):
        return "-" + self.expr.text()


class Star:
    def __init__(self, qualifier):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, name, alias, subquery=None, table_obj=None):
        self.name = name
        self.alias = alias
        self.subquery = subquery  # derived table statement
        self.table_obj = table_obj  # pre-built Table (internal use)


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
        self.with_ = None


class Compound:
    def __init__(self, parts, ops):
        self.parts = parts  # list of Query
        self.ops = ops  # list of (op, all)
        self.order_by = []
        self.limit = None
        self.offset = None
        self.with_ = None


class WithClause:
    def __init__(self, recursive, ctes):
        self.recursive = recursive
        self.ctes = ctes  # list of (name, columns or None, stmt)


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, text):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *kws, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in kws

    def is_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, kw):
        if self.is_kw(kw):
            self.i += 1
            return True
        return False

    def accept_op(self, op):
        if self.is_op(op):
            self.i += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            self.error("Expected %s" % kw)

    def expect_op(self, op):
        if not self.accept_op(op):
            self.error("Expected '%s'" % op)

    def error(self, msg):
        t = self.peek()
        got = "end of query" if t.kind == "eof" else repr(t.value)
        raise SqlError("%s near %s" % (msg, got))

    def ident(self):
        t = self.peek()
        if t.kind == "ident":
            self.i += 1
            return t.value
        self.error("Expected identifier")

    # -- query ----------------------------------------------------------
    def parse(self):
        stmt = self.select_stmt()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            self.error("Unexpected token")
        return stmt

    def starts_select(self, k=0):
        return self.is_kw("SELECT", "WITH", k=k)

    def select_stmt(self):
        with_ = None
        if self.is_kw("WITH"):
            with_ = self.with_clause()
            if not self.is_kw("SELECT"):
                t = self.peek()
                got = "end of query" if t.kind == "eof" else repr(t.value)
                raise CteError("INVALID_CTE_SYNTAX", "Expected SELECT after WITH clause near %s" % got)
        stmt = self.compound()
        stmt.with_ = with_
        return stmt

    def with_clause(self):
        self.next()  # WITH
        recursive = self.accept_ident("RECURSIVE")
        ctes = []
        names = set()
        try:
            while True:
                t = self.peek()
                if t.kind != "ident":
                    self.error("Expected CTE name")
                name = self.next().value
                if name.lower() in names:
                    raise CteError("INVALID_CTE_SYNTAX", "CTE name '%s' specified more than once" % name)
                names.add(name.lower())
                cols = None
                if self.accept_op("("):
                    cols = [self.ident()]
                    while self.accept_op(","):
                        cols.append(self.ident())
                    self.expect_op(")")
                self.expect_kw("AS")
                self.expect_op("(")
                if not self.starts_select():
                    self.error("Expected SELECT in CTE definition")
                body = self.select_stmt()
                self.expect_op(")")
                ctes.append((name, cols, body))
                if not self.accept_op(","):
                    break
        except WindowError:
            raise
        except SqlError as e:
            raise CteError("INVALID_CTE_SYNTAX", str(e))
        return WithClause(recursive, ctes)

    def compound(self):
        parts = [self.core()]
        ops = []
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.next().value
            all_ = self.accept_kw("ALL")
            if not all_:
                self.accept_kw("DISTINCT")
            ops.append((op, all_))
            parts.append(self.core())
        target = parts[0] if not ops else Compound(parts, ops)
        if self.is_kw("ORDER"):
            self.next()
            self.expect_kw("BY")
            target.order_by.append(self.order_item())
            while self.accept_op(","):
                target.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            target.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            target.offset = self.nonneg_int("OFFSET")
        if target.limit is None and self.accept_kw("LIMIT"):
            target.limit = self.nonneg_int("LIMIT")
        return target

    def core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select = self.select_list()
        if self.accept_kw("FROM"):
            q.table = self.table_ref()
        while q.table is not None:
            kind = None
            if self.is_kw("JOIN"):
                kind = "INNER"
                self.next()
            elif self.is_kw("INNER"):
                self.next()
                self.expect_kw("JOIN")
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.next().value
                self.accept_kw("OUTER")
                self.expect_kw("JOIN")
            elif self.is_kw("CROSS"):
                self.next()
                self.expect_kw("JOIN")
                kind = "CROSS"
            elif self.is_op(","):
                self.next()
                kind = "CROSS"
            else:
                break
            table = self.table_ref()
            cond = None
            if kind != "CROSS":
                self.expect_kw("ON")
                cond = self.bool_expr()
            q.joins.append(Join(kind, table, cond))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.is_kw("GROUP"):
            self.next()
            self.expect_kw("BY")
            q.group_by.append(self.expr())
            while self.accept_op(","):
                q.group_by.append(self.expr())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        return q

    def subquery_body(self):
        """Parse a SELECT statement right after '(' and consume the closing ')'."""
        start = self.peek().pos
        stmt = self.select_stmt()
        end = self.peek().pos
        self.expect_op(")")
        return stmt, " ".join(self.text[start:end].split())

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind == "number" and re.fullmatch(r"\d+", t.value):
            self.i += 1
            return int(t.value)
        self.error("%s requires a non-negative integer" % what)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.is_op("*"):
            self.next()
            return SelectItem(Star(None), None)
        # qualified star: a.b.*
        j = 0
        while self.peek(j).kind == "ident" and self.is_op(".", k=j + 1):
            j += 2
        if j > 0 and self.is_op("*", k=j):
            parts = []
            for _ in range(j // 2):
                parts.append(self.next().value)
                self.next()
            self.next()
            return SelectItem(Star(".".join(parts)), None)
        e = self.expr()
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("ident", "string"):
                self.i += 1
                alias = t.value
            else:
                self.error("Expected alias")
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(e, alias)

    def table_ref(self):
        if self.is_op("(") and self.starts_select(k=1):
            self.next()
            stmt, _ = self.subquery_body()
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.peek().kind == "ident":
                alias = self.next().value
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in FROM must have an alias")
            return TableRef([alias], alias, subquery=stmt)
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(parts, alias)

    def order_item(self):
        e = self.expr()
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
        return OrderItem(e, desc, nulls_first)

    # -- expressions ----------------------------------------------------
    def bool_expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Logic("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else Logic("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        left = self.expr()
        t = self.peek()
        if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.expr()
            return Cmp(t.value, left, right)
        negated = False
        if self.is_kw("NOT") and self.is_kw("LIKE", "IN", "BETWEEN", k=1):
            self.next()
            negated = True
        if self.accept_kw("LIKE"):
            return Like(left, self.expr(), negated)
        if self.accept_kw("BETWEEN"):
            lo = self.expr()
            self.expect_kw("AND")
            hi = self.expr()
            return Between(left, lo, hi, negated)
        if self.accept_kw("IN"):
            self.expect_op("(")
            if self.starts_select():
                stmt, src = self.subquery_body()
                return InSub(left, stmt, src, negated)
            items = [self.expr()]
            while self.accept_op(","):
                items.append(self.expr())
            self.expect_op(")")
            return InList(left, items, negated)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def expr(self):
        left = self.term()
        while self.is_op("+", "-", "||"):
            op = self.next().value
            left = BinOp(op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        t = self.peek()
        if t.kind == "op" and t.value in ("-", "+"):
            self.next()
            inner = self.unary()
            if t.value == "+":
                return inner
            if isinstance(inner, Lit) and isinstance(inner.value, Decimal):
                return Lit(-inner.value)
            return Neg(inner)
        return self.primary()

    def primary(self):
        t = self.peek()
        if t.kind == "op" and t.value == "(":
            self.next()
            if self.starts_select():
                stmt, src = self.subquery_body()
                return ScalarSub(stmt, src)
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if t.kind == "kw" and t.value == "EXISTS":
            self.next()
            self.expect_op("(")
            if not self.starts_select():
                self.error("Expected subquery after EXISTS")
            stmt, src = self.subquery_body()
            return Exists(stmt, src)
        if t.kind == "kw" and t.value == "CASE":
            return self.case_expr()
        if t.kind == "number":
            self.next()
            return Lit(Decimal(t.value))
        if t.kind == "string":
            self.next()
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "kw" and t.value in ("TRUE", "FALSE"):
            self.next()
            return Lit(t.value == "TRUE")
        if t.kind == "ident":
            up = t.value.upper()
            if up in RANKING and self.is_op("(", k=1):
                return self.ranking()
            if up in AGGREGATES and self.is_op("(", k=1):
                agg = self.aggregate()
                if self.is_ident("OVER"):
                    if agg.distinct:
                        raise WindowError("INVALID_WINDOW_SPEC",
                                          "DISTINCT is not supported in window functions")
                    return self.window(agg.func, agg.arg)
                return agg
            if up == "OVER" and self.is_op("(", k=1):
                raise WindowError("INVALID_WINDOW_SPEC", "OVER must follow a window function")
            if up in SCALAR_FUNCS and self.is_op("(", k=1):
                self.next()
                self.next()
                args = []
                if not self.is_op(")"):
                    args.append(self.bool_expr())
                    while self.accept_op(","):
                        args.append(self.bool_expr())
                self.expect_op(")")
                return Func(up, args)
            parts = [self.next().value]
            while self.is_op(".") and self.peek(1).kind == "ident":
                self.next()
                parts.append(self.next().value)
            return Col(parts)
        self.error("Expected expression")

    def case_expr(self):
        self.next()  # CASE
        operand = None
        if not self.is_kw("WHEN"):
            operand = self.expr()
        whens = []
        while self.accept_kw("WHEN"):
            cond = self.bool_expr()
            self.expect_kw("THEN")
            whens.append([cond, self.bool_expr()])
        if not whens:
            self.error("Expected WHEN")
        else_ = None
        if self.accept_kw("ELSE"):
            else_ = self.bool_expr()
        self.expect_kw("END")
        return Case(operand, whens, else_)

    def aggregate(self):
        func = self.next().value.upper()
        self.expect_op("(")
        if self.accept_op("*"):
            if func != "COUNT":
                raise SqlError("%s(*) is not allowed" % func)
            self.expect_op(")")
            agg = Agg(func, None)
        else:
            distinct = self.accept_kw("DISTINCT")
            arg = self.bool_expr()
            self.expect_op(")")
            if contains_win(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions cannot be nested inside aggregate functions")
            agg = Agg(func, arg, distinct)
        if self.is_ident("FILTER") and self.is_op("(", k=1):
            self.next()
            self.next()
            self.expect_kw("WHERE")
            agg.filter = self.bool_expr()
            self.expect_op(")")
            if contains_win(agg.filter):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed in FILTER")
            if contains_agg(agg.filter):
                raise SqlError("Aggregate functions are not allowed in FILTER")
            if self.is_ident("OVER"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "FILTER is not supported in window functions")
        return agg

    # -- window functions -------------------------------------------------
    def is_ident(self, word, k=0):
        t = self.peek(k)
        return t.kind == "ident" and t.value.upper() == word

    def accept_ident(self, word):
        if self.is_ident(word):
            self.i += 1
            return True
        return False

    def ranking(self):
        func = self.next().value.upper()
        self.expect_op("(")
        if not self.accept_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC", "%s() takes no arguments" % func)
        if not self.is_ident("OVER"):
            raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
        return self.window(func, None)

    def window(self, func, arg):
        self.next()  # OVER
        if not self.accept_op("("):
            raise WindowError("INVALID_WINDOW_SPEC", "Expected '(' after OVER")
        try:
            partition = []
            order = []
            frame = None
            if self.accept_ident("PARTITION"):
                if not self.accept_kw("BY"):
                    raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after PARTITION")
                partition.append(self.expr())
                while self.accept_op(","):
                    partition.append(self.expr())
            if self.is_kw("ORDER"):
                self.next()
                if not self.accept_kw("BY"):
                    raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after ORDER")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
            if self.is_ident("ROWS") or self.is_ident("RANGE") or self.is_ident("GROUPS"):
                frame = self.frame_clause(order)
            if not self.accept_op(")"):
                t = self.peek()
                got = "end of query" if t.kind == "eof" else repr(t.value)
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Unexpected token in window specification near %s" % got)
        except WindowError:
            raise
        except SqlError as e:
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        w = Win(func, arg, partition, order, frame)
        for c in w.children():
            if contains_win(c):
                raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
        return w

    def frame_clause(self, order):
        mode = self.next().value.upper()
        if mode == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound(mode)
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause")
            end = self.frame_bound(mode)
        else:
            start = self.frame_bound(mode)
            end = ("CUR", None)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if start[0] == "CUR" and end[0] == "P":
            raise WindowError("FRAME_ERROR", "Frame starting from current row cannot have preceding rows")
        if start[0] == "F" and end[0] in ("P", "CUR"):
            raise WindowError("FRAME_ERROR", "Frame starting from following row cannot have preceding rows")
        if mode == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
            if len(order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with offset requires exactly one ORDER BY column")
        return (mode, start, end)

    def frame_bound(self, mode):
        if self.accept_ident("UNBOUNDED"):
            if self.accept_ident("PRECEDING"):
                return ("UP", None)
            if self.accept_ident("FOLLOWING"):
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_ident("CURRENT"):
            if not self.accept_ident("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            return ("CUR", None)
        t = self.peek()
        if t.kind == "op" and t.value == "-":
            raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
        if t.kind != "number":
            raise WindowError("FRAME_ERROR", "Invalid frame bound")
        self.next()
        n = Decimal(t.value)
        if mode == "ROWS" and n != n.to_integral_value():
            raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
        if self.accept_ident("PRECEDING"):
            return ("P", n)
        if self.accept_ident("FOLLOWING"):
            return ("F", n)
        raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

NUM_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")


def parse_number(s):
    s = s.strip()
    if NUM_RE.fullmatch(s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def fmt_number(d):
    if d == d.to_integral_value() and d.as_tuple().exponent >= 0:
        return str(int(d))
    s = format(d, "f")
    return s


def fmt_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        return fmt_number(v)
    if isinstance(v, int):
        return str(v)
    return str(v)


def coerce_pair(a, b):
    """Make two non-null values comparable."""
    if isinstance(a, bool) or isinstance(b, bool):
        return a, b
    an = isinstance(a, (Decimal, int))
    bn = isinstance(b, (Decimal, int))
    if an and bn:
        return a, b
    if an and isinstance(b, str):
        nb = parse_number(b)
        if nb is not None:
            return a, nb
        return fmt_value(a), b
    if bn and isinstance(a, str):
        na = parse_number(a)
        if na is not None:
            return na, b
        return a, fmt_value(b)
    return a, b


def compare_values(a, b):
    a, b = coerce_pair(a, b)
    try:
        if a < b:
            return -1
        if a > b:
            return 1
        return 0
    except TypeError:
        ra, rb = type_rank(a), type_rank(b)
        return (ra > rb) - (ra < rb)


def type_rank(v):
    if isinstance(v, bool):
        return 0
    if isinstance(v, (int, Decimal)):
        return 1
    return 2


def sort_cmp(a, b):
    """Total order for sorting (None handled by caller)."""
    ra, rb = type_rank(a), type_rank(b)
    if ra != rb:
        return (ra > rb) - (ra < rb)
    return (a > b) - (a < b)


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

def table_key(name):
    return name


FORMATS = (".parquet", ".csv", ".tsv", ".jsonl", ".json")
COMPRESSIONS = (".gz", ".bz2")


def split_data_name(fname):
    """Return (base, fmt, compression) or None if not a supported data file."""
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


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, f)
            rel = os.path.relpath(os.path.join(root, base), data_dir)
            parts = rel.split(os.sep)
            parts = [p.replace(".", "_") for p in parts]
            name = ".".join(parts)
            tables.setdefault(name, []).append((full, fmt, comp))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def read_bytes(path, comp):
    if comp == ".gz":
        import gzip
        with gzip.open(path, "rb") as fh:
            return fh.read()
    if comp == ".bz2":
        import bz2
        with bz2.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def decode_text(data):
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


def parse_delimited(path, text, delimiter):
    import io
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = None
    for row in reader:
        if row and any(c.strip() for c in row):
            header = row
            break
    if header is None:
        raise SqlError("Invalid file '%s': missing header" % path)
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise SqlError("Invalid file '%s': empty column name in header" % path)
    raw_rows = []
    ncol = len(header)
    for row in reader:
        if not row:
            continue
        if len(row) < ncol:
            row = row + [""] * (ncol - len(row))
        elif len(row) > ncol:
            if any(c.strip() for c in row[ncol:]):
                raise SqlError("Invalid file '%s': row has more fields than header" % path)
            row = row[:ncol]
        row = ["" if c.strip() == "NULL" else c for c in row]
        raw_rows.append(row)

    # Infer per-column types: numeric if every non-empty value is a number.
    numeric = []
    for ci in range(ncol):
        is_num = True
        for r in raw_rows:
            v = r[ci].strip()
            if v == "":
                continue
            if parse_number(v) is None:
                is_num = False
                break
        numeric.append(is_num)
    rows = []
    for r in raw_rows:
        out = []
        for ci in range(ncol):
            v = r[ci]
            if v.strip() == "":
                out.append(None)
            elif numeric[ci]:
                out.append(parse_number(v))
            else:
                out.append(v)
        rows.append(out)
    return header, rows


def norm_value(v):
    """Convert a natively typed value (JSON / Parquet) to the engine's types."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def records_to_table(path, records):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise SqlError("Invalid JSON file '%s': expected objects as records" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[norm_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def parse_json(path, text, lines):
    import json
    try:
        if lines:
            records = []
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
            return records_to_table(path, records)
        data = json.loads(text)
    except ValueError as e:
        # A .json file may actually hold JSON lines.
        if not lines:
            try:
                return parse_json(path, text, True)
            except SqlError:
                pass
        raise SqlError("Invalid JSON file '%s': %s" % (path, e))
    if isinstance(data, list):
        if all(isinstance(r, dict) for r in data):
            return records_to_table(path, data)
        raise SqlError("Invalid JSON file '%s': unsupported structure" % path)
    if isinstance(data, dict):
        # pandas "split" orient
        if "columns" in data and "data" in data and isinstance(data["columns"], list) \
                and isinstance(data["data"], list):
            cols = [str(c) for c in data["columns"]]
            rows = []
            for r in data["data"]:
                if not isinstance(r, list) or len(r) != len(cols):
                    raise SqlError("Invalid JSON file '%s': malformed data row" % path)
                rows.append([norm_value(v) for v in r])
            return cols, rows
        # pandas "records"-like wrapped in a key
        if len(data) == 1:
            only = next(iter(data.values()))
            if isinstance(only, list) and only and all(isinstance(r, dict) for r in only):
                return records_to_table(path, only)
        cols = list(data.keys())
        vals = list(data.values())
        if all(isinstance(v, list) for v in vals):
            n = len(vals[0]) if vals else 0
            if any(len(v) != n for v in vals):
                raise SqlError("Invalid JSON file '%s': columns have different lengths" % path)
            rows = [[norm_value(vals[ci][ri]) for ci in range(len(cols))] for ri in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {col: {index: value}}
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[norm_value(vals[ci].get(ix)) for ci in range(len(cols))] for ix in index]
            return cols, rows
        if not any(isinstance(v, (list, dict)) for v in vals):
            # single record
            return cols, [[norm_value(v) for v in vals]]
    raise SqlError("Invalid JSON file '%s': unsupported structure" % path)


def parse_parquet(path, data):
    try:
        import io
        import pyarrow.parquet as pq
    except ImportError:
        raise SqlError("Reading parquet files requires the 'pyarrow' package")
    try:
        tbl = pq.read_table(io.BytesIO(data))
    except Exception as e:
        raise SqlError("Invalid parquet file '%s': %s" % (path, e))
    meta = tbl.schema.metadata or {}
    cols = list(tbl.column_names)
    # Drop pandas index columns that aren't real data.
    if b"pandas" in meta:
        try:
            import json
            pmeta = json.loads(meta[b"pandas"].decode("utf-8"))
            idx = [c for c in pmeta.get("index_columns", []) if isinstance(c, str)]
            if idx:
                keep = [c for c in cols if c not in idx]
                tbl = tbl.select(keep)
                cols = keep
        except Exception:
            pass
    pycols = [tbl.column(i).to_pylist() for i in range(len(cols))]
    n = tbl.num_rows
    rows = [[norm_value(pycols[ci][ri]) for ci in range(len(cols))] for ri in range(n)]
    return [str(c) for c in cols], rows


def load_file(path, fmt, comp, allow_empty=False):
    try:
        data = read_bytes(path, comp)
        if allow_empty and not data.strip():
            return None
        if fmt == ".parquet":
            return parse_parquet(path, data)
        text = decode_text(data)
        if fmt == ".csv":
            return parse_delimited(path, text, ",")
        if fmt == ".tsv":
            return parse_delimited(path, text, "\t")
        if fmt == ".jsonl":
            return parse_json(path, text, True)
        return parse_json(path, text, False)
    except SqlError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise SqlError("Cannot read '%s': %s" % (path, e))


def load_table(name, files, sharded=False):
    header = None
    rows = []
    first_path = None
    for path, fmt, comp in files:
        loaded = load_file(path, fmt, comp, allow_empty=sharded)
        if loaded is None:
            continue
        cols, frows = loaded
        if header is None:
            header, first_path = cols, path
            rows.extend(frows)
            continue
        if cols != header:
            if sorted(cols) != sorted(header) or len(set(cols)) != len(cols):
                raise SqlError(
                    "Files '%s' and '%s' for table '%s' have different columns"
                    % (first_path, path, name))
            idx = [cols.index(h) for h in header]
            frows = [[r[i] for i in idx] for r in frows]
        rows.extend(frows)
    if header is None:
        if sharded:
            return Table(name, [], [])
        raise SqlError("Table '%s' has no data files" % name)
    return Table(name, header, [tuple(r) for r in rows])



# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

class Source:
    def __init__(self, ref_name, alias, table, offset):
        self.ref_name = ref_name
        self.alias = alias
        self.table = table
        self.offset = offset  # starting index in combined row
        self.derived = False


def kids(e):
    """Direct child expressions (not aggregate args, not subquery bodies)."""
    if isinstance(e, (Cmp, BinOp)):
        return [e.left, e.right]
    if isinstance(e, Logic):
        return list(e.items)
    if isinstance(e, (Not, Neg, IsNull, InSub)):
        return [e.expr]
    if isinstance(e, Like):
        return [e.expr, e.pattern]
    if isinstance(e, InList):
        return [e.expr] + list(e.items)
    if isinstance(e, Between):
        return [e.expr, e.lo, e.hi]
    if isinstance(e, Func):
        return list(e.args)
    if isinstance(e, Case):
        out = [] if e.operand is None else [e.operand]
        for c, r in e.whens:
            out.extend([c, r])
        if e.else_ is not None:
            out.append(e.else_)
        return out
    if isinstance(e, Win):
        return e.children()
    return []


def map_kids(e, f):
    """Replace direct children of e in place with f(child)."""
    if isinstance(e, (Cmp, BinOp)):
        e.left = f(e.left)
        e.right = f(e.right)
    elif isinstance(e, Logic):
        e.items = [f(i) for i in e.items]
    elif isinstance(e, (Not, Neg, IsNull, InSub)):
        e.expr = f(e.expr)
    elif isinstance(e, Like):
        e.expr = f(e.expr)
        e.pattern = f(e.pattern)
    elif isinstance(e, InList):
        e.expr = f(e.expr)
        e.items = [f(i) for i in e.items]
    elif isinstance(e, Between):
        e.expr, e.lo, e.hi = f(e.expr), f(e.lo), f(e.hi)
    elif isinstance(e, Func):
        e.args = [f(a) for a in e.args]
    elif isinstance(e, Case):
        if e.operand is not None:
            e.operand = f(e.operand)
        e.whens = [[f(c), f(r)] for c, r in e.whens]
        if e.else_ is not None:
            e.else_ = f(e.else_)


def walk(expr):
    """Yield all nodes in expression (not descending into aggregates' args)."""
    yield expr
    for k in kids(expr):
        yield from walk(k)


def deep_walk(expr):
    """Yield all nodes, descending into aggregate arguments as well."""
    for n in walk(expr):
        yield n
        if isinstance(n, Agg):
            if n.arg is not None:
                yield from deep_walk(n.arg)
            if n.filter is not None:
                yield from deep_walk(n.filter)


def query_exprs(q):
    out = [si.expr for si in q.select if not isinstance(si.expr, Star)]
    out.extend(j.cond for j in q.joins if j.cond is not None)
    if q.where is not None:
        out.append(q.where)
    out.extend(q.group_by)
    if q.having is not None:
        out.append(q.having)
    out.extend(o.expr for o in q.order_by)
    return out


def nested_stmts(stmt):
    """Yield stmt and every statement nested inside it."""
    yield stmt
    if stmt.with_ is not None:
        for _, _, body in stmt.with_.ctes:
            yield from nested_stmts(body)
    if isinstance(stmt, Compound):
        for p in stmt.parts:
            yield from nested_stmts(p)
        return
    refs = ([stmt.table] if stmt.table is not None else []) + [j.table for j in stmt.joins]
    for r in refs:
        if r.subquery is not None:
            yield from nested_stmts(r.subquery)
    for e in query_exprs(stmt):
        for n in deep_walk(e):
            if isinstance(n, SubqueryNode):
                yield from nested_stmts(n.stmt)


def stmt_refs(stmt):
    out = []
    for s in nested_stmts(stmt):
        if isinstance(s, Query):
            if s.table is not None:
                out.append(s.table)
            out.extend(j.table for j in s.joins)
    return out


def stmt_table_names(stmt):
    return {r.name[0].lower() for r in stmt_refs(stmt)
            if r.subquery is None and r.table_obj is None and len(r.name) == 1}


def contains_agg(expr):
    return any(isinstance(n, Agg) for n in walk(expr))


def contains_win(expr):
    return any(isinstance(n, Win) for n in deep_walk(expr))


def replace_aliases(expr, aliases, prefer_alias, has_column):
    """Replace unqualified Col references that match select aliases."""
    def rep(e):
        if isinstance(e, Col):
            if len(e.parts) == 1 and e.name in aliases:
                if prefer_alias or not has_column(e):
                    return aliases[e.name]
            return e
        if not isinstance(e, Win):
            map_kids(e, rep)
        return e
    return rep(expr)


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


class Ctx:
    """State shared by every (sub)query of a statement."""

    def __init__(self, data_dir, sharded=None):
        self.catalog = discover_tables(data_dir)
        self.sharded_names = set()
        for name, files in (sharded or {}).items():
            # A sharded table replaces any discovered table of the same name.
            for k in [k for k in self.catalog if k.lower() == name.lower()]:
                del self.catalog[k]
            self.catalog[name] = files
            self.sharded_names.add(name)
        self.tables = {}
        self.epoch = 0
        self.mat_stack = []

    def find_table(self, parts):
        candidates = [".".join(parts), ".".join(p.replace(".", "_") for p in parts)]
        for c in candidates:
            if c in self.catalog:
                return c
        lower = {k.lower(): k for k in self.catalog}
        for c in candidates:
            if c.lower() in lower:
                return lower[c.lower()]
        return None

    def load(self, name):
        t = self.tables.get(name)
        if t is None:
            t = load_table(name, self.catalog[name], name in self.sharded_names)
            self.tables[name] = t
        return t


class CteDef:
    def __init__(self, name, cols, body):
        self.name = name
        self.lname = name.lower()
        self.cols = cols
        self.body = body
        self.table = None
        self.busy = False
        self.working = None


class CteScope:
    def __init__(self, ctx, recursive, defs, parent, limit=None):
        self.ctx = ctx
        self.recursive = recursive
        self.defs = defs
        self.parent = parent
        self.limit = limit  # non-recursive: only defs[:limit] are visible

    @classmethod
    def from_with(cls, ctx, with_, parent):
        defs = [CteDef(n, c, b) for n, c, b in with_.ctes]
        return cls(ctx, with_.recursive, defs, parent)

    def visible(self):
        if self.recursive or self.limit is None:
            return self.defs
        return self.defs[:self.limit]

    def lookup(self, name):
        low = name.lower()
        for d in self.visible():
            if d.lname == low:
                return self.materialize(d)
        if self.parent is not None:
            return self.parent.lookup(name)
        return None

    def not_found(self, name):
        low = name.lower()
        s = self
        while s is not None:
            if not s.recursive and s.limit is not None:
                for idx, d in enumerate(s.defs):
                    if d.lname != low or idx < s.limit:
                        continue
                    me = s.defs[s.limit]
                    if idx == s.limit or me.lname in stmt_table_names(d.body):
                        raise CteError("CYCLIC_REFERENCE",
                                       "CTE '%s' references itself cyclically "
                                       "(use WITH RECURSIVE for recursion)" % name)
                    raise CteError("CTE_NOT_FOUND",
                                   "CTE '%s' is referenced before it is defined" % name)
            s = s.parent
        raise CteError("CTE_NOT_FOUND", "CTE or table '%s' not found" % name)

    def materialize(self, d):
        if d.table is not None:
            return d.table
        ctx = self.ctx
        if d.busy:
            if d.working is not None and ctx.mat_stack and ctx.mat_stack[-1] is d:
                return d.working
            raise CteError("CYCLIC_REFERENCE", "Cyclic reference involving CTE '%s'" % d.name)
        d.busy = True
        ctx.mat_stack.append(d)
        try:
            idx = self.defs.index(d)
            view = CteScope(ctx, self.recursive, self.defs, self.parent,
                            None if self.recursive else idx)
            if self.recursive and d.lname in stmt_table_names(d.body):
                headers, rows = self.recursive_eval(d, view)
            else:
                headers, rows = make_plan(d.body, ctx, view, None).execute([])
                if d.cols is not None:
                    if len(d.cols) != len(headers):
                        raise CteError("INVALID_CTE_SYNTAX",
                                       "CTE '%s' has %d columns but %d column names were given"
                                       % (d.name, len(headers), len(d.cols)))
                    headers = list(d.cols)
            d.table = Table(d.name, list(headers), [tuple(r) for r in rows])
        finally:
            d.busy = False
            d.working = None
            ctx.mat_stack.pop()
        return d.table

    def recursive_eval(self, d, view):
        body = d.body
        ctx = self.ctx
        if not isinstance(body, Compound) or any(op != "UNION" for op, _ in body.ops):
            raise CteError("INVALID_CTE_SYNTAX",
                           "Recursive CTE '%s' must have the form "
                           "<anchor> UNION [ALL] <recursive member>" % d.name)
        if body.with_ is not None:
            view = CteScope.from_with(ctx, body.with_, view)
        selfref = [d.lname in stmt_table_names(p) for p in body.parts]
        if selfref[0]:
            raise CteError("INVALID_CTE_SYNTAX",
                           "Anchor member of recursive CTE '%s' must not reference itself" % d.name)
        distinct = any(not a for _, a in body.ops)
        anchors = [make_plan(p, ctx, view, None) for p, sr in zip(body.parts, selfref) if not sr]
        headers = list(anchors[0].headers)
        if d.cols is not None:
            if len(d.cols) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "CTE '%s' has %d columns but %d column names were given"
                               % (d.name, len(headers), len(d.cols)))
            headers = list(d.cols)
        for a in anchors[1:]:
            if len(a.headers) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Members of recursive CTE '%s' have different column counts" % d.name)
        result = []
        seen = set()

        def add(rows):
            fresh = []
            for r in rows:
                r = tuple(r)
                if distinct:
                    k = tuple(hashable(v) for v in r)
                    if k in seen:
                        continue
                    seen.add(k)
                fresh.append(r)
            result.extend(fresh)
            return fresh

        for a in anchors:
            add(a.execute([])[1])
        d.working = Table(d.name, headers, list(result))
        recs = [make_plan(p, ctx, view, None) for p, sr in zip(body.parts, selfref) if sr]
        for r in recs:
            if len(r.headers) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Recursive member of CTE '%s' returns %d columns, expected %d"
                               % (d.name, len(r.headers), len(headers)))
        working = list(result)
        depth = 0
        while working:
            depth += 1
            d.working.rows = working
            ctx.epoch += 1
            new = []
            for r in recs:
                new.extend(r.execute([])[1])
            if not new:
                break
            if depth > MAX_RECURSION_DEPTH:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE '%s' exceeded the maximum recursion depth of %d"
                               % (d.name, MAX_RECURSION_DEPTH))
            working = add(new)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE '%s' produced too many rows" % d.name)
        ctx.epoch += 1
        return headers, result


def make_plan(stmt, ctx, scope, parent, lateral=None):
    if stmt.with_ is not None:
        scope = CteScope.from_with(ctx, stmt.with_, scope)
    if isinstance(stmt, Compound):
        return CompoundPlan(stmt, ctx, scope, parent)
    return Executor(stmt, ctx, scope, parent, lateral)


def rows_key(r):
    return tuple(hashable(v) for v in r)


class CompoundPlan:
    def __init__(self, stmt, ctx, scope, parent):
        self.stmt = stmt
        self.parts = [Executor(p, ctx, scope, parent) for p in stmt.parts]
        self.headers = list(self.parts[0].headers)
        for p in self.parts[1:]:
            if len(p.headers) != len(self.headers):
                raise SqlError("Each %s query must have the same number of columns"
                               % stmt.ops[0][0])
        self.wrapper = None
        if stmt.order_by or stmt.limit is not None or stmt.offset is not None:
            self.virt = Table("", self.headers, [])
            q = Query()
            q.select = [SelectItem(Star(None), None)]
            q.table = TableRef(["__compound__"], None, table_obj=self.virt)
            q.order_by = stmt.order_by
            q.limit = stmt.limit
            q.offset = stmt.offset
            self.wrapper = Executor(q, ctx, None, None)

    @property
    def outer_refs(self):
        out = set()
        for p in self.parts:
            out |= p.outer_refs
        return out

    def execute(self, outer_stack):
        rows = [tuple(r) for r in self.parts[0].execute(outer_stack)[1]]
        for (op, all_), part in zip(self.stmt.ops, self.parts[1:]):
            right = [tuple(r) for r in part.execute(outer_stack)[1]]
            if op == "UNION":
                rows = rows + right
                if not all_:
                    rows = dedupe(rows)
            elif all_:
                counts = {}
                for r in right:
                    k = rows_key(r)
                    counts[k] = counts.get(k, 0) + 1
                out = []
                for r in rows:
                    k = rows_key(r)
                    c = counts.get(k, 0)
                    if op == "INTERSECT":
                        if c > 0:
                            counts[k] = c - 1
                            out.append(r)
                    else:
                        if c > 0:
                            counts[k] = c - 1
                        else:
                            out.append(r)
                rows = out
            else:
                rk = {rows_key(r) for r in right}
                if op == "INTERSECT":
                    rows = [r for r in dedupe(rows) if rows_key(r) in rk]
                else:
                    rows = [r for r in dedupe(rows) if rows_key(r) not in rk]
        if self.wrapper is not None:
            self.virt.rows = rows
            return self.wrapper.execute([])
        return self.headers, [list(r) for r in rows]


def dedupe(rows):
    seen = set()
    out = []
    for r in rows:
        k = rows_key(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


class Executor:
    def __init__(self, query, ctx, scope=None, parent=None, lateral=None):
        self.q = query
        self.ctx = ctx
        self.scope = scope
        self.parent = parent
        self.lateral = lateral
        self.sources = []
        self.width = 0
        self.win_values = {}
        self.cur_ctx = None
        self.outer_stack = []
        self.outer_refs = set()
        self._sub_aliases = None
        self.prepare()

    # -- table resolution -------------------------------------------------
    def source_table(self, ref):
        if ref.table_obj is not None:
            return ref.table_obj, False
        if ref.subquery is not None:
            plan = make_plan(ref.subquery, self.ctx, self.scope, None, lateral=self)
            headers, rows = plan.execute([])
            return Table(ref.alias, list(headers), [tuple(r) for r in rows]), True
        if len(ref.name) == 1 and self.scope is not None:
            t = self.scope.lookup(ref.name[0])
            if t is not None:
                return t, False
        name = self.ctx.find_table(ref.name)
        if name is None:
            if self.scope is not None and len(ref.name) == 1:
                self.scope.not_found(ref.name[0])
            raise SqlError("Table '%s' not found" % ".".join(ref.name))
        return self.ctx.load(name), False

    def add_source(self, ref):
        table, derived = self.source_table(ref)
        src = Source(".".join(ref.name), ref.alias, table, self.width)
        src.derived = derived
        for s in self.sources:
            if self.source_label(s).lower() == self.source_label(src).lower():
                raise SqlError("Duplicate table name/alias '%s'" % self.source_label(src))
        self.sources.append(src)
        self.width += len(table.columns)
        return src

    @staticmethod
    def source_label(s):
        return s.alias if s.alias else s.ref_name

    def source_matches(self, s, qualifier):
        q = qualifier.lower()
        if s.alias is not None:
            if s.alias.lower() == q:
                return True
        names = {s.ref_name.lower(), s.table.name.lower()}
        if s.alias is None:
            return q in names
        return False

    def try_resolve(self, col):
        """Return (depth, index, error)."""
        idx, err = self.try_resolve_local(col)
        if idx is not None or err.startswith("Ambiguous"):
            return 0, idx, err
        if self.parent is not None:
            d, pidx, _ = self.parent.try_resolve(col)
            if pidx is not None:
                return d + 1, pidx, None
        return 0, None, err

    def try_resolve_local(self, col):
        qual = col.qualifier
        name = col.name
        if qual is not None:
            srcs = [s for s in self.sources if self.source_matches(s, qual)]
            if not srcs:
                return None, "Unknown table or alias '%s'" % qual
        else:
            srcs = self.sources
        matches = []
        for s in srcs:
            idx = None
            if name in s.table.columns:
                idx = s.table.columns.index(name)
            else:
                lows = [c.lower() for c in s.table.columns]
                if name.lower() in lows:
                    idx = lows.index(name.lower())
            if idx is not None:
                matches.append(s.offset + idx)
        if not matches:
            return None, "Unknown column '%s'" % col.text()
        if len(matches) > 1:
            return None, "Ambiguous column reference '%s'" % col.text()
        return matches[0], None

    def has_column(self, col):
        idx, _ = self.try_resolve_local(col)
        return idx is not None

    def sub_aliases(self):
        if self._sub_aliases is None:
            names = set()
            for s in list(nested_stmts(self.q))[1:]:
                if isinstance(s, Query):
                    refs = ([s.table] if s.table is not None else []) + [j.table for j in s.joins]
                    for r in refs:
                        names.add((r.alias or ".".join(r.name)).lower())
            self._sub_aliases = names
        return self._sub_aliases

    def column_error(self, col, err):
        qual = col.qualifier
        if err.startswith("Ambiguous"):
            return SqlError(err)
        local_qual = qual is not None and any(self.source_matches(s, qual) for s in self.sources)
        if local_qual:
            if any(s.derived for s in self.sources if self.source_matches(s, qual)):
                return SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                     "Derived table '%s' has no column '%s'" % (qual, col.name))
            return SqlError(err)
        if self.lateral is not None:
            _, idx, _ = self.lateral.try_resolve(col)
            lq = self.lateral.q
            lrefs = ([lq.table] if lq.table is not None else []) + [j.table for j in lq.joins]
            if idx is not None or (qual is not None and any(
                    (r.alias or ".".join(r.name)).lower() == qual.lower() for r in lrefs)):
                return SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                     "Derived table cannot reference outer column '%s'" % col.text())
        if qual is not None:
            if self.parent is not None:
                return SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                     "Cannot resolve outer reference '%s' in correlated subquery"
                                     % col.text())
            if qual.lower() in self.sub_aliases():
                return SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                     "'%s' is only visible inside a subquery" % qual)
        return SqlError(err)

    def resolve(self, expr):
        for n in walk(expr):
            if isinstance(n, Col):
                depth, idx, err = self.try_resolve(n)
                if idx is None:
                    raise self.column_error(n, err)
                n.resolved = idx
                n.depth = depth
                ex, k = self, depth
                while k > 0 and ex is not None:
                    ex.outer_refs.add((k, idx))
                    ex = ex.parent
                    k -= 1
            elif isinstance(n, Agg):
                if n.arg is not None:
                    if contains_agg(n.arg):
                        raise SqlError("Nested aggregate functions are not allowed")
                    self.resolve(n.arg)
                if n.filter is not None:
                    self.resolve(n.filter)
            elif isinstance(n, SubqueryNode):
                if n.plan is None:
                    n.plan = make_plan(n.stmt, self.ctx, self.scope, self)
                    if not isinstance(n, Exists) and len(n.plan.headers) != 1:
                        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                            "Subquery must return exactly one column, got %d"
                                            % len(n.plan.headers))

    def run_subquery(self, node, row):
        stack = [row] + self.outer_stack
        refs = node.plan.outer_refs
        key = [self.ctx.epoch]
        for d, idx in sorted(refs):
            r = stack[d - 1] if d - 1 < len(stack) else None
            key.append(hashable(None if r is None else r[idx]))
        key = tuple(key)
        res = node.cache.get(key)
        if res is None:
            if len(node.cache) > 10000:
                node.cache.clear()
            res = node.plan.execute(stack)[1]
            node.cache[key] = res
        return res

    # -- evaluation -------------------------------------------------------
    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            if e.depth:
                r = self.outer_stack[e.depth - 1] if e.depth - 1 < len(self.outer_stack) else None
                return None if r is None else r[e.resolved]
            if row is None:
                raise SqlError("Column '%s' must appear in GROUP BY or be used in an aggregate" % e.text())
            return row[e.resolved]
        if isinstance(e, BinOp):
            return arith(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, ScalarSub):
            res = self.run_subquery(e, row)
            if len(res) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(res))
            return res[0][0] if res else None
        if isinstance(e, Exists):
            return len(self.run_subquery(e, row)) > 0
        if isinstance(e, InSub):
            v = self.eval(e.expr, row, group)
            res = self.run_subquery(e, row)
            if v is None:
                return None if res else e.negated
            saw_null = False
            for r in res:
                x = r[0]
                if x is None:
                    saw_null = True
                elif compare_values(v, x) == 0:
                    return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Between):
            v = self.eval(e.expr, row, group)
            lo = self.eval(e.lo, row, group)
            hi = self.eval(e.hi, row, group)
            if v is None or lo is None or hi is None:
                return None
            r = compare_values(v, lo) >= 0 and compare_values(v, hi) <= 0
            return (not r) if e.negated else r
        if isinstance(e, Case):
            if e.operand is not None:
                ov = self.eval(e.operand, row, group)
                for c, r in e.whens:
                    cv = self.eval(c, row, group)
                    if ov is not None and cv is not None and compare_values(ov, cv) == 0:
                        return self.eval(r, row, group)
            else:
                for c, r in e.whens:
                    if truth(self.eval(c, row, group)) is True:
                        return self.eval(r, row, group)
            return None if e.else_ is None else self.eval(e.else_, row, group)
        if isinstance(e, Func):
            return call_func(e.name, [self.eval(a, row, group) for a in e.args])
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise SqlError("Aggregate functions are not allowed here")
            return self.eval_agg(e, group)
        if isinstance(e, Win):
            vals = self.win_values.get(id(e)) if self.cur_ctx is not None else None
            if vals is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed here")
            return vals[self.cur_ctx]
        if isinstance(e, Cmp):
            a = self.eval(e.left, row, group)
            b = self.eval(e.right, row, group)
            if a is None or b is None:
                return None
            c = compare_values(a, b)
            op = e.op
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
        if isinstance(e, Logic):
            if e.op == "AND":
                result = True
                for i in e.items:
                    v = truth(self.eval(i, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for i in e.items:
                v = truth(self.eval(i, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.expr, row, group))
            return None if v is None else (not v)
        if isinstance(e, Like):
            v = self.eval(e.expr, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = fmt_value(p)
            rx = e._cache.get(p)
            if rx is None:
                rx = like_to_regex(p)
                e._cache[p] = rx
            m = rx.fullmatch(fmt_value(v)) is not None
            return (not m) if e.negated else m
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negated else (v is None)
        if isinstance(e, InList):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            saw_null = False
            for i in e.items:
                x = self.eval(i, row, group)
                if x is None:
                    saw_null = True
                    continue
                if compare_values(v, x) == 0:
                    return not e.negated
            if saw_null:
                return None
            return e.negated
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            if v is None:
                return None
            if isinstance(v, str):
                n = parse_number(v)
                if n is None:
                    raise SqlError("Cannot negate non-numeric value %r" % v)
                v = n
            return -v
        raise SqlError("Unsupported expression")

    def eval_agg(self, a, group):
        if a.filter is not None:
            group = [r for r in group if truth(self.eval(a.filter, r, None)) is True]
        if a.arg is None:
            return len(group)
        vals = []
        for r in group:
            v = self.eval(a.arg, r, None)
            if v is not None:
                vals.append(v)
        if a.distinct:
            seen = []
            keys = set()
            for v in vals:
                k = hashable(v)
                if k not in keys:
                    keys.add(k)
                    seen.append(v)
            vals = seen
        return agg_values(a.func, vals)

    # -- main -------------------------------------------------------------
    def prepare(self):
        q = self.q
        if q.table is not None:
            self.add_source(q.table)
        for j in q.joins:
            self.add_source(j.table)

        # Expand select list
        items = []  # list of (expr, name)
        for si in q.select:
            if isinstance(si.expr, Star):
                found = False
                for s in self.sources:
                    if si.expr.qualifier is not None and not self.source_matches(s, si.expr.qualifier):
                        continue
                    found = True
                    for ci, cname in enumerate(s.table.columns):
                        c = Col([cname])
                        c.resolved = s.offset + ci
                        items.append((c, cname))
                if not found:
                    raise SqlError("Unknown table or alias '%s'" % si.expr.qualifier)
            else:
                if si.alias is not None:
                    name = si.alias
                elif isinstance(si.expr, Col):
                    name = si.expr.name
                else:
                    name = si.expr.text()
                items.append((si.expr, name))

        for e, _ in items:
            if not isinstance(e, Col) or e.resolved is None:
                self.resolve(e)

        aliases = {}
        for si in q.select:
            if si.alias is not None and not isinstance(si.expr, Star):
                aliases[si.alias] = si.expr

        # Join conditions
        for j in q.joins:
            if contains_win(j.cond):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in JOIN conditions")
            if contains_agg(j.cond):
                raise SqlError("Aggregate functions are not allowed in JOIN conditions")
        # Resolve join conditions progressively (only sources so far visible)
        all_sources = self.sources
        for k, j in enumerate(q.joins):
            self.sources = all_sources[: k + 2]
            self.resolve(j.cond)
        self.sources = all_sources

        if q.where is not None:
            if contains_win(q.where):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in WHERE")
            if contains_agg(q.where):
                raise SqlError("Aggregate functions are not allowed in WHERE")
            self.resolve(q.where)

        group_exprs = []
        for g in q.group_by:
            if isinstance(g, Lit) and isinstance(g.value, Decimal):
                pos = int(g.value)
                if pos < 1 or pos > len(items):
                    raise SqlError("GROUP BY position %d out of range" % pos)
                g = items[pos - 1][0]
            g = replace_aliases(g, aliases, False, self.has_column)
            if contains_win(g):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in GROUP BY")
            if contains_agg(g):
                raise SqlError("Aggregate functions are not allowed in GROUP BY")
            self.resolve(g)
            group_exprs.append(g)

        having = None
        if q.having is not None:
            having = replace_aliases(q.having, aliases, False, self.has_column)
            if contains_win(having):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")
            self.resolve(having)

        order = []
        for oi in q.order_by:
            e = oi.expr
            if isinstance(e, Lit) and isinstance(e.value, Decimal):
                pos = int(e.value)
                if pos < 1 or pos > len(items):
                    raise SqlError("ORDER BY position %d out of range" % pos)
                e = items[pos - 1][0]
            else:
                e = replace_aliases(e, aliases, True, self.has_column)
                self.resolve(e)
            order.append((e, oi.desc, oi.nulls_first))

        aggregated = bool(group_exprs) or having is not None or \
            any(contains_agg(e) for e, _ in items) or \
            any(contains_agg(e) for e, _, _ in order)

        if aggregated:
            group_ids = set()
            for g in group_exprs:
                if isinstance(g, Col) and not g.depth:
                    group_ids.add(g.resolved)
            exprs_to_check = [e for e, _ in items] + [e for e, _, _ in order]
            if having is not None:
                exprs_to_check.append(having)
            for e in exprs_to_check:
                self.check_grouped(e, group_exprs, group_ids)

        wins = []
        seen_w = set()
        for e in [e for e, _ in items] + [e for e, _, _ in order]:
            for n in walk(e):
                if isinstance(n, Win) and id(n) not in seen_w:
                    seen_w.add(id(n))
                    wins.append(n)

        self.items = items
        self.group_exprs = group_exprs
        self.having = having
        self.order = order
        self.aggregated = aggregated
        self.wins = wins
        self.headers = [name for _, name in items]

    def correlated_probe(self):
        """Find a WHERE conjunct 'first_source_col = outer_col' usable as an index probe."""
        if not hasattr(self, "_probe"):
            self._probe = None
            q = self.q
            if q.where is not None and self.outer_refs and self.sources:
                conj = q.where.items if isinstance(q.where, Logic) and q.where.op == "AND" else [q.where]
                ncols = len(self.sources[0].table.columns)
                for c in conj:
                    if not (isinstance(c, Cmp) and c.op == "="):
                        continue
                    for a, b in ((c.left, c.right), (c.right, c.left)):
                        if isinstance(a, Col) and not a.depth and a.resolved < ncols \
                                and isinstance(b, Col) and b.depth:
                            self._probe = (a.resolved, b)
                            return self._probe
        return self._probe

    def execute(self, outer_stack):
        q = self.q
        self.outer_stack = outer_stack
        items, group_exprs, having = self.items, self.group_exprs, self.having
        order, aggregated, wins = self.order, self.aggregated, self.wins
        self.win_values = {}
        self.cur_ctx = None

        # Build joined rows
        if not self.sources:
            rows = [()]
        else:
            base = self.sources[0].table.rows
            probe = self.correlated_probe()
            if probe is not None:
                local_idx, outer_col = probe
                cache = getattr(self, "_probe_index", None)
                if cache is None or cache[0] is not base:
                    index = {}
                    for r in base:
                        v = r[local_idx]
                        if v is not None:
                            index.setdefault(join_key(v), []).append(r)
                    cache = (base, index)
                    self._probe_index = cache
                ov = self.eval(outer_col, None)
                base = [] if ov is None else cache[1].get(join_key(ov), [])
            rows = [r + (None,) * (self.width - len(r)) for r in base]
        for k, j in enumerate(q.joins):
            src = self.sources[k + 1]
            rows = self.do_join(rows, src, j)

        if q.where is not None:
            rows = [r for r in rows if truth(self.eval(q.where, r)) is True]

        # Produce evaluation contexts: (row, group)
        ctxs = []
        if aggregated:
            groups = {}
            order_keys = []
            if group_exprs:
                for r in rows:
                    key = tuple(hashable(self.eval(g, r)) for g in group_exprs)
                    if key not in groups:
                        groups[key] = []
                        order_keys.append(key)
                    groups[key].append(r)
                group_list = [groups[k] for k in order_keys]
                # Sort groups by their keys (default deterministic ordering)
                if not order:
                    keyvals = [tuple(self.eval(g, grp[0]) for g in group_exprs) for grp in group_list]
                    idxs = list(range(len(group_list)))
                    idxs.sort(key=functools.cmp_to_key(
                        lambda a, b: cmp_tuple(keyvals[a], keyvals[b], [False] * len(group_exprs), [None] * len(group_exprs))))
                    group_list = [group_list[i] for i in idxs]
            else:
                group_list = [rows]
            for grp in group_list:
                rep = grp[0] if grp else None
                if having is not None and truth(self.eval(having, rep, grp)) is not True:
                    continue
                ctxs.append((rep, grp))
        else:
            ctxs = [(r, None) for r in rows]

        if wins:
            self.compute_windows(wins, ctxs)

        # Produce output records: (values, sortkeys)
        records = []
        for ci, (r, grp) in enumerate(ctxs):
            self.cur_ctx = ci
            vals = [self.eval(e, r, grp) for e, _ in items]
            skeys = [self.eval(e, r, grp) for e, _, _ in order]
            records.append((vals, skeys))
        self.cur_ctx = None

        if q.distinct:
            seen = set()
            uniq = []
            for rec in records:
                k = tuple(hashable(v) for v in rec[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(rec)
            records = uniq

        if order:
            descs = [d for _, d, _ in order]
            nfs = [nf for _, _, nf in order]
            records.sort(key=functools.cmp_to_key(lambda a, b: cmp_tuple(a[1], b[1], descs, nfs)))

        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        records = records[start:end]

        return self.headers, [rec[0] for rec in records]

    # -- window functions ---------------------------------------------------
    def compute_windows(self, wins, ctxs):
        n = len(ctxs)
        cur = list(range(n))
        for w in wins:
            self.cur_ctx = None
            pkeys = [[self.eval(p, r, g) for p in w.partition] for r, g in ctxs]
            okeys = [[self.eval(o.expr, r, g) for o in w.order] for r, g in ctxs]
            np_ = len(w.partition)
            pdesc = [False] * np_
            pnf = [None] * np_
            odesc = [o.desc for o in w.order]
            onf = [o.nulls_first for o in w.order]

            def cmp(a, b):
                c = cmp_tuple(pkeys[a], pkeys[b], pdesc, pnf)
                if c:
                    return c
                return cmp_tuple(okeys[a], okeys[b], odesc, onf)
            if w.partition or w.order:
                cur.sort(key=functools.cmp_to_key(cmp))
            args = None
            if w.func not in RANKING and w.arg is not None:
                args = [self.eval(w.arg, r, g) for r, g in ctxs]
            result = [None] * n
            start = 0
            while start < n:
                end = start + 1
                while end < n and cmp_tuple(pkeys[cur[start]], pkeys[cur[end]], pdesc, pnf) == 0:
                    end += 1
                part = cur[start:end]
                vals = self.window_partition(w, part, okeys, odesc, onf, args)
                for idx, v in zip(part, vals):
                    result[idx] = v
                start = end
            self.win_values[id(w)] = result
        self.cur_ctx = None

    def window_partition(self, w, part, okeys, odesc, onf, args):
        m = len(part)
        # Peer groups: rows with equal ORDER BY keys.
        peer_start = [0] * m
        peer_end = [0] * m
        i = 0
        while i < m:
            j = i + 1
            while j < m and cmp_tuple(okeys[part[i]], okeys[part[j]], odesc, onf) == 0:
                j += 1
            for k in range(i, j):
                peer_start[k] = i
                peer_end[k] = j - 1
            i = j
        if w.func == "ROW_NUMBER":
            return [Decimal(k + 1) for k in range(m)]
        if w.func == "RANK":
            return [Decimal(peer_start[k] + 1) for k in range(m)]
        if w.func == "DENSE_RANK":
            out = []
            rank = 0
            for k in range(m):
                if k == 0 or peer_start[k] == k:
                    rank += 1
                out.append(Decimal(rank))
            return out

        # Aggregate window function
        if args is None:
            vals = [1] * m  # COUNT(*)
        else:
            vals = [args[idx] for idx in part]
        frame = w.frame or ("RANGE", ("UP", None), ("CUR", None))
        mode, sb, eb = frame
        bounds = [self.frame_bounds(mode, sb, eb, k, m, peer_start, peer_end, part, okeys, w)
                  for k in range(m)]
        func = w.func
        if all(lo == 0 for lo, _ in bounds):
            # Prefix aggregation for frames anchored at the partition start.
            prefix = [None] * (m + 1)
            cnt = 0
            total = Decimal(0)
            best = None
            prefix[0] = (0, total, None)
            for k in range(m):
                v = vals[k]
                if v is not None:
                    cnt += 1
                    if func in ("SUM", "AVG"):
                        total += to_num(v, func)
                    elif func in ("MIN", "MAX"):
                        if best is None:
                            best = v
                        else:
                            c = sort_cmp_values(v, best)
                            if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                                best = v
                prefix[k + 1] = (cnt, total, best)
            out = []
            for lo, hi in bounds:
                c, t, b = prefix[max(0, hi + 1)] if hi >= lo else prefix[0]
                if func == "COUNT":
                    out.append(Decimal(c))
                elif c == 0:
                    out.append(None)
                elif func == "SUM":
                    out.append(t)
                elif func == "AVG":
                    out.append(avg_of(t, c))
                else:
                    out.append(b)
            return out
        out = []
        for lo, hi in bounds:
            fv = [v for v in vals[lo:hi + 1] if v is not None] if hi >= lo else []
            r = agg_values(func, fv)
            out.append(Decimal(r) if func == "COUNT" else r)
        return out

    @staticmethod
    def frame_bounds(mode, sb, eb, k, m, peer_start, peer_end, part, okeys, w):
        def range_offset(kind, n, is_start):
            key = okeys[part[k]][0]
            if key is None:
                return peer_start[k] if is_start else peer_end[k]
            key = to_num(key, "RANGE frame")
            desc = w.order[0].desc
            # direction: PRECEDING means smaller values for ASC, larger for DESC
            sign = -1 if kind == "P" else 1
            if desc:
                sign = -sign
            target = key + sign * n
            if is_start:
                for j in range(m):
                    v = okeys[part[j]][0]
                    if v is None:
                        continue
                    v = to_num(v, "RANGE frame")
                    if (v >= target) if not desc else (v <= target):
                        return j
                return m
            last = -1
            for j in range(m):
                v = okeys[part[j]][0]
                if v is None:
                    continue
                v = to_num(v, "RANGE frame")
                if (v <= target) if not desc else (v >= target):
                    last = j
            return last

        def bound(b, is_start):
            kind, n = b
            if kind == "UP":
                return 0
            if kind == "UF":
                return m - 1
            if kind == "CUR":
                if mode == "ROWS":
                    return k
                return peer_start[k] if is_start else peer_end[k]
            if mode == "ROWS":
                off = int(n)
                return k - off if kind == "P" else k + off
            return range_offset(kind, n, is_start)

        lo = max(0, bound(sb, True))
        hi = min(m - 1, bound(eb, False))
        return lo, hi

    def check_grouped(self, e, group_exprs, group_ids):
        if isinstance(e, Agg):
            return
        if isinstance(e, Col):
            if not e.depth and e.resolved not in group_ids:
                raise SqlError("Column '%s' must appear in the GROUP BY clause or be used in an aggregate function" % e.text())
            return
        for g in group_exprs:
            if not isinstance(g, Col) and same_expr(g, e):
                return
        for c in kids(e):
            self.check_grouped(c, group_exprs, group_ids)

    def do_join(self, left_rows, src, j):
        right_rows = src.table.rows
        lo = src.offset
        hi = src.offset + len(src.table.columns)
        out = []
        right_matched = [False] * len(right_rows)
        nright = hi - lo

        def combine(l, r):
            lst = list(l)
            lst[lo:hi] = r if r is not None else (None,) * nright
            return tuple(lst)

        # Try hash join for simple equality between left and right columns
        eq = self.simple_equi(j.cond, lo, hi)
        if j.cond is None:
            for l in left_rows:
                for r in right_rows:
                    out.append(combine(l, r))
            return out
        if eq is not None:
            lidx, ridx = eq
            index = {}
            for ri, r in enumerate(right_rows):
                v = r[ridx - lo]
                if v is None:
                    continue
                index.setdefault(join_key(v), []).append(ri)
            for l in left_rows:
                v = l[lidx]
                matched = False
                if v is not None:
                    for ri in index.get(join_key(v), ()):
                        out.append(combine(l, right_rows[ri]))
                        right_matched[ri] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    out.append(combine(l, None))
        else:
            for l in left_rows:
                matched = False
                for ri, r in enumerate(right_rows):
                    c = combine(l, r)
                    if truth(self.eval(j.cond, c)) is True:
                        out.append(c)
                        right_matched[ri] = True
                        matched = True
                if not matched and j.kind in ("LEFT", "FULL"):
                    out.append(combine(l, None))
        if j.kind in ("RIGHT", "FULL"):
            if j.kind == "RIGHT":
                # Preserve right-side order: rebuild ordering by right rows
                pass
            empty = (None,) * self.width
            for ri, r in enumerate(right_rows):
                if not right_matched[ri]:
                    out.append(combine(empty, r))
        return out

    @staticmethod
    def simple_equi(cond, lo, hi):
        if isinstance(cond, Cmp) and cond.op == "=" and isinstance(cond.left, Col) \
                and isinstance(cond.right, Col) and not cond.left.depth and not cond.right.depth:
            a, b = cond.left.resolved, cond.right.resolved
            a_in = lo <= a < hi
            b_in = lo <= b < hi
            if a_in and not b_in and b < lo:
                return b, a
            if b_in and not a_in and a < lo:
                return a, b
        return None


def to_num(v, func):
    if isinstance(v, bool):
        return Decimal(int(v))
    if isinstance(v, str):
        n = parse_number(v)
        if n is None:
            raise SqlError("%s requires numeric values, got %r" % (func, v))
        return n
    return v


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt_value(a) + fmt_value(b)
    a = to_num(a, "Operator '%s'" % op)
    b = to_num(b, "Operator '%s'" % op)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        return None
    if op == "%":
        return a % b
    import decimal
    with decimal.localcontext() as ctx:
        ctx.prec = 15
        return (Decimal(a) / Decimal(b)).normalize()


def call_func(name, args):
    def need(n):
        if len(args) != n:
            raise SqlError("%s expects %d argument(s), got %d" % (name, n, len(args)))
    if name in ("COALESCE", "IFNULL"):
        for a in args:
            if a is not None:
                return a
        return None
    if name == "NULLIF":
        need(2)
        if args[0] is not None and args[1] is not None and compare_values(args[0], args[1]) == 0:
            return None
        return args[0]
    if name == "ROUND":
        if len(args) not in (1, 2):
            raise SqlError("ROUND expects 1 or 2 arguments")
        if args[0] is None or (len(args) == 2 and args[1] is None):
            return None
        v = to_num(args[0], name)
        nd = int(to_num(args[1], name)) if len(args) == 2 else 0
        import decimal
        q = Decimal(1).scaleb(-nd)
        return v.quantize(q, rounding=decimal.ROUND_HALF_UP)
    need(1)
    v = args[0]
    if v is None:
        return None
    if name == "ABS":
        return abs(to_num(v, name))
    s = fmt_value(v)
    if name == "UPPER":
        return s.upper()
    if name == "LOWER":
        return s.lower()
    if name == "LENGTH":
        return Decimal(len(s))
    if name == "TRIM":
        return s.strip()
    if name == "LTRIM":
        return s.lstrip()
    if name == "RTRIM":
        return s.rstrip()
    raise SqlError("Unknown function %s" % name)


def avg_of(total, count):
    import decimal
    with decimal.localcontext() as ctx:
        ctx.prec = 15
        return (Decimal(total) / Decimal(count)).normalize()


def agg_values(func, vals):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = Decimal(0)
        for v in vals:
            total += to_num(v, func)
        if func == "AVG":
            return avg_of(total, len(vals))
        return total
    best = vals[0]
    for v in vals[1:]:
        c = sort_cmp_values(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


def join_key(v):
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, (Decimal, int)):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    n = parse_number(v)
    if n is not None:
        return ("n", n.normalize())
    return ("s", v)


def hashable(v):
    if isinstance(v, Decimal):
        return ("n", v.normalize())
    if isinstance(v, bool):
        return ("b", v)
    if isinstance(v, int):
        return ("n", Decimal(v).normalize())
    return ("s", v)


def same_expr(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, Col):
        return a.resolved == b.resolved
    return a.text() == b.text()


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (Decimal, int)):
        return v != 0
    if isinstance(v, str):
        low = v.strip().lower()
        if low in ("true", "t", "1", "yes"):
            return True
        if low in ("false", "f", "0", "no"):
            return False
    raise SqlError("Cannot interpret %r as boolean" % (v,))


def sort_cmp_values(a, b):
    try:
        a2, b2 = coerce_pair(a, b)
        if type_rank(a2) == type_rank(b2):
            return (a2 > b2) - (a2 < b2)
    except TypeError:
        pass
    return sort_cmp(a, b)


def cmp_tuple(ka, kb, descs, nulls_first):
    for a, b, desc, nf in zip(ka, kb, descs, nulls_first):
        if a is None and b is None:
            continue
        if nf is None:
            nf = False  # NULLs last by default
        if a is None:
            return -1 if nf else 1
        if b is None:
            return 1 if nf else -1
        c = sort_cmp_values(a, b)
        if c != 0:
            return -c if desc else c
    return 0


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def to_markdown(headers, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    str_rows = [[esc("NULL" if fmt_value(v) is None else fmt_value(v)) for v in r] for r in rows]
    hdrs = [esc(h) for h in headers]
    widths = [max(1, len(h)) for h in hdrs]
    for r in str_rows:
        for i, s in enumerate(r):
            widths[i] = max(widths[i], len(s))
    lines = []
    lines.append("| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdrs)) + " |")
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in str_rows:
        lines.append("| " + " | ".join(s.ljust(widths[i]) for i, s in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def parse_sharded(specs):
    import glob as globmod
    result = {}
    for spec in specs:
        if "=" not in spec:
            raise SqlError("Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise SqlError("Invalid --sharded value '%s': expected <table_name>=<glob path>" % spec)
        files = []
        for path in sorted(globmod.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_name(os.path.basename(path))
            if info is None:
                raise SqlError("Unsupported shard file format '%s'" % path)
            _, fmt, comp = info
            files.append((path, fmt, comp))
        if any(k.lower() == name.lower() for k in result):
            raise SqlError("Duplicate --sharded table name '%s'" % name)
        result[name] = files
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing CSV files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="<table_name>=<glob path>; may be given multiple times")
    args = ap.parse_args(argv)

    try:
        if not os.path.isdir(args.data):
            raise SqlError("Data directory '%s' does not exist" % args.data)
        sharded = parse_sharded(args.sharded)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise SqlError("Empty query")
        query = Parser(sql).parse()
        ctx = Ctx(args.data, sharded)
        headers, rows = make_plan(query, ctx, None, None).execute([])
        print(to_markdown(headers, rows))
        if args.out:
            try:
                write_csv(args.out, headers, rows)
            except OSError as e:
                raise SqlError("Cannot write output '%s': %s" % (args.out, e))
    except SqlError as e:
        print("Error: %s" % e, file=sys.stderr)
        return e.exit_code
    return 0


if __name__ == "__main__":
    code = main()
    if "pyarrow" in sys.modules:
        # pyarrow's native thread pools can hang during interpreter teardown;
        # all output is flushed, so exit immediately.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    sys.exit(code)
