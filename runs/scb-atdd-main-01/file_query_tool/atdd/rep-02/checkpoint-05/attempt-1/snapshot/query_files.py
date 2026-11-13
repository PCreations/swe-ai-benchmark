#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of CSV files.

Usage:
    python query_files.py --data <dir> --sql <query or path> [--out <file.csv>]
"""
import argparse
import csv
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""
    code = 3

    def __init__(self, kind, msg):
        super().__init__(f"{kind}: {msg}")
        self.kind = kind


class CteError(WindowError):
    """CTE_ERROR group (exit code 4)."""
    code = 4


class SubqueryError(WindowError):
    """SUBQUERY_ERROR group (exit code 5)."""
    code = 5


class UnknownRef(QueryError):
    """An unresolvable table/column reference (may resolve in an outer query)."""


MAX_RECURSION = 1000


# --------------------------------------------------------------------------- tokens

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "WITH", "UNION", "ALL", "EXISTS", "IN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
CMP_OPS = ("=", "==", "!=", "<>", "<", "<=", ">", ">=")

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<number>\d+(?:\.\d+)?|\.\d+)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|==|[=<>(),.*;+/%-])
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind
        self.value = value
        self.pos = pos


def tokenize(sql):
    toks = []
    pos = 0
    n = len(sql)
    while pos < n:
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "string":
            toks.append(Tok("string", text[1:-1].replace("''", "'"), pos))
        elif kind == "qident":
            val = text[1:-1].replace('""', '"') if text[0] == '"' else text[1:-1]
            toks.append(Tok("qident", val, pos))
        elif kind == "number":
            toks.append(Tok("number", text, pos))
        elif kind == "ident":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), pos))
            else:
                toks.append(Tok("ident", text, pos))
        elif kind == "op":
            toks.append(Tok("op", text, pos))
        pos = m.end()
    while toks and toks[-1].kind == "op" and toks[-1].value == ";":
        toks.pop()
    if any(t.kind == "op" and t.value == ";" for t in toks):
        raise QueryError("Only a single statement is allowed")
    toks.append(Tok("eof", None, n))
    return toks


# --------------------------------------------------------------------------- parser
# Expressions are tuples:
#   ("col", qualifier_or_None, name)       ("lit", value)
#   ("agg", FUNC, arg_or_None, text)       ("star", qualifier_or_None)
#   ("cmp", op, l, r)  ("like", l, r, negated)  ("isnull", e, negated)
#   ("and", l, r)  ("or", l, r)  ("not", e)


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_op(self, *ops, k=0):
        t = self.peek(k)
        return t.kind == "op" and t.value in ops

    def accept_kw(self, *kws):
        return self.next() if self.at_kw(*kws) else None

    def accept_op(self, *ops):
        return self.next() if self.at_op(*ops) else None

    def expect_kw(self, kw):
        t = self.accept_kw(kw)
        if not t:
            raise QueryError(f"Expected {kw} near {self._near()}")
        return t

    def expect_op(self, op):
        t = self.accept_op(op)
        if not t:
            raise QueryError(f"Expected '{op}' near {self._near()}")
        return t

    def _near(self):
        t = self.peek()
        if t.kind == "eof":
            return "end of query"
        return repr(self.sql[t.pos:t.pos + 25])

    def is_name(self, k=0):
        return self.peek(k).kind in ("ident", "qident")

    def ident(self, what="identifier"):
        if self.is_name():
            return self.next().value
        raise QueryError(f"Expected {what} near {self._near()}")

    def parse(self):
        q = self.parse_query_expr()
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token near {self._near()}")
        return q

    def at_query_start(self, k=0):
        t = self.peek(k)
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def parse_query_expr(self):
        """[WITH [RECURSIVE] ctes] select [UNION [ALL] select ...]"""
        ctes, recursive = [], False
        if self.accept_kw("WITH"):
            recursive = bool(self.accept_word("RECURSIVE"))
            while True:
                ctes.append(self.parse_cte())
                if not self.accept_op(","):
                    break
            seen = set()
            for c in ctes:
                if c["name"].lower() in seen:
                    raise CteError("INVALID_CTE_SYNTAX", f"CTE {c['name']!r} is defined twice")
                seen.add(c["name"].lower())
        parts = [self.parse_select()]
        ops = []
        while self.accept_kw("UNION"):
            ops.append(bool(self.accept_kw("ALL")))
            if not self.at_kw("SELECT"):
                raise QueryError(f"Expected SELECT after UNION near {self._near()}")
            parts.append(self.parse_select())
        return {"ctes": ctes, "recursive": recursive, "parts": parts, "ops": ops}

    def parse_cte(self):
        if not self.is_name():
            raise CteError("INVALID_CTE_SYNTAX", f"Expected CTE name near {self._near()}")
        name = self.next().value
        cols = None
        if self.accept_op("("):
            cols = []
            while True:
                if not self.is_name():
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"Expected column name in CTE {name!r} near {self._near()}")
                cols.append(self.next().value)
                if not self.accept_op(","):
                    break
            if not self.accept_op(")"):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"Expected ')' after CTE column list near {self._near()}")
        if not self.accept_kw("AS"):
            raise CteError("INVALID_CTE_SYNTAX", f"Expected AS after CTE {name!r} near {self._near()}")
        if not self.accept_op("("):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Expected '(' before body of CTE {name!r} near {self._near()}")
        if not self.at_query_start():
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Expected SELECT in body of CTE {name!r} near {self._near()}")
        body = self.parse_query_expr()
        if not self.accept_op(")"):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"Expected ')' after body of CTE {name!r} near {self._near()}")
        return {"name": name, "columns": cols, "body": body}

    def parse_select(self):
        q = {}
        self.expect_kw("SELECT")
        q["distinct"] = bool(self.accept_kw("DISTINCT"))
        q["select"] = self.parse_select_list()
        q["from"] = self.parse_table_ref() if self.accept_kw("FROM") else None
        q["joins"] = []
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if not self.accept_kw("JOIN"):
                kind = self.next().value
                if kind != "INNER":
                    self.accept_kw("OUTER")
                self.expect_kw("JOIN")
            tref = self.parse_table_ref()
            self.expect_kw("ON")
            q["joins"].append((kind, tref, self.parse_bool()))
        q["where"] = self.parse_bool() if self.accept_kw("WHERE") else None
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.parse_operand())
            while self.accept_op(","):
                q["group"].append(self.parse_operand())
        q["having"] = self.parse_bool() if self.accept_kw("HAVING") else None
        q["order"] = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                e = self.parse_operand()
                desc = bool(self.accept_kw("DESC"))
                if not desc:
                    self.accept_kw("ASC")
                q["order"].append((e, desc))
                if not self.accept_op(","):
                    break
        q["limit"] = None
        q["offset"] = None
        for _ in range(2):
            if q["limit"] is None and self.accept_kw("LIMIT"):
                q["limit"] = self.parse_nonneg_int("LIMIT")
            elif q["offset"] is None and self.accept_kw("OFFSET"):
                q["offset"] = self.parse_nonneg_int("OFFSET")
        return q

    def parse_nonneg_int(self, what):
        t = self.next()
        if t.kind != "number" or not t.value.isdigit():
            raise QueryError(f"{what} requires a non-negative integer")
        return int(t.value)

    def parse_select_list(self):
        items = []
        while True:
            start = self.peek().pos
            if self.accept_op("*"):
                items.append((("star", None), None, "*"))
            elif self.is_name() and self.at_op(".", k=1) and self.at_op("*", k=2):
                qual = self.next().value
                self.next()
                self.next()
                items.append((("star", qual), None, "*"))
            else:
                e = self.parse_operand()
                end = self.peek().pos
                alias = None
                if self.accept_kw("AS"):
                    alias = self.alias_name()
                elif self.peek().kind in ("ident", "qident", "string"):
                    alias = self.alias_name()
                items.append((e, alias, self.sql[start:end].strip()))
            if not self.accept_op(","):
                break
        return items

    def alias_name(self):
        t = self.peek()
        if t.kind in ("ident", "qident", "string"):
            self.next()
            return t.value
        raise QueryError(f"Expected alias near {self._near()}")

    def parse_table_ref(self):
        if self.at_op("("):
            self.next()
            if not self.at_query_start():
                raise QueryError(f"Expected subquery near {self._near()}")
            sub = self.parse_query_expr()
            self.expect_op(")")
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident("table alias")
            elif self.is_name():
                alias = self.next().value
            return (alias or "subquery", alias, sub)
        parts = [self.ident("table name")]
        while self.at_op(".") and self.is_name(1):
            self.next()
            parts.append(self.next().value)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident("table alias")
        elif self.is_name():
            alias = self.next().value
        return (".".join(parts), alias, None)

    # boolean expressions: OR < AND < NOT < predicate
    def parse_bool(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = ("or", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = ("and", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            return ("not", self.parse_not())
        return self.parse_predicate()

    def parse_paren_query(self):
        self.expect_op("(")
        if not self.at_query_start():
            raise QueryError(f"Expected subquery near {self._near()}")
        sub = self.parse_query_expr()
        self.expect_op(")")
        return sub

    def parse_predicate(self):
        if self.accept_kw("EXISTS"):
            return ("exists", self.parse_paren_query())
        if self.at_op("(") and not self.at_query_start(1):
            save = self.i
            self.next()
            try:
                inner = self.parse_bool()
                self.expect_op(")")
                if not self._at_comparison():
                    return inner
            except QueryError:
                pass
            self.i = save
        left = self.parse_operand()
        if self.at_op(*CMP_OPS):
            op = self.next().value
            op = {"==": "=", "<>": "!="}.get(op, op)
            return ("cmp", op, left, self.parse_operand())
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.next()
            self.next()
            return ("like", left, self.parse_operand(), True)
        if self.accept_kw("LIKE"):
            return ("like", left, self.parse_operand(), False)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        neg = False
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "IN":
            self.next()
            neg = True
        if self.accept_kw("IN"):
            if self.at_op("(") and self.at_query_start(1):
                return ("insub", left, self.parse_paren_query(), neg)
            self.expect_op("(")
            items = [self.parse_operand()]
            while self.accept_op(","):
                items.append(self.parse_operand())
            self.expect_op(")")
            return ("inlist", left, items, neg)
        raise QueryError(f"Expected comparison near {self._near()}")

    def _at_comparison(self):
        return self.at_op(*CMP_OPS) or self.at_kw("LIKE", "IS", "IN") or (
            self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value in ("LIKE", "IN"))

    def parse_operand(self):
        left = self.parse_term()
        while self.at_op("+", "-"):
            op = self.next().value
            left = ("arith", op, left, self.parse_term())
        return left

    def parse_term(self):
        left = self.parse_unary()
        while self.at_op("*", "/", "%"):
            op = self.next().value
            left = ("arith", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        t = self.peek()
        if t.kind == "op" and t.value in ("-", "+"):
            self.next()
            if self.peek().kind == "number":
                v = parse_number_literal(self.next().value)
                return ("lit", -v if t.value == "-" else v)
            e = self.parse_unary()
            return ("neg", e) if t.value == "-" else e
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.kind == "op" and t.value == "(":
            if self.at_query_start(1):
                return ("scalar", self.parse_paren_query())
            self.next()
            e = self.parse_operand()
            self.expect_op(")")
            return e
        if t.kind == "number":
            self.next()
            return ("lit", parse_number_literal(t.value))
        if t.kind == "string":
            self.next()
            return ("lit", t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return ("lit", None)
        if t.kind == "ident" and t.value.upper() in RANKING and self.at_op("(", k=1):
            func = self.next().value.upper()
            self.next()
            if not self.accept_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
            if not self.at_over():
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            return self.parse_over(func, None, t.pos)
        if t.kind == "ident" and t.value.upper() in AGGREGATES and self.at_op("(", k=1):
            func = self.next().value.upper()
            self.next()
            if self.accept_op("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not supported")
                arg = None
                distinct = False
            else:
                distinct = bool(self.accept_kw("DISTINCT"))
                arg = self.parse_operand()
                if contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "window functions cannot be nested inside other functions")
            close = self.expect_op(")")
            if self.at_over():
                if distinct:
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      "DISTINCT is not supported in window functions")
                return self.parse_over(func, arg, t.pos)
            if arg is not None and contains_agg(arg):
                raise QueryError(f"Aggregate functions cannot be nested inside {func}")
            filt = None
            end = close.pos + 1
            if self.at_word("FILTER") and self.at_op("(", k=1):
                self.next()
                self.next()
                self.expect_kw("WHERE")
                filt = self.parse_bool()
                end = self.expect_op(")").pos + 1
                if contains_agg(filt) or contains_window(filt):
                    raise QueryError("FILTER condition cannot contain aggregate or window functions")
            return ("agg", func, arg, self.sql[t.pos:end], distinct, filt)
        if self.is_name():
            parts = [self.next().value]
            while self.at_op(".") and self.is_name(1):
                self.next()
                parts.append(self.next().value)
            if len(parts) == 1:
                return ("col", None, parts[0])
            return ("col", ".".join(parts[:-1]), parts[-1])
        raise QueryError(f"Unexpected token near {self._near()}")


    # ---- window functions
    def at_word(self, word, k=0):
        t = self.peek(k)
        return t.kind == "ident" and t.value.upper() == word

    def accept_word(self, word):
        return self.next() if self.at_word(word) else None

    def at_over(self, k=0):
        return self.at_word("OVER", k) and self.at_op("(", k=k + 1)

    def parse_over(self, func, arg, start):
        self.next()  # OVER
        self.next()  # (
        partition, order, frame = [], [], None
        if self.accept_word("PARTITION"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after PARTITION")
            while True:
                partition.append(self.parse_operand())
                if not self.accept_op(","):
                    break
        if self.accept_kw("ORDER"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after ORDER")
            while True:
                e = self.parse_operand()
                desc = bool(self.accept_kw("DESC"))
                if not desc:
                    self.accept_kw("ASC")
                order.append((e, desc))
                if not self.accept_op(","):
                    break
        if self.at_word("ROWS") or self.at_word("RANGE"):
            frame = self.parse_frame()
        if not self.accept_op(")"):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"Unexpected token in window specification near {self._near()}")
        end = self.toks[self.i - 1].pos + 1
        if any(contains_window(e) for e in partition) or any(contains_window(e) for e, _ in order):
            raise WindowError("NESTED_WINDOW_ERROR",
                              "window functions cannot be used inside a window specification")
        if frame is None:
            frame = ("RANGE", ("up", None), ("cur", None))
        if frame[0] == "RANGE" and (frame[1][0] in ("p", "f") or frame[2][0] in ("p", "f")):
            if len(order) != 1:
                raise WindowError("FRAME_ERROR",
                                  "RANGE with an offset requires exactly one ORDER BY column")
        return ("win", func, arg, partition, order, frame, self.sql[start:end])

    FRAME_RANK = {"up": 0, "p": 1, "cur": 2, "f": 3, "uf": 4}

    def parse_frame(self):
        mode = self.next().value.upper()
        if self.accept_word("BETWEEN"):
            lo = self.parse_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", f"Expected AND in frame clause near {self._near()}")
            hi = self.parse_bound()
        else:
            lo = self.parse_bound()
            hi = ("cur", None)
        if lo[0] == "uf":
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if hi[0] == "up":
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if self.FRAME_RANK[lo[0]] > self.FRAME_RANK[hi[0]]:
            raise WindowError("FRAME_ERROR", "frame end cannot be before frame start")
        return (mode, lo, hi)

    def parse_bound(self):
        if self.accept_word("UNBOUNDED"):
            if self.accept_word("PRECEDING"):
                return ("up", None)
            if self.accept_word("FOLLOWING"):
                return ("uf", None)
            raise WindowError("FRAME_ERROR", f"Expected PRECEDING or FOLLOWING near {self._near()}")
        if self.accept_word("CURRENT"):
            if not self.accept_word("ROW"):
                raise WindowError("FRAME_ERROR", f"Expected ROW after CURRENT near {self._near()}")
            return ("cur", None)
        t = self.peek()
        if t.kind == "number":
            self.next()
            n = parse_number_literal(t.value)
            if self.accept_word("PRECEDING"):
                return ("p", n)
            if self.accept_word("FOLLOWING"):
                return ("f", n)
        raise WindowError("FRAME_ERROR", f"Invalid frame bound near {self._near()}")


def contains_window(e):
    if isinstance(e, tuple) and e and e[0] == "win":
        return True
    if isinstance(e, (tuple, list)):
        return any(contains_window(x) for x in e if isinstance(x, (tuple, list)))
    return False


def contains_agg(e):
    """True if an (unparsed) expression contains an aggregate outside subqueries."""
    if not isinstance(e, tuple) or not e:
        return False
    if e[0] == "agg":
        return True
    if e[0] in ("scalar", "exists"):
        return False
    if e[0] == "insub":
        return contains_agg(e[1])
    return any(contains_agg(x) for x in e[1:] if isinstance(x, tuple)) or any(
        contains_agg(y) for x in e[1:] if isinstance(x, list) for y in x)


def parse_number_literal(text):
    if text.isdigit():
        return int(text)
    return Decimal(text)


# --------------------------------------------------------------------------- data


COMPRESSIONS = (".gz", ".bz2")
FORMATS = (".csv", ".tsv", ".parquet", ".jsonl", ".json")


def split_data_name(filename):
    """Return (base, format, compression) for a supported data file, else None."""
    low = filename.lower()
    comp = None
    for c in COMPRESSIONS:
        if low.endswith(c):
            comp = c
            low = low[: -len(c)]
            filename = filename[: -len(c)]
            break
    for fmt in FORMATS:
        if low.endswith(fmt) and len(low) > len(fmt):
            if fmt == ".parquet" and comp is not None:
                return None
            return filename[: -len(fmt)], fmt, comp
    return None


def table_name_for(rel_dir, base):
    parts = [] if rel_dir in ("", ".") else rel_dir.split(os.sep)
    dirs = [p.replace(".", "_") for p in parts]
    return ".".join(dirs + [base.replace(".", "_")])


def parse_sharded(spec):
    """Parse '<table>=<glob>' into (table, glob)."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"Invalid --sharded value {spec!r}; expected <table>=<glob>")
    return name, pattern


def sharded_files(name, pattern):
    """Resolve a shard glob into a sorted list of (path, format, compression)."""
    import glob
    out = []
    for path in sorted(glob.glob(os.path.expanduser(pattern))):
        if not os.path.isfile(path):
            continue
        info = split_data_name(os.path.basename(path))
        if info is None:
            raise QueryError(f"Shard {path} for table {name!r} has an unsupported format")
        _, fmt, comp = info
        out.append((path, fmt, comp))
    return out


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression)."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = split_data_name(f)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, f)
            name = table_name_for(os.path.relpath(root, data_dir), base)
            tables.setdefault(name, []).append((full, fmt, comp))
    return tables


INT_RE = re.compile(r"[+-]?\d+")
DEC_RE = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def open_binary(path, comp):
    if comp == ".gz":
        import gzip
        return gzip.open(path, "rb")
    if comp == ".bz2":
        import bz2
        return bz2.open(path, "rb")
    return open(path, "rb")


def read_text(path, comp):
    with open_binary(path, comp) as f:
        data = f.read()
    return data.decode("utf-8-sig")


def to_raw(v):
    """Normalize a typed value (from JSON/Parquet) into a string or None."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return None
        if v in (float("inf"), float("-inf")):
            return str(v)
        return repr(v)
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, (int, str)):
        return str(v)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def _invalid(name, path, why):
    return QueryError(f"Table {name!r} ({path}) is invalid: {why}")


def read_delimited(path, comp, name, delimiter):
    import io
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader)
    except StopIteration:
        raise _invalid(name, path, "no header")
    header = [h.strip() for h in header]
    if not header or all(h == "" for h in header):
        raise _invalid(name, path, "no header")
    width = len(header)
    raw = []
    for r in reader:
        if not r or (len(r) == 1 and r[0] == "" and width > 1):
            continue
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width]
        raw.append(r)
    return header, raw


def records_to_raw(records, name, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise _invalid(name, path, "expected JSON objects as rows")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[to_raw(rec.get(k)) for k in header] for rec in records]
    return header, raw


def read_json(path, comp, name):
    import json
    text = read_text(path, comp)
    try:
        doc = json.loads(text)
    except ValueError:
        # Fall back to JSON Lines content in a .json file.
        return read_jsonl(path, comp, name, text)
    if isinstance(doc, dict):
        cols = list(doc.keys())
        if cols and all(isinstance(doc[c], list) for c in cols):
            n = max(len(doc[c]) for c in cols)
            raw = [[to_raw(doc[c][i]) if i < len(doc[c]) else None for c in cols]
                   for i in range(n)]
            return [str(c) for c in cols], raw
        return records_to_raw([doc], name, path)
    if isinstance(doc, list):
        return records_to_raw(doc, name, path)
    raise _invalid(name, path, "unsupported JSON layout")


def read_jsonl(path, comp, name, text=None):
    import json
    if text is None:
        text = read_text(path, comp)
    records = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise _invalid(name, path, f"bad JSON on line {i}: {e}")
    return records_to_raw(records, name, path)


def read_parquet(path, name):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading Parquet files requires the 'pyarrow' package")
    try:
        table = pq.read_table(path)
    except Exception as e:
        raise _invalid(name, path, str(e))
    header = [str(c) for c in table.column_names]
    cols = [table.column(i).to_pylist() for i in range(table.num_columns)]
    raw = [[to_raw(col[i]) for col in cols] for i in range(table.num_rows)]
    return header, raw


def read_file(path, fmt, comp, name):
    try:
        if fmt == ".csv":
            return read_delimited(path, comp, name, ",")
        if fmt == ".tsv":
            return read_delimited(path, comp, name, "\t")
        if fmt == ".json":
            return read_json(path, comp, name)
        if fmt == ".jsonl":
            return read_jsonl(path, comp, name)
        if fmt == ".parquet":
            return read_parquet(path, name)
    except (EOFError, OSError, UnicodeDecodeError) as e:
        raise _invalid(name, path, str(e))
    raise _invalid(name, path, "unsupported format")


def load_table(files, name, skip_empty=False):
    header = None
    raw = []
    for path, fmt, comp in files:
        if skip_empty:
            try:
                if os.path.getsize(path) == 0:
                    continue
            except OSError:
                pass
        h, r = read_file(path, fmt, comp, name)
        if header is None:
            header, first = h, path
            raw.extend(r)
            continue
        if h != header:
            if sorted(h) != sorted(header) or len(set(h)) != len(h):
                raise QueryError(
                    f"Table {name!r}: files {first} and {path} have different columns "
                    f"({', '.join(header)} vs {', '.join(h)})"
                )
            idx = [h.index(c) for c in header]
            r = [[row[i] for i in idx] for row in r]
        raw.extend(r)
    if header is None:
        return [], []
    width = len(header)

    def clean(v):
        if v is None:
            return None
        v = v.strip()
        return v if v != "" else None

    converters = []
    for ci in range(width):
        vals = [c for c in (clean(r[ci]) for r in raw) if c is not None]
        if vals and all(INT_RE.fullmatch(v) for v in vals):
            converters.append(int)
        elif vals and all(DEC_RE.fullmatch(v) for v in vals):
            converters.append(Decimal)
        else:
            converters.append(None)
    rows = []
    for r in raw:
        out = []
        for v, conv in zip(r, converters):
            c = clean(v)
            if c is None:
                out.append(None)
            elif conv is None:
                out.append(v)
            else:
                out.append(conv(c))
        rows.append(tuple(out))
    return header, rows


# --------------------------------------------------------------------------- values


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.fullmatch(s):
            return int(s)
        if DEC_RE.fullmatch(s):
            try:
                return Decimal(s)
            except InvalidOperation:
                return None
    return None


def compare(a, b):
    """Three-way compare of two non-null values."""
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
    sa, sb = fmt_value(a), fmt_value(b)
    return (sa > sb) - (sa < sb)


def fmt_value(v):
    if v is None:
        return "NULL"
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


AVG_CONTEXT = None


def average(total, count):
    """Average with 15 significant digits (like common SQL engines' REAL output)."""
    global AVG_CONTEXT
    if AVG_CONTEXT is None:
        from decimal import Context
        AVG_CONTEXT = Context(prec=15)
    q = AVG_CONTEXT.divide(Decimal(total), Decimal(count))
    if q == q.to_integral_value():
        return int(q)
    return q.normalize(AVG_CONTEXT)


def arith(op, a, b):
    if a is None or b is None:
        return None
    x, y = to_num(a), to_num(b)
    if x is None or y is None:
        bad = a if x is None else b
        raise QueryError(f"Arithmetic on non-numeric value {bad!r}")
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if y == 0:
        return None
    if op == "%":
        if isinstance(x, int) and isinstance(y, int):
            r = abs(x) % abs(y)
            return -r if x < 0 else r
        return Decimal(x) % Decimal(y)
    if isinstance(x, int) and isinstance(y, int) and x % y == 0:
        return x // y
    return average(x, y)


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


def group_key(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else v.normalize()
    return v


# --------------------------------------------------------------------------- engine


class Binding:
    def __init__(self, table, alias, header):
        self.table = table
        self.alias = alias
        self.header = header


class Context:
    """Shared state for one statement: table files and a cache of loaded tables."""

    def __init__(self, data_dir, sharded=None):
        self.tables = discover_tables(data_dir)
        self.sharded = set()
        for name, files in (sharded or {}).items():
            self.tables[name] = files
            self.sharded.add(name)
        self.cache = {}
        self.like_cache = {}

    def load(self, name):
        files = self.tables.get(name)
        key = name
        if files is None:
            lower = {k.lower(): k for k in self.tables}
            key = lower.get(name.lower())
            files = self.tables.get(key) if key is not None else None
        if files is None:
            avail = ", ".join(sorted(self.tables)) or "none"
            raise QueryError(f"Unknown table {name!r}. Available tables: {avail}")
        if key not in self.cache:
            self.cache[key] = load_table(files, name, skip_empty=key in self.sharded)
        return self.cache[key]


def dedup_rows(rows):
    seen, out = set(), []
    for r in rows:
        k = tuple(group_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


def run_query(ctx, qexpr, scope, parent=None, outer_ctx=(), in_sub=False):
    """Execute a query expression; return (names, rows, correlated)."""
    if qexpr["ctes"]:
        scope = dict(scope)
        for c in qexpr["ctes"]:
            scope[c["name"].lower()] = CteDef(ctx, c, scope, qexpr["recursive"])
    correlated = False
    names = None
    rows = []
    parts = list(qexpr["parts"])
    tail = None
    if len(parts) > 1:
        last = parts[-1]
        tail = (last["order"], last["limit"], last["offset"])
        parts[-1] = dict(last, order=[], limit=None, offset=None)
    for i, part in enumerate(parts):
        eng = Engine(ctx, part, scope, parent, outer_ctx, in_sub)
        n, r = eng.run()
        correlated = correlated or eng.correlated
        r = [tuple(x) for x in r]
        if names is None:
            names, rows = n, r
            continue
        if len(n) != len(names):
            raise QueryError("Each UNION query must have the same number of columns")
        rows = rows + r
        if not qexpr["ops"][i - 1]:
            rows = dedup_rows(rows)
    if tail is not None:
        rows = order_union(names, rows, *tail)
    return names, rows, correlated


def order_union(names, rows, order, limit, offset):
    """Apply a trailing ORDER BY / LIMIT / OFFSET to a UNION result."""
    if order:
        keys = []
        for e, desc in order:
            idx = None
            if e[0] == "lit" and isinstance(e[1], int):
                if not 1 <= e[1] <= len(names):
                    raise QueryError(f"ORDER BY position {e[1]} is out of range")
                idx = e[1] - 1
            elif e[0] == "col":
                for exact in (True, False):
                    m = [i for i, n in enumerate(names)
                         if (n == e[2] if exact else n.lower() == e[2].lower())]
                    if m:
                        idx = m[0]
                        break
            if idx is None:
                raise QueryError("ORDER BY on a UNION must use output column names or positions")
            keys.append((idx, desc))

        def cmp_rows(x, y):
            for idx, d in keys:
                a, b = x[idx], y[idx]
                if a is None and b is None:
                    c = 0
                elif a is None:
                    c = -1
                elif b is None:
                    c = 1
                else:
                    c = compare(a, b)
                if c:
                    return -c if d else c
            return 0

        rows = sorted(rows, key=functools.cmp_to_key(cmp_rows))
    rows = rows[offset or 0:]
    if limit is not None:
        rows = rows[:limit]
    return rows


class FixedTable:
    def __init__(self, columns, rows):
        self.columns, self.rows = columns, rows

    def materialize(self):
        return self.columns, self.rows


class CteDef:
    def __init__(self, ctx, spec, scope, recursive):
        self.ctx = ctx
        self.name = spec["name"]
        self.columns = spec["columns"]
        self.body = spec["body"]
        self.scope = scope
        self.recursive = recursive
        self.state = None  # None | "busy" | (columns, rows)

    def _columns(self, names):
        if self.columns is None:
            return list(names)
        if len(self.columns) != len(names):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE {self.name!r} has {len(self.columns)} column names but its "
                           f"query returns {len(names)} columns")
        return list(self.columns)

    def materialize(self):
        if isinstance(self.state, tuple):
            return self.state
        if self.state == "busy":
            raise CteError("CYCLIC_REFERENCE", f"CTE {self.name!r} references itself cyclically")
        self.state = "busy"
        body = self.body
        if self.recursive and len(body["parts"]) >= 2:
            result = self._recursive()
        else:
            scope = self.scope
            if self.name.lower() in {t.lower() for t in self.ctx.tables}:
                # a non-recursive CTE shadowing a table refers to the table in its body
                scope = {k: v for k, v in scope.items() if v is not self}
            names, rows, _ = run_query(self.ctx, body, scope)
            result = (self._columns(names), rows)
        self.state = result
        return result

    def _recursive(self):
        body = self.body
        anchor = dict(body, parts=body["parts"][:-1], ops=body["ops"][:-1])
        step = dict(body, parts=body["parts"][-1:], ops=[])
        union_all = body["ops"][-1]
        names, rows, _ = run_query(self.ctx, anchor, self.scope)
        cols = self._columns(names)
        seen = set()
        if not union_all:
            rows = dedup_rows(rows)
            seen = {tuple(group_key(v) for v in r) for r in rows}
        result = list(rows)
        working = rows
        depth = 0
        while working:
            depth += 1
            if depth > MAX_RECURSION:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               f"Recursive CTE {self.name!r} exceeded the maximum recursion "
                               f"depth of {MAX_RECURSION}")
            scope = dict(self.scope)
            scope[self.name.lower()] = FixedTable(cols, working)
            n, new, _ = run_query(self.ctx, step, scope)
            if len(n) != len(cols):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"Recursive member of CTE {self.name!r} returns {len(n)} columns, "
                               f"expected {len(cols)}")
            if not union_all:
                fresh = []
                for r in new:
                    k = tuple(group_key(v) for v in r)
                    if k not in seen:
                        seen.add(k)
                        fresh.append(r)
                new = fresh
            result.extend(new)
            working = new
        return cols, result


class SubPlan:
    """A subquery embedded in an expression of `engine`."""

    def __init__(self, qexpr, engine):
        self.q = qexpr
        self.engine = engine
        self.cache = None

    def execute(self, row):
        if self.cache is not None:
            return self.cache
        eng = self.engine
        names, rows, corr = run_query(eng.ctx, self.q, eng.scope, eng,
                                      (row,) + tuple(eng.outer_ctx), True)
        res = (names, rows)
        if not corr:
            self.cache = res
        return res

    def column(self, row, what):
        names, rows = self.execute(row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"{what} subquery must return exactly one column, got {len(names)}")
        return [r[0] for r in rows]


class Engine:
    def __init__(self, ctx, query, scope=None, parent=None, outer_ctx=(), in_sub=False):
        self.ctx = ctx
        self.q = query
        self.scope = scope or {}
        self.parent = parent
        self.outer_ctx = tuple(outer_ctx)
        self.in_sub = in_sub
        self.correlated = False
        self.bindings = []
        self.like_cache = ctx.like_cache
        self.wins = []
        self.win_row = None

    def load(self, tref):
        name, alias, sub = tref
        if sub is not None:
            names, rows, corr = run_query(self.ctx, sub, self.scope, self.parent,
                                          self.outer_ctx, True)
            if corr:
                self.correlated = True
            return Binding(name, alias, names), rows
        cte = self.scope.get(name.lower())
        if cte is not None:
            header, rows = cte.materialize()
            return Binding(name, alias, header), rows
        header, rows = self.ctx.load(name)
        return Binding(name, alias, header), rows

    # ---- name resolution
    def binding_for(self, qualifier):
        tests = [
            lambda b: b.alias == qualifier,
            lambda b: b.alias is None and b.table == qualifier,
            lambda b: b.table == qualifier,
            lambda b: (b.alias or "").lower() == qualifier.lower()
            or b.table.lower() == qualifier.lower(),
        ]
        for test in tests:
            bis = [i for i, b in enumerate(self.bindings) if test(b)]
            if len(bis) == 1:
                return bis[0]
            if len(bis) > 1:
                raise QueryError(f"Ambiguous table reference {qualifier!r}")
        raise UnknownRef(f"Unknown table or alias {qualifier!r}")

    def resolve_col(self, qualifier, name):
        search = [self.binding_for(qualifier)] if qualifier is not None else range(len(self.bindings))
        for exact in (True, False):
            cands = []
            for bi in search:
                hdr = self.bindings[bi].header
                if not exact:
                    hdr = [h.lower() for h in hdr]
                key = name if exact else name.lower()
                if key in hdr:
                    cands.append((bi, hdr.index(key)))
            if len(cands) > 1:
                raise QueryError(f"Ambiguous column {name!r}")
            if cands:
                return cands[0]
        full = f"{qualifier}.{name}" if qualifier else name
        raise UnknownRef(f"Unknown column {full!r}")

    def lookup(self, qualifier, name):
        """Resolve a column here or in an enclosing query: (level, bi, ci)."""
        try:
            bi, ci = self.resolve_col(qualifier, name)
            return 0, bi, ci
        except UnknownRef as err:
            if self.parent is None:
                if self.in_sub:
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE", str(err))
                raise
            try:
                level, bi, ci = self.parent.lookup(qualifier, name)
            except UnknownRef:
                if self.in_sub:
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE", str(err))
                raise err
            self.correlated = True
            return level + 1, bi, ci

    def compile(self, e, allow_agg, aggs=None, wins=None):
        k = e[0]
        if k == "col":
            level, bi, ci = self.lookup(e[1], e[2])
            if level == 0:
                return ("ref", bi, ci)
            return ("outer", level, bi, ci)
        if k == "lit":
            return e
        if k == "scalar":
            return ("scalar", SubPlan(e[1], self))
        if k == "exists":
            return ("exists", SubPlan(e[1], self))
        if k == "agg":
            if not allow_agg:
                raise QueryError(f"Aggregate {e[3]} is not allowed here")
            node = ("agg", e[1], None if e[2] is None else self.compile(e[2], False), e[3], e[4],
                    None if e[5] is None else self.compile(e[5], False))
            if aggs is not None:
                aggs.append(node)
            return node
        if k == "win":
            if wins is None:
                raise WindowError("INVALID_WINDOW_SPEC",
                                  f"Window function {e[6]} is not allowed here")
            cw = lambda x: self.compile(x, allow_agg, aggs)  # noqa: E731
            spec = {
                "func": e[1],
                "arg": None if e[2] is None else cw(e[2]),
                "partition": [cw(p) for p in e[3]],
                "order": [(cw(o), d) for o, d in e[4]],
                "frame": e[5],
            }
            wins.append(spec)
            return ("win", len(wins) - 1)
        if k == "star":
            raise QueryError("'*' is not allowed here")
        c = lambda x: self.compile(x, allow_agg, aggs, wins)  # noqa: E731
        if k == "cmp":
            return ("cmp", e[1], c(e[2]), c(e[3]))
        if k == "like":
            return ("like", c(e[1]), c(e[2]), e[3])
        if k == "isnull":
            return ("isnull", c(e[1]), e[2])
        if k in ("and", "or"):
            return (k, c(e[1]), c(e[2]))
        if k == "not":
            return ("not", c(e[1]))
        if k == "arith":
            return ("arith", e[1], c(e[2]), c(e[3]))
        if k == "neg":
            return ("neg", c(e[1]))
        if k == "inlist":
            return ("inlist", c(e[1]), [c(x) for x in e[2]], e[3])
        if k == "insub":
            return ("insub", c(e[1]), SubPlan(e[2], self), e[3])
        raise QueryError(f"Unsupported expression {k}")

    # ---- evaluation (three-valued logic: True / False / None)
    def ev(self, e, row, group=None):
        k = e[0]
        if k == "ref":
            part = row[e[1]] if row is not None else None
            return None if part is None else part[e[2]]
        if k == "lit":
            return e[1]
        if k == "agg":
            return self.ev_agg(e, group if group is not None else [])
        if k == "win":
            return self.win_row[e[1]]
        if k == "cmp":
            a = self.ev(e[2], row, group)
            b = self.ev(e[3], row, group)
            if a is None or b is None:
                return None
            c = compare(a, b)
            return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                    ">": c > 0, ">=": c >= 0}[e[1]]
        if k == "like":
            a = self.ev(e[1], row, group)
            p = self.ev(e[2], row, group)
            if a is None or p is None:
                return None
            p = fmt_value(p)
            rx = self.like_cache.get(p)
            if rx is None:
                rx = self.like_cache[p] = like_regex(p)
            r = rx.fullmatch(fmt_value(a)) is not None
            return (not r) if e[3] else r
        if k == "isnull":
            v = self.ev(e[1], row, group)
            return (v is not None) if e[2] else (v is None)
        if k == "and":
            a = self.ev(e[1], row, group)
            if a is False:
                return False
            b = self.ev(e[2], row, group)
            if b is False:
                return False
            return None if (a is None or b is None) else True
        if k == "or":
            a = self.ev(e[1], row, group)
            if a is True:
                return True
            b = self.ev(e[2], row, group)
            if b is True:
                return True
            return None if (a is None or b is None) else False
        if k == "not":
            v = self.ev(e[1], row, group)
            return None if v is None else (not v)
        if k == "outer":
            orow = self.outer_ctx[e[1] - 1]
            part = orow[e[2]] if orow is not None else None
            return None if part is None else part[e[3]]
        if k == "arith":
            return arith(e[1], self.ev(e[2], row, group), self.ev(e[3], row, group))
        if k == "neg":
            v = self.ev(e[1], row, group)
            if v is None:
                return None
            n = to_num(v)
            if n is None:
                raise QueryError(f"Cannot negate non-numeric value {v!r}")
            return -n
        if k == "scalar":
            vals = e[1].column(row, "Scalar")
            if len(vals) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    f"scalar subquery returned {len(vals)} rows")
            return vals[0] if vals else None
        if k == "exists":
            return bool(e[1].execute(row)[1])
        if k in ("inlist", "insub"):
            a = self.ev(e[1], row, group)
            if k == "inlist":
                cands = [self.ev(x, row, group) for x in e[2]]
            else:
                cands = e[2].column(row, "IN")
            if a is None:
                return None if cands else bool(e[3])
            found, unknown = False, False
            for b in cands:
                if b is None:
                    unknown = True
                elif compare(a, b) == 0:
                    found = True
                    break
            r = True if found else (None if unknown else False)
            if e[3]:
                return None if r is None else (not r)
            return r
        raise QueryError(f"Cannot evaluate {k}")

    def ev_agg(self, e, group):
        func, arg = e[1], e[2]
        if e[5] is not None:
            group = [r for r in group if self.ev(e[5], r) is True]
        if arg is None:
            return len(group)
        vals = [v for v in (self.ev(arg, r) for r in group) if v is not None]
        if e[4]:
            seen = set()
            uniq = []
            for v in vals:
                k = group_key(v)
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
                n = to_num(v)
                if n is None:
                    raise QueryError(f"{func} over non-numeric value {v!r}")
                total += n
            return total if func == "SUM" else average(total, len(vals))
        key = functools.cmp_to_key(compare)
        return min(vals, key=key) if func == "MIN" else max(vals, key=key)

    # ---- execution
    def run(self):
        q = self.q
        if q["from"] is None:
            self.bindings = []
            rows = [()]
        else:
            b0, rows0 = self.load(q["from"])
            self.bindings = [b0]
            rows = [(r,) for r in rows0]
        for kind, tref, cond in q["joins"]:
            b, rrows = self.load(tref)
            self.bindings.append(b)
            rows = self.join(rows, rrows, kind, self.compile(cond, False))

        if q["where"] is not None:
            w = self.compile(q["where"], False)
            rows = [r for r in rows if self.ev(w, r) is True]

        out_names, sel, aggs, wins = [], [], [], []
        self.wins = wins
        for e, alias, text in q["select"]:
            if e[0] == "star":
                bis = range(len(self.bindings)) if e[1] is None else [self.binding_for(e[1])]
                for bi in bis:
                    for ci, h in enumerate(self.bindings[bi].header):
                        sel.append(("ref", bi, ci))
                        out_names.append(h)
                continue
            sel.append(self.compile(e, True, aggs, wins))
            if alias is not None:
                out_names.append(alias)
            elif e[0] == "col":
                out_names.append(e[2])
            elif e[0] == "agg":
                out_names.append(e[3])
            else:
                out_names.append(text)

        group_refs = []
        for g in q["group"]:
            if g[0] != "col":
                raise QueryError("GROUP BY only supports column references")
            try:
                bi, ci = self.resolve_col(g[1], g[2])
                group_refs.append(("ref", bi, ci))
            except UnknownRef:
                # allow grouping by a select-list alias of a plain column
                if g[1] is None and g[2] in out_names and sel[out_names.index(g[2])][0] == "ref":
                    group_refs.append(sel[out_names.index(g[2])])
                else:
                    g = self.compile(g, False)
                    if g[0] != "ref":
                        raise QueryError("GROUP BY cannot reference outer query columns")
                    group_refs.append(g)

        having = self.compile(q["having"], True, aggs) if q["having"] is not None else None

        order = []
        for e, desc in q["order"]:
            if e[0] == "col" and e[1] is None:
                idx = [i for i, nm in enumerate(out_names) if nm == e[2]]
                if not idx:
                    idx = [i for i, nm in enumerate(out_names) if nm.lower() == e[2].lower()]
                if idx:
                    order.append((("out", idx[0]), desc))
                    continue
            if e[0] == "lit" and isinstance(e[1], int):
                if not 1 <= e[1] <= len(sel):
                    raise QueryError(f"ORDER BY position {e[1]} is out of range")
                order.append((("out", e[1] - 1), desc))
                continue
            order.append((self.compile(e, True, aggs, wins), desc))

        aggregated = bool(group_refs) or bool(aggs) or having is not None
        results = []
        if aggregated:
            gset = {(r[1], r[2]) for r in group_refs}
            self.check_grouped(sel, gset)
            if having is not None:
                self.check_grouped([having], gset)
            self.check_grouped([o for o, _ in order if o[0] != "out"], gset)
            if group_refs:
                groups = {}
                for r in rows:
                    key = tuple(group_key(self.ev(g, r)) for g in group_refs)
                    groups.setdefault(key, []).append(r)
                glist = list(groups.values())
            else:
                glist = [rows]
            contexts = []
            for grp in glist:
                rep = grp[0] if grp else None
                if having is not None and self.ev(having, rep, grp) is not True:
                    continue
                contexts.append((rep, grp))
        else:
            contexts = [(r, None) for r in rows]

        win_vals = self.compute_windows(wins, contexts)
        for i, (rep, grp) in enumerate(contexts):
            self.win_row = win_vals[i]
            vals = [self.ev(s, rep, grp) for s in sel]
            keys = [vals[o[1]] if o[0] == "out" else self.ev(o, rep, grp) for o, _ in order]
            results.append((vals, keys))

        if q["distinct"]:
            seen, uniq = set(), []
            for vals, keys in results:
                k = tuple(group_key(v) for v in vals)
                if k not in seen:
                    seen.add(k)
                    uniq.append((vals, keys))
            results = uniq

        if order:
            descs = [d for _, d in order]

            def cmp_rows(x, y):
                for a, b, d in zip(x[1], y[1], descs):
                    if a is None and b is None:
                        c = 0
                    elif a is None:
                        c = -1  # NULLs sort first ascending, last descending
                    elif b is None:
                        c = 1
                    else:
                        c = compare(a, b)
                    if c:
                        return -c if d else c
                return 0

            results.sort(key=functools.cmp_to_key(cmp_rows))

        results = results[q["offset"] or 0:]
        if q["limit"] is not None:
            results = results[: q["limit"]]
        return out_names, [v for v, _ in results]

    def check_grouped(self, exprs, gset):
        def walk(e):
            k = e[0]
            if k == "ref":
                if (e[1], e[2]) not in gset:
                    b = self.bindings[e[1]]
                    raise QueryError(
                        f"Column '{b.alias or b.table}.{b.header[e[2]]}' must appear in the "
                        "GROUP BY clause or be used in an aggregate function")
            elif k == "cmp":
                walk(e[2])
                walk(e[3])
            elif k in ("like", "and", "or"):
                walk(e[1])
                walk(e[2])
            elif k in ("isnull", "not", "neg", "insub"):
                walk(e[1])
            elif k == "arith":
                walk(e[2])
                walk(e[3])
            elif k == "inlist":
                walk(e[1])
                for x in e[2]:
                    walk(x)
            elif k == "win":
                spec = self.wins[e[1]]
                if spec["arg"] is not None:
                    walk(spec["arg"])
                for p in spec["partition"]:
                    walk(p)
                for o, _ in spec["order"]:
                    walk(o)

        for e in exprs:
            walk(e)

    # ---- window functions
    def compute_windows(self, wins, contexts):
        """Return, for each context, the list of window-function values."""
        n = len(contexts)
        out = [[None] * len(wins) for _ in range(n)]
        current = list(range(n))  # row order carried over between windows (stable)
        for wi, spec in enumerate(wins):
            pkeys = [tuple(group_key(self.ev(p, *contexts[i])) for p in spec["partition"])
                     for i in range(n)] if spec["partition"] else None
            okeys = [[self.ev(o, *contexts[i]) for o, _ in spec["order"]] for i in range(n)]
            descs = [d for _, d in spec["order"]]

            def cmp_keys(x, y):
                for a, b, d in zip(okeys[x], okeys[y], descs):
                    if a is None and b is None:
                        continue
                    if a is None:
                        return 1  # NULLs last regardless of direction
                    if b is None:
                        return -1
                    c = compare(a, b)
                    if c:
                        return -c if d else c
                return 0

            parts = {}
            for i in current:
                parts.setdefault(pkeys[i] if pkeys else (), []).append(i)
            new_order = []
            for members in parts.values():
                if descs:
                    members.sort(key=functools.cmp_to_key(cmp_keys))
                new_order.extend(members)
                vals = self.window_partition(spec, members, contexts, cmp_keys, okeys)
                for i, v in zip(members, vals):
                    out[i][wi] = v
            current = new_order
        return out

    def window_partition(self, spec, members, contexts, cmp_keys, okeys):
        m = len(members)
        func = spec["func"]
        # peer groups: [start, end) of each row's peers
        peer_start = [0] * m
        peer_end = [m] * m
        if spec["order"]:
            s = 0
            for j in range(1, m + 1):
                if j == m or cmp_keys(members[j - 1], members[j]) != 0:
                    for t in range(s, j):
                        peer_start[t], peer_end[t] = s, j
                    s = j
        if func == "ROW_NUMBER":
            return list(range(1, m + 1))
        if func == "RANK":
            return [peer_start[j] + 1 for j in range(m)]
        if func == "DENSE_RANK":
            res, d = [], 0
            for j in range(m):
                if j == 0 or peer_start[j] == j:
                    d += 1
                res.append(d)
            return res

        mode, lo, hi = spec["frame"]
        bounds = [self.frame_bounds(mode, lo, hi, j, m, peer_start, peer_end, members, okeys,
                                    bool(spec["order"]) and spec["order"][0][1])
                  for j in range(m)]
        arg = spec["arg"]
        if arg is None:
            vals = [1] * m  # COUNT(*): every row counts
        else:
            vals = [self.ev(arg, *contexts[i]) for i in members]

        if func in ("COUNT", "SUM", "AVG"):
            cnt = [0] * (m + 1)
            tot = [0] * (m + 1)
            for j, v in enumerate(vals):
                cnt[j + 1] = cnt[j] + (v is not None)
                if func != "COUNT" and v is not None:
                    num = to_num(v)
                    if num is None:
                        raise QueryError(f"{func} over non-numeric value {v!r}")
                    tot[j + 1] = tot[j] + num
                else:
                    tot[j + 1] = tot[j]
            res = []
            for a, b in bounds:
                if b <= a:
                    res.append(0 if func == "COUNT" else None)
                    continue
                c = cnt[b] - cnt[a]
                if func == "COUNT":
                    res.append(c)
                elif c == 0:
                    res.append(None)
                elif func == "SUM":
                    res.append(tot[b] - tot[a])
                else:
                    res.append(average(tot[b] - tot[a], c))
            return res

        # MIN / MAX
        pick_min = func == "MIN"

        def better(a, b):
            if a is None:
                return b
            if b is None:
                return a
            c = compare(a, b)
            return (a if c <= 0 else b) if pick_min else (a if c >= 0 else b)

        res = []
        prefix = None
        if all(a == 0 for a, _ in bounds):
            prefix = [None] * (m + 1)
            for j, v in enumerate(vals):
                prefix[j + 1] = better(prefix[j], v)
        for a, b in bounds:
            if b <= a:
                res.append(None)
            elif prefix is not None:
                res.append(prefix[b])
            else:
                acc = None
                for v in vals[a:b]:
                    acc = better(acc, v)
                res.append(acc)
        return res

    @staticmethod
    def frame_bounds(mode, lo, hi, j, m, peer_start, peer_end, members, okeys, desc0):
        """Return the half-open [start, end) frame for row position j."""
        def bound(b, is_start):
            kind, off = b
            if kind == "up":
                return 0
            if kind == "uf":
                return m
            if mode == "ROWS":
                if kind == "cur":
                    return j if is_start else j + 1
                pos = j - off if kind == "p" else j + off
                if not is_start:
                    pos += 1
                return min(max(pos, 0), m)
            # RANGE
            if kind == "cur":
                return peer_start[j] if is_start else peer_end[j]
            return range_offset_bound(kind, off, is_start)

        def range_offset_bound(kind, off, is_start):
            cur = okeys[members[j]][0]
            if cur is None:
                return peer_start[j] if is_start else peer_end[j]
            cur = to_num(cur)
            if cur is None:
                raise WindowError("FRAME_ERROR", "RANGE offsets require a numeric ORDER BY column")
            sign = -1 if desc0 else 1
            target = cur - sign * off if kind == "p" else cur + sign * off

            def in_frame(v):
                v = to_num(v)
                if v is None:
                    return False
                return (sign * (v - target) >= 0) if is_start else (sign * (v - target) <= 0)

            if is_start:
                for t in range(m):
                    v = okeys[members[t]][0]
                    if v is not None and in_frame(v):
                        return t
                return m
            end = 0
            for t in range(m):
                v = okeys[members[t]][0]
                if v is not None and in_frame(v):
                    end = t + 1
            return end

        return bound(lo, True), bound(hi, False)

    def join(self, left_rows, right_rows, kind, cond):
        right_idx = len(self.bindings) - 1
        null_left = (None,) * right_idx
        matched_right = set()
        out = []
        eq = self.equi_keys(cond, right_idx)
        if eq is not None:
            lexpr, rexpr = eq
            table = {}
            for j, rr in enumerate(right_rows):
                v = self.ev(rexpr, null_left + (rr,))
                if v is not None:
                    table.setdefault(group_key(v), []).append(j)
            for lr in left_rows:
                v = self.ev(lexpr, lr + (None,))
                hits = table.get(group_key(v), ()) if v is not None else ()
                for j in hits:
                    out.append(lr + (right_rows[j],))
                    matched_right.add(j)
                if not hits and kind in ("LEFT", "FULL"):
                    out.append(lr + (None,))
        else:
            for lr in left_rows:
                hit = False
                for j, rr in enumerate(right_rows):
                    full = lr + (rr,)
                    if self.ev(cond, full) is True:
                        out.append(full)
                        matched_right.add(j)
                        hit = True
                if not hit and kind in ("LEFT", "FULL"):
                    out.append(lr + (None,))
        if kind in ("RIGHT", "FULL"):
            for j, rr in enumerate(right_rows):
                if j not in matched_right:
                    out.append(null_left + (rr,))
        return out

    @staticmethod
    def equi_keys(cond, right_idx):
        if cond[0] != "cmp" or cond[1] != "=":
            return None
        a, b = cond[2], cond[3]
        if a[0] != "ref" or b[0] != "ref":
            return None
        if a[1] < right_idx and b[1] == right_idx:
            return a, b
        if b[1] < right_idx and a[1] == right_idx:
            return b, a
        return None


# --------------------------------------------------------------------------- output


def md_escape(s):
    return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ")


def to_markdown(header, rows):
    h = [md_escape(str(x)) for x in header]
    body = [[md_escape(fmt_value(v)) for v in r] for r in rows]
    widths = [max(3, len(c)) for c in h]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(c.ljust(w) for c, w in zip(h, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(w) for c, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        for r in rows:
            w.writerow([fmt_value(v) for v in r])


# --------------------------------------------------------------------------- main


def read_sql_arg(arg):
    try:
        if os.path.isfile(arg):
            with open(arg, encoding="utf-8-sig") as f:
                return f.read()
    except (OSError, ValueError):
        pass
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a folder of CSV/TSV/JSON/JSONL/Parquet files (optionally .gz/.bz2).")
    ap.add_argument("--data", required=True, help="Directory containing CSV files (may be nested)")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result as CSV")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB (lexicographic order) into table TABLE; repeatable")
    args = ap.parse_args(argv)

    try:
        if not os.path.isdir(args.data):
            raise QueryError(f"Data directory not found: {args.data}")
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        sharded = {}
        for spec in args.sharded:
            name, pattern = parse_sharded(spec)
            if name in sharded:
                raise QueryError(f"Table {name!r} given more than once via --sharded")
            sharded[name] = sharded_files(name, pattern)
        query = Parser(sql).parse()
        header, rows, _ = run_query(Context(args.data, sharded), query, {})
    except (QueryError, OSError, csv.Error, UnicodeDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return getattr(e, "code", 1)

    print(to_markdown(header, rows))
    if args.out:
        try:
            write_csv(args.out, header, rows)
        except OSError as e:
            print(f"Error writing output: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
