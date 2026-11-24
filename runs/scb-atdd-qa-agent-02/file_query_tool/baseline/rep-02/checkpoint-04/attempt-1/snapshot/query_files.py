#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally .gz/.bz2 compressed)."""

import argparse
import bz2
import datetime
import gzip
import io
import json
import csv
import functools
import glob
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """Errors in the WINDOW_ERROR group (exit code 3)."""
    exit_code = 3

    def __init__(self, kind, message):
        QueryError.__init__(self, message)
        self.kind = kind

    def __str__(self):
        return "WINDOW_ERROR: %s: %s" % (self.kind, self.args[0])


def win_spec_error(msg):
    return WindowError("INVALID_WINDOW_SPEC", msg)


def frame_error(msg):
    return WindowError("FRAME_ERROR", msg)


def nested_window_error(msg):
    return WindowError("NESTED_WINDOW_ERROR", msg)


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "IN", "TRUE", "FALSE", "CROSS",
}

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


_NUM_RE = re.compile(r"\d+(\.\d*)?|\.\d+")
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")


def tokenize(sql):
    tokens = []
    i = 0
    n = len(sql)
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
        if c == "'":
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise QueryError("Unterminated string literal")
                if sql[j] == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(sql[j])
                j += 1
            tokens.append(Token("STRING", "".join(buf), i, j + 1))
            i = j + 1
            continue
        if c in "\"`[":
            close = {"\"": "\"", "`": "`", "[": "]"}[c]
            j = sql.find(close, i + 1)
            if j < 0:
                raise QueryError("Unterminated quoted identifier")
            tokens.append(Token("QIDENT", sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        m = _NUM_RE.match(sql, i)
        if m and (c.isdigit() or c == "."):
            # '.' followed by digits only counts as number if previous token
            # is not an identifier (e.g. t.1 is unlikely anyway)
            if c == "." and tokens and tokens[-1].kind in ("IDENT", "QIDENT"):
                pass
            else:
                tokens.append(Token("NUMBER", m.group(0), i, m.end()))
                i = m.end()
                continue
        m = _IDENT_RE.match(sql, i)
        if m:
            word = m.group(0)
            if word.upper() in KEYWORDS:
                tokens.append(Token("KW", word.upper(), i, m.end()))
            else:
                tokens.append(Token("IDENT", word, i, m.end()))
            i = m.end()
            continue
        for op in ("<=", ">=", "!=", "<>", "==", "=", "<", ">", "(", ")",
                   ",", ".", "*", ";", "-", "+"):
            if sql.startswith(op, i):
                tokens.append(Token("OP", op, i, i + len(op)))
                i += len(op)
                break
        else:
            raise QueryError("Unexpected character %r at position %d" % (c, i))
    tokens.append(Token("EOF", None, n, n))
    return tokens


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Expr:
    text = ""


class Col(Expr):
    def __init__(self, qual, name, text):
        self.qual = qual  # string or None
        self.name = name
        self.text = text


class Lit(Expr):
    def __init__(self, value, text):
        self.value = value
        self.text = text


class Agg(Expr):
    def __init__(self, func, arg, distinct, text):
        self.func = func  # upper-case
        self.arg = arg  # Expr or None for '*'
        self.distinct = distinct
        self.text = text


class WindowFunc(Expr):
    def __init__(self, func, arg, distinct, partition, order, frame, text):
        self.func = func  # upper-case
        self.arg = arg  # Expr or None ('*' or ranking function)
        self.distinct = distinct
        self.partition = partition  # list of Expr
        self.order = order  # list of OrderItem
        self.frame = frame  # Frame or None
        self.text = text


class Frame:
    def __init__(self, mode, start, end):
        self.mode = mode  # ROWS / RANGE
        # bounds are (kind, offset); kind in UNBOUNDED_PRECEDING, PRECEDING,
        # CURRENT, FOLLOWING, UNBOUNDED_FOLLOWING
        self.start = start
        self.end = end


class Cmp(Expr):
    def __init__(self, op, left, right, text):
        self.op = op
        self.left = left
        self.right = right
        self.text = text


class BoolOp(Expr):
    def __init__(self, op, items, text):
        self.op = op  # AND / OR
        self.items = items
        self.text = text


class Not(Expr):
    def __init__(self, item, text):
        self.item = item
        self.text = text


class Like(Expr):
    def __init__(self, item, pattern, negated, text):
        self.item = item
        self.pattern = pattern
        self.negated = negated
        self.text = text


class IsNull(Expr):
    def __init__(self, item, negated, text):
        self.item = item
        self.negated = negated
        self.text = text


class InList(Expr):
    def __init__(self, item, values, negated, text):
        self.item = item
        self.values = values
        self.negated = negated
        self.text = text


class Star:
    def __init__(self, qual):
        self.qual = qual


class SelectItem:
    def __init__(self, expr, alias):
        self.expr = expr
        self.alias = alias


class TableRef:
    def __init__(self, name, alias):
        self.name = name
        self.alias = alias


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
        self.select = []
        self.table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []
        self.limit = None
        self.offset = None


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.i = 0

    # helpers
    @property
    def tok(self):
        return self.tokens[self.i]

    def peek(self, k=1):
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def advance(self):
        t = self.tokens[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        return self.tok.kind == "KW" and self.tok.value in kws

    def at_op(self, *ops):
        return self.tok.kind == "OP" and self.tok.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.advance()
        return None

    def expect_kw(self, kw):
        if not self.at_kw(kw):
            raise QueryError("Expected %s near %s" % (kw, self.describe()))
        return self.advance()

    def accept_op(self, op):
        if self.at_op(op):
            return self.advance()
        return None

    def expect_op(self, op):
        if not self.at_op(op):
            raise QueryError("Expected '%s' near %s" % (op, self.describe()))
        return self.advance()

    def describe(self):
        t = self.tok
        if t.kind == "EOF":
            return "end of query"
        return "'%s' (position %d)" % (self.sql[t.pos:t.end], t.pos)

    def text_from(self, start_tok_index):
        start = self.tokens[start_tok_index].pos
        end = self.tokens[self.i - 1].end
        return self.sql[start:end]

    def ident(self, allow_kw=False):
        t = self.tok
        if t.kind in ("IDENT", "QIDENT"):
            self.advance()
            return t.value
        if allow_kw and t.kind == "KW":
            self.advance()
            return self.sql[t.pos:t.end]
        raise QueryError("Expected identifier near %s" % self.describe())

    # grammar
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.select = self.parse_select_list()
        self.expect_kw("FROM")
        q.table = self.parse_table_ref()
        while True:
            kind = None
            if self.at_kw("JOIN"):
                kind = "INNER"
            elif self.at_kw("INNER"):
                self.advance()
                kind = "INNER"
            elif self.at_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            elif self.at_kw("CROSS"):
                self.advance()
                kind = "CROSS"
            else:
                break
            self.expect_kw("JOIN")
            table = self.parse_table_ref()
            on = None
            if kind != "CROSS":
                self.expect_kw("ON")
                on = self.parse_expr()
            q.joins.append(Join(kind, table, on))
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
        # LIMIT / OFFSET in either order
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.parse_nonneg_int("LIMIT")
                if self.accept_op(","):
                    # LIMIT offset, count
                    q.offset = q.limit
                    q.limit = self.parse_nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.parse_nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.tok.kind != "EOF":
            raise QueryError("Unexpected token near %s" % self.describe())
        return q

    def parse_nonneg_int(self, what):
        t = self.tok
        if t.kind != "NUMBER" or not t.value.isdigit():
            raise QueryError("%s requires a non-negative integer" % what)
        self.advance()
        return int(t.value)

    def parse_select_list(self):
        items = [self.parse_select_item()]
        while self.accept_op(","):
            items.append(self.parse_select_item())
        return items

    def parse_select_item(self):
        if self.at_op("*"):
            self.advance()
            return Star(None)
        # qualified star: a.b.*
        j = self.i
        parts = []
        while self.tokens[j].kind in ("IDENT", "QIDENT") and \
                self.tokens[j + 1].kind == "OP" and self.tokens[j + 1].value == ".":
            parts.append(self.tokens[j].value)
            j += 2
            if self.tokens[j].kind == "OP" and self.tokens[j].value == "*":
                self.i = j + 1
                return Star(".".join(parts))
        expr = self.parse_expr()
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.tok.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return SelectItem(expr, alias)

    def parse_table_ref(self):
        parts = [self.ident(allow_kw=True)]
        while self.accept_op("."):
            parts.append(self.ident(allow_kw=True))
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.tok.kind in ("IDENT", "QIDENT"):
            alias = self.advance().value
        return TableRef(name, alias)

    def parse_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_expr(self):
        return self.parse_or()

    # -- functions and window specifications --------------------------------

    def at_word(self, *words):
        t = self.tok
        return t.kind == "IDENT" and t.value.upper() in words

    def parse_function(self, start):
        t = self.tok
        fname = t.value.upper()
        if fname not in AGGREGATES and fname not in RANKING:
            raise QueryError("Unsupported function: %s" % t.value)
        self.advance()
        self.advance()
        distinct = False
        arg = None
        if fname in RANKING:
            if not self.at_op(")"):
                raise win_spec_error("%s() does not take arguments" % fname)
        else:
            distinct = bool(self.accept_kw("DISTINCT"))
            if self.at_op("*"):
                if fname != "COUNT" or distinct:
                    raise QueryError("Only COUNT(*) may use '*'")
                self.advance()
            else:
                arg = self.parse_expr()
                if contains_window(arg):
                    raise nested_window_error(
                        "Window functions cannot be nested inside %s()" % fname)
        self.expect_op(")")
        if self.at_word("OVER"):
            self.advance()
            partition, order, frame = self.parse_window_spec()
            if distinct:
                raise win_spec_error(
                    "DISTINCT is not supported in window function %s" % fname)
            return WindowFunc(fname, arg, distinct, partition, order, frame,
                              self.text_from(start))
        if fname in RANKING:
            raise win_spec_error("%s() requires an OVER clause" % fname)
        if arg is not None and not isinstance(arg, Col):
            raise QueryError("Aggregate %s requires a column reference" % fname)
        return Agg(fname, arg, distinct, self.text_from(start))

    def parse_window_spec(self):
        if not self.at_op("("):
            raise win_spec_error("Expected '(' after OVER near %s" % self.describe())
        self.advance()
        partition = []
        order = []
        frame = None
        try:
            if self.at_word("PARTITION"):
                self.advance()
                if not self.at_kw("BY"):
                    raise win_spec_error("Expected BY after PARTITION")
                self.advance()
                partition.append(self.parse_expr())
                while self.accept_op(","):
                    partition.append(self.parse_expr())
            if self.at_kw("ORDER"):
                self.advance()
                if not self.at_kw("BY"):
                    raise win_spec_error("Expected BY after ORDER in window")
                self.advance()
                order.append(self.parse_window_order_item())
                while self.accept_op(","):
                    order.append(self.parse_window_order_item())
        except WindowError:
            raise
        except QueryError as e:
            raise win_spec_error("Invalid window specification: %s" % e)
        for e in partition + [o.expr for o in order]:
            if contains_window(e):
                raise nested_window_error(
                    "Window functions cannot be nested in a window specification")
        if self.at_word("ROWS", "RANGE"):
            frame = self.parse_frame(order)
        elif self.at_word("GROUPS"):
            raise frame_error("GROUPS frames are not supported")
        if not self.at_op(")"):
            raise win_spec_error(
                "Invalid window specification near %s" % self.describe())
        self.advance()
        return partition, order, frame

    def parse_window_order_item(self):
        expr = self.parse_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def parse_frame_bound(self):
        if self.at_word("UNBOUNDED"):
            self.advance()
            if self.at_word("PRECEDING"):
                self.advance()
                return ("UNBOUNDED_PRECEDING", None)
            if self.at_word("FOLLOWING"):
                self.advance()
                return ("UNBOUNDED_FOLLOWING", None)
            raise frame_error("Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_word("CURRENT"):
            self.advance()
            if not self.at_word("ROW"):
                raise frame_error("Expected ROW after CURRENT")
            self.advance()
            return ("CURRENT", None)
        t = self.tok
        if t.kind == "OP" and t.value in ("-", "+") and self.peek().kind == "NUMBER":
            raise frame_error("Frame offset must be a non-negative number")
        if t.kind == "NUMBER":
            self.advance()
            n = parse_number(t.value)
            if self.at_word("PRECEDING"):
                self.advance()
                return ("PRECEDING", n)
            if self.at_word("FOLLOWING"):
                self.advance()
                return ("FOLLOWING", n)
            raise frame_error("Expected PRECEDING or FOLLOWING after frame offset")
        raise frame_error("Invalid frame bound near %s" % self.describe())

    def parse_frame(self, order):
        mode = self.advance().value.upper()
        if self.at_word("BETWEEN"):
            self.advance()
            start = self.parse_frame_bound()
            if not self.at_kw("AND"):
                raise frame_error("Expected AND in frame clause near %s"
                                  % self.describe())
            self.advance()
            end = self.parse_frame_bound()
        else:
            start = self.parse_frame_bound()
            end = ("CURRENT", None)
        rank = {"UNBOUNDED_PRECEDING": 0, "PRECEDING": 1, "CURRENT": 2,
                "FOLLOWING": 3, "UNBOUNDED_FOLLOWING": 4}
        if start[0] == "UNBOUNDED_FOLLOWING":
            raise frame_error("Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UNBOUNDED_PRECEDING":
            raise frame_error("Frame end cannot be UNBOUNDED PRECEDING")
        if rank[start[0]] > rank[end[0]]:
            raise frame_error("Frame start cannot be after frame end")
        for kind, off in (start, end):
            if off is None:
                continue
            if mode == "ROWS" and not isinstance(off, int):
                raise frame_error("ROWS frame offset must be an integer")
            if mode == "RANGE" and len(order) != 1:
                raise frame_error(
                    "RANGE with offset requires exactly one ORDER BY column")
        return Frame(mode, start, end)

    def parse_or(self):
        start = self.i
        items = [self.parse_and()]
        while self.accept_kw("OR"):
            items.append(self.parse_and())
        if len(items) == 1:
            return items[0]
        return BoolOp("OR", items, self.text_from(start))

    def parse_and(self):
        start = self.i
        items = [self.parse_not()]
        while self.accept_kw("AND"):
            items.append(self.parse_not())
        if len(items) == 1:
            return items[0]
        return BoolOp("AND", items, self.text_from(start))

    def parse_not(self):
        start = self.i
        if self.accept_kw("NOT"):
            item = self.parse_not()
            return Not(item, self.text_from(start))
        return self.parse_predicate()

    def parse_predicate(self):
        start = self.i
        left = self.parse_operand()
        if self.at_op("=", "==", "!=", "<>", "<", "<=", ">", ">="):
            op = self.advance().value
            if op == "==":
                op = "="
            if op == "<>":
                op = "!="
            right = self.parse_operand()
            return Cmp(op, left, right, self.text_from(start))
        negated = False
        if self.at_kw("NOT") and self.peek().kind == "KW" and \
                self.peek().value in ("LIKE", "IN"):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            pattern = self.parse_operand()
            return Like(left, pattern, negated, self.text_from(start))
        if self.accept_kw("IN"):
            self.expect_op("(")
            values = [self.parse_operand()]
            while self.accept_op(","):
                values.append(self.parse_operand())
            self.expect_op(")")
            return InList(left, values, negated, self.text_from(start))
        if negated:
            raise QueryError("Expected LIKE or IN after NOT")
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg, self.text_from(start))
        return left

    def parse_operand(self):
        start = self.i
        t = self.tok
        if self.accept_op("("):
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "STRING":
            self.advance()
            return Lit(t.value, self.text_from(start))
        if t.kind == "NUMBER" or (t.kind == "OP" and t.value in ("-", "+")
                                  and self.peek().kind == "NUMBER"):
            sign = ""
            if t.kind == "OP":
                sign = "-" if t.value == "-" else ""
                self.advance()
            num = self.advance().value
            return Lit(parse_number(sign + num), self.text_from(start))
        if t.kind == "KW" and t.value == "NULL":
            self.advance()
            return Lit(None, "NULL")
        if t.kind == "KW" and t.value in ("TRUE", "FALSE"):
            self.advance()
            return Lit(1 if t.value == "TRUE" else 0, t.value)
        if t.kind in ("IDENT", "QIDENT"):
            # function call?
            if t.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "(":
                return self.parse_function(start)
            parts = [self.advance().value]
            while self.at_op(".") and self.peek().kind in ("IDENT", "QIDENT", "KW"):
                self.advance()
                nt = self.advance()
                parts.append(nt.value if nt.kind != "KW" else self.sql[nt.pos:nt.end])
            qual = ".".join(parts[:-1]) if len(parts) > 1 else None
            return Col(qual, parts[-1], self.text_from(start))
        raise QueryError("Unexpected token near %s" % self.describe())


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

_NUMERIC_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")


def parse_number(s):
    s = s.strip()
    if "." in s:
        return Decimal(s)
    return int(s)


def is_number(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_number(v):
    """Try converting a value to a number, return None on failure."""
    if is_number(v):
        return v
    if isinstance(v, str) and _NUMERIC_RE.match(v.strip()):
        try:
            return parse_number(v)
        except (InvalidOperation, ValueError):
            return None
    return None


def compare_values(a, b):
    """Return -1/0/1, or None if either is NULL."""
    if a is None or b is None:
        return None
    if is_number(a) and is_number(b):
        return (a > b) - (a < b)
    if is_number(a) or is_number(b):
        na, nb = to_number(a), to_number(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
        a, b = format_value(a), format_value(b)
    return (a > b) - (a < b)


def sort_compare(a, b, nulls_last=False):
    """Total ordering for sorting: NULLs first (or last), numbers before
    strings."""
    if a is None and b is None:
        return 0
    if a is None:
        return 1 if nulls_last else -1
    if b is None:
        return -1 if nulls_last else 1
    na, nb = is_number(a), is_number(b)
    if na and nb:
        return (a > b) - (a < b)
    if na != nb:
        return -1 if na else 1
    return (a > b) - (a < b)


def normalize_decimal(v):
    """Strip trailing fractional zeros from a computed Decimal."""
    if isinstance(v, Decimal) and v.is_finite():
        if v == v.to_integral_value():
            return v.quantize(Decimal(1))
        return v.normalize()
    return v


def format_value(v):
    if v is None:
        return "NULL"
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

_FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")
_COMPRESSIONS = (".gz", ".bz2")


def split_data_filename(f):
    """Return (stem, fmt, compression) or None if not a supported data file."""
    low = f.lower()
    comp = None
    for c in _COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[:-len(c)]
            f = f[:-len(c)]
            break
    for fmt in _FORMATS:
        if low.endswith(fmt):
            stem = f[:-len(fmt)]
            if not stem:
                return None
            return stem, fmt, comp
    return None


def discover_tables(data_dir):
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        parts = [] if rel == "." else rel.split(os.sep)
        for f in sorted(files):
            info = split_data_filename(f)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join([p.replace(".", "_") for p in parts] +
                            [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, f), fmt, comp))
    return tables


def _read_bytes(path, comp):
    if comp == ".gz":
        with gzip.open(path, "rb") as fh:
            return fh.read()
    if comp == ".bz2":
        with bz2.open(path, "rb") as fh:
            return fh.read()
    with open(path, "rb") as fh:
        return fh.read()


def _decode_text(data):
    text = data.decode("utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _native_to_raw(v):
    """Convert a natively typed value (JSON/Parquet) to the raw string form
    used for type inference, or None for NULL."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None if v != v else str(v)
        d = Decimal(repr(v))
        if d == d.to_integral_value() and abs(v) < 1e16:
            return str(int(d)) + ".0"
        return format(d, "f")
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def _read_delimited(text, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = next(reader, None)
    if header is None or not any(h.strip() for h in header):
        return None, []
    header = [h.strip() for h in header]
    width = len(header)
    rows = []
    for r in reader:
        if not r:
            continue
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        rows.append([None if v.strip() == "" else v for v in r])
    return header, rows


def _records_to_table(records):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError("JSON records must be objects")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    rows = [[_native_to_raw(rec.get(k)) for k in header] for rec in records]
    return header, rows


def _json_to_table(obj):
    if isinstance(obj, list):
        if obj and all(isinstance(r, list) for r in obj):
            raise ValueError("unsupported JSON layout")
        return _records_to_table(obj)
    if isinstance(obj, dict):
        # pandas "split" orient
        if "columns" in obj and "data" in obj and isinstance(obj["data"], list):
            cols = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                r = list(r) + [None] * (len(cols) - len(r))
                rows.append([_native_to_raw(v) for v in r[:len(cols)]])
            return cols, rows
        if not obj:
            return [], []
        vals = list(obj.values())
        if all(isinstance(v, list) for v in vals):
            header = list(obj.keys())
            n = max(len(v) for v in vals)
            rows = []
            for i in range(n):
                rows.append([_native_to_raw(obj[k][i]) if i < len(obj[k]) else None
                             for k in header])
            return header, rows
        if all(isinstance(v, dict) for v in vals):
            # pandas "columns" orient: {col: {index: value}}
            header = list(obj.keys())
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            rows = [[_native_to_raw(obj[c].get(i)) for c in header] for i in index]
            return header, rows
        # single record
        return _records_to_table([obj])
    raise ValueError("unsupported JSON layout")


def _read_jsonl(text):
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        records.append(json.loads(line))
    if records and all(isinstance(r, dict) for r in records):
        return _records_to_table(records)
    if len(records) == 1:
        return _json_to_table(records[0])
    raise ValueError("unsupported JSON lines layout")


def _read_parquet(data):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    table = pq.read_table(io.BytesIO(data), use_threads=False)
    header = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    rows = [[_native_to_raw(c[i]) for c in cols] for i in range(table.num_rows)]
    return header, rows


def read_raw_file(path, fmt, comp, name):
    """Return (header, rows) where values are strings or None."""
    try:
        data = _read_bytes(path, comp)
        if fmt == ".parquet":
            return _read_parquet(data)
        text = _decode_text(data)
        if fmt == ".csv":
            return _read_delimited(text, ",")
        if fmt == ".tsv":
            return _read_delimited(text, "\t")
        if fmt == ".jsonl":
            return _read_jsonl(text)
        if fmt == ".json":
            if not text.strip():
                return None, []
            try:
                obj = json.loads(text)
            except ValueError:
                return _read_jsonl(text)
            return _json_to_table(obj)
    except QueryError:
        raise
    except (OSError, EOFError) as e:
        raise QueryError("Cannot read table %s: %s" % (name, e))
    except Exception as e:  # malformed file contents
        raise QueryError("Table %s is invalid: %s" % (name, e))
    raise QueryError("Unsupported file format for table %s" % name)


def discover_shards(pattern):
    """Return the sorted list of (path, fmt, comp) data files matching a glob."""
    out = []
    for path in sorted(glob.glob(pattern, recursive=True)):
        if not os.path.isfile(path):
            continue
        info = split_data_filename(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        out.append((path, fmt, comp))
    return out


def load_table(files, name, sharded=False):
    header = None
    cleaned = []
    if sharded and not files:
        return [], []
    for path, fmt, comp in files:
        h, rows = read_raw_file(path, fmt, comp, name)
        if h is None or not h or not any(str(x).strip() for x in h):
            if sharded and not rows:
                continue  # empty shard
            raise QueryError("Table %s is invalid: missing header" % name)
        h = [str(x).strip() for x in h]
        if header is None:
            header = h
            cleaned.extend(rows)
            continue
        if sharded and h != header and sorted(h) == sorted(header) \
                and len(set(h)) == len(h):
            idx = [h.index(c) for c in header]
            cleaned.extend([[r[i] for i in idx] for r in rows])
            continue
        if h != header:
            raise QueryError(
                "Table %s is invalid: files have different columns (%s vs %s)"
                % (name, ", ".join(header), ", ".join(h)))
        cleaned.extend(rows)
    if header is None:
        return [], []
    width = len(header)
    # infer column types
    numeric = []
    for ci in range(width):
        is_num = True
        seen = False
        for r in cleaned:
            v = r[ci]
            if v is None:
                continue
            v = v.strip()
            if v == "":
                continue
            seen = True
            if not _NUMERIC_RE.match(v):
                is_num = False
                break
            digits = v.lstrip("+-")
            if len(digits) > 1 and digits[0] == "0" and digits[1] != ".":
                is_num = False  # leading zeros: keep as text
                break
        numeric.append(is_num and seen)
    data = []
    for r in cleaned:
        row = []
        for ci in range(width):
            v = r[ci]
            if v is None or v.strip() == "":
                row.append(None)
            elif numeric[ci]:
                row.append(parse_number(v))
            else:
                row.append(v)
        data.append(tuple(row))
    return header, data


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

class Schema:
    def __init__(self):
        self.cols = []  # list of (alias_lower, tablename_lower, colname)
        self.tables = []  # list of (alias_lower, tablename_lower)

    def add_table(self, alias, tname, header):
        self.tables.append(((alias or tname).lower(), tname.lower()))
        for h in header:
            self.cols.append(((alias or tname).lower(), tname.lower(), h))

    def resolve(self, col):
        """Return the index of a column or raise QueryError."""
        idx = self.try_resolve(col)
        if idx is None:
            raise QueryError("Unknown column: %s" % col.text)
        return idx

    def try_resolve(self, col):
        qual = col.qual.lower() if col.qual else None

        def matches(exact):
            res = []
            for i, (alias, tname, cname) in enumerate(self.cols):
                if exact:
                    if cname != col.name:
                        continue
                elif cname.lower() != col.name.lower():
                    continue
                if qual is not None and qual != alias and qual != tname:
                    continue
                res.append(i)
            return res

        res = matches(True)
        if not res:
            res = matches(False)
        if len(res) > 1:
            if qual is None:
                raise QueryError("Ambiguous column reference: %s" % col.text)
            # same alias and table name used twice: prefer alias match
            res2 = [i for i in res if self.cols[i][0] == qual]
            if len(res2) == 1:
                return res2[0]
            raise QueryError("Ambiguous column reference: %s" % col.text)
        if not res:
            if qual is not None and not any(
                    qual in (a, t) for a, t in self.tables):
                raise QueryError("Unknown table or alias: %s" % col.qual)
            return None
        return res[0]


def walk(expr):
    yield expr
    if isinstance(expr, Cmp):
        yield from walk(expr.left)
        yield from walk(expr.right)
    elif isinstance(expr, BoolOp):
        for it in expr.items:
            yield from walk(it)
    elif isinstance(expr, Not):
        yield from walk(expr.item)
    elif isinstance(expr, Like):
        yield from walk(expr.item)
        yield from walk(expr.pattern)
    elif isinstance(expr, IsNull):
        yield from walk(expr.item)
    elif isinstance(expr, InList):
        yield from walk(expr.item)
        for v in expr.values:
            yield from walk(v)
    elif isinstance(expr, Agg):
        if expr.arg is not None:
            yield from walk(expr.arg)
    elif isinstance(expr, WindowFunc):
        for c in window_children(expr):
            yield from walk(c)


def window_children(w):
    out = []
    if w.arg is not None:
        out.append(w.arg)
    out.extend(w.partition)
    out.extend(o.expr for o in w.order)
    return out


def contains_window(expr):
    return any(isinstance(e, WindowFunc) for e in walk(expr))


def has_agg(expr):
    return any(isinstance(e, Agg) for e in walk(expr))


def substitute_aliases(expr, aliases, schema, prefer_alias):
    """Replace unqualified column refs matching a SELECT alias."""
    def sub(e):
        if isinstance(e, Col):
            if e.qual is None and e.name.lower() in aliases:
                if prefer_alias or schema.try_resolve(e) is None:
                    return aliases[e.name.lower()]
            return e
        if isinstance(e, Cmp):
            return Cmp(e.op, sub(e.left), sub(e.right), e.text)
        if isinstance(e, BoolOp):
            return BoolOp(e.op, [sub(i) for i in e.items], e.text)
        if isinstance(e, Not):
            return Not(sub(e.item), e.text)
        if isinstance(e, Like):
            return Like(sub(e.item), sub(e.pattern), e.negated, e.text)
        if isinstance(e, IsNull):
            return IsNull(sub(e.item), e.negated, e.text)
        if isinstance(e, InList):
            return InList(sub(e.item), [sub(v) for v in e.values], e.negated, e.text)
        return e
    return sub(expr)


class Evaluator:
    def __init__(self, schema):
        self.schema = schema
        self.col_cache = {}
        self.like_cache = {}
        self.cur_win = None

    def col_index(self, col):
        key = id(col)
        if key not in self.col_cache:
            self.col_cache[key] = self.schema.resolve(col)
        return self.col_cache[key]

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            if row is None:
                return None
            return row[self.col_index(e)]
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Agg):
            if group is None:
                raise QueryError("Aggregate not allowed here: %s" % e.text)
            return self.eval_agg(e, group)
        if isinstance(e, WindowFunc):
            if self.cur_win is None or id(e) not in self.cur_win:
                raise win_spec_error(
                    "Window function not allowed here: %s" % e.text)
            return self.cur_win[id(e)]
        if isinstance(e, Cmp):
            c = compare_values(self.eval(e.left, row, group),
                               self.eval(e.right, row, group))
            if c is None:
                return None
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
        if isinstance(e, BoolOp):
            if e.op == "AND":
                result = True
                for it in e.items:
                    v = truth(self.eval(it, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for it in e.items:
                v = truth(self.eval(it, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.item, row, group))
            return None if v is None else (not v)
        if isinstance(e, Like):
            v = self.eval(e.item, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = format_value(p)
            rx = self.like_cache.get(p)
            if rx is None:
                rx = like_to_regex(p)
                self.like_cache[p] = rx
            r = rx.match(format_value(v)) is not None
            return (not r) if e.negated else r
        if isinstance(e, IsNull):
            v = self.eval(e.item, row, group)
            r = v is None
            return (not r) if e.negated else r
        if isinstance(e, InList):
            v = self.eval(e.item, row, group)
            if v is None:
                return None
            found = False
            saw_null = False
            for x in e.values:
                c = compare_values(v, self.eval(x, row, group))
                if c is None:
                    saw_null = True
                elif c == 0:
                    found = True
                    break
            if found:
                return not e.negated
            if saw_null:
                return None
            return e.negated
        raise QueryError("Unsupported expression")

    def eval_agg(self, e, group):
        cache = group.agg_cache
        key = id(e)
        if key in cache:
            return cache[key]
        rows = group.rows
        if e.arg is None:
            result = len(rows)
        else:
            vals = [self.eval(e.arg, r) for r in rows]
            vals = [v for v in vals if v is not None]
            if e.distinct:
                seen = []
                uniq = []
                for v in vals:
                    k = hash_key(v)
                    if k not in seen:
                        seen.append(k)
                        uniq.append(v)
                vals = uniq
            if e.func == "COUNT":
                result = len(vals)
            elif e.func == "SUM":
                if not vals:
                    result = None
                else:
                    total = 0
                    for v in vals:
                        n = to_number(v)
                        if n is None:
                            raise QueryError(
                                "SUM requires numeric values: %s" % e.text)
                        total = total + n
                    result = normalize_decimal(total)
            elif e.func == "AVG":
                acc = Accumulator("AVG", e.text)
                for v in vals:
                    acc.add(v)
                result = acc.result()
            else:
                if not vals:
                    result = None
                else:
                    keyf = functools.cmp_to_key(sort_compare)
                    result = (min if e.func == "MIN" else max)(vals, key=keyf)
        cache[key] = result
        return result


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_number(v):
        return v != 0
    n = to_number(v)
    return bool(n) if n is not None else False


def hash_key(v):
    if isinstance(v, Decimal):
        v = v.normalize()
        if v == v.to_integral_value():
            return int(v)
    return v


class Accumulator:
    """Incremental aggregate state for COUNT/SUM/AVG/MIN/MAX."""

    def __init__(self, func, text, star=False):
        self.func = func
        self.text = text
        self.star = star
        self.count = 0
        self.total = 0
        self.best = None
        self.keyf = functools.cmp_to_key(sort_compare)

    def add(self, v):
        if self.star:
            self.count += 1
            return
        if v is None:
            return
        self.count += 1
        f = self.func
        if f in ("SUM", "AVG"):
            n = to_number(v)
            if n is None:
                raise QueryError("%s requires numeric values: %s" % (f, self.text))
            self.total = self.total + n
        elif f in ("MIN", "MAX"):
            if self.best is None:
                self.best = v
            else:
                c = sort_compare(v, self.best)
                if (f == "MIN" and c < 0) or (f == "MAX" and c > 0):
                    self.best = v

    def result(self):
        f = self.func
        if f == "COUNT":
            return self.count
        if self.count == 0:
            return None
        if f == "SUM":
            return normalize_decimal(self.total)
        if f == "AVG":
            import decimal
            with decimal.localcontext() as ctx:
                ctx.prec = 15
                avg = Decimal(self.total) / Decimal(self.count)
                avg = +avg
            return normalize_decimal(avg)
        return self.best


def _window_key_cmp(a, b, descs):
    for i, d in enumerate(descs):
        x, y = a[i], b[i]
        # NULLs always sort after non-NULL values, regardless of direction
        if x is None or y is None:
            if x is None and y is None:
                continue
            return 1 if x is None else -1
        c = sort_compare(x, y)
        if c:
            return -c if d else c
    return 0


def compute_windows(wfuncs, contexts, ev):
    """Compute window function values. contexts is a list of (row, group).
    Returns a list (per context) of dicts {id(window): value}."""
    n = len(contexts)
    results = [dict() for _ in range(n)]
    order = list(range(n))  # working order, carried across windows
    for w in wfuncs:
        pvals = [tuple(ev.eval(p, r, g) for p in w.partition) for r, g in contexts]
        ovals = [tuple(ev.eval(o.expr, r, g) for o in w.order) for r, g in contexts]
        pdescs = [False] * len(w.partition)
        odescs = [o.desc for o in w.order]

        def cmp(i, j):
            c = _window_key_cmp(pvals[i], pvals[j], pdescs)
            if c:
                return c
            return _window_key_cmp(ovals[i], ovals[j], odescs)
        order.sort(key=functools.cmp_to_key(cmp))
        # split into partitions
        parts = []
        cur = []
        cur_key = None
        for i in order:
            k = tuple(hash_key(v) for v in pvals[i])
            if cur and k != cur_key:
                parts.append(cur)
                cur = []
            cur_key = k
            cur.append(i)
        if cur:
            parts.append(cur)
        for part in parts:
            vals = compute_partition(w, part, ovals, contexts, ev)
            for i, v in zip(part, vals):
                results[i][id(w)] = v
    return results


def compute_partition(w, part, ovals, contexts, ev):
    m = len(part)
    # peer groups
    okeys = [tuple(hash_key(v) for v in ovals[i]) for i in part]
    peer_start = [0] * m
    peer_end = [m] * m
    group_no = [0] * m
    if w.order:
        s = 0
        g = 0
        for j in range(1, m + 1):
            if j == m or okeys[j] != okeys[s]:
                for k in range(s, j):
                    peer_start[k] = s
                    peer_end[k] = j
                    group_no[k] = g
                g += 1
                s = j
    f = w.func
    if f == "ROW_NUMBER":
        return [j + 1 for j in range(m)]
    if f == "RANK":
        return [peer_start[j] + 1 for j in range(m)]
    if f == "DENSE_RANK":
        return [group_no[j] + 1 for j in range(m)]

    if w.arg is None:
        args = [None] * m
    else:
        args = [ev.eval(w.arg, *contexts[i]) for i in part]

    frame = w.frame
    if frame is None:
        frame = Frame("RANGE", ("UNBOUNDED_PRECEDING", None), ("CURRENT", None))

    range_vals = None
    if frame.mode == "RANGE" and (frame.start[1] is not None or
                                  frame.end[1] is not None):
        range_vals = []
        for i in part:
            v = ovals[i][0]
            if v is not None:
                nv = to_number(v)
                if nv is None:
                    raise frame_error(
                        "RANGE with offset requires a numeric ORDER BY column")
                v = nv
            range_vals.append(v)
    desc = bool(w.order) and w.order[0].desc

    def bound(j, b, is_start):
        kind, off = b
        if kind == "UNBOUNDED_PRECEDING":
            return 0
        if kind == "UNBOUNDED_FOLLOWING":
            return m
        if frame.mode == "ROWS":
            if kind == "CURRENT":
                pos = j
            elif kind == "PRECEDING":
                pos = j - off
            else:
                pos = j + off
            return pos if is_start else pos + 1
        # RANGE
        if kind == "CURRENT":
            return peer_start[j] if is_start else peer_end[j]
        v = range_vals[j]
        if v is None:
            # NULL rows: frame is the NULL peer group
            return peer_start[j] if is_start else peer_end[j]
        delta = off if kind == "FOLLOWING" else -off
        target = v - delta if desc else v + delta
        # rows are sorted ascending (or descending) with NULLs last
        if is_start:
            for k in range(m):
                x = range_vals[k]
                if x is None:
                    return k
                if (x <= target) if desc else (x >= target):
                    return k
            return m
        for k in range(m - 1, -1, -1):
            x = range_vals[k]
            if x is None:
                continue
            if (x >= target) if desc else (x <= target):
                return k + 1
        return 0

    star = w.arg is None
    out = []
    if frame.start[0] == "UNBOUNDED_PRECEDING":
        acc = Accumulator(f, w.text, star)
        pos = 0
        for j in range(m):
            e = max(0, min(m, bound(j, frame.end, False)))
            while pos < e:
                acc.add(args[pos])
                pos += 1
            if pos > e:  # non-monotonic end (shouldn't happen); recompute
                acc = Accumulator(f, w.text, star)
                for k in range(e):
                    acc.add(args[k])
                pos = e
            out.append(acc.result())
        return out
    for j in range(m):
        s = max(0, min(m, bound(j, frame.start, True)))
        e = max(0, min(m, bound(j, frame.end, False)))
        acc = Accumulator(f, w.text, star)
        for k in range(s, e):
            acc.add(args[k])
        out.append(acc.result())
    return out


class Group:
    __slots__ = ("rows", "agg_cache")

    def __init__(self, rows):
        self.rows = rows
        self.agg_cache = {}


def split_equi(on_expr):
    if isinstance(on_expr, Cmp) and on_expr.op == "=":
        return [on_expr]
    if isinstance(on_expr, BoolOp) and on_expr.op == "AND":
        res = []
        for it in on_expr.items:
            sub = split_equi(it)
            if sub is None:
                return None
            res.extend(sub)
        return res
    return None


def do_join(kind, left_rows, left_width, right_rows, right_width, schema, on):
    ev = Evaluator(schema)
    if on is not None and contains_window(on):
        raise win_spec_error("Window functions are not allowed in JOIN conditions")
    if on is not None and has_agg(on):
        raise QueryError("Aggregates are not allowed in JOIN conditions")
    # validate column refs
    if on is not None:
        for e in walk(on):
            if isinstance(e, Col):
                ev.col_index(e)

    # try hash join
    pairs = None
    eqs = split_equi(on) if on is not None else None
    if eqs:
        pairs = []
        for c in eqs:
            if not (isinstance(c.left, Col) and isinstance(c.right, Col)):
                pairs = None
                break
            li, ri = ev.col_index(c.left), ev.col_index(c.right)
            if li < left_width <= ri:
                pairs.append((li, ri - left_width))
            elif ri < left_width <= li:
                pairs.append((ri, li - left_width))
            else:
                pairs = None
                break

    null_left = (None,) * left_width
    null_right = (None,) * right_width
    out = []
    right_matched = [False] * len(right_rows)

    if pairs:
        index = {}
        for j, r in enumerate(right_rows):
            k = tuple(hash_key(r[ri]) for _, ri in pairs)
            if any(x is None for x in k):
                continue
            index.setdefault(k, []).append(j)
        for l in left_rows:
            k = tuple(hash_key(l[li]) for li, _ in pairs)
            matches = [] if any(x is None for x in k) else index.get(k, [])
            # verify with full comparison semantics (handles str/num mixes)
            if matches:
                for j in matches:
                    right_matched[j] = True
                    out.append(l + right_rows[j])
            elif kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    else:
        for l in left_rows:
            matched = False
            for j, r in enumerate(right_rows):
                combined = l + r
                if on is None or truth(ev.eval(on, combined)) is True:
                    matched = True
                    right_matched[j] = True
                    out.append(combined)
            if not matched and kind in ("LEFT", "FULL"):
                out.append(l + null_right)
    if kind in ("RIGHT", "FULL"):
        for j, r in enumerate(right_rows):
            if not right_matched[j]:
                out.append(null_left + r)
    return out


def execute(query, data_dir, sharded=None):
    tables = discover_tables(data_dir) if data_dir is not None else {}
    shard_names = set()
    for sname, pattern in (sharded or []):
        # Sharded definitions take precedence over discovered tables.
        for k in [k for k in tables if k.lower() == sname.lower()]:
            del tables[k]
        tables[sname] = discover_shards(pattern)
        shard_names.add(sname)
    lower_map = {}
    for k in sorted(tables, key=lambda k: k not in shard_names):
        lower_map.setdefault(k.lower(), k)

    def get_table(ref):
        name = ref.name
        if name not in tables:
            alt = lower_map.get(name.lower())
            if alt is None:
                alt = lower_map.get(name.replace(" ", "").lower())
            if alt is None:
                raise QueryError("Unknown table: %s" % name)
            name = alt
        return name, load_table(tables[name], name, name in shard_names)

    schema = Schema()
    tname, (header, rows) = get_table(query.table)
    schema.add_table(query.table.alias, query.table.name, header)
    seen_aliases = {(query.table.alias or query.table.name).lower()}
    for j in query.joins:
        jname, (jheader, jrows) = get_table(j.table)
        a = (j.table.alias or j.table.name).lower()
        if a in seen_aliases:
            raise QueryError("Duplicate table alias: %s" % (j.table.alias or j.table.name))
        seen_aliases.add(a)
        left_width = len(schema.cols)
        schema.add_table(j.table.alias, j.table.name, jheader)
        rows = do_join(j.kind, rows, left_width, jrows, len(jheader), schema, j.on)

    ev = Evaluator(schema)

    # WHERE
    if query.where is not None:
        if contains_window(query.where):
            raise win_spec_error("Window functions are not allowed in WHERE")
        if has_agg(query.where):
            raise QueryError("Aggregates are not allowed in WHERE")
        for e in walk(query.where):
            if isinstance(e, Col):
                ev.col_index(e)
        rows = [r for r in rows if truth(ev.eval(query.where, r)) is True]

    # Expand SELECT list
    items = []  # (expr, name)
    for it in query.select:
        if isinstance(it, Star):
            found = False
            q = it.qual.lower() if it.qual else None
            for i, (alias, tn, cname) in enumerate(schema.cols):
                if q is None or q in (alias, tn):
                    found = True
                    c = Col(None, cname, cname)
                    ev.col_cache[id(c)] = i
                    items.append((c, cname))
            if not found and (q is None or any(
                    q in (a, t) for a, t in schema.tables)):
                found = True  # table(s) with no columns (e.g. empty shard set)
            if not found:
                raise QueryError("Unknown table or alias: %s" % it.qual)
        else:
            e = it.expr
            if it.alias is not None:
                name = it.alias
            elif isinstance(e, Col):
                name = e.name
            else:
                name = e.text
            items.append((e, name))

    for e, _ in items:
        for sub in walk(e):
            if isinstance(sub, Agg):
                for s2 in walk(sub.arg) if sub.arg is not None else []:
                    if isinstance(s2, Agg):
                        raise QueryError("Nested aggregates are not allowed")
            if isinstance(sub, Col):
                ev.col_index(sub)

    aliases = {}
    for it in query.select:
        if isinstance(it, SelectItem) and it.alias is not None:
            aliases.setdefault(it.alias.lower(), it.expr)

    having = None
    if query.having is not None:
        having = substitute_aliases(query.having, aliases, schema, False)
        if contains_window(having):
            raise win_spec_error("Window functions are not allowed in HAVING")

    # ORDER BY expressions
    order_exprs = []
    for oi in query.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            pos = e.value
            if pos < 1 or pos > len(items):
                raise QueryError("ORDER BY position %d is out of range" % pos)
            order_exprs.append((items[pos - 1][0], oi.desc))
            continue
        e = substitute_aliases(e, aliases, schema, True)
        order_exprs.append((e, oi.desc))

    group_exprs = [substitute_aliases(g, aliases, schema, False)
                   for g in query.group_by]
    for g in group_exprs:
        if contains_window(g):
            raise win_spec_error("Window functions are not allowed in GROUP BY")
        if has_agg(g):
            raise QueryError("Aggregates are not allowed in GROUP BY")
        for sub in walk(g):
            if isinstance(sub, Col):
                ev.col_index(sub)

    is_agg = bool(group_exprs) or having is not None or \
        any(has_agg(e) for e, _ in items) or \
        any(has_agg(e) for e, _ in order_exprs)

    wfuncs = []
    for e in [e for e, _ in items] + [e for e, _ in order_exprs]:
        for sub in walk(e):
            if isinstance(sub, WindowFunc) and \
                    all(sub is not w for w in wfuncs):
                if not is_agg and any(isinstance(x, Agg) for x in walk(sub)):
                    raise win_spec_error(
                        "Aggregate inside window function requires grouping")
                wfuncs.append(sub)

    contexts = []  # list of (row, group)
    results = []  # list of (values tuple, sort keys)
    if is_agg:
        group_cols = set()
        group_texts = set()
        for g in group_exprs:
            if isinstance(g, Col):
                group_cols.add(ev.col_index(g))
            group_texts.add(g.text.lower())

        def check_grouped(expr, where):
            def visit(e):
                if isinstance(e, Agg):
                    return
                if e.text.lower() in group_texts and not isinstance(e, Lit):
                    return
                if isinstance(e, Col):
                    if ev.col_index(e) not in group_cols:
                        raise QueryError(
                            "Column %s must appear in the GROUP BY clause or be "
                            "used in an aggregate function (%s)" % (e.text, where))
                    return
                for child in direct_children(e):
                    visit(child)
            visit(expr)

        for e, _ in items:
            check_grouped(e, "SELECT")
        if having is not None:
            for sub in walk(having):
                if isinstance(sub, Col):
                    ev.col_index(sub)
            check_grouped(having, "HAVING")
        for e, _ in order_exprs:
            for sub in walk(e):
                if isinstance(sub, Col):
                    ev.col_index(sub)
            check_grouped(e, "ORDER BY")

        groups = {}
        order = []
        if group_exprs:
            for r in rows:
                k = tuple(hash_key(ev.eval(g, r)) for g in group_exprs)
                if k not in groups:
                    groups[k] = []
                    order.append(k)
                groups[k].append(r)
            keyf = functools.cmp_to_key(
                lambda a, b: tuple_compare(a, b))
            order.sort(key=keyf)
            group_list = [groups[k] for k in order]
        else:
            group_list = [rows]

        for grows in group_list:
            g = Group(grows)
            rep = grows[0] if grows else None
            if having is not None:
                if truth(ev.eval(having, rep, g)) is not True:
                    continue
            contexts.append((rep, g))
    else:
        for e, _ in order_exprs:
            for sub in walk(e):
                if isinstance(sub, Col):
                    ev.col_index(sub)
        contexts = [(r, None) for r in rows]

    win_vals = compute_windows(wfuncs, contexts, ev) if wfuncs else None
    for ci, (r, g) in enumerate(contexts):
        if win_vals is not None:
            ev.cur_win = win_vals[ci]
        vals = tuple(ev.eval(e, r, g) for e, _ in items)
        keys = tuple(ev.eval(e, r, g) for e, _ in order_exprs)
        results.append((vals, keys))
    ev.cur_win = None

    if query.distinct:
        seen = set()
        uniq = []
        for vals, keys in results:
            k = tuple(hash_key(v) for v in vals)
            if k in seen:
                continue
            seen.add(k)
            uniq.append((vals, keys))
        results = uniq

    if order_exprs:
        descs = [d for _, d in order_exprs]

        def cmp(a, b):
            for i, d in enumerate(descs):
                c = sort_compare(a[1][i], b[1][i], nulls_last=True)
                if c:
                    return -c if d else c
            return 0
        results.sort(key=functools.cmp_to_key(cmp))

    out_rows = [vals for vals, _ in results]
    if query.offset:
        out_rows = out_rows[query.offset:]
    if query.limit is not None:
        out_rows = out_rows[:query.limit]
    return [name for _, name in items], out_rows


def tuple_compare(a, b):
    for x, y in zip(a, b):
        c = sort_compare(x, y)
        if c:
            return c
    return 0


def direct_children(e):
    if isinstance(e, Cmp):
        return [e.left, e.right]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, Not):
        return [e.item]
    if isinstance(e, Like):
        return [e.item, e.pattern]
    if isinstance(e, IsNull):
        return [e.item]
    if isinstance(e, InList):
        return [e.item] + list(e.values)
    if isinstance(e, WindowFunc):
        return window_children(e)
    return []


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(columns, rows):
    def cell(s):
        return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")

    str_rows = [[cell(format_value(v)) for v in r] for r in rows]
    heads = [cell(c) for c in columns]
    widths = [len(h) for h in heads]
    for r in str_rows:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    widths = [max(w, 1) for w in widths]
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(heads)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in str_rows:
        lines.append("| " + " | ".join(v.ljust(widths[i]) for i, v in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, columns, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(columns)
        for r in rows:
            w.writerow(["" if v is None else format_value(v) for v in r])


def read_sql(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8-sig") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over data files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    metavar="TABLE=GLOB",
                    help="Merge files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")

    try:
        sharded = []
        for spec in args.sharded:
            tname, sep, pattern = spec.partition("=")
            tname = tname.strip()
            if not sep or not tname or not pattern:
                raise QueryError("Invalid --sharded value (expected TABLE=GLOB): %s"
                                 % spec)
            sharded.append((tname, pattern))
        if args.data is not None and not os.path.isdir(args.data):
            raise QueryError("Data directory not found: %s" % args.data)
        sql = read_sql(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        columns, rows = execute(query, args.data, sharded)
        if args.out:
            write_csv(args.out, columns, rows)
        if columns:
            sys.stdout.write(to_markdown(columns, rows) + "\n")
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return e.exit_code
    except OSError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    return 0


if __name__ == "__main__":
    _rc = main()
    sys.stdout.flush()
    sys.stderr.flush()
    if "pyarrow" in sys.modules:
        # Avoid occasional hangs in pyarrow's thread-pool teardown at exit.
        os._exit(_rc)
    sys.exit(_rc)
