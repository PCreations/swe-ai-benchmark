#!/usr/bin/env python3
"""Run read-only SQL SELECT queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gz/bz2 compressed)."""

import argparse
import csv
import os
import re
import sys


class QueryError(Exception):
    pass


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC",
    "DESC", "LIMIT", "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL", "IN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX"}

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>'(?:[^']|'')*')
  | (?P<qident>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<ident>""" + _IDENT + r""")
  | (?P<op><=|>=|!=|<>|==|=|<|>|\(|\)|,|\*|\.|;|-)
    """,
    re.VERBOSE,
)


class Token:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return f"Token({self.kind}, {self.value!r})"


def tokenize(sql):
    tokens = []
    pos = 0
    n = len(sql)
    while pos < n:
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"Unexpected character at position {pos}: {sql[pos]!r}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "number":
            val = float(text) if "." in text else int(text)
            tokens.append(Token("number", val, m.start(), m.end()))
        elif kind == "string":
            tokens.append(Token("string", text[1:-1].replace("''", "'"), m.start(), m.end()))
        elif kind == "qident":
            if text[0] == '"':
                val = text[1:-1].replace('""', '"')
            else:
                val = text[1:-1]
            tokens.append(Token("ident", val, m.start(), m.end()))
        elif kind == "ident":
            up = text.upper()
            if up in KEYWORDS:
                tokens.append(Token("kw", up, m.start(), m.end()))
            else:
                tokens.append(Token("ident", text, m.start(), m.end()))
        else:
            if text == "<>":
                text = "!="
            elif text == "==":
                text = "="
            tokens.append(Token("op", text, m.start(), m.end()))
        pos = m.end()
    tokens.append(Token("eof", None, n, n))
    return tokens


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------

class Literal:
    def __init__(self, value):
        self.value = value


class ColumnRef:
    def __init__(self, parts):
        self.parts = parts  # list of identifier parts
        self.resolved = None  # (binding index, column name)

    @property
    def column(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None


class Aggregate:
    def __init__(self, func, arg, distinct=False):
        self.func = func  # COUNT/SUM/MIN/MAX
        self.arg = arg  # None for COUNT(*), else expression
        self.distinct = distinct


class Compare:
    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right


class Like:
    def __init__(self, left, pattern, negate):
        self.left = left
        self.pattern = pattern
        self.negate = negate
        self._regex_cache = {}


class IsNull:
    def __init__(self, expr, negate):
        self.expr = expr
        self.negate = negate


class BoolOp:
    def __init__(self, op, items):
        self.op = op  # AND / OR
        self.items = items


class Not:
    def __init__(self, expr):
        self.expr = expr


class Negate:
    def __init__(self, expr):
        self.expr = expr


class Star:
    pass


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr = expr
        self.alias = alias
        self.text = text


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
        self.items = []
        self.table = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []
        self.limit = None
        self.offset = None


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.i = 0

    def peek(self, k=0):
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def next(self):
        t = self.tokens[self.i]
        self.i += 1
        return t

    def at_kw(self, *kws):
        t = self.peek()
        return t.kind == "kw" and t.value in kws

    def at_op(self, *ops):
        t = self.peek()
        return t.kind == "op" and t.value in ops

    def accept_kw(self, kw):
        if self.at_kw(kw):
            return self.next()
        return None

    def accept_op(self, op):
        if self.at_op(op):
            return self.next()
        return None

    def expect_kw(self, kw):
        t = self.accept_kw(kw)
        if t is None:
            raise QueryError(f"Expected {kw} but found {self._desc(self.peek())}")
        return t

    def expect_op(self, op):
        t = self.accept_op(op)
        if t is None:
            raise QueryError(f"Expected '{op}' but found {self._desc(self.peek())}")
        return t

    @staticmethod
    def _desc(tok):
        if tok.kind == "eof":
            return "end of query"
        return repr(tok.value)

    def expect_ident(self):
        t = self.peek()
        if t.kind != "ident":
            raise QueryError(f"Expected identifier but found {self._desc(t)}")
        return self.next().value

    def dotted_name(self):
        parts = [self.expect_ident()]
        while self.at_op(".") and self.peek(1).kind == "ident":
            self.next()
            parts.append(self.next().value)
        return parts

    # ---- statement ----
    def parse(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items = self.select_list()
        self.expect_kw("FROM")
        q.table = self.table_ref()
        while self.at_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            q.joins.append(self.join())
        if self.accept_kw("WHERE"):
            q.where = self.expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.accept_op(","):
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.expr()
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            q.order_by.append(self.order_item())
            while self.accept_op(","):
                q.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            q.limit = self.nonneg_int("LIMIT")
        if self.accept_kw("OFFSET"):
            q.offset = self.nonneg_int("OFFSET")
        while self.accept_op(";"):
            pass
        if self.peek().kind != "eof":
            raise QueryError(f"Unexpected token {self._desc(self.peek())}")
        return q

    def nonneg_int(self, what):
        t = self.peek()
        if t.kind != "number" or not isinstance(t.value, int):
            raise QueryError(f"{what} requires a non-negative integer")
        return self.next().value

    def select_list(self):
        items = [self.select_item()]
        while self.accept_op(","):
            items.append(self.select_item())
        return items

    def select_item(self):
        start = self.peek().start
        if self.at_op("*"):
            self.next()
            return SelectItem(Star(), None, "*")
        expr = self.expr()
        end = self.tokens[self.i - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw("AS"):
            t = self.peek()
            if t.kind in ("ident", "string"):
                alias = self.next().value
            else:
                raise QueryError("Expected alias after AS")
        elif self.peek().kind == "ident":
            alias = self.next().value
        return SelectItem(expr, alias, text)

    def table_ref(self):
        name = ".".join(self.dotted_name())
        alias = None
        if self.accept_kw("AS"):
            alias = self.expect_ident()
        elif self.peek().kind == "ident":
            alias = self.next().value
        return TableRef(name, alias)

    def join(self):
        kind = "INNER"
        if self.at_kw("INNER", "LEFT", "RIGHT", "FULL"):
            kind = self.next().value
            if kind != "INNER":
                self.accept_kw("OUTER")
        self.expect_kw("JOIN")
        table = self.table_ref()
        self.expect_kw("ON")
        on = self.expr()
        return Join(kind, table, on)

    def order_item(self):
        e = self.expr()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(e, desc)

    def column_ref(self):
        return ColumnRef(self.dotted_name())

    # ---- expressions ----
    def expr(self):
        return self.or_expr()

    def or_expr(self):
        items = [self.and_expr()]
        while self.accept_kw("OR"):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp("OR", items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw("AND"):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp("AND", items)

    def not_expr(self):
        if self.accept_kw("NOT"):
            return Not(self.not_expr())
        return self.comparison()

    def comparison(self):
        left = self.operand()
        if self.at_op("=", "!=", "<", "<=", ">", ">="):
            op = self.next().value
            right = self.operand()
            return Compare(op, left, right)
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "LIKE":
            self.next()
            self.next()
            return Like(left, self.operand(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.operand(), False)
        if self.at_kw("NOT") and self.peek(1).kind == "kw" and self.peek(1).value == "IN":
            self.next()
            self.next()
            return Not(self.in_list(left))
        if self.accept_kw("IN"):
            return self.in_list(left)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    def in_list(self, left):
        """Parse `( literal [, literal ...] )`; desugar to OR of equalities."""
        self.expect_op("(")
        items = []
        while True:
            t = self.peek()
            if t.kind == "op" and t.value == "-" and self.peek(1).kind == "number":
                self.next()
                items.append(Literal(-self.next().value))
            elif t.kind in ("number", "string"):
                self.next()
                items.append(Literal(t.value))
            elif t.kind == "kw" and t.value == "NULL":
                self.next()
                items.append(Literal(None))
            else:
                raise QueryError(f"Expected literal in IN list but found {self._desc(t)}")
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return BoolOp("OR", [Compare("=", left, lit) for lit in items])

    def operand(self):
        t = self.peek()
        if t.kind == "op" and t.value == "-":
            self.next()
            nt = self.peek()
            if nt.kind == "number":
                self.next()
                return Literal(-nt.value)
            return Negate(self.operand())
        if t.kind == "number":
            self.next()
            return Literal(t.value)
        if t.kind == "string":
            self.next()
            return Literal(t.value)
        if t.kind == "kw" and t.value == "NULL":
            self.next()
            return Literal(None)
        if t.kind == "op" and t.value == "(":
            self.next()
            e = self.expr()
            self.expect_op(")")
            return e
        if t.kind == "ident":
            if t.value.upper() in AGGREGATES and self.peek(1).kind == "op" and self.peek(1).value == "(":
                return self.aggregate()
            return self.column_ref()
        raise QueryError(f"Unexpected token {self._desc(t)}")

    def aggregate(self):
        func = self.next().value.upper()
        self.expect_op("(")
        distinct = bool(self.accept_kw("DISTINCT"))
        if self.at_op("*"):
            if func != "COUNT" or distinct:
                raise QueryError(f"{func}(*) is not allowed")
            self.next()
            arg = None
        else:
            arg = self.column_ref()
        self.expect_op(")")
        return Aggregate(func, arg, distinct)


# --------------------------------------------------------------------------
# Data loading
# --------------------------------------------------------------------------

_INT_RE = re.compile(r"^[+-]?(0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")


FORMATS = ("csv", "tsv", "parquet", "json", "jsonl")
COMPRESSIONS = ("gz", "bz2")


def split_data_filename(fname):
    """Return (base, format, compression) for a supported data file, else None."""
    parts = fname.split(".")
    if len(parts) < 2:
        return None
    comp = None
    if parts[-1].lower() in COMPRESSIONS:
        comp = parts.pop().lower()
        if len(parts) < 2:
            return None
    fmt = parts.pop().lower()
    if fmt not in FORMATS:
        return None
    base = ".".join(parts)
    if base == "":
        return None
    return base, fmt, comp


def parse_sharded(specs):
    """Parse --sharded NAME=GLOB values into name -> sorted list of sources."""
    import glob
    result = {}
    for spec in specs or []:
        name, sep, pattern = spec.partition("=")
        name = name.strip()
        if not sep or not name or not pattern:
            raise QueryError(f"Invalid --sharded value (expected <table>=<glob>): {spec}")
        sources = result.setdefault(name, [])
        for path in sorted(glob.glob(pattern, recursive=True)):
            if not os.path.isfile(path):
                continue
            info = split_data_filename(os.path.basename(path))
            if info is None:
                raise QueryError(f"Unsupported shard file format: {path}")
            sources.append((path, info[1], info[2]))
    return result


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression), sorted by filename."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fname in sorted(files):
            info = split_data_filename(fname)
            if info is None:
                continue
            base, fmt, comp = info
            full = os.path.join(root, fname)
            rel = os.path.relpath(root, data_dir)
            parts = [] if rel == os.curdir else rel.split(os.sep)
            parts.append(base)
            name = ".".join(p.replace(".", "_") for p in parts)
            tables.setdefault(name, []).append((full, fmt, comp))
            if name.lower() != name:
                tables.setdefault(name.lower(), tables[name])
    return tables


def convert_column(values):
    """Infer numeric types for string values; native (non-str) values are kept."""
    non_null = [v for v in values if v is not None]
    if not non_null:
        return values
    strs = [v for v in non_null if isinstance(v, str)]
    others = [v for v in non_null if not isinstance(v, str)]
    if not strs:
        return values
    if others and not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                          for v in others):
        return [None if v is None else value_to_text(v) for v in values]
    if all(_INT_RE.match(v) for v in strs) and not any(isinstance(v, float) for v in others):
        return [int(v) if isinstance(v, str) else v for v in values]
    if all(_FLOAT_RE.match(v) or _INT_RE.match(v) for v in strs):
        if others or not any(re.match(r"^[+-]?0\d", v) for v in strs):
            return [float(v) if isinstance(v, str) else v for v in values]
    if others:
        return [None if v is None else value_to_text(v) for v in values]
    return values


def _open_bytes(path, comp):
    if comp == "gz":
        import gzip
        return gzip.open(path, "rb")
    if comp == "bz2":
        import bz2
        return bz2.open(path, "rb")
    return open(path, "rb")


def _open_text(path, comp):
    import io
    return io.TextIOWrapper(_open_bytes(path, comp), encoding="utf-8-sig", newline="")


def _native(v):
    """Normalise a value coming from JSON / parquet into int/float/str/bool/None."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if v != v else v
    if isinstance(v, (dict, list)):
        import json
        return json.dumps(v, ensure_ascii=False)
    try:
        import decimal
        if isinstance(v, decimal.Decimal):
            return int(v) if v == v.to_integral_value() else float(v)
    except Exception:
        pass
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    if hasattr(v, "isoformat"):
        return v.isoformat(sep=" ") if hasattr(v, "hour") and hasattr(v, "day") else v.isoformat()
    return str(v)


def _read_delimited(path, comp, delim):
    try:
        with _open_text(path, comp) as f:
            reader = csv.reader(f, delimiter=delim)
            try:
                header = next(reader)
            except StopIteration:
                raise QueryError(f"Invalid file (missing header): {path}")
            header = [h.strip() for h in header]
            if not header or all(h == "" for h in header):
                raise QueryError(f"Invalid file (missing header): {path}")
            raw = []
            width = len(header)
            for row in reader:
                if not row or (len(row) == 1 and row[0] == "" and width > 1):
                    continue
                if len(row) < width:
                    row = row + [""] * (width - len(row))
                elif len(row) > width:
                    row = row[:width]
                raw.append([None if v == "" else v for v in row])
    except (OSError, EOFError, UnicodeDecodeError, csv.Error) as e:
        raise QueryError(f"Cannot read {path}: {e}")
    return header, raw


def _records_to_table(records, path):
    header = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"Invalid JSON record in {path}")
        for k in rec:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[_native(rec.get(k)) for k in header] for rec in records]
    return header, raw


def _read_json(path, comp, lines):
    import json
    try:
        with _open_text(path, comp) as f:
            text = f.read()
        if lines:
            records = [json.loads(l) for l in text.splitlines() if l.strip()]
            return _records_to_table(records, path)
        data = json.loads(text)
    except (OSError, EOFError, UnicodeDecodeError, ValueError) as e:
        raise QueryError(f"Cannot read {path}: {e}")
    if isinstance(data, list):
        return _records_to_table(data, path)
    if isinstance(data, dict):
        if data and all(isinstance(v, list) for v in data.values()):
            header = [str(k) for k in data]
            n = max(len(v) for v in data.values())
            cols = [list(v) + [None] * (n - len(v)) for v in data.values()]
            return header, [[_native(c[i]) for c in cols] for i in range(n)]
        if data and all(isinstance(v, dict) for v in data.values()):
            # pandas "columns" orientation: {col: {index: value}}
            header = [str(k) for k in data]
            index = []
            seen = set()
            for v in data.values():
                for k in v:
                    if k not in seen:
                        seen.add(k)
                        index.append(k)
            return header, [[_native(data[c].get(i)) for c in data] for i in index]
        if not data:
            raise QueryError(f"Invalid JSON table (no columns): {path}")
        return _records_to_table([data], path)
    raise QueryError(f"Invalid JSON table: {path}")


def _read_parquet(path, comp):
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Reading parquet files requires the 'pyarrow' package")
    try:
        if comp:
            with _open_bytes(path, comp) as f:
                table = pq.read_table(pa.BufferReader(f.read()))
        else:
            table = pq.read_table(path)
    except Exception as e:
        raise QueryError(f"Cannot read {path}: {e}")
    header = [str(n) for n in table.column_names]
    cols = [[_native(v) for v in table.column(i).to_pylist()] for i in range(len(header))]
    return header, [[c[j] for c in cols] for j in range(table.num_rows)]


def read_file(path, fmt, comp):
    if fmt == "csv":
        return _read_delimited(path, comp, ",")
    if fmt == "tsv":
        return _read_delimited(path, comp, "\t")
    if fmt == "json":
        return _read_json(path, comp, False)
    if fmt == "jsonl":
        return _read_json(path, comp, True)
    if fmt == "parquet":
        return _read_parquet(path, comp)
    raise QueryError(f"Unsupported format: {fmt}")


def _is_empty_file(path, comp):
    """True if the file has no content (0 bytes, or only whitespace / BOM)."""
    try:
        if not comp:
            if os.path.getsize(path) == 0:
                return True
            if os.path.getsize(path) > 64:
                return False
        with _open_bytes(path, comp) as f:
            chunk = f.read(65)
        if len(chunk) > 64:
            return False
        return chunk.replace(b"\xef\xbb\xbf", b"").strip() == b""
    except (OSError, EOFError):
        return False


def load_table(sources, skip_empty=False):
    header = None
    raw = []
    first = None
    for path, fmt, comp in sources:
        if skip_empty and _is_empty_file(path, comp):
            # An empty shard contributes no rows and no schema.
            continue
        h, rows = read_file(path, fmt, comp)
        if header is None:
            header, first = h, path
        elif h != header:
            raise QueryError(
                f"Column mismatch between {os.path.basename(first)} {header} "
                f"and {os.path.basename(path)} {h}"
            )
        raw.extend(rows)
    if header is None:
        return [], []
    width = len(header)
    cols = [convert_column([r[i] for r in raw]) for i in range(width)]
    rows = [tuple(cols[i][j] for i in range(width)) for j in range(len(raw))]
    return header, rows


# --------------------------------------------------------------------------
# Evaluation helpers
# --------------------------------------------------------------------------

def _to_number(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        if _INT_RE.match(s):
            return int(s)
        if _FLOAT_RE.match(s):
            return float(s)
    return None


def compare_values(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, str) and isinstance(b, str):
        x, y = a, b
    elif isinstance(a, str) or isinstance(b, str):
        na, nb = _to_number(a), _to_number(b)
        if na is not None and nb is not None:
            x, y = na, nb
        else:
            x, y = str(a), str(b)
    else:
        x, y = a, b
    if op == "=":
        return x == y
    if op == "!=":
        return x != y
    if op == "<":
        return x < y
    if op == "<=":
        return x <= y
    if op == ">":
        return x > y
    if op == ">=":
        return x >= y
    raise QueryError(f"Unknown operator {op}")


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


def value_to_text(v):
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if v != v:
            return "NULL"
        r = round(v, 9)
        if r == int(r) and abs(r) < 1e15:
            return str(int(r))
        return repr(r)
    return str(v)


def contains_aggregate(e):
    if isinstance(e, Aggregate):
        return True
    if isinstance(e, Compare):
        return contains_aggregate(e.left) or contains_aggregate(e.right)
    if isinstance(e, Like):
        return contains_aggregate(e.left) or contains_aggregate(e.pattern)
    if isinstance(e, IsNull):
        return contains_aggregate(e.expr)
    if isinstance(e, BoolOp):
        return any(contains_aggregate(x) for x in e.items)
    if isinstance(e, (Not, Negate)):
        return contains_aggregate(e.expr)
    return False


def column_refs(e, include_agg_args=False):
    """Yield column refs in expression (outside aggregates unless asked)."""
    if isinstance(e, ColumnRef):
        yield e
    elif isinstance(e, Aggregate):
        if include_agg_args and e.arg is not None:
            yield from column_refs(e.arg, True)
    elif isinstance(e, Compare):
        yield from column_refs(e.left, include_agg_args)
        yield from column_refs(e.right, include_agg_args)
    elif isinstance(e, Like):
        yield from column_refs(e.left, include_agg_args)
        yield from column_refs(e.pattern, include_agg_args)
    elif isinstance(e, IsNull):
        yield from column_refs(e.expr, include_agg_args)
    elif isinstance(e, BoolOp):
        for x in e.items:
            yield from column_refs(x, include_agg_args)
    elif isinstance(e, (Not, Negate)):
        yield from column_refs(e.expr, include_agg_args)


def aggregates_in(e):
    if isinstance(e, Aggregate):
        yield e
    elif isinstance(e, Compare):
        yield from aggregates_in(e.left)
        yield from aggregates_in(e.right)
    elif isinstance(e, Like):
        yield from aggregates_in(e.left)
        yield from aggregates_in(e.pattern)
    elif isinstance(e, IsNull):
        yield from aggregates_in(e.expr)
    elif isinstance(e, BoolOp):
        for x in e.items:
            yield from aggregates_in(x)
    elif isinstance(e, (Not, Negate)):
        yield from aggregates_in(e.expr)


class Binding:
    def __init__(self, table_name, alias, header, rows, offset):
        self.table_name = table_name
        self.alias = alias
        self.header = header
        self.rows = rows
        self.offset = offset  # column offset in combined row
        self.col_index = {}
        for i, h in enumerate(header):
            self.col_index.setdefault(h, i)
            self.col_index.setdefault(h.lower(), i)

    def qualifiers(self):
        names = {self.table_name, self.table_name.lower()}
        if self.alias:
            names.add(self.alias)
            names.add(self.alias.lower())
        # Allow last component of nested table name when not aliased.
        return names

    def find(self, col):
        if col in self.col_index:
            return self.col_index[col]
        return self.col_index.get(col.lower())


class Engine:
    def __init__(self, data_dir, sharded=None):
        if not os.path.isdir(data_dir):
            raise QueryError(f"Data directory not found: {data_dir}")
        self.tables = discover_tables(data_dir)
        self.sharded_ids = set()
        for name, sources in (sharded or {}).items():
            self.tables[name] = sources
            self.sharded_ids.add(id(sources))
            if name.lower() != name:
                self.tables[name.lower()] = sources
        self.bindings = []

    def get_table(self, name):
        path = self.tables.get(name) or self.tables.get(name.lower())
        if path is None:
            raise QueryError(f"Unknown table: {name}")
        return load_table(path, skip_empty=id(path) in self.sharded_ids)

    # ---- column resolution ----
    def resolve(self, ref):
        if ref.resolved is not None:
            return ref.resolved
        qual = ref.qualifier
        col = ref.column
        if qual is not None:
            matches = [b for b in self.bindings if qual in b.qualifiers() or qual.lower() in b.qualifiers()]
            if not matches:
                raise QueryError(f"Unknown table or alias: {qual}")
            # Prefer alias match
            b = matches[0]
            idx = b.find(col)
            if idx is None:
                raise QueryError(f"Unknown column: {'.'.join(ref.parts)}")
            ref.resolved = b.offset + idx
            return ref.resolved
        found = []
        for b in self.bindings:
            idx = b.find(col)
            if idx is not None:
                found.append(b.offset + idx)
        if not found:
            raise QueryError(f"Unknown column: {col}")
        if len(found) > 1:
            raise QueryError(f"Ambiguous column: {col}")
        ref.resolved = found[0]
        return ref.resolved

    def resolve_all(self, e):
        for ref in column_refs(e, include_agg_args=True):
            self.resolve(ref)

    # ---- expression evaluation ----
    def eval(self, e, row, group=None):
        if isinstance(e, Literal):
            return e.value
        if isinstance(e, ColumnRef):
            return row[self.resolve(e)]
        if isinstance(e, Aggregate):
            if group is None:
                raise QueryError("Aggregate not allowed here")
            return self.eval_aggregate(e, group)
        if isinstance(e, Compare):
            return compare_values(e.op, self.eval(e.left, row, group), self.eval(e.right, row, group))
        if isinstance(e, Like):
            v = self.eval(e.left, row, group)
            p = self.eval(e.pattern, row, group)
            if v is None or p is None:
                return None
            p = value_to_text(p)
            rx = e._regex_cache.get(p)
            if rx is None:
                rx = e._regex_cache[p] = like_regex(p)
            res = rx.fullmatch(value_to_text(v)) is not None
            return (not res) if e.negate else res
        if isinstance(e, IsNull):
            v = self.eval(e.expr, row, group)
            return (v is not None) if e.negate else (v is None)
        if isinstance(e, BoolOp):
            if e.op == "AND":
                result = True
                for x in e.items:
                    v = truth(self.eval(x, row, group))
                    if v is False:
                        return False
                    if v is None:
                        result = None
                return result
            result = False
            for x in e.items:
                v = truth(self.eval(x, row, group))
                if v is True:
                    return True
                if v is None:
                    result = None
            return result
        if isinstance(e, Not):
            v = truth(self.eval(e.expr, row, group))
            return None if v is None else not v
        if isinstance(e, Negate):
            v = _to_number(self.eval(e.expr, row, group))
            return None if v is None else -v
        raise QueryError("Unsupported expression")

    def eval_aggregate(self, agg, group):
        if agg.arg is None:
            return len(group)
        idx = self.resolve(agg.arg)
        vals = [r[idx] for r in group if r[idx] is not None]
        if agg.distinct:
            seen = []
            keys = set()
            for v in vals:
                k = norm_key(v)
                if k not in keys:
                    keys.add(k)
                    seen.append(v)
            vals = seen
        f = agg.func
        if f == "COUNT":
            return len(vals)
        if not vals:
            return None
        if f == "SUM":
            nums = []
            for v in vals:
                n = _to_number(v)
                if n is None:
                    raise QueryError("SUM requires numeric values")
                nums.append(n)
            total = sum(nums)
            if isinstance(total, float):
                total = round(total, 9)
            return total
        key = sort_key
        if f == "MIN":
            return min(vals, key=key)
        if f == "MAX":
            return max(vals, key=key)
        raise QueryError(f"Unknown aggregate {f}")

    # ---- execution ----
    def execute(self, q):
        # FROM + JOIN
        header, rows = self.get_table(q.table.name)
        base = Binding(q.table.name, q.table.alias, header, rows, 0)
        self.bindings = [base]
        self.check_duplicate_aliases()
        current = list(rows)
        width = len(header)
        for j in q.joins:
            h, r = self.get_table(j.table.name)
            b = Binding(j.table.name, j.table.alias, h, r, width)
            self.bindings.append(b)
            self.check_duplicate_aliases()
            if contains_aggregate(j.on):
                raise QueryError("Aggregates not allowed in ON clause")
            self.resolve_all(j.on)
            current = self.do_join(j.kind, current, width, r, len(h), j.on, b)
            width += len(h)

        # Validate & resolve
        for item in q.items:
            if not isinstance(item.expr, Star):
                self.resolve_all(item.expr)
                for a in aggregates_in(item.expr):
                    if a.arg is not None and contains_aggregate(a.arg):
                        raise QueryError("Nested aggregates are not allowed")
        if q.where is not None:
            if contains_aggregate(q.where):
                raise QueryError("Aggregates are not allowed in WHERE")
            self.resolve_all(q.where)
        for g in q.group_by:
            self.resolve(g)
        if q.having is not None:
            self.resolve_all(q.having)

        # WHERE
        if q.where is not None:
            current = [r for r in current if truth(self.eval(q.where, r)) is True]

        # Expand select list
        items = []
        for item in q.items:
            if isinstance(item.expr, Star):
                for b in self.bindings:
                    for i, h in enumerate(b.header):
                        ref = ColumnRef([h])
                        ref.resolved = b.offset + i
                        items.append(SelectItem(ref, None, h))
            else:
                items.append(item)
        names = [it.alias if it.alias is not None else
                 (it.expr.column if isinstance(it.expr, ColumnRef) else it.text)
                 for it in items]

        grouped = bool(q.group_by) or any(contains_aggregate(it.expr) for it in items) \
            or (q.having is not None)

        alias_map = {}
        for i, it in enumerate(items):
            if it.alias is not None:
                alias_map.setdefault(it.alias, i)
                alias_map.setdefault(it.alias.lower(), i)

        # Each result entry: (output tuple, row, group)
        results = []
        if grouped:
            group_idx = [self.resolve(g) for g in q.group_by]
            group_set = set(group_idx)
            for it in items:
                for ref in column_refs(it.expr):
                    if self.resolve(ref) not in group_set:
                        raise QueryError(
                            f"Column '{'.'.join(ref.parts)}' must appear in GROUP BY or be used in an aggregate")
            if q.having is not None:
                for ref in column_refs(q.having):
                    if self.resolve(ref) not in group_set:
                        raise QueryError(
                            f"Column '{'.'.join(ref.parts)}' in HAVING must appear in GROUP BY")
            groups = {}
            order = []
            for r in current:
                k = tuple(norm_key(r[i]) for i in group_idx)
                g = groups.get(k)
                if g is None:
                    g = groups[k] = []
                    order.append(k)
                g.append(r)
            if not group_idx:
                order = [()]
                groups = {(): current}
            else:
                order.sort(key=lambda k: tuple(sort_key(v) for v in k))
            for k in order:
                grp = groups[k]
                rep = grp[0] if grp else tuple([None] * width)
                if q.having is not None and truth(self.eval(q.having, rep, grp)) is not True:
                    continue
                out = tuple(self.eval(it.expr, rep, grp) for it in items)
                results.append((out, rep, grp))
        else:
            for r in current:
                out = tuple(self.eval(it.expr, r) for it in items)
                results.append((out, r, None))

        if q.distinct:
            seen = set()
            uniq = []
            for entry in results:
                k = tuple(norm_key(v) for v in entry[0])
                if k not in seen:
                    seen.add(k)
                    uniq.append(entry)
            results = uniq

        # ORDER BY
        if q.order_by:
            keyfuncs = []
            for oi in q.order_by:
                keyfuncs.append((self.order_key_func(oi.expr, items, alias_map, grouped), oi.desc))
            for kf, desc in reversed(keyfuncs):
                results.sort(key=lambda e, kf=kf: order_sort_key(kf(e)), reverse=desc)

        start = q.offset or 0
        if q.limit is not None:
            results = results[start:start + q.limit]
        else:
            results = results[start:]
        return names, [e[0] for e in results]

    def check_duplicate_aliases(self):
        seen = set()
        for b in self.bindings:
            key = (b.alias or b.table_name).lower()
            if key in seen:
                raise QueryError(f"Duplicate table alias: {key}")
            seen.add(key)

    def order_key_func(self, expr, items, alias_map, grouped):
        if isinstance(expr, Literal) and isinstance(expr.value, int):
            pos = expr.value
            if pos < 1 or pos > len(items):
                raise QueryError(f"ORDER BY position {pos} out of range")
            return lambda e, p=pos - 1: e[0][p]
        if isinstance(expr, ColumnRef) and expr.qualifier is None:
            idx = alias_map.get(expr.column)
            if idx is None:
                idx = alias_map.get(expr.column.lower())
            if idx is not None:
                return lambda e, p=idx: e[0][p]
        # Match select item expressions textually by column
        self.resolve_all(expr)
        if grouped:
            return lambda e: self.eval(expr, e[1], e[2])
        if contains_aggregate(expr):
            raise QueryError("Aggregate in ORDER BY requires grouping")
        return lambda e: self.eval(expr, e[1])

    def do_join(self, kind, left_rows, left_width, right_rows, right_width, on, rbinding):
        left_null = tuple([None] * left_width)
        right_null = tuple([None] * right_width)
        lo, hi = left_width, left_width + right_width

        # Try hash join on simple equality of columns from each side.
        lkey = rkey = None
        if isinstance(on, Compare) and on.op == "=" and isinstance(on.left, ColumnRef) \
                and isinstance(on.right, ColumnRef):
            a, b = on.left.resolved, on.right.resolved
            if a < lo <= b < hi:
                lkey, rkey = a, b - lo
            elif b < lo <= a < hi:
                lkey, rkey = b, a - lo

        result = []
        right_matched = [False] * len(right_rows)
        if lkey is not None:
            index = {}
            for i, r in enumerate(right_rows):
                v = r[rkey]
                if v is None:
                    continue
                index.setdefault(join_key(v), []).append(i)
            for l in left_rows:
                v = l[lkey]
                matches = index.get(join_key(v), []) if v is not None else []
                if matches:
                    for i in matches:
                        right_matched[i] = True
                        result.append(l + right_rows[i])
                elif kind in ("LEFT", "FULL"):
                    result.append(l + right_null)
        else:
            for l in left_rows:
                matched = False
                for i, r in enumerate(right_rows):
                    combined = l + r
                    if truth(self.eval(on, combined)) is True:
                        matched = True
                        right_matched[i] = True
                        result.append(combined)
                if not matched and kind in ("LEFT", "FULL"):
                    result.append(l + right_null)
        if kind in ("RIGHT", "FULL"):
            for i, r in enumerate(right_rows):
                if not right_matched[i]:
                    result.append(left_null + r)
        return result


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        n = _to_number(v)
        return bool(n) if n is not None else False
    return bool(v)


def norm_key(v):
    if isinstance(v, float) and v == int(v):
        return int(v)
    return v


def join_key(v):
    if isinstance(v, str):
        n = _to_number(v)
        if n is not None:
            v = n
    return norm_key(v)


def sort_key(v):
    if v is None:
        return (0, 0)
    if isinstance(v, bool):
        return (1, int(v))
    if isinstance(v, (int, float)):
        return (1, v)
    return (2, str(v))


def order_sort_key(v):
    """ORDER BY key: NULL sorts after every non-NULL value (last in ASC,
    first in DESC)."""
    if v is None:
        return (3, 0)
    return sort_key(v)


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def md_escape(s):
    return s.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def to_markdown(names, rows):
    head = [md_escape(str(n)) for n in names]
    body = [[md_escape(value_to_text(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in head]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ["| " + " | ".join(h.ljust(widths[i]) for i, h in enumerate(head)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in body:
        lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(r)) + " |")
    return "\n".join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(names)
        for r in rows:
            w.writerow([value_to_text(v) for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV/TSV/Parquet/JSON files.")
    ap.add_argument("--data", required=True, help="Directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query string or path to SQL file")
    ap.add_argument("--out", help="Optional output CSV path")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="Merge files matching GLOB (lexicographic order) into TABLE; repeatable")
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql).strip()
        if not sql:
            raise QueryError("Empty query")
        query = Parser(sql).parse()
        sharded = parse_sharded(args.sharded)
        engine = Engine(args.data, sharded)
        names, rows = engine.execute(query)
    except QueryError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (OSError, UnicodeDecodeError, csv.Error) as e:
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
    sys.exit(main())
