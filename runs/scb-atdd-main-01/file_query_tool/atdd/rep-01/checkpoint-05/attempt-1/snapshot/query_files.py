#!/usr/bin/env python3
"""Run read-only SQL SELECT queries (with CTEs, subqueries, window functions) over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally gz/bz2 compressed).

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
import math
import os
import re
import struct
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from parquet_reader import ParquetError, read_parquet  # noqa: E402


class QueryError(Exception):
    """Any user-facing error (bad SQL, unknown table/column, bad data)."""
    code = 1


class KindError(QueryError):
    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class WindowError(KindError):
    """WINDOW_ERROR group: INVALID_WINDOW_SPEC, FRAME_ERROR, NESTED_WINDOW_ERROR."""
    code = 3


class CteError(KindError):
    """CTE_ERROR group: INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED, CTE_NOT_FOUND,
    CYCLIC_REFERENCE."""
    code = 4


class SubqueryError(KindError):
    """SUBQUERY_ERROR group: SCALAR_SUBQUERY_MULTIPLE_ROWS, INVALID_SUBQUERY_REFERENCE,
    CORRELATED_SUBQUERY_ERROR."""
    code = 5


# --------------------------------------------------------------------------- values

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


def parse_cell(text):
    """Convert a raw CSV cell into a typed value (None for empty cells)."""
    if text is None or text == "":
        return None
    s = text.strip()
    if _INT_RE.match(s):
        return int(s)
    if _DEC_RE.match(s):
        try:
            return Decimal(s)
        except InvalidOperation:
            return text
    return text


def is_number(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def as_number(v):
    if is_number(v):
        return v
    if isinstance(v, str):
        n = parse_cell(v)
        if is_number(n):
            return n
    return None


def format_value(v, null="NULL"):
    if v is None:
        return null
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


def compare(a, b):
    """Return -1/0/1, or None if either side is NULL."""
    if a is None or b is None:
        return None
    if is_number(a) and is_number(b):
        pass
    elif is_number(a) or is_number(b):
        na, nb = as_number(a), as_number(b)
        if na is not None and nb is not None:
            a, b = na, nb
        else:
            a, b = format_value(a), format_value(b)
    else:
        a, b = str(a), str(b)
    return (a > b) - (a < b)


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_number(v):
        return (1, v)
    return (2, str(v))


def eq_key(v):
    """Hashable key under which equal SQL values collide."""
    if isinstance(v, Decimal) and v == v.to_integral_value():
        return int(v)
    return v


def like_to_regex(pattern):
    out = []
    for ch in pattern:
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(re.escape(ch))
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


# --------------------------------------------------------------------------- tokenizer

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "CROSS",
    "UNION", "INTERSECT", "EXCEPT", "IN", "EXISTS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<ident>\d+[A-Za-z_][A-Za-z0-9_$]*|[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<num>\d+(?:\.\d*)?|\.\d+)
  | (?P<op><=|>=|!=|<>|==|=|<|>|\(|\)|,|\.|\*|;|-|\+|/|%)
    """,
    re.VERBOSE | re.DOTALL,
)


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind, self.value, self.start, self.end = kind, value, start, end

    def is_kw(self, *words):
        return self.kind == "ident" and self.value.upper() in words


def tokenize(sql):
    tokens, pos = [], 0
    while pos < len(sql):
        m = _TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group()
        if kind == "str":
            tokens.append(Token("str", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qid":
            val = text[1:-1].replace('""', '"') if text[0] == '"' else text[1:-1]
            tokens.append(Token("qid", val, m.start(), m.end()))
        elif kind != "ws":
            tokens.append(Token(kind, text, m.start(), m.end()))
        pos = m.end()
    while tokens and tokens[-1].kind == "op" and tokens[-1].value == ";":
        tokens.pop()
    tokens.append(Token("eof", "", len(sql), len(sql)))
    return tokens


# --------------------------------------------------------------------------- parser
# Expressions are tuples:
#   ('col', parts, text)              column reference
#   ('lit', value)
#   ('agg', FUNC, col_or_None, text)  None means COUNT(*)
#   ('cmp', op, left, right)
#   ('like', left, right, negated)
#   ('isnull', expr, negated)
#   ('and', l, r) / ('or', l, r) / ('not', x)
#   ('star', qualifier_or_None)       select list only
#   ('win', FUNC, arg_or_None, partition, order, frame, text)
#       window function; partition: [expr], order: [(expr, desc)],
#       frame: (mode, start, end) with bounds ('UP',) ('P', n) ('CR',) ('F', n) ('UF',)


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0
        self.collectors = []  # sets of table names referenced by the cores being parsed

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "eof":
            self.i += 1
        return t

    def last_end(self):
        return self.toks[self.i - 1].end

    def accept_kw(self, *words):
        if self.cur.is_kw(*words):
            return self.advance()
        return None

    def expect_kw(self, word):
        if not self.cur.is_kw(word):
            raise QueryError(f"expected {word}, found {self.cur.value or 'end of query'!r}")
        return self.advance()

    def accept_op(self, *ops):
        if self.cur.kind == "op" and self.cur.value in ops:
            return self.advance()
        return None

    def expect_op(self, op):
        if not self.accept_op(op):
            raise QueryError(f"expected {op!r}, found {self.cur.value or 'end of query'!r}")

    def is_name(self, tok=None):
        tok = tok or self.cur
        return tok.kind == "qid" or (tok.kind == "ident" and tok.value.upper() not in KEYWORDS)

    def name(self):
        if not self.is_name():
            raise QueryError(f"expected identifier, found {self.cur.value or 'end of query'!r}")
        return self.advance().value

    def parse(self):
        st = self.statement()
        if self.cur.kind != "eof":
            raise QueryError(f"unexpected token {self.cur.value!r}")
        return st

    def starts_statement(self, tok=None):
        tok = tok or self.cur
        return tok.is_kw("SELECT", "WITH")

    def statement(self):
        """[WITH ...] core [UNION [ALL] core ...]"""
        st = {"with": [], "recursive": False}
        if self.accept_kw("WITH"):
            st["recursive"] = bool(self.accept_kw("RECURSIVE"))
            while True:
                st["with"].append(self.cte_def())
                if not self.accept_op(","):
                    break
            if self.cur.kind == "eof" or self.cur.is_kw("UNION") or \
                    (self.cur.kind == "op" and self.cur.value == ")"):
                raise CteError("INVALID_CTE_SYNTAX", "WITH clause must be followed by a query")
            if not self.cur.is_kw("SELECT"):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"expected SELECT after WITH clause, found {self.cur.value!r}")
        arms, alls = [self.core()], []
        while self.accept_kw("UNION"):
            alls.append(bool(self.accept_kw("ALL")))
            self.accept_kw("DISTINCT")
            arms.append(self.core())
        st["arms"], st["all"] = arms, alls
        st["order"], st["limit"], st["offset"] = [], None, None
        if len(arms) > 1:
            last = arms[-1]
            st["order"], st["limit"], st["offset"] = last["order"], last["limit"], last["offset"]
            last["order"], last["limit"], last["offset"] = [], None, None
        return st

    def cte_def(self):
        if not self.is_name():
            raise CteError("INVALID_CTE_SYNTAX",
                           f"expected CTE name, found {self.cur.value or 'end of query'!r}")
        name = self.advance().value
        cols = None
        if self.accept_op("("):
            cols = [self.name()]
            while self.accept_op(","):
                cols.append(self.name())
            if not self.accept_op(")"):
                raise CteError("INVALID_CTE_SYNTAX", f"expected ')' after column list of {name}")
        if not self.accept_kw("AS"):
            raise CteError("INVALID_CTE_SYNTAX", f"expected AS after CTE name {name}")
        if not self.accept_op("("):
            raise CteError("INVALID_CTE_SYNTAX", f"CTE {name} body must be in parentheses")
        if not self.starts_statement():
            raise CteError("INVALID_CTE_SYNTAX", f"CTE {name} body must be a SELECT")
        body = self.statement()
        if not self.accept_op(")"):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"expected ')' closing CTE {name}, found "
                           f"{self.cur.value or 'end of query'!r}")
        return {"name": name, "cols": cols, "body": body}

    def core(self):
        self.collectors.append(set())
        try:
            q = self.core_inner()
        finally:
            refs = self.collectors.pop()
        for c in self.collectors:
            c |= refs
        q["refs"] = refs
        return q

    def core_inner(self):
        q = {}
        self.expect_kw("SELECT")
        q["distinct"] = bool(self.accept_kw("DISTINCT"))
        q["select"] = [self.select_item()]
        while self.accept_op(","):
            q["select"].append(self.select_item())
        q["from"] = None
        q["joins"] = []
        if self.accept_kw("FROM"):
            q["from"] = self.table_ref()
        while q["from"] is not None:
            jt = self.join_type()
            if jt is None:
                break
            table = self.table_ref()
            on = None
            if jt != "CROSS":
                self.expect_kw("ON")
                on = self.bool_expr()
            q["joins"].append((jt, table, on))
        q["where"] = self.bool_expr() if self.accept_kw("WHERE") else None
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.operand())
            while self.accept_op(","):
                q["group"].append(self.operand())
        q["having"] = self.bool_expr() if self.accept_kw("HAVING") else None
        q["order"] = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q["order"].append(self.order_item())
            while self.accept_op(","):
                q["order"].append(self.order_item())
        q["limit"] = q["offset"] = None
        for _ in range(2):
            if q["limit"] is None and self.accept_kw("LIMIT"):
                q["limit"] = self.nonneg_int("LIMIT")
            elif q["offset"] is None and self.accept_kw("OFFSET"):
                q["offset"] = self.nonneg_int("OFFSET")
        return q

    def nonneg_int(self, what):
        t = self.advance()
        if t.kind != "num" or not t.value.isdigit():
            raise QueryError(f"{what} requires a non-negative integer")
        return int(t.value)

    def join_type(self):
        c = self.cur
        if c.is_kw("JOIN"):
            self.advance()
            return "INNER"
        if c.is_kw("INNER", "CROSS"):
            self.advance()
            self.expect_kw("JOIN")
            return c.value.upper()
        if c.is_kw("LEFT", "RIGHT", "FULL"):
            self.advance()
            self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            return c.value.upper()
        return None

    def table_ref(self):
        sub = None
        if self.cur.kind == "op" and self.cur.value == "(" and self.starts_statement(self.peek()):
            self.advance()
            sub = self.statement()
            self.expect_op(")")
            name = None
        else:
            parts = [self.name()]
            while self.accept_op("."):
                parts.append(self.name())
            name = ".".join(parts)
            if self.collectors:
                self.collectors[-1].add(name.lower())
        alias = None
        if self.accept_kw("AS"):
            alias = self.name()
        elif self.is_name():
            alias = self.advance().value
        return {"name": name, "alias": alias, "sub": sub}

    def select_item(self):
        if self.accept_op("*"):
            return {"expr": ("star", None), "alias": None}
        save = self.i
        if self.is_name():
            parts = [self.advance().value]
            while self.accept_op("."):
                if self.accept_op("*"):
                    return {"expr": ("star", ".".join(parts)), "alias": None}
                if not self.is_name():
                    break
                parts.append(self.advance().value)
        self.i = save
        start = self.cur.start
        expr = self.operand()
        text = self.sql[start:self.last_end()]
        alias = None
        if self.accept_kw("AS"):
            alias = self.advance().value if self.cur.kind == "str" else self.name()
        elif self.is_name() or self.cur.kind == "str":
            alias = self.advance().value
        return {"expr": expr, "alias": alias, "text": text}

    def order_item(self):
        expr = self.operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    def bool_expr(self):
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
        left = self.operand()
        c = self.cur
        if c.kind == "op" and c.value in ("=", "==", "!=", "<>", "<", "<=", ">", ">="):
            self.advance()
            op = {"==": "=", "<>": "!="}.get(c.value, c.value)
            return ("cmp", op, left, self.operand())
        if c.is_kw("NOT") and self.peek().is_kw("LIKE"):
            self.advance()
            self.advance()
            return ("like", left, self.operand(), True)
        if c.is_kw("IN") or (c.is_kw("NOT") and self.peek().is_kw("IN")):
            neg = bool(self.accept_kw("NOT"))
            self.advance()
            self.expect_op("(")
            if self.starts_statement():
                sub = self.statement()
                self.expect_op(")")
                return ("in", left, sub, None, neg)
            items = [self.operand()]
            while self.accept_op(","):
                items.append(self.operand())
            self.expect_op(")")
            return ("in", left, None, items, neg)
        if self.accept_kw("LIKE"):
            return ("like", left, self.operand(), False)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        return left

    def operand(self):
        left = self.mul_expr()
        while self.cur.kind == "op" and self.cur.value in ("+", "-"):
            op = self.advance().value
            left = ("arith", op, left, self.mul_expr())
        return left

    def mul_expr(self):
        left = self.unary()
        while self.cur.kind == "op" and self.cur.value in ("*", "/", "%"):
            op = self.advance().value
            left = ("arith", op, left, self.unary())
        return left

    def unary(self):
        c = self.cur
        if c.kind == "op" and c.value in ("-", "+") and self.peek().kind != "num":
            self.advance()
            e = self.unary()
            return ("neg", e) if c.value == "-" else e
        return self.primary()

    def filter_clause(self):
        if self.cur.is_kw("FILTER") and self.peek().kind == "op" and self.peek().value == "(":
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            f = self.bool_expr()
            self.expect_op(")")
            if contains_win(f):
                raise WindowError("NESTED_WINDOW_ERROR", "window function inside FILTER")
            return f
        return None

    def primary(self):
        c = self.cur
        if c.kind == "op" and c.value == "(":
            start = c.start
            self.advance()
            if self.starts_statement():
                sub = self.statement()
                self.expect_op(")")
                return ("subq", sub, self.sql[start:self.last_end()])
            e = self.bool_expr()
            self.expect_op(")")
            return e
        if c.is_kw("EXISTS") and self.peek().kind == "op" and self.peek().value == "(":
            self.advance()
            self.advance()
            if not self.starts_statement():
                raise QueryError("EXISTS requires a subquery")
            sub = self.statement()
            self.expect_op(")")
            return ("exists", sub)
        if c.kind == "str":
            self.advance()
            return ("lit", c.value)
        if c.kind == "op" and c.value in ("-", "+") and self.peek().kind == "num":
            self.advance()
            v = parse_cell(self.advance().value)
            return ("lit", -v if c.value == "-" else v)
        if c.kind == "num":
            self.advance()
            return ("lit", parse_cell(c.value))
        if c.is_kw("NULL"):
            self.advance()
            return ("lit", None)
        if (c.kind == "ident" and c.value.upper() in RANKING
                and self.peek().kind == "op" and self.peek().value == "("):
            start = c.start
            func = self.advance().value.upper()
            self.expect_op("(")
            self.expect_op(")")
            if not self.cur.is_kw("OVER"):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"{func}() requires an OVER clause")
            self.advance()
            part, order, frame = self.window_spec()
            return ("win", func, None, part, order, frame, self.sql[start:self.last_end()],
                    None)
        if (c.kind == "ident" and c.value.upper() in AGGREGATES
                and self.peek().kind == "op" and self.peek().value == "("):
            start = c.start
            func = self.advance().value.upper()
            self.expect_op("(")
            if self.accept_op("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not allowed")
                arg = None
            else:
                arg = self.operand()
            self.expect_op(")")
            filt = self.filter_clause()
            if self.cur.is_kw("OVER"):
                self.advance()
                if arg is not None and contains_win(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "window functions cannot be nested")
                part, order, frame = self.window_spec()
                return ("win", func, arg, part, order, frame, self.sql[start:self.last_end()],
                        filt)
            if arg is not None and contains_win(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window function inside an aggregate")
            if arg is not None and contains_agg(arg):
                raise QueryError("aggregate functions cannot be nested")
            return ("agg", func, arg, self.sql[start:self.last_end()], filt)
        if self.is_name():
            return self.column_ref()
        raise QueryError(f"unexpected token {c.value or 'end of query'!r}")

    def window_spec(self):
        self.expect_op("(")
        part, order, frame = [], [], None
        if self.accept_kw("PARTITION"):
            self.expect_kw("BY")
            part.append(self.window_operand())
            while self.accept_op(","):
                part.append(self.window_operand())
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            order.append(self.window_order_item())
            while self.accept_op(","):
                order.append(self.window_order_item())
        if self.cur.is_kw("ROWS", "RANGE"):
            frame = self.frame_clause()
        self.expect_op(")")
        if frame is None:
            frame = ("RANGE", ("UP",), ("CR",))
        return part, order, frame

    def window_operand(self):
        e = self.operand()
        if contains_win(e):
            raise WindowError("NESTED_WINDOW_ERROR", "window functions cannot be nested")
        return e

    def window_order_item(self):
        e = self.window_operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (e, desc)

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound()
            self.expect_kw("AND")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = ("CR",)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "frame cannot start at UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "frame cannot end at UNBOUNDED PRECEDING")
        if bound_pos(start) > bound_pos(end):
            raise WindowError("FRAME_ERROR", "frame start is after frame end")
        if mode == "RANGE" and (start[0] in ("P", "F") or end[0] in ("P", "F")):
            raise WindowError("FRAME_ERROR",
                              "RANGE frames support only UNBOUNDED and CURRENT ROW bounds")
        return (mode, start, end)

    def frame_bound(self):
        if self.accept_kw("UNBOUNDED"):
            if self.accept_kw("PRECEDING"):
                return ("UP",)
            if self.accept_kw("FOLLOWING"):
                return ("UF",)
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.accept_kw("CURRENT"):
            if not self.accept_kw("ROW"):
                raise WindowError("FRAME_ERROR", "expected ROW after CURRENT")
            return ("CR",)
        if self.cur.kind == "num" and self.cur.value.isdigit():
            n = int(self.advance().value)
            if self.accept_kw("PRECEDING"):
                return ("P", n)
            if self.accept_kw("FOLLOWING"):
                return ("F", n)
            raise WindowError("FRAME_ERROR", f"expected PRECEDING or FOLLOWING after {n}")
        raise WindowError("FRAME_ERROR",
                          f"invalid frame bound {self.cur.value or 'end of query'!r}")

    def column_ref(self):
        start = self.cur.start
        parts = [self.name()]
        while self.accept_op("."):
            parts.append(self.name())
        return ("col", tuple(parts), self.sql[start:self.last_end()])


# --------------------------------------------------------------------------- data

FORMAT_SUFFIXES = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".tab": "tsv",
    ".json": "json",
    ".jsonl": "jsonl",
    ".ndjson": "jsonl",
    ".parquet": "parquet",
    ".pq": "parquet",
}
COMPRESSION_SUFFIXES = {".gz": "gz", ".gzip": "gz", ".bz2": "bz2"}


def classify_file(fn):
    """Return (base name, format, compression) or None if not a data file."""
    lower = fn.lower()
    comp = None
    for suf, kind in COMPRESSION_SUFFIXES.items():
        if lower.endswith(suf):
            comp = kind
            fn, lower = fn[: -len(suf)], lower[: -len(suf)]
            break
    for suf, kind in FORMAT_SUFFIXES.items():
        if lower.endswith(suf) and len(fn) > len(suf):
            return fn[: -len(suf)], kind, comp
    return None


def discover_tables(data_dir):
    root = Path(data_dir)
    if not root.is_dir():
        raise QueryError(f"data directory not found: {data_dir}")
    tables = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = classify_file(fn)
            if info is None:
                continue
            p = Path(dirpath) / fn
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            parts = list(rel.parts[:-1]) + [info[0]]
            name = ".".join(x.replace(".", "_") for x in parts).lower()
            tables.setdefault(name, []).append((p, info[1], info[2]))
    return tables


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
    except UnicodeDecodeError as e:
        raise QueryError(f"cannot decode {path} as UTF-8: {e}")


def load_delimited(text, path, delimiter):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None)
    if not header or all(h.strip() == "" for h in header):
        raise QueryError(f"invalid file (no header): {path}")
    header = [h.strip() for h in header]
    n = len(header)
    rows = []
    for raw in reader:
        if not raw:
            continue
        if len(raw) < n:
            raw = raw + [""] * (n - len(raw))
        rows.append(tuple(parse_cell(c) for c in raw[:n]))
    return header, rows


def json_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False)


def records_to_table(records, path):
    header, seen = [], set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"unsupported JSON layout in {path}: expected objects")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [tuple(json_value(rec.get(k)) for k in header) for rec in records]
    return header, rows


def json_to_table(obj, path):
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        # pandas "split" orientation
        if set(obj) >= {"columns", "data"} and isinstance(obj["columns"], list) \
                and isinstance(obj["data"], list) and set(obj) <= {"columns", "data", "index"}:
            header = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                if not isinstance(r, list):
                    raise QueryError(f"unsupported JSON layout in {path}")
                r = list(r) + [None] * (len(header) - len(r))
                rows.append(tuple(json_value(v) for v in r[: len(header)]))
            return header, rows
        values = list(obj.values())
        if values and all(isinstance(v, list) for v in values):
            header = list(obj.keys())
            n = max(len(v) for v in values)
            rows = [tuple(json_value(col[i]) if i < len(col) else None for col in values)
                    for i in range(n)]
            return header, rows
        if values and all(isinstance(v, dict) for v in values):
            # pandas "columns" orientation: {col: {index: value}}
            header = list(obj.keys())
            index = []
            seen = set()
            for v in values:
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            rows = [tuple(json_value(obj[c].get(i)) for c in header) for i in index]
            return header, rows
        return records_to_table([obj], path)
    raise QueryError(f"unsupported JSON layout in {path}")


def load_jsonl(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise QueryError(f"invalid JSON on line {lineno} of {path}: {e}")
    return records_to_table(records, path)


def load_json(text, path):
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return load_jsonl(text, path)
    return json_to_table(obj, path)


def load_parquet(data, path):
    try:
        return read_parquet(data)
    except ParquetError as e:
        raise QueryError(f"cannot read parquet file {path}: {e}")
    except (IndexError, struct.error, KeyError, TypeError, ValueError) as e:
        raise QueryError(f"cannot read parquet file {path}: corrupt or unsupported ({e})")


def load_file(path, fmt, comp):
    try:
        data = read_bytes(path, comp)
    except (OSError, EOFError) as e:
        raise QueryError(f"cannot read {path}: {e}")
    if fmt == "parquet":
        return load_parquet(data, path)
    text = decode_text(data, path)
    if fmt == "csv":
        return load_delimited(text, path, ",")
    if fmt == "tsv":
        return load_delimited(text, path, "\t")
    if fmt == "jsonl":
        return load_jsonl(text, path)
    return load_json(text, path)


def load_table(files):
    header, rows, first = None, [], None
    for entry in files:
        path, fmt, comp = entry[:3]
        sharded = len(entry) > 3 and entry[3]
        if sharded:
            try:
                if os.path.getsize(path) == 0:
                    continue  # an empty shard contributes nothing
            except OSError as e:
                raise QueryError(f"cannot read {path}: {e}")
        h, r = load_file(path, fmt, comp)
        if sharded and not h and not r:
            continue
        if header is None:
            header, first = h, path
        elif h != header:
            raise QueryError(
                f"files for the same table have different columns: "
                f"{first} has {header}, {path} has {h}")
        rows.extend(r)
    return header, rows


# --------------------------------------------------------------------------- engine

class Schema:
    def __init__(self, env=None, outer=()):
        self.cols = []  # (bindings: set of lowercase qualifiers, lowercase name, display)
        self.bindings = set()
        self.env = env
        # enclosing query scopes, innermost first: (frozen Schema, row, [correlated flag])
        self.outer = list(outer)

    def add_table(self, bindings, header):
        self.bindings |= bindings
        for h in header:
            self.cols.append((bindings, h.lower(), h))

    def snapshot(self):
        s = Schema(self.env, self.outer)
        s.cols = list(self.cols)
        s.bindings = set(self.bindings)
        return s

    def matches(self, parts):
        col = parts[-1].lower()
        qual = ".".join(parts[:-1]).lower() if len(parts) > 1 else None
        return [i for i, (b, c, _) in enumerate(self.cols)
                if c == col and (qual is None or qual in b)]

    def resolve(self, parts, text):
        matches = self.matches(parts)
        if not matches:
            raise QueryError(f"unknown column: {text}")
        if len(matches) > 1:
            raise QueryError(f"ambiguous column: {text}")
        return matches[0]

    def resolve_any(self, parts, text):
        """Resolve locally, then in enclosing scopes (correlated reference -> literal)."""
        m = self.matches(parts)
        if len(m) == 1:
            return ("col", m[0])
        if len(m) > 1:
            raise QueryError(f"ambiguous column: {text}")
        for k, (fs, row, _flag) in enumerate(self.outer):
            m = fs.matches(parts)
            if len(m) > 1:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    f"ambiguous outer reference: {text}")
            if len(m) == 1:
                for j in range(k + 1):
                    self.outer[j][2][0] = True
                return ("lit", row[m[0]])
        if self.outer and len(parts) > 1:
            qual = ".".join(parts[:-1]).lower()
            if qual not in self.bindings and all(qual not in fs.bindings
                                                 for fs, _r, _f in self.outer):
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    f"unknown table or alias in subquery reference: {text}")
        raise QueryError(f"unknown column: {text}")

    def try_resolve(self, parts, text):
        try:
            return self.resolve(parts, text)
        except QueryError:
            return None


def bound_pos(b):
    if b[0] == "P":
        return (1, -b[1])
    if b[0] == "F":
        return (3, b[1])
    return {"UP": (0, 0), "CR": (2, 0), "UF": (4, 0)}[b[0]]


def children(e):
    k = e[0]
    if k == "win":
        out = [] if e[2] is None else [e[2]]
        out.extend(e[3])
        out.extend(x for x, _d in e[4])
        return out
    if k == "cmp":
        return [e[2], e[3]]
    if k == "like":
        return [e[1], e[2]]
    if k in ("and", "or"):
        return [e[1], e[2]]
    if k in ("not", "isnull", "neg"):
        return [e[1]]
    if k == "arith":
        return [e[2], e[3]]
    if k == "in":
        return [e[1]] + list(e[3] or [])
    return []


def contains_win(e):
    return e[0] == "win" or any(contains_win(c) for c in children(e))


def collect_wins(e, out):
    if e[0] == "win":
        if all(w is not e for w in out):
            out.append(e)
        return out
    for c in children(e):
        collect_wins(c, out)
    return out


def contains_agg(e):
    return e[0] == "agg" or any(contains_agg(c) for c in children(e))


def free_columns(e, out):
    """Collect compiled column refs that are not inside aggregate calls."""
    if e[0] == "col":
        out.append(e)
    for c in children(e):
        free_columns(c, out)
    return out


def compile_expr(e, schema, allow_agg, subst=None, allow_win=False):
    """Resolve column references to row indexes.

    subst: {"priority": {...}} or {"fallback": {...}} mapping lowercase select
    aliases to compiled select expressions (for ORDER BY / HAVING).
    """
    k = e[0]
    rec = lambda x: compile_expr(x, schema, allow_agg, subst, allow_win)  # noqa: E731
    if k == "win":
        if allow_win == "nested":
            raise WindowError("NESTED_WINDOW_ERROR", "window functions cannot be nested")
        if not allow_win:
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"window function {e[6]} not allowed here")
        sub = lambda x: compile_expr(x, schema, allow_agg, None, "nested")  # noqa: E731
        arg = None if e[2] is None else sub(e[2])
        part = [sub(x) for x in e[3]]
        order = [(sub(x), d) for x, d in e[4]]
        filt = None if e[7] is None else compile_expr(e[7], schema, False)
        return ("win", e[1], arg, part, order, e[5], e[6], filt)
    if k == "col":
        if subst is not None and len(e[1]) == 1:
            key = e[1][0].lower()
            if key in subst.get("priority", {}):
                return subst["priority"][key]
            if key in subst.get("fallback", {}) and schema.try_resolve(e[1], e[2]) is None:
                return subst["fallback"][key]
        return schema.resolve_any(e[1], e[2])
    if k == "lit":
        return e
    if k == "agg":
        if not allow_agg:
            raise QueryError(f"aggregate {e[3]} not allowed here")
        arg = None if e[2] is None else compile_expr(e[2], schema, False)
        filt = None if e[4] is None else compile_expr(e[4], schema, False)
        return ("agg", e[1], arg, e[3], filt)
    if k == "arith":
        return ("arith", e[1], rec(e[2]), rec(e[3]))
    if k == "neg":
        return ("neg", rec(e[1]))
    if k == "subq":
        return ("subq", SubPlan(e[1], schema), e[2])
    if k == "exists":
        return ("exists", SubPlan(e[1], schema))
    if k == "in":
        if e[2] is not None:
            return ("in", rec(e[1]), SubPlan(e[2], schema), None, e[4])
        return ("in", rec(e[1]), None, [rec(x) for x in e[3]], e[4])
    if k == "cmp":
        return ("cmp", e[1], rec(e[2]), rec(e[3]))
    if k == "like":
        return ("like", rec(e[1]), rec(e[2]), e[3])
    if k in ("and", "or"):
        return (k, rec(e[1]), rec(e[2]))
    if k == "not":
        return ("not", rec(e[1]))
    if k == "isnull":
        return ("isnull", rec(e[1]), e[2])
    raise QueryError(f"unsupported expression {k}")


def compute_agg(func, arg, filt, rows):
    if filt is not None:
        rows = [r for r in rows if truth(evaluate(filt, Ctx(r))) is True]
    if arg is None:
        return len(rows)  # COUNT(*)
    if arg[0] == "col":
        i = arg[1]
        vals = [r[i] for r in rows]
    else:
        vals = [evaluate(arg, Ctx(r)) for r in rows]
    return agg_values(func, [v for v in vals if v is not None])


class SubPlan:
    """A subquery bound to the scope it appears in.

    Each run binds the current outer row; correlated references compile to
    literals.  Results of uncorrelated subqueries are cached.
    """

    def __init__(self, stmt, schema):
        self.stmt = stmt
        self.env = schema.env
        self.frozen = schema.snapshot()
        self.outer = schema.outer
        self.cached = None

    def run(self, row):
        if self.cached is not None:
            return self.cached
        flag = [False]
        frames = [(self.frozen, row, flag)] + self.outer
        res = execute_stmt(self.stmt, self.env, frames)
        if not flag[0]:
            self.cached = res
        return res

    def column(self, row, what):
        header, rows = self.run(row)
        if len(header) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"{what} subquery must return exactly one column, "
                                f"got {len(header)}")
        return rows


def arith(op, a, b):
    if a is None or b is None:
        return None
    na, nb = as_number(a), as_number(b)
    if na is None or nb is None:
        bad = a if na is None else b
        raise QueryError(f"arithmetic on non-numeric value {format_value(bad)!r}")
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
    return avg_value(na, nb)


def avg_value(total, count):
    q = Decimal(total) / Decimal(count)
    r = Decimal(format(q, ".15g"))
    if r == r.to_integral_value():
        return int(r)
    return r.normalize()


def agg_values(func, vals):
    """Aggregate a list of non-NULL values (COUNT counts them)."""
    if func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if func in ("SUM", "AVG"):
        total = 0
        for v in vals:
            n = as_number(v)
            if n is None:
                raise QueryError(f"{func} over non-numeric value {v!r}")
            total = total + n
        return avg_value(total, len(vals)) if func == "AVG" else total
    best = vals[0]
    for v in vals[1:]:
        c = compare(v, best)
        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
            best = v
    return best


class Ctx:
    """Evaluation context: a representative row, optionally with its group."""
    __slots__ = ("row", "group", "cache", "out")

    def __init__(self, row, group=None):
        self.row = row
        self.group = group
        self.cache = {}
        self.out = None


def truth(v):
    if v is None or isinstance(v, bool):
        return v
    n = as_number(v)
    return n is not None and n != 0


_CMP = {"=": lambda c: c == 0, "!=": lambda c: c != 0, "<": lambda c: c < 0,
        "<=": lambda c: c <= 0, ">": lambda c: c > 0, ">=": lambda c: c >= 0}


def evaluate(e, ctx):
    k = e[0]
    if k == "col":
        return ctx.row[e[1]]
    if k == "lit":
        return e[1]
    if k == "out":
        return ctx.out[e[1]]
    if k == "win":
        return ctx.cache[("win", id(e))]
    if k == "agg":
        key = ("agg", id(e))
        if key not in ctx.cache:
            rows = ctx.group if ctx.group is not None else [ctx.row]
            ctx.cache[key] = compute_agg(e[1], e[2], e[4], rows)
        return ctx.cache[key]
    if k == "arith":
        return arith(e[1], evaluate(e[2], ctx), evaluate(e[3], ctx))
    if k == "neg":
        v = evaluate(e[1], ctx)
        if v is None:
            return None
        n = as_number(v)
        if n is None:
            raise QueryError(f"cannot negate non-numeric value {format_value(v)!r}")
        return -n
    if k == "subq":
        rows = e[1].column(ctx.row, "scalar")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery {e[2]} returned {len(rows)} rows")
        return rows[0][0] if rows else None
    if k == "exists":
        return bool(e[1].run(ctx.row)[1])
    if k == "in":
        v = evaluate(e[1], ctx)
        if e[2] is not None:
            vals = [r[0] for r in e[2].column(ctx.row, "IN")]
        else:
            vals = [evaluate(x, ctx) for x in e[3]]
        if not vals:
            res = False
        elif v is None:
            res = None
        else:
            res, saw_null = False, False
            for x in vals:
                c = compare(v, x)
                if c is None:
                    saw_null = True
                elif c == 0:
                    res = True
                    break
            if not res and saw_null:
                res = None
        if res is None:
            return None
        return not res if e[4] else res
    if k == "cmp":
        c = compare(evaluate(e[2], ctx), evaluate(e[3], ctx))
        return None if c is None else _CMP[e[1]](c)
    if k == "like":
        v, p = evaluate(e[1], ctx), evaluate(e[2], ctx)
        if v is None or p is None:
            return None
        res = bool(like_to_regex(format_value(p)).match(format_value(v)))
        return not res if e[3] else res
    if k == "and":
        a = truth(evaluate(e[1], ctx))
        if a is False:
            return False
        b = truth(evaluate(e[2], ctx))
        if b is False:
            return False
        return None if (a is None or b is None) else True
    if k == "or":
        a = truth(evaluate(e[1], ctx))
        if a is True:
            return True
        b = truth(evaluate(e[2], ctx))
        if b is True:
            return True
        return None if (a is None or b is None) else False
    if k == "not":
        a = truth(evaluate(e[1], ctx))
        return None if a is None else not a
    if k == "isnull":
        v = evaluate(e[1], ctx) is None
        return not v if e[2] else v
    raise QueryError(f"cannot evaluate {k}")


def window_sort_key(v, desc):
    # NULLs sort after non-NULL values in both directions.
    if v is None:
        return (0 if desc else 1, 0)
    return (1 if desc else 0, sort_key(v))


def compute_windows(wins, contexts):
    """Evaluate window functions, storing each result in ctx.cache.

    Windows are processed in select-list order; each one re-sequences the rows
    (by partition, then window ORDER BY), and a window without ORDER BY sees its
    partition's rows in the sequence left by the previous window.
    """
    seq = list(contexts)
    for w in wins:
        _k, func, arg, part, order, frame, _text, filt = w
        key = ("win", id(w))
        partitions = {}
        for c in seq:
            pk = tuple(eq_key(evaluate(p, c)) for p in part)
            partitions.setdefault(pk, []).append(c)
        new_seq = []
        for rows in partitions.values():
            if order:
                keyed = [(c, [window_sort_key(evaluate(x, c), d) for x, d in order])
                         for c in rows]
                for i in range(len(order) - 1, -1, -1):
                    keyed.sort(key=lambda t, i=i: t[1][i], reverse=order[i][1])
                rows = [c for c, _ in keyed]
                okeys = [tuple(k) for _, k in keyed]
            else:
                okeys = [()] * len(rows)
            new_seq.extend(rows)
            compute_partition(func, arg, frame, rows, okeys, key, filt)
        seq = new_seq


def compute_partition(func, arg, frame, rows, okeys, key, filt=None):
    n = len(rows)
    first_peer, last_peer = [0] * n, [0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and okeys[j + 1] == okeys[i]:
            j += 1
        for t in range(i, j + 1):
            first_peer[t], last_peer[t] = i, j
        i = j + 1
    if func in RANKING:
        dense = 0
        for i in range(n):
            if func == "ROW_NUMBER":
                v = i + 1
            elif func == "RANK":
                v = first_peer[i] + 1
            else:
                if first_peer[i] == i:
                    dense += 1
                v = dense
            rows[i].cache[key] = v
        return

    mode, start, end = frame

    def bound(b, i, is_start):
        t = b[0]
        if t == "UP":
            return 0
        if t == "UF":
            return n - 1
        if t == "CR":
            if mode == "RANGE":
                return first_peer[i] if is_start else last_peer[i]
            return i
        if t == "P":
            return i - b[1]
        return i + b[1]

    if arg is None:
        vals = [1] * n  # COUNT(*): every row counts
    else:
        vals = [evaluate(arg, c) for c in rows]
    if filt is not None:
        vals = [v if truth(evaluate(filt, Ctx(c.row))) is True else None
                for v, c in zip(vals, rows)]

    if start[0] == "UP":
        # running aggregate: the frame end never moves backwards
        count, total, best, pos = 0, 0, None, 0
        for i in range(n):
            e = min(bound(end, i, False), n - 1)
            while pos <= e:
                v = vals[pos]
                pos += 1
                if v is None:
                    continue
                count += 1
                if func in ("SUM", "AVG"):
                    num = as_number(v)
                    if num is None:
                        raise QueryError(f"{func} over non-numeric value {v!r}")
                    total = total + num
                elif func in ("MIN", "MAX"):
                    if best is None:
                        best = v
                    else:
                        c = compare(v, best)
                        if (func == "MIN" and c < 0) or (func == "MAX" and c > 0):
                            best = v
            if func == "COUNT":
                res = count
            elif count == 0:
                res = None
            elif func == "SUM":
                res = total
            elif func == "AVG":
                res = avg_value(total, count)
            else:
                res = best
            rows[i].cache[key] = res
        return
    for i in range(n):
        s = max(bound(start, i, True), 0)
        e = min(bound(end, i, False), n - 1)
        frame_vals = [v for v in vals[s:e + 1] if v is not None] if s <= e else []
        rows[i].cache[key] = agg_values(func, frame_vals)


def join_rows(jt, left_rows, right_rows, on, left_width, right_width):
    eq = None
    if on is not None and on[0] == "cmp" and on[1] == "=" \
            and on[2][0] == "col" and on[3][0] == "col":
        a, b = on[2][1], on[3][1]
        if a < left_width <= b:
            eq = (a, b - left_width)
        elif b < left_width <= a:
            eq = (b, a - left_width)
    null_left = (None,) * left_width
    null_right = (None,) * right_width
    out = []
    right_matched = [False] * len(right_rows)
    if eq is not None:
        li, ri = eq
        index = {}
        for j, r in enumerate(right_rows):
            if r[ri] is not None:
                index.setdefault(eq_key(r[ri]), []).append(j)
        for l in left_rows:
            hits = [] if l[li] is None else index.get(eq_key(l[li]), [])
            for j in hits:
                out.append(l + right_rows[j])
                right_matched[j] = True
            if not hits and jt in ("LEFT", "FULL"):
                out.append(l + null_right)
    else:
        for l in left_rows:
            hit = False
            for j, r in enumerate(right_rows):
                combined = l + r
                if on is None or truth(evaluate(on, Ctx(combined))) is True:
                    out.append(combined)
                    right_matched[j] = True
                    hit = True
            if not hit and jt in ("LEFT", "FULL"):
                out.append(l + null_right)
    if jt in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + r)
    return out


def parse_sharded(value):
    name, sep, pattern = value.partition("=")
    name, pattern = name.strip(), pattern.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"invalid --sharded value (expected <table>=<glob>): {value!r}")
    return name.lower(), pattern


def resolve_shards(pattern):
    """Return the file list for a shard glob, sorted lexicographically by path."""
    files = []
    for path in sorted(glob.glob(pattern, recursive=True)):
        if not os.path.isfile(path):
            continue
        info = classify_file(os.path.basename(path))
        if info is None:
            raise QueryError(f"unsupported file format for shard: {path}")
        files.append((Path(path), info[1], info[2], True))
    return files


MAX_RECURSION_DEPTH = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class CteDef:
    def __init__(self, spec, env, recursive, outer=()):
        self.name = spec["name"]
        self.key = spec["name"].lower()
        self.cols = spec["cols"]
        self.body = spec["body"]
        self.env = env
        self.recursive = recursive
        self.outer = list(outer)
        self.state = None  # None | "busy" | "working" | "done"
        self.header = None
        self.rows = None


class Env:
    """Tables visible to a statement: data files plus CTEs in scope."""

    def __init__(self, tables, ctes=None, cache=None):
        self.tables = tables
        self.ctes = ctes or {}
        self.cache = cache if cache is not None else {}

    def child(self):
        return Env(self.tables, dict(self.ctes), self.cache)

    def load_file_table(self, key, display):
        if key not in self.tables:
            raise QueryError(f"unknown table: {display}")
        if key not in self.cache:
            header, rows = load_table(self.tables[key])
            if header is None:
                header = []  # sharded glob matched nothing: empty table, no schema
            self.cache[key] = (header, rows)
        return self.cache[key]

    def load(self, ref):
        if ref.get("sub") is not None:
            header, rows = execute_stmt(ref["sub"], self, [])
            bindings = {ref["alias"].lower()} if ref["alias"] else set()
            return bindings, header, rows
        key = ref["name"].lower()
        bindings = {ref["alias"].lower()} if ref["alias"] else {key}
        d = self.ctes.get(key)
        if d is not None:
            res = materialize_cte(d)
            if res is not None:
                return bindings, res[0], res[1]
            if key not in self.tables:
                raise CteError("CYCLIC_REFERENCE",
                               f"cyclic reference to CTE {d.name}"
                               + ("" if d.recursive else " (self or mutual references "
                                  "require WITH RECURSIVE and an anchor member)"))
        header, rows = self.load_file_table(key, ref["name"])
        return bindings, header, rows


def cte_columns(d, header):
    if d.cols is None:
        return list(header)
    if len(d.cols) != len(header):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE {d.name} has {len(d.cols)} column names but its query "
                       f"returns {len(header)} columns")
    return list(d.cols)


def dedupe(rows, seen=None):
    seen = set() if seen is None else seen
    out = []
    for r in rows:
        k = tuple(eq_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def materialize_cte(d):
    """Return (header, rows) of a CTE, or None if it is currently being computed."""
    if d.state in ("done", "working"):
        return d.header, d.rows
    if d.state == "busy":
        return None
    d.state = "busy"
    body = d.body
    arms = body["arms"]
    self_arms = [i for i, a in enumerate(arms) if d.key in a["refs"]]
    if not (d.recursive and self_arms):
        header, rows = execute_stmt(body, d.env, d.outer)
        d.header, d.rows, d.state = cte_columns(d, header), rows, "done"
        return d.header, d.rows
    if body["with"]:
        raise CteError("INVALID_CTE_SYNTAX",
                       f"recursive CTE {d.name} cannot have its own WITH clause")
    anchors = [a for i, a in enumerate(arms) if i not in self_arms]
    recs = [a for i, a in enumerate(arms) if i in self_arms]
    if not anchors or self_arms[0] < len(anchors):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"recursive CTE {d.name} needs a non-recursive anchor member "
                       "before the recursive member")
    distinct = not all(body["all"])
    header, rows = None, []
    for a in anchors:
        h, r = execute_core(a, d.env, d.outer)
        if header is None:
            header = h
        elif len(h) != len(header):
            raise QueryError("UNION members must have the same number of columns")
        rows.extend(r)
    header = cte_columns(d, header)
    seen = set()
    if distinct:
        rows = dedupe(rows, seen)
    result, working, depth = list(rows), rows, 0
    while working:
        if depth >= MAX_RECURSION_DEPTH or len(result) > MAX_RECURSIVE_ROWS:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"recursive CTE {d.name} exceeded the maximum recursion depth "
                           f"of {MAX_RECURSION_DEPTH}")
        depth += 1
        d.state, d.header, d.rows = "working", header, working
        new = []
        for a in recs:
            h, r = execute_core(a, d.env, d.outer)
            if len(h) != len(header):
                raise QueryError("UNION members must have the same number of columns")
            new.extend(r)
        if distinct:
            new = dedupe(new, seen)
        result.extend(new)
        working = new
    d.state, d.header, d.rows = "done", header, result
    return header, result


def apply_order_limit(header, rows, order, limit, offset):
    if order:
        names = [h.lower() for h in header]
        keys = []
        for expr, desc in order:
            if expr[0] == "lit" and isinstance(expr[1], int):
                pos = expr[1] - 1
                if not 0 <= pos < len(header):
                    raise QueryError(f"ORDER BY position {expr[1]} out of range")
            elif expr[0] == "col" and expr[1][-1].lower() in names:
                pos = names.index(expr[1][-1].lower())
            else:
                raise QueryError("ORDER BY on a UNION must use output column names "
                                 "or positions")
            keys.append((pos, desc))
        for pos, desc in reversed(keys):
            rows = sorted(rows, key=lambda r, p=pos: sort_key(r[p]), reverse=desc)
    rows = rows[offset or 0:]
    if limit is not None:
        rows = rows[:limit]
    return rows


def execute_stmt(st, env, outer):
    if st["with"]:
        env = env.child()
        defs = []
        for spec in st["with"]:
            d = CteDef(spec, env, st["recursive"], outer)
            if d.key in {x.key for x in defs}:
                raise CteError("INVALID_CTE_SYNTAX", f"duplicate CTE name {d.name}")
            env.ctes[d.key] = d
            defs.append(d)
        for d in defs:
            materialize_cte(d)
    header, rows = execute_core(st["arms"][0], env, outer)
    for is_all, arm in zip(st["all"], st["arms"][1:]):
        h, r = execute_core(arm, env, outer)
        if len(h) != len(header):
            raise QueryError("UNION members must have the same number of columns")
        rows = rows + r
        if not is_all:
            rows = dedupe(rows)
    if len(st["arms"]) > 1:
        rows = apply_order_limit(header, rows, st["order"], st["limit"], st["offset"])
    return header, rows


def execute(q, data_dir, sharded=()):
    tables = discover_tables(data_dir)
    for name, pattern in sharded:
        tables[name] = resolve_shards(pattern)
    return execute_stmt(q, Env(tables), [])


def execute_core(q, env, outer):
    load = env.load
    schema = Schema(env, outer)
    if q["from"] is None:
        b, header, rows = set(), [], [()]
    else:
        b, header, rows = load(q["from"])
    seen = set(b)
    schema.add_table(b, header)
    width = len(header)
    for jt, ref, on in q["joins"]:
        b2, h2, r2 = load(ref)
        if b2 & seen:
            raise QueryError(f"duplicate table name or alias: {ref['alias'] or ref['name']}")
        seen |= b2
        schema.add_table(b2, h2)
        con = compile_expr(on, schema, False) if on is not None else None
        rows = join_rows(jt, rows, r2, con, width, len(h2))
        width += len(h2)

    if q["where"] is not None:
        w = compile_expr(q["where"], schema, False)
        rows = [r for r in rows if truth(evaluate(w, Ctx(r))) is True]

    items = []  # (output name, compiled expr, raw expr)
    for it in q["select"]:
        e = it["expr"]
        if e[0] == "star":
            qual = e[1].lower() if e[1] else None
            found = False
            for idx, (bind, _c, disp) in enumerate(schema.cols):
                if qual is None or qual in bind:
                    items.append((disp, ("col", idx), ("col", (disp,), disp)))
                    found = True
            if not found and not (qual is None or qual in schema.bindings):
                raise QueryError(f"unknown table in {e[1]}.*")
            continue
        if it["alias"] is not None:
            name = it["alias"]
        elif e[0] == "col":
            name = e[1][-1]
        else:
            name = it["text"]
        items.append((name, compile_expr(e, schema, True, allow_win=True), e))

    group_exprs = [compile_expr(g, schema, False) for g in q["group"]]
    for g in group_exprs:
        if g[0] != "col":
            raise QueryError("GROUP BY supports column references only")
    grouped = bool(group_exprs) or q["having"] is not None \
        or any(contains_agg(raw) for _, _, raw in items)

    alias_map = {}
    for name, ce, _raw in items:
        alias_map.setdefault(name.lower(), ce)

    having = None
    if q["having"] is not None:
        having = compile_expr(q["having"], schema, True, {"fallback": alias_map})
    order = []
    for expr, desc in q["order"]:
        if expr[0] == "lit" and isinstance(expr[1], int):
            pos = expr[1]
            if not 1 <= pos <= len(items):
                raise QueryError(f"ORDER BY position {pos} out of range")
            order.append((("out", pos - 1), desc))
        else:
            order.append((compile_expr(expr, schema, grouped, {"priority": alias_map},
                                       allow_win=True), desc))

    if grouped:
        group_idx = {g[1] for g in group_exprs}

        def check(ce):
            for c in free_columns(ce, []):
                if c[1] not in group_idx:
                    raise QueryError(
                        f"column {schema.cols[c[1]][2]} must appear in GROUP BY "
                        "or be used in an aggregate function")
        for _n, ce, _r in items:
            check(ce)
        if having is not None:
            check(having)
        for ce, _d in order:
            check(ce)

        if group_exprs:
            groups = {}
            for r in rows:
                key = tuple(eq_key(r[g[1]]) for g in group_exprs)
                groups.setdefault(key, []).append(r)
            contexts = [Ctx(g[0], g) for g in groups.values()]
        else:
            contexts = [Ctx(rows[0] if rows else (None,) * width, rows)]
        if having is not None:
            contexts = [c for c in contexts if truth(evaluate(having, c)) is True]
    else:
        contexts = [Ctx(r) for r in rows]

    wins = []
    for _n, ce, _r in items:
        collect_wins(ce, wins)
    for ce, _d in order:
        collect_wins(ce, wins)
    if wins:
        compute_windows(wins, contexts)

    for c in contexts:
        c.out = tuple(evaluate(ce, c) for _n, ce, _r in items)

    if q["distinct"]:
        seen_keys, uniq = set(), []
        for c in contexts:
            key = tuple(eq_key(v) for v in c.out)
            if key not in seen_keys:
                seen_keys.add(key)
                uniq.append(c)
        contexts = uniq

    if order:
        keyed = [(c, [sort_key(evaluate(ce, c)) for ce, _d in order]) for c in contexts]
        for i in range(len(order) - 1, -1, -1):
            keyed.sort(key=lambda x, i=i: x[1][i], reverse=order[i][1])
        contexts = [c for c, _k in keyed]

    contexts = contexts[q["offset"] or 0:]
    if q["limit"] is not None:
        contexts = contexts[: q["limit"]]

    return [n for n, _c, _r in items], [c.out for c in contexts]


# --------------------------------------------------------------------------- output

def to_markdown(header, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\r", " ").replace("\n", " ")
    head = [esc(h) for h in header]
    body = [[esc(format_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in head]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(head)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow([format_value(v, null="") for v in r])


def read_sql_arg(arg):
    if "\n" not in arg and len(arg) < 4096:
        try:
            p = Path(arg)
            if p.is_file():
                return p.read_text(encoding="utf-8-sig")
        except (OSError, ValueError):
            pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", required=True, help="directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        sharded = [parse_sharded(v) for v in args.sharded]
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("empty query")
        header, rows = execute(Parser(sql).parse(), args.data, sharded)
        print(to_markdown(header, rows))
        if args.out:
            write_csv(args.out, header, rows)
    except (QueryError, OSError, UnicodeDecodeError, csv.Error) as e:
        print(f"Error: {e}", file=sys.stderr)
        return getattr(e, "code", 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
