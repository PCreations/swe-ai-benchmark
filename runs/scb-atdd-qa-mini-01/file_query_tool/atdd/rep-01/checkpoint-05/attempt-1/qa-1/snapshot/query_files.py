#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of CSV/TSV/JSON/JSONL/Parquet files
(optionally gz/bz2 compressed)."""
import argparse
import bz2
import csv
import decimal
import glob
import gzip
import io
import json
import os
import re
import sys


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""
    exit_code = 3

    def __init__(self, kind, msg):
        super().__init__(f"WINDOW_ERROR: {kind}: {msg}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""
    exit_code = 4

    def __init__(self, kind, msg):
        super().__init__(f"CTE_ERROR: {kind}: {msg}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""
    exit_code = 5

    def __init__(self, kind, msg):
        super().__init__(f"SUBQUERY_ERROR: {kind}: {msg}")
        self.kind = kind


# ---------------------------------------------------------------- tokenizer
KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "CROSS",
    "WITH", "RECURSIVE", "UNION", "ALL", "CASE", "WHEN", "THEN", "ELSE", "END",
    "BETWEEN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
SCALAR_FUNCS = {"COALESCE", "IFNULL", "NULLIF", "ABS", "ROUND", "UPPER", "LOWER", "LENGTH"}

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>|\|\||\+|-|/|%)
  | (?P<punct>[(),.*;])
""", re.VERBOSE | re.DOTALL)


class Tok:
    __slots__ = ("kind", "value", "text")

    def __init__(self, kind, value, text):
        self.kind, self.value, self.text = kind, value, text

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks, pos = [], 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character at position {pos}: {sql[pos]!r}")
        pos = m.end()
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            continue
        if kind == "num":
            toks.append(Tok("num", float(text) if "." in text else int(text), text))
        elif kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), text))
        elif kind == "qid":
            toks.append(Tok("id", text[1:-1].replace('""', '"'), text))
        elif kind == "id":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, text))
            else:
                toks.append(Tok("id", text, text))
        elif kind == "op":
            toks.append(Tok("op", "!=" if text == "<>" else text, text))
        else:
            toks.append(Tok("punct", text, text))
    while toks and toks[-1].kind == "punct" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, ""))
    return toks


# ---------------------------------------------------------------- AST
class Col:
    def __init__(self, parts):
        self.parts = parts  # list of identifier strings
        self.resolved = None  # (depth, table_index, column_index)
        self.alias_idx = None  # fallback: index of a SELECT output (HAVING)

    def label(self):
        return self.parts[-1]


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, text, distinct=False, filt=None):
        self.func, self.arg, self.text = func, arg, text  # arg None => *
        self.distinct, self.filter = distinct, filt


class Window:
    """func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, text, partition, order, frame, filt=None):
        self.func, self.arg, self.text = func, arg, text  # arg None => * / no arg
        self.partition = partition  # list of exprs
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, (kind, n), (kind, n))
        self.filter = filt
        self.values = None


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, expr):
        self.expr = expr


class Neg:
    def __init__(self, expr):
        self.expr = expr


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class InList:
    def __init__(self, expr, items):
        self.expr, self.items = expr, items


class Between:
    def __init__(self, expr, lo, hi):
        self.expr, self.lo, self.hi = expr, lo, hi


class Func:
    def __init__(self, name, args):
        self.name, self.args = name, args


class Case:
    def __init__(self, operand, whens, default):
        self.operand, self.whens, self.default = operand, whens, default


class SubqueryExpr:
    """Base for expression subqueries; .plan is attached during planning."""
    query = None
    plan = None


class ScalarSub(SubqueryExpr):
    def __init__(self, query):
        self.query = query


class Exists(SubqueryExpr):
    def __init__(self, query):
        self.query = query


class InSub(SubqueryExpr):
    def __init__(self, expr, query):
        self.expr, self.query = expr, query


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class AliasRef:
    """Reference to a SELECT output column by alias (ORDER BY / HAVING)."""

    def __init__(self, index):
        self.index = index


def children(e):
    """Direct sub-expressions (never descends into subquery bodies)."""
    if isinstance(e, BinOp):
        return [e.left, e.right]
    if isinstance(e, (Not, Neg, IsNull)):
        return [e.expr]
    if isinstance(e, InList):
        return [e.expr] + list(e.items)
    if isinstance(e, InSub):
        return [e.expr]
    if isinstance(e, Between):
        return [e.expr, e.lo, e.hi]
    if isinstance(e, Func):
        return list(e.args)
    if isinstance(e, Case):
        out = [] if e.operand is None else [e.operand]
        for c, v in e.whens:
            out += [c, v]
        if e.default is not None:
            out.append(e.default)
        return out
    if isinstance(e, Agg):
        return [c for c in (e.arg, e.filter) if c is not None]
    if isinstance(e, Window):
        out = window_children(e)
        if e.filter is not None:
            out.append(e.filter)
        return out
    return []


def window_children(e):
    out = [] if e.arg is None else [e.arg]
    out.extend(e.partition)
    out.extend(x for x, _ in e.order)
    return out


def contains_window(e):
    if isinstance(e, Window):
        return True
    return any(contains_window(c) for c in children(e))


def collect_windows(e, out):
    if isinstance(e, Window):
        out.append(e)
    else:
        for c in children(e):
            collect_windows(c, out)
    return out


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    return any(contains_agg(c) for c in children(e))


def walk_subqueries(e, fn):
    if e is None:
        return
    if isinstance(e, SubqueryExpr):
        fn(e.query)
    for c in children(e):
        walk_subqueries(c, fn)


def select_exprs(q):
    out = [e for e, _, _ in q["select"] if not isinstance(e, Star)]
    out += [c for _, _, c in q["joins"] if c is not None]
    out += [q["where"], q["having"]]
    out += [e for e, _ in q.get("order") or []]
    return [e for e in out if e is not None]


def query_parts(q, on_table, on_query, on_alias=None):
    """Visit table references / nested queries of q (one level)."""
    t = q["type"]
    if t == "with":
        for _, _, body in q["ctes"]:
            on_query(body)
        on_query(q["body"])
    elif t == "compound":
        for x in q["terms"]:
            on_query(x)
    else:
        items = []
        if q["from"] is not None:
            items.append(q["from"])
        items += [j[1] for j in q["joins"]]
        for it in items:
            if on_alias is not None:
                on_alias(it[2] if it[2] else it[1])
            if it[0] == "table":
                on_table(it[1])
            else:
                on_query(it[1])
        for e in select_exprs(q):
            walk_subqueries(e, on_query)


def referenced_tables(q, out=None):
    out = set() if out is None else out
    query_parts(q, lambda n: out.add(n.lower()), lambda s: referenced_tables(s, out))
    return out


def nested_aliases(q, out=None, top=True):
    """Table names / aliases declared in subqueries nested in q."""
    out = set() if out is None else out

    def on_query(s):
        nested_aliases(s, out, False)

    def on_alias(a):
        if not top:
            out.add(a.lower())

    query_parts(q, lambda n: None, on_query, on_alias)
    return out


# ---------------------------------------------------------------- parser
class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    def peek(self, off=0):
        return self.toks[min(self.i + off, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        if self.i < len(self.toks) - 1:
            self.i += 1
        return t

    def is_kw(self, *kws, off=0):
        t = self.peek(off)
        return t.kind == "kw" and t.value in kws

    def accept_kw(self, kw):
        if self.is_kw(kw):
            self.i += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            raise QueryError(f"Expected {kw} but found {self.peek().text or 'end of query'!r}")

    def is_punct(self, p, off=0):
        t = self.peek(off)
        return t.kind == "punct" and t.value == p

    def is_op(self, *ops, off=0):
        t = self.peek(off)
        return t.kind == "op" and t.value in ops

    def expect_punct(self, p):
        if not self.is_punct(p):
            raise QueryError(f"Expected {p!r} but found {self.peek().text or 'end of query'!r}")
        self.i += 1

    def ident(self):
        t = self.next()
        if t.kind != "id":
            raise QueryError(f"Expected identifier but found {t.text or 'end of query'!r}")
        return t.value

    def _is_word(self, w, off=0):
        t = self.peek(off)
        return t.kind in ("id", "kw") and t.text.upper() == w

    def _accept_word(self, w):
        if self._is_word(w):
            self.i += 1
            return True
        return False

    def span_text(self, a, b):
        out = ""
        for t in self.toks[a:b]:
            if out and not (t.kind == "punct" and t.value in ".),") and not out.endswith(("(", ".")):
                out += " "
            out += t.text
        return out

    # ------------------------------------------------ statements
    def parse(self):
        q = self.query()
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.peek().text!r}")
        return q

    def query(self):
        if self.is_kw("WITH"):
            return self.with_clause()
        return self.compound()

    def with_clause(self):
        self.i += 1
        recursive = self.accept_kw("RECURSIVE")
        ctes, names = [], set()

        def bad(msg):
            raise CteError("INVALID_CTE_SYNTAX", msg)

        while True:
            t = self.peek()
            if t.kind != "id":
                bad(f"expected CTE name but found {t.text or 'end of query'!r}")
            self.i += 1
            name = t.value
            cols = None
            if self.is_punct("("):
                self.i += 1
                cols = []
                while True:
                    c = self.peek()
                    if c.kind != "id":
                        bad(f"expected column name in column list of {name}")
                    self.i += 1
                    cols.append(c.value)
                    if self.is_punct(","):
                        self.i += 1
                        continue
                    if not self.is_punct(")"):
                        bad(f"expected ')' after column list of {name}")
                    self.i += 1
                    break
                if len({c.lower() for c in cols}) != len(cols):
                    bad(f"duplicate column name in column list of {name}")
            if not self.accept_kw("AS"):
                bad(f"expected AS after CTE name {name}")
            if not self.is_punct("("):
                bad(f"expected '(' after AS in definition of {name}")
            self.i += 1
            if not self.is_kw("SELECT", "WITH"):
                bad(f"CTE {name} must contain a SELECT statement")
            body = self.query()
            if not self.is_punct(")"):
                bad(f"expected ')' to close definition of {name} but found "
                    f"{self.peek().text or 'end of query'!r}")
            self.i += 1
            if name.lower() in names:
                bad(f"CTE name {name} specified more than once")
            names.add(name.lower())
            ctes.append((name, cols, body))
            if self.is_punct(","):
                self.i += 1
                continue
            break
        if not self.is_kw("SELECT"):
            bad(f"expected main SELECT after WITH clause but found "
                f"{self.peek().text or 'end of query'!r}")
        body = self.compound()
        return {"type": "with", "recursive": recursive, "ctes": ctes, "body": body}

    def compound(self):
        terms, ops = [self.select_core()], []
        while self.accept_kw("UNION"):
            ops.append("ALL" if self.accept_kw("ALL") else "DISTINCT")
            terms.append(self.select_core())
        tail = self.order_limit()
        if len(terms) == 1:
            terms[0].update(tail)
            return terms[0]
        q = {"type": "compound", "terms": terms, "ops": ops}
        q.update(tail)
        return q

    def order_limit(self):
        q = {"order": []}
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                e = self.expr()
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                q["order"].append((e, desc))
                if not self.is_punct(","):
                    break
                self.i += 1
        q["limit"] = self.nonneg_int() if self.accept_kw("LIMIT") else None
        q["offset"] = self.nonneg_int() if self.accept_kw("OFFSET") else None
        if q["limit"] is None and self.accept_kw("LIMIT"):
            q["limit"] = self.nonneg_int()
        return q

    def select_core(self):
        q = {"type": "select"}
        self.expect_kw("SELECT")
        q["distinct"] = self.accept_kw("DISTINCT")
        items = [self.select_item()]
        while self.is_punct(","):
            self.i += 1
            items.append(self.select_item())
        q["select"] = items
        q["from"] = None
        q["joins"] = []
        if self.accept_kw("FROM"):
            q["from"] = self.from_item()
            while True:
                kind = None
                if self.is_punct(","):
                    self.i += 1
                    q["joins"].append(("CROSS", self.from_item(), None))
                    continue
                if self.is_kw("CROSS"):
                    self.i += 1
                    self.expect_kw("JOIN")
                    q["joins"].append(("CROSS", self.from_item(), None))
                    continue
                if self.is_kw("INNER"):
                    self.i += 1
                    kind = "INNER"
                elif self.is_kw("LEFT", "RIGHT", "FULL"):
                    kind = self.next().value
                    self.accept_kw("OUTER")
                elif self.is_kw("JOIN"):
                    kind = "INNER"
                if kind is None:
                    break
                self.expect_kw("JOIN")
                tref = self.from_item()
                self.expect_kw("ON")
                cond = self.expr()
                q["joins"].append((kind, tref, cond))
        q["where"] = self.expr() if self.accept_kw("WHERE") else None
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.column_ref())
            while self.is_punct(","):
                self.i += 1
                q["group"].append(self.column_ref())
        q["having"] = self.expr() if self.accept_kw("HAVING") else None
        q["order"], q["limit"], q["offset"] = [], None, None
        return q

    def nonneg_int(self):
        t = self.next()
        if t.kind != "num" or not isinstance(t.value, int):
            raise QueryError("LIMIT/OFFSET requires a non-negative integer")
        return t.value

    def _alias(self):
        if self.accept_kw("AS"):
            return self.ident()
        if self.peek().kind == "id":
            return self.ident()
        return None

    def from_item(self):
        if self.is_punct("("):
            self.i += 1
            if not self.is_kw("SELECT", "WITH"):
                raise QueryError(f"Expected subquery but found {self.peek().text or 'end of query'!r}")
            sub = self.query()
            self.expect_punct(")")
            alias = self._alias()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "derived table subquery in FROM requires an alias")
            return ("sub", sub, alias)
        parts = [self.ident()]
        while self.is_punct("."):
            self.i += 1
            parts.append(self.ident())
        return ("table", ".".join(parts), self._alias())

    def select_item(self):
        if self.is_punct("*"):
            self.i += 1
            return (Star(), None, "*")
        # qualifier.*
        j = 0
        while self.peek(j).kind == "id" and self.is_punct(".", off=j + 1):
            j += 2
        if j and self.is_punct("*", off=j):
            parts = []
            for _ in range(j // 2):
                parts.append(self.ident())
                self.i += 1
            self.i += 1
            return (Star(".".join(parts)), None, "*")
        start = self.i
        e = self.expr()
        text = self.span_text(start, self.i)
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind not in ("id", "str"):
                raise QueryError("Expected alias after AS")
            alias = t.value
        elif self.peek().kind == "id":
            alias = self.ident()
        return (e, alias, text)

    def column_ref(self):
        parts = [self.ident()]
        while self.is_punct("."):
            self.i += 1
            parts.append(self.ident())
        return Col(parts)

    # ------------------------------------------------ expressions
    def expr(self):
        left = self.and_expr()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.and_expr())
        return left

    bool_expr = expr

    def and_expr(self):
        left = self.not_expr()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.not_expr())
        return left

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.predicate()

    @staticmethod
    def _is_in_word(t):
        # IN is recognised contextually (unquoted identifier) so that a column
        # literally named "in" can still be referenced elsewhere.
        return t.kind == "id" and t.text.upper() == "IN"

    def _in_rhs(self, left):
        self.expect_punct("(")
        if self.is_kw("SELECT", "WITH"):
            sub = self.query()
            self.expect_punct(")")
            return InSub(left, sub)
        items = [self.additive()]
        while self.is_punct(","):
            self.i += 1
            items.append(self.additive())
        self.expect_punct(")")
        return InList(left, items)

    def predicate(self):
        left = self.additive()
        t = self.peek()
        if t.kind == "op" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.i += 1
            return BinOp(t.value, left, self.additive())
        if self._is_in_word(t):
            self.i += 1
            return self._in_rhs(left)
        if self.is_kw("NOT") and self._is_in_word(self.peek(1)):
            self.i += 2
            return Not(self._in_rhs(left))
        if self.is_kw("NOT") and self.is_kw("LIKE", off=1):
            self.i += 2
            return Not(BinOp("LIKE", left, self.additive()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.additive())
        neg = False
        if self.is_kw("NOT") and self.is_kw("BETWEEN", off=1):
            self.i += 1
            neg = True
        if self.accept_kw("BETWEEN"):
            lo = self.additive()
            self.expect_kw("AND")
            hi = self.additive()
            b = Between(left, lo, hi)
            return Not(b) if neg else b
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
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
        while self.is_punct("*") or self.is_op("/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.unary())
        return left

    def unary(self):
        if self.is_op("-"):
            self.i += 1
            e = self.unary()
            if isinstance(e, Lit) and isinstance(e.value, (int, float)):
                return Lit(-e.value)
            return Neg(e)
        if self.is_op("+"):
            self.i += 1
            return self.unary()
        return self.primary()

    operand = additive

    def primary(self):
        t = self.peek()
        if t.kind == "num":
            self.i += 1
            return Lit(t.value)
        if t.kind == "str":
            self.i += 1
            return Lit(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.i += 1
            return Lit(None)
        if t.kind == "kw" and t.value == "CASE":
            return self.case_expr()
        if self.is_punct("("):
            self.i += 1
            if self.is_kw("SELECT", "WITH"):
                sub = self.query()
                self.expect_punct(")")
                return ScalarSub(sub)
            e = self.expr()
            self.expect_punct(")")
            return e
        if t.kind == "id" and t.text.upper() == "EXISTS" and self.is_punct("(", off=1):
            self.i += 2
            if not self.is_kw("SELECT", "WITH"):
                raise QueryError("EXISTS requires a subquery")
            sub = self.query()
            self.expect_punct(")")
            return Exists(sub)
        if t.kind == "id" and t.text.upper() in ("TRUE", "FALSE") and not self.is_punct(".", off=1):
            self.i += 1
            return Lit(t.text.upper() == "TRUE")
        if t.kind == "id" and t.value.upper() in RANKING and self.is_punct("(", off=1):
            func = t.value.upper()
            self.i += 2
            self.expect_punct(")")
            if not self._is_word("OVER"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            return self.window_spec(func, None, f"{func}()")
        if t.kind == "id" and t.value.upper() in AGGREGATES and self.is_punct("(", off=1):
            return self.aggregate()
        if t.kind == "id" and t.value.upper() in SCALAR_FUNCS and self.is_punct("(", off=1):
            name = t.value.upper()
            self.i += 2
            args = []
            if not self.is_punct(")"):
                args.append(self.expr())
                while self.is_punct(","):
                    self.i += 1
                    args.append(self.expr())
            self.expect_punct(")")
            return Func(name, args)
        if t.kind == "id":
            return self.column_ref()
        raise QueryError(f"Unexpected token {t.text or 'end of query'!r}")

    def case_expr(self):
        self.i += 1
        operand = None if self.is_kw("WHEN") else self.expr()
        whens = []
        while self.accept_kw("WHEN"):
            c = self.expr()
            self.expect_kw("THEN")
            whens.append((c, self.expr()))
        if not whens:
            raise QueryError("CASE requires at least one WHEN")
        default = self.expr() if self.accept_kw("ELSE") else None
        self.expect_kw("END")
        return Case(operand, whens, default)

    def aggregate(self):
        func = self.peek().value.upper()
        self.i += 2
        start = self.i
        distinct = self.accept_kw("DISTINCT")
        if self.is_punct("*"):
            if func != "COUNT":
                raise QueryError(f"{func}(*) is not supported")
            self.i += 1
            arg = None
        else:
            arg = self.expr()
        text = f"{func}({self.span_text(start, self.i)})"
        self.expect_punct(")")
        filt = None
        if self._is_word("FILTER") and self.is_punct("(", off=1):
            fstart = self.i
            self.i += 2
            self.expect_kw("WHERE")
            filt = self.expr()
            self.expect_punct(")")
            text = f"{text} {self.span_text(fstart, self.i)}"
            if contains_agg(filt) or contains_window(filt):
                raise QueryError("Aggregate or window functions are not allowed in FILTER")
        if self._is_word("OVER"):
            if contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested inside window functions")
            if distinct:
                raise WindowError("INVALID_WINDOW_SPEC", "DISTINCT is not supported in window functions")
            return self.window_spec(func, arg, text, filt)
        if contains_window(arg):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions cannot be used inside aggregate functions")
        if contains_agg(arg):
            raise QueryError(f"Aggregate functions cannot be nested: {text}")
        return Agg(func, arg, text, distinct, filt)

    def window_spec(self, func, arg, text, filt=None):
        start = self.i
        self.i += 1  # OVER
        if not self.is_punct("("):
            raise WindowError("INVALID_WINDOW_SPEC", "expected '(' after OVER")
        self.i += 1
        partition, order, frame = [], [], None

        def win_operand():
            e = self.additive()
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be used inside a window specification")
            return e

        if self._accept_word("PARTITION"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after PARTITION")
            partition.append(win_operand())
            while self.is_punct(","):
                self.i += 1
                partition.append(win_operand())
        if self.accept_kw("ORDER"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after ORDER")
            while True:
                e = win_operand()
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                order.append((e, desc))
                if not self.is_punct(","):
                    break
                self.i += 1
        if self._is_word("ROWS") or self._is_word("RANGE"):
            frame = self.frame_clause()
        if not self.is_punct(")"):
            t = self.peek()
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"unexpected {t.text or 'end of query'!r} in window specification")
        self.i += 1
        text = f"{text} {self.span_text(start, self.i)}"
        if func in RANKING and arg is not None:
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
        return Window(func, arg, text, partition, order, frame, filt)

    def frame_bound(self):
        if self._accept_word("UNBOUNDED"):
            if self._accept_word("PRECEDING"):
                return ("UP", None)
            if self._accept_word("FOLLOWING"):
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self._accept_word("CURRENT"):
            if not self._accept_word("ROW"):
                raise WindowError("FRAME_ERROR", "expected ROW after CURRENT")
            return ("CR", 0)
        t = self.peek()
        if t.kind == "num":
            self.i += 1
            if self._accept_word("PRECEDING"):
                return ("P", t.value)
            if self._accept_word("FOLLOWING"):
                return ("F", t.value)
            raise WindowError("FRAME_ERROR", f"expected PRECEDING or FOLLOWING after {t.text}")
        raise WindowError("FRAME_ERROR", f"invalid frame bound {t.text or 'end of query'!r}")

    def frame_clause(self):
        mode = self.next().text.upper()
        if self._accept_word("BETWEEN"):
            lo = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "expected AND in frame BETWEEN clause")
            hi = self.frame_bound()
        else:
            lo = self.frame_bound()
            hi = ("CR", 0)
        if lo[0] == "UF":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if hi[0] == "UP":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")

        def pos(b):
            k, n = b
            if k == "UP":
                return float("-inf")
            if k == "UF":
                return float("inf")
            if k == "CR":
                return 0
            if mode == "ROWS" and not isinstance(n, int):
                raise WindowError("FRAME_ERROR", "ROWS frame offsets must be integers")
            return -n if k == "P" else n

        if pos(lo) > pos(hi):
            raise WindowError("FRAME_ERROR", "frame start cannot be after frame end")
        return (mode, lo, hi)



# ---------------------------------------------------------------- data loading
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


FORMAT_EXTS = (".csv", ".tsv", ".json", ".jsonl", ".parquet")
COMPRESSION_EXTS = (".gz", ".bz2")


def split_table_file(fname):
    """Return (stem, fmt, compression) for a supported data file, else None."""
    low = fname.lower()
    comp = None
    for c in COMPRESSION_EXTS:
        if low.endswith(c):
            comp = c[1:]
            low = low[: -len(c)]
            fname = fname[: -len(c)]
            break
    for ext in FORMAT_EXTS:
        if low.endswith(ext) and len(low) > len(ext):
            return fname[: -len(ext)], ext[1:], comp
    return None


def load_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError(f"Data directory not found: {data_dir}")
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            info = split_table_file(fname)
            if info is None:
                continue
            stem, fmt, comp = info
            path = os.path.join(root, fname)
            rel_dir = os.path.relpath(root, data_dir)
            stem = stem.replace(".", "_")
            parts = [] if rel_dir == "." else [p.replace(".", "_") for p in rel_dir.split(os.sep)]
            name = ".".join(parts + [stem])
            tables.setdefault(name.lower(), []).append((path, fmt, comp))
    for files in tables.values():
        files.sort(key=lambda f: f[0])
    return tables


def parse_sharded(specs):
    """Parse '<table>=<glob>' specs into {table_lower: [(path, fmt, comp), ...]}."""
    result = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec!r}")
        files = []
        for path in sorted(glob.glob(pattern)):
            if not os.path.isfile(path):
                continue
            info = split_table_file(os.path.basename(path))
            if info is None:
                continue
            files.append((path, info[1], info[2]))
        result.setdefault(name.lower(), []).extend(files)
    for files in result.values():
        files.sort(key=lambda f: f[0])
    return result


def read_bytes(path, comp):
    if comp == "gz":
        with gzip.open(path, "rb") as fh:
            return fh.read()
    if comp == "bz2":
        with bz2.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def decode_text(data, path):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise QueryError(f"File is not valid UTF-8 text: {path}")


# Cell values in delimited files that denote SQL NULL: an empty cell, or the
# literal NULL marker (as used in the spec's sample data, e.g. manager_id NULL).
_NULL_CELLS = frozenset(("", "NULL", "null"))


def read_delimited(text, path, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError(f"Invalid file (no header): {path}")
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise QueryError(f"Invalid file (no header): {path}")
    rows = []
    try:
        for rec in reader:
            if not rec:
                continue
            rec = rec + [""] * (len(header) - len(rec))
            rows.append([None if v in _NULL_CELLS else v for v in rec[: len(header)]])
    except csv.Error as exc:
        raise QueryError(f"Invalid file {path}: {exc}")
    return header, rows


def records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON table (expected objects): {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[rec.get(k) for k in header] for rec in records]
    return header, rows


def read_json(text, path):
    try:
        obj = json.loads(text)
    except ValueError as exc:
        raise QueryError(f"Invalid JSON file {path}: {exc}")
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, list) for v in obj.values()):
            header = list(obj.keys())
            n = max(len(v) for v in obj.values())
            cols = [v + [None] * (n - len(v)) for v in obj.values()]
            return header, [list(r) for r in zip(*cols)] if header else []
        if obj and all(isinstance(v, dict) for v in obj.values()):
            return records_to_table(list(obj.values()), path)
        return records_to_table([obj], path)
    raise QueryError(f"Invalid JSON table: {path}")


def read_jsonl(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as exc:
            raise QueryError(f"Invalid JSONL file {path} (line {lineno}): {exc}")
    return records_to_table(records, path)


def read_parquet(data, path):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        table = pq.read_table(io.BytesIO(data), use_threads=False, pre_buffer=False)
    except Exception as exc:  # pyarrow raises many error types
        raise QueryError(f"Invalid Parquet file {path}: {exc}")
    header = list(table.column_names)
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = [list(r) for r in zip(*cols)] if cols else []
    return header, rows


def read_file(path, fmt, comp, allow_empty=False):
    data = read_bytes(path, comp)
    if allow_empty and not data.strip():
        return None  # empty shard: contributes no rows and no schema
    if fmt == "parquet":
        return read_parquet(data, path)
    text = decode_text(data, path)
    if fmt == "csv":
        return read_delimited(text, path, ",")
    if fmt == "tsv":
        return read_delimited(text, path, "\t")
    if fmt == "json":
        return read_json(text, path)
    return read_jsonl(text, path)


def normalize_value(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if v != v else v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def read_table(files, allow_empty=False):
    header = None
    rows = []
    for path, fmt, comp in files:
        res = read_file(path, fmt, comp, allow_empty)
        if res is None:
            continue
        h, r = res
        if header is None:
            header, first = h, path
        elif h != header:
            raise QueryError(
                f"Column mismatch between {first} {header} and {path} {h}"
            )
        rows.extend(r)
    if header is None:
        return [], []
    for r in rows:
        for i, v in enumerate(r):
            r[i] = normalize_value(v)
    # infer numeric columns: numbers stay numbers; numeric strings are converted
    for ci in range(len(header)):
        nums = []
        ok = True
        for r in rows:
            v = r[ci]
            if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
                nums.append(v)
                continue
            n = parse_number(v.strip()) if isinstance(v, str) else None
            if n is None:
                ok = False
                break
            nums.append(n)
        if ok:
            for r, n in zip(rows, nums):
                r[ci] = n
    return header, rows


# ---------------------------------------------------------------- evaluation
class Schema:
    def __init__(self):
        self.tables = []  # list of (qualifiers set (lower), header list)

    def add(self, name, alias, header):
        quals = {name.lower()}
        if alias:
            quals = {alias.lower()}
        for q, _ in self.tables:
            if q & quals:
                raise QueryError(f"Duplicate table name or alias: {alias or name}")
        self.tables.append((quals, header))

    def has_qualifier(self, qual):
        return any(qual in quals for quals, _ in self.tables)

    def resolve(self, col):
        """(table_index, column_index), or None if not found in this scope."""
        parts = col.parts
        name = parts[-1]
        if len(parts) > 1:
            qual = ".".join(parts[:-1]).lower()
            for ti, (quals, header) in enumerate(self.tables):
                if qual in quals:
                    cn = find_col(header, name)
                    if cn is None:
                        raise QueryError(f"Unknown column: {'.'.join(parts)}")
                    return (ti, cn)
            return None
        found = []
        for ti, (quals, header) in enumerate(self.tables):
            cn = find_col(header, name)
            if cn is not None:
                found.append((ti, cn))
        if not found:
            return None
        if len(found) > 1:
            raise QueryError(f"Ambiguous column: {name}")
        return found[0]


def find_col(header, name):
    if name in header:
        return header.index(name)
    low = name.lower()
    for i, h in enumerate(header):
        if h.lower() == low:
            return i
    return None
def comparable(a, b):
    """Coerce operands for comparison."""
    if isinstance(a, (int, float)) and isinstance(b, str):
        n = parse_number(b.strip())
        if n is not None:
            return a, n
        return str(a), b
    if isinstance(b, (int, float)) and isinstance(a, str):
        n = parse_number(a.strip())
        if n is not None:
            return n, b
        return a, str(b)
    return a, b


def like_to_regex(pat):
    out = []
    for ch in pat:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


_LIKE_CACHE = {}


def compare(op, a, b):
    if a is None or b is None:
        return None
    if op == "LIKE":
        rx = _LIKE_CACHE.get(b)
        if rx is None:
            rx = _LIKE_CACHE[b] = like_to_regex(str(b))
        return rx.match(fmt_value(a)) is not None
    a, b = comparable(a, b)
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


def truth_and(a, b):
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def truth_or(a, b):
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def to_number(v, op):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    n = parse_number(str(v).strip())
    if n is None:
        raise QueryError(f"Non-numeric operand for '{op}': {v!r}")
    return n


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt_value(a) + fmt_value(b)
    a, b = to_number(a, op), to_number(b, op)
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
    elif op == "%":
        if b == 0:
            return None
        r = a % b
    else:
        raise QueryError(f"Unknown operator {op}")
    if isinstance(r, float):
        r = round(r, 10)
    return r


ARITH_OPS = {"+", "-", "*", "/", "%", "||"}


class Evaluator:
    """ctx is either a row (list of per-table lists) or a group (list of rows).
    outer is the list of enclosing-query rows (innermost first)."""

    def __init__(self, grouped, outputs=None, outer=()):
        self.grouped = grouped
        self.outputs = outputs
        self.outer = list(outer)
        self.index = 0

    def row_of(self, ctx):
        if self.grouped:
            return ctx[0] if ctx else None
        return ctx

    def run_sub(self, e, ctx):
        plan = e.plan
        if not plan.correlated:
            if plan.cached is None:
                plan.cached = plan.run([])
            return plan.cached
        return plan.run([self.row_of(ctx)] + self.outer)

    def ev(self, e, ctx):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            if e.resolved is None:
                return self.outputs[e.alias_idx]
            d, ti, ci = e.resolved
            row = self.row_of(ctx) if d == 0 else self.outer[d - 1]
            if row is None:
                return None
            part = row[ti]
            return None if part is None else part[ci]
        if isinstance(e, AliasRef):
            return self.outputs[e.index]
        if isinstance(e, Agg):
            if not self.grouped:
                raise QueryError("Aggregate used outside of aggregation context")
            return self.agg(e, ctx)
        if isinstance(e, Window):
            if e.values is None:
                return None
            return e.values[self.index]
        if isinstance(e, BinOp):
            if e.op == "AND":
                return truth_and(self.ev(e.left, ctx), self.ev(e.right, ctx))
            if e.op == "OR":
                return truth_or(self.ev(e.left, ctx), self.ev(e.right, ctx))
            if e.op in ARITH_OPS:
                return arith(e.op, self.ev(e.left, ctx), self.ev(e.right, ctx))
            return compare(e.op, self.ev(e.left, ctx), self.ev(e.right, ctx))
        if isinstance(e, Not):
            v = self.ev(e.expr, ctx)
            return None if v is None else not v
        if isinstance(e, Neg):
            v = self.ev(e.expr, ctx)
            return None if v is None else -to_number(v, "-")
        if isinstance(e, IsNull):
            v = self.ev(e.expr, ctx) is None
            return not v if e.negate else v
        if isinstance(e, InList):
            return in_values(self.ev(e.expr, ctx), [self.ev(x, ctx) for x in e.items])
        if isinstance(e, InSub):
            v = self.ev(e.expr, ctx)
            _, rows = self.run_sub(e, ctx)
            return in_values(v, [r[0] for r in rows])
        if isinstance(e, Exists):
            _, rows = self.run_sub(e, ctx)
            return bool(rows)
        if isinstance(e, ScalarSub):
            _, rows = self.run_sub(e, ctx)
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    f"scalar subquery returned {len(rows)} rows")
            return rows[0][0] if rows else None
        if isinstance(e, Between):
            v = self.ev(e.expr, ctx)
            return truth_and(compare(">=", v, self.ev(e.lo, ctx)),
                             compare("<=", v, self.ev(e.hi, ctx)))
        if isinstance(e, Case):
            base = None if e.operand is None else self.ev(e.operand, ctx)
            for c, val in e.whens:
                cv = self.ev(c, ctx)
                hit = (compare("=", base, cv) if e.operand is not None else cv) is True
                if hit:
                    return self.ev(val, ctx)
            return None if e.default is None else self.ev(e.default, ctx)
        if isinstance(e, Func):
            return scalar_func(e.name, [self.ev(a, ctx) for a in e.args])
        raise QueryError("Unsupported expression")

    def agg(self, e, rows):
        rev = Evaluator(False, outer=self.outer)
        if e.filter is not None:
            rows = [r for r in rows if rev.ev(e.filter, r) is True]
        if e.arg is None:
            return len(rows)
        vals = []
        for r in rows:
            v = rev.ev(e.arg, r)
            if v is not None:
                vals.append(v)
        if e.distinct:
            seen, uniq = set(), []
            for v in vals:
                k = sort_key(v)
                if k not in seen:
                    seen.add(k)
                    uniq.append(v)
            vals = uniq
        return agg_values(e.func, vals, e.text)


def in_values(v, vals):
    if v is None:
        return None
    saw_null = False
    for x in vals:
        r = compare("=", v, x)
        if r is True:
            return True
        if r is None:
            saw_null = True
    return None if saw_null else False


def scalar_func(name, args):
    def need(n):
        if len(args) != n:
            raise QueryError(f"{name} expects {n} argument(s)")
    if name in ("COALESCE", "IFNULL"):
        for a in args:
            if a is not None:
                return a
        return None
    if name == "NULLIF":
        need(2)
        return None if compare("=", args[0], args[1]) is True else args[0]
    if name == "ROUND":
        if len(args) not in (1, 2):
            raise QueryError("ROUND expects 1 or 2 arguments")
        if args[0] is None:
            return None
        nd = int(to_number(args[1], "ROUND")) if len(args) == 2 and args[1] is not None else 0
        r = round(to_number(args[0], "ROUND"), nd)
        return r
    need(1)
    a = args[0]
    if a is None:
        return None
    if name == "ABS":
        return abs(to_number(a, "ABS"))
    if name == "UPPER":
        return fmt_value(a).upper()
    if name == "LOWER":
        return fmt_value(a).lower()
    if name == "LENGTH":
        return len(fmt_value(a))
    raise QueryError(f"Unknown function {name}")
def agg_values(func, vals, text):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        if any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in vals):
            nums = [parse_number(str(v)) for v in vals]
            if any(n is None for n in nums):
                raise QueryError(f"{func} requires numeric column: {text}")
            vals = nums
        total = sum(vals)
        if func == "AVG":
            return total / len(vals)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    if func in ("MIN", "MAX"):
        try:
            return min(vals) if func == "MIN" else max(vals)
        except TypeError:
            vals = [str(v) for v in vals]
            return min(vals) if func == "MIN" else max(vals)
    raise QueryError(f"Unknown aggregate {func}")


def sort_key(v):
    if v is None:
        return (0, 0, "")
    if isinstance(v, (int, float)):
        return (1, v, "")
    return (2, 0, v)


# ---------------------------------------------------------------- planner / executor
MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class Frame:
    """Name-resolution scope of one SELECT."""

    def __init__(self):
        self.schema = Schema()
        self.correlated = False


class CteEntry:
    def __init__(self, name, cols, body):
        self.name, self.cols, self.body = name, cols, body
        self.state = "pending"
        self.data = None


class CteScope:
    def __init__(self, parent=None, recursive=False):
        self.parent = parent
        self.recursive = recursive
        self.entries = {}

    def any_defined(self):
        s = self
        while s is not None:
            if s.entries:
                return True
            s = s.parent
        return False


class Env:
    def __init__(self, ctes=None, frames=(), forbidden=(), in_subquery=False):
        self.ctes = ctes
        self.frames = list(frames)  # innermost first
        self.forbidden = list(forbidden)  # scopes a derived table may not reference
        self.in_subquery = in_subquery


def dedupe_key(row):
    return tuple(sort_key(v) for v in row)


class Engine:
    def __init__(self, data_dir, sharded):
        self.tables = load_tables(data_dir)
        self.shard_tables = parse_sharded(sharded)
        self.cache = {}

    # ---------------------------------------------- sources
    def base_table(self, name):
        key = name.lower()
        if key in self.cache:
            return self.cache[key]
        if key in self.shard_tables:
            res = read_table(self.shard_tables[key], allow_empty=True)
        else:
            res = read_table(self.tables[key])
        self.cache[key] = res
        return res

    def source(self, name, env):
        key = name.lower()
        scope = env.ctes
        while scope is not None:
            if key in scope.entries:
                return self.materialize(scope, scope.entries[key])
            scope = scope.parent
        if key not in self.shard_tables and key not in self.tables:
            if env.ctes is not None and env.ctes.any_defined():
                raise CteError("CTE_NOT_FOUND", f"No CTE or table named {name}")
            raise QueryError(f"Unknown table: {name}")
        return self.base_table(name)

    # ---------------------------------------------- CTEs
    def materialize(self, scope, ent):
        if ent.state == "done":
            return ent.data
        if ent.state == "busy":
            raise CteError("CYCLIC_REFERENCE", f"CTE {ent.name} references itself cyclically")
        ent.state = "busy"
        try:
            header, rows = self.compute_cte(scope, ent)
        finally:
            if ent.state == "busy":
                ent.state = "pending"
        if ent.cols is not None:
            if len(ent.cols) != len(header):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"CTE {ent.name} has {len(header)} columns but "
                               f"{len(ent.cols)} column names were specified")
            header = list(ent.cols)
        ent.data = (list(header), rows)
        ent.state = "done"
        return ent.data

    def compute_cte(self, scope, ent):
        key = ent.name.lower()
        env = Env(ctes=scope)
        if not (scope.recursive and key in referenced_tables(ent.body)):
            return self.plan_query(ent.body, env).run([])
        body = ent.body
        if body["type"] != "compound":
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {ent.name} must have the form "
                           f"anchor UNION [ALL] recursive_member")
        anchors = [t for t in body["terms"] if key not in referenced_tables(t)]
        recs = [t for t in body["terms"] if key in referenced_tables(t)]
        if not anchors:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {ent.name} has no non-recursive anchor member")
        distinct = "DISTINCT" in body["ops"]
        header, ncols = None, None
        seen, result = set(), []

        def add(rows):
            new = []
            for r in rows:
                if len(r) != ncols:
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"members of recursive CTE {ent.name} have different column counts")
                if distinct:
                    k = dedupe_key(r)
                    if k in seen:
                        continue
                    seen.add(k)
                new.append(r)
            result.extend(new)
            return new

        anchor_rows = []
        for t in anchors:
            h, rows = self.plan_query(t, env).run([])
            if header is None:
                header, ncols = h, len(h)
            elif len(h) != ncols:
                raise CteError("INVALID_CTE_SYNTAX",
                               f"members of recursive CTE {ent.name} have different column counts")
            anchor_rows.extend(rows)
        if ent.cols is not None:
            if len(ent.cols) != ncols:
                raise CteError("INVALID_CTE_SYNTAX",
                               f"CTE {ent.name} has {ncols} columns but "
                               f"{len(ent.cols)} column names were specified")
            header = list(ent.cols)
        delta = add(anchor_rows)
        depth = 0
        while delta:
            depth += 1
            if depth > MAX_RECURSION_DEPTH:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"recursive CTE {ent.name} exceeded maximum recursion depth "
                               f"of {MAX_RECURSION_DEPTH}")
            work = CteScope(parent=scope, recursive=scope.recursive)
            w = CteEntry(ent.name, None, None)
            w.state, w.data = "done", (list(header), delta)
            work.entries[key] = w
            wenv = Env(ctes=work)
            produced = []
            for t in recs:
                h, rows = self.plan_query(t, wenv).run([])
                if len(h) != ncols:
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"members of recursive CTE {ent.name} have different column counts")
                produced.extend(rows)
            delta = add(produced)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"recursive CTE {ent.name} produced too many rows")
        return list(header), result

    # ---------------------------------------------- planning
    def plan_query(self, q, env):
        t = q["type"]
        if t == "with":
            scope = CteScope(parent=env.ctes, recursive=q["recursive"])
            for name, cols, body in q["ctes"]:
                scope.entries[name.lower()] = CteEntry(name, cols, body)
            # materialise eagerly so CTE errors surface even if unused
            for ent in scope.entries.values():
                self.materialize(scope, ent)
            return self.plan_query(q["body"], Env(scope, env.frames, env.forbidden, env.in_subquery))
        if t == "compound":
            return CompoundPlan(self, q, env)
        return SelectPlan(self, q, env)


class CompoundPlan:
    def __init__(self, engine, q, env):
        self.q = q
        self.terms = [engine.plan_query(t, env) for t in q["terms"]]
        self.header = self.terms[0].header
        for p in self.terms[1:]:
            if len(p.header) != len(self.header):
                raise QueryError("UNION members must have the same number of columns")
        self.cached = None
        self.order = []
        for e, desc in q["order"]:
            if isinstance(e, Lit) and isinstance(e.value, int):
                if not 1 <= e.value <= len(self.header):
                    raise QueryError(f"ORDER BY position out of range: {e.value}")
                self.order.append((e.value - 1, desc))
            elif isinstance(e, Col) and len(e.parts) == 1 and find_col(self.header, e.parts[0]) is not None:
                self.order.append((find_col(self.header, e.parts[0]), desc))
            else:
                raise QueryError("ORDER BY on a UNION must reference an output column")

    @property
    def correlated(self):
        return any(p.correlated for p in self.terms)

    def run(self, outer):
        rows = list(self.terms[0].run(outer)[1])
        for op, p in zip(self.q["ops"], self.terms[1:]):
            rows = rows + list(p.run(outer)[1])
            if op == "DISTINCT":
                seen, uniq = set(), []
                for r in rows:
                    k = dedupe_key(r)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(r)
                rows = uniq
        for idx, desc in reversed(self.order):
            rows.sort(key=lambda r: ((r[idx] is None) != desc, sort_key(r[idx])), reverse=desc)
        off = self.q["offset"] or 0
        rows = rows[off:]
        if self.q["limit"] is not None:
            rows = rows[: self.q["limit"]]
        return list(self.header), rows


class SelectPlan:
    def __init__(self, engine, q, env):
        self.engine, self.q = engine, q
        self.frame = Frame()
        self.cached = None
        self.outer_env = env
        self.env = Env(env.ctes, [self.frame] + env.frames, env.forbidden, env.in_subquery)
        schema = self.frame.schema
        self.sources = []

        def add_item(item):
            if item[0] == "table":
                header, rows = engine.source(item[1], env)
                schema.add(item[1], item[2], header)
            else:
                sub_env = Env(env.ctes, [], [self.frame] + env.frames + env.forbidden, True)
                header, rows = engine.plan_query(item[1], sub_env).run([])
                schema.add(item[2], None, header)
            self.sources.append(rows)

        self.has_from = q["from"] is not None
        if self.has_from:
            add_item(q["from"])
        self.joins = []
        for kind, item, cond in q["joins"]:
            add_item(item)
            if cond is not None:
                if contains_agg(cond):
                    raise QueryError("Aggregates are not allowed in JOIN conditions")
                self.resolve(cond, allow_agg=False)
            self.joins.append((kind, len(self.sources) - 1, cond))

        # expand select list
        select = []  # list of (expr, label)
        for e, al, text in q["select"]:
            if isinstance(e, Star):
                matched_any = False
                for ti, (quals, hdr) in enumerate(schema.tables):
                    if e.qualifier is not None and e.qualifier.lower() not in quals:
                        continue
                    matched_any = True
                    for ci, h in enumerate(hdr):
                        c = Col([h])
                        c.resolved = (0, ti, ci)
                        select.append((c, h))
                if not matched_any:
                    if e.qualifier is None:
                        raise QueryError("SELECT * requires a FROM clause")
                    raise QueryError(f"Unknown table or alias: {e.qualifier}")
            else:
                self.resolve(e, allow_agg=True)
                if al is not None:
                    label = al
                elif isinstance(e, (Agg, Window)):
                    label = e.text
                elif isinstance(e, Col):
                    label = e.label()
                elif isinstance(e, Lit):
                    label = fmt_value(e.value)
                else:
                    label = text
                select.append((e, label))
        self.select = select
        self.header = [label for _, label in select]

        alias_map = {}
        for idx, (e, label) in enumerate(select):
            alias_map.setdefault(label.lower(), idx)

        for clause in ("where", "having"):
            if q[clause] is not None and contains_window(q[clause]):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"window functions are not allowed in {clause.upper()}")
        if q["where"] is not None:
            if contains_agg(q["where"]):
                raise QueryError("Aggregates are not allowed in WHERE")
            self.resolve(q["where"], allow_agg=False)

        for g in q["group"]:
            r = schema.resolve(g)
            if r is None:
                if len(g.parts) > 1 and not schema.has_qualifier(".".join(g.parts[:-1]).lower()):
                    raise QueryError(f"Unknown table or alias: {'.'.join(g.parts[:-1])}")
                raise QueryError(f"Unknown column: {'.'.join(g.parts)}")
            g.resolved = (0,) + r

        if q["having"] is not None:
            self.resolve(q["having"], allow_agg=True, alias_map=alias_map)

        order = []
        for e, desc in q["order"]:
            if isinstance(e, Col) and len(e.parts) == 1 and e.parts[0].lower() in alias_map:
                order.append((AliasRef(alias_map[e.parts[0].lower()]), desc))
            elif isinstance(e, Lit) and isinstance(e.value, int):
                if not 1 <= e.value <= len(select):
                    raise QueryError(f"ORDER BY position out of range: {e.value}")
                order.append((AliasRef(e.value - 1), desc))
            else:
                self.resolve(e, allow_agg=True)
                order.append((e, desc))
        self.order = order

        self.grouped = bool(q["group"]) or any(contains_agg(e) for e, _ in select) \
            or (q["having"] is not None) or any(contains_agg(e) for e, _ in order)

        if self.grouped:
            keys = {g.resolved for g in q["group"]}

            def check(e):
                if isinstance(e, Col):
                    if e.resolved is not None and e.resolved[0] == 0 and e.resolved not in keys:
                        raise QueryError(
                            f"Column {'.'.join(e.parts)} must appear in GROUP BY "
                            f"or be used in an aggregate")
                elif isinstance(e, Agg):
                    return
                else:
                    for c in children(e):
                        check(c)

            for e, _ in select:
                check(e)
            if q["having"] is not None:
                check(q["having"])
            for e, _ in order:
                check(e)

        windows = []
        for e, _ in select:
            collect_windows(e, windows)
        for e, _ in order:
            collect_windows(e, windows)
        self.windows = windows

    @property
    def correlated(self):
        return self.frame.correlated

    # ---------------------------------------------- name resolution
    def resolve(self, e, allow_agg, alias_map=None, in_agg=False):
        if e is None:
            return
        if isinstance(e, Col):
            self.resolve_col(e, alias_map)
            return
        if isinstance(e, Agg):
            if not allow_agg:
                raise QueryError("Aggregates are not allowed here")
            for c in children(e):
                self.resolve(c, False)
            return
        if isinstance(e, Window):
            for c in window_children(e):
                self.resolve(c, allow_agg)
            if e.filter is not None:
                self.resolve(e.filter, False)
            return
        for c in children(e):
            self.resolve(c, allow_agg, alias_map)
        if isinstance(e, SubqueryExpr):
            plan = self.engine.plan_query(
                e.query, Env(self.env.ctes, self.env.frames, self.env.forbidden, True))
            if isinstance(e, (ScalarSub, InSub)) and len(plan.header) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    f"subquery must return exactly one column, "
                                    f"got {len(plan.header)}")
            e.plan = plan

    def resolve_col(self, e, alias_map):
        frames = self.env.frames
        for d, fr in enumerate(frames):
            r = fr.schema.resolve(e)
            if r is not None:
                for f in frames[:d]:
                    f.correlated = True
                e.resolved = (d,) + r
                e.alias_idx = None
                return
        if alias_map is not None and len(e.parts) == 1 and e.parts[0].lower() in alias_map:
            e.resolved = None
            e.alias_idx = alias_map[e.parts[0].lower()]
            return
        name = ".".join(e.parts)
        for fr in self.env.forbidden:
            try:
                hit = fr.schema.resolve(e)
            except QueryError:
                hit = None
            if hit is not None:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    f"derived table cannot reference outer column {name}")
        qual = ".".join(e.parts[:-1]).lower() if len(e.parts) > 1 else None
        if qual is not None and qual in nested_aliases(self.q):
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"{name} refers to a table that is only visible inside a subquery")
        if self.env.in_subquery:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"Unknown column in subquery: {name}")
        if qual is not None and not any(f.schema.has_qualifier(qual) for f in frames):
            raise QueryError(f"Unknown table or alias: {'.'.join(e.parts[:-1])}")
        raise QueryError(f"Unknown column: {name}")

    # ---------------------------------------------- execution
    def run(self, outer):
        q = self.q
        if self.has_from:
            current = [[r] for r in self.sources[0]]
        else:
            current = [[]]
        ntables = 1
        for kind, si, cond in self.joins:
            jrows = self.sources[si]
            ev = Evaluator(False, outer=outer)
            left_null = [None] * ntables
            ntables += 1
            result = []
            right_matched = [False] * len(jrows)
            for lrow in current:
                matched = False
                for ri, rrow in enumerate(jrows):
                    combined = lrow + [rrow]
                    if cond is None or ev.ev(cond, combined) is True:
                        result.append(combined)
                        matched = True
                        right_matched[ri] = True
                if not matched and kind in ("LEFT", "FULL"):
                    result.append(lrow + [None])
            if kind in ("RIGHT", "FULL"):
                for ri, rrow in enumerate(jrows):
                    if not right_matched[ri]:
                        result.append(left_null + [rrow])
            current = result

        if q["where"] is not None:
            ev = Evaluator(False, outer=outer)
            current = [r for r in current if ev.ev(q["where"], r) is True]

        if self.grouped:
            groups = {}
            gorder = []
            for r in current:
                k = tuple(
                    (None if r[ti] is None else r[ti][ci]) for _, ti, ci in (g.resolved for g in q["group"]))
                hk = tuple(sort_key(v) for v in k)
                if hk not in groups:
                    groups[hk] = []
                    gorder.append(hk)
                groups[hk].append(r)
            contexts = [groups[k] for k in gorder]
            if not q["group"] and not contexts:
                contexts = [[]]
        else:
            contexts = current

        select, order = self.select, self.order
        ev = Evaluator(self.grouped, outer=outer)
        if q["having"] is not None:
            kept = []
            for ctx in contexts:
                ev.outputs = [ev.ev(e, ctx) for e, _ in select]
                if ev.ev(q["having"], ctx) is True:
                    kept.append(ctx)
            contexts = kept

        # Windows are evaluated in order of appearance; each one stably re-sorts
        # the rows produced by the previous one (rows of a window without ORDER BY
        # are thus processed in the order left by earlier windows).
        cur = list(range(len(contexts)))
        for w in self.windows:
            cur = compute_window(w, contexts, ev, cur)

        results = []
        for i, ctx in enumerate(contexts):
            ev.index = i
            out = [ev.ev(e, ctx) for e, _ in select]
            ev.outputs = out
            keys = [ev.ev(e, ctx) for e, _ in order]
            results.append((out, keys))

        for idx in range(len(order) - 1, -1, -1):
            desc = order[idx][1]
            # NULLs always sort last (for both ASC and DESC)
            results.sort(
                key=lambda t: ((t[1][idx] is None) != desc, sort_key(t[1][idx])),
                reverse=desc,
            )

        out_rows = [o for o, _ in results]
        if q["distinct"]:
            seen = set()
            uniq = []
            for r in out_rows:
                k = dedupe_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            out_rows = uniq

        off = q["offset"] or 0
        out_rows = out_rows[off:]
        if q["limit"] is not None:
            out_rows = out_rows[: q["limit"]]
        return list(self.header), out_rows


def execute(sql, data_dir, sharded=None):
    q = Parser(sql).parse()
    engine = Engine(data_dir, sharded)
    return engine.plan_query(q, Env()).run([])


def null_last_sort(idxs, keyvals, desc_flags):
    """Stable multi-key sort of idxs; NULLs last regardless of direction."""
    idxs = list(idxs)
    for k in range(len(desc_flags) - 1, -1, -1):
        desc = desc_flags[k]
        idxs.sort(key=lambda i: ((keyvals[i][k] is None) != desc, sort_key(keyvals[i][k])),
                  reverse=desc)
    return idxs


def compute_window(w, contexts, ev, cur):
    n = len(contexts)

    def evaluate(expr):
        vals = []
        for i, ctx in enumerate(contexts):
            ev.index = i
            vals.append(ev.ev(expr, ctx))
        return vals

    pcols = [evaluate(p) for p in w.partition]
    ocols = [evaluate(o) for o, _ in w.order]
    pkeys = [tuple(sort_key(c[i]) for c in pcols) for i in range(n)]
    okeys = [tuple(c[i] for c in ocols) for i in range(n)]
    ocmp = [tuple(sort_key(v) for v in okeys[i]) for i in range(n)]
    args = evaluate(w.arg) if w.arg is not None else None
    filt = evaluate(w.filter) if w.filter is not None else None

    order = null_last_sort(cur, okeys, [d for _, d in w.order])
    order.sort(key=lambda i: pkeys[i])  # stable: groups partitions

    frame = w.frame
    if frame is None:
        frame = ("RANGE", ("UP", None), ("CR", 0))
    mode, lo, hi = frame
    if mode == "RANGE" and (lo[0] in ("P", "F") or hi[0] in ("P", "F")):
        if len(w.order) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with offset requires exactly one ORDER BY expression")

    values = [None] * n
    start = 0
    while start < len(order):
        end = start
        while end < len(order) and pkeys[order[end]] == pkeys[order[start]]:
            end += 1
        part = order[start:end]
        m = len(part)
        # peer groups
        peer_lo, peer_hi = [0] * m, [0] * m
        j = 0
        while j < m:
            k = j
            while k < m and ocmp[part[k]] == ocmp[part[j]]:
                k += 1
            for x in range(j, k):
                peer_lo[x], peer_hi[x] = j, k - 1
            j = k
        if w.func in RANKING:
            dense = 0
            for x in range(m):
                if peer_lo[x] == x:
                    dense += 1
                if w.func == "ROW_NUMBER":
                    values[part[x]] = x + 1
                elif w.func == "RANK":
                    values[part[x]] = peer_lo[x] + 1
                else:
                    values[part[x]] = dense
        else:
            for x in range(m):
                a, b = frame_bounds(mode, lo, hi, x, m, peer_lo, peer_hi, part, okeys, w)
                rows = part[a:b + 1] if a <= b else []
                if filt is not None:
                    rows = [r for r in rows if filt[r] is True]
                if w.arg is None:
                    values[part[x]] = len(rows)
                else:
                    vals = [args[r] for r in rows if args[r] is not None]
                    values[part[x]] = agg_values(w.func, vals, w.text)
        start = end
    w.values = values
    return order


def frame_bounds(mode, lo, hi, x, m, peer_lo, peer_hi, part, okeys, w):
    if mode == "ROWS":
        def pos(b, is_lo):
            k, v = b
            if k == "UP":
                return 0
            if k == "UF":
                return m - 1
            if k == "CR":
                return x
            return x - v if k == "P" else x + v
        return max(pos(lo, True), 0), min(pos(hi, False), m - 1)

    def rpos(b, is_lo):
        k, v = b
        if k == "UP":
            return 0
        if k == "UF":
            return m - 1
        if k == "CR":
            return peer_lo[x] if is_lo else peer_hi[x]
        cv = okeys[part[x]][0]
        if cv is None:
            return peer_lo[x] if is_lo else peer_hi[x]
        if not isinstance(cv, (int, float)):
            raise WindowError("FRAME_ERROR", "RANGE with offset requires a numeric ORDER BY")
        desc = w.order[0][1]
        off = -v if k == "P" else v
        if desc:
            off = -off
        target = cv + off
        idx = [i for i in range(m) if isinstance(okeys[part[i]][0], (int, float))
               and (okeys[part[i]][0] >= target if (is_lo != desc) else okeys[part[i]][0] <= target)]
        if not idx:
            return m if is_lo else -1
        return min(idx) if is_lo else max(idx)

    return rpos(lo, True), rpos(hi, False)



# ---------------------------------------------------------------- output
def fmt_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        r = round(v, 10)
        if r.is_integer():
            return str(int(r))
        return "%.15g" % v
    return str(v)


def to_markdown(header, rows):
    srows = [[fmt_value(v).replace("|", "\\|").replace("\n", " ") for v in r] for r in rows]
    sheader = [h.replace("|", "\\|") for h in header]
    widths = [max(3, len(h)) for h in sheader]
    for r in srows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(sheader)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in srows:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else fmt_value(v) for v in r])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over data files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    sql = args.sql
    try:
        if os.path.isfile(sql):
            with open(sql, encoding="utf-8") as fh:
                sql = fh.read()
        header, rows = execute(sql, args.data, args.sharded)
        print(to_markdown(header, rows))
        if args.out:
            write_csv(args.out, header, rows)
    except QueryError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.exit_code
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
