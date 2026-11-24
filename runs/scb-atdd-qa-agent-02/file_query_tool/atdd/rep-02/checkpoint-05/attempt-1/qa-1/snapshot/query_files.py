#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, JSON, JSONL, Parquet; optionally gzip/bz2 compressed)."""
import argparse
import glob
import bz2
import csv
import gzip
import io
import json
import math
import os
import re
import sys


class QueryError(Exception):
    code = 1
    kind = None


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3)."""
    code = 3

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4)."""
    code = 4

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5)."""
    code = 5

    def __init__(self, kind, msg):
        super().__init__(msg)
        self.kind = kind


# ---------------------------------------------------------------- loading

def parse_value(text):
    if text is None or text == "":
        return None
    s = text.strip()
    if re.fullmatch(r"[+-]?\d+", s):
        try:
            return int(s)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?", s):
        try:
            return float(s)
        except ValueError:
            pass
    return text


FORMATS = {".csv": "csv", ".tsv": "tsv", ".parquet": "parquet", ".json": "json", ".jsonl": "jsonl"}
COMPRESSIONS = {".gz": "gz", ".bz2": "bz2"}


def classify(filename):
    """Return (stem, format, compression) or None if the file is not a table."""
    low = filename.lower()
    comp = None
    for ext, c in COMPRESSIONS.items():
        if low.endswith(ext):
            comp = c
            filename, low = filename[: -len(ext)], low[: -len(ext)]
            break
    for ext, fmt_ in FORMATS.items():
        if low.endswith(ext) and len(filename) > len(ext):
            return filename[: -len(ext)], fmt_, comp
    return None


def read_bytes(path, comp):
    try:
        if comp == "gz":
            with gzip.open(path, "rb") as fh:
                return fh.read()
        if comp == "bz2":
            with bz2.open(path, "rb") as fh:
                return fh.read()
        with open(path, "rb") as fh:
            return fh.read()
    except (OSError, EOFError, ValueError) as e:
        raise QueryError(f"cannot read {path}: {e}")


def decode_text(data, path):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise QueryError(f"cannot decode {path}: {e}")


def native_value(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if math.isnan(v) else v
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return str(v)


def parse_cell(text):
    """A delimited-file cell: empty or a bare NULL marker is a null value."""
    if text is not None and text.strip() == "NULL":
        return None
    return parse_value(text)


def load_delimited(text, path, delim):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = next(reader, None)
    if not header or all(h.strip() == "" for h in header):
        raise QueryError(f"invalid file (no header): {path}")
    columns = [h.strip() for h in header]
    rows = []
    for rec in reader:
        if not rec or all(v == "" for v in rec) and len(rec) <= 1:
            continue
        rec = list(rec) + [""] * (len(columns) - len(rec))
        rows.append({c: parse_cell(rec[i]) for i, c in enumerate(columns)})
    return columns, rows


def records_to_table(records, path):
    columns = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError(f"unsupported JSON structure in {path}")
        for k in r:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [{c: native_value(r.get(c)) for c in columns} for r in records]
    return columns, rows


def load_jsonl(text, path):
    records = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise QueryError(f"invalid JSON on line {i} of {path}: {e}")
    return records_to_table(records, path)


def load_json(text, path):
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return load_jsonl(text, path)
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        if obj and all(isinstance(v, list) for v in obj.values()):
            columns = list(obj)
            n = max(len(v) for v in obj.values())
            rows = []
            for i in range(n):
                rows.append({c: native_value(obj[c][i] if i < len(obj[c]) else None)
                             for c in columns})
            return columns, rows
        if obj and all(isinstance(v, dict) for v in obj.values()):
            # pandas "columns" orientation: {col: {index: value}}
            columns = list(obj)
            index = []
            seen = set()
            for v in obj.values():
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            rows = [{c: native_value(obj[c].get(k)) for c in columns} for k in index]
            return columns, rows
        if not obj:
            return [], []
        return records_to_table([obj], path)
    raise QueryError(f"unsupported JSON structure in {path}")


def load_parquet(data, path):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("reading parquet files requires the 'pyarrow' package")
    try:
        table = pq.read_table(pa.BufferReader(data), use_threads=False)
    except Exception as e:
        raise QueryError(f"cannot read parquet file {path}: {e}")
    columns = list(table.column_names)
    cols = [table.column(c).to_pylist() for c in columns]
    rows = [{c: native_value(cols[j][i]) for j, c in enumerate(columns)}
            for i in range(table.num_rows)]
    return columns, rows


def load_file(path, fmt_, comp):
    """Return (columns, rows), or None for an empty (0-byte/blank) file."""
    data = read_bytes(path, comp)
    if not data.strip():
        return None
    if fmt_ == "parquet":
        return load_parquet(data, path)
    text = decode_text(data, path)
    if fmt_ == "csv":
        return load_delimited(text, path, ",")
    if fmt_ == "tsv":
        return load_delimited(text, path, "\t")
    if fmt_ == "jsonl":
        return load_jsonl(text, path)
    return load_json(text, path)


class Table:
    def __init__(self, name):
        self.name = name
        self.parts = []  # (path, format, compression)
        self._loaded = False
        self.columns = []
        self.rows = []
        self.allow_empty = False

    def add(self, path, fmt_, comp):
        self.parts.append((path, fmt_, comp))

    def load(self):
        if self._loaded:
            return
        columns, rows = None, []
        first = None
        for path, fmt_, comp in self.parts:
            loaded = load_file(path, fmt_, comp)
            if loaded is None:
                # empty file: contributes no rows and no schema
                continue
            cols, part_rows = loaded
            if columns is None:
                columns, first = cols, path
            elif len(cols) != len(columns) or set(cols) != set(columns):
                raise QueryError(
                    f"table '{self.name}': columns of {path} {cols} do not match "
                    f"columns of {first} {columns}"
                )
            rows.extend(part_rows)
        if not columns and not (self.allow_empty and columns is None):
            raise QueryError(f"table '{self.name}' has no columns")
        self.columns = columns or []
        self.rows = rows
        self._loaded = True


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError(f"data directory not found: {data_dir}")
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for f in sorted(files):
            info = classify(f)
            if info is None:
                continue
            stem, fmt_, comp = info
            full = os.path.join(root, f)
            rel = os.path.relpath(os.path.join(root, stem), data_dir)
            name = ".".join(p.replace(".", "_") for p in rel.split(os.sep))
            tables.setdefault(name, Table(name)).add(full, fmt_, comp)
    # check that same-name files share exactly the same columns
    for t in tables.values():
        if len(t.parts) > 1:
            t.load()
    return tables


def parse_sharded_spec(spec):
    name, sep, pattern = spec.partition("=")
    name, pattern = name.strip(), pattern.strip()
    if not sep or not name or not pattern:
        raise QueryError(f"invalid --sharded value '{spec}', expected <table>=<glob>")
    return name, pattern


def sharded_table(name, pattern):
    """Build a table from all supported files matching the glob, in path order."""
    t = Table(name)
    t.allow_empty = True
    paths = sorted(p for p in glob.glob(pattern, recursive=True) if os.path.isfile(p))
    for path in paths:
        info = classify(os.path.basename(path))
        if info is None:
            continue
        _, fmt_, comp = info
        t.add(path, fmt_, comp)
    return t


# ---------------------------------------------------------------- tokenizer

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*|/\*.*?\*/)
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\])
  | (?P<num>\d+(?:\.\d+)?(?![A-Za-z_]))
  | (?P<id>[A-Za-z_0-9]+)
  | (?P<op><=|>=|!=|<>|=|<|>)
  | (?P<p>[(),.*;+\-/%])
    """,
    re.VERBOSE | re.DOTALL,
)

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "LIMIT", "OFFSET",
    "AND", "OR", "NOT", "LIKE", "IN", "ASC", "DESC", "IS", "NULL", "CROSS", "UNION",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
INF = float("inf")


class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind, self.value, self.start, self.end = kind, value, start, end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group()
        if kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qid":
            inner = text[1:-1]
            if text[0] == '"':
                inner = inner.replace('""', '"')
            toks.append(Tok("qid", inner, m.start(), m.end()))
        elif kind == "num":
            v = float(text) if "." in text else int(text)
            toks.append(Tok("num", v, m.start(), m.end()))
        elif kind == "id":
            if text.upper() in KEYWORDS:
                toks.append(Tok("kw", text.upper(), m.start(), m.end()))
            else:
                toks.append(Tok("id", text, m.start(), m.end()))
        elif kind == "op":
            toks.append(Tok("op", "!=" if text == "<>" else text, m.start(), m.end()))
        elif kind == "p":
            toks.append(Tok("p", text, m.start(), m.end()))
        pos = m.end()
    while toks and toks[-1].kind == "p" and toks[-1].value == ";":
        toks.pop()
    toks.append(Tok("eof", None, len(sql), len(sql)))
    return toks


# ---------------------------------------------------------------- parser
# Expressions are tuples:
#   ('col', qualifier|None, name)   ('lit', value)   ('agg', FN, arg|None)
#   ('cmp', op, l, r)  ('and', l, r)  ('or', l, r)  ('not', e)
#   ('like', e, pattern_expr, negated)  ('isnull', e, negated)  ('neg', e)


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def advance(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *names):
        return self.cur.kind == "kw" and self.cur.value in names

    def is_p(self, v):
        return self.cur.kind == "p" and self.cur.value == v

    def accept_kw(self, name):
        if self.is_kw(name):
            return self.advance()
        return None

    def expect_kw(self, name):
        if not self.is_kw(name):
            raise QueryError(f"expected {name} near {self._near()}")
        return self.advance()

    def expect_p(self, v):
        if not self.is_p(v):
            raise QueryError(f"expected '{v}' near {self._near()}")
        return self.advance()

    def _near(self):
        t = self.cur
        if t.kind == "eof":
            return "end of query"
        return repr(self.sql[t.start:t.start + 20])

    def ident(self):
        t = self.cur
        if t.kind in ("id", "qid"):
            self.advance()
            return t.value
        raise QueryError(f"expected identifier near {self._near()}")

    # -- statement
    def parse(self):
        q = self.query()
        if self.cur.kind != "eof":
            raise QueryError(f"unexpected token near {self._near()}")
        return q

    def peek(self, offset=1):
        return self.toks[min(self.i + offset, len(self.toks) - 1)]

    def starts_query(self, offset=0):
        t = self.peek(offset)
        return (t.kind == "kw" and t.value == "SELECT") or \
            (t.kind == "id" and t.value.upper() == "WITH")

    def query(self):
        """[WITH [RECURSIVE] cte, ...] select [UNION [ALL] select ...]"""
        ctes, recursive = [], False
        if self.cur.kind == "id" and self.cur.value.upper() == "WITH":
            try:
                self.advance()
                if self.is_word("RECURSIVE"):
                    self.advance()
                    recursive = True
                while True:
                    ctes.append(self.cte())
                    if not self.is_p(","):
                        break
                    self.advance()
            except QueryError as e:
                if e.kind:
                    raise
                raise CteError("INVALID_CTE_SYNTAX", str(e))
            if not self.is_kw("SELECT"):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"expected main SELECT after WITH clause near {self._near()}")
        body = self.set_expr()
        return {"ctes": ctes, "recursive": recursive, "body": body}

    def cte(self):
        name = self.ident()
        cols = None
        if self.is_p("("):
            self.advance()
            cols = [self.ident()]
            while self.is_p(","):
                self.advance()
                cols.append(self.ident())
            self.expect_p(")")
        self.expect_kw("AS")
        self.expect_p("(")
        if not self.starts_query():
            raise QueryError(f"expected SELECT in CTE '{name}' near {self._near()}")
        sub = self.query()
        self.expect_p(")")
        return {"name": name, "cols": cols, "query": sub}

    def set_expr(self):
        parts = [self.select_core()]
        ops = []
        while self.accept_kw("UNION"):
            all_ = False
            if self.is_word("ALL"):
                self.advance()
                all_ = True
            ops.append(all_)
            parts.append(self.select_core())
        if len(parts) == 1:
            return ("select", parts[0])
        last = parts[-1]
        tail = (last["order"], last["limit"], last["offset"])
        last["order"], last["limit"], last["offset"] = [], None, None
        return ("union", parts, ops) + tail

    def subquery_in_parens(self):
        self.expect_p("(")
        sub = self.query()
        self.expect_p(")")
        return sub

    def select_core(self):
        q = {}
        self.expect_kw("SELECT")
        q["distinct"] = bool(self.accept_kw("DISTINCT"))
        q["select"] = self.select_list()
        q["from"] = self.table_ref() if self.accept_kw("FROM") else None
        q["joins"] = []
        while self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if self.is_kw("INNER", "LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            tref = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q["joins"].append((kind, tref, cond))
        q["where"] = None
        if self.accept_kw("WHERE"):
            q["where"] = self.bool_expr()
        q["group"] = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q["group"].append(self.operand())
            while self.is_p(","):
                self.advance()
                q["group"].append(self.operand())
        q["having"] = None
        if self.accept_kw("HAVING"):
            q["having"] = self.bool_expr()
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
                if not self.is_p(","):
                    break
                self.advance()
        q["limit"] = None
        q["offset"] = None
        # accept LIMIT/OFFSET in either order
        for _ in range(2):
            if self.accept_kw("LIMIT"):
                if q["limit"] is not None:
                    raise QueryError("duplicate LIMIT")
                q["limit"] = self.nonneg_int("LIMIT")
            elif self.accept_kw("OFFSET"):
                if q["offset"] is not None:
                    raise QueryError("duplicate OFFSET")
                q["offset"] = self.nonneg_int("OFFSET")
        return q

    def nonneg_int(self, what):
        t = self.cur
        if t.kind != "num" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        self.advance()
        return t.value

    def select_list(self):
        items = []
        while True:
            if self.is_p("*"):
                self.advance()
                items.append(("star", None))
            elif (self.cur.kind in ("id", "qid") and self.toks[self.i + 1].kind == "p"
                  and self.toks[self.i + 1].value == "." and self.toks[self.i + 2].kind == "p"
                  and self.toks[self.i + 2].value == "*"):
                q = self.ident()
                self.advance()
                self.advance()
                items.append(("star", q))
            else:
                start = self.cur.start
                e = self.operand()
                end = self.toks[self.i - 1].end
                alias = None
                if self.accept_kw("AS"):
                    alias = self.ident()
                elif self.cur.kind in ("id", "qid"):
                    alias = self.ident()
                if alias is None:
                    alias = e[2] if e[0] == "col" else self.sql[start:end].strip()
                items.append(("expr", e, alias))
            if not self.is_p(","):
                break
            self.advance()
        return items

    def table_ref(self):
        if self.is_p("(") and self.starts_query(1):
            sub = self.subquery_in_parens()
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.cur.kind in ("id", "qid"):
                alias = self.ident()
            return sub, alias
        parts = [self.ident()]
        while self.is_p("."):
            self.advance()
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.cur.kind in ("id", "qid"):
            alias = self.ident()
        return name, alias

    # -- expressions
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
        if self.is_p("(") and not self.starts_query(1):
            # could be parenthesised boolean expr or parenthesised operand
            save = self.i
            self.advance()
            inner = self.bool_expr()
            self.expect_p(")")
            if inner[0] in ("cmp", "and", "or", "not", "like", "isnull", "in",
                            "exists", "insub"):
                return inner
            self.i = save
        left = self.operand()
        t = self.cur
        if t.kind == "op":
            self.advance()
            return ("cmp", t.value, left, self.operand())
        negated = False
        if self.is_kw("NOT") and self.toks[self.i + 1].kind == "kw" and \
                self.toks[self.i + 1].value in ("LIKE", "IN"):
            self.advance()
            negated = True
        if self.accept_kw("LIKE"):
            return ("like", left, self.operand(), negated)
        if self.accept_kw("IN"):
            if self.is_p("(") and self.starts_query(1):
                return ("insub", left, self.subquery_in_parens(), negated)
            return ("in", left, self.in_list(), negated)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return ("isnull", left, neg)
        return left

    def in_list(self):
        self.expect_p("(")
        values = []
        while True:
            lit = self.operand()
            if lit[0] != "lit" or lit[1] is None:
                raise QueryError("IN list may only contain string or integer literals")
            values.append(lit[1])
            if self.is_p(","):
                self.advance()
                continue
            break
        self.expect_p(")")
        return values

    def operand(self):
        left = self.term()
        while self.cur.kind == "p" and self.cur.value in ("+", "-"):
            op = self.advance().value
            left = ("arith", op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while self.cur.kind == "p" and self.cur.value in ("*", "/", "%"):
            op = self.advance().value
            left = ("arith", op, left, self.unary())
        return left

    def unary(self):
        t = self.cur
        if t.kind == "p" and t.value == "-":
            self.advance()
            n = self.cur
            if n.kind == "num":
                self.advance()
                return ("lit", -n.value)
            return ("neg", self.unary())
        if t.kind == "p" and t.value == "+":
            self.advance()
            return self.unary()
        return self.primary()

    def primary(self):
        t = self.cur
        if t.kind == "p" and t.value == "(":
            if self.starts_query(1):
                return ("subq", self.subquery_in_parens())
            self.advance()
            e = self.operand()
            self.expect_p(")")
            return e
        if t.kind == "id" and t.value.upper() == "EXISTS" and \
                self.peek().kind == "p" and self.peek().value == "(":
            self.advance()
            if not self.starts_query(1):
                raise QueryError(f"EXISTS requires a subquery near {self._near()}")
            return ("exists", self.subquery_in_parens())
        if t.kind == "str":
            self.advance()
            return ("lit", t.value)
        if t.kind == "num":
            self.advance()
            return ("lit", t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return ("lit", None)
        if t.kind == "id" and t.value.upper() in RANKING and \
                self.toks[self.i + 1].kind == "p" and self.toks[self.i + 1].value == "(":
            fn = t.value.upper()
            self.advance()
            self.advance()
            self.expect_p(")")
            if not self.is_over():
                raise WindowError("INVALID_WINDOW_SPEC", f"{fn}() requires an OVER clause")
            return self.window(fn, None)
        if t.kind == "id" and t.value.upper() in AGGREGATES and \
                self.toks[self.i + 1].kind == "p" and self.toks[self.i + 1].value == "(":
            fn = t.value.upper()
            self.advance()
            self.advance()
            if self.is_kw("DISTINCT"):
                raise QueryError("DISTINCT inside aggregates is not supported")
            if self.is_p("*"):
                if fn != "COUNT":
                    raise QueryError(f"{fn}(*) is not allowed")
                self.advance()
                arg = None
            else:
                arg = self.operand()
            self.expect_p(")")
            filt = None
            if self.is_word("FILTER") and self.peek().kind == "p" and self.peek().value == "(":
                self.advance()
                self.advance()
                self.expect_kw("WHERE")
                filt = self.bool_expr()
                self.expect_p(")")
                if contains_agg(filt):
                    raise QueryError("aggregates are not allowed in FILTER")
            if arg is not None and contains_win(arg):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested inside other functions")
            if self.is_over():
                if filt is not None:
                    raise QueryError("FILTER is not supported with window functions")
                return self.window(fn, arg)
            if contains_agg(arg):
                raise QueryError("nested aggregate functions are not allowed")
            return ("agg", fn, arg, filt)
        if t.kind in ("id", "qid"):
            if t.kind == "id" and self.toks[self.i + 1].kind == "p" and \
                    self.toks[self.i + 1].value == "(":
                raise QueryError(f"unsupported function {t.value}")
            return self.column_ref()
        raise QueryError(f"unexpected token near {self._near()}")

    # -- window functions
    def is_word(self, *words, offset=0):
        t = self.toks[min(self.i + offset, len(self.toks) - 1)]
        return t.kind in ("id", "kw") and t.value.upper() in words

    def is_over(self):
        return self.cur.kind == "id" and self.cur.value.upper() == "OVER"

    def window(self, fn, arg):
        self.advance()  # OVER
        if not self.is_p("("):
            raise WindowError("INVALID_WINDOW_SPEC", f"expected '(' after OVER near {self._near()}")
        self.advance()
        try:
            partition, order, frame = self.window_spec()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        for e in list(partition) + [o[0] for o in order]:
            if contains_win(e):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested in a window specification")
        if frame is not None and fn in RANKING:
            raise WindowError("FRAME_ERROR", f"{fn}() does not accept a frame clause")
        return ("win", fn, arg, tuple(partition), tuple(order), frame)

    def window_spec(self):
        partition, order, frame = [], [], None
        if self.is_kw("PARTITION") or self.is_word("PARTITION"):
            self.advance()
            self.expect_kw("BY")
            if self.is_p(")") or self.is_kw("ORDER") or self.is_word("ROWS", "RANGE"):
                raise WindowError("INVALID_WINDOW_SPEC", "PARTITION BY requires at least one column")
            while True:
                partition.append(self.operand())
                if not self.is_p(","):
                    break
                self.advance()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            if self.is_p(")") or self.is_word("ROWS", "RANGE"):
                raise WindowError("INVALID_WINDOW_SPEC", "ORDER BY requires at least one item")
            while True:
                e = self.operand()
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                order.append((e, desc))
                if not self.is_p(","):
                    break
                self.advance()
        if self.is_word("ROWS", "RANGE"):
            frame = self.frame_clause()
        if not self.is_p(")"):
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"unexpected token in window specification near {self._near()}")
        self.advance()
        return partition, order, frame

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return -INF
            if self.is_word("FOLLOWING"):
                self.advance()
                return INF
            raise WindowError("FRAME_ERROR", f"expected PRECEDING or FOLLOWING near {self._near()}")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                raise WindowError("FRAME_ERROR", f"expected ROW near {self._near()}")
            self.advance()
            return 0
        t = self.cur
        if t.kind == "num" and isinstance(t.value, int):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return -t.value
            if self.is_word("FOLLOWING"):
                self.advance()
                return t.value
            raise WindowError("FRAME_ERROR", f"expected PRECEDING or FOLLOWING near {self._near()}")
        raise WindowError("FRAME_ERROR", f"invalid frame bound near {self._near()}")

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.is_word("BETWEEN"):
            self.advance()
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", f"expected AND in frame near {self._near()}")
            end = self.frame_bound()
        else:
            start = self.frame_bound()
            end = 0
        if start == INF:
            raise WindowError("FRAME_ERROR", "frame cannot start at UNBOUNDED FOLLOWING")
        if end == -INF:
            raise WindowError("FRAME_ERROR", "frame cannot end at UNBOUNDED PRECEDING")
        if start > end:
            raise WindowError("FRAME_ERROR", "frame start cannot be after frame end")
        return (mode, start, end)

    def column_ref(self):
        parts = [self.ident()]
        while self.is_p("."):
            self.advance()
            parts.append(self.ident())
        if len(parts) == 1:
            return ("col", None, parts[0])
        return ("col", ".".join(parts[:-1]), parts[-1])


# ---------------------------------------------------------------- semantics

def contains_agg(e):
    if e is None or not isinstance(e, tuple):
        return False
    if e[0] == "agg":
        return True
    return any(contains_agg(x) for x in e[1:] if isinstance(x, tuple))


def contains_win(e):
    if e is None or not isinstance(e, tuple):
        return False
    if e and e[0] in ("win", "winref"):
        return True
    return any(contains_win(x) for x in e[1:] if isinstance(x, tuple))


class Source:
    def __init__(self, table, alias):
        self.table = table
        self.alias = alias
        self.names = {table.name}
        if alias:
            self.names = {alias}

    def find_col(self, name):
        if name in self.table.columns:
            return name
        low = [c for c in self.table.columns if c.lower() == name.lower()]
        if len(low) == 1:
            return low[0]
        return None


class Resolver:
    def __init__(self, sources, aliases=None, windows=None, env=None, outer=None, state=None):
        self.sources = sources
        self.aliases = aliases or {}
        self.windows = windows if windows is not None else []
        self.env = env
        self.outer = outer  # (Resolver, Ctx) of the enclosing query, if any
        self.state = state if state is not None else {}

    def resolve_outer(self, e, msg):
        if self.outer is None:
            raise QueryError(msg)
        r, c = self.outer
        try:
            inner = r.resolve(e)
        except QueryError as err:
            if err.kind:
                raise
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE", msg)
        self.state["correlated"] = True
        return ("ov", inner, c)

    def matches(self, src, qual):
        if qual in src.names:
            return True
        return any(n.lower() == qual.lower() for n in src.names)

    def resolve(self, e, allow_alias=False):
        kind = e[0]
        if kind == "col":
            _, qual, name = e
            if qual is not None:
                cands = [i for i, s in enumerate(self.sources) if self.matches(s, qual)]
                if not cands:
                    return self.resolve_outer(e, f"unknown table or alias '{qual}'")
                si = cands[0]
                col = self.sources[si].find_col(name)
                if col is None:
                    raise QueryError(f"unknown column '{qual}.{name}'")
                return ("rcol", si, col)
            found = []
            for i, s in enumerate(self.sources):
                col = s.find_col(name)
                if col is not None:
                    found.append((i, col))
            if allow_alias and name in self.aliases and (len(found) != 1):
                return ("alias", self.aliases[name])
            if not found:
                if allow_alias and name.lower() in {k.lower() for k in self.aliases}:
                    k = [k for k in self.aliases if k.lower() == name.lower()][0]
                    return ("alias", self.aliases[k])
                return self.resolve_outer(e, f"unknown column '{name}'")
            if len(found) > 1:
                raise QueryError(f"ambiguous column '{name}'")
            return ("rcol", found[0][0], found[0][1])
        if kind == "lit":
            return e
        if kind == "agg":
            arg = None if e[2] is None else self.resolve(e[2])
            filt = e[3] if len(e) > 3 else None
            return ("agg", e[1], arg, None if filt is None else self.resolve(filt))
        if kind == "arith":
            return ("arith", e[1], self.resolve(e[2], allow_alias), self.resolve(e[3], allow_alias))
        if kind == "neg":
            return ("neg", self.resolve(e[1], allow_alias))
        if kind == "subq":
            return ("rsubq", "scalar", e[1], self, {})
        if kind == "exists":
            return ("rsubq", "exists", e[1], self, {})
        if kind == "insub":
            return ("rinsub", self.resolve(e[1], allow_alias), e[2], e[3], self, {})
        if kind == "win":
            _, fn, arg, parts, order, frame = e
            w = (fn, None if arg is None else self.resolve(arg),
                 [self.resolve(p) for p in parts],
                 [(self.resolve(o), d) for o, d in order], frame)
            self.windows.append(w)
            return ("winref", len(self.windows) - 1)
        if kind == "cmp":
            return ("cmp", e[1], self.resolve(e[2], allow_alias), self.resolve(e[3], allow_alias))
        if kind in ("and", "or"):
            return (kind, self.resolve(e[1], allow_alias), self.resolve(e[2], allow_alias))
        if kind == "not":
            return ("not", self.resolve(e[1], allow_alias))
        if kind == "like":
            return ("like", self.resolve(e[1], allow_alias), self.resolve(e[2], allow_alias), e[3])
        if kind == "isnull":
            return ("isnull", self.resolve(e[1], allow_alias), e[2])
        if kind == "in":
            return ("in", self.resolve(e[1], allow_alias), e[2], e[3])
        raise QueryError(f"cannot resolve expression {kind}")


def bare_cols(e, out):
    """Collect resolved column refs not inside an aggregate."""
    if not isinstance(e, tuple):
        return
    if e[0] == "rcol":
        out.append((e[1], e[2]))
        return
    if e[0] in ("agg", "alias", "lit", "winref", "ov", "rsubq"):
        return
    if e[0] == "rinsub":
        bare_cols(e[1], out)
        return
    for x in e[1:]:
        bare_cols(x, out)


# ---------------------------------------------------------------- evaluation

def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def to_num(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        p = parse_value(v)
        if is_num(p):
            return p
    return None


def compare(a, b):
    """Return -1/0/1 or None when either side is NULL."""
    if a is None or b is None:
        return None
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na, nb = to_num(a), to_num(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
    sa, sb = str(a), str(b)
    return (sa > sb) - (sa < sb)


def sort_key(v):
    if v is None:
        return (0, 0)
    if is_num(v):
        return (1, v)
    return (2, str(v))


def order_key(v):
    """ORDER BY key: NULLs sort after all non-NULL values in ascending order
    (and therefore first when the sort is reversed for DESC)."""
    if v is None:
        return (3, 0)
    return sort_key(v)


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


_like_cache = {}


class Ctx:
    """Evaluation context: a single joined row, or a group of joined rows."""
    __slots__ = ("row", "group", "outputs", "win")

    def __init__(self, row, group=None):
        self.row = row
        self.group = group
        self.outputs = None
        self.win = None


def aggregate(fn, arg, rows, filt=None):
    if filt is not None:
        rows = [r for r in rows if truth(evaluate(filt, Ctx(r))) is True]
    if fn == "COUNT" and arg is None:
        return len(rows)
    return aggregate_values(fn, [evaluate(arg, Ctx(r)) for r in rows])


def aggregate_values(fn, vals):
    vals = [v for v in vals if v is not None]
    if fn == "COUNT":
        return len(vals)
    if not vals:
        return None
    if fn in ("SUM", "AVG"):
        total = 0
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError(f"cannot {fn} non-numeric value {v!r}")
            total += n
        if fn == "AVG":
            total = total / len(vals)
            if total.is_integer():
                return int(total)
        if isinstance(total, float):
            total = round(total, 10)
        return total
    if fn == "MIN":
        return min(vals, key=sort_key)
    if fn == "MAX":
        return max(vals, key=sort_key)
    raise QueryError(f"unknown aggregate {fn}")


def evaluate(e, ctx):
    kind = e[0]
    if kind == "rcol":
        row = ctx.row
        if row is None:
            return None
        src = row[e[1]]
        return None if src is None else src.get(e[2])
    if kind == "lit":
        return e[1]
    if kind == "alias":
        return ctx.outputs[e[1]]
    if kind == "winref":
        if ctx.win is None:
            raise WindowError("INVALID_WINDOW_SPEC", "window functions are not allowed here")
        return ctx.win[e[1]]
    if kind == "agg":
        if ctx.group is None:
            raise QueryError("aggregate not allowed here")
        return aggregate(e[1], e[2], ctx.group, e[3] if len(e) > 3 else None)
    if kind == "ov":
        return evaluate(e[1], e[2])
    if kind == "arith":
        return arith(e[1], evaluate(e[2], ctx), evaluate(e[3], ctx))
    if kind == "neg":
        v = evaluate(e[1], ctx)
        if v is None:
            return None
        n = to_num(v)
        if n is None:
            raise QueryError(f"cannot negate non-numeric value {v!r}")
        return -n
    if kind == "rsubq":
        headers, rows = run_subquery(e[2], e[3], ctx, e[4])
        if e[1] == "exists":
            return bool(rows)
        if len(headers) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "scalar subquery must return exactly one column")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery returned {len(rows)} rows")
        return rows[0][0] if rows else None
    if kind == "rinsub":
        v = evaluate(e[1], ctx)
        headers, rows = run_subquery(e[2], e[4], ctx, e[5])
        if len(headers) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "IN subquery must return exactly one column")
        if not rows:
            return e[3]
        if v is None:
            return None
        vals = [r[0] for r in rows]
        if any(x is not None and compare(v, x) == 0 for x in vals):
            r = True
        elif any(x is None for x in vals):
            return None
        else:
            r = False
        return (not r) if e[3] else r
    if kind == "cmp":
        c = compare(evaluate(e[2], ctx), evaluate(e[3], ctx))
        if c is None:
            return None
        op = e[1]
        return {"=": c == 0, "!=": c != 0, "<": c < 0, "<=": c <= 0,
                ">": c > 0, ">=": c >= 0}[op]
    if kind == "and":
        a = truth(evaluate(e[1], ctx))
        if a is False:
            return False
        b = truth(evaluate(e[2], ctx))
        if b is False:
            return False
        if a is None or b is None:
            return None
        return True
    if kind == "or":
        a = truth(evaluate(e[1], ctx))
        if a is True:
            return True
        b = truth(evaluate(e[2], ctx))
        if b is True:
            return True
        if a is None or b is None:
            return None
        return False
    if kind == "not":
        a = truth(evaluate(e[1], ctx))
        return None if a is None else not a
    if kind == "like":
        v = evaluate(e[1], ctx)
        p = evaluate(e[2], ctx)
        if v is None or p is None:
            return None
        rx = _like_cache.get(p)
        if rx is None:
            rx = _like_cache[p] = like_regex(str(p))
        r = rx.fullmatch(str(v)) is not None
        return (not r) if e[3] else r
    if kind == "isnull":
        v = evaluate(e[1], ctx)
        return (v is not None) if e[2] else (v is None)
    if kind == "in":
        v = evaluate(e[1], ctx)
        if v is None:
            return None
        r = any(compare(v, lit) == 0 for lit in e[2])
        return (not r) if e[3] else r
    raise QueryError(f"cannot evaluate {kind}")


def arith(op, a, b):
    if a is None or b is None:
        return None
    x, y = to_num(a), to_num(b)
    if x is None or y is None:
        raise QueryError(f"cannot apply '{op}' to {a!r} and {b!r}")
    if op == "+":
        r = x + y
    elif op == "-":
        r = x - y
    elif op == "*":
        r = x * y
    elif op == "/":
        if y == 0:
            return None
        r = x / y
        if isinstance(x, int) and isinstance(y, int) and r.is_integer():
            r = int(r)
    else:
        if y == 0:
            return None
        r = math.fmod(x, y) if isinstance(x, float) or isinstance(y, float) else \
            int(math.copysign(abs(x) % abs(y), x))
    if isinstance(r, float):
        r = round(r, 10)
    return r


def run_subquery(query, resolver, ctx, cache):
    """Execute a subquery in the scope of the given outer row; cache the
    result when it turned out not to reference the outer query."""
    if "result" in cache:
        return cache["result"]
    state = {"correlated": False}
    result = execute_query(query, resolver.env, outer=(resolver, ctx), state=state)
    if not state["correlated"]:
        cache["result"] = result
    return result


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


# ---------------------------------------------------------------- windows

def _cmp_keys(a, b, descs):
    """Compare ORDER BY key tuples; NULLs sort last regardless of direction."""
    for x, y, desc in zip(a, b, descs):
        if x is None or y is None:
            if x is None and y is None:
                continue
            return 1 if x is None else -1
        kx, ky = sort_key(x), sort_key(y)
        if kx != ky:
            c = -1 if kx < ky else 1
            return -c if desc else c
    return 0


def compute_window(w, ctxs):
    """Return a list of window values aligned with ctxs."""
    import functools
    fn, arg, parts, order, frame = w
    out = [None] * len(ctxs)
    partitions = {}
    for i, c in enumerate(ctxs):
        k = tuple(sort_key(evaluate(p, c)) for p in parts)
        partitions.setdefault(k, []).append(i)
    descs = [d for _, d in order]
    for idxs in partitions.values():
        keys = {i: tuple(evaluate(o, ctxs[i]) for o, _ in order) for i in idxs}
        if order:
            idxs = sorted(idxs, key=functools.cmp_to_key(
                lambda a, b: _cmp_keys(keys[a], keys[b], descs)))
        n = len(idxs)
        # peer group boundaries
        peer_start = [0] * n
        peer_end = [0] * n
        for j in range(n):
            if j > 0 and _cmp_keys(keys[idxs[j - 1]], keys[idxs[j]], descs) == 0:
                peer_start[j] = peer_start[j - 1]
            else:
                peer_start[j] = j
        for j in range(n - 1, -1, -1):
            if j < n - 1 and _cmp_keys(keys[idxs[j + 1]], keys[idxs[j]], descs) == 0:
                peer_end[j] = peer_end[j + 1]
            else:
                peer_end[j] = j
        if fn in RANKING:
            dense = 0
            for j in range(n):
                if peer_start[j] == j:
                    dense += 1
                if fn == "ROW_NUMBER":
                    v = j + 1
                elif fn == "RANK":
                    v = peer_start[j] + 1
                else:
                    v = dense
                out[idxs[j]] = v
            continue
        vals = [1 if arg is None else evaluate(arg, ctxs[i]) for i in idxs]
        if frame is None:
            mode, start, end = ("RANGE", -INF, 0) if order else ("RANGE", -INF, INF)
        else:
            mode, start, end = frame
        if mode == "RANGE" and not order:
            start, end = -INF, INF
        for j in range(n):
            if mode == "ROWS":
                lo = 0 if start == -INF else max(0, j + start)
                hi = n - 1 if end == INF else min(n - 1, j + end)
            else:
                lo, hi = _range_bounds(j, start, end, n, peer_start, peer_end,
                                       [keys[i] for i in idxs], descs)
            frame_vals = vals[lo:hi + 1] if lo <= hi else []
            if fn == "COUNT" and arg is None:
                out[idxs[j]] = len(frame_vals)
            else:
                out[idxs[j]] = aggregate_values(fn, frame_vals)
    return out


def _range_bounds(j, start, end, n, peer_start, peer_end, keys, descs):
    def offset_bound(off, is_start):
        if off == 0:
            return peer_start[j] if is_start else peer_end[j]
        if len(descs) != 1:
            raise WindowError("FRAME_ERROR",
                              "RANGE with an offset requires exactly one ORDER BY item")
        cur = keys[j][0]
        if cur is None:
            return peer_start[j] if is_start else peer_end[j]
        cur = to_num(cur)
        if cur is None:
            raise WindowError("FRAME_ERROR", "RANGE with an offset requires a numeric ORDER BY")
        sign = -1 if descs[0] else 1
        target = cur + sign * off
        idx = []
        for t in range(n):
            v = keys[t][0]
            v = None if v is None else to_num(v)
            if v is None:
                continue
            if sign * (v - target) >= 0 if is_start else sign * (v - target) <= 0:
                idx.append(t)
        if not idx:
            return n if is_start else -1
        return min(idx) if is_start else max(idx)

    lo = 0 if start == -INF else offset_bound(start, True)
    hi = n - 1 if end == INF else offset_bound(end, False)
    return lo, hi


class LazyOutputs:
    def __init__(self, select, ctx):
        self.select, self.ctx, self.cache = select, ctx, {}

    def __getitem__(self, i):
        if i not in self.cache:
            self.cache[i] = evaluate(self.select[i][0], self.ctx)
        return self.cache[i]


# ---------------------------------------------------------------- execution

MAX_RECURSION = 1000


class Env:
    """Tables visible to a query: data tables plus materialized CTEs."""

    def __init__(self, tables, has_cte=False):
        self.tables = tables
        self.has_cte = has_cte

    def with_table(self, name, table):
        t = {k: v for k, v in self.tables.items() if k.lower() != name.lower()}
        t[name] = table
        return Env(t, True)

    def get(self, name):
        tables = self.tables
        t = tables.get(name)
        if t is None:
            low = [k for k in tables if k.lower() == name.lower()]
            if len(low) == 1:
                t = tables[low[0]]
        if t is None:
            # allow bare file name if unambiguous
            cands = [k for k in tables if k.split(".")[-1] == name]
            if len(cands) == 1:
                t = tables[cands[0]]
        if t is None:
            if self.has_cte:
                raise CteError("CTE_NOT_FOUND", f"unknown table or CTE '{name}'")
            raise QueryError(f"unknown table '{name}'")
        t.load()
        return t


def mem_table(name, headers, rows):
    t = Table(name)
    cols = []
    for h in headers:
        if h not in cols:
            cols.append(h)
    idx = [headers.index(c) for c in cols]
    t.columns = cols
    t.rows = [{c: r[i] for c, i in zip(cols, idx)} for r in rows]
    t._loaded = True
    return t


def table_refs(node, out):
    """Collect (lower-cased) table names referenced anywhere in a query AST."""
    if isinstance(node, dict):
        if "from" in node:
            f = node["from"]
            if f is not None and isinstance(f[0], str):
                out.add(f[0].lower())
            for _, (name, _), _ in node.get("joins", []):
                if isinstance(name, str):
                    out.add(name.lower())
        for v in node.values():
            table_refs(v, out)
    elif isinstance(node, (list, tuple)):
        for v in node:
            table_refs(v, out)
    return out


def row_key(r):
    return tuple(sort_key(v) for v in r)


def execute_query(query, env, outer=None, state=None):
    if state is None:
        state = {"correlated": False}
    if query["ctes"]:
        env = materialize_ctes(query["ctes"], query["recursive"], env, outer, state)
    return run_set(query["body"], env, outer, state)


def run_set(body, env, outer, state):
    if body[0] == "select":
        return execute(body[1], env, outer, state)
    _, parts, ops, order, limit, offset = body
    results = [execute(p, env, outer, state) for p in parts]
    headers = results[0][0]
    for h, _ in results[1:]:
        if len(h) != len(headers):
            raise QueryError("UNION parts must have the same number of columns")
    rows = list(results[0][1])
    for all_, (_, more) in zip(ops, results[1:]):
        rows = rows + list(more)
        if not all_:
            seen, uniq = set(), []
            for r in rows:
                k = row_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            rows = uniq
    return run_set_rows(headers, rows, order, limit, offset)


def materialize_ctes(ctes, recursive, env, outer, state):
    by_name = {}
    for c in ctes:
        low = c["name"].lower()
        if low in by_name:
            raise CteError("INVALID_CTE_SYNTAX", f"duplicate CTE name '{c['name']}'")
        by_name[low] = c
    deps = {}
    for low, c in by_name.items():
        refs = table_refs(c["query"], set())
        deps[low] = {r for r in refs if r in by_name and r != low}
        c_self = low in refs
        deps[low] = (deps[low], c_self)
    order, mark = [], {}

    def visit(n, path):
        if mark.get(n) == "done":
            return
        if mark.get(n) == "active":
            cyc = path[path.index(n):] + [n]
            raise CteError("CYCLIC_REFERENCE",
                           "cyclic reference between CTEs: " + " -> ".join(cyc))
        mark[n] = "active"
        for d in sorted(deps[n][0], key=lambda x: [k.lower() for k in by_name].index(x)):
            visit(d, path + [n])
        mark[n] = "done"
        order.append(n)

    for c in ctes:
        visit(c["name"].lower(), [])
    env = Env(env.tables, True)
    for low in order:
        c = by_name[low]
        if recursive and deps[low][1]:
            headers, rows = recursive_cte(c, env, outer, state)
        else:
            headers, rows = execute_query(c["query"], env, outer, state)
            headers = cte_headers(c, headers)
        env = env.with_table(c["name"], mem_table(c["name"], headers, rows))
    return env


def cte_headers(c, headers):
    if c["cols"] is None:
        return list(headers)
    if len(c["cols"]) != len(headers):
        raise CteError("INVALID_CTE_SYNTAX",
                       f"CTE '{c['name']}' declares {len(c['cols'])} columns "
                       f"but its query returns {len(headers)}")
    return list(c["cols"])


def recursive_cte(c, env, outer, state):
    name = c["name"]
    q = c["query"]
    body = q["body"]
    if body[0] != "union":
        raise CteError("CYCLIC_REFERENCE",
                       f"recursive CTE '{name}' must be '<anchor> UNION [ALL] <recursive>'")
    _, parts, ops, order, limit, offset = body
    low = name.lower()
    anchors = [p for p in parts if low not in table_refs(p, set())]
    recs = [p for p in parts if low in table_refs(p, set())]
    if not anchors:
        raise CteError("CYCLIC_REFERENCE",
                       f"recursive CTE '{name}' has no non-recursive anchor member")
    distinct = not all(ops)
    if q["ctes"]:
        env = materialize_ctes(q["ctes"], q["recursive"], env, outer, state)
    headers = None
    result = []
    for p in anchors:
        h, rows = execute(p, env, outer, state)
        if headers is None:
            headers = cte_headers(c, h)
        elif len(h) != len(headers):
            raise QueryError("UNION parts must have the same number of columns")
        result.extend(rows)
    seen = set()
    if distinct:
        uniq = []
        for r in result:
            k = row_key(r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        result = uniq
    working = result
    depth = 0
    while working:
        depth += 1
        if depth > MAX_RECURSION:
            raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                           f"recursive CTE '{name}' exceeded {MAX_RECURSION} iterations")
        it_env = env.with_table(name, mem_table(name, headers, working))
        new = []
        for p in recs:
            h, rows = execute(p, it_env, outer, state)
            if len(h) != len(headers):
                raise QueryError("UNION parts must have the same number of columns")
            new.extend(rows)
        if distinct:
            uniq = []
            for r in new:
                k = row_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            new = uniq
        result.extend(new)
        working = new
    return run_set_rows(headers, result, order, limit, offset)


def run_set_rows(headers, rows, order, limit, offset):
    rows = list(rows)
    for e, desc in reversed(order):
        if e[0] == "lit" and isinstance(e[1], int) and not isinstance(e[1], bool):
            if not 1 <= e[1] <= len(headers):
                raise QueryError("ORDER BY position out of range")
            i = e[1] - 1
        elif e[0] == "col":
            m = [j for j, h in enumerate(headers) if h.lower() == e[2].lower()]
            if not m:
                raise QueryError(f"unknown column '{e[2]}' in ORDER BY")
            i = m[0]
        else:
            raise QueryError("ORDER BY of a UNION must use output column names or positions")
        rows.sort(key=lambda r: order_key(r[i]), reverse=desc)
    rows = rows[offset or 0:]
    if limit is not None:
        rows = rows[:limit]
    return headers, rows


def make_source(tref, env, state):
    name, alias = tref
    if isinstance(name, dict):
        headers, rows = execute_query(name, env, None, state)
        return Source(mem_table(alias or "subquery", headers, rows), alias)
    return Source(env.get(name), alias)


def execute(q, env, outer=None, state=None):
    if state is None:
        state = {"correlated": False}
    sources = []
    if q["from"] is not None:
        sources.append(make_source(q["from"], env, state))
    for kind, tref, cond in q["joins"]:
        sources.append(make_source(tref, env, state))

    windows = []
    res = Resolver(sources, windows=windows, env=env, outer=outer, state=state)
    for clause, what in [(q["where"], "WHERE"), (q["having"], "HAVING")] + \
            [(c, "ON") for _, _, c in q["joins"]] + [(g, "GROUP BY") for g in q["group"]]:
        if contains_win(clause):
            raise WindowError("INVALID_WINDOW_SPEC", f"window functions are not allowed in {what}")

    # select list
    select = []  # (expr, header)
    for item in q["select"]:
        if item[0] == "star":
            qual = item[1]
            for si, s in enumerate(sources):
                if qual is not None and not res.matches(s, qual):
                    continue
                for c in s.table.columns:
                    select.append((("rcol", si, c), c))
            if qual is not None and not any(res.matches(s, qual) for s in sources):
                raise QueryError(f"unknown table or alias '{qual}'")
        else:
            select.append((res.resolve(item[1]), item[2]))
    headers = [h for _, h in select]
    alias_map = {}
    for idx, (_, h) in enumerate(select):
        alias_map.setdefault(h, idx)

    # joins
    rows = [(r,) for r in sources[0].table.rows] if sources else [()]
    for ji, (kind, _, cond) in enumerate(q["joins"]):
        if contains_agg(cond):
            raise QueryError("aggregates are not allowed in ON")
        sub = Resolver(sources[: ji + 2], env=env, outer=outer, state=state)
        rcond = sub.resolve(cond)
        right_rows = sources[ji + 1].table.rows
        nleft = ji + 1
        new_rows = []
        right_matched = [False] * len(right_rows)
        for lrow in rows:
            matched = False
            for ri, rrow in enumerate(right_rows):
                combined = lrow + (rrow,)
                if truth(evaluate(rcond, Ctx(combined))) is True:
                    new_rows.append(combined)
                    matched = True
                    right_matched[ri] = True
            if not matched and kind in ("LEFT", "FULL"):
                new_rows.append(lrow + (None,))
        if kind in ("RIGHT", "FULL"):
            for ri, rrow in enumerate(right_rows):
                if not right_matched[ri]:
                    new_rows.append((None,) * nleft + (rrow,))
        rows = new_rows

    # where
    if q["where"] is not None:
        if contains_agg(q["where"]):
            raise QueryError("aggregates are not allowed in WHERE")
        w = res.resolve(q["where"])
        rows = [r for r in rows if truth(evaluate(w, Ctx(r))) is True]

    group_exprs = [res.resolve(g) for g in q["group"]]
    for g in group_exprs:
        if g[0] != "rcol":
            raise QueryError("GROUP BY supports column references only")

    ores = Resolver(sources, alias_map, windows, env=env, outer=outer, state=state)
    having = ores.resolve(q["having"], allow_alias=True) if q["having"] is not None else None
    order = []
    for e, desc in q["order"]:
        if e[0] == "lit" and isinstance(e[1], int) and not isinstance(e[1], bool):
            if not 1 <= e[1] <= len(select):
                raise QueryError("ORDER BY position out of range")
            order.append((("alias", e[1] - 1), desc))
        else:
            order.append((ores.resolve(e, allow_alias=True), desc))

    grouped = bool(group_exprs) or any(contains_agg(e) for e, _ in select) or \
        having is not None or any(contains_agg(e) for e, _ in order) or \
        any(contains_agg(x) for w in windows
            for x in [w[1]] + w[2] + [o for o, _ in w[3]])

    if grouped:
        keys = {(g[1], g[2]) for g in group_exprs}
        win_exprs = []
        for _, warg, wparts, worder, _ in windows:
            win_exprs += ([warg] if warg is not None else []) + wparts + [o for o, _ in worder]
        for e in [e for e, _ in select] + ([having] if having else []) + \
                [e for e, _ in order] + win_exprs:
            cols = []
            bare_cols(e, cols)
            for c in cols:
                if c not in keys:
                    raise QueryError(
                        f"column '{c[1]}' must appear in GROUP BY or be used in an aggregate")
        groups = {}
        order_keys = []
        for r in rows:
            k = tuple(evaluate(g, Ctx(r)) for g in group_exprs)
            hk = tuple(sort_key(v) for v in k)
            if hk not in groups:
                groups[hk] = []
                order_keys.append(hk)
            groups[hk].append(r)
        if not group_exprs and not groups:
            ctxs = [Ctx(None, [])]
        else:
            ctxs = [Ctx(groups[k][0], groups[k]) for k in order_keys]
    else:
        ctxs = [Ctx(r) for r in rows]

    if having is not None:
        for c in ctxs:
            c.outputs = LazyOutputs(select, c)
        ctxs = [c for c in ctxs if truth(evaluate(having, c)) is True]
    if windows:
        cols = []
        for k, w in enumerate(windows):
            fn, warg, wparts, worder, wframe = w
            if not worder and wframe is not None and wframe[0] == "ROWS":
                # No ORDER BY: process the partition in the order established by
                # an earlier window sharing the same PARTITION BY (if any).
                for prev in windows[:k]:
                    if prev[2] == wparts and prev[3]:
                        w = (fn, warg, wparts, prev[3], wframe)
                        break
            cols.append(compute_window(w, ctxs))
        for i, c in enumerate(ctxs):
            c.win = [col[i] for col in cols]
    for c in ctxs:
        c.outputs = [evaluate(e, c) for e, _ in select]

    for e, desc in reversed(order):
        ctxs.sort(key=lambda c: order_key(evaluate(e, c)), reverse=desc)

    out = [c.outputs for c in ctxs]
    if q["distinct"]:
        seen = set()
        uniq = []
        for r in out:
            k = tuple(sort_key(v) for v in r)
            if k not in seen:
                seen.add(k)
                uniq.append(r)
        out = uniq

    off = q["offset"] or 0
    out = out[off:]
    if q["limit"] is not None:
        out = out[: q["limit"]]
    return headers, out


# ---------------------------------------------------------------- output

def fmt(v, null="NULL"):
    if v is None:
        return null
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(round(v, 10))
    return str(v)


def markdown(headers, rows):
    def esc(s):
        return s.replace("|", "\\|").replace("\n", " ")
    hdr = [esc(h) for h in headers]
    body = [[esc(fmt(v)) for v in r] for r in rows]
    widths = [max([len(h), 3] + [len(r[i]) for r in body]) for i, h in enumerate(hdr)]
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(hdr)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(headers)
        for r in rows:
            w.writerow([fmt(v, null="") for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as fh:
            return fh.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV files.")
    ap.add_argument("--data", required=True, help="directory of data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to .sql file")
    ap.add_argument("--out", help="optional output CSV path")
    ap.add_argument(
        "--sharded", action="append", default=[], metavar="TABLE=GLOB",
        help="merge files matching GLOB into TABLE (repeatable)",
    )
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("empty query")
        q = Parser(sql).parse()
        shards = [parse_sharded_spec(spec) for spec in args.sharded]
        tables = discover_tables(args.data)
        for name, pattern in shards:
            for k in [k for k in tables if k.lower() == name.lower()]:
                del tables[k]
            tables[name] = sharded_table(name, pattern)
        headers, rows = execute_query(q, Env(tables))
        print(markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except QueryError as e:
        if e.kind:
            print(f"Error: {e.kind}: {e}", file=sys.stderr)
        else:
            print(f"Error: {e}", file=sys.stderr)
        return e.code
    except (OSError, csv.Error, UnicodeDecodeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # Hard exit: avoids pyarrow's native thread pools hanging interpreter teardown.
    os._exit(code or 0)
