"""Dependency-free Parquet reader (flat / struct columns).

Supports:
  * data page v1 and v2, dictionary pages
  * encodings PLAIN, PLAIN_DICTIONARY, RLE_DICTIONARY, RLE (booleans),
    BIT_PACKED (levels), DELTA_BINARY_PACKED, DELTA_LENGTH_BYTE_ARRAY,
    DELTA_BYTE_ARRAY, BYTE_STREAM_SPLIT
  * codecs UNCOMPRESSED, SNAPPY, GZIP, LZ4_RAW (built in), ZSTD / BROTLI
    when the optional ``zstandard`` / ``brotli`` packages are importable
  * common logical types (strings, dates, timestamps, decimals, ints)

Repeated (list/map) columns are rendered as JSON text per row.
"""
import datetime
import gzip
import json
import math
import struct
import zlib
from decimal import Decimal


class ParquetError(Exception):
    pass


# ------------------------------------------------------------------ thrift compact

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
        v = self.buf[self.pos:self.pos + n]
        self.pos += n
        return bytes(v)

    def value(self, ctype):
        if ctype == 1:
            return True
        if ctype == 2:
            return False
        if ctype == 3:
            b = self.byte()
            return b - 256 if b > 127 else b
        if ctype in (4, 5, 6):
            return self.zigzag()
        if ctype == 7:
            v = struct.unpack_from("<d", self.buf, self.pos)[0]
            self.pos += 8
            return v
        if ctype == 8:
            return self.binary()
        if ctype in (9, 10):
            h = self.byte()
            n = h >> 4
            et = h & 0x0F
            if n == 15:
                n = self.varint()
            return [self.list_elem(et) for _ in range(n)]
        if ctype == 11:
            n = self.varint()
            if n == 0:
                return {}
            kv = self.byte()
            kt, vt = kv >> 4, kv & 0x0F
            out = {}
            for _ in range(n):
                k = self.value(kt)
                out[k if not isinstance(k, list) else tuple(k)] = self.value(vt)
            return out
        if ctype == 12:
            return self.struct()
        raise ParquetError(f"bad thrift type {ctype}")

    def list_elem(self, et):
        if et in (1, 2):  # booleans in lists are one byte each
            return self.byte() == 1
        return self.value(et)

    def struct(self):
        out = {}
        last = 0
        while True:
            h = self.byte()
            if h == 0:
                return out
            ctype = h & 0x0F
            delta = h >> 4
            fid = last + delta if delta else self.zigzag()
            last = fid
            out[fid] = self.value(ctype)


# ------------------------------------------------------------------ codecs

def _snappy(data):
    t = _Thrift(data)
    n = t.varint()
    out = bytearray()
    pos = t.pos
    L = len(data)
    while pos < L:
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
        _copy_back(out, off, ln)
    if len(out) != n:
        raise ParquetError("corrupt snappy data")
    return bytes(out)


def _copy_back(out, off, ln):
    if off <= 0 or off > len(out):
        raise ParquetError("corrupt compressed data")
    start = len(out) - off
    if off >= ln:
        out += out[start:start + ln]
    else:
        for i in range(ln):
            out.append(out[start + i])


def _lz4_block(data, size_hint=None):
    out = bytearray()
    pos = 0
    L = len(data)
    while pos < L:
        token = data[pos]
        pos += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = data[pos]
                pos += 1
                lit += b
                if b != 255:
                    break
        out += data[pos:pos + lit]
        pos += lit
        if pos >= L:
            break
        off = data[pos] | (data[pos + 1] << 8)
        pos += 2
        ml = token & 15
        if ml == 15:
            while True:
                b = data[pos]
                pos += 1
                ml += b
                if b != 255:
                    break
        _copy_back(out, off, ml + 4)
    return bytes(out)


def _decompress(codec, data, size):
    if codec == 0:
        return data
    if codec == 1:
        return _snappy(data)
    if codec == 2:
        try:
            return gzip.decompress(data)
        except OSError:
            return zlib.decompress(data)
    if codec == 7:
        return _lz4_block(data, size)
    if codec == 5:  # hadoop-framed lz4, fall back to raw block
        try:
            out = bytearray()
            pos = 0
            while pos < len(data):
                total = int.from_bytes(data[pos:pos + 4], "big")
                pos += 4
                produced = 0
                while produced < total:
                    clen = int.from_bytes(data[pos:pos + 4], "big")
                    pos += 4
                    chunk = _lz4_block(data[pos:pos + clen])
                    pos += clen
                    out += chunk
                    produced += len(chunk)
            if len(out) == size:
                return bytes(out)
        except Exception:
            pass
        return _lz4_block(data, size)
    if codec == 6:
        try:
            import zstandard  # type: ignore
            return zstandard.ZstdDecompressor().decompress(data, max_output_size=size)
        except ImportError:
            try:
                from compression import zstd  # type: ignore  (Python 3.14+)
                return zstd.decompress(data)
            except ImportError:
                raise ParquetError("ZSTD-compressed parquet requires the 'zstandard' package")
    if codec == 4:
        try:
            import brotli  # type: ignore
            return brotli.decompress(data)
        except ImportError:
            raise ParquetError("BROTLI-compressed parquet requires the 'brotli' package")
    raise ParquetError(f"unsupported parquet compression codec {codec}")


# ------------------------------------------------------------------ encodings

def _rle_hybrid(buf, pos, end, bit_width, count):
    """Decode RLE/bit-packed hybrid values from buf[pos:end]."""
    out = []
    if bit_width == 0:
        return [0] * count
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
            run = header >> 1
            v = int.from_bytes(buf[pos:pos + byte_w], "little")
            pos += byte_w
            out.extend([v] * run)
    if len(out) < count:
        out.extend([0] * (count - len(out)))
    return out[:count]


def _bit_packed_legacy(buf, pos, bit_width, count):
    out = []
    nbits = bit_width * count
    nbytes = (nbits + 7) // 8
    data = buf[pos:pos + nbytes]
    bitpos = 0
    for _ in range(count):
        v = 0
        for _b in range(bit_width):
            byte = data[bitpos >> 3]
            bit = (byte >> (7 - (bitpos & 7))) & 1
            v = (v << 1) | bit
            bitpos += 1
        out.append(v)
    return out, pos + nbytes


def _delta_binary(buf, pos):
    """Return (values, new_pos)."""
    t = _Thrift(buf, pos)
    block = t.varint()
    miniblocks = t.varint()
    total = t.varint()
    first = t.zigzag()
    pos = t.pos
    out = [first] if total else []
    per_mini = block // miniblocks if miniblocks else 0
    last = first
    while len(out) < total:
        t = _Thrift(buf, pos)
        min_delta = t.zigzag()
        pos = t.pos
        widths = list(buf[pos:pos + miniblocks])
        pos += miniblocks
        for w in widths:
            if len(out) >= total:
                # remaining miniblocks of this block are absent / padding
                pos += (per_mini * w) // 8
                continue
            nbytes = (per_mini * w) // 8
            chunk = int.from_bytes(buf[pos:pos + nbytes], "little")
            pos += nbytes
            mask = (1 << w) - 1
            for i in range(per_mini):
                if len(out) >= total:
                    break
                d = ((chunk >> (i * w)) & mask) if w else 0
                last = last + min_delta + d
                out.append(last)
    return out, pos


def _to_signed(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def _plain(ptype, buf, pos, end, count, type_length):
    out = []
    if ptype == 0:  # BOOLEAN bit-packed LSB first
        for i in range(count):
            out.append(bool((buf[pos + (i >> 3)] >> (i & 7)) & 1))
        return out
    if ptype == 1:
        return list(struct.unpack_from(f"<{count}i", buf, pos))
    if ptype == 2:
        return list(struct.unpack_from(f"<{count}q", buf, pos))
    if ptype == 3:
        res = []
        for i in range(count):
            nanos, jday = struct.unpack_from("<qi", buf, pos + 12 * i)
            res.append(("int96", jday, nanos))
        return res
    if ptype == 4:
        return list(struct.unpack_from(f"<{count}f", buf, pos))
    if ptype == 5:
        return list(struct.unpack_from(f"<{count}d", buf, pos))
    if ptype == 6:
        for _ in range(count):
            n = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
            out.append(bytes(buf[pos:pos + n]))
            pos += n
        return out
    if ptype == 7:
        for _ in range(count):
            out.append(bytes(buf[pos:pos + type_length]))
            pos += type_length
        return out
    raise ParquetError(f"unsupported physical type {ptype}")


def _decode_values(enc, ptype, buf, pos, end, count, type_length, dictionary):
    if count == 0:
        return []
    if enc in (2, 8):
        if dictionary is None:
            raise ParquetError("dictionary page missing")
        bw = buf[pos]
        idx = _rle_hybrid(buf, pos + 1, end, bw, count)
        return [dictionary[i] for i in idx]
    if enc == 0:
        return _plain(ptype, buf, pos, end, count, type_length)
    if enc == 3 and ptype == 0:
        pos += 4  # length prefix
        return [bool(v) for v in _rle_hybrid(buf, pos, end, 1, count)]
    if enc == 5:
        vals, _ = _delta_binary(buf, pos)
        bits = 32 if ptype == 1 else 64
        return [_to_signed(v, bits) for v in vals[:count]]
    if enc == 6:
        lengths, pos = _delta_binary(buf, pos)
        out = []
        for ln in lengths[:count]:
            out.append(bytes(buf[pos:pos + ln]))
            pos += ln
        return out
    if enc == 7:
        prefixes, pos = _delta_binary(buf, pos)
        suffix_lens, pos = _delta_binary(buf, pos)
        out = []
        prev = b""
        for p, s in zip(prefixes[:count], suffix_lens[:count]):
            v = prev[:p] + bytes(buf[pos:pos + s])
            pos += s
            out.append(v)
            prev = v
        return out
    if enc == 9:
        width = {1: 4, 2: 8, 4: 4, 5: 8}.get(ptype, type_length)
        raw = bytearray()
        n = count
        for i in range(n):
            for b in range(width):
                raw.append(buf[pos + b * n + i])
        return _plain(ptype, bytes(raw), 0, len(raw), n, type_length)
    raise ParquetError(f"unsupported parquet encoding {enc}")


# ------------------------------------------------------------------ schema / conversion

def _logical(el):
    """Return a normalized logical type description for a SchemaElement."""
    lt = el.get(10)
    conv = el.get(6)
    if isinstance(lt, dict) and lt:
        k = next(iter(lt))
        v = lt[k] if isinstance(lt[k], dict) else {}
        if k in (1, 4, 7, 11, 12):  # STRING, ENUM, JSON, BSON? (11=JSON? keep text)
            return ("string",)
        if k == 5:
            return ("decimal", v.get(1, el.get(7, 0) or 0))
        if k == 6:
            return ("date",)
        if k == 8:
            unit = v.get(2, {})
            return ("time", _unit(unit))
        if k == 9:
            unit = v.get(2, {})
            return ("timestamp", _unit(unit), v.get(1, False))
        if k == 10:
            return ("int", v.get(1, 64), v.get(2, True))
        if k == 14:
            return ("uuid",)
        if k == 15:
            return ("float16",)
    if conv is not None:
        if conv in (0, 16, 19):  # UTF8, ENUM, JSON
            return ("string",)
        if conv == 5:
            return ("decimal", el.get(7, 0) or 0)
        if conv == 6:
            return ("date",)
        if conv == 7:
            return ("time", "ms")
        if conv == 8:
            return ("time", "us")
        if conv == 9:
            return ("timestamp", "ms", True)
        if conv == 10:
            return ("timestamp", "us", True)
        if conv in (11, 12, 13, 14):
            return ("int", [8, 16, 32, 64][conv - 11], False)
        if conv in (15, 16, 17, 18):
            return ("int", [8, 16, 32, 64][conv - 15], True)
    return None


def _unit(u):
    if isinstance(u, dict):
        if 1 in u:
            return "ms"
        if 2 in u:
            return "us"
        if 3 in u:
            return "ns"
    return "us"


_EPOCH = datetime.datetime(1970, 1, 1)
_DIV = {"ms": 1000, "us": 1_000_000, "ns": 1_000_000_000}


def _fmt_ts(dt):
    if dt.microsecond:
        return dt.isoformat(sep=" ")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _convert(v, ptype, logical):
    if v is None:
        return None
    try:
        if ptype == 3:
            _tag, jday, nanos = v
            dt = datetime.datetime(1970, 1, 1) + datetime.timedelta(
                days=jday - 2440588, microseconds=nanos // 1000)
            return _fmt_ts(dt)
        kind = logical[0] if logical else None
        if kind == "decimal":
            if isinstance(v, bytes):
                v = int.from_bytes(v, "big", signed=True)
            return Decimal(v).scaleb(-logical[1])
        if kind == "date":
            return (datetime.date(1970, 1, 1) + datetime.timedelta(days=v)).isoformat()
        if kind == "timestamp":
            div = _DIV[logical[1]]
            dt = _EPOCH + datetime.timedelta(seconds=v // div,
                                             microseconds=(v % div) * 1_000_000 // div)
            return _fmt_ts(dt)
        if kind == "time":
            div = _DIV[logical[1]]
            secs, rem = divmod(v, div)
            h, m = divmod(secs, 3600)
            m, s = divmod(m, 60)
            t = datetime.time(h % 24, m, s, rem * 1_000_000 // div)
            return t.isoformat()
        if kind == "int" and not logical[2] and isinstance(v, int) and v < 0:
            return v + ((1 << 32) if ptype == 1 else (1 << 64))
        if kind == "uuid" and isinstance(v, bytes):
            h = v.hex()
            return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
        if kind == "float16" and isinstance(v, bytes):
            v = struct.unpack("<e", v)[0]
    except (OverflowError, ValueError, KeyError):
        return str(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return Decimal(repr(v))
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.hex()
    return v


class _Leaf:
    __slots__ = ("path", "ptype", "type_length", "logical", "max_def", "max_rep",
                 "top", "values")


def _build_schema(elements):
    """Return (top-level column names, list of leaves)."""
    leaves = []
    tops = []
    pos = [1]

    def walk(parent_path, max_def, max_rep, top):
        el = elements[pos[0]]
        pos[0] += 1
        name = el.get(4, b"").decode("utf-8", "replace")
        rep = el.get(3, 0)
        d = max_def + (1 if rep in (1, 2) else 0)
        r = max_rep + (1 if rep == 2 else 0)
        path = parent_path + [name]
        if top is None:
            top = name
            tops.append(name)
        nchild = el.get(5)
        if nchild:
            for _ in range(nchild):
                walk(path, d, r, top)
        else:
            lf = _Leaf()
            lf.path = path
            lf.ptype = el.get(1)
            lf.type_length = el.get(2, 0)
            lf.logical = _logical(el)
            lf.max_def = d
            lf.max_rep = r
            lf.top = top
            lf.values = []
            leaves.append(lf)

    root = elements[0]
    for _ in range(root.get(5, 0)):
        walk([], 0, 0, None)
    return tops, leaves


def _read_chunk(data, meta, leaf):
    codec = meta.get(4, 0)
    start = meta.get(11) if meta.get(11) else meta.get(9)
    if meta.get(11) is not None and meta.get(9) is not None:
        start = min(meta[11], meta[9])
    total = meta.get(5, 0)
    end = start + meta.get(7, len(data) - start)
    pos = start
    dictionary = None
    seen = 0
    defs_all, reps_all, vals_all = [], [], []
    while seen < total and pos < end:
        t = _Thrift(data, pos)
        ph = t.struct()
        pos = t.pos
        ptype_page = ph.get(1)
        csize = ph.get(3, 0)
        usize = ph.get(2, 0)
        raw = data[pos:pos + csize]
        pos += csize
        if ptype_page == 2:
            buf = _decompress(codec, bytes(raw), usize)
            dh = ph.get(7, {})
            dictionary = _plain(leaf.ptype, buf, 0, len(buf), dh.get(1, 0), leaf.type_length)
            continue
        if ptype_page == 0:
            buf = _decompress(codec, bytes(raw), usize)
            dh = ph.get(5, {})
            n = dh.get(1, 0)
            p = 0
            if leaf.max_rep > 0:
                ln = struct.unpack_from("<I", buf, p)[0]
                reps = _rle_hybrid(buf, p + 4, p + 4 + ln, leaf.max_rep.bit_length(), n)
                p += 4 + ln
            else:
                reps = [0] * n
            if leaf.max_def > 0:
                if dh.get(3, 3) == 4:
                    defs, p = _bit_packed_legacy(buf, p, leaf.max_def.bit_length(), n)
                else:
                    ln = struct.unpack_from("<I", buf, p)[0]
                    defs = _rle_hybrid(buf, p + 4, p + 4 + ln, leaf.max_def.bit_length(), n)
                    p += 4 + ln
            else:
                defs = [0] * n
            nvals = sum(1 for d in defs if d == leaf.max_def)
            vals = _decode_values(dh.get(2, 0), leaf.ptype, buf, p, len(buf), nvals,
                                  leaf.type_length, dictionary)
        elif ptype_page == 3:
            dh = ph.get(8, {})
            n = dh.get(1, 0)
            dlen = dh.get(5, 0)
            rlen = dh.get(6, 0)
            rawb = bytes(raw)
            reps = (_rle_hybrid(rawb, 0, rlen, leaf.max_rep.bit_length(), n)
                    if leaf.max_rep > 0 else [0] * n)
            defs = (_rle_hybrid(rawb, rlen, rlen + dlen, leaf.max_def.bit_length(), n)
                    if leaf.max_def > 0 else [0] * n)
            body = rawb[rlen + dlen:]
            if dh.get(7, True):
                body = _decompress(codec, body, usize - rlen - dlen)
            nvals = sum(1 for d in defs if d == leaf.max_def)
            vals = _decode_values(dh.get(4, 0), leaf.ptype, body, 0, len(body), nvals,
                                  leaf.type_length, dictionary)
        else:
            continue
        defs_all.extend(defs)
        reps_all.extend(reps)
        vals_all.extend(vals)
        seen += n
    return defs_all, reps_all, vals_all


def _assemble(leaf, defs, reps, vals):
    """Turn level streams into one python value per row."""
    it = iter(vals)
    if leaf.max_rep == 0:
        out = []
        md = leaf.max_def
        conv = _convert
        for d in defs:
            out.append(conv(next(it), leaf.ptype, leaf.logical) if d == md else None)
        return out
    # repeated: collect flat lists per row (approximation for nested lists)
    rows = []
    for d, r in zip(defs, reps):
        if r == 0:
            rows.append([] if d > 0 else None)
        if d == leaf.max_def:
            v = _convert(next(it), leaf.ptype, leaf.logical)
            if rows[-1] is None:
                rows[-1] = []
            rows[-1].append(v)
    return rows


def _jsonable(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() and "E" not in str(v) and "." not in str(v) else float(v)
    if isinstance(v, list):
        return [_jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    return v


def read_parquet(data):
    """Parse parquet bytes -> (header list, list of row tuples)."""
    if len(data) < 12 or data[:4] != b"PAR1" or data[-4:] != b"PAR1":
        raise ParquetError("not a parquet file")
    mlen = struct.unpack_from("<I", data, len(data) - 8)[0]
    mstart = len(data) - 8 - mlen
    if mstart < 4:
        raise ParquetError("corrupt parquet footer")
    meta = _Thrift(data, mstart).struct()
    elements = meta.get(2, [])
    if not elements:
        raise ParquetError("parquet file has no schema")
    tops, leaves = _build_schema(elements)
    columns = {lf_i: [] for lf_i in range(len(leaves))}
    for rg in meta.get(4, []):
        chunks = rg.get(1, [])
        nrows = rg.get(3, 0)
        for i, leaf in enumerate(leaves):
            if i >= len(chunks):
                columns[i].extend([None] * nrows)
                continue
            cm = chunks[i].get(3)
            if cm is None:
                raise ParquetError("external parquet column chunks are not supported")
            defs, reps, vals = _read_chunk(data, cm, leaf)
            columns[i].extend(_assemble(leaf, defs, reps, vals))
    nrows = meta.get(3, 0)
    if leaves:
        nrows = len(columns[0])

    # combine leaves into top-level columns
    header = [t for t in tops if not t.startswith("__index_level_")]
    by_top = {}
    for i, leaf in enumerate(leaves):
        by_top.setdefault(leaf.top, []).append(i)
    col_values = []
    for t in header:
        idxs = by_top.get(t, [])
        if len(idxs) == 1 and len(leaves[idxs[0]].path) == 1 and leaves[idxs[0]].max_rep == 0:
            col_values.append(columns[idxs[0]])
            continue
        vals = []
        for r in range(nrows):
            if len(idxs) == 1:
                v = columns[idxs[0]][r]
            else:
                obj = {}
                for i in idxs:
                    obj[".".join(leaves[i].path[1:])] = columns[i][r]
                v = None if all(x is None for x in obj.values()) else obj
            vals.append(None if v is None else json.dumps(_jsonable(v), default=str))
        col_values.append(vals)
    rows = list(zip(*col_values)) if col_values else []
    return header, rows
