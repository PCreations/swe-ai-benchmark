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


class WindowError(QueryError):
    """Errors related to window functions (exit code 3)."""
    code = 3
    group = "WINDOW_ERROR"

    def __init__(self, kind, msg):
        self.kind = kind  # INVALID_WINDOW_SPEC / FRAME_ERROR / NESTED_WINDOW_ERROR
        QueryError.__init__(self, "%s: %s: %s" % (self.group, kind, msg))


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
        raw.append(row)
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
    "CROSS", "ALL", "IN", "BETWEEN",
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
        if two in ("!=", "<>", "<=", ">="):
            toks.append(Tok("OP", "!=" if two == "<>" else two, i))
            i += 2
            continue
        if c in "=<>(),.*;-+":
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


class Col:
    def __init__(self, qual, name):
        self.qual = qual  # None or string
        self.name = name
        self.idx = None

    def text(self):
        return self.name


class Lit:
    def __init__(self, value):
        self.value = value

    def text(self):
        if self.value is None:
            return "NULL"
        if isinstance(self.value, str):
            return "'%s'" % self.value
        return str(self.value)


class Agg:
    def __init__(self, func, arg, display):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None for COUNT(*)
        self.display = display

    def text(self):
        return self.display


class Window:
    def __init__(self, func, arg, partition, order, frame, display):
        self.func = func  # aggregate or ranking function name
        self.arg = arg  # expression, or None for COUNT(*) / ranking functions
        self.partition = partition  # list of expressions
        self.order = order  # list of (expr, desc)
        self.frame = frame  # None or (mode, (kind, n), (kind, n))
        self.display = display

    def text(self):
        return self.display


class Star:
    def __init__(self, qual):
        self.qual = qual


class BinOp:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Not:
    def __init__(self, expr):
        self.expr = expr


class Like:
    def __init__(self, expr, pattern, negate):
        self.expr = expr
        self.pattern = pattern
        self.negate = negate


class IsNull:
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []  # list of (expr, alias)
        self.from_table = None  # (name, alias)
        self.joins = []  # (type, (name, alias), on_expr)
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []  # (expr, desc)
        self.limit = None
        self.offset = None


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------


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

    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        else:
            self.accept_kw("ALL")
        q.select.append(self.select_item())
        while self.accept_op(","):
            q.select.append(self.select_item())
        self.expect_kw("FROM")
        q.from_table = self.table_ref()
        while True:
            jt = None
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
            q.group_by.append(self.column_ref())
            while self.accept_op(","):
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int()
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int()
        while self.accept_op(";"):
            pass
        if self.peek().kind != "EOF":
            self.error("Unexpected token")
        return q

    def nonneg_int(self):
        t = self.peek()
        if t.kind == "NUM" and isinstance(t.value, int):
            self.i += 1
            return t.value
        self.error("Expected non-negative integer")

    def table_ref(self):
        parts = [self.ident()]
        while self.at_op("."):
            self.next()
            parts.append(self.ident())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.peek().kind in ("IDENT", "QIDENT"):
            alias = self.ident()
        return (name, alias)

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
        # qualified star: ident(.ident)* . *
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
        expr = self.value_expr(allow_agg=True)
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
        expr = self.value_expr(allow_agg=True)
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return (expr, desc)

    # boolean expressions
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

    def paren_is_boolean(self):
        """Look ahead from '(' to decide if it's a boolean group."""
        depth = 0
        k = self.i
        while k < len(self.toks):
            t = self.toks[k]
            if t.kind == "OP" and t.value == "(":
                depth += 1
            elif t.kind == "OP" and t.value == ")":
                depth -= 1
                if depth == 0:
                    return False
            elif depth == 1 and (
                (t.kind == "KW" and t.value in ("AND", "OR", "NOT", "LIKE", "IS", "IN", "BETWEEN"))
                or (t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="))
            ):
                return True
            elif t.kind == "EOF":
                return False
            k += 1
        return False

    def predicate(self):
        if self.at_op("(") and self.paren_is_boolean():
            self.next()
            e = self.bool_expr()
            self.expect_op(")")
            return e
        left = self.value_expr(allow_agg=True)
        t = self.peek()
        if t.kind == "OP" and t.value in ("=", "!=", "<", "<=", ">", ">="):
            self.next()
            right = self.value_expr(allow_agg=True)
            return BinOp(t.value, left, right)
        negate = False
        if self.at_kw("NOT") and self.peek(1).kind == "KW" and self.peek(1).value in ("LIKE", "IN", "BETWEEN"):
            self.next()
            negate = True
        if self.accept_kw("IN"):
            self.expect_op("(")
            items = [self.value_expr(allow_agg=True)]
            while self.at_op(","):
                self.next()
                items.append(self.value_expr(allow_agg=True))
            self.expect_op(")")
            e = None
            for it in items:
                cmp_ = BinOp("=", copy.deepcopy(left), it)
                e = cmp_ if e is None else BinOp("OR", e, cmp_)
            return Not(e) if negate else e
        if self.accept_kw("BETWEEN"):
            lo = self.value_expr(allow_agg=True)
            self.expect_kw("AND")
            hi = self.value_expr(allow_agg=True)
            e = BinOp("AND", BinOp(">=", copy.deepcopy(left), lo), BinOp("<=", copy.deepcopy(left), hi))
            return Not(e) if negate else e
        if self.accept_kw("LIKE"):
            pat = self.value_expr(allow_agg=False)
            return Like(left, pat, negate)
        if self.accept_kw("IS"):
            neg = self.accept_kw("NOT")
            self.expect_kw("NULL")
            return IsNull(left, neg)
        self.error("Expected comparison operator")

    # function calls / window functions
    def at_over(self):
        t = self.peek()
        if t.kind != "IDENT" or t.value.upper() != "OVER":
            return False
        n = self.peek(1)
        # "OVER" used as a plain column alias
        if n.kind == "EOF" or (n.kind == "KW" and n.value == "FROM") or (
            n.kind == "OP" and n.value in (",", ";")
        ):
            return False
        return True

    def func_call(self, allow_agg):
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
            inner = None
            if self.at_op("*"):
                if func != "COUNT":
                    self.error("Only COUNT accepts '*'")
                self.next()
                self.expect_op(")")
                argtext = "*"
            else:
                if self.at_kw("DISTINCT"):
                    self.error("DISTINCT inside aggregates is not supported")
                start = self.peek().pos
                if self.peek().kind == "IDENT" and self.peek(1).kind == "OP" and self.peek(1).value == "(":
                    inner = self.value_expr(allow_agg)
                    if contains_window(inner):
                        raise WindowError(
                            "NESTED_WINDOW_ERROR",
                            "Window functions cannot be nested inside %s()" % func,
                        )
                else:
                    arg = self.column_ref()
                end = self.peek().pos
                self.expect_op(")")
                argtext = self.sql[start:end].strip()
            display = "%s(%s)" % (t.value, argtext)
            if not self.at_over():
                if inner is not None:
                    raise QueryError("Nested aggregate functions are not supported: %s" % display)
                return Agg(func, arg, display)
            if inner is not None:
                arg = inner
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
        e = self.value_expr(True)
        if contains_window(e):
            raise WindowError("NESTED_WINDOW_ERROR", "Window functions cannot be nested in a window specification")
        return e

    def at_ident(self, *words):
        t = self.peek()
        return t.kind == "IDENT" and t.value.upper() in words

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

    def value_expr(self, allow_agg):
        t = self.peek()
        if t.kind == "STR":
            self.next()
            return Lit(t.value)
        if t.kind == "NUM":
            self.next()
            return Lit(t.value)
        if t.kind == "OP" and t.value in ("-", "+"):
            self.next()
            n = self.peek()
            if n.kind != "NUM":
                self.error("Expected number")
            self.next()
            return Lit(-n.value if t.value == "-" else n.value)
        if t.kind == "KW" and t.value == "NULL":
            self.next()
            return Lit(None)
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.value_expr(allow_agg)
            self.expect_op(")")
            return e
        if (
            t.kind == "IDENT"
            and t.value.upper() in WINDOW_FUNCS
            and self.peek(1).kind == "OP"
            and self.peek(1).value == "("
        ):
            return self.func_call(allow_agg)
        if t.kind in ("IDENT", "QIDENT"):
            if self.peek(1).kind == "OP" and self.peek(1).value == "(":
                raise QueryError("Unsupported function: %s" % t.value)
            return self.column_ref()
        self.error("Expected expression")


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


_like_cache = {}


def like_match(value, pattern):
    if value is None or pattern is None:
        return None
    value = str(value)
    pattern = str(pattern)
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
    if isinstance(e, BinOp):
        return contains_window(e.left) or contains_window(e.right)
    if isinstance(e, Not):
        return contains_window(e.expr)
    if isinstance(e, Like):
        return contains_window(e.expr) or contains_window(e.pattern)
    if isinstance(e, IsNull):
        return contains_window(e.expr)
    return False


def collect_windows(e, out):
    if isinstance(e, Window):
        if all(w is not e for w in out):
            out.append(e)
    elif isinstance(e, BinOp):
        collect_windows(e.left, out)
        collect_windows(e.right, out)
    elif isinstance(e, Not):
        collect_windows(e.expr, out)
    elif isinstance(e, Like):
        collect_windows(e.expr, out)
        collect_windows(e.pattern, out)
    elif isinstance(e, IsNull):
        collect_windows(e.expr, out)


def contains_agg(e):
    if isinstance(e, Agg):
        return True
    if isinstance(e, Window):
        return any(contains_agg(x) for x in window_children(e))
    if isinstance(e, BinOp):
        return contains_agg(e.left) or contains_agg(e.right)
    if isinstance(e, Not):
        return contains_agg(e.expr)
    if isinstance(e, Like):
        return contains_agg(e.expr) or contains_agg(e.pattern)
    if isinstance(e, IsNull):
        return contains_agg(e.expr)
    return False


def iter_cols(e, inside_agg=False):
    """Yield (Col, inside_agg) for every column reference."""
    if isinstance(e, Col):
        yield e, inside_agg
    elif isinstance(e, Agg):
        if e.arg is not None:
            yield e.arg, True
    elif isinstance(e, Window):
        for ch in window_children(e):
            for x in iter_cols(ch, inside_agg):
                yield x
    elif isinstance(e, BinOp):
        for x in iter_cols(e.left, inside_agg):
            yield x
        for x in iter_cols(e.right, inside_agg):
            yield x
    elif isinstance(e, Not):
        for x in iter_cols(e.expr, inside_agg):
            yield x
    elif isinstance(e, Like):
        for x in iter_cols(e.expr, inside_agg):
            yield x
        for x in iter_cols(e.pattern, inside_agg):
            yield x
    elif isinstance(e, IsNull):
        for x in iter_cols(e.expr, inside_agg):
            yield x


# --------------------------------------------------------------------------
# Executor
# --------------------------------------------------------------------------


class Schema:
    """Combined column schema: list of (qualifier_names(set), table_index, colname)."""

    def __init__(self):
        self.cols = []  # (quals(set of lowercase), colname)
        self.bindings = []  # list of (quals, table) for each source

    def add_source(self, quals, table):
        start = len(self.cols)
        for c in table.columns:
            self.cols.append((quals, c))
        self.bindings.append((quals, table, start))

    def resolve(self, col):
        name = col.name
        matches = []
        q = col.qual.lower() if col.qual is not None else None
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
        full = (col.qual + "." if col.qual else "") + col.name
        if not matches:
            if q is not None and not any(q in quals for quals, _, _ in self.bindings):
                raise QueryError("Unknown table or alias: %s" % col.qual)
            raise QueryError("Unknown column: %s" % full)
        if len(matches) > 1:
            raise QueryError("Ambiguous column reference: %s" % full)
        return matches[0]


class Executor:
    def __init__(self, tables):
        self.tables = tables

    def get_table(self, name):
        t = self.tables.get(name.lower())
        if t is None:
            t = self.tables.get(name.replace(".", "_").lower()) if "." not in name else None
        if t is None:
            raise QueryError("Unknown table: %s" % name)
        t.load()
        return t

    def bind(self, e, schema):
        for c, _ in iter_cols(e):
            c.idx = schema.resolve(c)

    def run(self, q):
        schema = Schema()
        sources = [q.from_table] + [j[1] for j in q.joins]
        seen_quals = set()
        tables = []
        for name, alias in sources:
            t = self.get_table(name)
            if alias is not None:
                quals = {alias.lower()}
            else:
                quals = {t.name.lower(), name.lower()}
            if quals & seen_quals:
                raise QueryError("Duplicate table name or alias: %s" % (alias or name))
            seen_quals |= quals
            schema.add_source(quals, t)
            tables.append(t)

        # FROM + JOINs
        rows = [list(r) for r in tables[0].rows]
        width = len(tables[0].columns)
        for (jt, _, on), t in zip(q.joins, tables[1:]):
            if contains_window(on):
                raise WindowError("INVALID_WINDOW_SPEC", "Window functions are not allowed in JOIN conditions")
            if contains_agg(on):
                raise QueryError("Aggregates are not allowed in JOIN conditions")
            self.bind(on, schema)
            for c, _ in iter_cols(on):
                if c.idx >= width + len(t.columns):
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
                    raise QueryError("Unknown table or alias: %s" % expr.qual)
            else:
                self.bind(expr, schema)
                select.append((expr, alias if alias is not None else expr.text()))

        alias_map = {}
        for expr, header in select:
            alias_map.setdefault(header.lower(), expr)

        for gc in q.group_by:
            try:
                gc.idx = schema.resolve(gc)
            except QueryError:
                e = alias_map.get(gc.name.lower()) if gc.qual is None else None
                if isinstance(e, Col):
                    gc.idx = e.idx
                else:
                    raise

        def bind_with_alias(e):
            # Resolve column refs; fall back to select-list aliases.
            if isinstance(e, Col) and e.qual is None and e.name.lower() in alias_map:
                try:
                    e.idx = schema.resolve(e)
                    return e
                except QueryError:
                    return alias_map[e.name.lower()]
            if isinstance(e, BinOp):
                e.left = bind_with_alias(e.left)
                e.right = bind_with_alias(e.right)
                return e
            if isinstance(e, Not):
                e.expr = bind_with_alias(e.expr)
                return e
            if isinstance(e, Like):
                e.expr = bind_with_alias(e.expr)
                e.pattern = bind_with_alias(e.pattern)
                return e
            if isinstance(e, IsNull):
                e.expr = bind_with_alias(e.expr)
                return e
            if isinstance(e, Lit):
                return e
            if isinstance(e, Col) and e.idx is not None:
                return e
            self.bind(e, schema)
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

        grouped = bool(q.group_by) or any(contains_agg(e) for e, _ in select) or (
            having is not None
        )
        if having is not None and not grouped:
            raise QueryError("HAVING requires GROUP BY or aggregates")

        if grouped:
            gidx = set(c.idx for c in q.group_by)
            for expr, header in select:
                for c, in_agg in iter_cols(expr):
                    if not in_agg and c.idx not in gidx:
                        raise QueryError(
                            "Column '%s' must appear in GROUP BY or be used in an aggregate"
                            % header
                        )
            for e in ([having] if having is not None else []) + [e for e, _ in order]:
                for c, in_agg in iter_cols(e):
                    if not in_agg and c.idx not in gidx:
                        raise QueryError(
                            "Column '%s' must appear in GROUP BY or be used in an aggregate"
                            % c.name
                        )
            keys_idx = [c.idx for c in q.group_by]
            groups = {}
            order_keys = []
            for r in rows:
                k = tuple(r[i] for i in keys_idx)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order_keys.append(k)
                g.append(r)
            if not keys_idx:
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
            okeys = [self.eval(e, r, g) for e, _ in order]
            items.append((vals, okeys))
        self.cur_ctx = None

        if q.distinct:
            seen = set()
            uniq = []
            for vals, okeys in items:
                k = tuple(vals)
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
        # try hash join for simple equality between left and right columns
        key = None
        if isinstance(on, BinOp) and on.op == "=" and isinstance(on.left, Col) and isinstance(on.right, Col):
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
                    combined = lr + right_rows[j]
                    if self.eval(on, combined) is True:
                        out.append(combined)
                        matched = True
                        right_matched[j] = True
            else:
                for j, rr in enumerate(right_rows):
                    combined = lr + rr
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
            return ("n", Decimal(v).normalize() if isinstance(v, Decimal) else Decimal(v).normalize())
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

    def eval(self, e, row, group=None):
        if isinstance(e, Col):
            return row[e.idx]
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Window):
            vals = getattr(self, "win_vals", {}).get(id(e))
            if vals is None or getattr(self, "cur_ctx", None) is None:
                raise WindowError("INVALID_WINDOW_SPEC", "Window function %s used in an invalid context" % e.display)
            return vals[self.cur_ctx]
        if isinstance(e, Agg):
            if group is None:
                raise QueryError("Aggregate %s used outside of aggregation context" % e.display)
            if e.arg is None:
                return len(group)
            idx = e.arg.idx
            vals = [r[idx] for r in group if r[idx] is not None]
            if e.func == "COUNT":
                return len(vals)
            if not vals:
                return None
            if e.func == "SUM":
                if not all(is_num(v) for v in vals):
                    raise QueryError("SUM requires a numeric column: %s" % e.arg.name)
                total = vals[0]
                for v in vals[1:]:
                    total = total + v
                if isinstance(total, Decimal):
                    total = normalize_sum(total)
                return total
            if e.func == "AVG":
                if not all(is_num(v) for v in vals):
                    raise QueryError("AVG requires a numeric column: %s" % e.arg.name)
                total = 0
                for v in vals:
                    total = total + v
                return avg_value(total, len(vals))
            if e.func == "MIN":
                return min(vals, key=sort_key)
            if e.func == "MAX":
                return max(vals, key=sort_key)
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
            return compare(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, Not):
            v = self.eval(e.expr, row, group)
            return None if v is None else (not v)
        if isinstance(e, Like):
            r = like_match(self.eval(e.expr, row, group), self.eval(e.pattern, row, group))
            if r is None:
                return None
            return (not r) if e.negate else r
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group) is None
            return (not v) if e.negate else v
        raise QueryError("Cannot evaluate expression")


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
        q = Parser(sql).parse()
        tables = discover_tables(args.data) if args.data is not None else {}
        tables.update(resolve_sharded(args.sharded))
        headers, rows = Executor(tables).run(q)
        print(to_markdown(headers, rows))
        if args.out:
            write_csv(args.out, headers, rows)
    except QueryError as e:
        print("Error: %s" % e, file=sys.stderr)
        return getattr(e, "code", 1)
    except OSError as e:
        print("Error: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
