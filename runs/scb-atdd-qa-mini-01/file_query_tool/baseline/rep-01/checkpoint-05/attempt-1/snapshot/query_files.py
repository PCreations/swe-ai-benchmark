#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV/TSV/JSON/JSONL/Parquet)."""
import argparse
import bz2
import copy
import csv
import gzip
import io
import json
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    code = 1


class GroupedError(QueryError):
    """Error belonging to a named error group with its own exit code."""
    code = 1
    group = "ERROR"

    def __init__(self, kind, msg):
        self.kind = kind
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


class WindowError(GroupedError):
    """INVALID_WINDOW_SPEC / FRAME_ERROR / NESTED_WINDOW_ERROR (exit code 3)."""
    code = 3
    group = "WINDOW_ERROR"


class CteError(GroupedError):
    """INVALID_CTE_SYNTAX / RECURSIVE_DEPTH_EXCEEDED / CTE_NOT_FOUND / CYCLIC_REFERENCE (exit code 4)."""
    code = 4
    group = "CTE_ERROR"


class SubqueryError(GroupedError):
    """SCALAR_SUBQUERY_MULTIPLE_ROWS / INVALID_SUBQUERY_REFERENCE / CORRELATED_SUBQUERY_ERROR (exit code 5)."""
    code = 5
    group = "SUBQUERY_ERROR"


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

INT_RE = re.compile(r"^[+-]?\d+$")
NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")

FORMATS = (".csv", ".tsv", ".jsonl", ".json", ".parquet")
COMPRESSIONS = ("", ".gz", ".bz2")


def split_data_name(fn):
    """Return (base, format, compression) or None if not a supported file."""
    for comp in COMPRESSIONS:
        if comp and not fn.endswith(comp):
            continue
        stem = fn[: len(fn) - len(comp)] if comp else fn
        for ext in FORMATS:
            if stem.endswith(ext) and len(stem) > len(ext):
                return stem[: -len(ext)], ext, comp
    return None


def table_name_for(root, path, base):
    rel = os.path.relpath(os.path.dirname(path), root)
    parts = [] if rel in (".", "") else rel.split(os.sep)
    parts.append(base)
    parts = [p.replace(".", "_") for p in parts]
    return ".".join(parts)


def open_binary(path, comp):
    if comp == ".gz":
        return gzip.open(path, "rb")
    if comp == ".bz2":
        return bz2.open(path, "rb")
    return open(path, "rb")


def read_text(path, comp):
    with open_binary(path, comp) as f:
        data = f.read()
    return data.decode("utf-8-sig")


def read_delimited(path, comp, delim):
    text = read_text(path, comp)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    header = None
    for row in reader:
        if row and any(c.strip() for c in row):
            header = row
            break
    if header is None:
        raise QueryError("Invalid file (no header): %s" % path)
    header = [h.strip() for h in header]
    if any(h == "" for h in header):
        raise QueryError("Invalid header in file: %s" % path)
    raw = []
    n = len(header)
    for row in reader:
        if not row:
            continue
        if len(row) < n:
            row = row + [""] * (n - len(row))
        elif len(row) > n:
            row = row[:n]
        raw.append([None if c == "NULL" else c for c in row])
    return header, raw


def records_to_table(records, path):
    cols = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError("Unsupported JSON structure in %s" % path)
        for k in rec:
            if k not in seen:
                seen.add(k)
                cols.append(k)
    rows = [[rec.get(c) for c in cols] for rec in records]
    return cols, rows


def parse_json_obj(obj, path):
    if isinstance(obj, list):
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        # split orientation
        if "columns" in obj and "data" in obj and isinstance(obj["columns"], list) \
                and isinstance(obj["data"], list):
            cols = [str(c) for c in obj["columns"]]
            rows = []
            for r in obj["data"]:
                if not isinstance(r, list):
                    raise QueryError("Unsupported JSON structure in %s" % path)
                r = list(r[: len(cols)]) + [None] * (len(cols) - len(r))
                rows.append(r)
            return cols, rows
        # wrapper like {"data": [...records...]}
        if len(obj) == 1:
            only = next(iter(obj.values()))
            if isinstance(only, list) and only and all(isinstance(x, dict) for x in only):
                return records_to_table(only, path)
        cols = list(obj.keys())
        vals = list(obj.values())
        if all(isinstance(v, list) for v in vals):
            n = max([len(v) for v in vals] + [0])
            rows = [[v[i] if i < len(v) else None for v in vals] for i in range(n)]
            return cols, rows
        if all(isinstance(v, dict) for v in vals):
            # column -> {index -> value}
            index = []
            seen = set()
            for v in vals:
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            rows = [[v.get(k) for v in vals] for k in index]
            return cols, rows
        # single record
        return records_to_table([obj], path)
    raise QueryError("Unsupported JSON structure in %s" % path)


def read_json(path, comp, lines):
    text = read_text(path, comp)
    if not lines:
        try:
            return parse_json_obj(json.loads(text), path)
        except json.JSONDecodeError:
            pass  # fall back to JSON lines
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise QueryError("Invalid JSON in %s (line %d): %s" % (path, ln, e))
    if len(records) == 1 and not isinstance(records[0], dict):
        return parse_json_obj(records[0], path)
    return records_to_table(records, path)


def read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("pyarrow is required to read Parquet files")
    try:
        if comp:
            with open_binary(path, comp) as f:
                buf = io.BytesIO(f.read())
            tbl = pq.read_table(buf)
        else:
            tbl = pq.read_table(path)
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Failed to read %s: %s" % (path, e))
    cols = [str(c) for c in tbl.column_names]
    data = [tbl.column(i).to_pylist() for i in range(tbl.num_columns)]
    rows = [list(r) for r in zip(*data)] if data else []
    return cols, rows


def to_cell(v):
    """Normalize a raw value: returns None, int, Decimal or str."""
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return str(v)
        if v.is_integer() and abs(v) < 1e16:
            return Decimal(repr(v))
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return None if v.strip() == "" else v
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, default=str)
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def read_source(path, fmt, comp):
    if fmt == ".csv":
        return read_delimited(path, comp, ",")
    if fmt == ".tsv":
        return read_delimited(path, comp, "\t")
    if fmt == ".json":
        return read_json(path, comp, False)
    if fmt == ".jsonl":
        return read_json(path, comp, True)
    if fmt == ".parquet":
        return read_parquet(path, comp)
    raise QueryError("Unsupported format: %s" % fmt)


class Table:
    def __init__(self, name, sources, sharded=False):
        self.name = name
        self.sources = sources  # list of (path, fmt, comp)
        self.sharded = sharded
        self._loaded = False
        self.columns = None
        self.rows = None

    @property
    def path(self):
        return self.sources[0][0] if self.sources else self.name

    def load(self):
        if self._loaded:
            return
        header = None
        raw = []
        first_path = None
        for path, fmt, comp in self.sources:
            try:
                if self.sharded and _is_blank_file(path, comp):
                    continue
                cols, rows = read_source(path, fmt, comp)
            except QueryError:
                raise
            except (OSError, UnicodeDecodeError, csv.Error, EOFError, ValueError) as e:
                raise QueryError("Failed to read %s: %s" % (path, e))
            if self.sharded and not cols and not rows:
                continue
            if header is None:
                header = cols
                first_path = path
            elif cols != header and self.sharded and _aligns(header, cols, fmt):
                idx = {c: i for i, c in enumerate(cols)}
                rows = [[r[idx[c]] if c in idx else None for c in header] for r in rows]
            elif cols != header:
                raise QueryError(
                    "Column mismatch for table '%s': %s has columns [%s] but %s has columns [%s]"
                    % (self.name, first_path, ", ".join(header), path, ", ".join(cols))
                )
            raw.extend([to_cell(v) for v in r] for r in rows)
        if header is None:
            header = []
        if len(set(header)) != len(header):
            raise QueryError("Duplicate column names in table: %s" % self.name)
        # infer column types
        conv = []
        for i in range(len(header)):
            vals = [r[i] for r in raw if r[i] is not None]
            kind = "int"
            for v in vals:
                if isinstance(v, int):
                    continue
                if isinstance(v, Decimal):
                    if kind == "int":
                        kind = "dec"
                    continue
                s = v.strip()
                if INT_RE.match(s):
                    continue
                if NUM_RE.match(s):
                    if kind == "int":
                        kind = "dec"
                    continue
                kind = "str"
                break
            if not vals:
                kind = "str"
            conv.append(kind)
        rows = []
        for r in raw:
            out = []
            for i, v in enumerate(r):
                t = conv[i]
                if v is None:
                    out.append(None)
                elif t == "str":
                    out.append(fmt_raw(v))
                elif t == "int":
                    out.append(v if isinstance(v, int) else int(v.strip()))
                else:
                    if isinstance(v, Decimal):
                        out.append(v)
                    elif isinstance(v, int):
                        out.append(Decimal(v))
                    else:
                        out.append(Decimal(v.strip()))
            rows.append(out)
        self.columns = header
        self.rows = rows
        self._loaded = True


def _is_blank_file(path, comp):
    try:
        text = read_text(path, comp)
    except (OSError, UnicodeDecodeError, EOFError, ValueError):
        return False
    return text.strip() == ""


def _aligns(header, cols, fmt):
    if len(set(cols)) != len(cols):
        return False
    if set(cols) == set(header):
        return True
    # JSON records may omit keys that are null
    return fmt in (".json", ".jsonl") and set(cols) <= set(header)


def resolve_sharded(specs):
    import glob as globmod
    out = {}
    for spec in specs or []:
        if "=" not in spec:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        name, pattern = spec.split("=", 1)
        name = name.strip()
        if not name or not pattern:
            raise QueryError("Invalid --sharded value (expected <table>=<glob>): %s" % spec)
        paths = sorted(p for p in globmod.glob(pattern, recursive=True) if os.path.isfile(p))
        sources = []
        for p in paths:
            info = split_data_name(os.path.basename(p))
            if info is None:
                raise QueryError("Unsupported file format for shard: %s" % p)
            sources.append((p, info[1], info[2]))
        out[name.lower()] = Table(name, sources, sharded=True)
    return out


def fmt_raw(v):
    if isinstance(v, Decimal):
        return format(v, "f")
    return v if isinstance(v, str) else str(v)


def discover_tables(root):
    if not os.path.isdir(root):
        raise QueryError("Data directory not found: %s" % root)
    groups = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in sorted(filenames):
            info = split_data_name(fn)
            if info is None:
                continue
            base, fmt, comp = info
            path = os.path.join(dirpath, fn)
            name = table_name_for(root, path, base)
            key = name.lower()
            if key not in groups:
                groups[key] = (name, [])
            groups[key][1].append((path, fmt, comp))
    return {k: Table(name, srcs) for k, (name, srcs) in groups.items()}


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "NULL", "IS",
    "CROSS", "ALL", "IN", "BETWEEN", "WITH", "RECURSIVE", "UNION", "EXISTS",
    "CASE", "WHEN", "THEN", "ELSE", "END",
}


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind = kind  # KW, IDENT, QIDENT, STR, NUM, OP, EOF
        self.value = value
        self.pos = pos

    def __repr__(self):
        return "Tok(%s,%r)" % (self.kind, self.value)


def tokenize(sql):
    toks = []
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
            toks.append(Tok("STR", "".join(buf), i))
            i = j + 1
            continue
        if c == '"' or c == "`":
            j = sql.find(c, i + 1)
            if j < 0:
                raise QueryError("Unterminated quoted identifier")
            toks.append(Tok("QIDENT", sql[i + 1 : j], i))
            i = j + 1
            continue
        if c.isdigit():
            j = i
            while j < n and sql[j].isdigit():
                j += 1
            if j < n and sql[j] == "." and j + 1 < n and sql[j + 1].isdigit():
                j += 1
                while j < n and sql[j].isdigit():
                    j += 1
                toks.append(Tok("NUM", Decimal(sql[i:j]), i))
            else:
                toks.append(Tok("NUM", int(sql[i:j]), i))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            word = sql[i:j]
            if word.upper() in KEYWORDS:
                toks.append(Tok("KW", word.upper(), i))
            else:
                toks.append(Tok("IDENT", word, i))
            i = j
            continue
        two = sql[i : i + 2]
        if two in ("!=", "<>", "<=", ">=", "||"):
            toks.append(Tok("OP", "!=" if two == "<>" else two, i))
            i += 2
            continue
        if c in "=<>(),.*;-+/%":
            toks.append(Tok("OP", c, i))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok("EOF", None, n))
    return toks


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

AGG_FUNCS = {"COUNT", "SUM", "AVG", "MIN", "MAX"}
RANK_FUNCS = {"ROW_NUMBER", "RANK", "DENSE_RANK"}
WINDOW_FUNCS = AGG_FUNCS | RANK_FUNCS
SCALAR_FUNCS = {"COALESCE", "IFNULL", "NULLIF", "ABS", "ROUND", "UPPER", "LOWER", "LENGTH"}


class Node:
    src = None

    def text(self):
        return self.src or "?"


class Col(Node):
    def __init__(self, qual, name):
        self.qual = qual  # None or string
        self.name = name
        self.idx = None
        self.depth = 0

    def text(self):
        return self.name


class Lit(Node):
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value
        return str(self.value)


class Agg(Node):
    def __init__(self, func, arg, display, filt=None, distinct=False):
        self.func = func
        self.arg = arg  # None for COUNT(*)
        self.display = display
        self.filter = filt
        self.distinct = distinct

    def text(self):
        return self.display


class Window(Node):
    def __init__(self, func, arg, partition, order, frame, display):
        self.func = func
        self.arg = arg
        self.partition = partition
        self.order = order
        self.frame = frame
        self.display = display

    def text(self):
        return self.display


class Star(Node):
    def __init__(self, qual):
        self.qual = qual


class BinOp(Node):
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Neg(Node):
    def __init__(self, expr):
        self.expr = expr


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


class Case(Node):
    def __init__(self, operand, whens, else_):
        self.operand = operand
        self.whens = whens  # list of [cond, value]
        self.else_ = else_


class Func(Node):
    def __init__(self, name, args):
        self.name = name
        self.args = args


class SubNode(Node):
    """Base class of subquery expressions."""
    scope = None
    correlated = False
    cache_gen = None
    cache = None


class ScalarSub(SubNode):
    def __init__(self, stmt):
        self.stmt = stmt


class Exists(SubNode):
    def __init__(self, stmt, negate=False):
        self.stmt = stmt
        self.negate = negate


class InSub(SubNode):
    def __init__(self, left, stmt, negate):
        self.left = left
        self.stmt = stmt
        self.negate = negate


class QuantSub(SubNode):
    def __init__(self, op, quant, left, stmt):
        self.op = op
        self.quant = quant  # ALL / ANY
        self.left = left
        self.stmt = stmt


BOOL_OPS = {"AND", "OR", "=", "!=", "<", "<=", ">", ">="}


def children(e):
    if isinstance(e, Agg):
        return [x for x in (e.arg, e.filter) if x is not None]
    if isinstance(e, Window):
        return window_children(e)
    if isinstance(e, BinOp):
        return [e.left, e.right]
    if isinstance(e, (Neg, Not, IsNull)):
        return [e.expr]
    if isinstance(e, Like):
        return [e.expr, e.pattern]
    if isinstance(e, Case):
        out = [] if e.operand is None else [e.operand]
        for c, v in e.whens:
            out.extend([c, v])
        if e.else_ is not None:
            out.append(e.else_)
        return out
    if isinstance(e, Func):
        return list(e.args)
    if isinstance(e, (InSub, QuantSub)):
        return [e.left]
    return []


def map_children(e, f):
    """Replace each direct child c of e by f(c)."""
    if isinstance(e, Agg):
        if e.arg is not None:
            e.arg = f(e.arg)
        if e.filter is not None:
            e.filter = f(e.filter)
    elif isinstance(e, BinOp):
        e.left = f(e.left)
        e.right = f(e.right)
    elif isinstance(e, (Neg, Not, IsNull)):
        e.expr = f(e.expr)
    elif isinstance(e, Like):
        e.expr = f(e.expr)
        e.pattern = f(e.pattern)
    elif isinstance(e, Case):
        if e.operand is not None:
            e.operand = f(e.operand)
        e.whens = [[f(c), f(v)] for c, v in e.whens]
        if e.else_ is not None:
            e.else_ = f(e.else_)
    elif isinstance(e, Func):
        e.args = [f(a) for a in e.args]
    elif isinstance(e, (InSub, QuantSub)):
        e.left = f(e.left)


class TableRef:
    def __init__(self, name, alias, stmt=None):
        self.name = name  # None for derived tables
        self.alias = alias
        self.stmt = stmt


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias)
        self.from_table = None  # TableRef or None
        self.joins = []  # (type, TableRef, on_expr or None)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None
        self.ctes = []
        self.recursive = False


class Union:
    def __init__(self, parts, alls):
        self.parts = parts  # list of Query
        self.alls = alls  # list of bool (UNION ALL?) between parts
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = []
        self.recursive = False


class CTE:
    def __init__(self, name, columns, stmt):
        self.name = name
        self.columns = columns
        self.stmt = stmt


def stmt_queries(stmt):
    return stmt.parts if isinstance(stmt, Union) else [stmt]


def stmt_tables(stmt, out=None):
    """Collect lower-case table names referenced anywhere in a statement."""
    if out is None:
        out = set()
    for c in stmt.ctes:
        stmt_tables(c.stmt, out)
    exprs = [e for e, _ in stmt.order_by]
    for q in stmt_queries(stmt):
        refs = ([q.from_table] if q.from_table is not None else []) + [j[1] for j in q.joins]
        for r in refs:
            if r.stmt is not None:
                stmt_tables(r.stmt, out)
            else:
                out.add(r.name.lower())
        exprs.extend(e for e, _ in q.select)
        exprs.extend(j[2] for j in q.joins if j[2] is not None)
        exprs.extend(x for x in (q.where, q.having) if x is not None)
        exprs.extend(q.group_by)
        if q is not stmt:
            exprs.extend(e for e, _ in q.order_by)
    stack = list(exprs)
    while stack:
        e = stack.pop()
        if isinstance(e, SubNode):
            stmt_tables(e.stmt, out)
        stack.extend(children(e))
    return out


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.toks = tokenize(sql)
        self.i = 0
        self.sub_depth = 0
        self.sub_aliases = set()  # aliases declared inside subqueries / CTEs

    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "KW" and t.value in kws

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "OP" and t.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            self.i += 1
            return True
        return False

    def accept_op(self, op):
        if self.at_op(op):
            self.i += 1
            return True
        return False

    def expect_kw(self, kw):
        if not self.accept_kw(kw):
            self.error("Expected %s" % kw)

    def expect_op(self, op):
        if not self.accept_op(op):
            self.error("Expected '%s'" % op)

    def error(self, msg):
        t = self.peek()
        near = "end of query" if t.kind == "EOF" else repr(str(t.value))
        raise QueryError("Syntax error: %s near %s" % (msg, near))

    def ident(self):
        t = self.peek()
        if t.kind in ("IDENT", "QIDENT"):
            self.i += 1
            return t.value
        self.error("Expected identifier")

    def at_ident(self, *words):
        t = self.peek()
        return t.kind == "IDENT" and t.value.upper() in words

    def src_between(self, start):
        a = self.toks[start].pos
        b = self.toks[self.i].pos
        s = re.sub(r"\s+", " ", self.sql[a:b].strip())
        return s.replace("( ", "(").replace(" )", ")")

    # ---------------- statements ----------------

    def parse(self):
        stmt = self.statement()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            self.error("Unexpected token")
        return stmt

    def at_subquery(self):
        """At '(' followed by SELECT / WITH."""
        return self.at_op("(") and self.peek(1).kind == "KW" and self.peek(1).value in ("SELECT", "WITH")

    def subquery(self):
        self.expect_op("(")
        self.sub_depth += 1
        try:
            s = self.statement()
        finally:
            self.sub_depth -= 1
        self.expect_op(")")
        return s

    def statement(self):
        ctes = []
        recursive = False
        if self.accept_kw("WITH"):
            recursive = self.accept_kw("RECURSIVE")
            seen = set()
            while True:
                ctes.append(self.cte_def(seen))
                if not self.accept_op(","):
                    break
            if not self.at_kw("SELECT"):
                t = self.peek()
                near = "end of query" if t.kind == "EOF" else repr(str(t.value))
                raise CteError("INVALID_CTE_SYNTAX", "Expected SELECT after WITH clause near %s" % near)
        stmt = self.union_stmt()
        stmt.ctes = ctes
        stmt.recursive = recursive
        return stmt

    def cte_def(self, seen):
        try:
            t = self.peek()
            if t.kind not in ("IDENT", "QIDENT"):
                self.error("Expected CTE name")
            name = self.ident()
            if name.lower() in seen:
                raise CteError("INVALID_CTE_SYNTAX", "Duplicate CTE name: %s" % name)
            seen.add(name.lower())
            cols = None
            if self.accept_op("("):
                cols = [self.ident()]
                while self.accept_op(","):
                    cols.append(self.ident())
                self.expect_op(")")
                if len(set(c.lower() for c in cols)) != len(cols):
                    raise CteError("INVALID_CTE_SYNTAX", "Duplicate column name in CTE %s" % name)
            self.expect_kw("AS")
            if not self.at_subquery():
                self.error("Expected '(' SELECT ... ')' in CTE definition")
            self.sub_depth += 1
            try:
                self.next()
                stmt = self.statement()
                self.expect_op(")")
            finally:
                self.sub_depth -= 1
            return CTE(name, cols, stmt)
        except (CteError, WindowError, SubqueryError):
            raise
        except QueryError as e:
            raise CteError("INVALID_CTE_SYNTAX", str(e))

    def union_stmt(self):
        parts = [self.select_core()]
        alls = []
        while self.accept_kw("UNION"):
            alls.append(self.accept_kw("ALL"))
            parts.append(self.select_core())
        stmt = parts[0] if len(parts) == 1 else Union(parts, alls)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            stmt.order_by.append(self.order_item())
            while self.accept_op(","):
                stmt.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            stmt.limit = self.nonneg_int()
        if self.accept_kw("OFFSET"):
            stmt.offset = self.nonneg_int()
        return stmt

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select.append(self.select_item())
        while self.accept_op(","):
            q.select.append(self.select_item())
        if self.accept_kw("FROM"):
            q.from_table = self.table_ref()
            while True:
                jt = None
                if self.accept_op(","):
                    q.joins.append(("CROSS", self.table_ref(), None))
                    continue
                if self.at_kw("CROSS"):
                    self.next()
                    self.expect_kw("JOIN")
                    q.joins.append(("CROSS", self.table_ref(), None))
                    continue
                if self.at_kw("INNER"):
                    self.next()
                    jt = "INNER"
                elif self.at_kw("LEFT", "RIGHT", "FULL"):
                    jt = self.next().value
                    self.accept_kw("OUTER")
                elif self.at_kw("JOIN"):
                    jt = "INNER"
                if jt is None:
                    break
                self.expect_kw("JOIN")
                tref = self.table_ref()
                self.expect_kw("ON")
                on = self.bool_expr()
                q.joins.append((jt, tref, on))
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.value_expr())
            while self.accept_op(","):
                q.group_by.append(self.value_expr())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        return q

    def nonneg_int(self):
        t = self.peek()
        if t.kind == "NUM" and isinstance(t.value, int):
            self.i += 1
            return t.value
        self.error("Expected non-negative integer")

    def opt_alias(self):
        if self.accept_kw("AS"):
            return self.ident()
        if self.peek().kind in ("IDENT", "QIDENT"):
            return self.ident()
        return None

    def table_ref(self):
        if self.at_subquery():
            stmt = self.subquery()
            alias = self.opt_alias()
            if alias is None:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Derived table subquery in FROM requires an alias")
            if self.sub_depth > 0:
                self.sub_aliases.add(alias.lower())
            return TableRef(None, alias, stmt)
        parts = [self.ident()]
        while self.at_op("."):
            self.next()
            parts.append(self.ident())
        name = ".".join(parts)
        alias = self.opt_alias()
        if self.sub_depth > 0:
            self.sub_aliases.add((alias or name).lower())
        return TableRef(name, alias)

    def column_ref(self):
        parts = [self.ident()]
        while self.at_op("."):
            self.next()
            if self.at_op("*"):
                self.error("Unexpected '*'")
            parts.append(self.ident())
        if len(parts) == 1:
            return Col(None, parts[0])
        return Col(".".join(parts[:-1]), parts[-1])

    def select_item(self):
        if self.at_op("*"):
            self.next()
            return (Star(None), None)
        j = self.i
        if self.peek().kind in ("IDENT", "QIDENT"):
            parts = []
            k = j
            ok = False
            while self.toks[k].kind in ("IDENT", "QIDENT"):
                parts.append(self.toks[k].value)
                if self.toks[k + 1].kind == "OP" and self.toks[k + 1].value == ".":
                    if self.toks[k + 2].kind == "OP" and self.toks[k + 2].value == "*":
                        ok = True
                        k += 3
                        break
                    k += 2
                else:
                    break
            if ok:
                self.i = k
                return (Star(".".join(parts)), None)
        expr = self.bool_expr(allow_bare=True)
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind == "STR":
                self.next()
                alias = t.value
            else:
                alias = self.ident()
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        return (expr, alias)

    def order_item(self):
        expr = self.value_expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        if self.at_ident("NULLS") and self.peek(1).kind == "IDENT" and \
                self.peek(1).value.upper() in ("FIRST", "LAST"):
            self.next()
            self.next()
        return (expr, desc)

    # ---------------- boolean expressions ----------------

    def bool_expr(self, allow_bare=False):
        start = self.i
        left = self.and_expr(allow_bare)
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.and_expr(False))
            left.src = self.src_between(start)
        return left

    def and_expr(self, allow_bare):
        start = self.i
        left = self.not_expr(allow_bare)
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.not_expr(False))
            left.src = self.src_between(start)
        return left

    def not_expr(self, allow_bare):
        start = self.i
        if self.accept_kw("NOT"):
            if self.at_kw("EXISTS"):
                self.next()
                e = Exists(self.subquery_paren("EXISTS"), True)
            else:
                e = Not(self.not_expr(False))
            e.src = self.src_between(start)
            return e
        return self.predicate(allow_bare)

    def subquery_paren(self, what):
        if not self.at_subquery():
            self.error("Expected subquery after %s" % what)
        return self.subquery()

    def predicate(self, allow_bare):
        start = self.i
        left = self.value_expr()
        e = self.predicate_rest(left)
        if e is None:
            if not allow_bare and (isinstance(left, (Col, Lit, Neg)) or (
                    isinstance(left, BinOp) and left.op not in BOOL_OPS)):
                self.error("Expected comparison operator")
            return left
        e.src = self.src_between(start)
        return e

    def predicate_rest(self, left):
        t = self.peek()
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.next()
            q = None
            if self.at_kw("ALL"):
                q = "ALL"
            elif self.at_ident("ANY", "SOME"):
                q = "ANY"
            if q is not None and self.peek(1).kind == "OP" and self.peek(1).value == "(":
                self.next()
                return QuantSub(t.value, q, left, self.subquery_paren(q))
            right = self.value_expr()
            return BinOp(t.value, left, right)
        negate = False
        if self.at_kw("NOT") and self.peek(1).kind == "KW" and self.peek(1).value in ("LIKE", "IN", "BETWEEN"):
            self.next()
            negate = True
        if self.accept_kw("IN"):
            if self.at_subquery():
                return InSub(left, self.subquery(), negate)
            self.expect_op("(")
            items = [self.value_expr()]
            while self.at_op(","):
                self.next()
                items.append(self.value_expr())
            self.expect_op(")")
            e = None
            for it in items:
                cmp_ = BinOp("=", copy.deepcopy(left), it)
                e = cmp_ if e is None else BinOp("OR", e, cmp_)
            return Not(e) if negate else e
        if self.accept_kw("BETWEEN"):
            lo = self.value_expr()
            self.expect_kw("AND")
            hi = self.value_expr()
            e = BinOp("AND", BinOp(">=", copy.deepcopy(left), lo), BinOp("<=", copy.deepcopy(left), hi))
            return Not(e) if negate else e
        if self.accept_kw("LIKE"):
            pat = self.value_expr()
            return Like(left, pat, negate)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return None

    # ---------------- value expressions ----------------

    def value_expr(self):
        start = self.i
        left = self.mul_expr()
        while self.at_op("+", "-", "||"):
            op = self.next().value
            left = BinOp(op, left, self.mul_expr())
            left.src = self.src_between(start)
        return left

    def mul_expr(self):
        start = self.i
        left = self.unary_expr()
        while self.at_op("*", "/", "%"):
            op = self.next().value
            left = BinOp(op, left, self.unary_expr())
            left.src = self.src_between(start)
        return left

    def unary_expr(self):
        t = self.peek()
        if t.kind == "OP" and t.value in ("-", "+"):
            start = self.i
            self.next()
            n = self.peek()
            if n.kind == "NUM":
                self.next()
                e = Lit(-n.value if t.value == "-" else n.value)
            else:
                inner = self.unary_expr()
                e = Neg(inner) if t.value == "-" else inner
            e.src = self.src_between(start)
            return e
        start = self.i
        e = self.primary()
        if e.src is None:
            e.src = self.src_between(start)
        return e

    def primary(self):
        t = self.peek()
        if t.kind == "STR":
            self.next()
            return Lit(t.value)
        if t.kind == "NUM":
            self.next()
            return Lit(t.value)
        if t.kind == "KW" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "KW" and t.value == "CASE":
            return self.case_expr()
        if t.kind == "KW" and t.value == "EXISTS":
            self.next()
            return Exists(self.subquery_paren("EXISTS"))
        if t.kind == "OP" and t.value == "(":
            if self.at_subquery():
                return ScalarSub(self.subquery())
            self.next()
            e = self.bool_expr(allow_bare=True)
            self.expect_op(")")
            return e
        if t.kind == "IDENT" and self.peek(1).kind == "OP" and self.peek(1).value == "(":
            u = t.value.upper()
            if u in WINDOW_FUNCS:
                return self.func_call()
            if u in SCALAR_FUNCS:
                self.next()
                self.next()
                args = []
                if not self.at_op(")"):
                    args.append(self.bool_expr(allow_bare=True))
                    while self.accept_op(","):
                        args.append(self.bool_expr(allow_bare=True))
                self.expect_op(")")
                return Func(u, args)
            raise QueryError("Unsupported function: %s" % t.value)
        if t.kind in ("IDENT", "QIDENT"):
            return self.column_ref()
        self.error("Expected expression")

    def case_expr(self):
        self.expect_kw("CASE")
        operand = None
        if not self.at_kw("WHEN"):
            operand = self.value_expr()
        whens = []
        while self.accept_kw("WHEN"):
            c = self.bool_expr(allow_bare=True)
            self.expect_kw("THEN")
            v = self.bool_expr(allow_bare=True)
            whens.append([c, v])
        if not whens:
            self.error("Expected WHEN")
        else_ = None
        if self.accept_kw("ELSE"):
            else_ = self.bool_expr(allow_bare=True)
        self.expect_kw("END")
        return Case(operand, whens, else_)

    # function calls / window functions
    def at_over(self):
        t = self.peek()
        if t.kind != "IDENT" or t.value.upper() != "OVER":
            return False
        n = self.peek(1)
        if n.kind == "EOF" or (n.kind == "KW" and n.value == "FROM") or (
            n.kind == "OP" and n.value in (",", ";")
        ):
            return False
        return True

    def func_call(self):
        t = self.next()
        self.next()  # '('
        func = t.value.upper()
        fstart = t.pos
        arg = None
        if func in RANK_FUNCS:
            if not self.at_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", "%s() does not take arguments" % func)
            self.next()
            if not self.at_over():
                raise WindowError("INVALID_WINDOW_SPEC", "%s() requires an OVER clause" % func)
        else:
            distinct = False
            if self.at_op("*"):
                if func != "COUNT":
                    self.error("Only COUNT accepts '*'")
                self.next()
                self.expect_op(")")
                argtext = "*"
            else:
                if self.accept_kw("DISTINCT"):
                    distinct = True
                start = self.peek().pos
                arg = self.value_expr()
                if contains_window(arg):
                    raise WindowError(
                        "NESTED_WINDOW_ERROR",
                        "Window functions cannot be nested inside %s()" % func,
                    )
                end = self.peek().pos
                self.expect_op(")")
                argtext = re.sub(r"\s+", " ", self.sql[start:end].strip())
                if distinct:
                    argtext = "DISTINCT " + argtext
            display = "%s(%s)" % (t.value, argtext)
            if not self.at_over():
                if arg is not None and contains_agg(arg):
                    raise QueryError("Nested aggregate functions are not supported: %s" % display)
                filt = None
                if self.at_ident("FILTER") and self.peek(1).kind == "OP" and self.peek(1).value == "(":
                    self.next()
                    self.next()
                    self.expect_kw("WHERE")
                    filt = self.bool_expr()
                    if contains_agg(filt) or contains_window(filt):
                        raise QueryError("Aggregates are not allowed in FILTER")
                    self.expect_op(")")
                    end = self.toks[self.i - 1].pos + 1
                    display = re.sub(r"\s+", " ", self.sql[fstart:end].strip())
                    display = display.replace("( ", "(").replace(" )", ")")
                return Agg(func, arg, display, filt, distinct)
            if distinct:
                raise WindowError("INVALID_WINDOW_SPEC", "DISTINCT is not supported in window functions")
        self.next()  # OVER
        if not self.at_op("("):
            raise WindowError("INVALID_WINDOW_SPEC", "Expected '(' after OVER")
        self.next()
        try:
            partition, order, frame = self.window_spec()
        except WindowError:
            raise
        except QueryError as e:
            raise WindowError("INVALID_WINDOW_SPEC", str(e))
        end = self.toks[self.i - 1].pos + 1
        display = re.sub(r"\s+", " ", self.sql[fstart:end].strip())
        display = display.replace("( ", "(").replace(" )", ")")
        if self.at_over():
            raise WindowError("INVALID_WINDOW_SPEC", "Multiple OVER clauses")
        return Window(func, arg, partition, order, frame, display)

    def window_expr(self):
        e = self.value_expr()
        if contains_window(e):
            raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested in a window specification")
        return e

    def window_spec(self):
        partition, order, frame = [], [], None
        if self.at_ident("PARTITION"):
            self.next()
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after PARTITION")
            partition.append(self.window_expr())
            while self.accept_op(","):
                partition.append(self.window_expr())
        if self.accept_kw("ORDER"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "Expected BY after ORDER")
            while True:
                e = self.window_expr()
                desc = False
                if self.accept_kw("DESC"):
                    desc = True
                else:
                    self.accept_kw("ASC")
                if self.at_ident("NULLS") and self.peek(1).kind == "IDENT" and \
                        self.peek(1).value.upper() in ("FIRST", "LAST"):
                    self.next()
                    self.next()
                order.append((e, desc))
                if not self.accept_op(","):
                    break
        if self.at_ident("ROWS", "RANGE"):
            frame = self.frame_clause(order)
        elif self.at_kw("BETWEEN") or self.at_ident("UNBOUNDED", "CURRENT", "PRECEDING", "FOLLOWING",
                                                    "GROUPS"):
            raise WindowError("FRAME_ERROR", "Invalid frame clause")
        if not self.accept_op(")"):
            t = self.peek()
            near = "end of query" if t.kind == "EOF" else repr(str(t.value))
            raise WindowError("INVALID_WINDOW_SPEC", "Unexpected token in window specification near %s" % near)
        return partition, order, frame

    def frame_bound(self, mode):
        t = self.peek()
        if self.at_ident("UNBOUNDED"):
            self.next()
            if self.at_ident("PRECEDING"):
                self.next()
                return ("UP", None)
            if self.at_ident("FOLLOWING"):
                self.next()
                return ("UF", None)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.at_ident("CURRENT"):
            self.next()
            if not self.at_ident("ROW"):
                raise WindowError("FRAME_ERROR", "Expected ROW after CURRENT")
            self.next()
            return ("CR", None)
        if t.kind == "NUM":
            self.next()
            n = t.value
            if mode == "ROWS" and not isinstance(n, int):
                raise WindowError("FRAME_ERROR", "ROWS frame offset must be a non-negative integer")
            if self.at_ident("PRECEDING"):
                self.next()
                return ("NP", n)
            if self.at_ident("FOLLOWING"):
                self.next()
                return ("NF", n)
            raise WindowError("FRAME_ERROR", "Expected PRECEDING or FOLLOWING after frame offset")
        if t.kind == "OP" and t.value in ("-", "+"):
            raise WindowError("FRAME_ERROR", "Frame offset must be a non-negative number")
        raise WindowError("FRAME_ERROR", "Invalid frame bound")

    FRAME_LEVEL = {"UP": 0, "NP": 1, "CR": 2, "NF": 3, "UF": 4}

    def frame_clause(self, order):
        mode = self.next().value.upper()
        if self.accept_kw("BETWEEN"):
            start = self.frame_bound(mode)
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "Expected AND in frame BETWEEN clause")
            end = self.frame_bound(mode)
        else:
            start = self.frame_bound(mode)
            end = ("CR", None)
        if start[0] == "UF":
            raise WindowError("FRAME_ERROR", "Frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == "UP":
            raise WindowError("FRAME_ERROR", "Frame end cannot be UNBOUNDED PRECEDING")
        if self.FRAME_LEVEL[start[0]] > self.FRAME_LEVEL[end[0]]:
            raise WindowError("FRAME_ERROR", "Frame start cannot be after frame end")
        if mode == "RANGE" and (start[0] in ("NP", "NF") or end[0] in ("NP", "NF")):
            if len(order) != 1:
                raise WindowError("FRAME_ERROR", "RANGE with offset requires exactly one ORDER BY expression")
        return (mode, start, end)


# --------------------------------------------------------------------------
# Evaluation helpers
# --------------------------------------------------------------------------


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def coerce_pair(a, b):
    if is_num(a) and isinstance(b, str):
        try:
            return a, Decimal(b.strip())
        except InvalidOperation:
            return str(a), b
    if isinstance(a, str) and is_num(b):
        try:
            return Decimal(a.strip()), b
        except InvalidOperation:
            return a, str(b)
    return a, b


def compare(op, a, b):
    if a is None or b is None:
        return None
    a, b = coerce_pair(a, b)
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
    raise QueryError("Unknown operator %s" % op)


def to_number(v):
    if is_num(v):
        return v
    if isinstance(v, str):
        s = v.strip()
        if INT_RE.match(s):
            return int(s)
        try:
            return Decimal(s)
        except InvalidOperation:
            pass
    raise QueryError("Arithmetic on non-numeric value: %r" % (v,))


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "||":
        return fmt(a) + fmt(b)
    a = to_number(a)
    b = to_number(b)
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
        return avg_value(a, b)
    if op == "%":
        if b == 0:
            return None
        r = Decimal(a) % Decimal(b)
        if isinstance(a, int) and isinstance(b, int):
            return int(r)
        return r
    raise QueryError("Unknown operator %s" % op)


_like_cache = {}


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    value = fmt(value)
    pattern = fmt(pattern)
    rx = _like_cache.get(pattern)
    if rx is None:
        buf = []
        for ch in pattern:
            if ch == "%":
                buf.append(".*")
            elif ch == "_":
                buf.append(".")
            else:
                buf.append(re.escape(ch))
        rx = re.compile("^" + "".join(buf) + "$", re.DOTALL)
        _like_cache[pattern] = rx
    return rx.match(value) is not None


def sort_key(v):
    # Order: numbers, then strings; None handled separately.
    if is_num(v):
        return (0, v, "")
    return (1, 0, str(v))


def window_children(w):
    out = []
    if w.arg is not None:
        out.append(w.arg)
    out.extend(w.partition)
    out.extend(e for e, _ in w.order)
    return out


def contains_window(e):
    if isinstance(e, Window):
        return True
    return any(contains_window(c) for c in children(e))


def collect_windows(e, out):
    if isinstance(e, Window):
        if all(w is not e for w in out):
            out.append(e)
        return
    for c in children(e):
        collect_windows(c, out)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    return any(contains_agg(c) for c in children(e))


def iter_cols(e, inside_agg=False):
    """Yield (Col, inside_agg) for every column reference (not inside subqueries)."""
    if isinstance(e, Col):
        yield e, inside_agg
        return
    sub = inside_agg or isinstance(e, Agg)
    for c in children(e):
        for x in iter_cols(c, sub):
            yield x


# --------------------------------------------------------------------------
# Executor
# --------------------------------------------------------------------------

MAX_RECURSION = 1000
MAX_RECURSIVE_ROWS = 1000000


class MemTable:
    """In-memory result set used for CTEs and derived tables."""

    def __init__(self, name, columns, rows, kind):
        self.name = name
        self.columns = list(columns)
        self.rows = rows
        self.kind = kind  # 'cte' / 'derived' / 'dual'

    def load(self):
        pass


class Schema:
    """Combined column schema of the FROM clause of one query level."""

    def __init__(self, parent=None, ctx="top", sub_aliases=()):
        self.cols = []  # (quals(set of lowercase), colname)
        self.bindings = []  # list of (quals, table, start)
        self.parent = parent
        self.ctx = ctx
        self.sub_aliases = sub_aliases

    def add_source(self, quals, table):
        start = len(self.cols)
        for c in table.columns:
            self.cols.append((quals, c))
        self.bindings.append((quals, table, start))

    def has_qual(self, q):
        return any(q in quals for quals, _, _ in self.bindings)

    def local(self, col):
        name = col.name
        q = col.qual.lower() if col.qual is not None else None
        matches = []
        for idx, (quals, cname) in enumerate(self.cols):
            if q is not None and q not in quals:
                continue
            if cname == name:
                matches.append(idx)
        if not matches:
            for idx, (quals, cname) in enumerate(self.cols):
                if q is not None and q not in quals:
                    continue
                if cname.lower() == name.lower():
                    matches.append(idx)
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % self.full(col))
        return matches[0] if matches else None

    @staticmethod
    def full(col):
        return (col.qual + "." if col.qual else "") + col.name

    def resolve(self, col):
        idx = self.local(col)
        if idx is not None:
            return idx, 0
        full = self.full(col)
        q = col.qual.lower() if col.qual is not None else None
        if q is not None and self.has_qual(q):
            for quals, tab, _ in self.bindings:
                if q in quals and getattr(tab, "kind", None) == "derived":
                    raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                        "Column %s does not exist in derived table %s" % (col.name, col.qual))
            raise QueryError("Unknown column: %s" % full)
        if self.parent is not None:
            try:
                idx, d = self.parent.resolve(col)
            except SubqueryError as e:
                if e.kind == "CORRELATED_SUBQUERY_ERROR":
                    raise
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    "Cannot resolve column reference %s in subquery" % full)
            except QueryError:
                raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                    "Cannot resolve column reference %s in subquery" % full)
            return idx, d + 1
        if self.ctx == "derived":
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Cannot resolve column reference %s in derived table subquery" % full)
        if self.ctx == "sub":
            raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                "Cannot resolve column reference %s in subquery" % full)
        if q is not None and q in self.sub_aliases:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Table alias %s is only visible inside its subquery" % col.qual)
        if q is None and any(getattr(t, "kind", None) == "derived" for _, t, _ in self.bindings):
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Column %s does not exist in derived table" % col.name)
        if q is not None:
            raise QueryError("Unknown table or alias: %s" % col.qual)
        raise QueryError("Unknown column: %s" % full)


def row_key(row):
    return tuple(None if v is None else (("n", Decimal(v).normalize()) if is_num(v) else ("s", v))
                 for v in row)


class Executor:
    def __init__(self, tables, sub_aliases=()):
        self.tables = tables
        self.sub_aliases = set(sub_aliases)
        self.cte_stack = []
        self.outer_stack = []
        self.sub_stack = []
        self.gen = 0
        self.win_vals = {}
        self.cur_ctx = None

    # ------------------------------------------------------------------
    # Tables / CTEs
    # ------------------------------------------------------------------

    def real_table(self, name):
        t = self.tables.get(name.lower())
        if t is None:
            t = self.tables.get(name.replace(".", "_").lower()) if "." not in name else None
        return t

    def get_table(self, name):
        key = name.lower()
        for env in reversed(self.cte_stack):
            if key in env:
                return env[key]
        t = self.real_table(name)
        if t is None:
            if self.cte_stack:
                raise CteError("CTE_NOT_FOUND", "Table or CTE not found: %s" % name)
            raise QueryError("Unknown table: %s" % name)
        t.load()
        return t

    def run(self, stmt):
        return self.run_stmt(stmt, None, "top")

    def run_stmt(self, stmt, parent=None, ctx="top"):
        if stmt.ctes:
            env = {}
            self.cte_stack.append(env)
            try:
                self.materialize(stmt, env)
                return self.run_body(stmt, parent, ctx)
            finally:
                self.cte_stack.pop()
        return self.run_body(stmt, parent, ctx)

    def run_body(self, stmt, parent, ctx):
        if isinstance(stmt, Union):
            return self.run_union(stmt, parent, ctx)
        return self.run_select(stmt, parent, ctx)

    def materialize(self, stmt, env):
        ctes = stmt.ctes
        names = {c.name.lower(): c for c in ctes}
        deps = {}
        selfref = {}
        for c in ctes:
            key = c.name.lower()
            refs = stmt_tables(c.stmt) & set(names)
            selfref[key] = key in refs
            refs.discard(key)
            if selfref[key] and not stmt.recursive:
                if self.real_table(c.name) is None and not any(key in e for e in self.cte_stack[:-1]):
                    raise CteError("CYCLIC_REFERENCE",
                                   "CTE %s references itself (use WITH RECURSIVE)" % c.name)
                selfref[key] = False  # refers to the outer table of the same name
            deps[key] = refs
        order = []
        state = {}

        def visit(k, path):
            st = state.get(k)
            if st == 2:
                return
            if st == 1:
                cyc = path[path.index(k):] + [k]
                raise CteError("CYCLIC_REFERENCE",
                               "Cyclic reference between CTEs: %s"
                               % " -> ".join(names[x].name for x in cyc))
            state[k] = 1
            for d in sorted(deps[k], key=lambda x: [c.name.lower() for c in ctes].index(x)):
                visit(d, path + [k])
            state[k] = 2
            order.append(k)

        for c in ctes:
            visit(c.name.lower(), [])
        for k in order:
            c = names[k]
            if selfref[k]:
                env[k] = self.build_recursive(c, env)
            else:
                h, rows = self.run_stmt(c.stmt, None, "cte")
                env[k] = self.make_cte(c, h, rows)

    @staticmethod
    def cte_headers(c, h):
        if c.columns is not None:
            if len(c.columns) != len(h):
                raise CteError("INVALID_CTE_SYNTAX",
                               "CTE %s has %d columns but its column list names %d"
                               % (c.name, len(h), len(c.columns)))
            return list(c.columns)
        return list(h)

    def make_cte(self, c, h, rows):
        return MemTable(c.name, self.cte_headers(c, h), rows, "cte")

    def build_recursive(self, c, env):
        key = c.name.lower()
        body = c.stmt
        if not isinstance(body, Union) or body.ctes:
            raise CteError("INVALID_CTE_SYNTAX",
                           "Recursive CTE %s must have the form: anchor UNION [ALL] recursive_member" % c.name)
        refs = [key in stmt_tables(p) for p in body.parts]
        if refs[0]:
            raise CteError("INVALID_CTE_SYNTAX",
                           "The anchor member of recursive CTE %s must not reference itself" % c.name)
        anchors = [p for p, r in zip(body.parts, refs) if not r]
        recs = [p for p, r in zip(body.parts, refs) if r]
        union_all = all(body.alls)
        headers = None
        rows = []
        for p in anchors:
            h, rs = self.run_select(p, None, "cte")
            if headers is None:
                headers = h
            elif len(h) != len(headers):
                raise CteError("INVALID_CTE_SYNTAX",
                               "Members of recursive CTE %s have different column counts" % c.name)
            rows.extend(rs)
        headers = self.cte_headers(c, headers)
        seen = set()
        if not union_all:
            uniq = []
            for r in rows:
                k = row_key(r)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            rows = uniq
        result = list(rows)
        working = rows
        iteration = 0
        while working:
            iteration += 1
            if iteration > MAX_RECURSION:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %s exceeded maximum recursion depth of %d"
                               % (c.name, MAX_RECURSION))
            env[key] = MemTable(c.name, headers, working, "cte")
            self.gen += 1
            new = []
            for p in recs:
                h, rs = self.run_select(p, None, "cte")
                if len(h) != len(headers):
                    raise CteError("INVALID_CTE_SYNTAX",
                                   "Members of recursive CTE %s have different column counts" % c.name)
                new.extend(rs)
            if not union_all:
                uniq = []
                for r in new:
                    k = row_key(r)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(r)
                new = uniq
            result.extend(new)
            if len(result) > MAX_RECURSIVE_ROWS:
                raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                               "Recursive CTE %s produced too many rows" % c.name)
            working = new
        env.pop(key, None)
        self.gen += 1
        return MemTable(c.name, headers, result, "cte")

    # ------------------------------------------------------------------
    # UNION
    # ------------------------------------------------------------------

    def run_union(self, stmt, parent, ctx):
        headers = None
        rows = []
        for i, p in enumerate(stmt.parts):
            h, rs = self.run_select(p, parent, ctx)
            if headers is None:
                headers = h
            elif len(h) != len(headers):
                raise QueryError("Each UNION query must have the same number of columns")
            rows = rows + rs
            if i > 0 and not stmt.alls[i - 1]:
                seen = set()
                uniq = []
                for r in rows:
                    k = row_key(r)
                    if k not in seen:
                        seen.add(k)
                        uniq.append(r)
                rows = uniq
        if stmt.order_by:
            positions = []
            for expr, desc in stmt.order_by:
                pos = None
                if isinstance(expr, Lit) and isinstance(expr.value, int):
                    if expr.value < 1 or expr.value > len(headers):
                        raise QueryError("ORDER BY position %d is out of range" % expr.value)
                    pos = expr.value - 1
                else:
                    name = expr.name if isinstance(expr, Col) else (expr.src or "")
                    for k, h in enumerate(headers):
                        if h == name:
                            pos = k
                            break
                    if pos is None:
                        for k, h in enumerate(headers):
                            if h.lower() == name.lower():
                                pos = k
                                break
                if pos is None:
                    raise QueryError("ORDER BY term does not match any column of the UNION result: %s"
                                     % expr.text())
                positions.append((pos, desc))
            items = rows
            for pos, desc in reversed(positions):
                nonnull = [r for r in items if r[pos] is not None]
                nulls = [r for r in items if r[pos] is None]
                nonnull.sort(key=lambda r: sort_key(r[pos]), reverse=desc)
                items = nonnull + nulls
            rows = items
        if stmt.offset:
            rows = rows[stmt.offset:]
        if stmt.limit is not None:
            rows = rows[: stmt.limit]
        return headers, rows

    # ------------------------------------------------------------------
    # SELECT
    # ------------------------------------------------------------------

    def resolve(self, col, schema):
        idx, depth = schema.resolve(col)
        col.idx = idx
        col.depth = depth
        if depth:
            for k in range(1, min(depth, len(self.sub_stack)) + 1):
                self.sub_stack[-k].correlated = True

    def bind(self, e, schema):
        if isinstance(e, Col):
            self.resolve(e, schema)
            return
        if isinstance(e, SubNode):
            e.scope = schema
        for c in children(e):
            self.bind(c, schema)

    def run_select(self, q, parent=None, ctx="top"):
        saved = (self.win_vals, self.cur_ctx)
        try:
            return self._run_select(q, parent, ctx)
        finally:
            self.win_vals, self.cur_ctx = saved

    def _run_select(self, q, parent, ctx):
        schema = Schema(parent, ctx, self.sub_aliases)
        sources = ([q.from_table] if q.from_table is not None else []) + [j[1] for j in q.joins]
        seen_quals = set()
        tables = []
        for ref in sources:
            if ref.stmt is not None:
                h, rs = self.run_stmt(ref.stmt, None, "derived")
                t = MemTable(ref.alias, h, rs, "derived")
                quals = {ref.alias.lower()}
                label = ref.alias
            else:
                t = self.get_table(ref.name)
                if ref.alias is not None:
                    quals = {ref.alias.lower()}
                else:
                    quals = {t.name.lower(), ref.name.lower()}
                label = ref.alias or ref.name
            if quals & seen_quals:
                raise QueryError("Duplicate table name or alias: %s" % label)
            seen_quals |= quals
            schema.add_source(quals, t)
            tables.append(t)

        # FROM + JOINs
        if tables:
            rows = [list(r) for r in tables[0].rows]
            width = len(tables[0].columns)
        else:
            rows = [[]]
            width = 0
        for (jt, _, on), t in zip(q.joins, tables[1:]):
            if on is not None:
                if contains_window(on):
                    raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in JOIN conditions")
                if contains_agg(on):
                    raise QueryError("Aggregates are not allowed in JOIN conditions")
                self.bind(on, schema)
                for c, _ in iter_cols(on):
                    if c.depth == 0 and c.idx >= width + len(t.columns):
                        raise QueryError("JOIN condition references a later table")
            rows = self.join(rows, width, t, jt, on)
            width += len(t.columns)

        if q.where is not None:
            if contains_window(q.where):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in WHERE")
            if contains_agg(q.where):
                raise QueryError("Aggregates are not allowed in WHERE")
            self.bind(q.where, schema)
            rows = [r for r in rows if self.eval(q.where, r) is True]

        # expand select list
        select = []  # (expr, header)
        for expr, alias in q.select:
            if isinstance(expr, Star):
                found = False
                for quals, tab, start in schema.bindings:
                    if expr.qual is not None and expr.qual.lower() not in quals:
                        continue
                    found = True
                    for k, cname in enumerate(tab.columns):
                        c = Col(None, cname)
                        c.idx = start + k
                        select.append((c, cname))
                if not found:
                    if expr.qual is not None:
                        raise QueryError("Unknown table or alias: %s" % expr.qual)
                    raise QueryError("SELECT * requires a FROM clause")
            else:
                self.bind(expr, schema)
                select.append((expr, alias if alias is not None else expr.text()))

        alias_map = {}
        for expr, header in select:
            alias_map.setdefault(header.lower(), expr)

        group_exprs = []
        for i, gc in enumerate(q.group_by):
            if isinstance(gc, Lit) and isinstance(gc.value, int):
                pos = gc.value
                if pos < 1 or pos > len(select):
                    raise QueryError("GROUP BY position %d is out of range" % pos)
                group_exprs.append(select[pos - 1][0])
                continue
            if isinstance(gc, Col):
                try:
                    self.resolve(gc, schema)
                except QueryError:
                    e = alias_map.get(gc.name.lower()) if gc.qual is None else None
                    if e is not None and not contains_agg(e) and not contains_window(e):
                        group_exprs.append(e)
                        continue
                    raise
                group_exprs.append(gc)
                continue
            if contains_agg(gc) or contains_window(gc):
                raise QueryError("Aggregates are not allowed in GROUP BY")
            self.bind(gc, schema)
            group_exprs.append(gc)

        def bind_with_alias(e):
            # Resolve column refs; fall back to select-list aliases.
            if isinstance(e, Col):
                if e.qual is None and e.name.lower() in alias_map:
                    try:
                        self.resolve(e, schema)
                        return e
                    except QueryError:
                        return alias_map[e.name.lower()]
                self.resolve(e, schema)
                return e
            if isinstance(e, (Agg, Window, Lit)):
                self.bind(e, schema)
                return e
            if isinstance(e, SubNode):
                e.scope = schema
            map_children(e, bind_with_alias)
            return e

        if q.having is not None and contains_window(q.having):
            raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in HAVING")
        having = bind_with_alias(q.having) if q.having is not None else None

        order = []
        for expr, desc in q.order_by:
            if isinstance(expr, Lit) and isinstance(expr.value, int):
                pos = expr.value
                if pos < 1 or pos > len(select):
                    raise QueryError("ORDER BY position %d is out of range" % pos)
                order.append((select[pos - 1][0], desc))
            elif isinstance(expr, Col) and expr.qual is None and expr.name.lower() in alias_map:
                order.append((alias_map[expr.name.lower()], desc))
            else:
                order.append((bind_with_alias(expr), desc))

        grouped = bool(group_exprs) or any(contains_agg(e) for e, _ in select) or (
            having is not None
        )
        if having is not None and not grouped:
            raise QueryError("HAVING requires GROUP BY or aggregates")

        if grouped:
            gidx = set(c.idx for c in group_exprs if isinstance(c, Col) and c.depth == 0)
            gtexts = set(g.src.lower() for g in group_exprs if g.src)
            gids = set(id(g) for g in group_exprs)

            def offending(e):
                if isinstance(e, (Agg, Lit)) or id(e) in gids:
                    return None
                if isinstance(e, Col):
                    if e.depth == 0 and e.idx not in gidx:
                        return e
                    return None
                if e.src and e.src.lower() in gtexts:
                    return None
                for c in children(e):
                    r = offending(c)
                    if r is not None:
                        return r
                return None

            for expr, header in select:
                if offending(expr) is not None:
                    raise QueryError(
                        "Column '%s' must appear in GROUP BY or be used in an aggregate" % header
                    )
            for e in ([having] if having is not None else []) + [e for e, _ in order]:
                c = offending(e)
                if c is not None:
                    raise QueryError(
                        "Column '%s' must appear in GROUP BY or be used in an aggregate" % c.name
                    )
            groups = {}
            order_keys = []
            for r in rows:
                k = tuple(self.eval(g, r) for g in group_exprs)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order_keys.append(k)
                g.append(r)
            if not group_exprs:
                order_keys = [()]
                groups = {(): rows}
            else:
                order_keys.sort(key=lambda k: tuple(
                    (1, (0, 0, "")) if v is None else (0, sort_key(v)) for v in k
                ))
            ctxs = []
            for k in order_keys:
                g = groups[k]
                rep = g[0] if g else [None] * width
                if having is not None and self.eval(having, rep, g) is not True:
                    continue
                ctxs.append((rep, g))
        else:
            ctxs = [(r, None) for r in rows]

        windows = []
        for e, _ in select:
            collect_windows(e, windows)
        for e, _ in order:
            collect_windows(e, windows)
        self.compute_windows(windows, ctxs)

        items = []
        for i, (r, g) in enumerate(ctxs):
            self.cur_ctx = i
            vals = [self.eval(e, r, g) for e, _ in select]
            self.cur_ctx = i
            okeys = [self.eval(e, r, g) for e, _ in order]
            items.append((vals, okeys))
        self.cur_ctx = None

        if q.distinct:
            seen = set()
            uniq = []
            for vals, okeys in items:
                k = row_key(vals)
                if k in seen:
                    continue
                seen.add(k)
                uniq.append((vals, okeys))
            items = uniq

        if order:
            # stable multi-key sort, NULLs last regardless of direction
            for pos in range(len(order) - 1, -1, -1):
                desc = order[pos][1]
                nonnull = [it for it in items if it[1][pos] is not None]
                nulls = [it for it in items if it[1][pos] is None]
                nonnull.sort(key=lambda it: sort_key(it[1][pos]), reverse=desc)
                items = nonnull + nulls

        result = [vals for vals, _ in items]
        off = q.offset or 0
        if off:
            result = result[off:]
        if q.limit is not None:
            result = result[: q.limit]
        headers = [h for _, h in select]
        return headers, result

    def join(self, left_rows, lwidth, table, jt, on):
        rwidth = len(table.columns)
        right_rows = table.rows
        out = []
        if on is None:
            for lr in left_rows:
                for rr in right_rows:
                    out.append(lr + list(rr))
            return out
        # try hash join for simple equality between left and right columns
        key = None
        if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) and isinstance(on.right, Col) \
                and on.left.depth == 0 and on.right.depth == 0:
            a, b = on.left.idx, on.right.idx
            if a < lwidth <= b:
                key = (a, b - lwidth)
            elif b < lwidth <= a:
                key = (b, a - lwidth)
        right_matched = [False] * len(right_rows)
        if key is not None:
            li, ri = key
            index = {}
            for j, rr in enumerate(right_rows):
                v = rr[ri]
                if v is None:
                    continue
                index.setdefault(self.hkey(v), []).append(j)
        for lr in left_rows:
            matched = False
            if key is not None:
                v = lr[li]
                cands = index.get(self.hkey(v), []) if v is not None else []
                for j in cands:
                    combined = lr + list(right_rows[j])
                    if self.eval(on, combined) is True:
                        out.append(combined)
                        matched = True
                        right_matched[j] = True
            else:
                for j, rr in enumerate(right_rows):
                    combined = lr + list(rr)
                    if self.eval(on, combined) is True:
                        out.append(combined)
                        matched = True
                        right_matched[j] = True
            if not matched and jt in ("LEFT", "FULL"):
                out.append(lr + [None] * rwidth)
        if jt in ("RIGHT", "FULL"):
            for j, rr in enumerate(right_rows):
                if not right_matched[j]:
                    out.append([None] * lwidth + list(rr))
        return out

    @staticmethod
    def hkey(v):
        if is_num(v):
            return ("n", Decimal(v).normalize())
        if isinstance(v, str):
            try:
                return ("n", Decimal(v.strip()).normalize())
            except InvalidOperation:
                return ("s", v)
        return ("o", v)

    # ------------------------------------------------------------------
    # Window functions
    # ------------------------------------------------------------------

    def compute_windows(self, windows, ctxs):
        self.win_vals = {}
        work = list(range(len(ctxs)))  # current row order, carried between windows
        for w in windows:
            vals = [None] * len(ctxs)
            pkeys = []
            okeys = []
            args = []
            for r, g in ctxs:
                pkeys.append(tuple(self.hkey(v) if v is not None else None
                                   for v in (self.eval(e, r, g) for e in w.partition)))
                okeys.append(tuple(self.eval(e, r, g) for e, _ in w.order))
                if w.arg is not None:
                    args.append(self.eval(w.arg, r, g))
            if w.func == "SUM" or w.func == "AVG":
                for v in args:
                    if v is not None and not is_num(v):
                        raise QueryError("%s requires a numeric column: %s" % (w.func, w.arg.text()))
            parts = {}
            porder = []
            for i in work:
                k = pkeys[i]
                p = parts.get(k)
                if p is None:
                    p = parts[k] = []
                    porder.append(k)
                p.append(i)
            new_work = []
            for k in porder:
                members = parts[k]
                if w.order:
                    members = self.sort_window(members, okeys, w.order)
                self.eval_partition(w, members, okeys, args, vals)
                new_work.extend(members)
            work = new_work
            self.win_vals[id(w)] = vals

    @staticmethod
    def sort_window(members, okeys, order):
        items = list(members)
        for pos in range(len(order) - 1, -1, -1):
            desc = order[pos][1]
            nonnull = [i for i in items if okeys[i][pos] is not None]
            nulls = [i for i in items if okeys[i][pos] is None]
            nonnull.sort(key=lambda i: sort_key(okeys[i][pos]), reverse=desc)
            items = nonnull + nulls
        return items

    def eval_partition(self, w, members, okeys, args, out):
        n = len(members)
        # peer groups (rows with equal ORDER BY keys)
        peer_start = [0] * n
        peer_end = [0] * n
        if w.order:
            s = 0
            while s < n:
                e = s
                while e + 1 < n and self.keys_equal(okeys[members[e + 1]], okeys[members[s]]):
                    e += 1
                for j in range(s, e + 1):
                    peer_start[j] = s
                    peer_end[j] = e
                s = e + 1
        else:
            for j in range(n):
                peer_start[j] = 0
                peer_end[j] = n - 1

        if w.func in RANK_FUNCS:
            dense = 0
            for j in range(n):
                if w.func == "ROW_NUMBER":
                    v = j + 1
                elif w.func == "RANK":
                    v = peer_start[j] + 1
                else:
                    if peer_start[j] == j:
                        dense += 1
                    v = dense
                out[members[j]] = v
            return

        frame = w.frame
        if frame is None:
            frame = ("RANGE", ("UP", None), ("CR", None))
        mode, start, end = frame
        bounds = []
        for j in range(n):
            if mode == "ROWS":
                lo = self.rows_bound(start, j, n)
                hi = self.rows_bound(end, j, n)
            else:
                lo = self.range_bound(start, j, n, members, okeys, w, peer_start, peer_end, True)
                hi = self.range_bound(end, j, n, members, okeys, w, peer_start, peer_end, False)
            lo = max(lo, 0)
            hi = min(hi, n - 1)
            bounds.append((lo, hi))

        vals = [args[i] for i in members] if w.arg is not None else None
        if w.func == "COUNT" and w.arg is None:
            for j, (lo, hi) in enumerate(bounds):
                out[members[j]] = max(0, hi - lo + 1)
            return
        if w.func in ("COUNT", "SUM", "AVG"):
            # prefix sums / counts over non-null values
            pc = [0] * (n + 1)
            ps = [0] * (n + 1)
            for j, v in enumerate(vals):
                pc[j + 1] = pc[j] + (0 if v is None else 1)
                ps[j + 1] = ps[j] + (0 if v is None else v)
            for j, (lo, hi) in enumerate(bounds):
                if hi < lo:
                    cnt, tot = 0, 0
                else:
                    cnt = pc[hi + 1] - pc[lo]
                    tot = ps[hi + 1] - ps[lo]
                if w.func == "COUNT":
                    res = cnt
                elif cnt == 0:
                    res = None
                elif w.func == "SUM":
                    res = normalize_sum(tot) if isinstance(tot, Decimal) else tot
                else:
                    res = avg_value(tot, cnt)
                out[members[j]] = res
            return
        # MIN / MAX
        pick = min if w.func == "MIN" else max
        cache = {}
        for j, (lo, hi) in enumerate(bounds):
            key = (lo, hi)
            if key not in cache:
                if hi < lo:
                    cache[key] = None
                elif lo == 0 and (0, hi - 1) in cache and hi - 1 >= 0:
                    prev = cache[(0, hi - 1)]
                    v = vals[hi]
                    if v is None:
                        cache[key] = prev
                    elif prev is None:
                        cache[key] = v
                    else:
                        cache[key] = pick([prev, v], key=sort_key)
                else:
                    seg = [v for v in vals[lo:hi + 1] if v is not None]
                    cache[key] = pick(seg, key=sort_key) if seg else None
            out[members[j]] = cache[key]

    @staticmethod
    def keys_equal(a, b):
        for x, y in zip(a, b):
            if x is None or y is None:
                if not (x is None and y is None):
                    return False
                continue
            x, y = coerce_pair(x, y)
            try:
                if x != y:
                    return False
            except TypeError:
                return False
        return True

    @staticmethod
    def rows_bound(b, j, n):
        kind, off = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return n - 1
        if kind == "CR":
            return j
        if kind == "NP":
            return j - off
        return j + off

    def range_bound(self, b, j, n, members, okeys, w, peer_start, peer_end, is_start):
        kind, off = b
        if kind == "UP":
            return 0
        if kind == "UF":
            return n - 1
        if kind == "CR":
            return peer_start[j] if is_start else peer_end[j]
        # value-based offset on a single ORDER BY key
        cur = okeys[members[j]][0]
        if cur is None:
            return peer_start[j] if is_start else peer_end[j]
        if not is_num(cur):
            raise WindowError("FRAME_ERROR", "RANGE with offset requires a numeric ORDER BY expression")
        desc = w.order[0][1]
        # target value of the bound in sort direction
        sign = -1 if kind == "NP" else 1
        if desc:
            sign = -sign
        target = cur + sign * off
        keys = []
        for i in members:
            v = okeys[i][0]
            if v is not None and not is_num(v):
                raise WindowError("FRAME_ERROR", "RANGE with offset requires a numeric ORDER BY expression")
            keys.append(v)
        if is_start:
            for k in range(n):
                v = keys[k]
                if v is None:
                    return n
                if (v >= target) if not desc else (v <= target):
                    return k
            return n
        res = -1
        for k in range(n):
            v = keys[k]
            if v is None:
                break
            if (v <= target) if not desc else (v >= target):
                res = k
            else:
                break
        return res


    # ------------------------------------------------------------------
    # Subqueries
    # ------------------------------------------------------------------

    def run_sub(self, e, row):
        if not e.correlated and e.cache is not None and e.cache_gen == self.gen:
            return e.cache
        if e.scope is None:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE", "Subquery used in an unsupported position")
        self.outer_stack.append(row)
        self.sub_stack.append(e)
        saved = (self.win_vals, self.cur_ctx)
        try:
            res = self.run_stmt(e.stmt, e.scope, "sub")
        finally:
            self.outer_stack.pop()
            self.sub_stack.pop()
            self.win_vals, self.cur_ctx = saved
        if not e.correlated:
            e.cache = res
            e.cache_gen = self.gen
        return res

    def sub_values(self, e, row):
        h, rows = self.run_sub(e, row)
        if len(h) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                "Subquery must return exactly one column (got %d)" % len(h))
        return [r[0] for r in rows]

    def eval_sub(self, e, row, group):
        if isinstance(e, ScalarSub):
            h, rows = self.run_sub(e, row)
            if len(h) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "Scalar subquery must return exactly one column (got %d)" % len(h))
            if len(rows) > 1:
                raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                    "Scalar subquery returned %d rows" % len(rows))
            v = rows[0][0] if rows else None
            if e.correlated and isinstance(v, Decimal) and v.is_finite() and v.as_tuple().exponent >= 0:
                v = v.quantize(Decimal("0.1"))
            return v
        if isinstance(e, Exists):
            h, rows = self.run_sub(e, row)
            return (not rows) if e.negate else bool(rows)
        if isinstance(e, InSub):
            v = self.eval(e.left, row, group)
            vals = self.sub_values(e, row)
            if not vals:
                res = False
            elif v is None:
                res = None
            elif any(compare("=", v, x) is True for x in vals):
                res = True
            elif any(x is None for x in vals):
                res = None
            else:
                res = False
            if res is None:
                return None
            return (not res) if e.negate else res
        if isinstance(e, QuantSub):
            v = self.eval(e.left, row, group)
            vals = self.sub_values(e, row)
            results = [compare(e.op, v, x) for x in vals]
            if e.quant == "ALL":
                if any(r is False for r in results):
                    return False
                if any(r is None for r in results):
                    return None
                return True
            if any(r is True for r in results):
                return True
            if any(r is None for r in results):
                return None
            return False
        raise QueryError("Cannot evaluate subquery")

    # ------------------------------------------------------------------
    # Expression evaluation
    # ------------------------------------------------------------------

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            if e.depth:
                return self.outer_stack[-e.depth][e.idx]
            return row[e.idx]
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Window):
            vals = self.win_vals.get(id(e))
            if vals is None or self.cur_ctx is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window function %s used in an invalid context" % e.display)
            return vals[self.cur_ctx]
        if isinstance(e, Agg):
            return self.eval_agg(e, group)
        if isinstance(e, BinOp):
            if e.op == "AND":
                a = self.eval(e.left, row, group)
                if a is False:
                    return False
                b = self.eval(e.right, row, group)
                if b is False:
                    return False
                if a is None or b is None:
                    return None
                return True
            if e.op == "OR":
                a = self.eval(e.left, row, group)
                if a is True:
                    return True
                b = self.eval(e.right, row, group)
                if b is True:
                    return True
                if a is None or b is None:
                    return None
                return False
            a = self.eval(e.left, row, group)
            b = self.eval(e.right, row, group)
            if e.op in ("+", "-", "*", "/", "%", "||"):
                return arith(e.op, a, b)
            return compare(e.op, a, b)
        if isinstance(e, SubNode):
            return self.eval_sub(e, row, group)
        if isinstance(e, Not):
            v = self.eval(e.expr, row, group)
            return None if v is None else (not v)
        if isinstance(e, Neg):
            v = self.eval(e.expr, row, group)
            return None if v is None else -to_number(v)
        if isinstance(e, Like):
            r = like_match(self.eval(e.expr, row, group), self.eval(e.pattern, row, group))
            if r is None:
                return None
            return (not r) if e.negate else r
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group) is None
            return (not v) if e.negate else v
        if isinstance(e, Case):
            if e.operand is not None:
                ov = self.eval(e.operand, row, group)
                for c, v in e.whens:
                    if compare("=", ov, self.eval(c, row, group)) is True:
                        return self.eval(v, row, group)
            else:
                for c, v in e.whens:
                    if self.eval(c, row, group) is True:
                        return self.eval(v, row, group)
            return self.eval(e.else_, row, group) if e.else_ is not None else None
        if isinstance(e, Func):
            return self.eval_func(e, row, group)
        raise QueryError("Cannot evaluate expression")

    def eval_func(self, e, row, group):
        name = e.name
        args = [self.eval(a, row, group) for a in e.args]

        def need(n):
            if len(args) not in (n if isinstance(n, tuple) else (n,)):
                raise QueryError("Wrong number of arguments for %s" % name)

        if name in ("COALESCE", "IFNULL"):
            if not args:
                raise QueryError("Wrong number of arguments for %s" % name)
            for v in args:
                if v is not None:
                    return v
            return None
        if name == "NULLIF":
            need(2)
            return None if compare("=", args[0], args[1]) is True else args[0]
        if name == "ABS":
            need(1)
            return None if args[0] is None else abs(to_number(args[0]))
        if name == "ROUND":
            need((1, 2))
            v = args[0]
            if v is None:
                return None
            v = to_number(v)
            nd = to_number(args[1]) if len(args) > 1 and args[1] is not None else 0
            nd = int(nd)
            if isinstance(v, int) and nd >= 0:
                return v
            from decimal import ROUND_HALF_UP
            r = Decimal(v).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP)
            if nd <= 0:
                return int(r)
            return r
        if name in ("UPPER", "LOWER"):
            need(1)
            if args[0] is None:
                return None
            s = fmt(args[0])
            return s.upper() if name == "UPPER" else s.lower()
        if name == "LENGTH":
            need(1)
            return None if args[0] is None else len(fmt(args[0]))
        raise QueryError("Unsupported function: %s" % name)

    def eval_agg(self, e, group):
        if group is None:
            raise QueryError("Aggregate %s used outside of aggregation context" % e.display)
        rows = group
        if e.filter is not None:
            rows = [r for r in group if self.eval(e.filter, r) is True]
        if e.arg is None:
            return len(rows)
        vals = []
        for r in rows:
            v = self.eval(e.arg, r)
            if v is not None:
                vals.append(v)
        if e.distinct:
            seen = set()
            uniq = []
            for v in vals:
                k = row_key([v])
                if k not in seen:
                    seen.add(k)
                    uniq.append(v)
            vals = uniq
        if e.func == "COUNT":
            return len(vals)
        if not vals:
            return None
        if e.func == "SUM":
            if not all(is_num(v) for v in vals):
                raise QueryError("SUM requires a numeric column: %s" % e.arg.text())
            total = vals[0]
            for v in vals[1:]:
                total = total + v
            if isinstance(total, Decimal):
                total = normalize_sum(total)
            return total
        if e.func == "AVG":
            if not all(is_num(v) for v in vals):
                raise QueryError("AVG requires a numeric column: %s" % e.arg.text())
            total = 0
            for v in vals:
                total = total + v
            return avg_value(total, len(vals))
        if e.func == "MIN":
            return min(vals, key=sort_key)
        if e.func == "MAX":
            return max(vals, key=sort_key)
        raise QueryError("Unknown aggregate %s" % e.func)

# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------


def avg_value(total, count):
    """Average rendered with up to 15 significant digits (trailing zeros dropped)."""
    from decimal import localcontext
    with localcontext() as ctx:
        ctx.prec = 15
        q = Decimal(total) / Decimal(count)
        q = q.normalize()
    if q == 0:
        return Decimal(0)
    if q.as_tuple().exponent > 0:
        q = q.quantize(Decimal(1))
    return q


def normalize_sum(d):
    """Drop superfluous trailing zeros from a decimal sum (29.50 -> 29.5),
    keeping at least one fractional digit (30.00 -> 30.0)."""
    if not d.is_finite():
        return d
    if d.as_tuple().exponent >= -1:
        return d
    n = d.normalize()
    if n.as_tuple().exponent >= 0:
        return d.quantize(Decimal("0.1"))
    return n


def fmt(v, null="NULL"):
    if v is None:
        return null
    if isinstance(v, Decimal):
        s = format(v, "f")
        return s
    return str(v)


def to_markdown(headers, rows):
    cells = [[fmt(v).replace("|", "\\|").replace("\n", " ") for v in r] for r in rows]
    hdr = [h.replace("|", "\\|") for h in headers]
    widths = [max([len(hdr[i])] + [len(r[i]) for r in cells] + [3]) for i in range(len(hdr))]
    lines = ["| " + " | ".join(hdr[i].ljust(widths[i]) for i in range(len(hdr))) + " |"]
    lines.append("|" + "|".join("-" * (w + 2) for w in widths) + "|")
    for r in cells:
        lines.append("| " + " | ".join(r[i].ljust(widths[i]) for i in range(len(hdr))) + " |")
    return "\n".join(lines)


def write_csv(path, headers, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(headers)
        for r in rows:
            w.writerow([fmt(v, "") for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL queries over CSV files.")
    ap.add_argument("--data", help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to a SQL file")
    ap.add_argument("--out", help="Optional path to write the result CSV")
    ap.add_argument("--sharded", action="append", default=[],
                    help="Sharded table mapping <table>=<glob>; may be repeated")
    args = ap.parse_args(argv)
    if args.data is None and not args.sharded:
        ap.error("the following arguments are required: --data")
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        parser = Parser(sql)
        q = parser.parse()
        tables = discover_tables(args.data) if args.data is not None else {}
        tables.update(resolve_sharded(args.sharded))
        headers, rows = Executor(tables, parser.sub_aliases).run(q)
        print(to_markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return getattr(e, "code", 1)
    except OSError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    except RecursionError:
        print("Error: CTE_ERROR: RECURSIVE_DEPTH_EXCEEDED: query nesting too deep", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
