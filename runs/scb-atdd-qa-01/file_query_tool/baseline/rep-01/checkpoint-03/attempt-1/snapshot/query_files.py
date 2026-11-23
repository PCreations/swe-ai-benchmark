#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally gz/bz2 compressed)."""
import argparse
import csv
import functools
import os
import re
import sys
from decimal import Decimal, InvalidOperation


class QueryError(Exception):
    pass


# ---------------------------------------------------------------------------
# Values
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r'^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$')


def parse_number(s):
    """Return int/Decimal if s looks numeric, else None."""
    if not isinstance(s, str):
        return None
    t = s.strip()
    if not _NUM_RE.match(t):
        return None
    if re.match(r'^[+-]?\d+$', t):
        return int(t)
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def is_num(v):
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def compare(a, b):
    """Three-way compare; returns None if either side is NULL."""
    if a is None or b is None:
        return None
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) or is_num(b):
        na = a if is_num(a) else parse_number(a)
        nb = b if is_num(b) else parse_number(b)
        if na is not None and nb is not None:
            return (na > nb) - (na < nb)
        a, b = format_value(a), format_value(b)
    a, b = str(a), str(b)
    return (a > b) - (a < b)


def format_value(v, null='NULL'):
    if v is None:
        return null
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, Decimal):
        s = format(v, 'f')
        return s
    return str(v)


def normalize_decimal(d):
    """Drop redundant trailing zeros (29.50 -> 29.5, 30.00 -> 30.0)."""
    if not d.is_finite():
        return d
    if d == d.to_integral_value():
        return d.quantize(Decimal('0.0'))
    n = d.normalize()
    if n.as_tuple().exponent > 0:
        n = n.quantize(Decimal(1))
    return n


def norm_key(v):
    """Normalize a value for hashing so equal values (per compare) hash equal."""
    if isinstance(v, str):
        n = parse_number(v)
        if n is not None:
            return n
    return v


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

FORMAT_EXTS = ('.csv', '.tsv', '.parquet', '.jsonl', '.ndjson', '.json')
COMPRESS_EXTS = ('.gz', '.bz2')


def split_data_filename(fn):
    """Return (stem, fmt, compression) or None if not a supported data file."""
    low = fn.lower()
    comp = None
    for ce in COMPRESS_EXTS:
        if low.endswith(ce):
            comp = ce[1:]
            low = low[:-len(ce)]
            fn = fn[:-len(ce)]
            break
    for fe in FORMAT_EXTS:
        if low.endswith(fe) and len(low) > len(fe):
            fmt = fe[1:]
            if fmt == 'ndjson':
                fmt = 'jsonl'
            return fn[:-len(fe)], fmt, comp
    return None


def open_binary(path, comp):
    if comp == 'gz':
        import gzip
        return gzip.open(path, 'rb')
    if comp == 'bz2':
        import bz2
        return bz2.open(path, 'rb')
    return open(path, 'rb')


def open_text(path, comp):
    if comp == 'gz':
        import gzip
        return gzip.open(path, 'rt', newline='', encoding='utf-8-sig')
    if comp == 'bz2':
        import bz2
        return bz2.open(path, 'rt', newline='', encoding='utf-8-sig')
    return open(path, newline='', encoding='utf-8-sig')


def convert_native(v):
    """Convert a value from JSON/Parquet into the engine's representation."""
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v != v or v in (float('inf'), float('-inf')):
            return None
        return Decimal(repr(v))
    if isinstance(v, Decimal):
        return v
    if isinstance(v, str):
        return None if v == '' else v
    if isinstance(v, bytes):
        try:
            return v.decode('utf-8')
        except UnicodeDecodeError:
            return v.hex()
    if isinstance(v, (dict, list, tuple)):
        import json
        return json.dumps(v, default=str, ensure_ascii=False)
    return str(v)


def read_delimited(path, comp, delim, kind):
    with open_text(path, comp) as f:
        reader = csv.reader(f, delimiter=delim)
        header = None
        for row in reader:
            if row and any(c.strip() for c in row):
                header = row
                break
        if header is None:
            raise QueryError("Invalid %s file (no header): %s" % (kind, path))
        header = [h.strip() for h in header]
        if any(h == '' for h in header):
            raise QueryError("Invalid %s header in %s" % (kind, path))
        raw = []
        n = len(header)
        for row in reader:
            if not row:
                continue
            if len(row) < n:
                row = row + [''] * (n - len(row))
            elif len(row) > n:
                raise QueryError("Row has too many fields in %s" % path)
            raw.append([None if v == '' else v for v in row])
    return header, raw


def records_to_table(records, path):
    header = []
    seen = set()
    for r in records:
        if not isinstance(r, dict):
            raise QueryError("Unsupported JSON structure in %s" % path)
        for k in r:
            if k not in seen:
                seen.add(k)
                header.append(k)
    raw = [[convert_native(r.get(k)) for k in header] for r in records]
    return header, raw


def json_to_table(obj, path):
    if isinstance(obj, list):
        if obj and all(isinstance(x, list) for x in obj):
            raise QueryError("Unsupported JSON structure in %s" % path)
        return records_to_table(obj, path)
    if isinstance(obj, dict):
        # pandas orient='split'
        if 'columns' in obj and 'data' in obj and isinstance(obj['columns'], list) \
                and isinstance(obj['data'], list):
            header = [str(c) for c in obj['columns']]
            raw = []
            for row in obj['data']:
                if not isinstance(row, list) or len(row) != len(header):
                    raise QueryError("Malformed JSON data in %s" % path)
                raw.append([convert_native(v) for v in row])
            return header, raw
        # pandas orient='table'
        if 'schema' in obj and 'data' in obj and isinstance(obj['data'], list):
            header, raw = records_to_table(obj['data'], path)
            fields = obj['schema'].get('fields') if isinstance(obj['schema'], dict) else None
            idx = obj['schema'].get('primaryKey') if isinstance(obj['schema'], dict) else None
            if fields and idx == ['index']:
                keep = [i for i, h in enumerate(header) if h != 'index']
                header = [header[i] for i in keep]
                raw = [[r[i] for i in keep] for r in raw]
            return header, raw
        vals = list(obj.values())
        if vals and all(isinstance(v, list) for v in vals):
            n = len(vals[0])
            if any(len(v) != n for v in vals):
                raise QueryError("JSON columns have different lengths in %s" % path)
            header = list(obj.keys())
            raw = [[convert_native(obj[k][i]) for k in header] for i in range(n)]
            return header, raw
        if vals and all(isinstance(v, dict) for v in vals):
            # pandas orient='columns': {col: {index: value}}
            header = list(obj.keys())
            index = []
            iseen = set()
            for v in vals:
                for k in v:
                    if k not in iseen:
                        iseen.add(k)
                        index.append(k)
            raw = [[convert_native(obj[c].get(i)) for c in header] for i in index]
            return header, raw
        if not vals:
            return [], []
        # single record
        return records_to_table([obj], path)
    raise QueryError("Unsupported JSON structure in %s" % path)


def read_json(path, comp, fmt):
    import json
    with open_text(path, comp) as f:
        text = f.read()
    if fmt == 'json':
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
            fmt = 'jsonl'
        if obj is not None:
            return json_to_table(obj, path)
    records = []
    for ln, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as e:
            raise QueryError("Invalid JSON on line %d of %s: %s" % (ln, path, e))
    return records_to_table(records, path)


def read_parquet(path, comp):
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise QueryError("Parquet support requires the 'pyarrow' package")
    try:
        if comp:
            import io
            with open_binary(path, comp) as f:
                src = io.BytesIO(f.read())
        else:
            src = path
        tbl = pq.read_table(src)
    except QueryError:
        raise
    except Exception as e:
        raise QueryError("Cannot read parquet file %s: %s" % (path, e))
    header = list(tbl.column_names)
    # drop pandas index columns that were stored as regular columns
    meta = tbl.schema.pandas_metadata or {}
    idx_cols = [c for c in meta.get('index_columns', []) if isinstance(c, str)]
    keep = [i for i, h in enumerate(header) if h not in idx_cols]
    cols = []
    for i in keep:
        cols.append([convert_native(v) for v in tbl.column(i).to_pylist()])
    header = [header[i] for i in keep]
    raw = [list(r) for r in zip(*cols)] if cols else []
    if cols and not raw:
        raw = []
    return header, raw


def read_data_file(path, fmt, comp):
    try:
        if fmt == 'csv':
            return read_delimited(path, comp, ',', 'CSV')
        if fmt == 'tsv':
            return read_delimited(path, comp, '\t', 'TSV')
        if fmt in ('json', 'jsonl'):
            return read_json(path, comp, fmt)
        if fmt == 'parquet':
            return read_parquet(path, comp)
    except QueryError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, csv.Error, ValueError) as e:
        raise QueryError("Cannot read %s: %s" % (path, e))
    raise QueryError("Unsupported file format: %s" % path)


class Table:
    def __init__(self, name, path, fmt='csv', comp=None, sharded=False):
        self.name = name
        self.files = [(path, fmt, comp)] if path is not None else []
        self.sharded = sharded
        self._loaded = False
        self.columns = []
        self.types = []
        self.rows = []

    @property
    def path(self):
        return self.files[0][0]

    def add_file(self, path, fmt, comp):
        self.files.append((path, fmt, comp))

    def load(self):
        if self._loaded:
            return
        header = None
        raw = []
        first_path = None
        for path, fmt, comp in self.files:
            if self.sharded and is_empty_file(path, comp):
                continue
            h, r = read_data_file(path, fmt, comp)
            if not h and self.sharded and not r:
                continue
            if not h:
                raise QueryError("No columns found in %s" % path)
            if len(set(h)) != len(h):
                raise QueryError("Duplicate column names in %s" % path)
            if header is None:
                header = h
                first_path = path
                raw.extend(r)
                continue
            if h != header:
                if set(h) != set(header):
                    raise QueryError(
                        "Column mismatch for table '%s': %s has columns [%s] but %s has [%s]"
                        % (self.name, first_path, ', '.join(header), path, ', '.join(h)))
                pos = [h.index(c) for c in header]
                r = [[row[p] for p in pos] for row in r]
            raw.extend(r)
        if header is None:
            header = []
        types = []
        for ci in range(len(header)):
            numeric = True
            for row in raw:
                v = row[ci]
                if v is None or is_num(v):
                    continue
                if isinstance(v, str) and parse_number(v) is not None:
                    continue
                numeric = False
                break
            types.append('num' if numeric else 'str')
        rows = []
        for row in raw:
            out = []
            for ci, v in enumerate(row):
                if v is None:
                    out.append(None)
                elif types[ci] == 'num':
                    out.append(v if is_num(v) else parse_number(v))
                elif isinstance(v, str) or isinstance(v, bool):
                    out.append(v)
                else:
                    out.append(format_value(v))
            rows.append(tuple(out))
        self.columns = header
        self.types = types
        self.rows = rows
        self._loaded = True


def is_empty_file(path, comp):
    try:
        with open_binary(path, comp) as f:
            data = f.read(65536)
            while data:
                if data.strip():
                    return False
                data = f.read(65536)
        return True
    except (OSError, EOFError, ValueError):
        return False


def sharded_table(spec):
    import glob
    if '=' not in spec:
        raise QueryError("Invalid --sharded value (expected <table_name>=<glob>): %s" % spec)
    name, pattern = spec.split('=', 1)
    name = name.strip()
    if not name or not pattern:
        raise QueryError("Invalid --sharded value (expected <table_name>=<glob>): %s" % spec)
    t = Table(name, None, sharded=True)
    for path in sorted(glob.glob(pattern, recursive=True)):
        if not os.path.isfile(path):
            continue
        info = split_data_filename(os.path.basename(path))
        if info is None:
            continue
        _, fmt, comp = info
        t.add_file(path, fmt, comp)
    return t


def discover_tables(data_dir):
    if not os.path.isdir(data_dir):
        raise QueryError("Data directory not found: %s" % data_dir)
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        for fn in sorted(files):
            info = split_data_filename(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, data_dir)
            parts = rel.split(os.sep)
            parts[-1] = stem
            name = '.'.join(p.replace('.', '_') for p in parts)
            key = name.lower()
            if key in tables:
                tables[key].add_file(full, fmt, comp)
            else:
                tables[key] = Table(name, full, fmt, comp)
    return tables


# ---------------------------------------------------------------------------
# Tokenizer
# ---------------------------------------------------------------------------

KEYWORDS = {
    'SELECT', 'DISTINCT', 'FROM', 'AS', 'INNER', 'LEFT', 'RIGHT', 'FULL',
    'OUTER', 'JOIN', 'ON', 'WHERE', 'GROUP', 'BY', 'HAVING', 'ORDER', 'ASC',
    'DESC', 'LIMIT', 'OFFSET', 'AND', 'OR', 'NOT', 'LIKE', 'IS', 'NULL',
    'IN', 'BETWEEN', 'CROSS', 'UNION', 'INSERT', 'UPDATE', 'DELETE',
}


class Tok:
    __slots__ = ('kind', 'value', 'start', 'end')

    def __init__(self, kind, value, start, end):
        self.kind = kind      # 'kw', 'ident', 'qident', 'str', 'num', 'op', 'eof'
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return 'Tok(%s,%r)' % (self.kind, self.value)


def tokenize(sql):
    toks = []
    i = 0
    n = len(sql)
    while i < n:
        c = sql[i]
        if c.isspace():
            i += 1
            continue
        if sql.startswith('--', i):
            j = sql.find('\n', i)
            i = n if j < 0 else j + 1
            continue
        if sql.startswith('/*', i):
            j = sql.find('*/', i + 2)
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
            toks.append(Tok('str', ''.join(buf), i, j + 1))
            i = j + 1
            continue
        if c in '"`[':
            close = {'"': '"', '`': '`', '[': ']'}[c]
            j = sql.find(close, i + 1)
            if j < 0:
                raise QueryError("Unterminated quoted identifier")
            toks.append(Tok('qident', sql[i + 1:j], i, j + 1))
            i = j + 1
            continue
        if c.isdigit() or (c == '.' and i + 1 < n and sql[i + 1].isdigit()
                           and not (toks and toks[-1].kind in ('ident', 'qident'))):
            m = re.compile(r'\d*\.?\d+([eE][+-]?\d+)?|\d+\.?').match(sql, i)
            text = m.group(0)
            j = m.end()
            if j < n and (sql[j].isalpha() or sql[j] == '_'):
                # identifier starting with digits (e.g. 2020_sales)
                m2 = re.compile(r'[A-Za-z0-9_$]+').match(sql, i)
                toks.append(Tok('ident', m2.group(0), i, m2.end()))
                i = m2.end()
                continue
            toks.append(Tok('num', parse_number(text), i, j))
            i = j
            continue
        if c.isalpha() or c == '_':
            m = re.compile(r'[A-Za-z_][A-Za-z0-9_$]*').match(sql, i)
            word = m.group(0)
            if word.upper() in KEYWORDS:
                toks.append(Tok('kw', word.upper(), i, m.end()))
            else:
                toks.append(Tok('ident', word, i, m.end()))
            i = m.end()
            continue
        two = sql[i:i + 2]
        if two in ('<=', '>=', '!=', '<>', '=='):
            toks.append(Tok('op', {'<>': '!=', '==': '='}.get(two, two), i, i + 2))
            i += 2
            continue
        if c in '=<>(),.*;-+':
            toks.append(Tok('op', c, i, i + 1))
            i += 1
            continue
        raise QueryError("Unexpected character %r at position %d" % (c, i))
    toks.append(Tok('eof', None, n, n))
    return toks


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------

class Col:
    def __init__(self, parts, text):
        self.qual = '.'.join(parts[:-1]) if len(parts) > 1 else None
        self.name = parts[-1]
        self.text = text
        self.ref = None          # (src_idx, col_idx) after binding
        self.out_idx = None      # index into select outputs (alias reference)


class Lit:
    def __init__(self, value, text):
        self.value = value
        self.text = text


class Agg:
    def __init__(self, func, arg, distinct, text):
        self.func = func         # COUNT/SUM/MIN/MAX
        self.arg = arg           # Col or None for *
        self.distinct = distinct
        self.text = text


class Cmp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate
        self._rx = {}


class IsNull:
    def __init__(self, expr, negate):
        self.expr, self.negate = expr, negate


class InList:
    def __init__(self, expr, items, negate):
        self.expr, self.items, self.negate = expr, items, negate


class Between:
    def __init__(self, expr, lo, hi, negate):
        self.expr, self.lo, self.hi, self.negate = expr, lo, hi, negate


class BoolOp:
    def __init__(self, op, items):
        self.op, self.items = op, items


class Not:
    def __init__(self, expr):
        self.expr = expr


class Star:
    def __init__(self, qual):
        self.qual = qual


class SelectItem:
    def __init__(self, expr, alias, text):
        self.expr, self.alias, self.text = expr, alias, text


class TableRef:
    def __init__(self, name, alias):
        self.name, self.alias = name, alias


class Join:
    def __init__(self, kind, table, cond):
        self.kind, self.table, self.cond = kind, table, cond


class OrderItem:
    def __init__(self, expr, desc, nulls_first):
        self.expr, self.desc, self.nulls_first = expr, desc, nulls_first


class Query:
    def __init__(self):
        self.distinct = False
        self.select = []
        self.from_ = None
        self.joins = []
        self.where = None
        self.group_by = []
        self.having = None
        self.order_by = []
        self.limit = None
        self.offset = None


def children(e):
    if isinstance(e, Cmp):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.left, e.pattern]
    if isinstance(e, IsNull):
        return [e.expr]
    if isinstance(e, InList):
        return [e.expr] + list(e.items)
    if isinstance(e, Between):
        return [e.expr, e.lo, e.hi]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, Not):
        return [e.expr]
    if isinstance(e, Agg):
        return [e.arg] if e.arg is not None else []
    return []


def walk(e):
    yield e
    for c in children(e):
        for x in walk(c):
            yield x


def contains_agg(e):
    return any(isinstance(x, Agg) for x in walk(e))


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
        if t.kind != 'eof':
            self.pos += 1
        return t

    def is_kw(self, *kws, k=0):
        t = self.peek(k)
        return t.kind == 'kw' and t.value in kws

    def is_op(self, op, k=0):
        t = self.peek(k)
        return t.kind == 'op' and t.value == op

    def accept_kw(self, kw):
        if self.is_kw(kw):
            return self.next()
        return None

    def accept_op(self, op):
        if self.is_op(op):
            return self.next()
        return None

    def expect_kw(self, kw):
        t = self.accept_kw(kw)
        if t is None:
            raise QueryError("Expected %s near %s" % (kw, self.where()))
        return t

    def expect_op(self, op):
        t = self.accept_op(op)
        if t is None:
            raise QueryError("Expected '%s' near %s" % (op, self.where()))
        return t

    def where(self):
        t = self.peek()
        if t.kind == 'eof':
            return 'end of query'
        return repr(self.sql[t.start:t.start + 20])

    def ident(self, what='identifier'):
        t = self.peek()
        if t.kind in ('ident', 'qident'):
            self.next()
            return t.value
        raise QueryError("Expected %s near %s" % (what, self.where()))

    def is_ident(self, k=0):
        return self.peek(k).kind in ('ident', 'qident')

    # -- query ---------------------------------------------------------
    def parse(self):
        q = Query()
        self.expect_kw('SELECT')
        if self.accept_kw('DISTINCT'):
            q.distinct = True
        q.select.append(self.select_item())
        while self.accept_op(','):
            q.select.append(self.select_item())
        self.expect_kw('FROM')
        q.from_ = self.table_ref()
        while True:
            kind = None
            if self.is_kw('JOIN'):
                kind = 'INNER'
            elif self.is_kw('INNER') and self.is_kw('JOIN', k=1):
                self.next()
                kind = 'INNER'
            elif self.is_kw('LEFT', 'RIGHT', 'FULL'):
                kind = self.next().value
                self.accept_kw('OUTER')
                if not self.is_kw('JOIN'):
                    raise QueryError("Expected JOIN near %s" % self.where())
            elif self.is_kw('CROSS'):
                raise QueryError("CROSS JOIN is not supported")
            if kind is None:
                break
            self.expect_kw('JOIN')
            tref = self.table_ref()
            self.expect_kw('ON')
            cond = self.bool_expr()
            q.joins.append(Join(kind, tref, cond))
        if self.accept_kw('WHERE'):
            q.where = self.bool_expr()
        if self.accept_kw('GROUP'):
            self.expect_kw('BY')
            q.group_by.append(self.operand())
            while self.accept_op(','):
                q.group_by.append(self.operand())
        if self.accept_kw('HAVING'):
            q.having = self.bool_expr()
        if self.accept_kw('ORDER'):
            self.expect_kw('BY')
            q.order_by.append(self.order_item())
            while self.accept_op(','):
                q.order_by.append(self.order_item())
        # LIMIT / OFFSET in either order
        for _ in range(2):
            if q.limit is None and self.accept_kw('LIMIT'):
                q.limit = self.nonneg_int('LIMIT')
            elif q.offset is None and self.accept_kw('OFFSET'):
                q.offset = self.nonneg_int('OFFSET')
        while self.accept_op(';'):
            pass
        if self.peek().kind != 'eof':
            raise QueryError("Unexpected token near %s" % self.where())
        return q

    def nonneg_int(self, what):
        t = self.next()
        if t.kind != 'num' or not isinstance(t.value, int) or t.value < 0:
            raise QueryError("%s requires a non-negative integer" % what)
        return t.value

    def table_ref(self):
        parts = [self.ident('table name')]
        while self.is_op('.') and self.is_ident(1):
            self.next()
            parts.append(self.ident())
        name = '.'.join(parts)
        alias = None
        if self.accept_kw('AS'):
            alias = self.ident('alias')
        elif self.is_ident():
            alias = self.ident()
        return TableRef(name, alias)

    def select_item(self):
        start = self.peek().start
        if self.is_op('*'):
            self.next()
            return SelectItem(Star(None), None, '*')
        # qualified star: a.b.*
        k = 0
        while self.is_ident(k) and self.is_op('.', k + 1):
            k += 2
        if k > 0 and self.is_op('*', k):
            parts = []
            while not self.is_op('*'):
                parts.append(self.ident())
                self.expect_op('.')
            self.next()
            return SelectItem(Star('.'.join(parts)), None, self.sql[start:self.toks[self.pos - 1].end])
        expr = self.bool_expr()
        end = self.toks[self.pos - 1].end
        text = self.sql[start:end]
        alias = None
        if self.accept_kw('AS'):
            t = self.peek()
            if t.kind in ('ident', 'qident', 'str'):
                self.next()
                alias = t.value
            else:
                raise QueryError("Expected alias near %s" % self.where())
        elif self.is_ident():
            alias = self.ident()
        return SelectItem(expr, alias, text)

    def order_item(self):
        expr = self.bool_expr()
        desc = False
        if self.accept_kw('DESC'):
            desc = True
        else:
            self.accept_kw('ASC')
        nulls_first = None
        t = self.peek()
        if t.kind == 'ident' and t.value.upper() == 'NULLS':
            self.next()
            w = self.ident().upper()
            if w not in ('FIRST', 'LAST'):
                raise QueryError("Expected FIRST or LAST after NULLS")
            nulls_first = (w == 'FIRST')
        return OrderItem(expr, desc, nulls_first)

    # -- expressions ---------------------------------------------------
    def bool_expr(self):
        items = [self.and_expr()]
        while self.accept_kw('OR'):
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else BoolOp('OR', items)

    def and_expr(self):
        items = [self.not_expr()]
        while self.accept_kw('AND'):
            items.append(self.not_expr())
        return items[0] if len(items) == 1 else BoolOp('AND', items)

    def not_expr(self):
        if self.accept_kw('NOT'):
            return Not(self.not_expr())
        return self.predicate()

    def predicate(self):
        left = self.operand()
        t = self.peek()
        if t.kind == 'op' and t.value in ('=', '!=', '<', '<=', '>', '>='):
            self.next()
            right = self.operand()
            return Cmp(t.value, left, right)
        negate = False
        if self.is_kw('NOT') and self.is_kw('LIKE', 'IN', 'BETWEEN', k=1):
            self.next()
            negate = True
        if self.accept_kw('LIKE'):
            return Like(left, self.operand(), negate)
        if self.accept_kw('IN'):
            self.expect_op('(')
            items = [self.operand()]
            while self.accept_op(','):
                items.append(self.operand())
            self.expect_op(')')
            return InList(left, items, negate)
        if self.accept_kw('BETWEEN'):
            lo = self.operand()
            self.expect_kw('AND')
            hi = self.operand()
            return Between(left, lo, hi, negate)
        if negate:
            raise QueryError("Unexpected NOT near %s" % self.where())
        if self.accept_kw('IS'):
            neg = bool(self.accept_kw('NOT'))
            self.expect_kw('NULL')
            return IsNull(left, neg)
        return left

    def operand(self):
        t = self.peek()
        if t.kind == 'op' and t.value == '(':
            self.next()
            e = self.bool_expr()
            self.expect_op(')')
            return e
        if t.kind == 'op' and t.value in ('-', '+'):
            self.next()
            n = self.next()
            if n.kind != 'num':
                raise QueryError("Expected number after '%s'" % t.value)
            v = -n.value if t.value == '-' else n.value
            return Lit(v, self.sql[t.start:n.end])
        if t.kind == 'str':
            self.next()
            return Lit(t.value, self.sql[t.start:t.end])
        if t.kind == 'num':
            self.next()
            return Lit(t.value, self.sql[t.start:t.end])
        if t.kind == 'kw' and t.value == 'NULL':
            self.next()
            return Lit(None, 'NULL')
        if t.kind == 'ident' and self.is_op('(', 1):
            return self.func_call()
        if t.kind in ('ident', 'qident'):
            return self.column_ref()
        raise QueryError("Unexpected token near %s" % self.where())

    def column_ref(self):
        start = self.peek().start
        parts = [self.ident('column')]
        while self.is_op('.') and self.is_ident(1):
            self.next()
            parts.append(self.ident())
        return Col(parts, self.sql[start:self.toks[self.pos - 1].end])

    def func_call(self):
        t = self.next()
        fname = t.value.upper()
        if fname not in ('COUNT', 'SUM', 'MIN', 'MAX'):
            raise QueryError("Unsupported function: %s" % t.value)
        self.expect_op('(')
        distinct = bool(self.accept_kw('DISTINCT'))
        if self.is_op('*'):
            if fname != 'COUNT' or distinct:
                raise QueryError("%s(*) is not supported" % fname)
            self.next()
            arg = None
        else:
            if not self.is_ident():
                raise QueryError("Aggregate %s expects a column reference" % fname)
            arg = self.column_ref()
        end = self.expect_op(')').end
        return Agg(fname, arg, distinct, self.sql[t.start:end])


# ---------------------------------------------------------------------------
# Binding / validation
# ---------------------------------------------------------------------------

class Source:
    def __init__(self, table, alias):
        self.table = table
        self.alias = alias

    def names(self):
        out = {self.table.name.lower()}
        if self.alias:
            out = {self.alias.lower()}
            out.add(self.table.name.lower())
        return out


class Binder:
    def __init__(self, sources):
        self.sources = sources
        self.alias_map = {}   # lower alias -> select index

    def find_col(self, col, upto=None):
        srcs = self.sources if upto is None else self.sources[:upto]
        cands = []
        for si, s in enumerate(srcs):
            if col.qual is not None:
                q = col.qual.lower()
                if s.alias and s.alias.lower() == q:
                    pass
                elif s.table.name.lower() == q and not any(
                        o.alias and o.alias.lower() == q for o in srcs):
                    pass
                else:
                    continue
            cols = s.table.columns
            idx = [ci for ci, c in enumerate(cols) if c == col.name]
            if not idx:
                idx = [ci for ci, c in enumerate(cols) if c.lower() == col.name.lower()]
            for ci in idx:
                cands.append((si, ci))
        if col.qual is not None and not any(
                (s.alias and s.alias.lower() == col.qual.lower()) or
                s.table.name.lower() == col.qual.lower() for s in srcs):
            raise QueryError("Unknown table or alias: %s" % col.qual)
        if len(cands) > 1:
            raise QueryError("Ambiguous column reference: %s" % col.text)
        return cands[0] if cands else None

    def bind(self, e, allow_agg, allow_alias=False, upto=None, ctx='expression'):
        for x in walk(e):
            if isinstance(x, Agg):
                if not allow_agg:
                    raise QueryError("Aggregate functions are not allowed in %s" % ctx)
                for y in walk(x.arg) if x.arg is not None else []:
                    if isinstance(y, Agg):
                        raise QueryError("Nested aggregates are not allowed")
            if isinstance(x, Col):
                ref = self.find_col(x, upto)
                if ref is None:
                    if allow_alias and x.qual is None and x.name.lower() in self.alias_map:
                        x.out_idx = self.alias_map[x.name.lower()]
                        continue
                    raise QueryError("Unknown column: %s" % x.text)
                x.ref = ref
            if isinstance(x, Agg) and x.func == 'SUM' and x.arg is not None:
                si, ci = x.arg.ref if x.arg.ref else self.find_col(x.arg, upto) or (None, None)
                if si is not None and self.sources[si].table.types[ci] != 'num':
                    raise QueryError("SUM requires a numeric column: %s" % x.arg.text)


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def like_match(node, value, pattern):
    rx = node._rx.get(pattern)
    if rx is None:
        out = []
        for ch in pattern:
            if ch == '%':
                out.append('.*')
            elif ch == '_':
                out.append('.')
            else:
                out.append(re.escape(ch))
        rx = re.compile(''.join(out), re.DOTALL)
        node._rx[pattern] = rx
    return rx.fullmatch(value) is not None


def truth(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    return bool(v)


class Evaluator:
    """ctx: ('row', combined_row) or ('group', rows)."""

    def __init__(self, select_exprs):
        self.select_exprs = select_exprs

    def ev(self, e, ctx):
        if isinstance(e, Lit):
            return e.value
        if isinstance(e, Col):
            if e.out_idx is not None:
                return self.ev(self.select_exprs[e.out_idx], ctx)
            row = ctx[1] if ctx[0] == 'row' else (ctx[1][0] if ctx[1] else None)
            if row is None:
                return None
            si, ci = e.ref
            r = row[si]
            return None if r is None else r[ci]
        if isinstance(e, Agg):
            if ctx[0] != 'group':
                raise QueryError("Aggregate used outside of aggregation context")
            return self.agg(e, ctx[1])
        if isinstance(e, Cmp):
            c = compare(self.ev(e.left, ctx), self.ev(e.right, ctx))
            if c is None:
                return None
            return {'=': c == 0, '!=': c != 0, '<': c < 0, '<=': c <= 0,
                    '>': c > 0, '>=': c >= 0}[e.op]
        if isinstance(e, Like):
            v = self.ev(e.left, ctx)
            p = self.ev(e.pattern, ctx)
            if v is None or p is None:
                return None
            r = like_match(e, format_value(v), format_value(p))
            return (not r) if e.negate else r
        if isinstance(e, IsNull):
            r = self.ev(e.expr, ctx) is None
            return (not r) if e.negate else r
        if isinstance(e, InList):
            v = self.ev(e.expr, ctx)
            if v is None:
                return None
            saw_null = False
            for it in e.items:
                c = compare(v, self.ev(it, ctx))
                if c is None:
                    saw_null = True
                elif c == 0:
                    return not e.negate
            if saw_null:
                return None
            return e.negate
        if isinstance(e, Between):
            v = self.ev(e.expr, ctx)
            a = compare(v, self.ev(e.lo, ctx))
            b = compare(v, self.ev(e.hi, ctx))
            if a is None or b is None:
                return None
            r = a >= 0 and b <= 0
            return (not r) if e.negate else r
        if isinstance(e, BoolOp):
            if e.op == 'AND':
                res = True
                for it in e.items:
                    t = truth(self.ev(it, ctx))
                    if t is False:
                        return False
                    if t is None:
                        res = None
                return res
            res = False
            for it in e.items:
                t = truth(self.ev(it, ctx))
                if t is True:
                    return True
                if t is None:
                    res = None
            return res
        if isinstance(e, Not):
            t = truth(self.ev(e.expr, ctx))
            return None if t is None else (not t)
        raise QueryError("Cannot evaluate expression")

    def agg(self, e, rows):
        if e.arg is None:
            return len(rows)
        vals = []
        for r in rows:
            v = self.ev(e.arg, ('row', r))
            if v is not None:
                vals.append(v)
        if e.distinct:
            seen = set()
            uniq = []
            for v in vals:
                k = norm_key(v)
                if k not in seen:
                    seen.add(k)
                    uniq.append(v)
            vals = uniq
        if e.func == 'COUNT':
            return len(vals)
        if not vals:
            return None
        if e.func == 'SUM':
            total = 0
            for v in vals:
                if not is_num(v):
                    n = parse_number(v)
                    if n is None:
                        raise QueryError("SUM requires numeric values")
                    v = n
                total += v
            if isinstance(total, Decimal):
                total = normalize_decimal(total)
            return total
        best = vals[0]
        for v in vals[1:]:
            c = compare(v, best)
            if (e.func == 'MIN' and c < 0) or (e.func == 'MAX' and c > 0):
                best = v
        return best


def sort_cmp(a, b):
    """Compare two non-null values for sorting (total order)."""
    if is_num(a) and is_num(b):
        return (a > b) - (a < b)
    if is_num(a) != is_num(b):
        return -1 if is_num(a) else 1
    a, b = str(a), str(b)
    return (a > b) - (a < b)


def make_sort_key(specs):
    """specs: list of (desc, nulls_first). Keys are lists of values."""
    def cmp(x, y):
        for i, (desc, nulls_first) in enumerate(specs):
            a, b = x[i], y[i]
            if nulls_first is None:
                nf = desc  # NULLs last for ASC, first for DESC
            else:
                nf = nulls_first
            if a is None and b is None:
                continue
            if a is None:
                return -1 if nf else 1
            if b is None:
                return 1 if nf else -1
            c = sort_cmp(a, b)
            if c:
                return -c if desc else c
        return 0
    return functools.cmp_to_key(cmp)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def same_expr(a, b):
    if type(a) is not type(b):
        return False
    if isinstance(a, Col):
        return a.ref is not None and a.ref == b.ref
    if isinstance(a, Lit):
        return a.value == b.value
    if isinstance(a, Agg):
        if a.func != b.func or a.distinct != b.distinct:
            return False
        if a.arg is None or b.arg is None:
            return a.arg is None and b.arg is None
        return same_expr(a.arg, b.arg)
    ca, cb = children(a), children(b)
    if len(ca) != len(cb):
        return False
    for attr in ('op', 'negate'):
        if getattr(a, attr, None) != getattr(b, attr, None):
            return False
    return all(same_expr(x, y) for x, y in zip(ca, cb))


def execute(q, tables):
    # resolve sources
    sources = []
    seen_names = set()
    for tref in [q.from_] + [j.table for j in q.joins]:
        t = tables.get(tref.name.lower())
        if t is None:
            raise QueryError("Unknown table: %s" % tref.name)
        t.load()
        key = (tref.alias or tref.name).lower()
        if key in seen_names:
            raise QueryError("Duplicate table name or alias: %s" % (tref.alias or tref.name))
        seen_names.add(key)
        sources.append(Source(t, tref.alias))

    binder = Binder(sources)

    # expand select list
    items = []   # (expr, name)
    for si in q.select:
        if isinstance(si.expr, Star):
            matched = False
            for idx, s in enumerate(sources):
                if si.expr.qual is not None:
                    ql = si.expr.qual.lower()
                    if not ((s.alias and s.alias.lower() == ql) or s.table.name.lower() == ql):
                        continue
                matched = True
                for ci, cname in enumerate(s.table.columns):
                    c = Col([cname], cname)
                    c.ref = (idx, ci)
                    items.append((c, cname))
            if not matched:
                raise QueryError("Unknown table or alias: %s" % si.expr.qual)
            continue
        binder.bind(si.expr, allow_agg=True, ctx='SELECT')
        if si.alias is not None:
            name = si.alias
        elif isinstance(si.expr, Col):
            name = sources[si.expr.ref[0]].table.columns[si.expr.ref[1]]
        else:
            name = si.text
        items.append((si.expr, name))

    select_exprs = [e for e, _ in items]
    names = [n for _, n in items]
    for i, (_, n) in enumerate(items):
        binder.alias_map.setdefault(n.lower(), i)
    alias_only = {n.lower(): i for i, (si) in enumerate(q.select)
                  for n in ([si.alias] if si.alias else [])}

    for i, j in enumerate(q.joins):
        binder.bind(j.cond, allow_agg=False, upto=i + 2, ctx='JOIN condition')
    if q.where is not None:
        binder.bind(q.where, allow_agg=False, ctx='WHERE')

    # GROUP BY: column refs; allow select alias fallback
    group_exprs = []
    for g in q.group_by:
        if isinstance(g, Lit) and isinstance(g.value, int):
            if not 1 <= g.value <= len(select_exprs):
                raise QueryError("GROUP BY position out of range")
            g = select_exprs[g.value - 1]
        elif isinstance(g, Col) and binder.find_col(g) is None and g.qual is None \
                and g.name.lower() in binder.alias_map:
            g = select_exprs[binder.alias_map[g.name.lower()]]
        else:
            binder.bind(g, allow_agg=False, ctx='GROUP BY')
        if contains_agg(g):
            raise QueryError("Aggregate functions are not allowed in GROUP BY")
        group_exprs.append(g)

    if q.having is not None:
        binder.bind(q.having, allow_agg=True, allow_alias=True, ctx='HAVING')

    # ORDER BY binding
    order_specs = []   # (kind, value) kind: 'out' index or 'expr'
    for oi in q.order_by:
        e = oi.expr
        if isinstance(e, Lit) and isinstance(e.value, int) and not isinstance(e.value, bool):
            if not 1 <= e.value <= len(select_exprs):
                raise QueryError("ORDER BY position out of range")
            order_specs.append(('out', e.value - 1))
            continue
        if isinstance(e, Col) and e.qual is None and e.name.lower() in alias_only:
            order_specs.append(('out', alias_only[e.name.lower()]))
            continue
        binder.bind(e, allow_agg=True, allow_alias=True, ctx='ORDER BY')
        idx = None
        for i, se in enumerate(select_exprs):
            if same_expr(e, se):
                idx = i
                break
        if idx is not None:
            order_specs.append(('out', idx))
        else:
            order_specs.append(('expr', e))

    has_agg = any(contains_agg(e) for e in select_exprs) or \
        (q.having is not None and contains_agg(q.having)) or \
        any(k == 'expr' and contains_agg(v) for k, v in order_specs)
    grouped = bool(group_exprs) or has_agg or q.having is not None

    if grouped:
        def check(e, ctx):
            if any(same_expr(e, g) for g in group_exprs):
                return
            if isinstance(e, Agg):
                return
            if isinstance(e, Col):
                if e.out_idx is not None:
                    return check(select_exprs[e.out_idx], ctx)
                raise QueryError("Column %s must appear in GROUP BY or be used in an aggregate (%s)"
                                 % (e.text, ctx))
            for c in children(e):
                check(c, ctx)
        for e in select_exprs:
            check(e, 'SELECT')
        if q.having is not None:
            check(q.having, 'HAVING')
        for k, v in order_specs:
            if k == 'expr':
                check(v, 'ORDER BY')

    ev = Evaluator(select_exprs)

    # FROM + JOINs
    rows = [(r,) for r in sources[0].table.rows]
    for ji, j in enumerate(q.joins):
        right_rows = sources[ji + 1].table.rows
        nleft = ji + 1
        out = []
        matched_right = [False] * len(right_rows)
        # try hash join on simple equality
        hash_plan = None
        c = j.cond
        if isinstance(c, Cmp) and c.op == '=' and isinstance(c.left, Col) and isinstance(c.right, Col):
            ls, rs = c.left.ref[0], c.right.ref[0]
            if ls < nleft and rs == nleft:
                hash_plan = (c.left, c.right)
            elif rs < nleft and ls == nleft:
                hash_plan = (c.right, c.left)
        if hash_plan is not None:
            lcol, rcol = hash_plan
            index = {}
            for ri, rr in enumerate(right_rows):
                v = rr[rcol.ref[1]]
                if v is None:
                    continue
                index.setdefault(norm_key(v), []).append(ri)
            for lr in rows:
                v = ev.ev(lcol, ('row', lr))
                hits = index.get(norm_key(v), []) if v is not None else []
                for ri in hits:
                    out.append(lr + (right_rows[ri],))
                    matched_right[ri] = True
                if not hits and j.kind in ('LEFT', 'FULL'):
                    out.append(lr + (None,))
        else:
            for lr in rows:
                hit = False
                for ri, rr in enumerate(right_rows):
                    comb = lr + (rr,)
                    if truth(ev.ev(c, ('row', comb))) is True:
                        out.append(comb)
                        matched_right[ri] = True
                        hit = True
                if not hit and j.kind in ('LEFT', 'FULL'):
                    out.append(lr + (None,))
        if j.kind in ('RIGHT', 'FULL'):
            for ri, rr in enumerate(right_rows):
                if not matched_right[ri]:
                    out.append((None,) * nleft + (rr,))
        rows = out

    if q.where is not None:
        rows = [r for r in rows if truth(ev.ev(q.where, ('row', r))) is True]

    # build contexts
    if grouped:
        if group_exprs:
            groups = {}
            order = []
            for r in rows:
                key = tuple(norm_key(ev.ev(g, ('row', r))) for g in group_exprs)
                if key not in groups:
                    groups[key] = []
                    order.append(key)
                groups[key].append(r)
            ctxs = [('group', groups[k]) for k in order]
            if not q.order_by:
                keyf = make_sort_key([(False, None)] * len(group_exprs))
                ctxs.sort(key=lambda cx: keyf([ev.ev(g, cx) for g in group_exprs]))
        else:
            ctxs = [('group', rows)]
        if q.having is not None:
            ctxs = [cx for cx in ctxs if truth(ev.ev(q.having, cx)) is True]
    else:
        ctxs = [('row', r) for r in rows]

    results = []
    for cx in ctxs:
        vals = [ev.ev(e, cx) for e in select_exprs]
        results.append((vals, cx))

    if order_specs:
        keyf = make_sort_key([(oi.desc, oi.nulls_first) for oi in q.order_by])

        def sk(item):
            vals, cx = item
            k = []
            for kind, v in order_specs:
                k.append(vals[v] if kind == 'out' else ev.ev(v, cx))
            return keyf(k)
        results.sort(key=sk)

    out_rows = [vals for vals, _ in results]
    if q.distinct:
        seen = set()
        uniq = []
        for vals in out_rows:
            k = tuple(norm_key(v) for v in vals)
            if k not in seen:
                seen.add(k)
                uniq.append(vals)
        out_rows = uniq

    off = q.offset or 0
    out_rows = out_rows[off:]
    if q.limit is not None:
        out_rows = out_rows[:q.limit]
    return names, out_rows


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def to_markdown(names, rows):
    def esc(s):
        return s.replace('|', '\\|').replace('\n', ' ').replace('\r', '')
    header = [esc(n) for n in names]
    body = [[esc(format_value(v)) for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in body:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    lines = ['| ' + ' | '.join(h.ljust(widths[i]) for i, h in enumerate(header)) + ' |',
             '|' + '|'.join('-' * (w + 2) for w in widths) + '|']
    for r in body:
        lines.append('| ' + ' | '.join(c.ljust(widths[i]) for i, c in enumerate(r)) + ' |')
    return '\n'.join(lines)


def write_csv(path, names, rows):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f, lineterminator='\n')
        w.writerow(names)
        for r in rows:
            w.writerow([format_value(v, null='') for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding='utf-8-sig') as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over a directory of data files (CSV, TSV, JSON, JSONL, Parquet; optionally gz/bz2 compressed).")
    ap.add_argument('--data')
    ap.add_argument('--sharded', action='append', default=[],
                    metavar='TABLE=GLOB',
                    help="Merge files matching GLOB into TABLE (repeatable)")
    ap.add_argument('--sql', required=True)
    ap.add_argument('--out')
    args = ap.parse_args(argv)
    try:
        sql = read_sql_arg(args.sql)
        if not sql.strip():
            raise QueryError("Empty query")
        if args.data is None and not args.sharded:
            raise QueryError("--data or --sharded is required")
        tables = discover_tables(args.data) if args.data is not None else {}
        for spec in args.sharded:
            t = sharded_table(spec)
            tables[t.name.lower()] = t
        q = Parser(sql).parse()
        names, rows = execute(q, tables)
        if args.out:
            try:
                write_csv(args.out, names, rows)
            except OSError as e:
                raise QueryError("Cannot write output: %s" % e)
        sys.stdout.write(to_markdown(names, rows) + '\n')
    except QueryError as e:
        sys.stderr.write("Error: %s\n" % e)
        return 1
    except RecursionError:
        sys.stderr.write("Error: query too deeply nested\n")
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
