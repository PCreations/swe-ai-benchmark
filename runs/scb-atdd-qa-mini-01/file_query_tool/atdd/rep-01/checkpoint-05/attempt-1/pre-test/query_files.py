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


# ---------------------------------------------------------------- tokenizer
KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC",
    "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS", "CROSS",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<punct>[(),.*;])
""", re.VERBOSE)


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
        self.resolved = None  # (table_index, column_name)

    def label(self):
        return self.parts[-1]


class Lit:
    def __init__(self, value):
        self.value = value


class Agg:
    def __init__(self, func, arg, text):
        self.func, self.arg, self.text = func, arg, text  # arg None => *


class Window:
    """func(arg) OVER (PARTITION BY ... ORDER BY ... frame)."""

    def __init__(self, func, arg, text, partition, order, frame):
        self.func, self.arg, self.text = func, arg, text  # arg None => * / no arg
        self.partition = partition  # list of exprs
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, (kind, n), (kind, n))
        self.values = None


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Not:
    def __init__(self, expr):
        self.expr = expr


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class AliasRef:
    """Reference to a SELECT output column by alias (ORDER BY / HAVING)."""

    def __init__(self, index):
        self.index = index


# ---------------------------------------------------------------- parser
class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    def peek(self, off=0):
        return self.toks[self.i + off]

    def next(self):
        t = self.toks[self.i]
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

    def expect_punct(self, p):
        if not self.is_punct(p):
            raise QueryError(f"Expected {p!r} but found {self.peek().text or 'end of query'!r}")
        self.i += 1

    def ident(self):
        t = self.next()
        if t.kind != "id":
            raise QueryError(f"Expected identifier but found {t.text or 'end of query'!r}")
        return t.value

    def parse(self):
        q = {}
        self.expect_kw("SELECT")
        q["distinct"] = self.accept_kw("DISTINCT")
        items = [self.select_item()]
        while self.is_punct(","):
            self.i += 1
            items.append(self.select_item())
        q["select"] = items
        self.expect_kw("FROM")
        q["from"] = self.table_ref()
        q["joins"] = []
        while True:
            kind = None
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
            tref = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q["joins"].append((kind, tref, cond))
        q["where"] = self.bool_expr() if self.accept_kw("WHERE") else None
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.column_ref())
            while self.is_punct(","):
                self.i += 1
                q["group"].append(self.column_ref())
        q["having"] = self.bool_expr() if self.accept_kw("HAVING") else None
        q["order"] = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                e = self.operand()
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
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self.peek().text!r}")
        return q

    def nonneg_int(self):
        t = self.next()
        if t.kind != "num" or not isinstance(t.value, int):
            raise QueryError("LIMIT/OFFSET requires a non-negative integer")
        return t.value

    def table_ref(self):
        parts = [self.ident()]
        while self.is_punct("."):
            self.i += 1
            parts.append(self.ident())
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind == "id":
            alias = self.ident()
        return (".".join(parts), alias)

    def select_item(self):
        if self.is_punct("*"):
            self.i += 1
            return (Star(), None)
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
            return (Star(".".join(parts)), None)
        e = self.operand()
        alias = None
        if self.accept_kw("AS"):
            t = self.next()
            if t.kind not in ("id", "str"):
                raise QueryError("Expected alias after AS")
            alias = t.value
        elif self.peek().kind == "id":
            alias = self.ident()
        return (e, alias)

    def column_ref(self):
        parts = [self.ident()]
        while self.is_punct("."):
            self.i += 1
            parts.append(self.ident())
        return Col(parts)

    def operand(self):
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
        if t.kind == "op" and t.value == "-" :
            raise QueryError("Unsupported operator '-'")
        if t.kind == "id" and t.value.upper() in RANKING and self.is_punct("(", off=1):
            func = t.value.upper()
            self.i += 2
            self.expect_punct(")")
            if not self._is_word("OVER"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
            return self.window_spec(func, None, f"{func}()")
        if t.kind == "id" and t.value.upper() in AGGREGATES and self.is_punct("(", off=1):
            func = t.value.upper()
            self.i += 2
            start = self.i
            if self.is_punct("*"):
                if func != "COUNT":
                    raise QueryError(f"{func}(*) is not supported")
                self.i += 1
                arg = None
            else:
                arg = self.operand()
            text = f"{func}({self.span_text(start, self.i)})"
            self.expect_punct(")")
            if self._is_word("OVER"):
                if contains_window(arg):
                    raise WindowError("NESTED_WINDOW_ERROR",
                                      "window functions cannot be nested inside window functions")
                return self.window_spec(func, arg, text)
            if contains_window(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be used inside aggregate functions")
            if not isinstance(arg, (Col, type(None))):
                raise QueryError(f"Unsupported aggregate argument in {text}")
            return Agg(func, arg, text)
        if t.kind == "id":
            return self.column_ref()
        raise QueryError(f"Unexpected token {t.text or 'end of query'!r}")

    def span_text(self, a, b):
        out = ""
        for t in self.toks[a:b]:
            if out and not (t.kind == "punct" and t.value in ".),") and not out.endswith(("(", ".")):
                out += " "
            out += t.text
        return out

    def _is_word(self, w, off=0):
        t = self.peek(off)
        return t.kind in ("id", "kw") and t.text.upper() == w

    def _accept_word(self, w):
        if self._is_word(w):
            self.i += 1
            return True
        return False

    def window_spec(self, func, arg, text):
        start = self.i
        self.i += 1  # OVER
        if not self.is_punct("("):
            raise WindowError("INVALID_WINDOW_SPEC", "expected '(' after OVER")
        self.i += 1
        partition, order, frame = [], [], None

        def win_operand():
            e = self.operand()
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
        return Window(func, arg, text, partition, order, frame)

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

    @staticmethod
    def _is_in_word(t):
        # IN is recognised contextually (unquoted identifier) so that a column
        # literally named "in" can still be referenced elsewhere.
        return t.kind == "id" and t.text.upper() == "IN"

    def _in_list(self, left):
        """Parse '(v1, v2, ...)' after IN; desugar into an OR of equalities."""
        self.expect_punct("(")
        items = [self.operand()]
        while self.is_punct(","):
            self.i += 1
            items.append(self.operand())
        self.expect_punct(")")
        expr = BinOp("=", left, items[0])
        for it in items[1:]:
            expr = BinOp("OR", expr, BinOp("=", left, it))
        return expr

    def bool_expr(self):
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
        return self.predicate()

    def predicate(self):
        if self.is_punct("("):
            self.i += 1
            e = self.bool_expr()
            self.expect_punct(")")
            return e
        left = self.operand()
        t = self.peek()
        if t.kind == "op":
            self.i += 1
            return BinOp(t.value, left, self.operand())
        if self._is_in_word(t):
            self.i += 1
            return self._in_list(left)
        if self.is_kw("NOT") and self._is_in_word(self.peek(1)):
            self.i += 2
            return Not(self._in_list(left))
        if self.is_kw("NOT") and self.is_kw("LIKE", off=1):
            self.i += 2
            return Not(BinOp("LIKE", left, self.operand()))
        if self.accept_kw("LIKE"):
            return BinOp("LIKE", left, self.operand())
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        raise QueryError(f"Expected comparison operator but found {t.text or 'end of query'!r}")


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
            rows.append([None if v == "" else v for v in rec[: len(header)]])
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

    def resolve(self, col):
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
            raise QueryError(f"Unknown table or alias: {'.'.join(parts[:-1])}")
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


def window_children(e):
    out = [] if e.arg is None else [e.arg]
    out.extend(e.partition)
    out.extend(x for x, _ in e.order)
    return out


def contains_window(e):
    if isinstance(e, Window):
        return True
    if isinstance(e, Agg):
        return contains_window(e.arg)
    if isinstance(e, BinOp):
        return contains_window(e.left) or contains_window(e.right)
    if isinstance(e, (Not, IsNull)):
        return contains_window(e.expr)
    return False


def collect_windows(e, out):
    if isinstance(e, Window):
        out.append(e)
    elif isinstance(e, BinOp):
        collect_windows(e.left, out)
        collect_windows(e.right, out)
    elif isinstance(e, (Not, IsNull)):
        collect_windows(e.expr, out)
    return out


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, Window):
        return any(contains_agg(c) for c in window_children(e))
    if isinstance(e, BinOp):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, Not):
        return contains_agg(e.expr)
    if isinstance(e, IsNull):
        return contains_agg(e.expr)
    return False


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


class Evaluator:
    """ctx is either a row (list of per-table lists) or a group (list of rows)."""

    def __init__(self, grouped, outputs=None):
        self.grouped = grouped
        self.outputs = outputs
        self.index = 0

    def ev(self, e, ctx):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            ti, ci = e.resolved
            row = ctx[0] if self.grouped else ctx
            if self.grouped and not ctx:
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
            return compare(e.op, self.ev(e.left, ctx), self.ev(e.right, ctx))
        if isinstance(e, Not):
            v = self.ev(e.expr, ctx)
            return None if v is None else not v
        if isinstance(e, IsNull):
            v = self.ev(e.expr, ctx) is None
            return not v if e.negate else v
        raise QueryError("Unsupported expression")

    def agg(self, e, rows):
        if e.arg is None:
            return len(rows)
        ti, ci = e.arg.resolved
        vals = []
        for r in rows:
            part = r[ti]
            v = None if part is None else part[ci]
            if v is not None:
                vals.append(v)
        return agg_values(e.func, vals, e.text)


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


# ---------------------------------------------------------------- executor
def execute(sql, data_dir, sharded=None):
    q = Parser(sql).parse()
    tables = load_tables(data_dir)
    shard_tables = parse_sharded(sharded)

    def load(name):
        key = name.lower()
        if key in shard_tables:
            return read_table(shard_tables[key], allow_empty=True)
        path = tables.get(key)
        if path is None:
            raise QueryError(f"Unknown table: {name}")
        return read_table(path)

    schema = Schema()
    name, alias = q["from"]
    header, rows = load(name)
    schema.add(name, alias, header)
    current = [[r] for r in rows]

    for kind, (jname, jalias), cond in q["joins"]:
        jheader, jrows = load(jname)
        schema.add(jname, jalias, jheader)
        resolve_expr(cond, schema, allow_agg=False)
        ev = Evaluator(False)
        ntables = len(schema.tables)
        left_null = [None] * (ntables - 1)
        result = []
        right_matched = [False] * len(jrows)
        for lrow in current:
            matched = False
            for ri, rrow in enumerate(jrows):
                combined = lrow + [rrow]
                if ev.ev(cond, combined) is True:
                    result.append(combined)
                    matched = True
                    right_matched[ri] = True
            if not matched and kind in ("LEFT", "FULL"):
                result.append(lrow + [None])
        if kind in ("RIGHT", "FULL"):
            if kind == "RIGHT":
                # keep right-join output order: matched rows then unmatched rights
                pass
            for ri, rrow in enumerate(jrows):
                if not right_matched[ri]:
                    result.append(left_null + [rrow])
        current = result

    # expand select list
    select = []  # list of (expr, label)
    for e, al in q["select"]:
        if isinstance(e, Star):
            matched_any = False
            for ti, (quals, hdr) in enumerate(schema.tables):
                if e.qualifier is not None and e.qualifier.lower() not in quals:
                    continue
                matched_any = True
                for ci, h in enumerate(hdr):
                    c = Col([h])
                    c.resolved = (ti, ci)
                    select.append((c, h))
            if not matched_any:
                raise QueryError(f"Unknown table or alias: {e.qualifier}")
        else:
            resolve_expr(e, schema, allow_agg=True)
            label = al if al is not None else (e.text if isinstance(e, (Agg, Window)) else
                                               e.label() if isinstance(e, Col) else
                                               fmt_value(e.value) if isinstance(e, Lit) else "expr")
            select.append((e, label))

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
        resolve_expr(q["where"], schema, allow_agg=False)
        ev = Evaluator(False)
        current = [r for r in current if ev.ev(q["where"], r) is True]

    for g in q["group"]:
        r = schema.resolve(g)
        if r is None:
            raise QueryError(f"Unknown column: {'.'.join(g.parts)}")
        g.resolved = r

    if q["having"] is not None:
        resolve_expr(q["having"], schema, allow_agg=True, alias_map=alias_map)

    order = []
    for e, desc in q["order"]:
        if isinstance(e, Col) and len(e.parts) == 1 and e.parts[0].lower() in alias_map:
            order.append((AliasRef(alias_map[e.parts[0].lower()]), desc))
        elif isinstance(e, Lit) and isinstance(e.value, int):
            if not 1 <= e.value <= len(select):
                raise QueryError(f"ORDER BY position out of range: {e.value}")
            order.append((AliasRef(e.value - 1), desc))
        else:
            resolve_expr(e, schema, allow_agg=True)
            order.append((e, desc))

    grouped = bool(q["group"]) or any(contains_agg(e) for e, _ in select) \
        or (q["having"] is not None) or any(contains_agg(e) for e, _ in order)

    if grouped:
        keys = {g.resolved for g in q["group"]}

        def check(e):
            if isinstance(e, Col):
                if e.resolved not in keys:
                    raise QueryError(
                        f"Column {'.'.join(e.parts)} must appear in GROUP BY or be used in an aggregate")
            elif isinstance(e, BinOp):
                check(e.left)
                check(e.right)
            elif isinstance(e, (Not, IsNull)):
                check(e.expr)
            elif isinstance(e, Window):
                for c in window_children(e):
                    check(c)

        for e, _ in select:
            check(e)
        if q["having"] is not None:
            check(q["having"])
        for e, _ in order:
            check(e)
        groups = {}
        gorder = []
        for r in current:
            k = tuple(
                (None if r[ti] is None else r[ti][ci]) for ti, ci in (g.resolved for g in q["group"]))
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

    ev = Evaluator(grouped)
    if q["having"] is not None:
        kept = []
        for ctx in contexts:
            ev.outputs = [ev.ev(e, ctx) for e, _ in select]
            if ev.ev(q["having"], ctx) is True:
                kept.append(ctx)
        contexts = kept

    windows = []
    for e, _ in select:
        collect_windows(e, windows)
    for e, _ in order:
        collect_windows(e, windows)
    # Windows are evaluated in order of appearance; each one stably re-sorts
    # the rows produced by the previous one (rows of a window without ORDER BY
    # are thus processed in the order left by earlier windows).
    cur = list(range(len(contexts)))
    for w in windows:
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
            k = tuple(sort_key(v) for v in r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        out_rows = uniq

    off = q["offset"] or 0
    out_rows = out_rows[off:]
    if q["limit"] is not None:
        out_rows = out_rows[: q["limit"]]
    return [label for _, label in select], out_rows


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


def resolve_expr(e, schema, allow_agg, alias_map=None):
    if isinstance(e, Col):
        r = schema.resolve(e)
        if r is None:
            raise QueryError(f"Unknown column: {'.'.join(e.parts)}")
        e.resolved = r
    elif isinstance(e, Agg):
        if not allow_agg:
            raise QueryError("Aggregates are not allowed here")
        if e.arg is not None:
            resolve_expr(e.arg, schema, False)
    elif isinstance(e, Window):
        for c in window_children(e):
            resolve_expr(c, schema, allow_agg)
    elif isinstance(e, BinOp):
        for side in ("left", "right"):
            sub = getattr(e, side)
            if (alias_map is not None and isinstance(sub, Col) and len(sub.parts) == 1
                    and schema.resolve(sub) is None and sub.parts[0].lower() in alias_map):
                setattr(e, side, AliasRef(alias_map[sub.parts[0].lower()]))
            else:
                resolve_expr(sub, schema, allow_agg, alias_map)
    elif isinstance(e, (Not, IsNull)):
        resolve_expr(e.expr, schema, allow_agg, alias_map)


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
