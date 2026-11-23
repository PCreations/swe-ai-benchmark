#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally gz/bz2)."""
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

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""
    exit_code = 4

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""
    exit_code = 5

    def __init__(self, kind, message):
        super().__init__(f"{kind}: {message}")
        self.kind = kind


class UnresolvedColumn(QueryError):
    """A column/qualifier that cannot be found among the given sources."""


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "IN",
    "WITH", "RECURSIVE", "UNION", "EXISTS",
}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<arith>\|\||[+\-/%])
  | (?P<punct>[(),.*;])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind, self.value, self.start, self.end = kind, value, start, end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(text):
    toks = []
    pos = 0
    while pos < len(text):
        m = TOKEN_RE.match(text, pos)
        if not m:
            raise QueryError(f"Unexpected character at position {pos}: {text[pos]!r}")
        kind = m.lastgroup
        raw = m.group()
        if kind in ("ws", "comment"):
            pass
        elif kind == "num":
            toks.append(Tok("num", float(raw) if "." in raw else int(raw), m.start(), m.end()))
        elif kind == "str":
            toks.append(Tok("str", raw[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qid":
            v = raw[1:-1]
            if raw[0] == '"':
                v = v.replace('""', '"')
            toks.append(Tok("id", v, m.start(), m.end()))
        elif kind == "id":
            if raw.upper() in KEYWORDS:
                toks.append(Tok("kw", raw.upper(), m.start(), m.end()))
            else:
                toks.append(Tok("id", raw, m.start(), m.end()))
        elif kind == "op":
            toks.append(Tok("op", "!=" if raw == "<>" else raw, m.start(), m.end()))
        elif kind == "arith":
            toks.append(Tok("arith", raw, m.start(), m.end()))
        else:
            toks.append(Tok("punct", raw, m.start(), m.end()))
        pos = m.end()
    # Drop trailing semicolons
    while toks and toks[-1].kind == "punct" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, len(text), len(text)))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Literal:
    def __init__(self, value):
        self.value = value


class ColumnRef:
    def __init__(self, parts):
        self.parts = parts  # list of identifiers; last one is column name
        self.resolved = None  # (source_index, column_index)
        self.outer = None  # (scope_level, source_index, column_index) for outer refs

    @property
    def name(self):
        return self.parts[-1]


class Aggregate:
    def __init__(self, func, arg, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None for COUNT(*), else an expression
        self.filter = filter  # optional FILTER (WHERE ...) condition


class Arith:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Subquery:
    """Scalar subquery."""
    def __init__(self, query):
        self.query = query
        self.env = None  # (ctx, sources) of the enclosing query execution


class ExistsExpr:
    def __init__(self, query):
        self.query = query
        self.env = None


class InSubquery:
    def __init__(self, operand, query, negated):
        self.operand, self.query, self.negated = operand, query, negated
        self.env = None


SUBQUERY_NODES = (Subquery, ExistsExpr, InSubquery)


class SetOp:
    def __init__(self, left, right, all_):
        self.left, self.right, self.all = left, right, all_
        self.order_by = []
        self.limit = None
        self.offset = None


class CteSpec:
    def __init__(self, name, columns, query):
        self.name, self.columns, self.query = name, columns, query


class WithQuery:
    def __init__(self, recursive, ctes, body):
        self.recursive, self.ctes, self.body = recursive, ctes, body


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, operand):
        self.operand = operand


class IsNull:
    def __init__(self, operand, negated):
        self.operand, self.negated = operand, negated


class InList:
    def __init__(self, operand, items, negated):
        self.operand, self.items, self.negated = operand, items, negated


class WindowFunc:
    def __init__(self, func, arg, partition, order, frame):
        self.func = func  # COUNT/SUM/AVG/MIN/MAX/ROW_NUMBER/RANK/DENSE_RANK
        self.arg = arg  # None for COUNT(*) and ranking functions
        self.partition = partition  # list of expressions
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, start_bound, end_bound)
        self.cur = None  # value for the row currently being evaluated


AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

# Frame bound kinds, in increasing frame position.
_BOUND_ORDER = {"UP": 0, "P": 1, "CR": 2, "F": 3, "UF": 4}


def contains_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias, text) ; expr None means '*'
        self.from_table = None  # (name, alias)
        self.joins = []  # list of (kind, (name, alias), on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, text):
        self.text = text
        self.toks = tokenize(text)
        self.i = 0

    def peek(self, offset=0):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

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

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.next()
        return None

    def expect_kw(self, kw):
        t = self.next()
        if t.kind != "kw" or t.value != kw:
            raise QueryError(f"Expected {kw}, got {t.value!r}")
        return t

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "punct" or t.value != p:
            raise QueryError(f"Expected {p!r}, got {t.value!r}")
        return t

    def expect_id(self):
        t = self.next()
        if t.kind != "id":
            raise QueryError(f"Expected identifier, got {t.value!r}")
        return t.value

    def parse(self):
        q = self.parse_query()
        t = self.peek()
        if t.kind != "eof":
            raise QueryError(f"Unexpected token {t.value!r}")
        return q

    def at_query_start(self):
        return self.at_kw("SELECT", "WITH")

    def parse_query(self):
        if self.at_kw("WITH"):
            return self.parse_with()
        return self.parse_set()

    def parse_with(self):
        self.expect_kw("WITH")
        recursive = bool(self.accept_kw("RECURSIVE"))
        ctes = []
        while True:
            try:
                name = self.expect_id()
                columns = None
                if self.at_punct("("):
                    self.next()
                    columns = [self.expect_id()]
                    while self.at_punct(","):
                        self.next()
                        columns.append(self.expect_id())
                    self.expect_punct(")")
                self.expect_kw("AS")
                self.expect_punct("(")
                if not self.at_query_start():
                    raise QueryError(f"Expected SELECT, got {self.peek().value!r}")
            except CteError:
                raise
            except QueryError as e:
                raise CteError("INVALID_CTE_SYNTAX", str(e))
            body = self.parse_query()
            try:
                self.expect_punct(")")
            except QueryError as e:
                raise CteError("INVALID_CTE_SYNTAX", str(e))
            if any(c.name.lower() == name.lower() for c in ctes):
                raise CteError("INVALID_CTE_SYNTAX", f"duplicate CTE name {name!r}")
            ctes.append(CteSpec(name, columns, body))
            if not self.at_punct(","):
                break
            self.next()
        if not self.at_query_start():
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Expected main query after WITH, got {self.peek().value!r}")
        return WithQuery(recursive, ctes, self.parse_query())

    def parse_set(self):
        left = self.parse_select()
        if not self.at_kw("UNION"):
            return left
        last = left
        while self.accept_kw("UNION"):
            all_ = False
            if self.at_word("ALL"):
                self.next()
                all_ = True
            else:
                self.at_word("DISTINCT") and self.next()
            last = self.parse_select()
            left = SetOp(left, last, all_)
        # Trailing ORDER BY / LIMIT / OFFSET apply to the whole set operation.
        left.order_by, left.limit, left.offset = last.order_by, last.limit, last.offset
        last.order_by, last.limit, last.offset = [], None, None
        return left

    def parse_select(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select.append(self.parse_select_item())
        while self.at_punct(","):
            self.next()
            q.select.append(self.parse_select_item())
        if self.accept_kw("FROM"):
            q.from_table = self.parse_table_ref()
            while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
                kind = "INNER"
                if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
                    kind = self.next().value
                    self.accept_kw("OUTER")
                self.expect_kw("JOIN")
                table = self.parse_table_ref()
                self.expect_kw("ON")
                on = self.parse_expr()
                q.joins.append((kind, table, on))
        if self.accept_kw("WHERE"):
            q.where = self.parse_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.parse_column_ref())
            while self.at_punct(","):
                self.next()
                q.group_by.append(self.parse_column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.parse_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.parse_order_item())
            while self.at_punct(","):
                self.next()
                q.order_by.append(self.parse_order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.parse_nonneg_int()
        if self.accept_kw("OFFSET"):
            q.offset = self.parse_nonneg_int()
        return q

    def parse_nonneg_int(self):
        t = self.next()
        if t.kind != "num" or not isinstance(t.value, int):
            raise QueryError("Expected non-negative integer")
        return t.value

    def parse_select_item(self):
        if self.at_punct("*"):
            self.next()
            return (None, None, "*")
        start = self.peek().start
        expr = self.parse_expr()
        end = self.toks[self.i - 1].end
        text = self.text[start:end]
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_id()
        elif self.peek().kind == "id":
            alias = self.next().value
        return (expr, alias, text)

    def parse_table_ref(self):
        if self.at_punct("("):
            self.next()
            if not self.at_query_start():
                raise QueryError(f"Expected subquery, got {self.peek().value!r}")
            sub = self.parse_query()
            self.expect_punct(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.expect_id()
            elif self.peek().kind == "id":
                alias = self.next().value
            return (sub, alias)
        parts = [self.expect_id()]
        while self.at_punct("."):
            self.next()
            parts.append(self.expect_id())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_id()
        elif self.peek().kind == "id":
            alias = self.next().value
        return (name, alias)

    def parse_column_ref(self):
        parts = [self.expect_id()]
        while self.at_punct("."):
            self.next()
            parts.append(self.expect_id())
        return ColumnRef(parts)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    # boolean expressions -------------------------------------------------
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
        t = self.peek()
        if t.kind == "op":
            self.next()
            return BinOp(t.value, left, self.parse_additive())
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.next()
            self.next()
            return Not(BinOp("LIKE", left, self.parse_additive()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.parse_additive())
        if self.at_kw("IN") or (self.at_kw("NOT") and self.peek(1).kind == "kw"
                                and self.peek(1).value == "IN"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("IN")
            self.expect_punct("(")
            if self.at_query_start():
                sub = self.parse_query()
                self.expect_punct(")")
                return InSubquery(left, sub, neg)
            items = [self.parse_additive()]
            while self.at_punct(","):
                self.next()
                items.append(self.parse_additive())
            self.expect_punct(")")
            return InList(left, items, neg)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def parse_additive(self):
        left = self.parse_mult()
        while self.peek().kind == "arith" and self.peek().value in ("+", "-", "||"):
            op = self.next().value
            left = Arith(op, left, self.parse_mult())
        return left

    def parse_mult(self):
        left = self.parse_unary()
        while ((self.peek().kind == "arith" and self.peek().value in ("/", "%"))
               or self.at_punct("*")):
            op = self.next().value
            left = Arith(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        t = self.peek()
        if t.kind == "arith" and t.value in ("-", "+"):
            self.next()
            operand = self.parse_unary()
            if t.value == "+":
                return operand
            if isinstance(operand, Literal) and _is_num(operand.value):
                return Literal(-operand.value)
            return Arith("-", Literal(0), operand)
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.kind == "kw" and t.value == "EXISTS":
            self.next()
            self.expect_punct("(")
            if not self.at_query_start():
                raise QueryError("EXISTS requires a subquery")
            sub = self.parse_query()
            self.expect_punct(")")
            return ExistsExpr(sub)
        if t.kind == "punct" and t.value == "(":
            self.next()
            if self.at_query_start():
                sub = self.parse_query()
                self.expect_punct(")")
                return Subquery(sub)
            e = self.parse_expr()
            self.expect_punct(")")
            return e
        if t.kind == "num":
            self.next()
            return Literal(t.value)
        if t.kind == "str":
            self.next()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if t.kind == "id":
            nxt = self.peek(1)
            is_call = nxt.kind == "punct" and nxt.value == "("
            fname = t.value.upper()
            if is_call and fname in RANK_FUNCS:
                self.next()
                self.next()
                if not self.at_punct(")"):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      f"{fname}() does not take arguments")
                self.next()
                if not self.at_over():
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      f"{fname}() requires an OVER clause")
                self.next()
                return self.parse_window_spec(fname, None)
            if is_call and fname in AGG_FUNCS:
                func = fname
                self.next()
                self.next()
                if self.at_punct("*"):
                    if func != "COUNT":
                        raise QueryError(f"{func}(*) is not allowed")
                    self.next()
                    arg = None
                else:
                    arg = self.parse_agg_arg()
                self.expect_punct(")")
                flt = None
                if self.at_word("FILTER") and self.peek(1).kind == "punct" \
                        and self.peek(1).value == "(":
                    self.next()
                    self.next()
                    self.expect_kw("WHERE")
                    flt = self.parse_expr()
                    self.expect_punct(")")
                    if contains_window(flt):
                        raise WindowError("NESTED_WINDOW_ERROR",
                                          "window functions are not allowed in FILTER")
                if self.at_over():
                    if flt is not None:
                        raise QueryError("FILTER is not supported on window functions")
                    self.next()
                    return self.parse_window_spec(func, arg)
                return Aggregate(func, arg, flt)
            return self.parse_column_ref()
        raise QueryError(f"Unexpected token {t.value!r}")

    # window functions ----------------------------------------------------
    def at_over(self):
        t = self.peek()
        n = self.peek(1)
        return (t.kind == "id" and t.value.upper() == "OVER"
                and n.kind == "punct" and n.value == "(")

    def at_word(self, *words):
        t = self.peek()
        return t.kind in ("id", "kw") and t.value.upper() in words

    def parse_agg_arg(self):
        t = self.peek()
        n = self.peek(1)
        if t.kind == "id" and n.kind == "punct" and n.value == "(":
            inner = self.parse_primary()
            if contains_window(inner):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested inside aggregates")
            raise QueryError("Nested aggregate functions are not supported")
        return self.parse_additive()

    def parse_window_spec(self, func, arg):
        self.expect_punct("(")
        partition, order, frame = [], [], None
        try:
            if self.at_word("PARTITION"):
                self.next()
                self.expect_kw("BY")
                partition.append(self.parse_expr())
                while self.at_punct(","):
                    self.next()
                    partition.append(self.parse_expr())
            if self.accept_kw("ORDER"):
                self.expect_kw("BY")
                order.append(self.parse_order_item())
                while self.at_punct(","):
                    self.next()
                    order.append(self.parse_order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in partition + [o for o, _ in order]:
            if contains_window(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested in a window specification")
        if self.at_word("ROWS", "RANGE"):
            frame = self.parse_frame()
        if not self.at_punct(")"):
            t = self.peek()
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Unexpected token {t.value!r} in window specification")
        self.next()
        return WindowFunc(func, arg, partition, order, frame)

    def parse_frame(self):
        mode = self.next().value.upper()
        if self.at_word("BETWEEN"):
            self.next()
            start = self.parse_frame_bound()
            if not self.at_word("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame clause")
            self.next()
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CR", 0)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if _BOUND_ORDER[start[0]] > _BOUND_ORDER[end[0]]:
            raise WindowError("FRAME_ERROR", "frame start cannot be after frame end")
        return (mode, start, end)

    def parse_frame_bound(self):
        if self.at_word("UNBOUNDED"):
            self.next()
            if self.at_word("PRECEDING"):
                self.next()
                return ("UP", 0)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("UF", 0)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING")
        if self.at_word("CURRENT"):
            self.next()
            if not self.at_word("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.next()
            return ("CR", 0)
        t = self.peek()
        if t.kind == "num":
            self.next()
            if self.at_word("PRECEDING"):
                self.next()
                return ("P", t.value)
            if self.at_word("FOLLOWING"):
                self.next()
                return ("F", t.value)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING")
        raise WindowError("FRAME_ERROR", f"Invalid frame bound {t.value!r}")


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

# Supported formats, in the order rows of same-named files are combined.
FORMATS = ("csv", "tsv", "json", "jsonl", "parquet")
COMPRESSIONS = ("", "gz", "bz2")


def _split_data_file(fname):
    """Return (base, fmt, compression) for a supported data file, else None."""
    lower = fname.lower()
    comp = ""
    for c in ("gz", "bz2"):
        if lower.endswith("." + c):
            comp = c
            lower = lower[: -len(c) - 1]
            break
    for fmt in FORMATS:
        if lower.endswith("." + fmt) and len(lower) > len(fmt) + 1:
            base = fname[: len(lower) - len(fmt) - 1]
            return base, fmt, comp
    return None


def discover_tables(data_dir):
    """Map table name -> list of (path, fmt, compression), in combine order."""
    if not os.path.isdir(data_dir):
        raise QueryError(f"Data directory not found: {data_dir}")
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            info = _split_data_file(fname)
            if info is None:
                continue
            base, fmt, comp = info
            path = os.path.join(root, fname)
            rel_dir = os.path.relpath(root, data_dir)
            parts = [] if rel_dir == "." else rel_dir.split(os.sep)
            parts.append(base)
            name = ".".join(p.replace(".", "_") for p in parts)
            tables.setdefault(name, []).append((path, fmt, comp))
    for files in tables.values():
        # Combine same-named files in file-name order (e.g. users.csv before
        # users.parquet, users.json before users.tsv).
        files.sort(key=lambda f: (os.path.basename(f[0]), f[0]))
    return tables


def _parse_number(s):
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


def _open_binary(path, comp):
    if comp == "gz":
        return gzip.open(path, "rb")
    if comp == "bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def _read_text(path, comp):
    with _open_binary(path, comp) as f:
        data = f.read()
    return data.decode("utf-8-sig")


def _load_delimited(path, comp, delimiter):
    text = _read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise QueryError(f"Invalid file (no header): {path}")
    header = [h.strip() for h in header]
    if not any(header):
        raise QueryError(f"Invalid file (no header): {path}")
    rows = []
    for r in reader:
        if not r:
            continue
        r = list(r[: len(header)]) + [""] * (len(header) - len(r))
        rows.append([None if v.strip() in ("", "NULL") else v for v in r])
    return header, rows, True


def _json_value(v):
    if isinstance(v, (dict, list)):
        return json.dumps(v, separators=(",", ":"))
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


def _records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON records in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_json_value(rec.get(k)) for k in header] for rec in records]
    return header, rows


def _load_json(path, comp):
    try:
        data = json.loads(_read_text(path, comp))
    except ValueError as e:
        # Some ".json" files are actually newline-delimited.
        try:
            return _load_jsonl(path, comp)
        except QueryError:
            raise QueryError(f"Invalid JSON in {path}: {e}")
    if isinstance(data, list):
        header, rows = _records_to_table(data, path)
    elif isinstance(data, dict):
        header = [str(k) for k in data]
        cols = []
        for k in data:
            v = data[k]
            if isinstance(v, list):
                cols.append(v)
            elif isinstance(v, dict):  # {"col": {"0": v0, "1": v1}}
                cols.append(list(v.values()))
            else:
                cols.append([v])
        n = max((len(c) for c in cols), default=0)
        rows = [[_json_value(c[i]) if i < len(c) else None for c in cols]
                for i in range(n)]
    else:
        raise QueryError(f"Unsupported JSON layout in {path}")
    return header, rows, False


def _load_jsonl(path, comp):
    records = []
    for i, line in enumerate(_read_text(path, comp).splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError(f"Invalid JSON on line {i} of {path}: {e}")
    header, rows = _records_to_table(records, path)
    return header, rows, False


def _parquet_value(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).hex()
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str, separators=(",", ":"))
    if isinstance(v, (int, float, str, bool)) or v is None:
        return v
    return str(v)


def _load_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        with _open_binary(path, comp) as f:
            table = pq.read_table(io.BytesIO(f.read()))
    except QueryError:
        raise
    except Exception as e:
        raise QueryError(f"Invalid Parquet file {path}: {e}")
    header = [str(n) for n in table.column_names]
    cols = [[_parquet_value(v) for v in table.column(i).to_pylist()]
            for i in range(table.num_columns)]
    rows = [list(r) for r in zip(*cols)] if cols else []
    return header, rows, False


def _load_file(path, fmt, comp):
    try:
        if fmt == "csv":
            return _load_delimited(path, comp, ",")
        if fmt == "tsv":
            return _load_delimited(path, comp, "\t")
        if fmt == "json":
            return _load_json(path, comp)
        if fmt == "jsonl":
            return _load_jsonl(path, comp)
        return _load_parquet(path, comp)
    except (OSError, EOFError, ValueError) as e:
        if isinstance(e, UnicodeDecodeError):
            raise
        raise QueryError(f"Cannot read {path}: {e}")


def _is_blank_file(path, fmt, comp):
    if fmt == "parquet":
        return False
    try:
        return _read_text(path, comp).strip() == ""
    except (OSError, EOFError, ValueError):
        return False


def load_table(files, skip_empty=False):
    """Load and combine all files of one table; columns must match exactly.

    With skip_empty (sharded tables), blank shard files contribute nothing.
    """
    header = None
    rows = []
    for path, fmt, comp in files:
        if skip_empty and _is_blank_file(path, fmt, comp):
            continue
        h, r, _ = _load_file(path, fmt, comp)
        if skip_empty and not h and not r:
            continue
        if len(set(h)) != len(h):
            raise QueryError(f"Duplicate column names in {path}")
        if header is None:
            header = h
        else:
            if set(h) != set(header):
                raise QueryError(
                    f"Column mismatch for files of the same table: {path} has "
                    f"columns {h}, expected {header}")
            if h != header:
                idx = [h.index(c) for c in header]
                r = [[row[i] for i in idx] for row in r]
        rows.extend(r)
    if header is None:
        header = []
    _infer_types(header, rows)
    return header, rows


def discover_sharded(specs):
    """Map table name -> ShardedFiles for each '<table>=<glob>' spec."""
    tables = {}
    for spec in specs or ():
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(
                f"Invalid --sharded value {spec!r}; expected <table_name>=<glob path>")
        files = []
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = _split_data_file(os.path.basename(path))
            if info is None:
                continue
            _, fmt, comp = info
            files.append((path, fmt, comp))
        tables[name] = ShardedFiles(files)
    return tables


class ShardedFiles(list):
    """File list of a sharded table (blank shards are allowed)."""


def _infer_types(header, rows):
    """Numeric if every non-null value is (or parses as) a number."""
    for c in range(len(header)):
        vals = [r[c] for r in rows if r[c] is not None]
        if not any(isinstance(v, str) for v in vals):
            continue
        parsed = []
        for v in vals:
            if isinstance(v, bool):
                parsed = None
                break
            if isinstance(v, (int, float)):
                parsed.append(v)
                continue
            p = _parse_number(v.strip()) if isinstance(v, str) else None
            if p is None:
                parsed = None
                break
            parsed.append(p)
        if parsed is not None:
            for r in rows:
                v = r[c]
                if isinstance(v, str):
                    r[c] = _parse_number(v.strip())
        elif any(not isinstance(v, str) for v in vals):
            # Mixed column: present everything as text for consistent comparisons.
            for r in rows:
                v = r[c]
                if v is not None and not isinstance(v, str):
                    r[c] = format_value(v)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

class Source:
    def __init__(self, name, alias, header, rows):
        self.name = name
        self.alias = alias
        self.header = header
        self.rows = rows


def resolve_column(ref, sources):
    parts = ref.parts
    col = parts[-1]
    if len(parts) == 1:
        matches = []
        for si, s in enumerate(sources):
            for ci, h in enumerate(s.header):
                if h == col:
                    matches.append((si, ci))
        if not matches:
            # case-insensitive fallback
            for si, s in enumerate(sources):
                for ci, h in enumerate(s.header):
                    if h.lower() == col.lower():
                        matches.append((si, ci))
        if not matches:
            raise UnresolvedColumn(f"Unknown column: {col}")
        if len(matches) > 1:
            raise QueryError(f"Ambiguous column: {col}")
        return matches[0]
    qual = ".".join(parts[:-1])
    for si, s in enumerate(sources):
        names = [s.alias] if s.alias else [s.name]
        if qual in names or qual.replace(".", "_") in names:
            for ci, h in enumerate(s.header):
                if h == col:
                    return (si, ci)
            for ci, h in enumerate(s.header):
                if h.lower() == col.lower():
                    return (si, ci)
            raise UnresolvedColumn(f"Unknown column: {'.'.join(parts)}")
    raise UnresolvedColumn(f"Unknown table or alias: {qual}")


def walk(expr):
    yield expr
    if isinstance(expr, (BinOp, Arith)):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, Not):
        yield from walk(expr.operand)
    elif isinstance(expr, IsNull):
        yield from walk(expr.operand)
    elif isinstance(expr, InList):
        yield from walk(expr.operand)
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, InSubquery):
        yield from walk(expr.operand)
    elif isinstance(expr, Aggregate):
        if expr.arg is not None:
            yield from walk(expr.arg)
        if expr.filter is not None:
            yield from walk(expr.filter)
    elif isinstance(expr, WindowFunc):
        if expr.arg is not None:
            yield from walk(expr.arg)
        for p in expr.partition:
            yield from walk(p)
        for o, _ in expr.order:
            yield from walk(o)


def has_aggregate(expr):
    return any(isinstance(e, Aggregate) for e in walk(expr))


def resolve_all(expr, sources):
    ctx = _CTX[-1] if _CTX else None
    for e in walk(expr):
        if isinstance(e, ColumnRef):
            e.outer = None
            try:
                e.resolved = resolve_column(e, sources)
            except UnresolvedColumn as err:
                if ctx is None:
                    raise
                _resolve_outer(e, ctx, err)
        elif isinstance(e, SUBQUERY_NODES):
            e.env = (ctx, sources)


def _resolve_outer(e, ctx, err):
    for lvl, (ssources, owner) in enumerate(ctx.scopes):
        try:
            si, ci = resolve_column(e, ssources)
        except UnresolvedColumn:
            continue
        e.resolved = None
        e.outer = (lvl, si, ci)
        c = ctx
        while c is not None and c is not owner:
            c.correlated = True
            c = c.parent
        return
    if len(e.parts) > 1 and ctx.siblings and ".".join(e.parts[:-1]) in ctx.siblings:
        raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                            f"derived table cannot reference {'.'.join(e.parts)} "
                            "from a sibling FROM item")
    if ctx.in_subquery:
        raise SubqueryError("INVALID_SUBQUERY_REFERENCE", str(err))
    raise err


def _coerce_pair(a, b):
    a_num = isinstance(a, (int, float)) and not isinstance(a, bool)
    b_num = isinstance(b, (int, float)) and not isinstance(b, bool)
    if a_num and not b_num and isinstance(b, str):
        nb = _parse_number(b.strip())
        if nb is not None:
            return a, nb
        return str(a), b
    if b_num and not a_num and isinstance(a, str):
        na = _parse_number(a.strip())
        if na is not None:
            return na, b
        return a, str(b)
    return a, b


_like_cache = {}


def like_match(value, pattern):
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
        rx = re.compile("".join(out), re.DOTALL)
        _like_cache[pattern] = rx
    return rx.fullmatch(value) is not None


def compare(op, a, b):
    if a is None or b is None:
        return None
    if op == "LIKE":
        return like_match(str(a), str(b))
    a, b = _coerce_pair(a, b)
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
        return None
    raise QueryError(f"Unknown operator {op}")


def compute_aggregate(agg, rows):
    if agg.filter is not None:
        rows = [r for r in rows if truthy(evaluate(agg.filter, r))]
    if agg.arg is None:
        return len(rows)
    vals = []
    for r in rows:
        v = evaluate(agg.arg, r)
        if v is not None:
            vals.append(v)
    return aggregate_values(agg.func, vals, getattr(agg.arg, "name", "?"))


class Sig15(float):
    """Float printed with 15 significant digits (used for averages)."""
    __slots__ = ()


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def finish_avg(total, count):
    if not count:
        return None
    v = total / count
    if v == int(v) and abs(v) < 1e15:
        return int(v)
    return Sig15(v)


def aggregate_values(func, vals, col_name):
    """Aggregate a list of non-NULL values."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        if not all(_is_num(v) for v in vals):
            raise QueryError(f"{func} requires a numeric column: {col_name}")
        total = sum(vals)
        if func == "AVG":
            return finish_avg(total, len(vals))
        if isinstance(total, float):
            total = round(total, 10)
        return total
    try:
        if func == "MIN":
            return min(vals)
        return max(vals)
    except TypeError:
        vals = [str(v) for v in vals]
        return min(vals) if func == "MIN" else max(vals)


def evaluate(expr, row, group=None):
    """Evaluate expr. `row` is a tuple of per-source rows. `group` is the list
    of rows in the current group (when evaluating aggregates)."""
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, ColumnRef):
        if expr.outer is not None:
            lvl, si, ci = expr.outer
            orow = _OUTER_ROWS[-(lvl + 1)]
            src = orow[si] if orow is not None else None
            return None if src is None else src[ci]
        si, ci = expr.resolved
        src = row[si] if row is not None else None
        return None if src is None else src[ci]
    if isinstance(expr, Arith):
        return arith(expr.op, evaluate(expr.left, row, group),
                     evaluate(expr.right, row, group))
    if isinstance(expr, Subquery):
        names, rows = run_subquery(expr, row)
        if len(names) != 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                "scalar subquery must return exactly one column")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery returned {len(rows)} rows")
        return rows[0][0] if rows else None
    if isinstance(expr, ExistsExpr):
        _, rows = run_subquery(expr, row)
        return bool(rows)
    if isinstance(expr, InSubquery):
        v = evaluate(expr.operand, row, group)
        names, rows = run_subquery(expr, row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "IN subquery must return exactly one column")
        if v is None:
            return None
        saw_null = False
        for r in rows:
            c = compare("=", v, r[0])
            if c is None:
                saw_null = True
            elif c:
                return not expr.negated
        if saw_null:
            return None
        return expr.negated
    if isinstance(expr, Aggregate):
        if group is None:
            raise QueryError("Aggregate not allowed here")
        return compute_aggregate(expr, group)
    if isinstance(expr, WindowFunc):
        return expr.cur
    if isinstance(expr, Not):
        v = evaluate(expr.operand, row, group)
        return None if v is None else (not truthy(v))
    if isinstance(expr, IsNull):
        v = evaluate(expr.operand, row, group)
        return (v is not None) if expr.negated else (v is None)
    if isinstance(expr, InList):
        v = evaluate(expr.operand, row, group)
        if v is None:
            return None
        saw_null = False
        found = False
        for it in expr.items:
            c = compare("=", v, evaluate(it, row, group))
            if c is None:
                saw_null = True
            elif c:
                found = True
                break
        if found:
            return not expr.negated
        if saw_null:
            return None
        return expr.negated
    if isinstance(expr, BinOp):
        if expr.op == "AND":
            l = evaluate(expr.left, row, group)
            if l is not None and not truthy(l):
                return False
            r = evaluate(expr.right, row, group)
            if r is not None and not truthy(r):
                return False
            if l is None or r is None:
                return None
            return True
        if expr.op == "OR":
            l = evaluate(expr.left, row, group)
            if l is not None and truthy(l):
                return True
            r = evaluate(expr.right, row, group)
            if r is not None and truthy(r):
                return True
            if l is None or r is None:
                return None
            return False
        return compare(expr.op, evaluate(expr.left, row, group),
                       evaluate(expr.right, row, group))
    raise QueryError("Unsupported expression")


def _to_num(v):
    if _is_num(v):
        return v
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, str):
        n = _parse_number(v.strip())
        if n is not None:
            return n
    raise QueryError(f"Cannot use {v!r} in arithmetic")


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return format_value(a) + format_value(b)
    a, b = _to_num(a), _to_num(b)
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    elif op in ("/", "%"):
        if b == 0:
            return None
        if op == "%":
            r = a % b
        else:
            r = a / b
            if isinstance(a, int) and isinstance(b, int) and r == int(r):
                r = int(r)
    else:
        raise QueryError(f"Unknown operator {op}")
    if isinstance(r, float):
        r = round(r, 10)
    return r


def truthy(v):
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return v != 0
    return bool(v)


def sort_key_value(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (1, v)
    return (2, str(v))


class Reverse:
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v

    def __lt__(self, other):
        return other.v < self.v

    def __eq__(self, other):
        return self.v == other.v


def _join_step(rows, ri_src, kind, on, sources):
    """Join accumulated row tuples (sources[:ri_src]) with sources[ri_src]."""
    if has_aggregate(on):
        raise QueryError("Aggregates are not allowed in ON")
    resolve_all(on, sources[:ri_src + 1])
    right_rows = sources[ri_src].rows
    joined = []
    right_matched = [False] * len(right_rows)
    hash_cols = None
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, ColumnRef) \
            and isinstance(on.right, ColumnRef) and on.left.resolved is not None \
            and on.right.resolved is not None:
        a, b = on.left.resolved, on.right.resolved
        if a[0] < ri_src and b[0] == ri_src:
            hash_cols = (a, b[1])
        elif b[0] < ri_src and a[0] == ri_src:
            hash_cols = (b, a[1])
    if hash_cols is not None:
        (ls, lc), rc = hash_cols
        index = {}
        for ri, rr in enumerate(right_rows):
            k = rr[rc]
            if k is None:
                continue
            index.setdefault(_hash_key(k), []).append(ri)
        for lr in rows:
            src = lr[ls]
            k = None if src is None else src[lc]
            matches = [] if k is None else index.get(_hash_key(k), [])
            matches = [ri for ri in matches if compare("=", k, right_rows[ri][rc])]
            if matches:
                for ri in matches:
                    right_matched[ri] = True
                    joined.append(lr + (right_rows[ri],))
            elif kind in ("LEFT", "FULL"):
                joined.append(lr + (None,))
    else:
        for lr in rows:
            found = False
            for ri, rr in enumerate(right_rows):
                if truthy(evaluate(on, lr + (rr,))):
                    found = True
                    right_matched[ri] = True
                    joined.append(lr + (rr,))
            if not found and kind in ("LEFT", "FULL"):
                joined.append(lr + (None,))
    if kind in ("RIGHT", "FULL"):
        pad = (None,) * ri_src
        for ri, rr in enumerate(right_rows):
            if not right_matched[ri]:
                joined.append(pad + (rr,))
    return joined


def _partition_signature(w):
    return tuple(p.resolved if isinstance(p, ColumnRef) else id(p) for p in w.partition)


def _order_sort_key(order, values):
    parts = []
    for (_, desc), v in zip(order, values):
        # NULLs sort last in both directions.
        if v is None:
            parts.append((1, (0, 0)))
        else:
            kv = sort_key_value(v)
            parts.append((0, Reverse(kv) if desc else kv))
    return parts


def compute_windows(wnodes, contexts):
    """Return {id(window_node): [value for each context row]}."""
    n = len(contexts)

    def ev(e, i):
        rep, grows = contexts[i]
        return evaluate(e, rep, grows)

    out = {}
    for w in wnodes:
        order = w.order
        if not order:
            # Without an explicit ORDER BY, reuse the ordering of another
            # window sharing the same partitioning (rows are processed in
            # that order), otherwise keep input order.
            sig = _partition_signature(w)
            for o in wnodes:
                if o.order and _partition_signature(o) == sig:
                    order = o.order
                    break
        parts = {}
        porder = []
        for i in range(n):
            k = tuple(_hash_key(ev(p, i)) for p in w.partition)
            if k not in parts:
                parts[k] = []
                porder.append(k)
            parts[k].append(i)
        result = [None] * n
        for pk in porder:
            idxs = parts[pk]
            if order:
                okeys = {i: [ev(e, i) for e, _ in order] for i in idxs}
                idxs = sorted(idxs, key=lambda i: _order_sort_key(order, okeys[i]))
                if w.order:
                    peer = [tuple(_hash_key(v) for v in okeys[i]) for i in idxs]
                else:
                    # Borrowed ordering only fixes row sequence; with no ORDER BY
                    # of its own every row of the partition is a peer.
                    peer = [()] * len(idxs)
            else:
                okeys = None
                peer = [()] * len(idxs)
            vals = _window_partition(w, order, idxs, okeys, peer, ev)
            for i, v in zip(idxs, vals):
                result[i] = v
        out[id(w)] = result
    return out


def _window_partition(w, order, idxs, okeys, peer, ev):
    m = len(idxs)
    pstart = [0] * m
    pend = [0] * m
    s = 0
    for j in range(m):
        if j > 0 and peer[j] != peer[j - 1]:
            s = j
        pstart[j] = s
    e = m - 1
    for j in range(m - 1, -1, -1):
        if j < m - 1 and peer[j] != peer[j + 1]:
            e = j
        pend[j] = e

    func = w.func
    if func == "ROW_NUMBER":
        return [j + 1 for j in range(m)]
    if func == "RANK":
        return [pstart[j] + 1 for j in range(m)]
    if func == "DENSE_RANK":
        res = []
        d = 0
        for j in range(m):
            if j == 0 or peer[j] != peer[j - 1]:
                d += 1
            res.append(d)
        return res

    mode, sb, eb = w.frame or ("RANGE", ("UP", 0), ("CR", 0))
    ov = None
    desc = False
    if mode == "RANGE" and (sb[0] in ("P", "F") or eb[0] in ("P", "F")):
        if len(w.order) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires exactly one ORDER BY expression")
        ov = [okeys[i][0] for i in idxs]
        desc = w.order[0][1]
        if any(v is not None and not _is_num(v) for v in ov):
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires a numeric ORDER BY expression")
    sgn = -1 if desc else 1

    def bound(b, j, is_start):
        kind, k = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return m - 1
        if mode == "ROWS":
            if kind == "CR":
                return j
            return j - k if kind == "P" else j + k
        if kind == "CR" or ov[j] is None:
            return pstart[j] if is_start else pend[j]
        target = sgn * ov[j] + (-k if kind == "P" else k)
        if is_start:
            for x in range(m):
                if ov[x] is not None and sgn * ov[x] >= target:
                    return x
            return m
        for x in range(m - 1, -1, -1):
            if ov[x] is not None and sgn * ov[x] <= target:
                return x
        return -1

    frames = []
    for j in range(m):
        lo = max(bound(sb, j, True), 0)
        hi = min(bound(eb, j, False), m - 1)
        frames.append((lo, hi))

    argvals = [ev(w.arg, i) for i in idxs] if w.arg is not None else None
    col_name = w.arg.name if isinstance(w.arg, ColumnRef) else "?"
    empty = 0 if func == "COUNT" else None

    if all(lo == 0 for lo, _ in frames):
        pref = _prefix_aggregates(func, argvals, m, col_name)
        return [pref[hi] if hi >= 0 else empty for _, hi in frames]

    memo = {}
    res = []
    for lo, hi in frames:
        if lo > hi:
            res.append(empty)
            continue
        key = (lo, hi)
        if key not in memo:
            if argvals is None:
                memo[key] = hi - lo + 1
            else:
                memo[key] = aggregate_values(
                    func, [v for v in argvals[lo:hi + 1] if v is not None], col_name)
        res.append(memo[key])
    return res


def _prefix_aggregates(func, argvals, m, col_name):
    """pref[p] = aggregate over partition rows 0..p."""
    pref = []
    if argvals is None:  # COUNT(*)
        return list(range(1, m + 1))
    cnt = 0
    total = 0
    best = None
    for p in range(m):
        v = argvals[p]
        if v is not None:
            cnt += 1
            if func in ("SUM", "AVG"):
                if not _is_num(v):
                    raise QueryError(f"{func} requires a numeric column: {col_name}")
                total += v
            elif func in ("MIN", "MAX"):
                try:
                    if best is None:
                        best = v
                    else:
                        best = min(best, v) if func == "MIN" else max(best, v)
                except TypeError:
                    best = aggregate_values(
                        func, [x for x in argvals[:p + 1] if x is not None], col_name)
        if func == "COUNT":
            pref.append(cnt)
        elif func == "SUM":
            pref.append(None if cnt == 0 else
                        (round(total, 10) if isinstance(total, float) else total))
        elif func == "AVG":
            pref.append(finish_avg(total, cnt))
        else:
            pref.append(best)
    return pref


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000

_CTX = []  # stack of execution contexts (top = query being executed)
_OUTER_ROWS = []  # stack of outer rows for correlated subqueries


class Ctx:
    """Execution context of one (sub)query evaluation."""

    def __init__(self, tables, cache, parent=None, scopes=(), ctes=None,
                 in_subquery=False, siblings=None):
        self.tables = tables
        self.cache = cache  # shared base-table cache: name -> (header, rows)
        self.parent = parent
        self.scopes = list(scopes)  # [(sources, owner_ctx)], nearest first
        self.ctes = ctes if ctes is not None else {}
        self.in_subquery = in_subquery
        self.siblings = siblings
        self.correlated = False
        self.subcache = {}

    def child(self, push_sources=None, **kw):
        scopes = self.scopes
        if push_sources is not None:
            scopes = [(push_sources, self)] + scopes
        kw.setdefault("ctes", self.ctes)
        return Ctx(self.tables, self.cache, parent=self, scopes=scopes, **kw)


class CteBinding:
    def __init__(self, spec, recursive, decl_ctx, ctes):
        self.spec = spec
        self.recursive = recursive
        self.decl = decl_ctx
        self.ctes = ctes
        self.state = "new"  # new / busy / recursing / done
        self.result = None
        self.working = None


def run_subquery(node, row):
    pctx, psources = node.env
    key = id(node)
    if key in pctx.subcache:
        return pctx.subcache[key]
    child = pctx.child(push_sources=psources, in_subquery=True)
    _OUTER_ROWS.append(row)
    try:
        res = run_query(node.query, child)
    finally:
        _OUTER_ROWS.pop()
    if not child.correlated:
        pctx.subcache[key] = res
    return res


def run_query(node, ctx):
    if isinstance(node, WithQuery):
        ctes = dict(ctx.ctes)
        for spec in node.ctes:
            ctes[spec.name.lower()] = None
        inner = ctx.child(ctes=ctes, in_subquery=ctx.in_subquery, siblings=ctx.siblings)
        for spec in node.ctes:
            ctes[spec.name.lower()] = CteBinding(spec, node.recursive, inner, ctes)
        res = run_query(node.body, inner)
        return res
    if isinstance(node, SetOp):
        return run_setop(node, ctx)
    _CTX.append(ctx)
    try:
        return execute(node, ctx)
    finally:
        _CTX.pop()


def _row_key(row):
    return tuple(_hash_key(v) for v in row)


def run_setop(node, ctx):
    lnames, lrows = run_query(node.left, ctx)
    rnames, rrows = run_query(node.right, ctx)
    if len(lnames) != len(rnames):
        raise QueryError("UNION operands must have the same number of columns")
    rows = list(lrows) + list(rrows)
    if not node.all:
        seen = set()
        uniq = []
        for r in rows:
            k = _row_key(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        rows = uniq
    if node.order_by:
        specs = []
        for expr, desc in node.order_by:
            idx = None
            if isinstance(expr, Literal) and isinstance(expr.value, int):
                idx = expr.value - 1
            elif isinstance(expr, ColumnRef):
                for i, n in enumerate(lnames):
                    if n.lower() == expr.name.lower():
                        idx = i
                        break
            if idx is None or not 0 <= idx < len(lnames):
                raise QueryError("ORDER BY of a UNION must reference an output column")
            specs.append((idx, desc))
        rows.sort(key=lambda r: _order_sort_key([(None, d) for _, d in specs],
                                                [r[i] for i, _ in specs]))
    if node.offset:
        rows = rows[node.offset:]
    if node.limit is not None:
        rows = rows[:node.limit]
    return lnames, rows


def _query_refs(node, name):
    """Does the query AST reference table `name` (case-insensitive)?"""
    name = name.lower()
    if isinstance(node, WithQuery):
        if any(c.name.lower() == name for c in node.ctes):
            return False
        return _query_refs(node.body, name)
    if isinstance(node, SetOp):
        return _query_refs(node.left, name) or _query_refs(node.right, name)
    if not isinstance(node, Query):
        return False
    refs = []
    if node.from_table is not None:
        refs.append(node.from_table)
    refs += [t for _, t, _ in node.joins]
    for tname, _ in refs:
        if isinstance(tname, str):
            if tname.lower() == name:
                return True
        elif _query_refs(tname, name):
            return True
    exprs = [e for e, _, _ in node.select if e is not None]
    exprs += [on for _, _, on in node.joins]
    exprs += [x for x in (node.where, node.having) if x is not None]
    exprs += [o for o, _ in node.order_by]
    for ex in exprs:
        for e in walk(ex):
            if isinstance(e, SUBQUERY_NODES) and _query_refs(e.query, name):
                return True
    return False


def materialize_cte(b):
    if b.state == "done":
        return b.result
    if b.state == "recursing":
        return b.working
    if b.state == "busy":
        raise CteError("CYCLIC_REFERENCE",
                       f"CTE {b.spec.name!r} references itself cyclically")
    spec = b.spec
    b.state = "busy"
    body = spec.query

    def new_ctx():
        return b.decl.child(ctes=b.ctes)

    try:
        if b.recursive and isinstance(body, SetOp) and _query_refs(body.right, spec.name) \
                and not _query_refs(body.left, spec.name):
            header, rows = _run_recursive(b, body, new_ctx)
        else:
            header, rows = run_query(body, new_ctx())
            header = _apply_cte_columns(spec, header)
    except Exception:
        b.state = "new"
        raise
    b.result = (header, rows)
    b.state = "done"
    return b.result


def _apply_cte_columns(spec, header):
    if spec.columns is None:
        return list(header)
    if len(spec.columns) != len(header):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE {spec.name!r} has {len(spec.columns)} column names but its "
                       f"query returns {len(header)} columns")
    return list(spec.columns)


def _run_recursive(b, body, new_ctx):
    spec = b.spec
    hdr, anchor = run_query(body.left, new_ctx())
    header = _apply_cte_columns(spec, hdr)
    seen = set()
    result = []
    for r in anchor:
        if not body.all:
            k = _row_key(r)
            if k in seen:
                continue
            seen.add(k)
        result.append(list(r))
    working = list(result)
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION_DEPTH:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"recursive CTE {spec.name!r} exceeded {MAX_RECURSION_DEPTH} iterations")
        b.state = "recursing"
        b.working = (header, working)
        try:
            names, new = run_query(body.right, new_ctx())
        finally:
            b.state = "busy"
        if len(names) != len(header):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive member of {spec.name!r} returns {len(names)} columns, "
                           f"expected {len(header)}")
        nxt = []
        for r in new:
            if not body.all:
                k = _row_key(r)
                if k in seen:
                    continue
                seen.add(k)
            nxt.append(list(r))
        result.extend(nxt)
        if len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"recursive CTE {spec.name!r} produced too many rows")
        working = nxt
    return header, result


def execute(q, ctx):
    tables = ctx.tables

    def load(ref, siblings):
        name, alias = ref
        if not isinstance(name, str):
            sub = ctx.child(in_subquery=True, siblings=set(siblings))
            header, rows = run_query(name, sub)
            return Source(alias or "", alias, list(header), rows)
        b = ctx.ctes.get(name.lower())
        if b is not None and not (b.state == "busy" and not b.recursive
                                  and (name in tables or name.replace(".", "_") in tables)):
            header, rows = materialize_cte(b)
            return Source(name, alias, header, rows)
        cached = ctx.cache.get(name)
        if cached is None:
            files = tables.get(name)
            if files is None:
                files = tables.get(name.replace(".", "_"))
            if files is None:
                if ctx.ctes:
                    raise CteError("CTE_NOT_FOUND", f"Unknown table or CTE: {name}")
                raise QueryError(f"Unknown table: {name}")
            cached = load_table(files, skip_empty=isinstance(files, ShardedFiles))
            ctx.cache[name] = cached
        header, rows = cached
        return Source(name, alias, header, rows)

    if q.from_table is None:
        sources = []
        seen_names = set()
    else:
        sources = [load(q.from_table, [])]
        seen_names = {sources[0].alias or sources[0].name}
    for _, ref, _ in q.joins:
        src = load(ref, seen_names)
        n = src.alias or src.name
        if n in seen_names:
            raise QueryError(f"Duplicate table name/alias: {n}")
        seen_names.add(n)
        sources.append(src)

    # Expand SELECT * and resolve names
    select = []
    for expr, alias, text in q.select:
        if expr is None:
            for si, s in enumerate(sources):
                for ci, h in enumerate(s.header):
                    ref = ColumnRef([h])
                    ref.resolved = (si, ci)
                    select.append((ref, None, h))
        else:
            resolve_all(expr, sources)
            select.append((expr, alias, text))

    for clause, cname in ((q.where, "WHERE"), (q.having, "HAVING")):
        if clause is not None and contains_window(clause):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"window functions are not allowed in {cname}")
    for _, _, on in q.joins:
        if contains_window(on):
            raise WindowError("INVALID_WINDOW_SPEC", "window functions are not allowed in ON")
    if q.where is not None:
        if has_aggregate(q.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        resolve_all(q.where, sources)
    for g in q.group_by:
        g.resolved = resolve_column(g, sources)

    out_names = []
    for expr, alias, text in select:
        if alias:
            out_names.append(alias)
        elif isinstance(expr, ColumnRef):
            out_names.append(expr.name)
        else:
            out_names.append(text)

    # ORDER BY: may reference output aliases/column positions
    order_specs = []  # (kind, payload, desc) kind: 'out' index or 'expr'
    for expr, desc in q.order_by:
        if isinstance(expr, Literal) and isinstance(expr.value, int) and not isinstance(expr.value, bool):
            idx = expr.value - 1
            if not 0 <= idx < len(select):
                raise QueryError("ORDER BY position out of range")
            order_specs.append(("out", idx, desc))
            continue
        if isinstance(expr, ColumnRef) and len(expr.parts) == 1:
            aliases = [i for i, (_, a, _) in enumerate(select) if a is not None and a == expr.name]
            if not aliases:
                aliases = [i for i, (_, a, _) in enumerate(select)
                           if a is not None and a.lower() == expr.name.lower()]
            if aliases:
                order_specs.append(("out", aliases[0], desc))
                continue
        resolve_all(expr, sources)
        order_specs.append(("expr", expr, desc))

    if q.having is not None:
        resolve_all(q.having, sources)

    grouped = bool(q.group_by) or any(has_aggregate(e) for e, _, _ in select) \
        or q.having is not None \
        or any(k == "expr" and has_aggregate(p) for k, p, _ in order_specs)

    if not grouped:
        for k, p, _ in order_specs:
            if k == "expr" and has_aggregate(p):
                raise QueryError("Aggregate in ORDER BY requires grouping")

    # Validate grouping
    if grouped:
        group_cols = {g.resolved for g in q.group_by}

        def check(expr, where):
            def rec(e):
                if isinstance(e, Aggregate):
                    return
                if isinstance(e, ColumnRef):
                    if e.outer is None and e.resolved not in group_cols:
                        raise QueryError(
                            f"Column '{'.'.join(e.parts)}' must appear in GROUP BY "
                            f"or be used in an aggregate ({where})")
                elif isinstance(e, (BinOp, Arith)):
                    rec(e.left)
                    rec(e.right)
                elif isinstance(e, (Not, IsNull, InSubquery)):
                    rec(e.operand)
                elif isinstance(e, InList):
                    rec(e.operand)
                    for it in e.items:
                        rec(it)
            rec(expr)

        for expr, _, _ in select:
            check(expr, "SELECT")
        if q.having is not None:
            check(q.having, "HAVING")
        for k, p, _ in order_specs:
            if k == "expr":
                check(p, "ORDER BY")

    # Build joined rows
    rows = [(r,) for r in sources[0].rows] if sources else [()]
    for ji, (kind, _, on) in enumerate(q.joins):
        rows = _join_step(rows, ji + 1, kind, on, sources)

    if q.where is not None:
        rows = [r for r in rows if truthy(evaluate(q.where, r))]

    # Contexts: list of (context_row, group) for each output row
    contexts = []
    if grouped:
        groups = {}
        order = []
        for r in rows:
            key = tuple(_hash_key(evaluate(g, r)) for g in q.group_by)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(r)
        if not q.group_by and not groups:
            groups[()] = []
            order.append(())
        for key in order:
            grows = groups[key]
            rep = grows[0] if grows else None
            if q.having is not None:
                hv = evaluate(q.having, rep, grows)
                if hv is None or not truthy(hv):
                    continue
            contexts.append((rep, grows))
    else:
        contexts = [(r, None) for r in rows]

    # Window functions are computed over the (grouped/filtered) rows.
    wnodes = []
    for e in [e for e, _, _ in select] + [p for k, p, _ in order_specs if k == "expr"]:
        for n in walk(e):
            if isinstance(n, WindowFunc) and all(n is not w for w in wnodes):
                wnodes.append(n)
    wvalues = compute_windows(wnodes, contexts) if wnodes else {}

    def set_window_row(i):
        for w in wnodes:
            w.cur = wvalues[id(w)][i]

    # Produce output rows: list of (values, context_row, group, index)
    results = []
    for i, (rep, grows) in enumerate(contexts):
        set_window_row(i)
        vals = [evaluate(e, rep, grows) for e, _, _ in select]
        results.append((vals, rep, grows, i))

    if q.distinct:
        seen = set()
        uniq = []
        for item in results:
            k = tuple(_hash_key(v) for v in item[0])
            if k in seen:
                continue
            seen.add(k)
            uniq.append(item)
        results = uniq

    if order_specs:
        def key(item):
            vals, rep, grows, idx = item
            if wnodes:
                set_window_row(idx)
            parts = []
            for kind, payload, desc in order_specs:
                if kind == "out":
                    v = vals[payload]
                else:
                    v = evaluate(payload, rep, grows)
                # NULLs sort last in both directions.
                if v is None:
                    parts.append((1, (0, 0)))
                else:
                    kv = sort_key_value(v)
                    parts.append((0, Reverse(kv) if desc else kv))
            return parts
        results.sort(key=key)

    out = [item[0] for item in results]
    if q.offset:
        out = out[q.offset:]
    if q.limit is not None:
        out = out[: q.limit]
    return out_names, out


def _hash_key(v):
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def format_value(v, null="NULL"):
    if v is None:
        return null
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, Sig15):
        s = f"{float(v):.15g}"
        if "e" not in s and "E" not in s:
            return s
    if isinstance(v, float):
        r = round(v, 10)
        s = repr(r)
        if "e" in s or "E" in s:
            s = f"{r:.10f}".rstrip("0").rstrip(".")
        return s
    return str(v)


def to_markdown(names, rows):
    cells = [[format_value(v) for v in r] for r in rows]
    header = [str(n) for n in names]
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


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(names)
        for r in rows:
            w.writerow([format_value(v, null="") for v in r])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a SQL file")
    ap.add_argument("--out", help="Optional output CSV path")
    ap.add_argument("--sharded", action="append", default=[],
                    metavar="TABLE=GLOB",
                    help="Combine all files matching GLOB into table TABLE "
                         "(may be repeated)")
    args = ap.parse_args(argv)
    try:
        sql = read_sql(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        tables = discover_tables(args.data)
        tables.update(discover_sharded(args.sharded))
        names, rows = run_query(query, Ctx(tables, {}))
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return e.exit_code
    except (OSError, csv.Error, UnicodeDecodeError) as e:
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
    code = main()
    # pyarrow's background thread pools can occasionally deadlock during
    # interpreter finalization; all output is complete here, so flush and
    # exit immediately without running teardown.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(code or 0)
