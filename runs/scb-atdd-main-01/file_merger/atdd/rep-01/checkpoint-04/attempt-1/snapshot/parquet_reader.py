"""Minimal streaming pure-Python Parquet reader (flat schemas only).

Supports: Thrift compact footer, data page v1/v2, dictionary pages,
PLAIN / PLAIN_DICTIONARY / RLE_DICTIONARY / RLE (booleans) encodings,
UNCOMPRESSED / SNAPPY / GZIP codecs, physical types BOOLEAN, INT32, INT64,
INT96, FLOAT, DOUBLE, BYTE_ARRAY, FIXED_LEN_BYTE_ARRAY.

Values are decoded page by page, so memory use is bounded by page size,
not by file or row-group size.
"""
import struct
import zlib
from datetime import date, datetime, timedelta
from decimal import Decimal


class ParquetError(Exception):
    pass


class NestedSchemaError(ParquetError):
    pass


MAGIC = b"PAR1"
BOOLEAN, INT32, INT64, INT96, FLOAT, DOUBLE, BYTE_ARRAY, FIXED = range(8)
REPEATED = 2

EPOCH = datetime(1970, 1, 1)
EPOCH_DATE = date(1970, 1, 1)
JULIAN_EPOCH = 2440588


# ---------------------------------------------------------------------------
# Thrift compact protocol
# ---------------------------------------------------------------------------

class _Thrift:
    __slots__ = ("buf", "pos")

    def __init__(self, buf, pos=0):
        self.buf = buf
        self.pos = pos

    def byte(self):
        b = self.buf[self.pos]
        self.pos += 1
        return b

    def varint(self):
        shift = 0
        result = 0
        while True:
            b = self.buf[self.pos]
            self.pos += 1
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7

    def zigzag(self):
        n = self.varint()
        return (n >> 1) ^ -(n & 1)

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
            n = self.varint()
            v = bytes(self.buf[self.pos:self.pos + n])
            if len(v) != n:
                raise IndexError
            self.pos += n
            return v
        if t in (9, 10):
            h = self.byte()
            size = h >> 4
            et = h & 0x0F
            if size == 15:
                size = self.varint()
            if et in (1, 2):
                return [self.byte() == 1 for _ in range(size)]
            return [self.value(et) for _ in range(size)]
        if t == 11:
            size = self.varint()
            if size == 0:
                return {}
            kv = self.byte()
            kt, vt = kv >> 4, kv & 0x0F
            return {self.value(kt): self.value(vt) for _ in range(size)}
        if t == 12:
            return self.struct()
        raise ParquetError(f"bad thrift type {t}")

    def struct(self):
        out = {}
        last = 0
        while True:
            b = self.byte()
            if b == 0:
                return out
            delta = b >> 4
            t = b & 0x0F
            fid = last + delta if delta else self.zigzag()
            last = fid
            out[fid] = self.value(t)


# ---------------------------------------------------------------------------
# Decoding helpers
# ---------------------------------------------------------------------------

def _rle_hybrid(buf, pos, end, width, count):
    """Decode RLE/bit-packed hybrid values from buf[pos:end]."""
    out = []
    nbytes = (width + 7) // 8
    mask = (1 << width) - 1
    while len(out) < count and pos < end:
        header = 0
        shift = 0
        while True:
            b = buf[pos]
            pos += 1
            header |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        if header & 1:
            groups = header >> 1
            nb = groups * width
            chunk = int.from_bytes(buf[pos:pos + nb], "little")
            pos += nb
            if width:
                for i in range(groups * 8):
                    out.append((chunk >> (i * width)) & mask)
            else:
                out.extend([0] * (groups * 8))
        else:
            run = header >> 1
            v = int.from_bytes(buf[pos:pos + nbytes], "little") if nbytes else 0
            pos += nbytes
            out.extend([v] * run)
    if len(out) < count:
        out.extend([0] * (count - len(out)))
    return out[:count]


def _plain(buf, pos, ptype, n, type_length):
    if ptype == INT32:
        return list(struct.unpack_from(f"<{n}i", buf, pos))
    if ptype == INT64:
        return list(struct.unpack_from(f"<{n}q", buf, pos))
    if ptype == DOUBLE:
        return list(struct.unpack_from(f"<{n}d", buf, pos))
    if ptype == FLOAT:
        return list(struct.unpack_from(f"<{n}f", buf, pos))
    if ptype == BOOLEAN:
        out = []
        for i in range(n):
            out.append(bool((buf[pos + (i >> 3)] >> (i & 7)) & 1))
        return out
    if ptype == BYTE_ARRAY:
        out = []
        for _ in range(n):
            ln = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
            out.append(bytes(buf[pos:pos + ln]))
            pos += ln
        return out
    if ptype == FIXED:
        out = []
        for _ in range(n):
            out.append(bytes(buf[pos:pos + type_length]))
            pos += type_length
        return out
    if ptype == INT96:
        out = []
        for _ in range(n):
            nanos, day = struct.unpack_from("<qi", buf, pos)
            pos += 12
            out.append((nanos, day))
        return out
    raise ParquetError(f"unsupported physical type {ptype}")


def snappy_decompress(data):
    pos = 0
    length = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        length |= (b & 0x7F) << shift
        if not b & 0x80:
            break
        shift += 7
    out = bytearray()
    n = len(data)
    while pos < n:
        tag = data[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                extra = ln - 59
                ln = int.from_bytes(data[pos:pos + extra], "little")
                pos += extra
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
        if off == 0 or off > len(out):
            raise ParquetError("corrupt snappy data")
        start = len(out) - off
        if off >= ln:
            out += out[start:start + ln]
        else:
            for i in range(ln):
                out.append(out[start + i])
    if len(out) != length:
        raise ParquetError("corrupt snappy data")
    return bytes(out)


def _decompress(codec, data, size):
    if codec == 0:
        return data
    if codec == 1:
        return snappy_decompress(data)
    if codec == 2:
        return zlib.decompress(data, 47)
    raise ParquetError(f"unsupported parquet compression codec {codec}")


# ---------------------------------------------------------------------------
# Logical types
# ---------------------------------------------------------------------------

class Column:
    def __init__(self, el):
        self.name = el[4].decode("utf-8")
        self.ptype = el.get(1)
        self.type_length = el.get(2, 0)
        self.optional = el.get(3, 0) != 0
        # Overridden by ParquetFile for nested schemas.
        self.max_def = 1 if self.optional else 0
        self.max_rep = 1 if el.get(3, 0) == REPEATED else 0
        self.path = (self.name,)
        self.converted = el.get(6)
        self.scale = el.get(7, 0)
        logical = el.get(10) or {}
        self.kind, self.convert = self._resolve(logical)

    def _resolve(self, lt):
        p, c = self.ptype, self.converted
        if 5 in lt or c == 5:  # DECIMAL
            scale = lt.get(5, {}).get(1, self.scale) if 5 in lt else self.scale
            if p in (INT32, INT64):
                return "float", lambda v: Decimal(v).scaleb(-scale)
            return "float", lambda v: Decimal(int.from_bytes(v, "big", signed=True)).scaleb(-scale)
        if 6 in lt or c == 6:
            return "date", lambda v: EPOCH_DATE + timedelta(days=v)
        if 8 in lt or c in (9, 10):
            unit = 1 if c == 9 else 2
            if 8 in lt:
                u = lt[8].get(2, {})
                unit = 1 if 1 in u else (3 if 3 in u else 2)
            if unit == 1:
                return "timestamp", lambda v: EPOCH + timedelta(milliseconds=v)
            if unit == 2:
                return "timestamp", lambda v: EPOCH + timedelta(microseconds=v)
            return "timestamp", lambda v: EPOCH + timedelta(microseconds=v // 1000)
        if p == INT96:
            return "timestamp", lambda v: (EPOCH + timedelta(days=v[1] - JULIAN_EPOCH,
                                                              microseconds=v[0] // 1000))
        if p == BOOLEAN:
            return "bool", None
        if p in (INT32, INT64):
            return "int", None
        if p in (FLOAT, DOUBLE):
            return "float", None
        if p in (BYTE_ARRAY, FIXED):
            return "string", lambda v: v.decode("utf-8", "replace")
        raise ParquetError(f"unsupported physical type {p}")


class _Node:
    __slots__ = ("name", "rep", "path", "d", "r", "children", "leaves", "leaf", "annot")

    def __init__(self, el, path, d, r):
        self.name = el[4].decode("utf-8")
        self.rep = el.get(3, 0)
        self.path = path + (self.name,)
        self.d = d + (1 if self.rep != 0 else 0)
        self.r = r + (1 if self.rep == REPEATED else 0)
        self.children = None
        self.leaves = []
        self.leaf = None
        conv = el.get(6)
        lt = el.get(10) or {}
        if conv == 3 or 3 in lt:
            self.annot = "list"
        elif conv in (1, 2) or 2 in lt:
            self.annot = "map"
        else:
            self.annot = None


def _group_rows(gen):
    """Group a (rep, def, value) stream into per-row lists."""
    cur = None
    for t in gen:
        if t[0] == 0:
            if cur is not None:
                yield cur
            cur = [t]
        else:
            if cur is None:
                raise ParquetError("corrupt repetition levels")
            cur.append(t)
    if cur is not None:
        yield cur


def _value(node, t):
    """Assemble node's value from {leaf_index: triples} of one parent instance."""
    ref = t[node.leaves[0]]
    if node.rep == REPEATED:
        if ref[0][1] < node.d:
            return []
        parts = {}
        for i in node.leaves:
            groups = parts[i] = []
            for trip in t[i]:
                if not groups or trip[0] == node.r:
                    groups.append([trip])
                else:
                    groups[-1].append(trip)
        n = len(parts[node.leaves[0]])
        return [_instance(node, {i: parts[i][k] for i in node.leaves}) for k in range(n)]
    if ref[0][1] < node.d:
        return None
    return _instance(node, t)


def _instance(node, t):
    if node.children is None:
        return t[node.leaf][0][2]
    out = {c.name: _value(c, t) for c in node.children}
    if node.annot is None or len(node.children) != 1:
        return out
    rc = node.children[0]
    items = out[rc.name]
    if rc.rep != REPEATED:
        return out
    if node.annot == "list":
        if rc.children is not None and len(rc.children) == 1:
            key = rc.children[0].name
            return [None if x is None else x[key] for x in items]
        return items
    if rc.children is None:
        return out
    kname = rc.children[0].name
    vname = rc.children[1].name if len(rc.children) > 1 else None
    res = {}
    for x in items:
        if x is None or x.get(kname) is None:
            continue
        k = x[kname]
        if isinstance(k, bytes):
            k = k.decode("utf-8", "replace")
        res[str(k)] = x.get(vname) if vname else None
    return res


class ParquetFile:
    def __init__(self, path, allow_nested=False):
        self.path = path
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            if size < 12:
                raise ParquetError("file too small to be parquet")
            fh.seek(0)
            if fh.read(4) != MAGIC:
                raise ParquetError("missing parquet magic bytes")
            fh.seek(size - 8)
            tail = fh.read(8)
            if tail[4:] != MAGIC:
                raise ParquetError("missing parquet footer magic")
            flen = struct.unpack("<I", tail[:4])[0]
            if flen > size - 12:
                raise ParquetError("corrupt parquet footer")
            fh.seek(size - 8 - flen)
            footer = fh.read(flen)
        try:
            meta = _Thrift(footer).struct()
        except (IndexError, struct.error) as e:
            raise ParquetError(f"corrupt parquet footer: {e}")
        schema = meta.get(2) or []
        if not schema:
            raise ParquetError("parquet file has no schema")
        root = schema[0]
        pos = [1]
        self.top = []
        self.columns = []
        for _ in range(root.get(5, 0)):
            self.top.append(self._parse_node(schema, pos, (), 0, 0))
        if pos[0] != len(schema):
            raise ParquetError("corrupt parquet schema")
        nested = [n for n in self.top if n.children is not None or n.rep == REPEATED]
        self.nested = bool(nested)
        if nested and not allow_nested:
            raise NestedSchemaError(f"nested field {nested[0].name!r} is not supported")
        self.row_groups = meta.get(4) or []

    def _parse_node(self, schema, pos, path, d, r):
        if pos[0] >= len(schema):
            raise ParquetError("corrupt parquet schema")
        el = schema[pos[0]]
        pos[0] += 1
        node = _Node(el, path, d, r)
        nch = el.get(5)
        if nch:
            node.children = [self._parse_node(schema, pos, node.path, node.d, node.r)
                             for _ in range(nch)]
            node.leaves = [i for c in node.children for i in c.leaves]
        else:
            if el.get(1) is None:
                raise ParquetError(f"parquet field {node.name!r} has no type")
            col = Column(el)
            col.max_def, col.max_rep, col.path = node.d, node.r, node.path
            node.leaves = [len(self.columns)]
            node.leaf = len(self.columns)
            self.columns.append(col)
        return node

    @property
    def names(self):
        return [n.name for n in self.top]

    def iter_rows(self):
        """Yield one tuple per row, aligned to self.top (top-level fields)."""
        with open(self.path, "rb") as fh:
            for rg in self.row_groups:
                nrows = rg.get(3, 0)
                chunks = rg.get(1) or []
                if len(chunks) != len(self.columns):
                    raise ParquetError("row group column count mismatch")
                gens = [self._column_values(fh, col, ch.get(3) or {}, nrows, self.nested)
                        for col, ch in zip(self.columns, chunks)]
                if not gens:
                    continue
                if not self.nested:
                    yield from zip(*gens)
                    continue
                for leaf_rows in zip(*[_group_rows(g) for g in gens]):
                    t = dict(enumerate(leaf_rows))
                    yield tuple(_value(n, t) for n in self.top)

    def _column_values(self, fh, col, md, nrows, levels=False):
        codec = md.get(4, 0)
        total = md.get(5, nrows)
        start = md.get(9)
        dict_off = md.get(11)
        if dict_off is not None and dict_off > 0 and (start is None or dict_off < start):
            start = dict_off
        if start is None:
            raise ParquetError("column chunk without data page offset")
        pos = start
        end = start + md.get(7, 0)
        dictionary = None
        produced = 0
        conv = col.convert
        while produced < total:
            if pos >= end:
                raise ParquetError("truncated parquet column chunk")
            header, hlen = self._read_header(fh, pos)
            pos += hlen
            csize = header.get(3, 0)
            fh.seek(pos)
            raw = fh.read(csize)
            pos += csize
            ptype_ = header.get(1)
            usize = header.get(2, 0)
            if ptype_ == 2:  # dictionary page
                data = _decompress(codec, raw, usize)
                n = (header.get(7) or {}).get(1, 0)
                vals = _plain(data, 0, col.ptype, n, col.type_length)
                dictionary = [conv(v) for v in vals] if conv else vals
                continue
            if ptype_ == 0:
                dph = header.get(5) or {}
                n = dph.get(1, 0)
                enc = dph.get(2, 0)
                data = _decompress(codec, raw, usize)
                p = 0
                reps = None
                if col.max_rep:
                    ln = struct.unpack_from("<I", data, p)[0]
                    reps = _rle_hybrid(data, p + 4, p + 4 + ln, col.max_rep.bit_length(), n)
                    p += 4 + ln
                if col.max_def:
                    ln = struct.unpack_from("<I", data, p)[0]
                    defs = _rle_hybrid(data, p + 4, p + 4 + ln, col.max_def.bit_length(), n)
                    p += 4 + ln
                else:
                    defs = None
            elif ptype_ == 3:
                dph = header.get(8) or {}
                n = dph.get(1, 0)
                enc = dph.get(4, 0)
                dlen = dph.get(5, 0)
                rlen = dph.get(6, 0)
                levels = raw[:rlen + dlen]
                body = raw[rlen + dlen:]
                if dph.get(7, True):
                    body = _decompress(codec, body, usize - rlen - dlen)
                reps = (_rle_hybrid(levels, 0, rlen, col.max_rep.bit_length(), n)
                        if col.max_rep else None)
                defs = (_rle_hybrid(levels, rlen, rlen + dlen, col.max_def.bit_length(), n)
                        if col.max_def else None)
                data = body
                p = 0
            else:
                continue
            md_ = col.max_def
            nvals = n if defs is None else sum(1 for d in defs if d == md_)
            if enc == 0:
                vals = _plain(data, p, col.ptype, nvals, col.type_length)
                if conv:
                    vals = [conv(v) for v in vals]
            elif enc in (2, 8):
                if dictionary is None:
                    raise ParquetError("dictionary-encoded page without dictionary")
                width = data[p]
                idx = _rle_hybrid(data, p + 1, len(data), width, nvals)
                vals = [dictionary[i] for i in idx]
            elif enc == 3 and col.ptype == BOOLEAN:
                ln = struct.unpack_from("<I", data, p)[0]
                vals = [bool(v) for v in _rle_hybrid(data, p + 4, p + 4 + ln, 1, nvals)]
            else:
                raise ParquetError(f"unsupported parquet encoding {enc}")
            if levels:
                it = iter(vals)
                for i in range(n):
                    d = md_ if defs is None else defs[i]
                    yield (reps[i] if reps else 0, d, next(it) if d == md_ else None)
            elif defs is None:
                yield from vals
            else:
                it = iter(vals)
                for d in defs:
                    yield next(it) if d == md_ else None
            produced += n

    @staticmethod
    def _read_header(fh, pos):
        size = 4096
        while True:
            fh.seek(pos)
            buf = fh.read(size)
            try:
                t = _Thrift(buf)
                h = t.struct()
                return h, t.pos
            except (IndexError, struct.error):
                if len(buf) < size:
                    raise ParquetError("truncated parquet page header")
                size *= 4
