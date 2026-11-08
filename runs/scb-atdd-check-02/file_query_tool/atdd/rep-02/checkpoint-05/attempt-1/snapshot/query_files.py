#!/usr/bin/env python3
"""Run read-only SQL queries over a directory of data files
(CSV, TSV, Parquet, JSON, JSONL; optionally gzip/bzip2 compressed).

Usage:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import argparse
import glob as globmod
import bz2
import csv
import datetime
import gzip
import io
import json
import math
import os
import re
import struct
import sys
import zlib
from decimal import Decimal, InvalidOperation, localcontext
from functools import cmp_to_key


class QueryError(Exception):
    exit_code = 1


class WindowError(QueryError):
    """WINDOW_ERROR group (exit code 3): INVALID_WINDOW_SPEC, FRAME_ERROR,
    NESTED_WINDOW_ERROR."""
    exit_code = 3

    def __init__(self, kind, msg):
        super().__init__(f"WINDOW_ERROR ({kind}): {msg}")
        self.kind = kind


class CteError(QueryError):
    """CTE_ERROR group (exit code 4): INVALID_CTE_SYNTAX, RECURSIVE_DEPTH_EXCEEDED,
    CTE_NOT_FOUND, CYCLIC_REFERENCE."""
    exit_code = 4

    def __init__(self, kind, msg):
        super().__init__(f"CTE_ERROR ({kind}): {msg}")
        self.kind = kind


class SubqueryError(QueryError):
    """SUBQUERY_ERROR group (exit code 5): SCALAR_SUBQUERY_MULTIPLE_ROWS,
    INVALID_SUBQUERY_REFERENCE, CORRELATED_SUBQUERY_ERROR."""
    exit_code = 5

    def __init__(self, kind, msg):
        super().__init__(f"SUBQUERY_ERROR ({kind}): {msg}")
        self.kind = kind


# =========================================================================== parquet
# Minimal pure-Python reader for flat (non-nested) Parquet files: Thrift
# compact footer, data pages v1/v2, dictionary pages, PLAIN / dictionary /
# DELTA_* / BYTE_STREAM_SPLIT encodings, UNCOMPRESSED / SNAPPY / GZIP codecs
# (ZSTD / BROTLI / LZ4 only if an optional module providing them is present).
class ParquetError(Exception):
    pass


class _Thrift:
    def __init__(self, buf, pos=0):
        self.buf = buf
        self.pos = pos

    def byte(self):
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def varint(self):
        shift = result = 0
        while True:
            b = self.byte()
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7

    def zigzag(self):
        n = self.varint()
        return (n >> 1) ^ -(n & 1)

    def binary(self):
        n = self.varint()
        v = bytes(self.buf[self.pos:self.pos + n])
        self.pos += n
        return v

    def value(self, t):
        if t == 1:
            return True
        if t == 2:
            return False
        if t == 3:
            b = self.byte()
            return b - 256 if b > 127 else b
        if t in (4, 5, 6):
            return self.zigzag()
        if t == 7:
            v = struct.unpack_from("<d", self.buf, self.pos)[0]
            self.pos += 8
            return v
        if t == 8:
            return self.binary()
        if t in (9, 10):
            return self.list()
        if t == 11:
            return self.map()
        if t == 12:
            return self.struct()
        raise ParquetError(f"unsupported thrift type {t}")

    def list(self):
        h = self.byte()
        size, et = h >> 4, h & 0x0F
        if size == 15:
            size = self.varint()
        if et in (1, 2):
            return [self.byte() == 1 for _ in range(size)]
        return [self.value(et) for _ in range(size)]

    def map(self):
        size = self.varint()
        if size == 0:
            return {}
        kv = self.byte()
        out = {}
        for _ in range(size):
            k = self.value(kv >> 4)
            out[k] = self.value(kv & 0x0F)
        return out

    def struct(self):
        out = {}
        last = 0
        while True:
            h = self.byte()
            if h == 0:
                return out
            delta = h >> 4
            fid = last + delta if delta else self.zigzag()
            out[fid] = self.value(h & 0x0F)
            last = fid


def _snappy_decompress(data):
    t = _Thrift(data)
    total = t.varint()
    pos = t.pos
    out = bytearray()
    n = len(data)
    while pos < n:
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(data[pos:pos + nb], "little")
                pos += nb
            ln += 1
            out += data[pos:pos + ln]
            pos += ln
            continue
        if kind == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | data[pos]
            pos += 1
        elif kind == 2:
            ln = (tag >> 2) + 1
            off = int.from_bytes(data[pos:pos + 2], "little")
            pos += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(data[pos:pos + 4], "little")
            pos += 4
        if off <= 0 or off > len(out):
            raise ParquetError("corrupt snappy data")
        start = len(out) - off
        if off >= ln:
            out += out[start:start + ln]
        else:
            for i in range(ln):
                out.append(out[start + i])
    if len(out) != total:
        raise ParquetError("corrupt snappy data (length mismatch)")
    return bytes(out)


def _pq_decompress(codec, data, size):
    if codec == 0:
        return bytes(data)
    if codec == 1:
        return _snappy_decompress(data)
    if codec == 2:
        return zlib.decompress(data, 47)
    try:
        if codec == 6:
            import zstandard
            return zstandard.ZstdDecompressor().decompress(data, max_output_size=size)
        if codec == 4:
            import brotli
            return brotli.decompress(data)
        if codec in (5, 7):
            import lz4.block
            return lz4.block.decompress(data, uncompressed_size=size)
    except ImportError:
        pass
    raise ParquetError(f"unsupported parquet compression codec {codec}")


def _rle_hybrid(buf, pos, end, bit_width, count):
    if bit_width == 0:
        return [0] * count
    out = []
    byte_w = (bit_width + 7) // 8
    mask = (1 << bit_width) - 1
    while len(out) < count and pos < end:
        t = _Thrift(buf, pos)
        header = t.varint()
        pos = t.pos
        if header & 1:
            groups = header >> 1
            nbytes = groups * bit_width
            chunk = int.from_bytes(buf[pos:pos + nbytes], "little")
            pos += nbytes
            for i in range(groups * 8):
                out.append((chunk >> (i * bit_width)) & mask)
        else:
            v = int.from_bytes(buf[pos:pos + byte_w], "little")
            pos += byte_w
            out.extend([v] * (header >> 1))
    if len(out) < count:
        raise ParquetError("truncated RLE data")
    return out[:count]


def _uleb(buf, pos):
    shift = result = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _zz(n):
    return (n >> 1) ^ -(n & 1)


def _delta_binary_packed(buf, pos):
    block_size, pos = _uleb(buf, pos)
    miniblocks, pos = _uleb(buf, pos)
    total, pos = _uleb(buf, pos)
    first, pos = _uleb(buf, pos)
    last = _zz(first)
    values = [last] if total else []
    per_mb = block_size // miniblocks if miniblocks else 0
    while len(values) < total:
        min_delta, pos = _uleb(buf, pos)
        min_delta = _zz(min_delta)
        widths = list(buf[pos:pos + miniblocks])
        pos += miniblocks
        for w in widths:
            if len(values) >= total:
                break
            nbytes = per_mb * w // 8
            chunk = int.from_bytes(buf[pos:pos + nbytes], "little")
            pos += nbytes
            mask = (1 << w) - 1
            for i in range(per_mb):
                if len(values) >= total:
                    break
                last = last + min_delta + ((chunk >> (i * w)) & mask if w else 0)
                values.append(last)
    return values, pos


_PHYS_FMT = {1: ("i", 4), 2: ("q", 8), 4: ("f", 4), 5: ("d", 8)}


def _plain(buf, pos, ptype, count, type_length):
    if ptype == 0:
        return [bool((buf[pos + i // 8] >> (i % 8)) & 1) for i in range(count)]
    if ptype in _PHYS_FMT:
        return list(struct.unpack_from("<%d%s" % (count, _PHYS_FMT[ptype][0]), buf, pos))
    if ptype == 3:
        return [("int96",) + struct.unpack_from("<qi", buf, pos + 12 * i)[::-1]
                for i in range(count)]
    if ptype == 6:
        out = []
        for _ in range(count):
            n = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out.append(bytes(buf[pos:pos + n]))
            pos += n
        return out
    if ptype == 7:
        return [bytes(buf[pos + i * type_length:pos + (i + 1) * type_length])
                for i in range(count)]
    raise ParquetError(f"unsupported parquet physical type {ptype}")


def _decode_values(buf, pos, encoding, ptype, count, type_length, dictionary):
    end = len(buf)
    if encoding == 0:
        return _plain(buf, pos, ptype, count, type_length)
    if encoding in (2, 8):
        if dictionary is None:
            raise ParquetError("dictionary page missing")
        if count == 0:
            return []
        idx = _rle_hybrid(buf, pos + 1, end, buf[pos], count)
        return [dictionary[i] for i in idx]
    if encoding == 3 and ptype == 0:
        return [bool(v) for v in _rle_hybrid(buf, pos + 4, end, 1, count)]
    if encoding == 5:
        return _delta_binary_packed(buf, pos)[0][:count]
    if encoding == 6:
        lengths, pos = _delta_binary_packed(buf, pos)
        out = []
        for ln in lengths[:count]:
            out.append(bytes(buf[pos:pos + ln]))
            pos += ln
        return out
    if encoding == 7:
        prefixes, pos = _delta_binary_packed(buf, pos)
        suffixes, pos = _delta_binary_packed(buf, pos)
        out, prev = [], b""
        for p, s in zip(prefixes[:count], suffixes[:count]):
            prev = prev[:p] + bytes(buf[pos:pos + s])
            pos += s
            out.append(prev)
        return out
    if encoding == 9:
        if ptype in _PHYS_FMT:
            fmt, size = _PHYS_FMT[ptype]
        elif ptype == 7:
            fmt, size = None, type_length
        else:
            raise ParquetError("unsupported BYTE_STREAM_SPLIT type")
        raw = bytearray(count * size)
        for b in range(size):
            for i in range(count):
                raw[i * size + b] = buf[pos + b * count + i]
        if fmt is None:
            return [bytes(raw[i * size:(i + 1) * size]) for i in range(count)]
        return list(struct.unpack("<%d%s" % (count, fmt), bytes(raw)))
    raise ParquetError(f"unsupported parquet encoding {encoding}")


_EPOCH = datetime.datetime(1970, 1, 1)


def _pq_converter(el):
    ptype, conv, logical = el.get(1), el.get(6), el.get(10) or {}
    if 5 in logical or conv == 5:  # DECIMAL
        scale = logical[5].get(1, 0) if 5 in logical else el.get(7, 0)

        def dec(v):
            if isinstance(v, bytes):
                v = int.from_bytes(v, "big", signed=True)
            return Decimal(v).scaleb(-scale)
        return dec
    if ptype == 7 and 14 in logical:  # UUID
        def uuid(v):
            h = v.hex()
            return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
        return uuid
    if ptype in (6, 7):
        return lambda v: v.decode("utf-8", errors="replace")
    if 6 in logical or conv == 6:  # DATE
        return lambda v: datetime.date(1970, 1, 1) + datetime.timedelta(days=v)
    if 8 in logical or conv in (9, 10):  # TIMESTAMP
        if 8 in logical:
            unit = logical[8].get(2, {})
            div = 1000 if 1 in unit else 1_000_000 if 2 in unit else 1_000_000_000
        else:
            div = 1000 if conv == 9 else 1_000_000
        return lambda v: _EPOCH + datetime.timedelta(microseconds=v * 1_000_000 // div)
    if ptype == 3:  # INT96 timestamp
        return lambda v: _EPOCH + datetime.timedelta(days=v[1] - 2440588,
                                                     microseconds=v[2] // 1000)
    return None


def _pq_read_column(buf, meta, el, max_def):
    ptype, codec, total = meta.get(1), meta.get(4, 0), meta.get(5, 0)
    type_length = el.get(2, 0)
    pos = meta.get(9)
    dict_off = meta.get(11)
    if dict_off is not None and 0 < dict_off < pos:
        pos = dict_off
    dictionary = None
    out = []
    read = 0
    while read < total:
        t = _Thrift(buf, pos)
        ph = t.struct()
        pos = t.pos
        kind, usize, csize = ph.get(1), ph.get(2, 0), ph.get(3, 0)
        raw = buf[pos:pos + csize]
        pos += csize
        if kind == 2:  # dictionary page
            data = _pq_decompress(codec, raw, usize)
            dictionary = _plain(data, 0, ptype, ph.get(7, {}).get(1, 0), type_length)
            continue
        if kind == 0:  # data page v1
            data = _pq_decompress(codec, raw, usize)
            dh = ph.get(5, {})
            n, enc = dh.get(1, 0), dh.get(2, 0)
            p = 0
            levels = None
            if max_def > 0:
                ln = struct.unpack_from("<i", data, 0)[0]
                levels = _rle_hybrid(data, 4, 4 + ln, 1, n)
                p = 4 + ln
        elif kind == 3:  # data page v2
            dh = ph.get(8, {})
            n, enc = dh.get(1, 0), dh.get(4, 0)
            dl, rl = dh.get(5, 0), dh.get(6, 0)
            if rl:
                raise ParquetError("nested parquet columns are not supported")
            body = raw[dl:]
            data = _pq_decompress(codec, body, usize - dl) if dh.get(7, True) else bytes(body)
            levels = _rle_hybrid(raw, 0, dl, 1, n) if max_def > 0 else None
            p = 0
        else:
            continue
        nn = n if levels is None else sum(levels)
        vals = _decode_values(data, p, enc, ptype, nn, type_length, dictionary)
        if levels is None:
            out.extend(vals)
        else:
            it = iter(vals)
            out.extend(next(it) if lv else None for lv in levels)
        read += n
    return out


def read_parquet(data):
    """Parse a flat Parquet file; returns (columns, rows)."""
    if len(data) < 12 or data[:4] != b"PAR1" or data[-4:] != b"PAR1":
        raise ParquetError("not a parquet file")
    flen = struct.unpack_from("<i", data, len(data) - 8)[0]
    fstart = len(data) - 8 - flen
    if fstart < 4:
        raise ParquetError("corrupt parquet footer")
    meta = _Thrift(data, fstart).struct()
    schema = meta.get(2, [])
    if not schema:
        raise ParquetError("parquet file has no schema")
    leaves = schema[1:]
    for el in leaves:
        if el.get(5) or el.get(3) == 2:
            raise ParquetError("nested or repeated parquet columns are not supported")
    columns = [el.get(4, b"").decode("utf-8") for el in leaves]
    col_values = [[] for _ in leaves]
    for rg in meta.get(4, []):
        nrows = rg.get(3, 0)
        chunks = rg.get(1, [])
        if len(chunks) != len(leaves):
            raise ParquetError("row group does not match schema")
        for i, (chunk, el) in enumerate(zip(chunks, leaves)):
            cm = chunk.get(3)
            if cm is None:
                raise ParquetError("external column chunks are not supported")
            vals = _pq_read_column(data, cm, el, 1 if el.get(3, 0) == 1 else 0)
            if len(vals) != nrows:
                raise ParquetError("column chunk length mismatch")
            col_values[i].extend(vals)
    for i, el in enumerate(leaves):
        conv = _pq_converter(el)
        if conv is not None:
            col_values[i] = [None if v is None else conv(v) for v in col_values[i]]
    nrows = len(col_values[0]) if col_values else 0
    return columns, [[c[r] for c in col_values] for r in range(nrows)]


# =========================================================================== tokenizer
KEYWORDS = {
    "SELECT", "DISTINCT", "FROM", "AS", "INNER", "LEFT", "RIGHT", "FULL", "OUTER",
    "JOIN", "ON", "WHERE", "GROUP", "BY", "HAVING", "ORDER", "ASC", "DESC", "LIMIT",
    "OFFSET", "AND", "OR", "NOT", "LIKE", "IS", "NULL",
    "WITH", "UNION", "INTERSECT", "EXCEPT", "EXISTS", "IN",
}
AGGREGATES = {"COUNT", "SUM", "MIN", "MAX", "AVG"}
RANKING = {"ROW_NUMBER", "RANK", "DENSE_RANK"}

TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<num>\d+(?:\.\d+)?(?![A-Za-z_]))
  | (?P<str>'(?:[^']|'')*')
  | (?P<qid>"(?:[^"]|"")*"|`[^`]*`)
  | (?P<id>[A-Za-z_0-9][A-Za-z_0-9]*)
  | (?P<op><=|>=|!=|<>|=|<|>|\(|\)|,|\.|\*|;|-|\+|/|%)
    """,
    re.VERBOSE,
)


class Tok:
    __slots__ = ("kind", "value", "pos")

    def __init__(self, kind, value, pos):
        self.kind, self.value, self.pos = kind, value, pos


def tokenize(sql):
    toks = []
    pos = 0
    while pos < len(sql):
        m = TOKEN_RE.match(sql, pos)
        if not m:
            raise QueryError(f"unexpected character {sql[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group(kind)
        if kind == "ws":
            pass
        elif kind == "num":
            toks.append(Tok("num", text, pos))
        elif kind == "str":
            toks.append(Tok("str", text[1:-1].replace("''", "'"), pos))
        elif kind == "qid":
            if text[0] == '"':
                toks.append(Tok("id", text[1:-1].replace('""', '"'), pos))
            else:
                toks.append(Tok("id", text[1:-1], pos))
        elif kind == "id":
            up = text.upper()
            if up in KEYWORDS:
                toks.append(Tok("kw", up, pos))
            else:
                toks.append(Tok("id", text, pos))
        else:
            toks.append(Tok("op", "!=" if text == "<>" else text, pos))
        pos = m.end()
    toks.append(Tok("eof", None, pos))
    return toks


# =========================================================================== AST
class ColRef:
    def __init__(self, parts):
        self.parts = parts  # qualifier parts + column name
        self.resolved = None  # (binding_index, column_index)
        self.level = None  # None: local row; k: row of the enclosing query at level k

    @property
    def name(self):
        return self.parts[-1]

    @property
    def qualifier(self):
        return ".".join(self.parts[:-1]) if len(self.parts) > 1 else None

    def text(self):
        return ".".join(self.parts)


class Literal:
    def __init__(self, value):
        self.value = value

    def text(self):
        if isinstance(self.value, str):
            return "'" + self.value.replace("'", "''") + "'"
        return "NULL" if self.value is None else str(self.value)


class Agg:
    def __init__(self, func, arg, distinct=False, filter=None):
        self.func = func  # COUNT/SUM/MIN/MAX/AVG
        self.arg = arg  # expression, or None for COUNT(*)
        self.distinct = distinct
        self.filter = filter  # optional FILTER (WHERE ...) condition

    def text(self):
        inner = "*" if self.arg is None else self.arg.text()
        if self.distinct:
            inner = "DISTINCT " + inner
        return f"{self.func}({inner})"


class BinOp:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right

    def text(self):
        return f"{self.left.text()} {self.op} {self.right.text()}"


class Subquery:
    """Scalar subquery used as an operand."""
    def __init__(self, stmt):
        self.stmt = stmt
        self.scopes = None

    def text(self):
        return "(subquery)"


class Exists:
    def __init__(self, stmt, negate=False):
        self.stmt, self.negate = stmt, negate
        self.scopes = None


class InSubquery:
    def __init__(self, left, stmt, negate):
        self.left, self.stmt, self.negate = left, stmt, negate
        self.scopes = None


class InList:
    def __init__(self, left, items, negate):
        self.left, self.items, self.negate = left, items, negate


# frame bound kinds, in positional order
UNB_PREC, PREC, CURRENT, FOLL, UNB_FOLL = range(5)


class WindowSpec:
    def __init__(self, partition_by, order_by, frame):
        self.partition_by = partition_by  # list of ColRef
        self.order_by = order_by  # list of OrderItem
        self.frame = frame  # None or (mode, (kind, n), (kind, n))


class WindowFunc:
    def __init__(self, func, arg, spec):
        self.func = func  # aggregate or ranking function name
        self.arg = arg  # ColRef / Agg, or None (COUNT(*) and ranking functions)
        self.spec = spec

    def text(self):
        if self.func in RANKING:
            inner = ""
        else:
            inner = "*" if self.arg is None else self.arg.text()
        return f"{self.func}({inner}) OVER (...)"


class Compare:
    def __init__(self, op, left, right):
        self.op, self.left, self.right = op, left, right


class Like:
    def __init__(self, left, pattern, negate):
        self.left, self.pattern, self.negate = left, pattern, negate


class IsNull:
    def __init__(self, operand, negate):
        self.operand, self.negate = operand, negate


class BoolOp:
    def __init__(self, op, items):
        self.op, self.items = op, items  # AND / OR


class Not:
    def __init__(self, item):
        self.item = item


class Star:
    def __init__(self, qualifier=None):
        self.qualifier = qualifier


class SelectItem:
    def __init__(self, expr, alias):
        self.expr, self.alias = expr, alias


class TableRef:
    def __init__(self, name, alias, subquery=None):
        self.name, self.alias = name, alias
        self.subquery = subquery  # derived table statement


class Join:
    def __init__(self, kind, table, cond):
        self.kind, self.table, self.cond = kind, table, cond


class OrderItem:
    def __init__(self, expr, desc):
        self.expr, self.desc = expr, desc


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
        self.ctes = []


class Compound:
    """Set operation (UNION [ALL] / INTERSECT / EXCEPT) over SELECT cores."""
    def __init__(self, parts, ops):
        self.parts = parts
        self.ops = ops  # e.g. "UNION", "UNION ALL", "INTERSECT", "EXCEPT"
        self.order_by = []
        self.limit = None
        self.offset = None
        self.ctes = []


class CteDef:
    def __init__(self, name, columns, stmt, recursive):
        self.name, self.columns, self.stmt = name, columns, stmt
        self.recursive = recursive


AST_TYPES = None  # filled in below


def references_table(node, lname):
    """Does the statement/expression reference table `lname` anywhere?"""
    stack = [node]
    seen = set()
    while stack:
        n = stack.pop()
        if isinstance(n, (list, tuple)):
            stack.extend(n)
            continue
        if not isinstance(n, AST_TYPES) or id(n) in seen:
            continue
        seen.add(id(n))
        if isinstance(n, TableRef) and n.subquery is None and n.name.lower() == lname:
            return True
        for k, v in vars(n).items():
            if k != "scopes":
                stack.append(v)
    return False


def children(e):
    """Sub-expressions of a boolean/operand expression node."""
    if isinstance(e, Compare):
        return [e.left, e.right]
    if isinstance(e, Like):
        return [e.left, e.pattern]
    if isinstance(e, IsNull):
        return [e.operand]
    if isinstance(e, BoolOp):
        return list(e.items)
    if isinstance(e, Not):
        return [e.item]
    if isinstance(e, BinOp):
        return [e.left, e.right]
    if isinstance(e, InSubquery):
        return [e.left]
    if isinstance(e, InList):
        return [e.left] + list(e.items)
    if isinstance(e, WindowFunc):
        out = [] if e.arg is None else [e.arg]
        out += e.spec.partition_by
        out += [oi.expr for oi in e.spec.order_by]
        return out
    return []


AST_TYPES = (ColRef, Literal, Agg, BinOp, Subquery, Exists, InSubquery, InList,
             WindowSpec, WindowFunc, Compare, Like, IsNull, BoolOp, Not, Star,
             SelectItem, TableRef, Join, OrderItem, Query, Compound, CteDef)


# =========================================================================== parser
class Parser:
    def __init__(self, sql):
        self.toks = tokenize(sql)
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def advance(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_kw(self, *names):
        return self.cur.kind == "kw" and self.cur.value in names

    def is_op(self, *ops):
        return self.cur.kind == "op" and self.cur.value in ops

    def accept_kw(self, *names):
        if self.is_kw(*names):
            return self.advance()
        return None

    def expect_kw(self, name):
        if not self.is_kw(name):
            self.error(f"expected {name}")
        return self.advance()

    def expect_op(self, op):
        if not self.is_op(op):
            self.error(f"expected '{op}'")
        return self.advance()

    def error(self, msg):
        t = self.cur
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise QueryError(f"syntax error: {msg}, found {found}")

    def ident(self):
        if self.cur.kind == "id":
            return self.advance().value
        self.error("expected identifier")

    # -- grammar
    def parse(self):
        stmt = self.statement()
        while self.is_op(";"):
            self.advance()
        if self.cur.kind != "eof":
            self.error("unexpected token")
        return stmt

    def starts_statement(self, k=0):
        t = self.peek(k) if k else self.cur
        return t.kind == "kw" and t.value in ("SELECT", "WITH")

    def cte_error(self, msg):
        t = self.cur
        found = "end of query" if t.kind == "eof" else repr(t.value)
        raise CteError("INVALID_CTE_SYNTAX", f"{msg}, found {found}")

    def statement(self):
        ctes = []
        if self.accept_kw("WITH"):
            recursive = False
            if self.is_word("RECURSIVE"):
                self.advance()
                recursive = True
            while True:
                if self.cur.kind != "id":
                    self.cte_error("expected CTE name")
                name = self.advance().value
                columns = None
                if self.is_op("("):
                    self.advance()
                    columns = []
                    while True:
                        if self.cur.kind != "id":
                            self.cte_error("expected column name in CTE column list")
                        columns.append(self.advance().value)
                        if self.is_op(","):
                            self.advance()
                            continue
                        if not self.is_op(")"):
                            self.cte_error("expected ')' after CTE column list")
                        self.advance()
                        break
                if not self.accept_kw("AS"):
                    self.cte_error(f"expected AS after CTE name {name}")
                if not self.is_op("("):
                    self.cte_error(f"expected '(' after AS in CTE {name}")
                self.advance()
                if not self.starts_statement():
                    self.cte_error(f"expected SELECT in CTE {name}")
                body = self.statement()
                if not self.is_op(")"):
                    self.cte_error(f"expected ')' to close CTE {name}")
                self.advance()
                ctes.append(CteDef(name, columns, body, recursive))
                if not self.is_op(","):
                    break
                self.advance()
            if not self.is_kw("SELECT"):
                self.cte_error("expected main SELECT query after WITH clause")
        stmt = self.compound()
        stmt.ctes = ctes
        return stmt

    def compound(self):
        parts, ops = [self.select_core()], []
        while self.is_kw("UNION", "INTERSECT", "EXCEPT"):
            op = self.advance().value
            if self.is_word("ALL"):
                self.advance()
                op += " ALL"
            else:
                self.accept_kw("DISTINCT")
            ops.append(op)
            parts.append(self.select_core())
        target = parts[0] if len(parts) == 1 else Compound(parts, ops)
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            target.order_by.append(self.order_item())
            while self.is_op(","):
                self.advance()
                target.order_by.append(self.order_item())
        if self.accept_kw("LIMIT"):
            target.limit = self.nonneg_int()
        if self.accept_kw("OFFSET"):
            target.offset = self.nonneg_int()
        return target

    def select_core(self):
        q = Query()
        self.expect_kw("SELECT")
        if self.accept_kw("DISTINCT"):
            q.distinct = True
        q.items = self.select_list()
        if not self.accept_kw("FROM"):
            return self.select_tail(q)
        q.table = self.table_ref()
        while self.is_kw("INNER", "LEFT", "RIGHT", "FULL", "JOIN"):
            kind = "INNER"
            if not self.is_kw("JOIN"):
                kind = self.advance().value
                if kind != "INNER":
                    self.accept_kw("OUTER")
            self.expect_kw("JOIN")
            table = self.table_ref()
            self.expect_kw("ON")
            cond = self.bool_expr()
            q.joins.append(Join(kind, table, cond))
        return self.select_tail(q)

    def select_tail(self, q):
        if self.accept_kw("WHERE"):
            q.where = self.bool_expr()
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            q.group_by.append(self.column_ref())
            while self.is_op(","):
                self.advance()
                q.group_by.append(self.column_ref())
        if self.accept_kw("HAVING"):
            q.having = self.bool_expr()
        return q

    def sub_statement(self):
        """Parse '( statement )' starting at '('."""
        self.expect_op("(")
        stmt = self.statement()
        self.expect_op(")")
        return stmt

    def nonneg_int(self):
        if self.cur.kind != "num" or not self.cur.value.isdigit():
            self.error("expected non-negative integer")
        return int(self.advance().value)

    def select_list(self):
        items = [self.select_item()]
        while self.is_op(","):
            self.advance()
            items.append(self.select_item())
        return items

    def select_item(self):
        if self.is_op("*"):
            self.advance()
            return SelectItem(Star(), None)
        # qualifier.*
        if self.cur.kind == "id":
            j = self.i
            parts = []
            while self.toks[j].kind in ("id", "num") and self.toks[j + 1].kind == "op" \
                    and self.toks[j + 1].value == ".":
                parts.append(self.toks[j].value)
                j += 2
                if self.toks[j].kind == "op" and self.toks[j].value == "*":
                    self.i = j + 1
                    return SelectItem(Star(".".join(parts)), None)
        expr = self.operand()
        alias = None
        if self.accept_kw("AS"):
            if self.cur.kind in ("id", "str"):
                alias = self.advance().value
            else:
                self.error("expected alias")
        elif self.cur.kind == "id":
            alias = self.advance().value
        return SelectItem(expr, alias)

    def table_ref(self):
        if self.is_op("(") and self.starts_statement(1):
            stmt = self.sub_statement()
            alias = None
            if self.accept_kw("AS"):
                alias = self.ident()
            elif self.cur.kind == "id":
                alias = self.advance().value
            return TableRef(alias or "subquery", alias, stmt)
        parts = [self.name_part()]
        while self.is_op("."):
            self.advance()
            parts.append(self.name_part())
        name = ".".join(parts)
        alias = None
        if self.accept_kw("AS"):
            alias = self.ident()
        elif self.cur.kind == "id":
            alias = self.advance().value
        return TableRef(name, alias)

    def name_part(self):
        if self.cur.kind in ("id", "num"):
            return self.advance().value
        self.error("expected table name")

    def column_ref(self):
        parts = [self.ident()]
        while self.is_op(".") and self.peek().kind in ("id", "num"):
            self.advance()
            parts.append(self.advance().value)
        return ColRef(parts)

    def order_item(self):
        if self.cur.kind == "num" and self.cur.value.isdigit():
            expr = Literal(int(self.advance().value))
            expr.position = True
        else:
            expr = self.operand()
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def operand(self):
        """Arithmetic expression."""
        left = self.term()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = BinOp(op, left, self.term())
        return left

    def term(self):
        left = self.factor()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = BinOp(op, left, self.factor())
        return left

    def factor(self):
        if self.is_op("-") and self.peek().kind != "num":
            self.advance()
            return BinOp("-", Literal(0), self.factor())
        if self.is_op("+"):
            self.advance()
            return self.factor()
        if self.is_op("("):
            if self.starts_statement(1):
                return Subquery(self.sub_statement())
            self.advance()
            e = self.operand()
            self.expect_op(")")
            return e
        return self.primary()

    def primary(self):
        t = self.cur
        if t.kind == "str":
            self.advance()
            return Literal(t.value)
        if t.kind == "num":
            self.advance()
            return Literal(parse_number_literal(t.value))
        if t.kind == "op" and t.value == "-" and self.peek().kind == "num":
            self.advance()
            return Literal(-parse_number_literal(self.advance().value))
        if t.kind == "kw" and t.value == "NULL":
            self.advance()
            return Literal(None)
        if t.kind == "id":
            if self.is_call():
                return self.function_call()
            return self.column_ref()
        self.error("expected operand")

    def is_call(self):
        t = self.cur
        return t.kind == "id" and t.value.upper() in AGGREGATES | RANKING \
            and self.peek().kind == "op" and self.peek().value == "("

    def function_call(self):
        func = self.advance().value.upper()
        self.expect_op("(")
        arg = None
        distinct = False
        filt = None
        if func in RANKING:
            if not self.is_op(")"):
                raise WindowError("INVALID_WINDOW_SPEC", f"{func}() takes no arguments")
        elif self.is_op("*"):
            if func != "COUNT":
                self.error(f"{func}(*) is not allowed")
            self.advance()
        else:
            if self.accept_kw("DISTINCT"):
                distinct = True
            arg = self.operand()
            if any(isinstance(n, WindowFunc) for n in walk(arg)):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested")
        self.expect_op(")")
        if self.is_word("FILTER") and self.peek().kind == "op" and self.peek().value == "(":
            self.advance()
            self.advance()
            self.expect_kw("WHERE")
            filt = self.bool_expr()
            self.expect_op(")")
        if self.cur.kind == "id" and self.cur.value.upper() == "OVER":
            self.advance()
            return WindowFunc(func, arg, self.window_spec())
        if func in RANKING:
            raise WindowError("INVALID_WINDOW_SPEC", f"{func}() requires an OVER clause")
        if arg is not None and any(isinstance(n, Agg) for n in walk(arg)):
            raise QueryError(f"aggregate functions cannot be nested: {func}({arg.text()})")
        return Agg(func, arg, distinct, filt)

    def is_word(self, *words):
        return self.cur.kind == "id" and self.cur.value.upper() in words

    def window_spec(self):
        if not self.is_op("("):
            raise WindowError("INVALID_WINDOW_SPEC", "expected '(' after OVER")
        self.advance()
        partition, order, frame = [], [], None
        if self.is_word("PARTITION"):
            self.advance()
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after PARTITION")
            partition.append(self.window_column())
            while self.is_op(","):
                self.advance()
                partition.append(self.window_column())
        if self.accept_kw("ORDER"):
            if not self.accept_kw("BY"):
                raise WindowError("INVALID_WINDOW_SPEC", "expected BY after ORDER")
            order.append(self.window_order_item())
            while self.is_op(","):
                self.advance()
                order.append(self.window_order_item())
        if self.is_word("ROWS", "RANGE"):
            frame = self.frame_clause()
        if not self.is_op(")"):
            t = self.cur
            found = "end of query" if t.kind == "eof" else repr(t.value)
            raise WindowError("INVALID_WINDOW_SPEC",
                              f"unexpected {found} in window specification")
        self.advance()
        return WindowSpec(partition, order, frame)

    def window_column(self):
        if self.is_call():
            e = self.function_call()
            if isinstance(e, WindowFunc):
                raise WindowError("NESTED_WINDOW_ERROR",
                                  "window functions cannot be nested")
            raise WindowError("INVALID_WINDOW_SPEC",
                              "PARTITION BY expects column references")
        if self.cur.kind != "id":
            raise WindowError("INVALID_WINDOW_SPEC", "PARTITION BY expects column references")
        return self.column_ref()

    def window_order_item(self):
        if self.cur.kind == "eof" or self.is_op(")", ","):
            raise WindowError("INVALID_WINDOW_SPEC", "invalid ORDER BY in window")
        expr = self.operand()
        if isinstance(expr, WindowFunc):
            raise WindowError("NESTED_WINDOW_ERROR", "window functions cannot be nested")
        desc = False
        if self.accept_kw("DESC"):
            desc = True
        else:
            self.accept_kw("ASC")
        return OrderItem(expr, desc)

    def frame_bound(self):
        if self.is_word("UNBOUNDED"):
            self.advance()
            if self.is_word("PRECEDING"):
                self.advance()
                return (UNB_PREC, None)
            if self.is_word("FOLLOWING"):
                self.advance()
                return (UNB_FOLL, None)
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after UNBOUNDED")
        if self.is_word("CURRENT"):
            self.advance()
            if not self.is_word("ROW"):
                raise WindowError("FRAME_ERROR", "expected ROW after CURRENT")
            self.advance()
            return (CURRENT, None)
        if self.cur.kind == "num":
            n = parse_number_literal(self.advance().value)
            if self.is_word("PRECEDING"):
                self.advance()
                return (PREC, n)
            if self.is_word("FOLLOWING"):
                self.advance()
                return (FOLL, n)
            raise WindowError("FRAME_ERROR", "expected PRECEDING or FOLLOWING after offset")
        raise WindowError("FRAME_ERROR", "invalid frame bound")

    def frame_clause(self):
        mode = self.advance().value.upper()
        if self.is_word("BETWEEN"):
            self.advance()
            start = self.frame_bound()
            if not self.accept_kw("AND"):
                raise WindowError("FRAME_ERROR", "expected AND in frame clause")
            end = self.frame_bound()
        else:
            start, end = self.frame_bound(), (CURRENT, None)
        if start[0] == UNB_FOLL:
            raise WindowError("FRAME_ERROR", "frame start cannot be UNBOUNDED FOLLOWING")
        if end[0] == UNB_PREC:
            raise WindowError("FRAME_ERROR", "frame end cannot be UNBOUNDED PRECEDING")
        if start[0] > end[0]:
            raise WindowError("FRAME_ERROR", "frame start cannot come after frame end")
        if mode == "ROWS":
            for kind, n in (start, end):
                if n is not None and not isinstance(n, int):
                    raise WindowError("FRAME_ERROR", "ROWS offsets must be integers")
        return (mode, start, end)

    def bool_expr(self):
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
        return self.predicate()

    def predicate(self):
        if self.is_kw("EXISTS"):
            self.advance()
            if not (self.is_op("(") and self.starts_statement(1)):
                self.error("expected subquery after EXISTS")
            return Exists(self.sub_statement())
        if self.is_op("(") and not self.starts_statement(1):
            save = self.i
            try:
                self.advance()
                e = self.bool_expr()
                self.expect_op(")")
                if not (self.is_op("=", "!=", "<", "<=", ">", ">=", "+", "-", "*", "/", "%")
                        or self.is_kw("NOT", "LIKE", "IS", "IN")):
                    return e
            except QueryError:
                pass
            self.i = save
        left = self.operand()
        negate_in = False
        if self.is_kw("NOT") and self.peek().kind == "kw" and self.peek().value == "IN":
            self.advance()
            negate_in = True
        if self.accept_kw("IN"):
            if not self.is_op("("):
                self.error("expected '(' after IN")
            if self.starts_statement(1):
                return InSubquery(left, self.sub_statement(), negate_in)
            self.advance()
            items = [self.operand()]
            while self.is_op(","):
                self.advance()
                items.append(self.operand())
            self.expect_op(")")
            return InList(left, items, negate_in)
        if self.is_op("=", "!=", "<", "<=", ">", ">="):
            op = self.advance().value
            return Compare(op, left, self.operand())
        if self.is_kw("NOT") and self.peek().kind == "kw" and self.peek().value == "LIKE":
            self.advance()
            self.advance()
            return Like(left, self.operand(), True)
        if self.accept_kw("LIKE"):
            return Like(left, self.operand(), False)
        if self.accept_kw("IS"):
            negate = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, negate)
        self.error("expected comparison operator")


def parse_number_literal(text):
    return int(text) if text.isdigit() else Decimal(text)


# =========================================================================== values
NUM_RE = re.compile(r"^\s*[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?\s*$")


def to_num(v):
    """Numeric (Decimal) view of a value, or None if it is not numeric."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, Decimal):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, str) and NUM_RE.match(v):
        try:
            return Decimal(v.strip())
        except InvalidOperation:
            return None
    return None


def _cmp(a, b):
    return (a > b) - (a < b)


def compare_values(a, b):
    """Three-way compare of two non-null values (numeric if both numeric)."""
    na, nb = to_num(a), to_num(b)
    if na is not None and nb is not None:
        return _cmp(na, nb)
    return _cmp(str(a), str(b))


def sort_compare(a, b):
    """Total order for sorting: numbers < strings, NULLs last."""
    if a is None or b is None:
        return (a is None) - (b is None)
    na, nb = to_num(a), to_num(b)
    if na is not None and nb is not None:
        return _cmp(na, nb)
    if na is not None:
        return -1
    if nb is not None:
        return 1
    return _cmp(str(a), str(b))


def value_key(v):
    """Hashable key under which equal values (e.g. '30' and '30.0') coincide."""
    if v is None:
        return None
    n = to_num(v)
    if n is not None:
        return ("n", n.normalize())
    return ("s", str(v))


def format_value(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


_LIKE_CACHE = {}


def like_match(value, pattern):
    rx = _LIKE_CACHE.get(pattern)
    if rx is None:
        out = []
        for ch in pattern:
            if ch == "%":
                out.append(".*")
            elif ch == "_":
                out.append(".")
            else:
                out.append(re.escape(ch))
        rx = re.compile("".join(out), re.DOTALL)
        _LIKE_CACHE[pattern] = rx
    return rx.fullmatch(value) is not None


# =========================================================================== tables
FORMATS = ("csv", "tsv", "parquet", "json", "jsonl")
COMPRESSIONS = ("gz", "bz2")


def split_data_file(fn):
    """Return (stem, format, compression) for a supported data file name,
    or None if the file is not a supported data file."""
    parts = fn.split(".")
    comp = None
    if len(parts) >= 3 and parts[-1].lower() in COMPRESSIONS:
        comp = parts.pop().lower()
    if len(parts) < 2 or parts[-1].lower() not in FORMATS:
        return None
    fmt = parts.pop().lower()
    stem = ".".join(parts)
    if not stem:
        return None
    return stem, fmt, comp


def discover_tables(data_dir):
    """Map table name -> list of (path, format, compression). Sub-directories
    are joined with '.', and any '.' inside a file (or directory) name is
    replaced with '_'. Files sharing a name in different formats/compressions
    form a single table."""
    tables = {}
    for root, dirs, files in os.walk(data_dir):
        dirs.sort()
        rel = os.path.relpath(root, data_dir)
        prefix = [] if rel == "." else [p.replace(".", "_") for p in rel.split(os.sep)]
        for fn in sorted(files):
            info = split_data_file(fn)
            if info is None:
                continue
            stem, fmt, comp = info
            name = ".".join(prefix + [stem.replace(".", "_")])
            tables.setdefault(name, []).append((os.path.join(root, fn), fmt, comp))
    return tables


def read_bytes(path, comp):
    if comp == "gz":
        with gzip.open(path, "rb") as f:
            return f.read()
    if comp == "bz2":
        with bz2.open(path, "rb") as f:
            return f.read()
    with open(path, "rb") as f:
        return f.read()


def _decode_text(data):
    return data.decode("utf-8-sig")


def load_delimited(text, delimiter, path):
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = None
    for rec in reader:
        if rec and any(c.strip() for c in rec):
            header = [h.strip() for h in rec]
            break
    if header is None:
        raise QueryError(f"file {path} has no header")
    n = len(header)
    rows = []
    for rec in reader:
        if not rec:
            continue
        vals = [(v if v != "" else None) for v in rec[:n]]
        if len(vals) < n:
            vals += [None] * (n - len(vals))
        rows.append(vals)
    return header, rows


def convert_value(v):
    """Normalise a value from JSON/Parquet into the engine's value domain
    (None, str, int or Decimal)."""
    if v is None or isinstance(v, (str, int, Decimal)) and not isinstance(v, bool):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return str(v)
        return Decimal(repr(v))
    if isinstance(v, datetime.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def records_to_table(records, path):
    columns = []
    seen = set()
    for rec in records:
        if not isinstance(rec, dict):
            raise QueryError(f"file {path}: expected JSON objects as records")
        for k in rec:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    rows = [[convert_value(rec.get(c)) for c in columns] for rec in records]
    return columns, rows


def load_json(text, path):
    try:
        doc = json.loads(text, parse_float=Decimal)
    except ValueError as e:
        raise QueryError(f"invalid JSON in {path}: {e}")
    if isinstance(doc, list):
        return records_to_table(doc, path)
    if not isinstance(doc, dict):
        raise QueryError(f"file {path}: unsupported JSON layout")
    if doc and all(isinstance(v, list) for v in doc.values()):
        columns = list(doc.keys())
        lengths = {len(v) for v in doc.values()}
        if len(lengths) > 1:
            raise QueryError(f"file {path}: JSON columns have different lengths")
        n = lengths.pop() if lengths else 0
        rows = [[convert_value(doc[c][i]) for c in columns] for i in range(n)]
        return columns, rows
    return records_to_table([doc], path)


def load_jsonl(text, path):
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line, parse_float=Decimal))
        except ValueError as e:
            raise QueryError(f"invalid JSON in {path} line {lineno}: {e}")
    return records_to_table(records, path)


def load_file(path, fmt, comp):
    try:
        data = read_bytes(path, comp)
    except (OSError, EOFError, zlib.error) as e:
        raise QueryError(f"cannot read {path}: {e}")
    try:
        if fmt == "parquet":
            try:
                columns, rows = read_parquet(data)
            except (ParquetError, struct.error, IndexError, KeyError,
                    ValueError, zlib.error) as e:
                raise QueryError(f"cannot read parquet file {path}: {e}")
            return columns, [[convert_value(v) for v in r] for r in rows]
        text = _decode_text(data)
    except UnicodeDecodeError as e:
        raise QueryError(f"cannot decode {path}: {e}")
    if fmt == "csv":
        return load_delimited(text, ",", path)
    if fmt == "tsv":
        return load_delimited(text, "\t", path)
    if fmt == "json":
        return load_json(text, path)
    return load_jsonl(text, path)


def _is_blank_file(path, comp):
    try:
        return not read_bytes(path, comp).strip()
    except (OSError, EOFError, zlib.error):
        return False


def load_table(files, name, sharded=False):
    """Load and concatenate every file of a table; all files must have
    exactly the same columns. For sharded tables, completely blank shard
    files are ignored and zero matching files yield an empty table."""
    header = None
    rows = []
    first_path = None
    for path, fmt, comp in files:
        if sharded and _is_blank_file(path, comp):
            continue
        cols, frows = load_file(path, fmt, comp)
        if header is None:
            header, first_path = cols, path
            rows.extend(frows)
            continue
        if cols != header:
            if sorted(cols) != sorted(header) or len(set(cols)) != len(cols):
                raise QueryError(
                    f"table '{name}': columns of {path} {cols} do not match "
                    f"columns of {first_path} {header}"
                )
            pos = {c: i for i, c in enumerate(cols)}
            order = [pos[c] for c in header]
            frows = [[r[i] for i in order] for r in frows]
        rows.extend(frows)
    if header is None:
        if sharded:
            return [], []
        raise QueryError(f"unknown table: {name}")
    return header, rows


def parse_sharded_spec(spec):
    """Parse '<table>=<glob>' into (table, glob)."""
    name, sep, pattern = spec.partition("=")
    name = name.strip()
    if not sep or not name or not pattern:
        raise QueryError(
            f"invalid --sharded value {spec!r}: expected <table_name>=<glob path>"
        )
    return name, pattern


def expand_shards(pattern):
    """Return the supported data files matching a glob, sorted
    lexicographically by path, as (path, format, compression) tuples."""
    out = []
    for path in sorted(globmod.glob(pattern)):
        if not os.path.isfile(path):
            continue
        info = split_data_file(os.path.basename(path))
        if info is None:
            continue
        out.append((path, info[1], info[2]))
    return out


# =========================================================================== engine
class Binding:
    def __init__(self, table_name, alias, columns, rows):
        self.table_name = table_name
        self.alias = alias
        self.columns = columns
        self.col_index = {}
        self.col_index_ci = {}
        for i, c in enumerate(columns):
            self.col_index.setdefault(c, i)
            self.col_index_ci.setdefault(c.lower(), i)
        self.rows = rows

    def matches(self, qualifier):
        name = self.alias if self.alias else self.table_name
        return qualifier.lower() == name.lower()

    def find(self, col):
        if col in self.col_index:
            return self.col_index[col]
        return self.col_index_ci.get(col.lower())


class _Runtime:
    """Execution state shared by expression evaluation: the engine and the
    current row of every enclosing query (indexed by nesting level)."""
    engine = None
    outer = []


RT = _Runtime()


def arith(op, a, b):
    if a is None or b is None:
        return None
    if isinstance(a, int) and isinstance(b, int) and op in "+-*":
        return a + b if op == "+" else a - b if op == "-" else a * b
    na, nb = to_num(a), to_num(b)
    if na is None or nb is None:
        bad = a if na is None else b
        raise QueryError(f"arithmetic on non-numeric value {bad!r}")
    if op == "+":
        return na + nb
    if op == "-":
        return na - nb
    if op == "*":
        return na * nb
    if nb == 0:
        return None
    if op == "%":
        return na % nb
    with localcontext() as ctx:
        ctx.prec = 15
        v = (na / nb).normalize()
    return v if v != 0 else Decimal(0)


def eval_operand(e, row, group_ctx):
    if isinstance(e, Literal):
        return e.value
    if isinstance(e, ColRef):
        bi, ci = e.resolved
        r = row[bi] if e.level is None else RT.outer[e.level][bi]
        return None if r is None else r[ci]
    if isinstance(e, (Agg, WindowFunc)):
        if group_ctx is None or id(e) not in group_ctx:
            raise QueryError(f"{e.text()} not allowed here")
        return group_ctx[id(e)]
    if isinstance(e, BinOp):
        return arith(e.op, eval_operand(e.left, row, group_ctx),
                     eval_operand(e.right, row, group_ctx))
    if isinstance(e, Subquery):
        return RT.engine.scalar_subquery(e, row)
    raise QueryError("invalid operand")


_CMP_OPS = {
    "=": lambda c: c == 0, "!=": lambda c: c != 0, "<": lambda c: c < 0,
    "<=": lambda c: c <= 0, ">": lambda c: c > 0, ">=": lambda c: c >= 0,
}


def eval_bool(e, row, group_ctx=None):
    """Three-valued logic: returns True, False or None (unknown)."""
    if isinstance(e, BoolOp):
        stop = e.op == "OR"  # value that short-circuits
        result = not stop
        for it in e.items:
            v = eval_bool(it, row, group_ctx)
            if v is stop:
                return stop
            if v is None:
                result = None
        return result
    if isinstance(e, Not):
        v = eval_bool(e.item, row, group_ctx)
        return None if v is None else not v
    if isinstance(e, Compare):
        a = eval_operand(e.left, row, group_ctx)
        b = eval_operand(e.right, row, group_ctx)
        if a is None or b is None:
            return None
        return _CMP_OPS[e.op](compare_values(a, b))
    if isinstance(e, Like):
        a = eval_operand(e.left, row, group_ctx)
        p = eval_operand(e.pattern, row, group_ctx)
        if a is None or p is None:
            return None
        m = like_match(format_value(a), format_value(p))
        return (not m) if e.negate else m
    if isinstance(e, IsNull):
        v = eval_operand(e.operand, row, group_ctx)
        return (v is not None) if e.negate else (v is None)
    if isinstance(e, Exists):
        found = bool(RT.engine.subquery_rows(e, row)[1])
        return (not found) if e.negate else found
    if isinstance(e, (InSubquery, InList)):
        v = eval_operand(e.left, row, group_ctx)
        if isinstance(e, InSubquery):
            names, rows = RT.engine.subquery_rows(e, row)
            if len(names) != 1:
                raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                    "IN subquery must return exactly one column")
            cands = [r[0] for r in rows]
        else:
            cands = [eval_operand(i, row, group_ctx) for i in e.items]
        if v is None:
            return None if cands else e.negate
        res = False
        for c in cands:
            if c is None:
                res = None
            elif compare_values(v, c) == 0:
                res = True
                break
        if res is None:
            return None
        return (not res) if e.negate else res
    raise QueryError("invalid boolean expression")


def walk(e):
    yield e
    for c in children(e):
        yield from walk(c)


def compute_agg(a, rows):
    if a.filter is not None:
        rows = [r for r in rows if eval_bool(a.filter, r) is True]
    if a.func == "COUNT" and a.arg is None:
        return len(rows)
    vals = [v for v in (eval_operand(a.arg, r, None) for r in rows) if v is not None]
    if a.distinct:
        seen, uniq = set(), []
        for v in vals:
            k = value_key(v)
            if k not in seen:
                seen.add(k)
                uniq.append(v)
        vals = uniq
    if a.func == "COUNT":
        return len(vals)
    if not vals:
        return None
    if a.func == "AVG":
        return avg_value(sum_values(vals, a.arg), len(vals))
    if a.func == "SUM":
        total = Decimal(0)
        for v in vals:
            n = to_num(v)
            if n is None:
                raise QueryError(f"SUM over non-numeric value {v!r} in {a.arg.text()}")
            total += n
        return total
    best = vals[0]
    for v in vals[1:]:
        c = sort_compare(v, best)
        if (a.func == "MIN" and c < 0) or (a.func == "MAX" and c > 0):
            best = v
    return best


def sum_values(vals, arg):
    total = Decimal(0)
    for v in vals:
        n = to_num(v)
        if n is None:
            raise QueryError(f"SUM/AVG over non-numeric value {v!r} in {arg.text()}")
        total += n
    return total


def avg_value(total, count):
    """Average rounded to 15 significant digits, without trailing zeros."""
    if not count:
        return None
    with localcontext() as ctx:
        ctx.prec = 15
        v = (total / Decimal(count)).normalize()
    return v if v != 0 else Decimal(0)


def window_sort_compare(a, b, desc):
    """Window ORDER BY: NULLs after non-NULLs regardless of direction."""
    if a is None or b is None:
        return (a is None) - (b is None)
    c = sort_compare(a, b)
    return -c if desc else c


DEFAULT_FRAME = ("RANGE", (UNB_PREC, None), (CURRENT, None))


def compute_window(w, ctxs):
    """Compute window function `w` for every (row, ctx) pair in ctxs and
    store the value in ctx[id(w)]."""
    spec = w.spec
    parts = {}
    for row, ctx in ctxs:
        key = tuple(value_key(eval_operand(p, row, ctx)) for p in spec.partition_by)
        parts.setdefault(key, []).append((row, ctx))
    descs = [oi.desc for oi in spec.order_by]
    mode, start, end = spec.frame or DEFAULT_FRAME
    if mode == "RANGE" and (start[0] in (PREC, FOLL) or end[0] in (PREC, FOLL)) \
            and len(spec.order_by) != 1 and w.func not in RANKING:
        raise WindowError("FRAME_ERROR",
                          "RANGE with an offset requires exactly one ORDER BY item")

    def cmp(a, b):
        for x, y, d in zip(a[0], b[0], descs):
            c = window_sort_compare(x, y, d)
            if c:
                return c
        return 0

    for items in parts.values():
        keyed = [([eval_operand(oi.expr, r, c) for oi in spec.order_by], r, c)
                 for r, c in items]
        if spec.order_by:
            keyed.sort(key=cmp_to_key(cmp))
        n = len(keyed)
        # peer groups (rows equal on every ORDER BY key)
        gstart, gend = [0] * n, [0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and cmp(keyed[i], keyed[j + 1]) == 0:
                j += 1
            for k in range(i, j + 1):
                gstart[k], gend[k] = i, j
            i = j + 1
        if w.func in RANKING:
            dense = 0
            for k in range(n):
                if gstart[k] == k:
                    dense += 1
                if w.func == "ROW_NUMBER":
                    v = k + 1
                elif w.func == "RANK":
                    v = gstart[k] + 1
                else:
                    v = dense
                keyed[k][2][id(w)] = v
            continue
        if w.arg is None:
            vals = [1] * n
        else:
            vals = [eval_operand(w.arg, r, c) for _, r, c in keyed]
        bounds = [frame_bounds(k, n, mode, start, end, gstart, gend, keyed, descs)
                  for k in range(n)]
        if all(lo == 0 for lo, _ in bounds):
            prefix = prefix_aggregates(w, vals)
            for k, (_, hi) in enumerate(bounds):
                keyed[k][2][id(w)] = prefix[hi] if hi >= 0 else empty_agg(w)
        else:
            for k, (lo, hi) in enumerate(bounds):
                keyed[k][2][id(w)] = (frame_aggregate(w, vals[lo:hi + 1])
                                      if hi >= lo else empty_agg(w))


def frame_bounds(k, n, mode, start, end, gstart, gend, keyed, descs):
    """Inclusive [lo, hi] frame of row k within its sorted partition."""
    def bound(b, is_start):
        kind, off = b
        if kind == UNB_PREC:
            return 0
        if kind == UNB_FOLL:
            return n - 1
        if mode == "ROWS":
            if kind == CURRENT:
                return k
            return k - off if kind == PREC else k + off
        if kind == CURRENT or not keyed[k][0] or keyed[k][0][0] is None:
            # CURRENT ROW (or an offset from a NULL key) spans the peer group
            return gstart[k] if is_start else gend[k]
        cur = to_num(keyed[k][0][0])
        if cur is None:
            raise WindowError("FRAME_ERROR", "RANGE offset requires a numeric ORDER BY item")
        delta = Decimal(off) if kind == FOLL else -Decimal(off)
        if descs[0]:
            delta = -delta
        target = cur + delta
        idx = range(n) if is_start else range(n - 1, -1, -1)
        for j in idx:
            v = keyed[j][0][0]
            if v is None:
                continue
            nv = to_num(v)
            if nv is None:
                raise WindowError("FRAME_ERROR",
                                  "RANGE offset requires a numeric ORDER BY item")
            c = _cmp(nv, target)
            if descs[0]:
                c = -c
            if (is_start and c >= 0) or (not is_start and c <= 0):
                return j
        return n if is_start else -1

    return max(bound(start, True), 0), min(bound(end, False), n - 1)


def find_windows(e):
    return [n for n in walk(e) if isinstance(n, WindowFunc)]


def empty_agg(w):
    return 0 if w.func == "COUNT" else None


def frame_aggregate(w, vals):
    nn = [v for v in vals if v is not None]
    if w.func == "COUNT":
        return len(nn)
    if not nn:
        return None
    if w.func == "SUM":
        return sum_values(nn, w.arg)
    if w.func == "AVG":
        return avg_value(sum_values(nn, w.arg), len(nn))
    best = nn[0]
    for v in nn[1:]:
        c = sort_compare(v, best)
        if (w.func == "MIN" and c < 0) or (w.func == "MAX" and c > 0):
            best = v
    return best


def prefix_aggregates(w, vals):
    """Aggregate of vals[0..i] for every i (running aggregates)."""
    out = []
    count, total, best = 0, Decimal(0), None
    for v in vals:
        if v is not None:
            count += 1
            if w.func in ("SUM", "AVG"):
                total += sum_values([v], w.arg)
            elif w.func in ("MIN", "MAX"):
                c = 0 if best is None else sort_compare(v, best)
                if best is None or (w.func == "MIN" and c < 0) or \
                        (w.func == "MAX" and c > 0):
                    best = v
        if w.func == "COUNT":
            out.append(count)
        elif not count:
            out.append(None)
        elif w.func == "SUM":
            out.append(total)
        elif w.func == "AVG":
            out.append(avg_value(total, count))
        else:
            out.append(best)
    return out


MAX_RECURSION_ITERATIONS = 1000
MAX_RECURSIVE_ROWS = 1_000_000


class CteScope:
    def __init__(self, stmt, scopes, outer, cte_stack):
        self.defs = {}
        for d in stmt.ctes:
            k = d.name.lower()
            if k in self.defs:
                raise CteError("INVALID_CTE_SYNTAX", f"CTE name {d.name} specified more than once")
            self.defs[k] = d
        self.results = {}
        self.working = {}
        self.scopes, self.outer = scopes, outer
        self.cte_stack = cte_stack + [self]


class Engine:
    def __init__(self, data_dir, sharded=None):
        if not os.path.isdir(data_dir):
            raise QueryError(f"data directory not found: {data_dir}")
        self.tables = discover_tables(data_dir)
        self.sharded = set()
        for name, pattern in (sharded or []):
            # A sharded table replaces any data-dir table of the same name.
            for k in [k for k in self.tables if k.lower() == name.lower()]:
                del self.tables[k]
            self.tables[name] = expand_shards(pattern)
            self.sharded.add(name)
        self.table_cache = {}
        self.scopes = []  # bindings of each enclosing query (outer -> inner)
        self.frames = []  # [level, correlated] of active subquery executions
        self.subcache = {}  # results of uncorrelated subqueries
        self.cte_stack = []  # visible CteScopes (outer -> inner)
        self.materializing = []  # (scope id, cte name) being computed
        RT.engine = self
        RT.outer = []

    # -- tables and CTEs
    def open_table(self, ref):
        if ref.subquery is not None:
            names, rows = self.execute_stmt(ref.subquery)
            return Binding(ref.name, ref.alias, names, rows)
        cte = self.lookup_cte(ref.name)
        if cte is not None:
            names, rows = cte
            return Binding(ref.name, ref.alias, names, rows)
        key = ref.name
        if key not in self.tables:
            lowered = {k.lower(): k for k in self.tables}
            key = lowered.get(ref.name.lower())
            if key is None:
                if self.cte_stack:
                    raise CteError("CTE_NOT_FOUND",
                                   f"no CTE or table named {ref.name}")
                raise QueryError(f"unknown table: {ref.name}")
        if key not in self.table_cache:
            self.table_cache[key] = load_table(self.tables[key], ref.name,
                                               sharded=key in self.sharded)
        header, rows = self.table_cache[key]
        return Binding(ref.name, ref.alias, header, rows)

    def lookup_cte(self, name):
        lname = name.lower()
        for scope in reversed(self.cte_stack):
            d = scope.defs.get(lname)
            if d is None:
                continue
            if lname in scope.working:
                return scope.working[lname]
            if lname in scope.results:
                return scope.results[lname]
            key = (id(scope), lname)
            if key in self.materializing:
                if self.materializing[-1] == key and not d.recursive:
                    continue  # non-recursive self reference: an outer table/CTE
                if self.materializing[-1] == key:
                    raise CteError("INVALID_CTE_SYNTAX",
                                   f"recursive CTE {d.name} must be of the form "
                                   f"anchor UNION [ALL] recursive member")
                raise CteError("CYCLIC_REFERENCE",
                               f"cyclic reference between CTEs involving {d.name}")
            return self.materialize(scope, d)
        return None

    def materialize(self, scope, d):
        lname = d.name.lower()
        saved = (self.scopes, RT.outer, self.cte_stack)
        self.scopes, RT.outer, self.cte_stack = scope.scopes, scope.outer, scope.cte_stack
        self.materializing.append((id(scope), lname))
        try:
            if d.recursive and references_table(d.stmt, lname):
                names, rows = self.recursive_cte(scope, d)
            else:
                names, rows = self.execute_stmt(d.stmt)
                names = self.cte_columns(d, names)
        finally:
            self.materializing.pop()
            self.scopes, RT.outer, self.cte_stack = saved
        scope.results[lname] = (names, rows)
        return names, rows

    @staticmethod
    def cte_columns(d, names):
        if d.columns is None:
            return names
        if len(d.columns) != len(names):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"CTE {d.name} has {len(d.columns)} column names "
                           f"but its query returns {len(names)} columns")
        return list(d.columns)

    def recursive_cte(self, scope, d):
        lname = d.name.lower()
        stmt = d.stmt
        if not isinstance(stmt, Compound) or stmt.order_by or stmt.limit is not None \
                or stmt.offset is not None \
                or any(op not in ("UNION", "UNION ALL") for op in stmt.ops):
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {d.name} must be of the form "
                           f"anchor UNION [ALL] recursive member")
        anchors = [p for p in stmt.parts if not references_table(p, lname)]
        recs = [p for p in stmt.parts if references_table(p, lname)]
        if not anchors:
            raise CteError("INVALID_CTE_SYNTAX",
                           f"recursive CTE {d.name} has no non-recursive anchor member")
        distinct = any(op == "UNION" for op in stmt.ops)
        seen = set()

        def fresh(rows):
            if not distinct:
                return rows
            out = []
            for r in rows:
                k = tuple(value_key(v) for v in r)
                if k not in seen:
                    seen.add(k)
                    out.append(r)
            return out

        names, rows = None, []
        for p in anchors:
            n, r = self.execute_stmt(p)
            if names is None:
                names = n
            elif len(n) != len(names):
                raise CteError("INVALID_CTE_SYNTAX",
                               f"members of recursive CTE {d.name} have different column counts")
            rows.extend(r)
        names = self.cte_columns(d, names)
        result = fresh(rows)
        delta = result
        iterations = 0
        try:
            while delta:
                iterations += 1
                if iterations > MAX_RECURSION_ITERATIONS or len(result) > MAX_RECURSIVE_ROWS:
                    raise CteError("RECURSIVE_DEPTH_EXCEEDED",
                                   f"recursive CTE {d.name} exceeded the maximum recursion "
                                   f"depth of {MAX_RECURSION_ITERATIONS}")
                scope.working[lname] = (names, delta)
                self.subcache.clear()
                new = []
                for p in recs:
                    n, r = self.execute_stmt(p)
                    if len(n) != len(names):
                        raise CteError("INVALID_CTE_SYNTAX",
                                       f"members of recursive CTE {d.name} have "
                                       f"different column counts")
                    new.extend(r)
                delta = fresh(new)
                result = result + delta
        finally:
            scope.working.pop(lname, None)
            self.subcache.clear()
        return names, result

    # -- subqueries
    def subquery_rows(self, node, row):
        key = id(node)
        if key in self.subcache:
            return self.subcache[key]
        if node.scopes is None:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE", "subquery not allowed here")
        saved = (self.scopes, RT.outer)
        level = len(node.scopes)
        if len(RT.outer) != level - 1:
            raise SubqueryError("CORRELATED_SUBQUERY_ERROR",
                                "subquery evaluated outside of its query")
        self.scopes, RT.outer = node.scopes, RT.outer + [row]
        frame = [level, False]
        self.frames.append(frame)
        try:
            res = self.execute_stmt(node.stmt)
        finally:
            self.frames.pop()
            self.scopes, RT.outer = saved
        if not frame[1]:
            self.subcache[key] = res
        return res

    def scalar_subquery(self, node, row):
        names, rows = self.subquery_rows(node, row)
        if len(names) != 1:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE",
                                f"scalar subquery must return exactly one column, "
                                f"got {len(names)}")
        if len(rows) > 1:
            raise SubqueryError("SCALAR_SUBQUERY_MULTIPLE_ROWS",
                                f"scalar subquery returned {len(rows)} rows")
        return rows[0][0] if rows else None

    # -- name resolution
    @staticmethod
    def _lookup(col, bindings):
        q = col.qualifier
        matches = []
        for bi, b in enumerate(bindings):
            if q is not None and not b.matches(q):
                continue
            idx = b.find(col.name)
            if idx is not None:
                matches.append((bi, idx))
        if len(matches) > 1:
            raise QueryError(f"ambiguous column: {col.text()}")
        return matches[0] if matches else None

    def resolve(self, col, bindings, local_only=False):
        m = self._lookup(col, bindings)
        if m is not None:
            col.resolved, col.level = m, None
            return m
        if not local_only:
            for k in range(len(self.scopes) - 1, -1, -1):
                m = self._lookup(col, self.scopes[k])
                if m is not None:
                    col.resolved, col.level = m, k
                    for f in self.frames:
                        if f[0] > k:
                            f[1] = True
                    return m
        q = col.qualifier
        all_bindings = list(bindings) + ([] if local_only else
                                         [b for sc in self.scopes for b in sc])
        if q is not None and not any(b.matches(q) for b in all_bindings):
            msg = f"unknown table or alias: {q}"
        else:
            msg = f"unknown column: {col.text()}"
        if self.scopes and not local_only:
            raise SubqueryError("INVALID_SUBQUERY_REFERENCE", msg)
        raise QueryError(msg)

    def resolve_expr(self, e, bindings, allow_agg, clause):
        for node in walk(e):
            if isinstance(node, ColRef):
                self.resolve(node, bindings)
            elif isinstance(node, (Subquery, Exists, InSubquery)):
                node.scopes = self.scopes + [bindings]
            elif isinstance(node, WindowFunc):
                if clause not in ("SELECT", "HAVING/ORDER BY"):
                    raise WindowError("INVALID_WINDOW_SPEC",
                                      f"window function {node.text()} is not allowed in {clause}")
            elif isinstance(node, Agg):
                if not allow_agg:
                    raise QueryError(f"aggregate {node.text()} is not allowed in {clause}")
                if node.arg is not None:
                    self.resolve_expr(node.arg, bindings, False, "aggregate arguments")
                if node.filter is not None:
                    self.resolve_expr(node.filter, bindings, False, "FILTER")

    def resolve_or_alias(self, e, bindings, alias_map):
        """Resolve an expression that may also refer to select-list aliases."""
        rec = lambda x: self.resolve_or_alias(x, bindings, alias_map)  # noqa: E731
        if isinstance(e, ColRef) and e.qualifier is None:
            try:
                self.resolve(e, bindings, local_only=True)
                return e
            except QueryError:
                if e.name.lower() in alias_map:
                    return alias_map[e.name.lower()]
            self.resolve(e, bindings)
            return e
        if isinstance(e, BinOp):
            return BinOp(e.op, rec(e.left), rec(e.right))
        if isinstance(e, Compare):
            return Compare(e.op, rec(e.left), rec(e.right))
        if isinstance(e, Like):
            return Like(rec(e.left), rec(e.pattern), e.negate)
        if isinstance(e, IsNull):
            return IsNull(rec(e.operand), e.negate)
        if isinstance(e, BoolOp):
            return BoolOp(e.op, [rec(i) for i in e.items])
        if isinstance(e, Not):
            return Not(rec(e.item))
        if isinstance(e, InList):
            return InList(rec(e.left), [rec(i) for i in e.items], e.negate)
        if isinstance(e, InSubquery):
            n = InSubquery(rec(e.left), e.stmt, e.negate)
            n.scopes = self.scopes + [bindings]
            return n
        self.resolve_expr(e, bindings, True, "HAVING/ORDER BY")
        return e

    # -- joins
    @staticmethod
    def join(rows, ri, right, join):
        cond = join.cond
        rrows = right.rows
        out = []
        matched_right = set()
        keys = None
        if isinstance(cond, Compare) and cond.op == "=" and \
                isinstance(cond.left, ColRef) and isinstance(cond.right, ColRef) and \
                cond.left.level is None and cond.right.level is None:
            a, b = cond.left.resolved, cond.right.resolved
            if a[0] == ri and b[0] < ri:
                keys = (b, a)
            elif b[0] == ri and a[0] < ri:
                keys = (a, b)
        if keys is not None:
            (lb, lc), (_, rc) = keys
            index = {}
            for j, rr in enumerate(rrows):
                k = value_key(rr[rc])
                if k is not None:
                    index.setdefault(k, []).append(j)
            for lr in rows:
                side = lr[lb]
                k = value_key(None if side is None else side[lc])
                hits = index.get(k, ()) if k is not None else ()
                for j in hits:
                    out.append(lr + [rrows[j]])
                    matched_right.add(j)
                if not hits and join.kind in ("LEFT", "FULL"):
                    out.append(lr + [None])
        else:
            for lr in rows:
                hit = False
                for j, rr in enumerate(rrows):
                    combined = lr + [rr]
                    if eval_bool(cond, combined) is True:
                        out.append(combined)
                        matched_right.add(j)
                        hit = True
                if not hit and join.kind in ("LEFT", "FULL"):
                    out.append(lr + [None])
        if join.kind in ("RIGHT", "FULL"):
            for j, rr in enumerate(rrows):
                if j not in matched_right:
                    out.append([None] * ri + [rr])
        return out

    # -- execution
    def execute(self, stmt):
        """Run a top-level statement; returns (header, formatted rows)."""
        names, rows = self.execute_stmt(stmt)
        return names, [[format_value(v) for v in r] for r in rows]

    def execute_stmt(self, stmt):
        """Run a statement (with optional WITH clause); returns (names, raw rows)."""
        if not stmt.ctes:
            return self.execute_body(stmt)
        scope = CteScope(stmt, list(self.scopes), list(RT.outer), list(self.cte_stack))
        saved = self.cte_stack
        self.cte_stack = scope.cte_stack
        self.subcache.clear()
        try:
            return self.execute_body(stmt)
        finally:
            self.cte_stack = saved
            self.subcache.clear()

    def execute_body(self, stmt):
        if isinstance(stmt, Compound):
            return self.execute_compound(stmt)
        return self.execute_core(stmt)

    def execute_compound(self, c):
        names, rows = self.execute_stmt(c.parts[0])
        rows = list(rows)
        for op, part in zip(c.ops, c.parts[1:]):
            n2, r2 = self.execute_stmt(part)
            if len(n2) != len(names):
                raise QueryError(f"each {op.split()[0]} query must have the same "
                                 f"number of columns")
            key = lambda r: tuple(value_key(v) for v in r)  # noqa: E731
            if op == "UNION ALL":
                rows = rows + list(r2)
            elif op == "UNION":
                rows = dedup_rows(rows + list(r2))
            elif op.startswith("INTERSECT"):
                keys = {key(r) for r in r2}
                rows = [r for r in rows if key(r) in keys]
                if op == "INTERSECT":
                    rows = dedup_rows(rows)
            else:
                keys = {key(r) for r in r2}
                rows = [r for r in rows if key(r) not in keys]
                if op == "EXCEPT":
                    rows = dedup_rows(rows)
        if c.order_by:
            b = Binding("", None, names, rows)
            exprs = []
            for oi in c.order_by:
                e = oi.expr
                if getattr(e, "position", False):
                    if not 1 <= e.value <= len(names):
                        raise QueryError(f"ORDER BY position {e.value} is out of range")
                    cr = ColRef([names[e.value - 1]])
                    cr.resolved = (0, e.value - 1)
                    e = cr
                else:
                    self.resolve_expr(e, [b], False, "ORDER BY")
                exprs.append(e)
            keyed = [([eval_operand(e, [r], None) for e in exprs], r) for r in rows]
            descs = [oi.desc for oi in c.order_by]

            def cmp(a, b):
                for x, y, d in zip(a[0], b[0], descs):
                    k = sort_compare(x, y)
                    if k:
                        return -k if d else k
                return 0

            keyed.sort(key=cmp_to_key(cmp))
            rows = [r for _, r in keyed]
        start = c.offset or 0
        end = None if c.limit is None else start + c.limit
        return names, rows[start:end]

    def execute_core(self, q):
        if q.table is None:
            bindings = []
        else:
            bindings = [self.open_table(q.table)]
        for j in q.joins:
            bindings.append(self.open_table(j.table))
        names = [(b.alias or b.table_name).lower() for b in bindings]
        if len(set(names)) != len(names):
            raise QueryError("duplicate table name or alias; use distinct aliases")

        rows = [[r] for r in bindings[0].rows] if bindings else [[]]
        for k, j in enumerate(q.joins, start=1):
            self.resolve_expr(j.cond, bindings[: k + 1], False, "JOIN ... ON")
            rows = self.join(rows, k, bindings[k], j)

        if q.where is not None:
            self.resolve_expr(q.where, bindings, False, "WHERE")
            rows = [r for r in rows if eval_bool(q.where, r) is True]

        # select list
        out_names, out_exprs = [], []
        for item in q.items:
            if isinstance(item.expr, Star):
                qual = item.expr.qualifier
                found = False
                for bi, b in enumerate(bindings):
                    if qual is not None and not b.matches(qual):
                        continue
                    found = True
                    for ci, c in enumerate(b.columns):
                        cr = ColRef([c])
                        cr.resolved = (bi, ci)
                        out_names.append(c)
                        out_exprs.append(cr)
                if not found:
                    raise QueryError(f"unknown table or alias: {qual}")
            else:
                self.resolve_expr(item.expr, bindings, True, "SELECT")
                out_exprs.append(item.expr)
                if item.alias is not None:
                    out_names.append(item.alias)
                elif isinstance(item.expr, ColRef):
                    out_names.append(item.expr.name)
                else:
                    out_names.append(item.expr.text())

        alias_map = {}
        for n, e in zip(out_names, out_exprs):
            alias_map.setdefault(n.lower(), e)

        order_exprs = []
        for oi in q.order_by:
            e = oi.expr
            if getattr(e, "position", False):
                if not 1 <= e.value <= len(out_exprs):
                    raise QueryError(f"ORDER BY position {e.value} is out of range")
                order_exprs.append(out_exprs[e.value - 1])
            else:
                order_exprs.append(self.resolve_or_alias(e, bindings, alias_map))

        having = None
        if q.having is not None:
            having = self.resolve_or_alias(q.having, bindings, alias_map)
            if find_windows(having):
                raise WindowError("INVALID_WINDOW_SPEC",
                                  "window functions are not allowed in HAVING")

        aggs = []
        for root in out_exprs + order_exprs + ([having] if having is not None else []):
            for node in walk(root):
                if isinstance(node, Agg) and all(a is not node for a in aggs):
                    aggs.append(node)

        windows = []
        for root in out_exprs + order_exprs:
            for node in find_windows(root):
                if all(w is not node for w in windows):
                    windows.append(node)

        grouped = bool(q.group_by) or bool(aggs) or having is not None
        ctxs = []  # (representative row, context of aggregate/window values)
        if grouped:
            for g in q.group_by:
                self.resolve(g, bindings)
            group_cols = {g.resolved for g in q.group_by if g.level is None}
            for root in out_exprs + order_exprs + ([having] if having is not None else []):
                for node in walk(root):
                    if isinstance(node, ColRef) and node.level is None \
                            and node.resolved not in group_cols:
                        raise QueryError(
                            f"column '{node.text()}' must appear in GROUP BY "
                            f"or be used in an aggregate function"
                        )
            groups = {}
            for r in rows:
                key = tuple(value_key(eval_operand(g, r, None)) for g in q.group_by)
                groups.setdefault(key, []).append(r)
            if not q.group_by and not groups:
                groups[()] = []
            for grows in groups.values():
                ctx = {id(a): compute_agg(a, grows) for a in aggs}
                rep = grows[0] if grows else [None] * len(bindings)
                if having is not None and eval_bool(having, rep, ctx) is not True:
                    continue
                ctxs.append((rep, ctx))
        else:
            ctxs = [(r, {} if windows else None) for r in rows]

        for w in windows:
            compute_window(w, ctxs)

        results = [([eval_operand(e, r, ctx) for e in out_exprs],
                    [eval_operand(e, r, ctx) for e in order_exprs])
                   for r, ctx in ctxs]

        if q.distinct:
            seen = set()
            uniq = []
            for vals, sk in results:
                k = tuple(value_key(v) for v in vals)
                if k not in seen:
                    seen.add(k)
                    uniq.append((vals, sk))
            results = uniq

        if q.order_by:
            descs = [oi.desc for oi in q.order_by]

            def cmp(a, b):
                for x, y, d in zip(a[1], b[1], descs):
                    c = sort_compare(x, y)
                    if c:
                        return -c if d else c
                return 0

            results.sort(key=cmp_to_key(cmp))

        start = q.offset or 0
        end = None if q.limit is None else start + q.limit
        return out_names, [vals for vals, _ in results[start:end]]


def dedup_rows(rows):
    seen, out = set(), []
    for r in rows:
        k = tuple(value_key(v) for v in r)
        if k not in seen:
            seen.add(k)
            out.append(r)
    return out


# =========================================================================== output
def to_markdown(header, rows):
    disp = [["NULL" if v is None else v for v in r] for r in rows]
    widths = [max(3, len(h)) for h in header]
    for r in disp:
        for i, v in enumerate(r):
            widths[i] = max(widths[i], len(v))
    lines = ["| " + " | ".join(h.ljust(w) for h, w in zip(header, widths)) + " |",
             "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    for r in disp:
        lines.append("| " + " | ".join(v.ljust(w) for v, w in zip(r, widths)) + " |")
    return "\n".join(lines)


def write_csv(path, header, rows):
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else v for v in r])


def read_sql_arg(arg):
    if os.path.isfile(arg):
        with open(arg, encoding="utf-8") as f:
            return f.read()
    return arg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run read-only SQL over CSV/TSV/Parquet/JSON/JSONL files.")
    ap.add_argument("--data", required=True, help="directory containing data files")
    ap.add_argument("--sql", required=True, help="SQL query or path to a .sql file")
    ap.add_argument("--out", help="optional path for a CSV copy of the result")
    ap.add_argument("--sharded", action="append", default=[], metavar="TABLE=GLOB",
                    help="merge all files matching GLOB into table TABLE (repeatable)")
    args = ap.parse_args(argv)
    try:
        sharded = [parse_sharded_spec(s) for s in args.sharded]
        sql = read_sql_arg(args.sql)
        q = Parser(sql.strip()).parse()
        header, rows = Engine(args.data, sharded).execute(q)
        if args.out:
            write_csv(args.out, header, rows)
        print(to_markdown(header, rows))
    except (QueryError, OSError, csv.Error, RecursionError) as e:
        print(f"error: {e}", file=sys.stderr)
        return getattr(e, "exit_code", 1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
