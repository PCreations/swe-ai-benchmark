#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of CSV, TSV, JSON(L) and Parquet files (optionally gz/bz2 compressed)."""
import argparse
import csv
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


class TypedError(QueryError):
    group = "QUERY_ERROR"
    code = 1

    def __init__(self, kind, message):
        QueryError.__init__(self, message)
        self.kind = kind


class WindowError(TypedError):
    """Errors related to window functions (exit code 3)."""
    group = "WINDOW_ERROR"
    code = 3


class CTEError(TypedError):
    """Errors related to common table expressions (exit code 4)."""
    group = "CTE_ERROR"
    code = 4


class SubqueryError(TypedError):
    """Errors related to subqueries (exit code 5)."""
    group = "SUBQUERY_ERROR"
    code = 5


def contains_win(e):
    if isinstance(e, tuple):
        if e and e[0] == "win":
            return True
        return any(contains_win(x) for x in e if isinstance(x, (tuple, list)))
    if isinstance(e, list):
        return any(contains_win(x) for x in e)
    return False


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
    "NULLS", "FIRST", "LAST", "CROSS", "ALL", "WITH", "UNION", "INTERSECT",
    "EXCEPT", "EXISTS", "CASE", "WHEN", "THEN", "ELSE", "END",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
SCALAR_FUNCS = {"COALESCE": (1, None), "NULLIF": (2, 2), "ABS": (1, 1), "ROUND": (1, 2),
                "UPPER": (1, 1), "LOWER": (1, 1), "LENGTH": (1, 1)}
BOUND_RANK = {"UP": 0, "P": 1, "C": 2, "F": 3, "UF": 4}


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind  # kw, ident, qident, str, num, op, eof
        self.value = value
        self.start = start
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
            tokens.append(Token("str", "".join(buf), start, i))
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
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
            tokens.append(Token("qident", "".join(buf), start, i))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            m = re.compile(r"\d*\.?\d+(?:[eE][+-]?\d+)?|\d+\.").match(sql, i)
            text = m.group(0)
            i = m.end()
            if re.fullmatch(r"\d+", text):
                val = int(text)
            else:
                val = Decimal(text)
            tokens.append(Token("num", val, start, i))
            continue
        if c.isalpha() or c == "_":
            m = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*").match(sql, i)
            word = m.group(0)
            i = m.end()
            if word.upper() in KEYWORDS:
                tokens.append(Token("kw", word.upper(), start, i))
            else:
                tokens.append(Token("ident", word, start, i))
            continue
        two = sql[i:i + 2]
        if two in ("!=", "<>", "<=", ">=", "==", "||"):
            tokens.append(Token("op", {"<>": "!=", "==": "="}.get(two, two), start, i + 2))
            i += 2
            continue
        if c in "=<>(),.*;-+/%":
            tokens.append(Token("op", c, start, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("eof", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------
# Expression nodes (tuples):
#   ('col', qualifier|None, name)
#   ('lit', value)
#   ('agg', FUNC, arg|None(for *), distinct)
#   ('cmp', op, left, right)
#   ('and', l, r) / ('or', l, r) / ('not', e)
#   ('like', e, pattern, negated)
#   ('isnull', e, negated)
#   ('in', e, [items], negated)
#   ('star', qualifier|None)
#   ('cidx', index)          -- bound column


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    @property
    def tok(self):
        return self.tokens[self.pos]

    def peek(self, k=1):
        return self.tokens[min(self.pos + k, len(self.tokens) - 1)]

    def advance(self):
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def is_kw(self, *kws):
        return self.tok.kind == "kw" and self.tok.value in kws

    def is_op(self, *ops):
        return self.tok.kind == "op" and self.tok.value in ops

    def accept_kw(self, *kws):
        if self.is_kw(*kws):
            return self.advance()
        return None

    def accept_op(self, op):
        if self.is_op(op):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            raise QueryError("Expected %s but found %s" % (kw, self.describe()))
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            raise QueryError("Expected '%s' but found %s" % (op, self.describe()))
        return self.advance()

    def describe(self):
        t = self.tok
        if t.kind == "eof":
            return "end of query"
        return repr(self.sql[t.start:t.end])

    def ident(self, what="identifier"):
        t = self.tok
        if t.kind in ("ident", "qident"):
            self.advance()
            return t.value
        raise QueryError("Expected %s but found %s" % (what, self.describe()))

    # -- statement ---------------------------------------------------------
    def parse(self):
        q = self.query()
        while self.accept_op(";"):
            pass
        if self.tok.kind != "eof":
            raise QueryError("Unexpected %s" % self.describe())
        return q

    def starts_query(self, k=0):
        t = self.peek(k) if k else self.tok
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def query(self):
        """query := [WITH ...] compound"""
        node = {"type": "query", "with": None, "recursive": False}
        if self.is_kw("WITH"):
            self.advance()
            node["recursive"], node["with"] = self.with_clause()
            if not (self.is_kw("SELECT") or self.is_op("(")):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Expected main query after WITH clause but found %s"
                               % self.describe())
        node["body"] = self.compound()
        return node

    def with_clause(self):
        recursive = False
        if self.is_ident_word("RECURSIVE"):
            self.advance()
            recursive = True
        defs = []
        names = set()
        while True:
            try:
                t = self.tok
                if t.kind not in ("ident", "qident"):
                    raise QueryError("Expected CTE name but found %s" % self.describe())
                name = self.ident("CTE name")
                if name.lower() in names:
                    raise CTEError("INVALID_CTE_SYNTAX", "Duplicate CTE name %s" % name)
                names.add(name.lower())
                cols = None
                if self.accept_op("("):
                    cols = [self.ident("column name")]
                    while self.accept_op(","):
                        cols.append(self.ident("column name"))
                    self.expect_op(")")
                    lower = [c.lower() for c in cols]
                    if len(set(lower)) != len(lower):
                        raise CTEError("INVALID_CTE_SYNTAX",
                                       "Duplicate column name in CTE %s column list" % name)
                if not self.accept_kw("AS"):
                    raise QueryError("Expected AS after CTE name %s but found %s"
                                     % (name, self.describe()))
                if not self.is_op("("):
                    raise QueryError("Expected '(' after AS in CTE %s but found %s"
                                     % (name, self.describe()))
                self.advance()
                if not self.starts_query() and not self.is_op("("):
                    raise QueryError("Expected SELECT in CTE %s but found %s"
                                     % (name, self.describe()))
                body = self.query()
                if not self.is_op(")"):
                    raise QueryError("Expected ')' to close CTE %s but found %s"
                                     % (name, self.describe()))
                self.advance()
            except (WindowError, CTEError, SubqueryError):
                raise
            except QueryError as e:
                raise CTEError("INVALID_CTE_SYNTAX", "Invalid CTE syntax: %s" % e)
            defs.append({"name": name, "columns": cols, "query": body})
            if not self.accept_op(","):
                break
        return recursive, defs

    def compound(self):
        left = self.select_term()
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value
            all_ = bool(self.accept_kw("ALL"))
            if not all_:
                self.accept_kw("DISTINCT")
            right = self.select_term()
            left = {"type": "setop", "op": op, "all": all_, "left": left, "right": right}
        order, limit, offset = self.order_limit()
        if left["type"] == "select" and not left.get("closed"):
            left["order"], left["limit"], left["offset"] = order, limit, offset
            return left
        if order or limit is not None or offset is not None:
            if left["type"] != "setop":
                left = {"type": "setop", "op": None, "all": True, "left": left, "right": None}
            left = dict(left)
            left["order"], left["limit"], left["offset"] = order, limit, offset
        return left

    def select_term(self):
        if self.is_op("("):
            self.advance()
            q = self.query()
            self.expect_op(")")
            q["closed"] = True
            return q
        q = self.select_core()
        return q

    def order_limit(self):
        order = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order.append(self.order_item())
            while self.accept_op(","):
                order.append(self.order_item())
        limit = None
        offset = None
        for _ in range(2):
            if limit is None and self.accept_kw("LIMIT"):
                limit = self.nonneg_int("LIMIT")
                if self.accept_op(","):  # LIMIT offset, count
                    offset = limit
                    limit = self.nonneg_int("LIMIT")
            elif offset is None and self.accept_kw("OFFSET"):
                offset = self.nonneg_int("OFFSET")
        return order, limit, offset

    def select_core(self):
        q = {"type": "select", "order": [], "limit": None, "offset": None}
        self.expect_kw("SELECT")
        q["distinct"] = bool(self.accept_kw("DISTINCT"))
        if not q["distinct"]:
            self.accept_kw("ALL")
        q["select"] = self.select_list()
        q["from"] = None
        q["joins"] = []
        if self.accept_kw("FROM"):
            q["from"] = self.table_ref()
            while True:
                jt = None
                if self.accept_op(","):
                    q["joins"].append(("CROSS", self.table_ref(), None))
                    continue
                if self.is_kw("JOIN"):
                    jt = "INNER"
                elif self.is_kw("INNER"):
                    self.advance()
                    jt = "INNER"
                elif self.is_kw("LEFT", "RIGHT", "FULL"):
                    jt = self.advance().value
                    self.accept_kw("OUTER")
                elif self.is_kw("CROSS"):
                    self.advance()
                    self.expect_kw("JOIN")
                    q["joins"].append(("CROSS", self.table_ref(), None))
                    continue
                if jt is None:
                    break
                self.expect_kw("JOIN")
                tref = self.table_ref()
                self.expect_kw("ON")
                cond = self.expr()
                q["joins"].append((jt, tref, cond))
        q["where"] = None
        if self.accept_kw("WHERE"):
            q["where"] = self.expr()
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.expr())
            while self.accept_op(","):
                q["group"].append(self.expr())
        q["having"] = None
        if self.accept_kw("HAVING"):
            q["having"] = self.expr()
        return q

    def nonneg_int(self, what):
        t = self.tok
        if t.kind == "num" and isinstance(t.value, int):
            self.advance()
            return t.value
        raise QueryError("%s requires a non-negative integer" % what)

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.is_op("*"):
            self.advance()
            return {"expr": ("star", None), "alias": None, "text": "*"}
        if self.tok.kind in ("ident", "qident"):
            # qualifier.* ?
            save = self.pos
            parts = [self.ident()]
            while self.is_op(".") and self.peek().kind in ("ident", "qident"):
                self.advance()
                parts.append(self.ident())
            if self.is_op(".") and self.peek().kind == "op" and self.peek().value == "*":
                self.advance()
                self.advance()
                return {"expr": ("star", ".".join(parts)), "alias": None, "text": "*"}
            self.pos = save
        start = self.tok.start
        e = self.expr()
        end = self.tokens[self.pos - 1].end
        alias = None
        if self.accept_kw("AS"):
            alias = self.alias_name()
        elif self.tok.kind in ("ident", "qident", "str"):
            alias = self.alias_name()
        return {"expr": e, "alias": alias, "text": self.sql[start:end]}

    def alias_name(self):
        t = self.tok
        if t.kind in ("ident", "qident", "str"):
            self.advance()
            return t.value
        raise QueryError("Expected alias but found %s" % self.describe())

    def table_ref(self):
        if self.is_op("("):
            self.advance()
            if not self.starts_query() and not self.is_op("("):
                raise QueryError("Expected subquery after '(' in FROM but found %s"
                                 % self.describe())
            sub = self.query()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident("alias")
            elif self.tok.kind in ("ident", "qident"):
                alias = self.ident("alias")
            cols = None
            if alias is not None and self.is_op("(") and self.peek().kind in ("ident", "qident"):
                self.advance()
                cols = [self.ident("column name")]
                while self.accept_op(","):
                    cols.append(self.ident("column name"))
                self.expect_op(")")
            return ("derived", sub, alias, cols)
        parts = [self.ident("table name")]
        while self.accept_op("."):
            parts.append(self.ident("table name"))
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident("alias")
        elif self.tok.kind in ("ident", "qident"):
            alias = self.ident("alias")
        return ("table", name, alias)

    def order_item(self):
        e = self.expr()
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
        return (e, desc, nulls)

    # -- window specifications ---------------------------------------------
    def is_ident_word(self, word, k=0):
        t = self.peek(k) if k else self.tok
        return t.kind == "ident" and t.value.upper() == word

    def is_over(self):
        return self.is_ident_word("OVER")

    def window_spec(self):
        self.advance()  # OVER
        if not self.is_op("("):
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Expected '(' after OVER but found %s" % self.describe())
        self.advance()
        partition, order, frame = [], [], None
        try:
            if self.is_ident_word("PARTITION"):
                self.advance()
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
            raise WindowError("INVALID_WINDOW_SPEC", "Invalid window specification: %s" % e)
        if contains_win(partition) or contains_win(order):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "Window functions are not allowed inside a window specification")
        if self.tok.kind == "ident" and self.tok.value.upper() in ("ROWS", "RANGE", "GROUPS"):
            frame = self.frame_clause(order)
        if not self.is_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Unexpected %s in window specification" % self.describe())
        self.advance()
        return (partition, order, frame)

    def frame_clause(self, order):
        unit = self.advance().value.upper()
        if unit == "GROUPS":
            raise WindowError("FRAME_ERROR", "GROUPS frames are not supported")
        if self.is_ident_word("BETWEEN"):
            self.advance()
            start = self.frame_bound(unit)
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR",
                                  "Expected AND in frame clause but found %s" % self.describe())
            end = self.frame_bound(unit)
        else:
            start = self.frame_bound(unit)
            end = ("C", None)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if BOUND_RANK[start[0]] > BOUND_RANK[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        if unit == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
            if len(order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with offset requires exactly one ORDER BY column")
        return (unit, start, end)

    def frame_bound(self, unit):
        t = self.tok
        if self.is_ident_word("UNBOUNDED"):
            self.advance()
            if self.is_ident_word("PRECEDING"):
                self.advance()
                return ("UP", None)
            if self.is_ident_word("FOLLOWING"):
                self.advance()
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_ident_word("CURRENT"):
            self.advance()
            if not self.is_ident_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.advance()
            return ("C", None)
        neg = False
        if t.kind == "op" and t.value in ("-", "+") and self.peek().kind == "num":
            neg = t.value == "-"
            self.advance()
            t = self.tok
        if t.kind == "num":
            self.advance()
            val = -t.value if neg else t.value
            if val < 0:
                raise WindowError("FRAME_ERROR", "Frame offset must not be negative")
            if unit == "ROWS" and not isinstance(val, int):
                raise WindowError("FRAME_ERROR", "ROWS frame offset must be an integer")
            if self.is_ident_word("PRECEDING"):
                self.advance()
                return ("P", val)
            if self.is_ident_word("FOLLOWING"):
                self.advance()
                return ("F", val)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        raise WindowError("FRAME_ERROR", "Invalid frame bound %s" % self.describe())

    # -- expressions -------------------------------------------------------
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        left = self.and_expr()
        while self.accept_kw("OR"):
            left = ("or", left, self.and_expr())
        return left

    def and_expr(self):
        left = self.not_expr()
        while self.accept_kw("AND"):
            left = ("and", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept_kw("NOT"):
            return ("not", self.not_expr())
        return self.predicate()

    def predicate(self):
        left = self.additive()
        if self.tok.kind == "op" and self.tok.value in ("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            right = self.additive()
            return ("cmp", op, left, right)
        negated = False
        if self.is_kw("NOT") and ((self.peek().kind == "kw" and self.peek().value in ("LIKE", "IN"))
                                  or self.is_ident_word("BETWEEN", 1)):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            return ("like", left, self.additive(), negated)
        if self.is_ident_word("BETWEEN"):
            self.advance()
            lo = self.additive()
            self.expect_kw("AND")
            hi = self.additive()
            return ("between", left, lo, hi, negated)
        if self.accept_kw("IN"):
            self.expect_op("(")
            if self.starts_query():
                sub = self.query()
                self.expect_op(")")
                return ("subq", "in", sub, None, left, negated)
            items = [self.additive()]
            while self.accept_op(","):
                items.append(self.additive())
            self.expect_op(")")
            return ("in", left, items, negated)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-", "||"):
            op = self.advance().value
            left = ("arith", op, left, self.multiplicative())
        return left

    def multiplicative(self):
        left = self.unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = ("arith", op, left, self.unary())
        return left

    def unary(self):
        if self.is_op("-", "+") and self.peek().kind != "num":
            op = self.advance().value
            e = self.unary()
            return ("neg", e) if op == "-" else e
        return self.operand()

    def subquery_operand(self):
        self.expect_op("(")
        if not self.starts_query():
            raise QueryError("Expected subquery but found %s" % self.describe())
        sub = self.query()
        self.expect_op(")")
        return sub

    def operand(self):
        t = self.tok
        if t.kind == "op" and t.value == "(":
            if self.starts_query(1):
                sub = self.subquery_operand()
                return ("subq", "scalar", sub, None, None, False)
            self.advance()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "kw" and t.value == "EXISTS":
            self.advance()
            sub = self.subquery_operand()
            return ("subq", "exists", sub, None, None, False)
        if t.kind == "kw" and t.value == "CASE":
            self.advance()
            base = None
            if not self.is_kw("WHEN"):
                base = self.expr()
            parts = []
            while self.accept_kw("WHEN"):
                parts.append(self.expr())
                self.expect_kw("THEN")
                parts.append(self.expr())
            if not parts:
                raise QueryError("CASE requires at least one WHEN clause")
            other = None
            if self.accept_kw("ELSE"):
                other = self.expr()
            self.expect_kw("END")
            return ("case", base, parts, other)
        if t.kind == "op" and t.value in ("-", "+") and self.peek().kind == "num":
            self.advance()
            v = self.advance().value
            return ("lit", -v if t.value == "-" else v)
        if t.kind == "num":
            self.advance()
            return ("lit", t.value)
        if t.kind == "str":
            self.advance()
            return ("lit", t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return ("lit", None)
        if t.kind == "ident" and t.value.upper() in AGGREGATES and \
                self.peek().kind == "op" and self.peek().value == "(":
            func = self.advance().value.upper()
            self.advance()
            distinct = False
            if self.is_op("*"):
                if func != "COUNT":
                    raise QueryError("%s(*) is not allowed" % func)
                self.advance()
                arg = None
            else:
                if self.accept_kw("DISTINCT"):
                    distinct = True
                arg = self.expr()
                if contains_win(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested inside %s()" % func)
            self.expect_op(")")
            if arg is not None and arg[0] == "lit":
                raise QueryError("%s() requires a column reference" % func)
            filt = None
            if self.is_ident_word("FILTER") and self.peek().kind == "op" and \
                    self.peek().value == "(":
                self.advance()
                self.advance()
                self.expect_kw("WHERE")
                filt = self.expr()
                self.expect_op(")")
            if self.is_over():
                if filt is not None:
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "FILTER is not supported with window functions")
                return ("win", func, arg, distinct) + self.window_spec()
            return ("agg", func, arg, distinct, filt)
        if t.kind == "ident" and t.value.upper() in SCALAR_FUNCS and \
                self.peek().kind == "op" and self.peek().value == "(":
            func = self.advance().value.upper()
            self.advance()
            args = []
            if not self.is_op(")"):
                args.append(self.expr())
                while self.accept_op(","):
                    args.append(self.expr())
            self.expect_op(")")
            lo, hi = SCALAR_FUNCS[func]
            if len(args) < lo or (hi is not None and len(args) > hi):
                raise QueryError("Wrong number of arguments for %s()" % func)
            return ("func", func, args)
        if t.kind == "ident" and t.value.upper() in RANKING and \
                self.peek().kind == "op" and self.peek().value == "(":
            func = self.advance().value.upper()
            self.advance()
            if not self.is_op(")"):
                try:
                    args = [self.expr()]
                    while self.accept_op(","):
                        args.append(self.expr())
                except WindowError:
                    raise
                except QueryError:
                    args = []
                if contains_win(args):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "Window functions cannot be nested inside %s()" % func)
                raise WindowError("INVALID_WINDOW_SPEC", "%s() takes no arguments" % func)
            self.advance()
            if not self.is_over():
                raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
            return ("win", func, None, False) + self.window_spec()
        if t.kind in ("ident", "qident"):
            if t.kind == "ident" and self.peek().kind == "op" and self.peek().value == "(":
                raise QueryError("Unsupported function %s" % t.value)
            parts = [self.ident()]
            while self.is_op(".") and self.peek().kind in ("ident", "qident"):
                self.advance()
                parts.append(self.ident())
            if len(parts) == 1:
                return ("col", None, parts[0])
            return ("col", ".".join(parts[:-1]), parts[-1])
        raise QueryError("Unexpected %s" % self.describe())


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
DEC_RE = re.compile(r"^[+-]?(0|[1-9]\d*)?(\.\d+)?([eE][+-]?\d+)?$")


def is_int_text(s):
    return bool(INT_RE.match(s))


def is_num_text(s):
    if not s or not DEC_RE.match(s):
        return False
    return any(ch.isdigit() for ch in s.split("e")[0].split("E")[0])


FORMAT_EXTS = {".csv": "csv", ".tsv": "tsv", ".parquet": "parquet",
               ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl"}
COMPRESSION_EXTS = {".gz": "gz", ".gzip": "gz", ".bz2": "bz2"}


def classify_file(fn):
    """Return (base_name, format, compression) or None if unsupported."""
    lower = fn.lower()
    comp = None
    for ext, c in COMPRESSION_EXTS.items():
        if lower.endswith(ext):
            comp = c
            fn = fn[:-len(ext)]
            lower = lower[:-len(ext)]
            break
    for ext, fmt in FORMAT_EXTS.items():
        if lower.endswith(ext) and len(fn) > len(ext):
            return fn[:-len(ext)], fmt, comp
    return None


def discover_tables(root):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = classify_file(fn)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(os.path.join(dirpath, base), root)
            parts = rel.split(os.sep)
            name = ".".join(p.replace(".", "_") for p in parts)
            tables.setdefault(name, []).append((full, fmt, comp))
    return tables


class Table:
    def __init__(self, name, columns, rows):
        self.name = name
        self.columns = columns
        self.rows = rows


def read_bytes(path, comp):
    if comp == "gz":
        import gzip
        with gzip.open(path, "rb") as f:
            return f.read()
    if comp == "bz2":
        import bz2
        with bz2.open(path, "rb") as f:
            return f.read()
    with open(path, "rb") as f:
        return f.read()


def decode_text(data):
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.decode("utf-8")


class Text(str):
    """Marker for raw text cells coming from delimited files (need inference)."""
    __slots__ = ()


def read_delimited(path, data, delimiter):
    import io
    reader = csv.reader(io.StringIO(decode_text(data), newline=""), delimiter=delimiter)
    header = None
    for row in reader:
        if any(cell.strip() for cell in row):
            header = row
            break
    if header is None:
        raise QueryError("Invalid file %s: missing header" % path)
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise QueryError("Invalid file %s: empty column name in header" % path)
    raw = []
    ncol = len(header)
    for row in reader:
        if not row or (len(row) == 1 and row[0].strip() == "" and ncol > 1):
            continue
        if len(row) < ncol:
            row = row + [""] * (ncol - len(row))
        elif len(row) > ncol:
            row = row[:ncol]
        raw.append([None if (c.strip() == "" or c == "NULL") else Text(c) for c in row])
    return header, raw


def native_value(v):
    import datetime
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def records_to_table(path, records):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Invalid JSON file %s: expected objects as records" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[native_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def read_json(path, data, fmt):
    import json
    text = decode_text(data)
    obj = None
    if fmt == "json":
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None  # maybe JSON lines
    if obj is None:
        records = []
        for lineno, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except ValueError as e:
                raise QueryError("Invalid JSON in %s (line %d): %s" % (path, lineno, e))
        if fmt == "json" and len(records) == 1:
            obj = records[0]
        else:
            return records_to_table(path, records)
    if isinstance(obj, list):
        return records_to_table(path, obj)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, list) for v in obj.values()):
            lengths = {len(v) for v in obj.values()}
            if len(lengths) > 1:
                raise QueryError("Invalid JSON file %s: columns have different lengths" % path)
            n = lengths.pop() if lengths else 0
            columns = list(obj.keys())
            rows = [[native_value(obj[c][i]) for c in columns] for i in range(n)]
            return columns, rows
        if obj and all(isinstance(v, dict) for v in obj.values()):
            # {"col": {"0": v, "1": v}} (column-oriented with index)
            columns = list(obj.keys())
            index = []
            iseen = set()
            for c in columns:
                for k in obj[c]:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[native_value(obj[c].get(k)) for c in columns] for k in index]
            return columns, rows
        if "columns" in obj and "data" in obj and isinstance(obj["data"], list):
            columns = list(obj["columns"])
            rows = [[native_value(v) for v in r] for r in obj["data"]]
            return columns, rows
        return records_to_table(path, [obj])
    raise QueryError("Invalid JSON file %s: unsupported structure" % path)


def read_parquet(path, data):
    try:
        import pyarrow.parquet as pq
        import pyarrow as pa
    except ImportError:
        raise QueryError("Reading parquet files requires the pyarrow package")
    try:
        t = pq.read_table(pa.BufferReader(data))
    except Exception as e:
        raise QueryError("Cannot read parquet file %s: %s" % (path, e))
    columns = list(t.column_names)
    cols = [t.column(i).to_pylist() for i in range(len(columns))]
    rows = [[native_value(col[r]) for col in cols] for r in range(t.num_rows)]
    return columns, rows


def read_source(path, fmt, comp):
    try:
        data = read_bytes(path, comp)
        if fmt == "csv":
            return read_delimited(path, data, ",")
        if fmt == "tsv":
            return read_delimited(path, data, "\t")
        if fmt in ("json", "jsonl"):
            return read_json(path, data, fmt)
        if fmt == "parquet":
            return read_parquet(path, data)
    except QueryError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, csv.Error, ValueError) as e:
        raise QueryError("Cannot read %s: %s" % (path, e))
    raise QueryError("Unsupported file format for %s" % path)


def is_empty_source(path, comp):
    try:
        data = read_bytes(path, comp)
    except (OSError, EOFError):
        return False
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    return data.strip() == b""


class ShardedSources(list):
    """Source list coming from a --sharded glob (empty shards are skipped)."""


def load_table(name, sources):
    if isinstance(sources, str):
        sources = [(sources, "csv", None)]
    sharded = isinstance(sources, ShardedSources)
    header = None
    raw = []
    for path, fmt, comp in sources:
        if sharded and is_empty_source(path, comp):
            continue
        cols, rows = read_source(path, fmt, comp)
        cols = [str(c) for c in cols]
        if sharded and not cols and not rows:
            continue
        if len(set(cols)) != len(cols):
            raise QueryError("Duplicate column names in %s" % path)
        if header is None:
            header = cols
            first_path = path
            raw.extend(rows)
            continue
        if cols != header:
            if set(cols) != set(header):
                raise QueryError(
                    "Files for table %s have different columns: %s has [%s] but %s has [%s]"
                    % (name, first_path, ", ".join(header), path, ", ".join(cols)))
            pos = [cols.index(c) for c in header]
            rows = [[r[p] for p in pos] for r in rows]
        raw.extend(rows)

    if header is None:
        return Table(name, [], [])
    # Per-column type inference (only raw text cells need conversion)
    ncol = len(header)
    for ci in range(ncol):
        texts = []
        others = []
        for r in raw:
            v = r[ci]
            if v is None:
                continue
            (texts if isinstance(v, Text) else others).append(v)
        if not texts:
            continue
        stripped = [t.strip() for t in texts]
        other_int = all(isinstance(v, int) and not isinstance(v, bool) for v in others)
        other_num = all(is_number(v) for v in others)
        if other_int and all(is_int_text(s) for s in stripped):
            kind = "int"
        elif other_num and all(is_num_text(s) for s in stripped):
            kind = "dec"
        else:
            kind = "str"
        for r in raw:
            v = r[ci]
            if isinstance(v, Text):
                if kind == "int":
                    r[ci] = int(v.strip())
                elif kind == "dec":
                    r[ci] = Decimal(v.strip())
                else:
                    r[ci] = str(v)
    return Table(name, header, raw)


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

def is_number(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    if is_number(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if is_num_text(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def compare(a, b):
    """Return -1/0/1 for non-null a, b."""
    if is_number(a) and is_number(b):
        return (a > b) - (a < b)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    na, nb = to_number(a), to_number(b)
    if na is not None and nb is not None:
        return (na > nb) - (na < nb)
    sa, sb = format_value(a), format_value(b)
    return (sa > sb) - (sa < sb)


def norm_key(v):
    """Hashable normalized key for equality/grouping."""
    if v is None:
        return None
    if is_number(v):
        return ("n", v)
    if isinstance(v, str):
        n = to_number(v)
        if n is not None and v.strip() == v:
            return ("n", n)
        return ("s", v)
    return ("o", v)


def format_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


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


# ---------------------------------------------------------------------------
# Binding & evaluation
# ---------------------------------------------------------------------------

class Schema:
    def __init__(self, parent=None, ctx=None, env=None, tracker=None, lateral=None):
        self.cols = []  # list of (quals:set, name)
        self.parent = parent
        self.level = 0 if parent is None else parent.level + 1
        self.ctx = ctx
        self.env = env
        self.tracker = tracker
        self.lateral = lateral

    def add_table(self, quals, columns, primary=None):
        if not hasattr(self, "prims"):
            self.prims = []
        while len(self.prims) < len(self.cols):
            self.prims.append(None)
        for c in columns:
            self.cols.append((quals, c))
            self.prims.append(primary)

    def resolve(self, qual, name, missing_ok=False, strict=False):
        prims = getattr(self, "prims", [])

        def find(ci):
            res = []
            for i, (quals, cname) in enumerate(self.cols):
                if strict:
                    p = prims[i] if i < len(prims) else None
                    quals = {p} if p is not None else set()
                if (cname.lower() == name.lower()) if ci else (cname == name):
                    if qual is None or (qual.lower() in {q.lower() for q in quals} if ci else qual in quals):
                        res.append(i)
            return res
        res = find(False)
        if not res:
            res = find(True)
        ref = name if qual is None else "%s.%s" % (qual, name)
        if not res:
            if missing_ok:
                return None
            raise QueryError("Unknown column %s" % ref)
        if len(res) > 1:
            raise QueryError("Ambiguous column reference %s" % ref)
        return res[0]


class Tracker:
    """Records whether (and how) a subquery execution referenced enclosing queries."""
    __slots__ = ("correlated", "refs", "unknown")

    def __init__(self):
        self.correlated = False
        self.refs = set()   # (level, column index) of outer references
        self.unknown = 0    # nested subqueries not yet bound (refs may be incomplete)


class SubHolder:
    """Mutable, non-tuple payload of a bound subquery node (schema + result cache)."""
    __slots__ = ("schema", "cache", "query", "pending", "refs", "memo")

    def __init__(self, schema):
        self.schema = schema
        self.cache = None
        self.query = None
        self.refs = None
        self.memo = None
        self.pending = []
        cur = schema
        while cur is not None:
            if cur.tracker is not None:
                cur.tracker.unknown += 1
                self.pending.append(cur.tracker)
            cur = cur.parent


# Rows of the enclosing queries, indexed by schema level (for correlated references).
OUTER_ROWS = []


def resolve_column(schema, qual, name):
    for strict in ((True, False) if qual is not None and schema.parent is not None else (False,)):
        idx = schema.resolve(qual, name, missing_ok=True, strict=strict)
        if idx is not None:
            return ("cidx", idx)
        s = schema.parent
        while s is not None:
            idx = s.resolve(qual, name, missing_ok=True, strict=strict)
            if idx is not None:
                cur = schema
                while cur is not s:
                    if cur.tracker is not None:
                        cur.tracker.correlated = True
                        cur.tracker.refs.add((s.level, idx))
                    cur = cur.parent
                return ("outer", s.level, idx)
            s = s.parent
    ref = name if qual is None else "%s.%s" % (qual, name)
    cur = schema
    while cur is not None:
        lat = cur.lateral
        while lat is not None:
            if lat.resolve(qual, name, missing_ok=True) is not None:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    "Derived table cannot reference outer column %s" % ref)
            lat = lat.parent if lat.parent is not None else lat.lateral
        cur = cur.parent
    if schema.parent is not None:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "Unknown column %s in subquery" % ref)
    raise QueryError("Unknown column %s" % ref)


def bind(e, schema, allow_agg, clause, in_agg=False, allow_win=False, in_win=False):
    def b(x, agg=in_agg, win=in_win):
        if x is None:
            return None
        return bind(x, schema, allow_agg, clause, agg, allow_win, win)
    kind = e[0]
    if kind == "col":
        return resolve_column(schema, e[1], e[2])
    if kind in ("lit", "cidx", "outer"):
        return e
    if kind == "subq":
        h = SubHolder(schema)
        h.query = e[2]
        return ("subq", e[1], e[2], h, b(e[4]), e[5])
    if kind == "arith":
        return ("arith", e[1], b(e[2]), b(e[3]))
    if kind == "neg":
        return ("neg", b(e[1]))
    if kind == "between":
        return ("between", b(e[1]), b(e[2]), b(e[3]), e[4])
    if kind == "case":
        return ("case", b(e[1]), [b(x) for x in e[2]], b(e[3]))
    if kind == "func":
        return ("func", e[1], [b(x) for x in e[2]])
    if kind == "win":
        if in_win or in_agg:
            raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested")
        if not allow_win:
            raise WindowError("INVALID_WINDOW_SPEC",
                              "Window functions are not allowed in %s" % clause)
        arg = None if e[2] is None else b(e[2], win=True)
        part = [b(x, win=True) for x in e[4]]
        order = [(b(x, win=True), desc, nulls) for x, desc, nulls in e[5]]
        return ("win", e[1], arg, e[3], part, order, e[6])
    if kind == "agg":
        if not allow_agg:
            raise QueryError("Aggregate functions are not allowed in %s" % clause)
        if in_agg:
            raise QueryError("Nested aggregate functions are not allowed")
        arg = None if e[2] is None else b(e[2], agg=True)
        filt = None if len(e) < 5 or e[4] is None else b(e[4], agg=True)
        return ("agg", e[1], arg, e[3], filt)
    if kind == "cmp":
        return ("cmp", e[1], b(e[2]), b(e[3]))
    if kind in ("and", "or"):
        return (kind, b(e[1]), b(e[2]))
    if kind == "not":
        return ("not", b(e[1]))
    if kind == "like":
        return ("like", b(e[1]), b(e[2]), e[3])
    if kind == "isnull":
        return ("isnull", b(e[1]), e[2])
    if kind == "in":
        return ("in", b(e[1]), [b(x) for x in e[2]], e[3])
    raise QueryError("Unsupported expression in %s" % clause)


def win_parts(e):
    """Sub-expressions of a window node (argument, partition and order expressions)."""
    parts = [] if e[2] is None else [e[2]]
    parts.extend(e[4])
    parts.extend(x[0] for x in e[5])
    return parts


def collect_windows(e, acc):
    if isinstance(e, tuple):
        if e and e[0] == "win":
            acc.append(e)
            return acc
        for x in e:
            if isinstance(x, (tuple, list)):
                collect_windows(x, acc)
    elif isinstance(e, list):
        for x in e:
            collect_windows(x, acc)
    return acc


def replace_windows(e, mapping):
    if not isinstance(e, tuple):
        return e
    if e and e[0] == "win":
        return ("cidx", mapping[id(e)])
    out = [e[0]]
    for part in e[1:]:
        if isinstance(part, tuple):
            out.append(replace_windows(part, mapping))
        elif isinstance(part, list):
            out.append([replace_windows(x, mapping) for x in part])
        else:
            out.append(part)
    return tuple(out)


def has_agg(e):
    if not isinstance(e, tuple):
        return False
    if e[0] == "agg":
        return True
    if e[0] == "win":
        return any(has_agg(x) for x in win_parts(e))
    for part in e[1:]:
        if isinstance(part, tuple) and has_agg(part):
            return True
        if isinstance(part, list) and any(has_agg(x) for x in part):
            return True
    return False


def free_columns(e, acc):
    """Column indices referenced outside of aggregates."""
    if not isinstance(e, tuple):
        return acc
    if e[0] == "cidx":
        acc.add(e[1])
        return acc
    if e[0] == "agg":
        return acc
    if e[0] == "win":
        for x in win_parts(e):
            free_columns(x, acc)
        return acc
    for part in e[1:]:
        if isinstance(part, tuple):
            free_columns(part, acc)
        elif isinstance(part, list):
            for x in part:
                free_columns(x, acc)
    return acc


def substitute_aliases(e, aliases, schema, prefer_alias):
    """Replace bare identifiers that refer to SELECT aliases."""
    if not isinstance(e, tuple):
        return e
    if e[0] == "col" and e[1] is None:
        key = e[2]
        match = aliases.get(key)
        if match is None:
            for k, v in aliases.items():
                if k.lower() == key.lower():
                    match = v
                    break
        if match is not None:
            if prefer_alias:
                return match
            try:
                schema.resolve(None, key)
                return e
            except QueryError:
                return match
        return e
    if e[0] in ("agg", "win"):
        return e
    out = [e[0]]
    for part in e[1:]:
        if isinstance(part, tuple):
            out.append(substitute_aliases(part, aliases, schema, prefer_alias))
        elif isinstance(part, list):
            out.append([substitute_aliases(x, aliases, schema, prefer_alias) for x in part])
        else:
            out.append(part)
    return tuple(out)


def truthy(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_number(v):
        return v != 0
    return bool(v)


def evaluate(e, row, group=None):
    kind = e[0]
    if kind == "cidx":
        return None if row is None else row[e[1]]
    if kind == "lit":
        return e[1]
    if kind == "agg":
        return aggregate(e, group if group is not None else ([row] if row is not None else []))
    if kind == "cmp":
        a = evaluate(e[2], row, group)
        b = evaluate(e[3], row, group)
        if a is None or b is None:
            return None
        c = compare(a, b)
        op = e[1]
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
    if kind == "and":
        a = truthy(evaluate(e[1], row, group))
        if a is False:
            return False
        b = truthy(evaluate(e[2], row, group))
        if b is False:
            return False
        if a is None or b is None:
            return None
        return True
    if kind == "or":
        a = truthy(evaluate(e[1], row, group))
        if a is True:
            return True
        b = truthy(evaluate(e[2], row, group))
        if b is True:
            return True
        if a is None or b is None:
            return None
        return False
    if kind == "not":
        a = truthy(evaluate(e[1], row, group))
        return None if a is None else (not a)
    if kind == "like":
        v = evaluate(e[1], row, group)
        p = evaluate(e[2], row, group)
        if v is None or p is None:
            return None
        res = like_to_regex(format_value(p)).fullmatch(format_value(v)) is not None
        return (not res) if e[3] else res
    if kind == "isnull":
        v = evaluate(e[1], row, group)
        return (v is not None) if e[2] else (v is None)
    if kind == "in":
        v = evaluate(e[1], row, group)
        if v is None:
            return None
        found = False
        saw_null = False
        for item in e[2]:
            x = evaluate(item, row, group)
            if x is None:
                saw_null = True
            elif compare(v, x) == 0:
                found = True
                break
        if found:
            res = True
        elif saw_null:
            return None
        else:
            res = False
        return (not res) if e[3] else res
    if kind == "outer":
        r = OUTER_ROWS[e[1]] if e[1] < len(OUTER_ROWS) else None
        return None if r is None else r[e[2]]
    if kind == "arith":
        return arith(e[1], evaluate(e[2], row, group), evaluate(e[3], row, group))
    if kind == "neg":
        v = evaluate(e[1], row, group)
        if v is None:
            return None
        n = to_number(v)
        if n is None:
            raise QueryError("Cannot negate non-numeric value %r" % format_value(v))
        return -n
    if kind == "between":
        v = evaluate(e[1], row, group)
        lo = evaluate(e[2], row, group)
        hi = evaluate(e[3], row, group)
        if v is None or lo is None or hi is None:
            return None
        res = compare(v, lo) >= 0 and compare(v, hi) <= 0
        return (not res) if e[4] else res
    if kind == "case":
        base = None if e[1] is None else evaluate(e[1], row, group)
        parts = e[2]
        for k in range(0, len(parts), 2):
            if e[1] is None:
                hit = truthy(evaluate(parts[k], row, group)) is True
            else:
                w = evaluate(parts[k], row, group)
                hit = base is not None and w is not None and compare(base, w) == 0
            if hit:
                return evaluate(parts[k + 1], row, group)
        return None if e[3] is None else evaluate(e[3], row, group)
    if kind == "func":
        return scalar_func(e[1], [evaluate(a, row, group) for a in e[2]])
    if kind == "subq":
        return eval_subquery(e, row, group)
    raise QueryError("Cannot evaluate expression")


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return format_value(a) + format_value(b)
    na, nb = to_number(a), to_number(b)
    if na is None or nb is None:
        bad = a if na is None else b
        raise QueryError("Arithmetic requires numeric values, got %r" % format_value(bad))
    if op == "+":
        return na + nb
    if op == "-":
        return na - nb
    if op == "*":
        return na * nb
    if nb == 0:
        return None
    if op == "%":
        if isinstance(na, int) and isinstance(nb, int):
            r = abs(na) % abs(nb)
            return -r if na < 0 else r
        return Decimal(na) % Decimal(nb)
    if isinstance(na, int) and isinstance(nb, int) and na % nb == 0:
        return na // nb
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = 15
        r = Decimal(na) / Decimal(nb)
    r = r.normalize()
    return Decimal(0) if r == 0 else r


def scalar_func(func, args):
    if func == "COALESCE":
        for a in args:
            if a is not None:
                return a
        return None
    if func == "NULLIF":
        a, b = args
        if a is not None and b is not None and compare(a, b) == 0:
            return None
        return a
    v = args[0]
    if v is None:
        return None
    if func in ("UPPER", "LOWER"):
        s = format_value(v)
        return s.upper() if func == "UPPER" else s.lower()
    if func == "LENGTH":
        return len(format_value(v))
    n = to_number(v)
    if n is None:
        raise QueryError("%s() requires numeric values, got %r" % (func, format_value(v)))
    if func == "ABS":
        return abs(n)
    digits = 0
    if len(args) > 1 and args[1] is not None:
        digits = int(to_number(args[1]) or 0)
    if isinstance(n, int) and digits >= 0:
        return n
    from decimal import ROUND_HALF_UP
    r = Decimal(n).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    return r


def run_subquery(holder, row):
    if holder.cache is not None:
        return holder.cache
    schema = holder.schema
    key = None
    if holder.refs is not None:
        vals = []
        for lvl, idx in holder.refs:
            r = row if lvl == schema.level else (OUTER_ROWS[lvl] if lvl < len(OUTER_ROWS) else None)
            vals.append(None if r is None else norm_key(r[idx]))
        key = tuple(vals)
        hit = holder.memo.get(key)
        if hit is not None:
            return hit
    tracker = Tracker()
    saved = OUTER_ROWS[schema.level:]
    del OUTER_ROWS[schema.level:]
    while len(OUTER_ROWS) < schema.level:
        OUTER_ROWS.append(None)
    OUTER_ROWS.append(row)
    try:
        res = run_query(holder.query, schema.ctx, schema.env, schema, tracker)
    finally:
        del OUTER_ROWS[schema.level:]
        OUTER_ROWS.extend(saved)
    if holder.pending:
        for t in holder.pending:
            t.unknown -= 1
        holder.pending = []
    if not tracker.correlated:
        holder.cache = res
    elif key is not None:
        holder.memo[key] = res
    elif tracker.unknown == 0:
        holder.refs = sorted(tracker.refs)
        holder.memo = {}
        vals = []
        for lvl, idx in holder.refs:
            r = row if lvl == schema.level else (OUTER_ROWS[lvl] if lvl < len(OUTER_ROWS) else None)
            vals.append(None if r is None else norm_key(r[idx]))
        holder.memo[tuple(vals)] = res
    return res


def eval_subquery(e, row, group):
    _, mode, qast, holder, left, neg = e
    headers, rows = run_subquery(holder, row)
    if mode == "exists":
        return bool(rows)
    if len(headers) != 1:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                            "Subquery must return exactly one column, got %d" % len(headers))
    if mode == "scalar":
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                "Scalar subquery returned %d rows" % len(rows))
        return rows[0][0] if rows else None
    # IN (subquery)
    if not rows:
        return bool(neg)
    v = evaluate(left, row, group)
    if v is None:
        return None
    found = False
    saw_null = False
    for r in rows:
        x = r[0]
        if x is None:
            saw_null = True
        elif compare(v, x) == 0:
            found = True
            break
    if found:
        res = True
    elif saw_null:
        return None
    else:
        res = False
    return (not res) if neg else res


def numeric_arg(func, v):
    n = to_number(v)
    if n is None:
        raise QueryError("%s() requires numeric values, got %r" % (func, format_value(v)))
    return n


def avg_value(total, count):
    if not count:
        return None
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = 15
        r = Decimal(total) / Decimal(count)
    r = r.normalize()
    if r == 0:
        return Decimal(0)
    return r


def aggregate(e, rows):
    func, arg, distinct = e[1], e[2], e[3]
    if len(e) > 4 and e[4] is not None:
        rows = [r for r in rows if truthy(evaluate(e[4], r)) is True]
    if arg is None:
        return len(rows)
    vals = [evaluate(arg, r) for r in rows]
    vals = [v for v in vals if v is not None]
    if distinct:
        seen = set()
        uniq = []
        for v in vals:
            k = norm_key(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        vals = uniq
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            total = total + numeric_arg(func, v)
        return total if func == "SUM" else avg_value(total, len(vals))
    best = vals[0]
    for v in vals[1:]:
        c = compare(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def sort_cmp(a, b, specs):
    for (va, vb), (desc, nulls) in zip(zip(a, b), specs):
        if va is None and vb is None:
            continue
        nulls_first = (not desc) if nulls is None else (nulls == "FIRST")
        if va is None:
            return -1 if nulls_first else 1
        if vb is None:
            return 1 if nulls_first else -1
        c = compare(va, vb)
        if c:
            return -c if desc else c
    return 0


# ---------------------------------------------------------------------------
# Window functions
# ---------------------------------------------------------------------------

def _row_frames(m, frame, peer_start, peer_end, keys, order_spec):
    """Return list of (lo, hi) frame bounds for each position in a partition of size m."""
    unit, start, end = frame
    frames = []
    num_keys = None
    if unit == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
        desc, nulls = order_spec
        num_keys = []
        for k in keys:
            if k is None:
                num_keys.append(None)
                continue
            n = to_number(k)
            if n is None:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with offset requires a numeric ORDER BY column")
            num_keys.append(n)
        inf_sign = -1 if nulls == "FIRST" else 1
    for i in range(m):
        if unit == "ROWS":
            def pos(bound, is_end):
                kind, off = bound
                if kind == "UP":
                    return 0
                if kind == "UF":
                    return m
                base = i + (1 if is_end else 0)
                if kind == "C":
                    return base
                return base - off if kind == "P" else base + off
            lo, hi = pos(start, False), pos(end, True)
        else:
            def dist(q):
                kq = num_keys[q]
                if kq is None:
                    return None
                d = kq - num_keys[i]
                return -d if desc else d

            def rpos(bound, is_end):
                kind, off = bound
                if kind == "UP":
                    return 0
                if kind == "UF":
                    return m
                if kind == "C" or num_keys[i] is None:
                    return peer_end[i] if is_end else peer_start[i]
                limit = -off if kind == "P" else off
                if not is_end:
                    for q in range(m):
                        d = dist(q)
                        if (inf_sign < 0 and d is None) or (d is not None and d < limit):
                            continue
                        return q
                    return m
                last = -1
                for q in range(m):
                    d = dist(q)
                    if d is None:
                        if inf_sign < 0:
                            continue
                        break
                    if d <= limit:
                        last = q
                return last + 1
            lo, hi = rpos(start, False), rpos(end, True)
        lo = max(0, min(lo, m))
        hi = max(0, min(hi, m))
        frames.append((lo, hi) if lo < hi else (lo, lo))
    return frames


def _frame_aggregate(func, distinct, star, vals, frames):
    m = len(vals)
    out = [None] * m
    incremental = not distinct and all(lo == 0 for lo, _ in frames) and \
        all(frames[k][1] <= frames[k + 1][1] for k in range(m - 1))
    if incremental:
        upto = 0
        cnt = 0
        total = 0
        best = None
        for k, (lo, hi) in enumerate(frames):
            while upto < hi:
                v = vals[upto]
                upto += 1
                if v is None:
                    continue
                cnt += 1
                if func in ("SUM", "AVG"):
                    total = total + numeric_arg(func, v)
                elif func in ("MIN", "MAX"):
                    if best is None:
                        best = v
                    else:
                        c = compare(v, best)
                        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                            best = v
            if func == "COUNT":
                out[k] = hi if star else cnt
            elif func == "SUM":
                out[k] = total if cnt else None
            elif func == "AVG":
                out[k] = avg_value(total, cnt)
            else:
                out[k] = best
        return out
    for k, (lo, hi) in enumerate(frames):
        if star:
            out[k] = hi - lo
            continue
        sel = [v for v in vals[lo:hi] if v is not None]
        if distinct:
            seen = set()
            uniq = []
            for v in sel:
                nk = norm_key(v)
                if nk not in seen:
                    seen.add(nk)
                    uniq.append(v)
            sel = uniq
        if func == "COUNT":
            out[k] = len(sel)
        elif not sel:
            out[k] = None
        elif func in ("SUM", "AVG"):
            total = 0
            for v in sel:
                total = total + numeric_arg(func, v)
            out[k] = total if func == "SUM" else avg_value(total, len(sel))
        else:
            best = sel[0]
            for v in sel[1:]:
                c = compare(v, best)
                if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                    best = v
            out[k] = best
    return out


def compute_windows(wins, n, ev):
    """Compute the values of each window node for n input units.

    ev(expr, i) evaluates expr in the context of unit i. Returns a list (one per window)
    of per-unit value lists.
    """
    perm = list(range(n))
    results = []
    for w in wins:
        _, func, arg, distinct, part, order, frame = w
        # partitioning (NULL keys form their own partition)
        parts = {}
        porder = []
        for i in perm:
            vals = [ev(p, i) for p in part]
            k = tuple(norm_key(v) for v in vals)
            if k not in parts:
                parts[k] = []
                porder.append((k, vals))
            parts[k].append(i)
        if part:
            pspecs = [(False, "LAST")] * len(part)
            porder.sort(key=functools.cmp_to_key(lambda a, b: sort_cmp(a[1], b[1], pspecs)))
        ospecs = [(desc, nulls or "LAST") for _, desc, nulls in order]
        okeys = {}
        if order:
            for i in perm:
                okeys[i] = [ev(e, i) for e, _, _ in order]
        out = [None] * n
        new_perm = []
        for k, _vals in porder:
            idxs = parts[k]
            if order:
                idxs = sorted(idxs, key=functools.cmp_to_key(
                    lambda a, b: sort_cmp(okeys[a], okeys[b], ospecs)))
            new_perm.extend(idxs)
            m = len(idxs)
            # peer groups
            peer_start = [0] * m
            peer_end = [m] * m
            if order:
                s0 = 0
                for p in range(1, m + 1):
                    if p == m or sort_cmp(okeys[idxs[p - 1]], okeys[idxs[p]], ospecs) != 0:
                        for q in range(s0, p):
                            peer_start[q] = s0
                            peer_end[q] = p
                        s0 = p
            if func in RANKING:
                rank = dense = 0
                for p, i in enumerate(idxs):
                    if p == 0 or peer_start[p] == p:
                        rank = p + 1
                        dense += 1
                    if func == "ROW_NUMBER":
                        out[i] = p + 1
                    elif func == "RANK":
                        out[i] = rank
                    else:
                        out[i] = dense
                continue
            if frame is None:
                frames = [(0, peer_end[p]) for p in range(m)]
            else:
                keys = [okeys[i][0] for i in idxs] if order else [None] * m
                frames = _row_frames(m, frame, peer_start, peer_end, keys,
                                     ospecs[0] if ospecs else (False, "LAST"))
            star = arg is None
            vals = [1 if star else ev(arg, i) for i in idxs]
            agg = _frame_aggregate(func, distinct, star, vals, frames)
            for p, i in enumerate(idxs):
                out[i] = agg[p]
        perm = new_perm
        results.append(out)
    return results


MAX_RECURSION_ITERATIONS = 1000
MAX_RECURSIVE_ROWS = 1000000


class Context:
    def __init__(self, tables):
        self.tables = tables
        self.cache = {}

    def file_table(self, name):
        tables = self.tables
        path = tables.get(name)
        if path is None:
            for k, v in tables.items():
                if k.lower() == name.lower():
                    path, name = v, k
                    break
        if path is None:
            alt = name.replace("/", ".")
            path = tables.get(alt)
        if path is None:
            return None
        if name not in self.cache:
            self.cache[name] = load_table(name, path)
        return self.cache[name]


class CteDef:
    def __init__(self, d, env, recursive):
        self.name = d["name"]
        self.columns = d["columns"]
        self.query = d["query"]
        self.env = env
        self.recursive = recursive
        self.table = None
        self.busy = False
        self.working = None


class CteEnv:
    def __init__(self, parent, defs, recursive):
        self.parent = parent
        self.defs = {}
        for d in defs:
            self.defs[d["name"].lower()] = CteDef(d, self, recursive)

    def lookup(self, name):
        env = self
        while env is not None:
            d = env.defs.get(name.lower())
            if d is not None:
                return d
            env = env.parent
        return None


def get_table(name, ctx, env):
    d = env.lookup(name) if env is not None else None
    if d is not None:
        if d.working is not None:
            return d.working
        if d.table is not None:
            return d.table
        if d.busy:
            ft = ctx.file_table(name)
            if ft is not None and not d.recursive:
                return ft
            raise CTEError("CYCLIC_REFERENCE",
                           "CTE %s references itself cyclically" % d.name)
        materialize_cte(d, ctx)
        return d.table
    t = ctx.file_table(name)
    if t is None:
        if env is not None:
            raise CTEError("CTE_NOT_FOUND", "Unknown table or CTE %s" % name)
        raise QueryError("Unknown table %s" % name)
    return t


def refs_name(node, name):
    """Whether an (unbound) AST references table name `name`."""
    if isinstance(node, dict):
        return any(refs_name(v, name) for v in node.values())
    if isinstance(node, (list, tuple)):
        if isinstance(node, tuple) and len(node) >= 2 and node[0] == "table" and \
                isinstance(node[1], str) and node[1].lower() == name.lower():
            return True
        return any(refs_name(x, name) for x in node)
    return False


def union_terms(body):
    """Flatten a UNION chain into [(term, all_flag)] or None if not a pure UNION chain."""
    if body.get("type") == "setop" and body["op"] == "UNION" and \
            not body.get("order") and body.get("limit") is None and body.get("offset") is None:
        left = union_terms(body["left"])
        if left is None:
            left = [(body["left"], True)]
        return left + [(body["right"], body["all"])]
    return None


def cte_columns(d, headers):
    if d.columns is None:
        return list(headers)
    if len(d.columns) != len(headers):
        raise CTEError("INVALID_CTE_SYNTAX",
                       "CTE %s has %d columns in its column list but its query returns %d"
                       % (d.name, len(d.columns), len(headers)))
    return list(d.columns)


def materialize_cte(d, ctx):
    d.busy = True
    try:
        q = d.query
        body = q["body"] if q.get("with") is None else None
        self_ref = d.recursive and refs_name(q, d.name)
        if not self_ref:
            headers, rows = run_query(q, ctx, d.env, None, None)
            d.table = Table(d.name, cte_columns(d, headers), rows)
            return
        terms = union_terms(body) if body is not None else None
        if not terms:
            raise CTEError("INVALID_CTE_SYNTAX",
                           "Recursive CTE %s must have the form anchor UNION [ALL] recursive term"
                           % d.name)
        anchors = [(t, a) for t, a in terms if not refs_name(t, d.name)]
        recs = [(t, a) for t, a in terms if refs_name(t, d.name)]
        if not anchors or refs_name(terms[0][0], d.name):
            raise CTEError("INVALID_CTE_SYNTAX",
                           "Recursive CTE %s requires a non-recursive anchor term first" % d.name)
        distinct = not all(a for t, a in terms[1:])
        cols = None
        all_rows = []
        seen = set()

        def add(rows, ncols, out):
            for r in rows:
                if len(r) != ncols:
                    raise CTEError("INVALID_CTE_SYNTAX",
                                   "Terms of recursive CTE %s return different numbers of columns"
                                   % d.name)
                if distinct:
                    k = tuple(norm_key(v) for v in r)
                    if k in seen:
                        continue
                    seen.add(k)
                out.append(list(r))

        working = []
        for t, _ in anchors:
            headers, rows = run_body(t, ctx, d.env, None, None)
            if cols is None:
                cols = cte_columns(d, headers)
            elif len(headers) != len(cols):
                raise CTEError("INVALID_CTE_SYNTAX",
                               "Terms of recursive CTE %s return different numbers of columns"
                               % d.name)
            add(rows, len(cols), working)
        all_rows.extend(working)
        iterations = 0
        while working:
            iterations += 1
            if iterations > MAX_RECURSION_ITERATIONS or len(all_rows) > MAX_RECURSIVE_ROWS:
                raise CTEError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %s exceeded the maximum recursion depth of %d"
                               % (d.name, MAX_RECURSION_ITERATIONS))
            d.working = Table(d.name, cols, working)
            new = []
            for t, _ in recs:
                headers, rows = run_body(t, ctx, d.env, None, None)
                if len(headers) != len(cols):
                    raise CTEError("INVALID_CTE_SYNTAX",
                                   "Terms of recursive CTE %s return different numbers of columns"
                                   % d.name)
                add(rows, len(cols), new)
            d.working = None
            all_rows.extend(new)
            working = new
        d.table = Table(d.name, cols, all_rows)
    finally:
        d.busy = False
        d.working = None


def run_query(q, ctx, env, parent_schema, tracker, lateral=None):
    if q.get("type") == "query":
        if q.get("with"):
            env = CteEnv(env, q["with"], q.get("recursive", False))
        return run_body(q["body"], ctx, env, parent_schema, tracker, lateral)
    return run_body(q, ctx, env, parent_schema, tracker, lateral)


def run_body(node, ctx, env, parent_schema, tracker, lateral=None):
    t = node.get("type")
    if t == "query":
        return run_query(node, ctx, env, parent_schema, tracker, lateral)
    if t == "select":
        return execute(node, ctx, env, parent_schema, tracker, lateral)
    # set operation
    lh, lrows = run_body(node["left"], ctx, env, parent_schema, tracker, lateral)
    headers = lh
    if node["op"] is None:
        rows = [list(r) for r in lrows]
    else:
        rh, rrows = run_body(node["right"], ctx, env, parent_schema, tracker, lateral)
        if len(rh) != len(lh):
            raise QueryError("Each %s query must have the same number of columns" % node["op"])
        op = node["op"]
        key = lambda r: tuple(norm_key(v) for v in r)
        if op == "UNION":
            rows = [list(r) for r in lrows] + [list(r) for r in rrows]
            if not node["all"]:
                rows = dedupe(rows)
        elif op == "INTERSECT":
            if node["all"]:
                counts = {}
                for r in rrows:
                    counts[key(r)] = counts.get(key(r), 0) + 1
                rows = []
                for r in lrows:
                    k = key(r)
                    if counts.get(k, 0) > 0:
                        counts[k] -= 1
                        rows.append(list(r))
            else:
                rk = set(key(r) for r in rrows)
                rows = dedupe([list(r) for r in lrows if key(r) in rk])
        else:  # EXCEPT
            if node["all"]:
                counts = {}
                for r in rrows:
                    counts[key(r)] = counts.get(key(r), 0) + 1
                rows = []
                for r in lrows:
                    k = key(r)
                    if counts.get(k, 0) > 0:
                        counts[k] -= 1
                    else:
                        rows.append(list(r))
            else:
                rk = set(key(r) for r in rrows)
                rows = dedupe([list(r) for r in lrows if key(r) not in rk])
    order = node.get("order") or []
    if order:
        specs = []
        idxs = []
        for e, desc, nulls in order:
            idx = None
            if e[0] == "lit" and isinstance(e[1], int):
                if e[1] < 1 or e[1] > len(headers):
                    raise QueryError("ORDER BY position %d is out of range" % e[1])
                idx = e[1] - 1
            elif e[0] == "col":
                for i, h in enumerate(headers):
                    if h == e[2]:
                        idx = i
                        break
                if idx is None:
                    for i, h in enumerate(headers):
                        if h.lower() == e[2].lower():
                            idx = i
                            break
            if idx is None:
                raise QueryError("ORDER BY on a set operation must reference an output column")
            idxs.append(idx)
            specs.append((desc, nulls))
        rows.sort(key=functools.cmp_to_key(
            lambda a, b: sort_cmp([a[i] for i in idxs], [b[i] for i in idxs], specs)))
    offset = node.get("offset") or 0
    if offset:
        rows = rows[offset:]
    if node.get("limit") is not None:
        rows = rows[:node["limit"]]
    return headers, rows


def dedupe(rows):
    seen = set()
    out = []
    for r in rows:
        k = tuple(norm_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def execute(q, ctx, env=None, parent_schema=None, tracker=None, lateral=None):
    schema = Schema(parent_schema, ctx, env, tracker, lateral)
    seen_quals = set()

    def quals_for(tname, alias):
        quals = set()
        if alias is not None:
            quals.add(alias)
        if tname is not None:
            quals.add(tname)  # lenient: allow full table name too
        q_primary = alias or tname
        if q_primary is not None:
            if q_primary.lower() in seen_quals:
                raise QueryError("Duplicate table alias %s" % q_primary)
            seen_quals.add(q_primary.lower())
        return quals

    def source(tref):
        if tref[0] == "derived":
            _, sub, alias, cols = tref
            headers, rows = run_query(sub, ctx, env, None, None, lateral=schema)
            if cols is not None:
                if len(cols) != len(headers):
                    raise QueryError("Derived table %s has %d columns but %d names were given"
                                     % (alias, len(headers), len(cols)))
                headers = list(cols)
            return Table(alias or "subquery", headers, rows), quals_for(None, alias)
        _, tname, alias = tref
        t = get_table(tname, ctx, env)
        return t, quals_for(tname, alias)

    def primary(tref):
        return tref[2] if tref[2] is not None or tref[0] == "derived" else tref[1]

    if q["from"] is None:
        rows = [[]]
    else:
        t, quals = source(q["from"])
        schema.add_table(quals, t.columns, primary(q["from"]))
        rows = [list(r) for r in t.rows]

    for jtype, jref, cond in q["joins"]:
        jt, jquals = source(jref)
        left_width = len(schema.cols)
        schema.add_table(jquals, jt.columns, primary(jref))
        right_width = len(jt.columns)
        right_rows = jt.rows
        bcond = bind(cond, schema, False, "JOIN ON") if cond is not None else None
        new_rows = []
        left_null = [None] * left_width
        right_null = [None] * right_width
        right_matched = [False] * len(right_rows)

        hash_keys = None
        if bcond is not None and bcond[0] == "cmp" and bcond[1] == "=" and \
                bcond[2][0] == "cidx" and bcond[3][0] == "cidx":
            a, b = bcond[2][1], bcond[3][1]
            if a < left_width <= b:
                hash_keys = (a, b - left_width)
            elif b < left_width <= a:
                hash_keys = (b, a - left_width)

        if hash_keys is not None:
            li, ri = hash_keys
            index = {}
            for j, rr in enumerate(right_rows):
                k = norm_key(rr[ri])
                if k is not None:
                    index.setdefault(k, []).append(j)
            for lr in rows:
                k = norm_key(lr[li])
                matches = index.get(k, []) if k is not None else []
                for j in matches:
                    right_matched[j] = True
                    new_rows.append(lr + list(right_rows[j]))
                if not matches and jtype in ("LEFT", "FULL"):
                    new_rows.append(lr + right_null)
        else:
            for lr in rows:
                matched = False
                for j, rr in enumerate(right_rows):
                    combined = lr + list(rr)
                    if bcond is None or truthy(evaluate(bcond, combined)) is True:
                        matched = True
                        right_matched[j] = True
                        new_rows.append(combined)
                if not matched and jtype in ("LEFT", "FULL"):
                    new_rows.append(lr + right_null)
        if jtype in ("RIGHT", "FULL"):
            for j, rr in enumerate(right_rows):
                if not right_matched[j]:
                    new_rows.append(left_null + list(rr))
        rows = new_rows

    # WHERE
    if q["where"] is not None:
        w = bind(q["where"], schema, False, "WHERE")
        rows = [r for r in rows if truthy(evaluate(w, r)) is True]

    # SELECT list expansion
    items = []  # (name, bound_expr)
    for it in q["select"]:
        e = it["expr"]
        if e[0] == "star":
            qual = e[1]
            found = False
            for i, (quals, cname) in enumerate(schema.cols):
                if qual is None or qual in quals or qual.lower() in {x.lower() for x in quals}:
                    items.append((cname, ("cidx", i), None))
                    found = True
            if not found and qual is not None:
                raise QueryError("Unknown table %s in %s.*" % (qual, qual))
            continue
        be = bind(e, schema, True, "SELECT", allow_win=True)
        if it["alias"] is not None:
            name = it["alias"]
        elif e[0] == "col":
            name = e[2]
        else:
            name = it["text"]
        items.append((name, be, e))

    aliases = {}
    for it in q["select"]:
        if it["alias"] is not None and it["expr"][0] != "star":
            aliases.setdefault(it["alias"], it["expr"])

    group_exprs = []
    for g in q["group"]:
        if g[0] == "lit" and isinstance(g[1], int) and not isinstance(g[1], bool):
            pos = g[1]
            if pos < 1 or pos > len(items):
                raise QueryError("GROUP BY position %d is out of range" % pos)
            be = items[pos - 1][1]
        else:
            g2 = substitute_aliases(g, aliases, schema, False)
            if has_agg(g2):
                raise QueryError("Aggregate functions are not allowed in GROUP BY")
            be = bind(g2, schema, False, "GROUP BY")
        group_exprs.append(be)

    having = None
    if q["having"] is not None:
        h = substitute_aliases(q["having"], aliases, schema, False)
        having = bind(h, schema, True, "HAVING")

    # ORDER BY specs
    order_specs = []  # (kind, payload, desc, nulls)
    for e, desc, nulls in q["order"]:
        if e[0] == "lit" and isinstance(e[1], int):
            pos = e[1]
            if pos < 1 or pos > len(items):
                raise QueryError("ORDER BY position %d is out of range" % pos)
            order_specs.append(("out", pos - 1, desc, nulls))
            continue
        if e[0] == "col" and e[1] is None:
            idx = None
            for i, it in enumerate(items):
                if it[0] == e[2]:
                    idx = i
                    break
            if idx is None:
                for i, it in enumerate(items):
                    if it[0].lower() == e[2].lower():
                        idx = i
                        break
            if idx is not None:
                order_specs.append(("out", idx, desc, nulls))
                continue
        order_specs.append(("expr", bind(e, schema, True, "ORDER BY", allow_win=True), desc, nulls))

    grouped = bool(group_exprs) or any(has_agg(it[1]) for it in items) or \
        (having is not None) or any(s[0] == "expr" and has_agg(s[1]) for s in order_specs)

    results = []  # (out_values, order_values)
    if grouped:
        group_cols = set()
        for g in group_exprs:
            free_columns(g, group_cols)
        allowed = set(g[1] for g in group_exprs if g[0] == "cidx")

        def check(be, clause):
            if be is None:
                return
            bad = free_columns(be, set()) - allowed
            if bad:
                i = sorted(bad)[0]
                quals, cname = schema.cols[i]
                raise QueryError(
                    "Column %s must appear in the GROUP BY clause or be used in an aggregate function (%s)"
                    % (cname, clause))
        for name, be, _ in items:
            check(be, "SELECT")
        check(having, "HAVING")
        for s in order_specs:
            if s[0] == "expr":
                check(s[1], "ORDER BY")

        groups = {}
        order = []
        for r in rows:
            key = tuple(norm_key(evaluate(g, r)) for g in group_exprs)
            if key not in groups:
                groups[key] = []
                order.append((key, [evaluate(g, r) for g in group_exprs]))
            groups[key].append(r)
        if not group_exprs and not order:
            order.append(((), []))
            groups[()] = []
        if not q["order"] and group_exprs:
            # deterministic output: sort groups by their key values
            specs = [(False, None)] * len(group_exprs)
            order.sort(key=functools.cmp_to_key(lambda a, b: sort_cmp(a[1], b[1], specs)))
        units = []  # (first_row, group_rows)
        for key, _vals in order:
            grows = groups[key]
            first = grows[0] if grows else None
            if having is not None and truthy(evaluate(having, first, grows)) is not True:
                continue
            units.append((first, grows))
    else:
        units = [(r, None) for r in rows]

    # Window functions
    width = len(schema.cols)
    wins = []
    for _, be, _ in items:
        collect_windows(be, wins)
    for sp in order_specs:
        if sp[0] == "expr":
            collect_windows(sp[1], wins)
    out_exprs = [be for _, be, _ in items]
    ord_exprs = [sp[1] if sp[0] == "expr" else None for sp in order_specs]
    if wins:
        wvals = compute_windows(
            wins, len(units),
            lambda e, i: evaluate(e, units[i][0], units[i][1]))
        mapping = {id(w): width + j for j, w in enumerate(wins)}
        out_exprs = [replace_windows(be, mapping) for be in out_exprs]
        ord_exprs = [None if e is None else replace_windows(e, mapping) for e in ord_exprs]
        new_units = []
        for i, (first, grows) in enumerate(units):
            base = list(first) if first is not None else [None] * width
            new_units.append((base + [wv[i] for wv in wvals], grows))
        units = new_units

    for first, grows in units:
        out = [evaluate(be, first, grows) for be in out_exprs]
        ov = [out[s[1]] if s[0] == "out" else evaluate(oe, first, grows)
              for s, oe in zip(order_specs, ord_exprs)]
        results.append((out, ov))

    if q["distinct"]:
        seen = set()
        uniq = []
        for out, ov in results:
            k = tuple(norm_key(v) for v in out)
            if k not in seen:
                seen.add(k)
                uniq.append((out, ov))
        results = uniq

    if order_specs:
        specs = [(s[2], s[3]) for s in order_specs]
        results.sort(key=functools.cmp_to_key(lambda a, b: sort_cmp(a[1], b[1], specs)))

    offset = q["offset"] or 0
    if offset:
        results = results[offset:]
    if q["limit"] is not None:
        results = results[:q["limit"]]

    headers = [it[0] for it in items]
    return headers, [out for out, _ in results]


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(headers, rows):
    def cell(s):
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")
    hdr = [cell(h) for h in headers]
    body = [[cell(format_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in hdr]
    for r in body:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql_arg(arg):
    candidate = arg.strip()
    if candidate and "\n" not in candidate and len(candidate) < 4096:
        try:
            if os.path.isfile(candidate):
                with open(candidate, encoding="utf-8-sig") as f:
                    return f.read()
        except OSError as e:
            raise QueryError("Cannot read SQL file %s: %s" % (candidate, e))
    return arg


def parse_sharded(spec, data_dir):
    import glob as globmod
    if "=" not in spec:
        raise QueryError("Invalid --sharded value %r: expected <table_name>=<glob path>" % spec)
    tname, pattern = spec.split("=", 1)
    tname = tname.strip()
    if not tname or not pattern:
        raise QueryError("Invalid --sharded value %r: expected <table_name>=<glob path>" % spec)
    pattern = os.path.expanduser(pattern)
    matches = [m for m in globmod.glob(pattern, recursive=True) if os.path.isfile(m)]
    if not matches and not os.path.isabs(pattern):
        alt = os.path.join(data_dir, pattern)
        matches = [m for m in globmod.glob(alt, recursive=True) if os.path.isfile(m)]
    sources = ShardedSources()
    for path in sorted(matches):
        info = classify_file(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        sources.append((path, fmt, comp))
    return tname, sources


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        if not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty SQL query")
        q = Parser(sql).parse()
        tables = discover_tables(args.data)
        for spec in args.sharded:
            tname, sources = parse_sharded(spec, args.data)
            for k in list(tables):
                if k.lower() == tname.lower():
                    del tables[k]
            tables[tname] = sources
        headers, rows = run_query(q, Context(tables), None, None, None)
        if args.out:
            write_csv(args.out, headers, rows)
        sys.stdout.write(to_markdown(headers, rows) + "\n")
    except TypedError as e:
        sys.stderr.write("Error: %s: %s: %s\n" % (e.group, e.kind, e))
        return e.code
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: query is too deeply nested\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
