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
        if two in ("!=", "<>", "<=", ">=", "=="):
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


class Lit(Node):
    def __init__(self, value):
        self.value = value


class Col(Node):
    def __init__(self, parts):
        self.parts = parts  # list of identifier strings
        self.ti = None  # resolved table index
        self.name = None  # resolved column name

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
    def __init__(self, func, arg, distinct=False):
        self.func = func  # COUNT SUM MIN MAX AVG
        self.arg = arg  # None for COUNT(*)
        self.distinct = distinct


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
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Not(Node):
    def __init__(self, expr):
        self.expr = expr


class Like(Node):
    def __init__(self, expr, pattern, negate):
        self.expr = expr
        self.pattern = pattern
        self.negate = negate


class IsNull(Node):
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class Neg(Node):
    def __init__(self, expr):
        self.expr = expr


class TableRef:
    def __init__(self, name, alias):
        self.name = name
        self.alias = alias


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


AGG_FUNCS = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.pos = 0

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
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items.append(self.select_item())
        while self.accept_op(","):
            q.items.append(self.select_item())
        self.expect_kw("FROM")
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
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        for _ in range(2):
            if q.limit is None and self.accept_kw("LIMIT"):
                q.limit = self.nonneg_int("LIMIT")
            elif q.offset is None and self.accept_kw("OFFSET"):
                q.offset = self.nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        t = self.peek()
        if t.kind != "eof":
            raise QueryError("Unexpected token %s" % self.describe(t))
        return q

    def nonneg_int(self, what):
        t = self.next()
        if t.kind != "num" or not t.value.isdigit():
            raise QueryError("%s expects a non-negative integer" % what)
        return int(t.value)

    def table_ref(self):
        parts = [self.ident()]
        while self.accept_op("."):
            parts.append(self.ident())
        name = ".".join(parts)
        alias = self.opt_alias()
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
            return BinOp(t.value, left, self.additive())
        if self.is_kw("NOT") and self.is_kw("LIKE", k=1):
            self.next()
            self.next()
            return Like(left, self.additive(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.additive(), False)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def additive(self):
        left = self.multiplicative()
        while self.is_op("+", "-"):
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
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "str":
            self.next()
            return Lit(t.value)
        if t.kind == "num":
            self.next()
            return Lit(parse_number_literal(t.value))
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind in ("ident", "qident"):
            if t.kind == "ident" and self.is_op("(", k=1):
                fname = t.value.upper()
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
                    if self.is_word("OVER"):
                        self.next()
                        return self.window_spec("COUNT", None)
                    return Agg("COUNT", None)
                distinct = bool(self.accept_kw("DISTINCT"))
                arg = self.expr()
                self.expect_op(")")
                if self.is_word("OVER"):
                    self.next()
                    if distinct:
                        raise win_spec_error("DISTINCT is not supported in window functions")
                    if contains_window(arg):
                        raise nested_window_error()
                    return self.window_spec(fname, arg)
                if contains_window(arg):
                    raise nested_window_error(
                        "Window functions are not allowed inside aggregate functions")
                return Agg(fname, arg, distinct)
            parts = [self.next().value]
            while self.is_op(".") and self.peek(1).kind in ("ident", "qident"):
                self.next()
                parts.append(self.next().value)
            return Col(parts)
        raise QueryError("Unexpected %s in expression" % self.describe(t))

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
        if self.is_word("BETWEEN"):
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
    if isinstance(e, Agg):
        return e.arg is not None and contains_window(e.arg)
    if isinstance(e, BinOp):
        return contains_window(e.left) or contains_window(e.right)
    if isinstance(e, (Not, Neg, IsNull)):
        return contains_window(e.expr)
    if isinstance(e, Like):
        return contains_window(e.expr) or contains_window(e.pattern)
    return False


def collect_windows(e, out):
    if isinstance(e, WinFunc):
        if id(e) not in {id(w) for w in out}:
            out.append(e)
    elif isinstance(e, BinOp):
        collect_windows(e.left, out)
        collect_windows(e.right, out)
    elif isinstance(e, (Not, Neg, IsNull)):
        collect_windows(e.expr, out)
    elif isinstance(e, Like):
        collect_windows(e.expr, out)
        collect_windows(e.pattern, out)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, WinFunc):
        return any(contains_agg(c) for c in e.children())
    if isinstance(e, BinOp):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, (Not, Neg)):
        return contains_agg(e.expr)
    if isinstance(e, Like):
        return contains_agg(e.expr) or contains_agg(e.pattern)
    if isinstance(e, IsNull):
        return contains_agg(e.expr)
    return False


def iter_cols(e):
    if isinstance(e, Col):
        yield e
    elif isinstance(e, Agg):
        if e.arg is not None:
            yield from iter_cols(e.arg)
    elif isinstance(e, WinFunc):
        for c in e.children():
            yield from iter_cols(c)
    elif isinstance(e, BinOp):
        yield from iter_cols(e.left)
        yield from iter_cols(e.right)
    elif isinstance(e, (Not, Neg)):
        yield from iter_cols(e.expr)
    elif isinstance(e, Like):
        yield from iter_cols(e.expr)
        yield from iter_cols(e.pattern)
    elif isinstance(e, IsNull):
        yield from iter_cols(e.expr)


def cols_outside_aggs(e):
    if isinstance(e, Col):
        yield e
    elif isinstance(e, Agg):
        return
    elif isinstance(e, BinOp):
        yield from cols_outside_aggs(e.left)
        yield from cols_outside_aggs(e.right)
    elif isinstance(e, (Not, Neg)):
        yield from cols_outside_aggs(e.expr)
    elif isinstance(e, Like):
        yield from cols_outside_aggs(e.expr)
        yield from cols_outside_aggs(e.pattern)
    elif isinstance(e, IsNull):
        yield from cols_outside_aggs(e.expr)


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


class Evaluator:
    """Evaluates expressions either on a single row or on a group of rows."""

    def __init__(self, alias_exprs=None):
        self.alias_exprs = alias_exprs or {}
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

    def _eval(self, e, row, group):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            if e.ti is None:
                raise QueryError("Unknown column %s" % ".".join(e.parts))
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
            if e.op in ("+", "-", "*", "/", "%"):
                return arith(e.op, a, b)
            c = compare(a, b)
            if c is None:
                return None
            return {
                "=": c == 0, "!=": c != 0, "<": c < 0,
                "<=": c <= 0, ">": c > 0, ">=": c >= 0,
            }[e.op]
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
        raise QueryError("Unsupported expression")

    def _agg(self, e, rows):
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
    def __init__(self, ref, header):
        self.ref = ref
        self.header = header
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


def resolve_table_name(name, tables):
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
    raise QueryError("Unknown table: %s" % name)


class Resolver:
    def __init__(self, bindings):
        self.bindings = bindings

    def resolve(self, col, allowed=None):
        allowed = range(len(self.bindings)) if allowed is None else allowed
        q = col.qualifier
        name = col.column
        if q is not None:
            cands = [i for i in allowed if self.bindings[i].matches(q)]
            if not cands:
                cands = [i for i in allowed if self.bindings[i].matches(q, ci=True)]
            if not cands:
                raise QueryError("Unknown table or alias: %s" % q)
            if len(cands) > 1:
                raise QueryError("Ambiguous table reference: %s" % q)
            ti = cands[0]
            cn = self.bindings[ti].find_col(name)
            if cn is None:
                raise QueryError("Unknown column: %s" % ".".join(col.parts))
            col.ti, col.name = ti, cn
            return
        hits = []
        for i in allowed:
            cn = self.bindings[i].find_col(name)
            if cn is not None:
                hits.append((i, cn))
        exact = [h for h in hits if h[1] == name]
        if len(exact) == 1:
            hits = exact
        if not hits:
            raise QueryError("Unknown column: %s" % name)
        if len(hits) > 1:
            raise QueryError("Ambiguous column: %s" % name)
        col.ti, col.name = hits[0]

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
    if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) and isinstance(on.right, Col):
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
        return ("col", e.ti, e.name)
    if isinstance(e, Lit):
        return ("lit", repr(e.value))
    if isinstance(e, Agg):
        return ("agg", e.func, e.distinct, expr_key(e.arg) if e.arg is not None else None)
    if isinstance(e, WinFunc):
        return ("win", e.func, expr_key(e.arg) if e.arg is not None else None,
                tuple(expr_key(p) for p in e.partition),
                tuple((expr_key(o.expr), o.desc) for o in e.order), repr(e.frame))
    if isinstance(e, BinOp):
        return ("bin", e.op, expr_key(e.left), expr_key(e.right))
    if isinstance(e, Not):
        return ("not", expr_key(e.expr))
    if isinstance(e, Neg):
        return ("neg", expr_key(e.expr))
    if isinstance(e, Like):
        return ("like", e.negate, expr_key(e.expr), expr_key(e.pattern))
    if isinstance(e, IsNull):
        return ("isnull", e.negate, expr_key(e.expr))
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
        if e.arg is not None and contains_agg(e.arg):
            raise QueryError("Nested aggregate functions are not allowed")
        return
    if isinstance(e, WinFunc):
        for c in e.children():
            check_grouped(c, group_keys, where)
        return
    if isinstance(e, Col):
        raise QueryError(
            "Column %s must appear in the GROUP BY clause or be used in an aggregate function (%s)"
            % (".".join(e.parts), where))
    if isinstance(e, BinOp):
        check_grouped(e.left, group_keys, where)
        check_grouped(e.right, group_keys, where)
    elif isinstance(e, (Not, Neg)):
        check_grouped(e.expr, group_keys, where)
    elif isinstance(e, Like):
        check_grouped(e.expr, group_keys, where)
        check_grouped(e.pattern, group_keys, where)
    elif isinstance(e, IsNull):
        check_grouped(e.expr, group_keys, where)


def substitute_aliases(e, alias_map, resolver):
    """Replace unqualified column refs that don't resolve to a column but match a
    select alias with the aliased expression."""
    if isinstance(e, Col):
        if e.qualifier is None:
            try:
                resolver.resolve(e)
                return e
            except QueryError:
                if e.column in alias_map:
                    return alias_map[e.column]
                low = {k.lower(): v for k, v in alias_map.items()}
                if e.column.lower() in low:
                    return low[e.column.lower()]
                raise
        resolver.resolve(e)
        return e
    if isinstance(e, BinOp):
        return BinOp(e.op, substitute_aliases(e.left, alias_map, resolver),
                     substitute_aliases(e.right, alias_map, resolver))
    if isinstance(e, Not):
        return Not(substitute_aliases(e.expr, alias_map, resolver))
    if isinstance(e, Neg):
        return Neg(substitute_aliases(e.expr, alias_map, resolver))
    if isinstance(e, Like):
        return Like(substitute_aliases(e.expr, alias_map, resolver),
                    substitute_aliases(e.pattern, alias_map, resolver), e.negate)
    if isinstance(e, IsNull):
        return IsNull(substitute_aliases(e.expr, alias_map, resolver), e.negate)
    if isinstance(e, (Agg, WinFunc)):
        resolver.resolve_expr(e)
        return e
    return e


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


def execute(q, tables):
    # load tables
    refs = [q.table] + [j.table for j in q.joins]
    bindings = []
    cache = {}
    for ref in refs:
        tname = resolve_table_name(ref.name, tables)
        if tname not in cache:
            cache[tname] = load_table(tables[tname], tname)
        header, data = cache[tname]
        bindings.append(Binding(ref, header))
    seen_names = {}
    for i, b in enumerate(bindings):
        if b.ref.alias:
            if b.ref.alias in seen_names:
                raise QueryError("Duplicate table alias: %s" % b.ref.alias)
            seen_names[b.ref.alias] = i
    resolver = Resolver(bindings)
    ev = Evaluator()

    # FROM / JOIN
    base = cache[resolve_table_name(refs[0].name, tables)][1]
    rows = [(r,) for r in base]
    for ji, j in enumerate(q.joins):
        if j.on is not None:
            resolver.resolve_expr(j.on, allowed=range(ji + 2))
            if contains_window(j.on):
                raise win_spec_error("Window functions are not allowed in JOIN conditions")
            if contains_agg(j.on):
                raise QueryError("Aggregate functions are not allowed in JOIN conditions")
        right = cache[resolve_table_name(j.table.name, tables)][1]
        rows = do_join(rows, ji + 1, right, j, ev)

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

        for spec, desc in reversed(order_specs):
            g = getter(spec)
            keyed = [(g(item), item) for item in results]

            def k(pair, desc=desc):
                v = pair[0]
                isnull = v is None
                # NULLs sort last in both directions
                return ((0 if isnull else 1) if desc else (1 if isnull else 0), sort_val(v))
            try:
                keyed.sort(key=k, reverse=desc)
            except TypeError:
                keyed.sort(key=lambda p, desc=desc: (
                    ((0 if p[0] is None else 1) if desc else (1 if p[0] is None else 0)),
                    fmt(p[0])), reverse=desc)
            results = [p[1] for p in keyed]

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
        query = Parser(sql).parse()
        tables = discover_tables(args.data)
        tables.update(parse_sharded(args.sharded))
        names, rows = execute(query, tables)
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
