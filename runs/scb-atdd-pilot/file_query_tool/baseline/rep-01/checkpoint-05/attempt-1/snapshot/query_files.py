#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV/TSV/JSON/JSONL/Parquet files."""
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
import zlib
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


class CodedError(QueryError):
    """Error belonging to a named group with a dedicated exit code."""
    group = "ERROR"
    code = 1

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


class WindowError(CodedError):
    """Errors related to window functions (exit code 3)."""
    group = "WINDOW_ERROR"
    code = 3


class CteError(CodedError):
    """Errors related to common table expressions (exit code 4)."""
    group = "CTE_ERROR"
    code = 4


class SubqueryError(CodedError):
    """Errors related to subqueries (exit code 5)."""
    group = "SUBQUERY_ERROR"
    code = 5


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 2000000


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN", "BETWEEN",
    "NULLS", "FIRST", "LAST", "TRUE", "FALSE",
    "WITH", "UNION", "INTERSECT", "EXCEPT", "ALL", "EXISTS", "CASE", "WHEN", "THEN",
    "ELSE", "END", "CROSS",
}
SCALAR_FUNCS = {"COALESCE", "NULLIF", "ABS", "ROUND", "UPPER", "LOWER", "LENGTH"}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


class Token:
    __slots__ = ("kind", "value", "pos", "end")

    def __init__(self, kind, value, pos, end):
        self.kind = kind  # KW, IDENT, QIDENT, STRING, NUMBER, OP, EOF
        self.value = value
        self.pos = pos
        self.end = end

    def __repr__(self):
        return "Token(%s,%r)" % (self.kind, self.value)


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
            tokens.append(Token("STRING", "".join(buf), start, i))
            continue
        if c in '"`[':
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
            tokens.append(Token("QIDENT", "".join(buf), start, i))
            continue
        if c.isdigit():
            m = re.match(r"\d+(\.\d+)?", sql[i:])
            i += m.end()
            tokens.append(Token("NUMBER", m.group(0), start, i))
            continue
        if c.isalpha() or c == "_":
            m = re.match(r"[A-Za-z_][A-Za-z0-9_$]*", sql[i:])
            word = m.group(0)
            i += m.end()
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), start, i))
            else:
                tokens.append(Token("IDENT", word, start, i))
            continue
        two = sql[i:i + 2]
        if two in ("<=", ">=", "!=", "<>", "==", "||"):
            tokens.append(Token("OP", {"<>": "!=", "==": "="}.get(two, two), start, i + 2))
            i += 2
            continue
        if c in "=<>(),.*;-+/%":
            tokens.append(Token("OP", c, start, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class ColRef:
    def __init__(self, parts):
        self.parts = parts  # list of name parts, last is column
        self.index = None   # resolved index into joined row
        self.frame = None   # outer Frame for correlated references
        self.name = parts[-1]


class Literal:
    def __init__(self, value):
        self.value = value


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Neg:
    def __init__(self, expr):
        self.expr = expr


class Case:
    def __init__(self, operand, whens, else_):
        self.operand, self.whens, self.else_ = operand, whens, else_


class Func:
    def __init__(self, name, args):
        self.name, self.args = name, args


class SubqueryNode:
    """Base for expression subqueries; runtime binding attributes set on resolve."""

    def __init__(self, stmt):
        self.stmt = stmt
        self.bind = None
        self.cache = None


class ScalarSub(SubqueryNode):
    pass


class Exists(SubqueryNode):
    pass


class InSubquery(SubqueryNode):
    def __init__(self, expr, stmt, negate):
        SubqueryNode.__init__(self, stmt)
        self.expr, self.negate = expr, negate


class Quantified(SubqueryNode):
    def __init__(self, op, left, quant, stmt):
        SubqueryNode.__init__(self, stmt)
        self.op, self.left, self.quant = op, left, quant


class Agg:
    def __init__(self, func, arg, distinct=False, filter_=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg    # None means '*'
        self.distinct = distinct
        self.filter = filter_
        self.slot = None


class WindowSpec:
    def __init__(self, partition, order, frame):
        self.partition = partition  # list of exprs
        self.order = order          # list of OrderItem
        self.frame = frame          # None or (mode, (start_kind, n), (end_kind, n))


class WindowFunc:
    def __init__(self, func, arg, distinct, spec, filter_=None):
        self.func = func
        self.arg = arg   # None for COUNT(*) / ranking
        self.distinct = distinct
        self.spec = spec
        self.filter = filter_
        self.slot = None


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Logical:
    def __init__(self, op, items):
        self.op, self.items = op, items  # AND / OR


class Not:
    def __init__(self, expr):
        self.expr = expr


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class InList:
    def __init__(self, expr, items, negate):
        self.expr, self.items, self.negate = expr, items, negate


class Between:
    def __init__(self, expr, low, high, negate):
        self.expr, self.low, self.high, self.negate = expr, low, high, negate


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class DerivedRef:
    def __init__(self, stmt, alias, columns=None):
        self.stmt, self.alias, self.columns = stmt, alias, columns
        self.name = alias


class Join:
    def __init__(self, kind, table, cond):
        self.kind, self.table, self.cond = kind, table, cond


class OrderItem:
    def __init__(self, expr, desc, nulls):
        self.expr, self.desc, self.nulls = expr, desc, nulls


class Query:
    def __init__(self):
        self.order_by = []
        self.limit = None
        self.offset = None


class SetOp:
    def __init__(self, parts, ops, part_refs):
        self.parts, self.ops, self.part_refs = parts, ops, part_refs
        self.order_by = []
        self.limit = None
        self.offset = None


class CteDef:
    def __init__(self, name, columns, stmt, refs):
        self.name, self.columns, self.stmt, self.refs = name, columns, stmt, refs


class WithQuery:
    def __init__(self, recursive, ctes, body):
        self.recursive, self.ctes, self.body = recursive, ctes, body


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def is_kw(self, *kws):
        return self.cur.kind == "KW" and self.cur.value in kws

    def is_op(self, *ops):
        return self.cur.kind == "OP" and self.cur.value in ops

    def accept_kw(self, *kws):
        if self.is_kw(*kws):
            return self.advance()
        return None

    def accept_op(self, *ops):
        if self.is_op(*ops):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            raise QueryError("Expected %s near %s" % (kw, self.describe()))
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            raise QueryError("Expected '%s' near %s" % (op, self.describe()))
        return self.advance()

    def describe(self):
        t = self.cur
        if t.kind == "EOF":
            return "end of query"
        return repr(self.sql[t.pos:t.end])

    def ident(self):
        t = self.cur
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        raise QueryError("Expected identifier near %s" % self.describe())

    # -- query ------------------------------------------------------------
    def parse(self):
        self.ref_stack = []        # sets collecting referenced table names
        self.sub_depth = 0         # nesting depth of subqueries
        self.inner_aliases = set() # aliases defined inside subqueries
        self.derived_aliases = set()
        self.cte_names = set()
        self.has_with = False
        stmt = self.statement()
        while self.accept_op(";"):
            pass
        if self.cur.kind != "EOF":
            raise QueryError("Unexpected token near %s" % self.describe())
        return stmt

    def at_statement(self):
        if self.is_kw("SELECT", "WITH"):
            return True
        # parenthesised statement: ( SELECT / ( ( SELECT ...
        j = self.i
        while self.toks[j].kind == "OP" and self.toks[j].value == "(":
            j += 1
        return j > self.i and self.toks[j].kind == "KW" and self.toks[j].value in ("SELECT", "WITH")

    def statement(self):
        if self.is_kw("WITH"):
            return self.with_query()
        return self.set_expr()

    def sub_statement(self):
        """Parse '(' statement ')' for a subquery; returns the statement."""
        self.expect_op("(")
        self.sub_depth += 1
        try:
            stmt = self.statement()
        finally:
            self.sub_depth -= 1
        self.expect_op(")")
        return stmt

    def with_query(self):
        self.advance()  # WITH
        self.has_with = True
        recursive = False
        if self.is_word("RECURSIVE"):
            self.advance()
            recursive = True
        ctes = []
        seen = set()
        while True:
            try:
                name = self.ident()
                cols = None
                if self.accept_op("("):
                    cols = [self.ident()]
                    while self.accept_op(","):
                        cols.append(self.ident())
                    self.expect_op(")")
                self.expect_kw("AS")
                if not self.is_op("("):
                    raise QueryError("Expected '(' after AS in CTE %s near %s"
                                     % (name, self.describe()))
            except CodedError:
                raise
            except QueryError as e:
                raise CteError("INVALID_CTE_SYNTAX", str(e))
            if name.lower() in seen:
                raise CteError("INVALID_CTE_SYNTAX", "CTE name %s specified more than once" % name)
            if cols is not None and len(set(c.lower() for c in cols)) != len(cols):
                raise CteError("INVALID_CTE_SYNTAX", "Duplicate column name in CTE %s" % name)
            seen.add(name.lower())
            self.cte_names.add(name.lower())
            refs = set()
            self.ref_stack.append(refs)
            try:
                self.advance()  # (
                self.sub_depth += 1
                body = self.statement()
                self.sub_depth -= 1
                self.expect_op(")")
            except CodedError:
                raise
            except QueryError as e:
                raise CteError("INVALID_CTE_SYNTAX", "In CTE %s: %s" % (name, e))
            finally:
                self.ref_stack.pop()
            ctes.append(CteDef(name, cols, body, refs))
            if not self.accept_op(","):
                break
        if not self.at_statement():
            raise CteError("INVALID_CTE_SYNTAX",
                           "Expected SELECT after WITH clause near %s" % self.describe())
        body = self.statement()
        return WithQuery(recursive, ctes, body)

    def set_part(self):
        refs = set()
        self.ref_stack.append(refs)
        try:
            if self.is_op("(") and self.at_statement():
                return self.sub_statement_plain(), refs
            return self.select_core(), refs
        finally:
            self.ref_stack.pop()

    def sub_statement_plain(self):
        self.expect_op("(")
        stmt = self.statement()
        self.expect_op(")")
        return stmt

    def set_expr(self):
        part, refs = self.set_part()
        parts, ops, part_refs = [part], [], [refs]
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value
            if self.accept_kw("ALL"):
                op += " ALL"
            else:
                self.accept_kw("DISTINCT")
            part, refs = self.set_part()
            parts.append(part)
            ops.append(op)
            part_refs.append(refs)
        order_by = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order_by.append(self.order_item())
            while self.accept_op(","):
                order_by.append(self.order_item())
        limit = offset = None
        for _ in range(2):
            if limit is None and self.accept_kw("LIMIT"):
                limit = self.nonneg_int("LIMIT")
            elif offset is None and self.accept_kw("OFFSET"):
                offset = self.nonneg_int("OFFSET")
        if len(parts) == 1 and isinstance(parts[0], Query) and not parts[0].order_by \
                and parts[0].limit is None and parts[0].offset is None:
            q = parts[0]
        else:
            q = SetOp(parts, ops, part_refs)
        if order_by:
            q.order_by = order_by
        if limit is not None:
            q.limit = limit
        if offset is not None:
            q.offset = offset
        return q

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        q.distinct = bool(self.accept_kw("DISTINCT"))
        if not q.distinct:
            self.accept_kw("ALL")
        q.select = self.select_list()
        q.table = None
        q.joins = []
        if self.accept_kw("FROM"):
            q.table = self.table_ref()
            while True:
                if self.accept_op(","):
                    q.joins.append(Join("CROSS", self.table_ref(), None))
                    continue
                if self.is_kw("CROSS"):
                    self.advance()
                    self.expect_kw("JOIN")
                    q.joins.append(Join("CROSS", self.table_ref(), None))
                    continue
                if not self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
                    break
                kind = "INNER"
                if self.is_kw("JOIN"):
                    self.advance()
                else:
                    kind = self.advance().value
                    if kind != "INNER":
                        self.accept_kw("OUTER")
                    self.expect_kw("JOIN")
                table = self.table_ref()
                self.expect_kw("ON")
                cond = self.bool_expr()
                q.joins.append(Join(kind, table, cond))
        q.where = None
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        q.group_by = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.operand())
            while self.accept_op(","):
                q.group_by.append(self.operand())
        q.having = None
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        return q

    def nonneg_int(self, what):
        t = self.cur
        if t.kind != "NUMBER" or "." in t.value:
            raise QueryError("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        start = self.cur.pos
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None, "*")
        # qualifier.*
        if self.cur.kind in ("IDENT", "QIDENT"):
            j = self.i
            parts = []
            while self.toks[j].kind in ("IDENT", "QIDENT") and \
                    self.toks[j + 1].kind == "OP" and self.toks[j + 1].value == ".":
                parts.append(self.toks[j].value)
                j += 2
            if parts and self.toks[j].kind == "OP" and self.toks[j].value == "*":
                self.i = j + 1
                return SelectItem(Star(".".join(parts)), None, self.sql[start:self.toks[j].end])
        expr = self.operand()
        end = self.toks[self.i - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind == "STRING":
                alias = self.advance().value
            else:
                alias = self.ident()
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        return SelectItem(expr, alias, text)

    def table_alias(self):
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.cur.kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        if alias is not None and self.sub_depth > 0:
            self.inner_aliases.add(alias.lower())
        return alias

    def table_ref(self):
        if self.is_op("("):
            if not self.at_statement():
                raise QueryError("Expected subquery near %s" % self.describe())
            stmt = self.sub_statement()
            alias = self.table_alias()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Subquery in FROM must have an alias")
            cols = None
            if self.accept_op("("):
                cols = [self.ident()]
                while self.accept_op(","):
                    cols.append(self.ident())
                self.expect_op(")")
            self.derived_aliases.add(alias.lower())
            return DerivedRef(stmt, alias, cols)
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        name = ".".join(parts)
        for s in self.ref_stack:
            s.add(name.lower())
        alias = self.table_alias()
        return TableRef(name, alias)

    def is_word(self, *words, k=0):
        t = self.peek(k) if k else self.cur
        return t.kind == "IDENT" and t.value.upper() in words

    def at_over(self):
        if self.is_word("OVER"):
            nxt = self.peek()
            if nxt.kind == "OP" and nxt.value == "(":
                return True
            if nxt.kind in ("IDENT", "QIDENT"):
                raise WindowError("INVALID_WINDOW_SPEC", "Named windows are not supported")
        return False

    def window_spec(self):
        self.advance()  # OVER
        self.advance()  # (
        try:
            partition = []
            order = []
            if self.is_word("PARTITION"):
                self.advance()
                self.expect_kw("BY")
                partition.append(self.operand())
                while self.accept_op(","):
                    partition.append(self.operand())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.order_item())
                while self.accept_op(","):
                    order.append(self.order_item())
            frame = None
            if self.is_word("ROWS", "RANGE"):
                frame = self.frame_clause()
            if not self.is_op(")"):
                raise QueryError("Unexpected token in window specification near %s"
                                 % self.describe())
            self.advance()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in partition + [o.expr for o in order]:
            if has_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed in a window specification")
        return WindowSpec(partition, order, frame)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return ("UNBOUNDED_PRECEDING", None)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("UNBOUNDED_FOLLOWING", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.advance()
            return ("CURRENT", None)
        neg = False
        if self.is_op("-") and self.peek().kind == "NUMBER":
            self.advance()
            neg = True
        if self.cur.kind == "NUMBER":
            v = parse_number_literal(self.advance().value)
            if neg:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            if self.is_word("PRECEDING"):
                self.advance()
                return ("PRECEDING", v)
            if self.is_word("FOLLOWING"):
                self.advance()
                return ("FOLLOWING", v)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound near %s" % self.describe())

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause near %s"
                                  % self.describe())
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CURRENT", None)
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame starting from %s cannot end with %s"
                              % (start[0].replace("_", " "), end[0].replace("_", " ")))
        if mode == "ROWS":
            for b in (start, end):
                if b[1] is not None and not isinstance(b[1], int):
                    raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
        return (mode, start, end)

    def order_item(self):
        expr = self.operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        nulls = None
        if self.accept_kw("NULLS"):
            if self.accept_kw("FIRST"):
                nulls = "FIRST"
            else:
                self.expect_kw("LAST")
                nulls = "LAST"
        return OrderItem(expr, desc, nulls)

    # -- boolean expressions ---------------------------------------------
    def bool_expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Logical("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else Logical("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        # Parenthesised boolean expression?
        if self.is_op("("):
            save = self.i
            self.advance()
            try:
                inner = self.bool_expr()
                self.expect_op(")")
            except QueryError:
                self.i = save
            else:
                if not self._at_comparison():
                    return inner
                self.i = save
        left = self.operand()
        if self.cur.kind == "OP" and self.cur.value in ("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            if (self.is_kw("ALL") or self.is_word("ANY", "SOME")) and \
                    self.peek().kind == "OP" and self.peek().value == "(":
                quant = self.advance().value.upper()
                if quant == "SOME":
                    quant = "ANY"
                self.i_check_subquery()
                return Quantified(op, left, quant, self.sub_statement())
            right = self.operand()
            return Compare(op, left, right)
        negate = False
        if self.is_kw("NOT") and self.peek().kind == "KW" and self.peek().value in ("LIKE", "IN", "BETWEEN"):
            self.advance()
            negate = True
        if self.accept_kw("LIKE"):
            return Like(left, self.operand(), negate)
        if self.accept_kw("IN"):
            if self.is_op("(") and self.peek().kind == "KW" and \
                    self.peek().value in ("SELECT", "WITH"):
                return InSubquery(left, self.sub_statement(), negate)
            self.expect_op("(")
            items = [self.operand()]
            while self.accept_op(","):
                items.append(self.operand())
            self.expect_op(")")
            return InList(left, items, negate)
        if self.accept_kw("BETWEEN"):
            low = self.operand()
            self.expect_kw("AND")
            high = self.operand()
            return Between(left, low, high, negate)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        if isinstance(left, ColRef) and self.cur.kind not in ("EOF",) and \
                not self.is_op(")", ",", ";") and not self.is_kw(
                    "AND", "OR", "THEN", "GROUP", "ORDER", "HAVING", "LIMIT", "OFFSET",
                    "UNION", "INTERSECT", "EXCEPT", "INNER", "LEFT", "RIGHT", "FULL", "JOIN",
                    "CROSS", "WHERE", "ELSE", "END", "WHEN"):
            raise QueryError("Expected comparison near %s" % self.describe())
        return left

    def i_check_subquery(self):
        if not (self.peek().kind == "KW" and self.peek().value in ("SELECT", "WITH")):
            raise QueryError("Expected subquery near %s" % self.describe())

    def _at_comparison(self):
        t = self.cur
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">=",
                                          "+", "-", "*", "/", "%", "||"):
            return True
        return t.kind == "KW" and t.value in ("LIKE", "IN", "BETWEEN", "IS") or \
            (t.kind == "KW" and t.value == "NOT" and self.peek().kind == "KW"
             and self.peek().value in ("LIKE", "IN", "BETWEEN"))

    # -- operands ---------------------------------------------------------
    def operand(self):
        left = self.additive()
        while self.is_op("||"):
            self.advance()
            left = BinOp("||", left, self.additive())
        return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        t = self.cur
        if t.kind == "OP" and t.value in ("-", "+") and self.peek().kind == "NUMBER":
            self.advance()
            num = self.advance().value
            v = parse_number_literal(num)
            return Literal(-v if t.value == "-" else v)
        if t.kind == "OP" and t.value in ("-", "+"):
            self.advance()
            e = self.unary()
            return Neg(e) if t.value == "-" else e
        return self.primary()

    def case_expr(self):
        self.advance()  # CASE
        operand = None
        if not self.is_kw("WHEN"):
            operand = self.operand()
        whens = []
        while self.accept_kw("WHEN"):
            cond = self.operand() if operand is not None else self.bool_expr()
            self.expect_kw("THEN")
            whens.append((cond, self.operand()))
        if not whens:
            raise QueryError("CASE requires at least one WHEN near %s" % self.describe())
        else_ = None
        if self.accept_kw("ELSE"):
            else_ = self.operand()
        self.expect_kw("END")
        return Case(operand, whens, else_)

    def primary(self):
        t = self.cur
        if t.kind == "OP" and t.value == "(":
            if self.peek().kind == "KW" and self.peek().value in ("SELECT", "WITH"):
                return ScalarSub(self.sub_statement())
            self.advance()
            e = self.operand()
            self.expect_op(")")
            return e
        if t.kind == "KW" and t.value == "EXISTS":
            self.advance()
            if not self.is_op("("):
                raise QueryError("Expected '(' after EXISTS near %s" % self.describe())
            self.i_check_subquery()
            return Exists(self.sub_statement())
        if t.kind == "KW" and t.value == "CASE":
            return self.case_expr()
        if t.kind == "IDENT" and t.value.upper() in SCALAR_FUNCS and \
                self.peek().kind == "OP" and self.peek().value == "(":
            name = t.value.upper()
            self.advance()
            self.advance()
            args = []
            if not self.is_op(")"):
                args.append(self.operand())
                while self.accept_op(","):
                    args.append(self.operand())
            self.expect_op(")")
            nargs = {"COALESCE": (1, 99), "NULLIF": (2, 2), "ABS": (1, 1), "ROUND": (1, 2),
                     "UPPER": (1, 1), "LOWER": (1, 1), "LENGTH": (1, 1)}[name]
            if not nargs[0] <= len(args) <= nargs[1]:
                raise QueryError("Wrong number of arguments for %s" % name)
            return Func(name, args)
        if t.kind == "STRING":
            self.advance()
            return Literal(t.value)
        if t.kind == "NUMBER":
            self.advance()
            return Literal(parse_number_literal(t.value))
        if t.kind == "KW" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Literal(t.value == "TRUE")
        if t.kind == "IDENT" and t.value.upper() in AGGREGATES and \
                self.peek().kind == "OP" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.is_op("*"):
                if func != "COUNT" or distinct:
                    raise QueryError("%s(*) is not allowed" % func)
                self.advance()
                arg = None
            else:
                arg = self.operand()
            self.expect_op(")")
            filt = None
            if self.is_word("FILTER") and self.peek().kind == "OP" and self.peek().value == "(":
                self.advance()
                self.advance()
                self.expect_kw("WHERE")
                filt = self.bool_expr()
                self.expect_op(")")
                if has_window(filt):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions are not allowed in FILTER")
                if has_agg(filt):
                    raise QueryError("Aggregate functions are not allowed in FILTER")
            if self.at_over():
                if arg is not None and has_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested")
                return WindowFunc(func, arg, distinct, self.window_spec(), filt)
            if arg is not None and has_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "Window functions are not allowed inside aggregate functions")
            return Agg(func, arg, distinct, filt)
        if t.kind == "IDENT" and t.value.upper() in RANKING and \
                self.peek().kind == "OP" and self.peek().value == "(":
            func = t.value.upper()
            self.advance()
            self.advance()
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", "%s() takes no arguments" % func)
            self.advance()
            if not self.at_over():
                raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
            return WindowFunc(func, None, False, self.window_spec())
        if t.kind == "IDENT" and t.value.upper() == "OVER":
            raise WindowError("INVALID_WINDOW_SPEC", "OVER must follow a window function")
        if t.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "(":
            raise QueryError("Unsupported function %s" % t.value)
        if t.kind in ("IDENT", "QIDENT"):
            parts = [self.ident()]
            while self.is_op(".") and self.peek().kind in ("IDENT", "QIDENT"):
                self.advance()
                parts.append(self.ident())
            return ColRef(parts)
        raise QueryError("Unexpected token near %s" % self.describe())


def parse_number_literal(s):
    if "." in s:
        return Decimal(s)
    return int(s)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


FORMAT_EXTS = {".csv": "csv", ".tsv": "tsv", ".json": "json", ".jsonl": "jsonl",
               ".ndjson": "jsonl", ".parquet": "parquet", ".pq": "parquet"}
COMPRESSION_EXTS = {".gz": "gz", ".gzip": "gz", ".bz2": "bz2"}


def classify_file(filename):
    """Return (base_name, format, compression) or None if unsupported."""
    stem = filename
    comp = None
    low = stem.lower()
    for ext, c in COMPRESSION_EXTS.items():
        if low.endswith(ext):
            comp = c
            stem = stem[:-len(ext)]
            low = stem.lower()
            break
    for ext, fmt in FORMAT_EXTS.items():
        if low.endswith(ext) and len(stem) > len(ext):
            return stem[:-len(ext)], fmt, comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = classify_file(f)
            if info is None:
                continue
            base, fmt, comp = info
            path = os.path.join(root, f)
            rel_dir = os.path.relpath(root, data_dir)
            parts = [] if rel_dir in (".", "") else rel_dir.split(os.sep)
            parts.append(base)
            name = ".".join(p.replace(".", "_") for p in parts)
            entry = tables.setdefault(name.lower(), (name, []))
            entry[1].append((path, fmt, comp))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def read_text(path, comp):
    with open_binary(path, comp) as fh:
        data = fh.read()
    return data.decode("utf-8-sig")


def read_delimited(path, comp, delim):
    """Return (header, raw rows of strings-or-None)."""
    kind = "TSV" if delim == "\t" else "CSV"
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    for row in reader:
        if row and any(c.strip() for c in row):
            header = row
            break
    if header is None:
        raise QueryError("Invalid %s file (missing header): %s" % (kind, path))
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise QueryError("Invalid %s file (empty column name in header): %s" % (kind, path))
    raw = []
    width = len(header)
    for row in reader:
        if not row or (len(row) == 1 and row[0].strip() == "" and width > 1):
            continue
        if len(row) < width:
            row = row + [""] * (width - len(row))
        elif len(row) > width:
            raise QueryError("Invalid %s file (row has too many fields): %s" % (kind, path))
        raw.append(row)
    return header, raw


def scalar_to_text(v):
    """Convert a typed value (JSON/Parquet) to its raw text form (None stays None)."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else repr(v)
        return repr(v)
    if isinstance(v, (int, Decimal)):
        return fmt_value(v) if isinstance(v, Decimal) else str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON file (expected objects): %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[scalar_to_text(rec.get(k)) for k in header] for rec in records]
    return header, raw


def read_json(path, comp):
    text = read_text(path, comp)
    try:
        data = json.loads(text, parse_float=Decimal)
    except ValueError:
        # maybe JSON lines
        return read_jsonl_text(text, path)
    if isinstance(data, list):
        return records_to_table(data, path)
    if isinstance(data, dict):
        vals = list(data.values())
        if vals and all(isinstance(v, list) for v in vals):
            # column oriented: {"col": [v1, v2, ...]}
            header = [str(k) for k in data]
            n = max(len(v) for v in vals)
            raw = []
            for i in range(n):
                raw.append([scalar_to_text(v[i]) if i < len(v) else None for v in vals])
            return header, raw
        if vals and all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {"col": {"0": v, "1": v}}
            header = [str(k) for k in data]
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            raw = [[scalar_to_text(v.get(i)) for v in vals] for i in index]
            return header, raw
        if not vals:
            raise QueryError("Invalid JSON file (no columns): %s" % path)
        # single record
        return records_to_table([data], path)
    raise QueryError("Invalid JSON file: %s" % path)


def read_jsonl_text(text, path):
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError as e:
            raise QueryError("Invalid JSON at line %d of %s: %s" % (ln, path, e))
    return records_to_table(records, path)


def read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
        import pyarrow as pa
        table = pq.read_table(pa.BufferReader(data))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Cannot read Parquet file %s: %s" % (path, e))
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    raw = [[scalar_to_text(c[r]) for c in cols] for r in range(table.num_rows)]
    return header, raw


def read_file(path, fmt, comp):
    try:
        if fmt == "csv":
            return read_delimited(path, comp, ",")
        if fmt == "tsv":
            return read_delimited(path, comp, "\t")
        if fmt == "json":
            return read_json(path, comp)
        if fmt == "jsonl":
            return read_jsonl_text(read_text(path, comp), path)
        if fmt == "parquet":
            return read_parquet(path, comp)
    except (OSError, EOFError, UnicodeDecodeError, csv.Error, zlib.error) as e:
        raise QueryError("Cannot read %s: %s" % (path, e))
    raise QueryError("Unsupported file format: %s" % path)


def is_blank_file(path, comp):
    try:
        with open_binary(path, comp) as fh:
            data = fh.read()
    except (OSError, EOFError, zlib.error):
        return False
    return data.decode("utf-8-sig", "replace").strip() == ""


def load_table(name, files, sharded=False):
    header = None
    first_path = None
    raw = []
    for path, fmt, comp in files:
        if sharded and is_blank_file(path, comp):
            continue
        h, r = read_file(path, fmt, comp)
        if header is None:
            header, first_path = h, path
        elif h != header:
            if sharded and len(h) == len(header) and set(h) == set(header) \
                    and len(set(h)) == len(h):
                idx = [h.index(c) for c in header]
                r = [[row[i] for i in idx] for row in r]
            else:
                raise QueryError("Files for table %s have different columns: %s [%s] vs %s [%s]"
                                 % (name, first_path, ", ".join(header), path, ", ".join(h)))
        raw.extend(r)
    if sharded and header is None:
        return Table(name, [], [])
    if not header:
        raise QueryError("Table %s has no columns" % name)
    # infer column types
    ncols = len(header)
    kinds = []
    for c in range(ncols):
        kind = "int"
        seen = False
        for r in raw:
            v = r[c]
            if v is None:
                continue
            v = v.strip()
            if v == "":
                continue
            seen = True
            if kind == "int" and not INT_RE.match(v):
                kind = "num"
            if kind == "num" and not NUM_RE.match(v):
                kind = "str"
                break
        kinds.append(kind if seen else "str")
    rows = []
    for r in raw:
        out = []
        for c in range(ncols):
            v = r[c]
            s = v.strip() if v is not None else ""
            if s == "":
                out.append(None)
            elif kinds[c] == "int":
                out.append(int(s))
            elif kinds[c] == "num":
                out.append(Decimal(s))
            else:
                out.append(v)
        rows.append(tuple(out))
    return Table(name, header, rows)


# ---------------------------------------------------------------------------
# Value semantics
# ---------------------------------------------------------------------------

def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if NUM_RE.match(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def compare(a, b):
    """Return -1/0/1 or None if either is NULL."""
    if a is None or b is None:
        return None
    if isinstance(a, bool) or isinstance(b, bool):
        a, b = (int(a) if isinstance(a, bool) else a), (int(b) if isinstance(b, bool) else b)
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
    sa, sb = fmt_value(a), fmt_value(b)
    return (sa > sb) - (sa < sb)


def join_key(v):
    if v is None:
        return None
    if is_num(v):
        return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v))
    n = to_num(v)
    if n is not None:
        return ("n", Decimal(n).normalize())
    return ("s", v)


def sort_key(v):
    if is_num(v):
        return (0, Decimal(v), "")
    if isinstance(v, bool):
        return (0, Decimal(int(v)), "")
    return (1, Decimal(0), str(v))


def like_to_regex(pattern):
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def fmt_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Scope:
    """Describes the columns of the joined row."""

    def __init__(self):
        self.sources = []  # (names set, table, offset)
        self.width = 0

    def add(self, table, ref):
        names = set()
        if ref.alias:
            names.add(ref.alias.lower())
        else:
            names.add(ref.name.lower())
            names.add(ref.name.split(".")[-1].lower())
        for s in self.sources:
            if s[0] & names and ref.alias:
                raise QueryError("Duplicate table alias %s" % ref.alias)
        self.sources.append((names, table, self.width))
        self.width += len(table.columns)

    def resolve_opt(self, col):
        """Return the column index, or None if not found here (raises if ambiguous)."""
        cname = col.parts[-1].lower()
        qual = ".".join(col.parts[:-1]).lower() if len(col.parts) > 1 else None
        matches = []
        for names, table, off in self.sources:
            if qual is not None and qual not in names:
                continue
            for i, c in enumerate(table.columns):
                if c.lower() == cname:
                    matches.append(off + i)
        if not matches:
            return None
        if len(set(matches)) > 1:
            raise QueryError("Ambiguous column reference: %s" % ".".join(col.parts))
        return matches[0]

    def has_qualifier(self, col):
        qual = ".".join(col.parts[:-1]).lower()
        return any(qual in s[0] for s in self.sources)

    def resolve(self, col):
        idx = self.resolve_opt(col)
        if idx is None:
            if len(col.parts) > 1 and not self.has_qualifier(col):
                raise QueryError("Unknown table or alias: %s" % ".".join(col.parts[:-1]))
            raise QueryError("Unknown column: %s" % ".".join(col.parts))
        return idx

    def star_columns(self, qualifier):
        out = []
        found = False
        for names, table, off in self.sources:
            if qualifier is not None and qualifier.lower() not in names:
                continue
            found = True
            for i, c in enumerate(table.columns):
                out.append((off + i, c))
        if not found:
            raise QueryError("Unknown table or alias: %s" % qualifier)
        return out


def walk(expr):
    """Yield expr and all sub-expressions (not descending into subquery bodies)."""
    yield expr
    if isinstance(expr, Agg):
        if expr.arg is not None:
            yield from walk(expr.arg)
        if expr.filter is not None:
            yield from walk(expr.filter)
        return
    for sub in direct_children(expr):
        yield from walk(sub)


def has_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def has_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


def num_operand(v, op):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    n = to_num(v)
    if n is None:
        raise QueryError("Operator %s requires numeric operands, got %r" % (op, fmt_value(v)))
    if isinstance(n, Decimal) and n == n.to_integral_value() and INT_RE.match(str(v).strip()):
        return int(n)
    return n


def normalize_decimal(d):
    d = Decimal(format(d, ".15g"))
    return d


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt_value(a) + fmt_value(b)
    a, b = num_operand(a, op), num_operand(b, op)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        return normalize_decimal(Decimal(a) / Decimal(b))
    if op == "%":
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int):
            r = abs(a) % abs(b)
            return -r if a < 0 else r
        return Decimal(a) % Decimal(b)
    raise QueryError("Unsupported operator %s" % op)


def eval_func(name, vals):
    if name == "COALESCE":
        for v in vals:
            if v is not None:
                return v
        return None
    if name == "NULLIF":
        return None if compare(vals[0], vals[1]) == 0 else vals[0]
    v = vals[0]
    if v is None:
        return None
    if name == "ABS":
        return abs(num_operand(v, name))
    if name == "ROUND":
        n = num_operand(v, name)
        digits = 0
        if len(vals) > 1:
            if vals[1] is None:
                return None
            digits = int(num_operand(vals[1], name))
        if isinstance(n, int) and digits >= 0:
            return n
        from decimal import ROUND_HALF_UP
        q = Decimal(1).scaleb(-digits)
        r = Decimal(n).quantize(q, rounding=ROUND_HALF_UP)
        return int(r) if digits <= 0 else r
    if name == "UPPER":
        return fmt_value(v).upper()
    if name == "LOWER":
        return fmt_value(v).lower()
    if name == "LENGTH":
        return len(fmt_value(v))
    raise QueryError("Unsupported function %s" % name)


def evaluate(expr, row, aggvals=None):
    if isinstance(expr, ColRef):
        if expr.frame is not None:
            return expr.frame.row[expr.index]
        return row[expr.index]
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, BinOp):
        return arith(expr.op, evaluate(expr.left, row, aggvals), evaluate(expr.right, row, aggvals))
    if isinstance(expr, Neg):
        v = evaluate(expr.expr, row, aggvals)
        return None if v is None else -num_operand(v, "-")
    if isinstance(expr, Func):
        return eval_func(expr.name, [evaluate(a, row, aggvals) for a in expr.args])
    if isinstance(expr, Case):
        if expr.operand is not None:
            base = evaluate(expr.operand, row, aggvals)
            for c, v in expr.whens:
                if compare(base, evaluate(c, row, aggvals)) == 0:
                    return evaluate(v, row, aggvals)
        else:
            for c, v in expr.whens:
                if truth(evaluate(c, row, aggvals)) is True:
                    return evaluate(v, row, aggvals)
        return evaluate(expr.else_, row, aggvals) if expr.else_ is not None else None
    if isinstance(expr, SubqueryNode):
        return eval_subquery(expr, row, aggvals)
    if isinstance(expr, (Agg, WindowFunc)):
        if aggvals is None or expr.slot is None:
            raise QueryError("Aggregate functions are not allowed here")
        return aggvals[expr.slot]
    if isinstance(expr, Compare):
        c = compare(evaluate(expr.left, row, aggvals), evaluate(expr.right, row, aggvals))
        if c is None:
            return None
        op = expr.op
        return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                ">": c > 0, ">=": c >= 0}[op]
    if isinstance(expr, Logical):
        if expr.op == "AND":
            result = True
            for e in expr.items:
                v = truth(evaluate(e, row, aggvals))
                if v is False:
                    return False
                if v is None:
                    result = None
            return result
        result = False
        for e in expr.items:
            v = truth(evaluate(e, row, aggvals))
            if v is True:
                return True
            if v is None:
                result = None
        return result
    if isinstance(expr, Not):
        v = truth(evaluate(expr.expr, row, aggvals))
        return None if v is None else not v
    if isinstance(expr, Like):
        v = evaluate(expr.left, row, aggvals)
        p = evaluate(expr.pattern, row, aggvals)
        if v is None or p is None:
            return None
        r = like_to_regex(fmt_value(p)).match(fmt_value(v)) is not None
        return (not r) if expr.negate else r
    if isinstance(expr, IsNull):
        v = evaluate(expr.expr, row, aggvals) is None
        return (not v) if expr.negate else v
    if isinstance(expr, InList):
        v = evaluate(expr.expr, row, aggvals)
        if v is None:
            return None
        saw_null = False
        for it in expr.items:
            c = compare(v, evaluate(it, row, aggvals))
            if c is None:
                saw_null = True
            elif c == 0:
                return not expr.negate
        if saw_null:
            return None
        return expr.negate
    if isinstance(expr, Between):
        v = evaluate(expr.expr, row, aggvals)
        lo = compare(v, evaluate(expr.low, row, aggvals))
        hi = compare(v, evaluate(expr.high, row, aggvals))
        if lo is None or hi is None:
            return None
        r = lo >= 0 and hi <= 0
        return (not r) if expr.negate else r
    if isinstance(expr, Star):
        raise QueryError("'*' is not allowed here")
    raise QueryError("Unsupported expression")


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    raise QueryError("Expression is not a boolean condition")


def avg_value(total, count):
    d = Decimal(total) / Decimal(count)
    return Decimal(format(d, ".15g"))


def numeric_or_error(v, func, label):
    if is_num(v):
        return v
    n = to_num(v)
    if n is None:
        raise QueryError("%s requires a numeric column: %s" % (func, label))
    return n


def dedupe(vals):
    seen = set()
    uniq = []
    for v in vals:
        k = join_key(v)
        if k not in seen:
            seen.add(k)
            uniq.append(v)
    return uniq


def aggregate_values(func, vals, label):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            total = total + numeric_or_error(v, func, label)
        return total if func == "SUM" else avg_value(total, len(vals))
    best = vals[0]
    for v in vals[1:]:
        c = compare(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


def expr_label(e):
    return ".".join(e.parts) if isinstance(e, ColRef) else "expression"


def compute_agg(agg, rows):
    if agg.filter is not None:
        rows = [r for r in rows if truth(evaluate(agg.filter, r)) is True]
    if agg.arg is None:
        return len(rows)
    vals = [v for v in (evaluate(agg.arg, r) for r in rows) if v is not None]
    if agg.distinct:
        vals = dedupe(vals)
    return aggregate_values(agg.func, vals, expr_label(agg.arg))


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def window_sort(indices, okeys, order_items):
    """Stable sort of indices by order keys; NULLs last unless NULLS FIRST given."""
    res = list(indices)
    for k in range(len(order_items) - 1, -1, -1):
        oi = order_items[k]
        nulls_first = oi.nulls == "FIRST"
        nonnull = [i for i in res if okeys[i][k] is not None]
        nulls = [i for i in res if okeys[i][k] is None]
        nonnull.sort(key=lambda i: sort_key(okeys[i][k]), reverse=oi.desc)
        res = nulls + nonnull if nulls_first else nonnull + nulls
    return res


def compute_windows(wfuncs, contexts):
    """contexts: list of (row, values-list). Appends window results to values lists."""
    n = len(contexts)
    current = list(range(n))
    for wf in wfuncs:
        spec = wf.spec
        pkeys = [tuple(join_key(evaluate(e, r, v)) for e in spec.partition) for r, v in contexts]
        okeys = [tuple(evaluate(o.expr, r, v) for o in spec.order) for r, v in contexts]
        if wf.arg is not None:
            args = [evaluate(wf.arg, r, v) for r, v in contexts]
        elif wf.filter is not None:
            args = [1] * n
        else:
            args = None
        if wf.filter is not None:
            args = [a if truth(evaluate(wf.filter, r, v)) is True else None
                    for a, (r, v) in zip(args, contexts)]
        partitions = {}
        porder = []
        for i in current:
            k = pkeys[i]
            if k not in partitions:
                partitions[k] = []
                porder.append(k)
            partitions[k].append(i)
        results = [None] * n
        new_current = []
        for k in porder:
            part = window_sort(partitions[k], okeys, spec.order)
            new_current.extend(part)
            compute_partition(wf, part, okeys, args, results)
        current = new_current
        for i, (r, v) in enumerate(contexts):
            v.append(results[i])


def compute_partition(wf, part, okeys, args, results):
    m = len(part)
    # peer groups
    okk = [tuple(join_key(x) for x in okeys[i]) for i in part]
    peer_start = [0] * m
    peer_end = [0] * m
    j = 0
    while j < m:
        e = j
        while e + 1 < m and okk[e + 1] == okk[j]:
            e += 1
        for t in range(j, e + 1):
            peer_start[t] = j
            peer_end[t] = e
        j = e + 1
    func = wf.func
    if func == "ROW_NUMBER":
        for p, i in enumerate(part):
            results[i] = p + 1
        return
    if func == "RANK":
        for p, i in enumerate(part):
            results[i] = peer_start[p] + 1
        return
    if func == "DENSE_RANK":
        rank = 0
        for p, i in enumerate(part):
            if p == 0 or peer_start[p] == p:
                rank += 1
            results[i] = rank
        return
    mode, start, end = wf.spec.frame or ("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", None))
    bounds = frame_bounds(wf, mode, start, end, part, okeys, peer_start, peer_end)
    label = expr_label(wf.arg) if wf.arg is not None else "*"
    if args is None:
        vals = [1] * m
    else:
        vals = [args[i] for i in part]
    if wf.distinct or func in ("MIN", "MAX"):
        # prefix-incremental when frame start is fixed at 0 and end non-decreasing
        if not wf.distinct and all(b[0] == 0 for b in bounds):
            best = []
            cur = None
            for v in vals:
                if v is not None:
                    if cur is None:
                        cur = v
                    else:
                        c = compare(v, cur)
                        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                            cur = v
                best.append(cur)
            for p, i in enumerate(part):
                lo, hi = bounds[p]
                results[i] = best[hi] if hi >= lo else None
            return
        for p, i in enumerate(part):
            lo, hi = bounds[p]
            fv = [x for x in vals[lo:hi + 1] if x is not None] if hi >= lo else []
            if wf.distinct:
                fv = dedupe(fv)
            results[i] = aggregate_values(func, fv, label)
        return
    # COUNT / SUM / AVG via prefix sums
    pc = [0] * (m + 1)
    ps = [0] * (m + 1)
    for p, v in enumerate(vals):
        if v is None:
            pc[p + 1] = pc[p]
            ps[p + 1] = ps[p]
        else:
            pc[p + 1] = pc[p] + 1
            ps[p + 1] = ps[p] + (numeric_or_error(v, func, label) if func != "COUNT" else 0)
    for p, i in enumerate(part):
        lo, hi = bounds[p]
        if hi < lo:
            cnt, tot = 0, 0
        else:
            cnt, tot = pc[hi + 1] - pc[lo], ps[hi + 1] - ps[lo]
        if func == "COUNT":
            results[i] = cnt
        elif cnt == 0:
            results[i] = None
        elif func == "SUM":
            results[i] = tot
        else:
            results[i] = avg_value(tot, cnt)


def frame_bounds(wf, mode, start, end, part, okeys, peer_start, peer_end):
    m = len(part)
    out = []
    if mode == "ROWS":
        for p in range(m):
            lo = row_bound(start, p, m)
            hi = row_bound(end, p, m)
            lo = max(lo, 0)
            hi = min(hi, m - 1)
            out.append((lo, hi))
        return out
    offsets = [b for b in (start, end) if b[0] in ("PRECEDING", "FOLLOWING")]
    keyvals = None
    desc = False
    if offsets:
        if len(wf.spec.order) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with offset requires exactly one ORDER BY column")
        desc = wf.spec.order[0].desc
        keyvals = []
        for i in part:
            v = okeys[i][0]
            if v is not None and not is_num(v):
                v = to_num(v)
                if v is None:
                    raise WindowError("FRAME_ERROR",
                                      "RANGE with offset requires a numeric ORDER BY column")
            keyvals.append(v)

    def range_bound(b, p, is_start):
        kind, off = b
        if kind == "UNBOUNDED_PRECEDING":
            return 0
        if kind == "UNBOUNDED_FOLLOWING":
            return m - 1
        if kind == "CURRENT":
            return peer_start[p] if is_start else peer_end[p]
        cv = keyvals[p]
        if cv is None:
            return peer_start[p] if is_start else peer_end[p]
        sign = -1 if kind == "PRECEDING" else 1
        if desc:
            sign = -sign
        target = cv + sign * off
        # rows with non-null keys whose value lies on the proper side of target
        if is_start:
            for q in range(m):
                kv = keyvals[q]
                if kv is None:
                    continue
                if (kv >= target) if not desc else (kv <= target):
                    return q
            return m
        for q in range(m - 1, -1, -1):
            kv = keyvals[q]
            if kv is None:
                continue
            if (kv <= target) if not desc else (kv >= target):
                return q
        return -1

    for p in range(m):
        out.append((range_bound(start, p, True), range_bound(end, p, False)))
    return out


def row_bound(b, p, m):
    kind, off = b
    if kind == "UNBOUNDED_PRECEDING":
        return 0
    if kind == "UNBOUNDED_FOLLOWING":
        return m - 1
    if kind == "CURRENT":
        return p
    if kind == "PRECEDING":
        return p - off
    return p + off


def parse_sharded(specs):
    result = {}
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        if name.lower() in result:
            raise QueryError("Duplicate --sharded table: %s" % name)
        paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
        files = []
        for path in paths:
            info = classify_file(os.path.basename(path))
            if info is None:
                continue
            files.append((path, info[1], info[2]))
        result[name.lower()] = (name, files)
    return result


# ---------------------------------------------------------------------------
# Execution context, CTEs and subqueries
# ---------------------------------------------------------------------------

class Frame:
    """An outer query row visible to a (correlated) subquery."""

    def __init__(self, scope, row, parent=None):
        self.scope, self.row, self.parent = scope, row, parent
        self.used = False
        self.cols = set()

    def mark(self, idx):
        f = self
        while f is not None:
            f.used = True
            f.cols.add(idx)
            f = f.parent


class Env:
    """Lexical layer of CTE definitions."""

    def __init__(self, parent=None, outer=None):
        self.parent = parent
        self.defs = {}
        self.outer = outer or []

    def lookup(self, key):
        e = self
        while e is not None:
            if key in e.defs:
                return e.defs[key]
            e = e.parent
        return None


class CteState:
    def __init__(self, cdef, env, recursive):
        self.cdef, self.env, self.recursive = cdef, env, recursive
        self.state = None
        self.table = None
        self.working = None


class Context:
    def __init__(self, tables, shard_keys, parser):
        self.tables = tables
        self.shard_keys = shard_keys
        self.loaded = {}
        self.generation = 0
        self.depth = 0
        self.inner_aliases = parser.inner_aliases
        self.derived_aliases = parser.derived_aliases
        self.cte_names = parser.cte_names
        self.has_with = parser.has_with

    def load(self, ref, env):
        key = ref.name.lower()
        if env is not None:
            st = env.lookup(key)
            if st is not None:
                return materialize(st, self)
        if key not in self.tables:
            alt = key.replace(".", "_")
            if alt in self.tables:
                key = alt
            elif self.has_with or key in self.cte_names:
                raise CteError("CTE_NOT_FOUND", "Unknown table or CTE: %s" % ref.name)
            else:
                raise QueryError("Unknown table: %s" % ref.name)
        if key not in self.loaded:
            name, files = self.tables[key]
            self.loaded[key] = load_table(name, files, sharded=key in self.shard_keys)
        return self.loaded[key]


class Exec:
    """Resolution context of a single SELECT."""

    def __init__(self, ctx, env, outer, kind, scope):
        self.ctx, self.env, self.outer, self.kind, self.scope = ctx, env, outer, kind, scope


def materialize(st, ctx):
    if st.state == "done":
        return st.table
    name = st.cdef.name
    if st.state == "busy":
        if st.working is not None:
            return st.working
        raise CteError("CYCLIC_REFERENCE", "Cyclic reference involving CTE %s" % name)
    st.state = "busy"
    try:
        if name.lower() in st.cdef.refs:
            table = run_recursive(st, ctx)
        else:
            t = run_stmt(st.cdef.stmt, ctx, st.env, st.env.outer, "cte")
            cols = list(t.columns)
            if st.cdef.columns is not None:
                if len(st.cdef.columns) != len(cols):
                    raise CteError("INVALID_CTE_SYNTAX",
                                   "CTE %s has %d columns but %d were specified"
                                   % (name, len(cols), len(st.cdef.columns)))
                cols = list(st.cdef.columns)
            table = Table(name, cols, t.rows)
    except BaseException:
        st.state = None
        raise
    st.table = table
    st.state = "done"
    return table


def row_key(r):
    return tuple(join_key(v) for v in r)


def dedupe_rows(rows, seen=None):
    seen = set() if seen is None else seen
    out = []
    for r in rows:
        k = row_key(r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def run_recursive(st, ctx):
    cdef = st.cdef
    name = cdef.name
    key = name.lower()
    stmt = cdef.stmt
    if not isinstance(stmt, SetOp) or not stmt.ops or \
            not any(op.startswith("UNION") for op in stmt.ops):
        if st.recursive:
            raise CteError("INVALID_CTE_SYNTAX",
                           "Recursive CTE %s must have the form "
                           "anchor_member UNION [ALL] recursive_member" % name)
        raise CteError("CYCLIC_REFERENCE", "CTE %s references itself" % name)
    if stmt.order_by or stmt.limit is not None or stmt.offset is not None:
        raise CteError("INVALID_CTE_SYNTAX",
                       "ORDER BY/LIMIT/OFFSET are not allowed in recursive CTE %s" % name)
    flags = [key in r for r in stmt.part_refs]
    if flags[0]:
        raise CteError("INVALID_CTE_SYNTAX",
                       "The anchor member of recursive CTE %s must not reference itself" % name)
    k = flags.index(True)
    if not all(flags[k:]) or any(not op.startswith("UNION") for op in stmt.ops[k - 1:]):
        raise CteError("INVALID_CTE_SYNTAX",
                       "Recursive CTE %s must have the form "
                       "anchor_member UNION [ALL] recursive_member" % name)
    distinct = any(op == "UNION" for op in stmt.ops[k - 1:])
    if k == 1:
        anchor_stmt = stmt.parts[0]
    else:
        anchor_stmt = SetOp(stmt.parts[:k], stmt.ops[:k - 1], stmt.part_refs[:k])
    env, outer = st.env, st.env.outer
    anchor = run_stmt(anchor_stmt, ctx, env, outer, "cte")
    cols = list(anchor.columns)
    if cdef.columns is not None:
        if len(cdef.columns) != len(cols):
            raise CteError("INVALID_CTE_SYNTAX", "CTE %s has %d columns but %d were specified"
                           % (name, len(cols), len(cdef.columns)))
        cols = list(cdef.columns)
    seen = set() if distinct else None
    rows = dedupe_rows(anchor.rows, seen) if distinct else list(anchor.rows)
    result = list(rows)
    working = rows
    depth = 0
    try:
        while working:
            st.working = Table(name, cols, working)
            ctx.generation += 1
            new = []
            for part in stmt.parts[k:]:
                t = run_stmt(part, ctx, env, outer, "cte")
                if len(t.columns) != len(cols):
                    raise CteError("INVALID_CTE_SYNTAX",
                                   "Recursive member of CTE %s returns %d columns, expected %d"
                                   % (name, len(t.columns), len(cols)))
                new.extend(t.rows)
            if distinct:
                new = dedupe_rows(new, seen)
            if not new:
                break
            depth += 1
            if depth > MAX_RECURSION_DEPTH:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %s exceeded the maximum recursion depth of %d"
                               % (name, MAX_RECURSION_DEPTH))
            result.extend(new)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %s produced more than %d rows"
                               % (name, MAX_RECURSIVE_ROWS))
            working = new
    finally:
        st.working = None
        ctx.generation += 1
    return Table(name, cols, result)


def run_stmt(stmt, ctx, env, outer, kind):
    ctx.depth += 1
    try:
        if ctx.depth > 150:
            raise QueryError("Query nesting is too deep")
        if isinstance(stmt, WithQuery):
            new_env = Env(env, outer)
            for c in stmt.ctes:
                new_env.defs[c.name.lower()] = CteState(c, new_env, stmt.recursive)
            for c in stmt.ctes:
                materialize(new_env.defs[c.name.lower()], ctx)
            return run_stmt(stmt.body, ctx, new_env, outer, kind)
        if isinstance(stmt, SetOp):
            return run_setop(stmt, ctx, env, outer, kind)
        headers, rows = execute_select(stmt, ctx, env, outer, kind)
        return Table(None, headers, [tuple(r) for r in rows])
    finally:
        ctx.depth -= 1


def run_setop(s, ctx, env, outer, kind):
    tables = [run_stmt(p, ctx, env, outer, kind) for p in s.parts]
    cols = list(tables[0].columns)
    rows = list(tables[0].rows)
    for op, t in zip(s.ops, tables[1:]):
        if len(t.columns) != len(cols):
            raise QueryError("Each %s query must have the same number of columns"
                             % op.split()[0])
        if op == "UNION ALL":
            rows = rows + list(t.rows)
        elif op == "UNION":
            rows = dedupe_rows(rows + list(t.rows))
        elif op in ("INTERSECT", "EXCEPT"):
            keys = set(row_key(r) for r in t.rows)
            want = op == "INTERSECT"
            rows = dedupe_rows([r for r in rows if (row_key(r) in keys) == want])
        else:  # INTERSECT ALL / EXCEPT ALL
            counts = {}
            for r in t.rows:
                kk = row_key(r)
                counts[kk] = counts.get(kk, 0) + 1
            out = []
            for r in rows:
                kk = row_key(r)
                c = counts.get(kk, 0)
                if op == "INTERSECT ALL":
                    if c > 0:
                        out.append(r)
                        counts[kk] = c - 1
                else:
                    if c > 0:
                        counts[kk] = c - 1
                    else:
                        out.append(r)
            rows = out
    if s.order_by:
        keyfuncs = []
        for oi in s.order_by:
            e = oi.expr
            idx = None
            if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
                if e.value < 1 or e.value > len(cols):
                    raise QueryError("ORDER BY position %d is out of range" % e.value)
                idx = e.value - 1
            elif isinstance(e, ColRef):
                hits = [i for i, c in enumerate(cols) if c.lower() == e.name.lower()]
                if not hits:
                    raise QueryError("ORDER BY term %s does not match any result column"
                                     % ".".join(e.parts))
                idx = hits[0]
            else:
                raise QueryError("ORDER BY of a set operation must use result column names "
                                 "or positions")
            keyfuncs.append((lambda r, i=idx: r[i], oi))
        rows = sort_rows(rows, keyfuncs)
    if s.offset:
        rows = rows[s.offset:]
    if s.limit is not None:
        rows = rows[:s.limit]
    return Table(None, cols, rows)


def sort_rows(results, keyfuncs):
    """Stable multi-key sort: keyfuncs is a list of (getter, OrderItem)."""
    for getter, oi in reversed(keyfuncs):
        nulls_first = oi.nulls == "FIRST" if oi.nulls else oi.desc
        nonnull = [r for r in results if getter(r) is not None]
        nulls = [r for r in results if getter(r) is None]
        nonnull.sort(key=lambda r: sort_key(getter(r)), reverse=oi.desc)
        results = nulls + nonnull if nulls_first else nonnull + nulls
    return results


def resolve_col(col, ex):
    idx = ex.scope.resolve_opt(col)
    if idx is not None:
        col.index, col.frame = idx, None
        return
    for f in ex.outer:
        idx = f.scope.resolve_opt(col)
        if idx is not None:
            col.index, col.frame = idx, f
            f.mark(idx)
            return
    label = ".".join(col.parts)
    qual = ".".join(col.parts[:-1]).lower() if len(col.parts) > 1 else None
    qual_known = qual is not None and (ex.scope.has_qualifier(col) or
                                       any(f.scope.has_qualifier(col) for f in ex.outer))
    if qual is not None and not qual_known and qual in ex.ctx.inner_aliases:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "Table alias %s is defined inside a subquery and is not visible here"
                            % ".".join(col.parts[:-1]))
    if ex.kind == "subquery":
        if qual is not None and not qual_known:
            raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                "Unknown table or alias referenced in subquery: %s"
                                % ".".join(col.parts[:-1]))
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE", "Unknown column in subquery: %s" % label)
    if qual is not None and qual in ex.ctx.derived_aliases and ex.scope.has_qualifier(col):
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "Column %s is not provided by derived table %s"
                            % (col.parts[-1], ".".join(col.parts[:-1])))
    ex.scope.resolve(col)  # raises the standard error


def resolve_all(expr, ex):
    for e in walk(expr):
        if isinstance(e, ColRef):
            resolve_col(e, ex)
        elif isinstance(e, SubqueryNode):
            e.bind = ex


def subquery_result(node, row):
    ex = node.bind
    if ex is None:
        raise QueryError("Subquery is not allowed here")
    ctx = ex.ctx
    c = node.cache
    memo_key = None
    if c is not None and c[0] is ctx and c[1] == ctx.generation:
        if c[2] is None:
            return c[3]
        rows = [row] + [f.row for f in ex.outer]
        memo_key = tuple((type(rows[d][i]).__name__, rows[d][i]) for d, i in c[2])
        if memo_key in c[3]:
            hit = c[3][memo_key]
            for d, i in c[4]:
                ex.outer[d].mark(i)
            return hit
    f0 = Frame(ex.scope, row)
    chain = [f0] + [Frame(f.scope, f.row, f) for f in ex.outer]
    t = run_stmt(node.stmt, ctx, ex.env, chain, "subquery")
    if isinstance(node, Exists):
        res = bool(t.rows)
    else:
        if len(t.columns) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Subquery must return exactly one column, got %d"
                                % len(t.columns))
        if isinstance(node, ScalarSub):
            if len(t.rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(t.rows))
            res = t.rows[0][0] if t.rows else None
        elif isinstance(node, InSubquery):
            vals = [r[0] for r in t.rows]
            res = (len(vals), set(join_key(v) for v in vals if v is not None),
                   any(v is None for v in vals))
        else:
            res = [r[0] for r in t.rows]
    if not any(f.used for f in chain):
        node.cache = (ctx, ctx.generation, None, res)
    else:
        sig = tuple(sorted((d, i) for d, f in enumerate(chain) for i in f.cols))
        rows = [row] + [f.row for f in ex.outer]
        key = tuple((type(rows[d][i]).__name__, rows[d][i]) for d, i in sig)
        if c is None or c[0] is not ctx or c[1] != ctx.generation or c[2] != sig:
            # outer frames (beyond our own row) whose columns we used: propagate on memo hits
            up = tuple((d - 1, i) for d, i in sig if d > 0)
            node.cache = (ctx, ctx.generation, sig, {}, up)
        node.cache[3][key] = res
    return res


def eval_subquery(node, row, aggvals):
    if isinstance(node, (ScalarSub, Exists)):
        return subquery_result(node, row)
    if isinstance(node, InSubquery):
        v = evaluate(node.expr, row, aggvals)
        n, keys, has_null = subquery_result(node, row)
        if n == 0:
            return node.negate
        if v is None:
            return None
        if join_key(v) in keys:
            return not node.negate
        if has_null:
            return None
        return node.negate
    # Quantified comparison
    v = evaluate(node.left, row, aggvals)
    vals = subquery_result(node, row)
    ops = {"=": lambda c: c == 0, "!=": lambda c: c != 0, "<": lambda c: c < 0,
           "<=": lambda c: c <= 0, ">": lambda c: c > 0, ">=": lambda c: c >= 0}
    test = ops[node.op]
    saw_null = False
    for x in vals:
        c = compare(v, x)
        if c is None:
            saw_null = True
            continue
        r = test(c)
        if node.quant == "ANY" and r:
            return True
        if node.quant == "ALL" and not r:
            return False
    if saw_null:
        return None
    return node.quant == "ALL"


def do_join(left_rows, left_width, right_rows, right_width, kind, cond):
    if cond is None:
        return [l + r for l in left_rows for r in right_rows]
    conjuncts = list(cond.items) if isinstance(cond, Logical) and cond.op == "AND" else [cond]
    li = ri = None
    used = None
    for c in conjuncts:
        if isinstance(c, Compare) and c.op == "=" and isinstance(c.left, ColRef) and \
                isinstance(c.right, ColRef) and c.left.frame is None and c.right.frame is None:
            a, b = c.left.index, c.right.index
            if a < left_width <= b:
                li, ri, used = a, b - left_width, c
                break
            if b < left_width <= a:
                li, ri, used = b, a - left_width, c
                break
    residual = [c for c in conjuncts if c is not used]
    index = None
    if li is not None:
        index = {}
        for j, r in enumerate(right_rows):
            k = join_key(r[ri])
            if k is not None:
                index.setdefault(k, []).append(j)
    all_right = range(len(right_rows))
    out = []
    matched_right = set()
    null_right = (None,) * right_width
    null_left = (None,) * left_width
    for l in left_rows:
        if index is not None:
            k = join_key(l[li])
            js = index.get(k, ()) if k is not None else ()
        else:
            js = all_right
        hit = False
        for j in js:
            row = l + right_rows[j]
            if residual and not all(truth(evaluate(c, row)) is True for c in residual):
                continue
            hit = True
            matched_right.add(j)
            out.append(row)
        if not hit and kind in ("LEFT", "FULL"):
            out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if j not in matched_right:
                out.append(null_left + r)
    return out


def source_table(ref, ex):
    if isinstance(ref, DerivedRef):
        t = run_stmt(ref.stmt, ex.ctx, ex.env, ex.outer, "subquery")
        cols = list(t.columns)
        if ref.columns is not None:
            if len(ref.columns) != len(cols):
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table %s has %d columns but %d were specified"
                                    % (ref.alias, len(cols), len(ref.columns)))
            cols = list(ref.columns)
        return Table(ref.alias, cols, t.rows)
    return ex.ctx.load(ref, ex.env)


def execute_select(q, ctx, env, outer, kind):
    scope = Scope()
    ex = Exec(ctx, env, outer, kind, scope)
    if q.table is None:
        rows = [()]
    else:
        t0 = source_table(q.table, ex)
        scope.add(t0, q.table)
        rows = list(t0.rows)
    for j in q.joins:
        t = source_table(j.table, ex)
        left_width = scope.width
        scope.add(t, j.table)
        if j.cond is not None:
            resolve_all(j.cond, ex)
            if has_window(j.cond):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "Window functions are not allowed in JOIN conditions")
            if has_agg(j.cond):
                raise QueryError("Aggregate functions are not allowed in JOIN conditions")
        rows = do_join(rows, left_width, t.rows, len(t.columns), j.kind, j.cond)

    # Expand select list
    columns = []  # (header, expr)
    for item in q.select:
        if isinstance(item.expr, Star):
            if q.table is None:
                raise QueryError("SELECT * requires a FROM clause")
            for idx, cname in scope.star_columns(item.expr.qualifier):
                c = ColRef([cname])
                c.index = idx
                columns.append((cname, c))
        else:
            resolve_all(item.expr, ex)
            if item.alias is not None:
                header = item.alias
            elif isinstance(item.expr, ColRef):
                header = item.expr.name
            else:
                header = item.text
            columns.append((header, item.expr))

    # WHERE
    if q.where is not None:
        resolve_all(q.where, ex)
        if has_window(q.where):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in WHERE")
        if has_agg(q.where):
            raise QueryError("Aggregate functions are not allowed in WHERE")
        rows = [r for r in rows if truth(evaluate(q.where, r)) is True]

    # GROUP BY expressions
    group_exprs = []
    for g in q.group_by:
        if has_window(g):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in GROUP BY")
        if isinstance(g, Literal) and isinstance(g.value, int) and not isinstance(g.value, bool):
            pos = g.value
            if pos < 1 or pos > len(columns):
                raise QueryError("GROUP BY position %d is out of range" % pos)
            e = columns[pos - 1][1]
            if has_agg(e) or has_window(e):
                raise QueryError("GROUP BY position must not refer to an aggregate")
            group_exprs.append(e)
            continue
        if isinstance(g, ColRef):
            try:
                resolve_col(g, ex)
            except QueryError:
                alias_match = [e for h, e in columns
                               if len(g.parts) == 1 and h.lower() == g.name.lower()]
                if alias_match and not has_agg(alias_match[0]) and \
                        not has_window(alias_match[0]):
                    group_exprs.append(alias_match[0])
                    continue
                raise
            group_exprs.append(g)
            continue
        resolve_all(g, ex)
        if has_agg(g):
            raise QueryError("Aggregate functions are not allowed in GROUP BY")
        group_exprs.append(g)
    group_keys = set(expr_key(g) for g in group_exprs)

    # ORDER BY resolution
    order_specs = []  # (kind, value, OrderItem) kind: 'out' -> output column index, 'expr'
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Literal) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if e.value < 1 or e.value > len(columns):
                raise QueryError("ORDER BY position %d is out of range" % e.value)
            order_specs.append(("out", e.value - 1, oi))
            continue
        if isinstance(e, ColRef) and len(e.parts) == 1:
            hits = [i for i, (h, ex_) in enumerate(columns)
                    if h.lower() == e.name.lower() and not isinstance(ex_, ColRef)]
            alias_hits = [i for i, item in enumerate(columns) if item[0].lower() == e.name.lower()]
            if hits:
                order_specs.append(("out", hits[0], oi))
                continue
            if scope.resolve_opt(e) is None and alias_hits:
                order_specs.append(("out", alias_hits[0], oi))
                continue
            resolve_col(e, ex)
            order_specs.append(("expr", e, oi))
            continue
        if isinstance(e, Literal):
            continue  # constant: no effect
        resolve_all(e, ex)
        order_specs.append(("expr", e, oi))

    if q.having is not None:
        resolve_all(q.having, ex)
        if has_window(q.having):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")

    select_exprs = [e for _, e in columns]
    order_exprs = [s[1] for s in order_specs if s[0] == "expr"]
    all_exprs = select_exprs + order_exprs + ([q.having] if q.having is not None else [])
    aggregate_mode = bool(q.group_by) or any(has_agg(e) for e in all_exprs)

    if q.distinct and order_exprs:
        sel_keys = set(expr_key(se) for se in select_exprs)
        for e in order_exprs:
            if expr_key(e) not in sel_keys:
                raise QueryError("ORDER BY expressions must appear in select list when using DISTINCT")

    wfuncs = []
    for e in all_exprs:
        for sub in walk(e):
            if isinstance(sub, WindowFunc):
                wfuncs.append(sub)

    contexts = []  # (row, values)
    if aggregate_mode:
        aggs = []
        for e in all_exprs:
            for sub in walk(e):
                if isinstance(sub, Agg):
                    if any(isinstance(x, Agg) for x in walk(sub) if x is not sub):
                        raise QueryError("Nested aggregate functions are not allowed")
                    sub.slot = len(aggs)
                    aggs.append(sub)

        def check(expr):
            if expr_key(expr) in group_keys:
                return
            if isinstance(expr, Agg):
                return
            if isinstance(expr, ColRef):
                if expr.frame is None:
                    raise QueryError("Column %s must appear in the GROUP BY clause or be used "
                                     "in an aggregate function" % ".".join(expr.parts))
                return
            for sub in direct_children(expr):
                check(sub)

        for e in select_exprs:
            check(e)
        for e in order_exprs:
            check(e)
        if q.having is not None:
            check(q.having)

        groups = {}
        order = []
        for r in rows:
            k = tuple(join_key(evaluate(g, r)) for g in group_exprs)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(r)
        if not q.group_by and not groups:
            groups[()] = []
            order.append(())
        group_list = []
        for k in order:
            grows = groups[k]
            rep = grows[0] if grows else (None,) * scope.width
            aggvals = [compute_agg(a, grows) for a in aggs]
            if q.having is not None and truth(evaluate(q.having, rep, aggvals)) is not True:
                continue
            gkey = tuple(evaluate(g, rep) for g in group_exprs)
            group_list.append((gkey, rep, aggvals))
        if not q.order_by and group_exprs:
            group_list.sort(key=lambda g: tuple((v is None, sort_key(v)) if v is not None
                                                else (True, (0, Decimal(0), "")) for v in g[0]))
        for _, rep, aggvals in group_list:
            contexts.append((rep, aggvals))
        base = len(aggs)
    else:
        if q.having is not None:
            raise QueryError("HAVING requires GROUP BY or aggregate functions")
        for r in rows:
            contexts.append((r, []))
        base = 0
    for k, wf in enumerate(wfuncs):
        wf.slot = base + k
    if wfuncs:
        compute_windows(wfuncs, contexts)
    results = []  # (output values, order values)
    for r, vals in contexts:
        outv = [evaluate(e, r, vals) for e in select_exprs]
        ordv = [evaluate(e, r, vals) for e in order_exprs]
        results.append((outv, ordv))

    if q.distinct:
        seen = set()
        uniq = []
        for outv, ordv in results:
            k = tuple(join_key(v) for v in outv)
            if k not in seen:
                seen.add(k)
                uniq.append((outv, ordv))
        results = uniq

    if order_specs:
        expr_pos = 0
        keyfuncs = []
        for kind_, val, oi in order_specs:
            if kind_ == "out":
                keyfuncs.append((lambda res, i=val: res[0][i], oi))
            else:
                keyfuncs.append((lambda res, i=expr_pos: res[1][i], oi))
                expr_pos += 1
        results = sort_rows(results, keyfuncs)

    if q.offset:
        results = results[q.offset:]
    if q.limit is not None:
        results = results[:q.limit]

    headers = [h for h, _ in columns]
    return headers, [r[0] for r in results]


def execute(stmt, data_dir, sharded=None, parser=None):
    tables = discover_tables(data_dir) if data_dir else {}
    shard_tables = sharded or {}
    tables.update(shard_tables)
    ctx = Context(tables, set(shard_tables), parser)
    t = run_stmt(stmt, ctx, None, [], None)
    return t.columns, t.rows


def direct_children(expr):
    if isinstance(expr, Compare):
        return [expr.left, expr.right]
    if isinstance(expr, Logical):
        return list(expr.items)
    if isinstance(expr, Not):
        return [expr.expr]
    if isinstance(expr, Like):
        return [expr.left, expr.pattern]
    if isinstance(expr, IsNull):
        return [expr.expr]
    if isinstance(expr, InList):
        return [expr.expr] + list(expr.items)
    if isinstance(expr, Between):
        return [expr.expr, expr.low, expr.high]
    if isinstance(expr, WindowFunc):
        return ([expr.arg] if expr.arg is not None else []) + \
            ([expr.filter] if expr.filter is not None else []) + list(expr.spec.partition) + \
            [o.expr for o in expr.spec.order]
    if isinstance(expr, BinOp):
        return [expr.left, expr.right]
    if isinstance(expr, Neg):
        return [expr.expr]
    if isinstance(expr, Func):
        return list(expr.args)
    if isinstance(expr, Case):
        out = [expr.operand] if expr.operand is not None else []
        for c, v in expr.whens:
            out += [c, v]
        if expr.else_ is not None:
            out.append(expr.else_)
        return out
    if isinstance(expr, InSubquery):
        return [expr.expr]
    if isinstance(expr, Quantified):
        return [expr.left]
    return []


def expr_key(e):
    """Structural key used to match expressions (e.g. against GROUP BY terms)."""
    if isinstance(e, ColRef):
        return ("col", id(e.frame) if e.frame is not None else None, e.index)
    if isinstance(e, Literal):
        return ("lit", type(e.value).__name__, e.value)
    if isinstance(e, (SubqueryNode, Agg, WindowFunc)):
        return ("id", id(e))
    if isinstance(e, (list, tuple)):
        return tuple(expr_key(x) for x in e)
    if hasattr(e, "__dict__"):
        return (type(e).__name__,) + tuple((k, expr_key(v)) for k, v in sorted(vars(e).items()))
    return ("v", e)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(headers, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ").replace("\r", " ")

    if not headers:
        return ""
    hdr = [esc(h) for h in headers]
    body = [[esc(fmt_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in hdr]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def to_csv(headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(headers)
    for r in rows:
        w.writerow(["" if v is None else fmt_value(v) for v in r])
    return buf.getvalue()


def read_sql(arg):
    if os.path.isfile(arg):
        try:
            with open(arg, encoding="utf-8") as fh:
                return fh.read()
        except OSError as e:
            raise QueryError("Cannot read SQL file %s: %s" % (arg, e))
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table>=<glob>; may be repeated")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")
    try:
        sharded = parse_sharded(args.sharded)
        if args.data is not None and not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        parser = Parser(sql)
        q = parser.parse()
        headers, rows = execute(q, args.data, sharded, parser)
        if args.out:
            out_dir = os.path.dirname(os.path.abspath(args.out))
            os.makedirs(out_dir, exist_ok=True)
            with open(args.out, "w", newline="", encoding="utf-8") as fh:
                fh.write(to_csv(headers, rows))
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except CodedError as e:
        sys.stderr.write("Error: %s\n" % e)
        return e.code
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: Query is nested too deeply\n")
        return 1
    except OSError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    sys.exit(main())
