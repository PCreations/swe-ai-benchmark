"""Minimal pure-Python Parquet reader (flat schemas).

Supports the encodings/codecs produced by common writers (pyarrow, pandas,
DuckDB, Spark): PLAIN, dictionary, RLE/bit-packed, DELTA_* and
BYTE_STREAM_SPLIT encodings; UNCOMPRESSED, SNAPPY, GZIP codecs (plus ZSTD,
BROTLI, LZ4 when the optional Python modules are installed).

Raises ParquetUnsupported for anything it cannot decode, so callers can fall
back to another implementation.
"""

import datetime
import struct
import zlib
from decimal import Decimal


class ParquetUnsupported(Exception):
    pass


class ParquetError(Exception):
    pass


# --------------------------------------------------------------------------
# Thrift compact protocol
# --------------------------------------------------------------------------

class _Thrift:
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
            out = {}
            for _ in range(size):
                k = self.value(kt)
                out[k] = self.value(vt)
            return out
        if t == 12:
            return self.struct()
        raise ParquetError("Bad thrift type %d" % t)

    def struct(self):
        out = {}
        fid = 0
        while True:
            h = self.byte()
            if h == 0:
                return out
            t = h & 0x0F
            delta = h >> 4
            if delta:
                fid += delta
            else:
                fid = self.zigzag()
            out[fid] = self.value(t)


# --------------------------------------------------------------------------
# Codecs
# --------------------------------------------------------------------------

def _snappy_decompress(src):
    pos = 0
    length = 0
    shift = 0
    while True:
        b = src[pos]
        pos += 1
        length |= (b & 0x7F) << shift
        if not b & 0x80:
            break
        shift += 7
    out = bytearray()
    n = len(src)
    while pos < n:
        tag = src[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            ln = tag >> 2
            if ln >= 60:
                nb = ln - 59
                ln = int.from_bytes(src[pos:pos + nb], "little")
                pos += nb
            ln += 1
            out += src[pos:pos + ln]
            pos += ln
            continue
        if kind == 1:
            ln = ((tag >> 2) & 7) + 4
            off = ((tag >> 5) << 8) | src[pos]
            pos += 1
        elif kind == 2:
            ln = (tag >> 2) + 1
            off = src[pos] | (src[pos + 1] << 8)
            pos += 2
        else:
            ln = (tag >> 2) + 1
            off = int.from_bytes(src[pos:pos + 4], "little")
            pos += 4
        if off == 0 or off > len(out):
            raise ParquetError("Corrupt snappy data")
        start = len(out) - off
        if off >= ln:
            out += out[start:start + ln]
        else:
            for k in range(ln):
                out.append(out[start + k])
    if len(out) != length:
        raise ParquetError("Corrupt snappy data")
    return bytes(out)


def _decompress(codec, data, uncompressed_size):
    if codec == 0:
        return data
    if codec == 1:
        return _snappy_decompress(data)
    if codec == 2:
        return zlib.decompress(data, 47)
    if codec == 6:
        try:
            import zstandard
        except ImportError:
            raise ParquetUnsupported("zstd codec")
        return zstandard.ZstdDecompressor().decompress(
            data, max_output_size=max(uncompressed_size, 1))
    if codec == 4:
        try:
            import brotli
        except ImportError:
            raise ParquetUnsupported("brotli codec")
        return brotli.decompress(data)
    if codec == 7:
        try:
            import lz4.block
        except ImportError:
            raise ParquetUnsupported("lz4 codec")
        return lz4.block.decompress(data, uncompressed_size=uncompressed_size)
    raise ParquetUnsupported("codec %d" % codec)


# --------------------------------------------------------------------------
# Encodings
# --------------------------------------------------------------------------

def _uleb(buf, pos):
    shift = 0
    result = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _rle_hybrid(buf, pos, end, bit_width, count):
    """Decode RLE/bit-packed hybrid values from buf[pos:end]."""
    out = []
    if bit_width == 0:
        return [0] * count
    byte_w = (bit_width + 7) // 8
    mask = (1 << bit_width) - 1
    while len(out) < count and pos < end:
        header, pos = _uleb(buf, pos)
        if header & 1:
            groups = header >> 1
            nbytes = groups * bit_width
            chunk = int.from_bytes(buf[pos:pos + nbytes], "little")
            pos += nbytes
            for k in range(groups * 8):
                out.append((chunk >> (k * bit_width)) & mask)
        else:
            run = header >> 1
            v = int.from_bytes(buf[pos:pos + byte_w], "little")
            pos += byte_w
            out.extend([v] * run)
    if len(out) < count:
        raise ParquetError("Not enough RLE values")
    return out[:count]


def _delta_binary(buf, pos, signed_bits=64):
    block_size, pos = _uleb(buf, pos)
    mini_count, pos = _uleb(buf, pos)
    total, pos = _uleb(buf, pos)
    z, pos = _uleb(buf, pos)
    first = (z >> 1) ^ -(z & 1)
    out = [first] if total else []
    if total <= 1:
        return out, pos
    per_mini = block_size // mini_count
    last = first
    while len(out) < total:
        z, pos = _uleb(buf, pos)
        min_delta = (z >> 1) ^ -(z & 1)
        widths = buf[pos:pos + mini_count]
        pos += mini_count
        for w in widths:
            if len(out) >= total:
                # remaining miniblocks may be absent
                break
            nbytes = per_mini * w // 8
            chunk = int.from_bytes(buf[pos:pos + nbytes], "little")
            pos += nbytes
            mask = (1 << w) - 1
            for k in range(per_mini):
                if len(out) >= total:
                    break
                d = (chunk >> (k * w)) & mask if w else 0
                last = last + min_delta + d
                out.append(last)
    lim = 1 << signed_bits
    half = lim >> 1
    out = [((v + half) % lim) - half for v in out]
    return out, pos


def _plain(buf, ptype, count, type_length, pos=0):
    if ptype == 0:
        out = []
        for k in range(count):
            out.append(bool((buf[pos + (k >> 3)] >> (k & 7)) & 1))
        return out, pos + (count + 7) // 8
    if ptype == 1:
        return list(struct.unpack_from("<%di" % count, buf, pos)), pos + 4 * count
    if ptype == 2:
        return list(struct.unpack_from("<%dq" % count, buf, pos)), pos + 8 * count
    if ptype == 4:
        return list(struct.unpack_from("<%df" % count, buf, pos)), pos + 4 * count
    if ptype == 5:
        return list(struct.unpack_from("<%dd" % count, buf, pos)), pos + 8 * count
    if ptype == 3:
        out = []
        for _ in range(count):
            nanos, jday = struct.unpack_from("<qi", buf, pos)
            pos += 12
            out.append(("INT96", jday, nanos))
        return out, pos
    if ptype == 6:
        out = []
        for _ in range(count):
            n = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
            out.append(bytes(buf[pos:pos + n]))
            pos += n
        return out, pos
    if ptype == 7:
        out = []
        for _ in range(count):
            out.append(bytes(buf[pos:pos + type_length]))
            pos += type_length
        return out, pos
    raise ParquetUnsupported("physical type %d" % ptype)


def _decode_values(buf, pos, end, encoding, ptype, count, type_length, dictionary):
    if count == 0:
        return []
    if encoding == 0:
        return _plain(buf, ptype, count, type_length, pos)[0]
    if encoding in (2, 8):
        if dictionary is None:
            raise ParquetError("Missing dictionary page")
        bw = buf[pos]
        idx = _rle_hybrid(buf, pos + 1, end, bw, count)
        return [dictionary[i] for i in idx]
    if encoding == 3 and ptype == 0:
        # RLE booleans (data page v2): 4-byte length prefix
        ln = struct.unpack_from("<i", buf, pos)[0]
        return [bool(v) for v in _rle_hybrid(buf, pos + 4, pos + 4 + ln, 1, count)]
    if encoding == 5 and ptype in (1, 2):
        vals = _delta_binary(buf, pos, 32 if ptype == 1 else 64)[0]
        return vals[:count]
    if encoding == 6 and ptype == 6:
        lens, p = _delta_binary(buf, pos)
        out = []
        for ln in lens[:count]:
            out.append(bytes(buf[p:p + ln]))
            p += ln
        return out
    if encoding == 7 and ptype in (6, 7):
        prefixes, p = _delta_binary(buf, pos)
        suffix_lens, p = _delta_binary(buf, p)
        out = []
        prev = b""
        for pre, ln in zip(prefixes[:count], suffix_lens[:count]):
            v = prev[:pre] + bytes(buf[p:p + ln])
            p += ln
            out.append(v)
            prev = v
        return out
    if encoding == 9 and ptype in (1, 2, 4, 5, 7):
        width = {1: 4, 2: 8, 4: 4, 5: 8}.get(ptype, type_length)
        raw = bytearray(count * width)
        for b in range(width):
            raw[b::width] = buf[pos + b * count:pos + (b + 1) * count]
        return _plain(bytes(raw), ptype, count, type_length)[0]
    raise ParquetUnsupported("encoding %d for type %d" % (encoding, ptype))


# --------------------------------------------------------------------------
# Logical type conversion
# --------------------------------------------------------------------------

_EPOCH = datetime.datetime(1970, 1, 1)
_EPOCH_DATE = datetime.date(1970, 1, 1)


def _make_converter(el):
    ptype = el.get(1)
    conv = el.get(6)
    logical = el.get(10) or {}
    scale = el.get(7) or 0

    is_string = (1 in logical or 4 in logical or 12 in logical
                 or conv in (0, 4, 19))
    if ptype in (6, 7) and 14 in logical:  # UUID
        def f(v):
            h = v.hex()
            return "%s-%s-%s-%s-%s" % (h[:8], h[8:12], h[12:16], h[16:20], h[20:])
        return f
    if 5 in logical or conv == 5:  # DECIMAL
        if 5 in logical:
            scale = logical[5].get(1, scale) or 0

        def f(v, scale=scale, ptype=ptype):
            if isinstance(v, bytes):
                v = int.from_bytes(v, "big", signed=True)
            return Decimal("%dE%d" % (v, -scale))
        return f
    if ptype in (6, 7) and is_string:
        return lambda v: v.decode("utf-8", errors="replace")
    if 6 in logical or conv == 6:  # DATE
        return lambda v: _EPOCH_DATE + datetime.timedelta(days=v)
    if 8 in logical or conv in (9, 10):  # TIMESTAMP
        if 8 in logical:
            unit = logical[8].get(2) or {}
            div = 1000 if 1 in unit else (10 ** 6 if 2 in unit else 10 ** 9)
            utc = bool(logical[8].get(1))
        else:
            div = 1000 if conv == 9 else 10 ** 6
            utc = True

        def f(v, div=div, utc=utc):
            secs, rem = divmod(v, div)
            micros = rem * 10 ** 6 // div
            dt = _EPOCH + datetime.timedelta(seconds=secs, microseconds=micros)
            if utc:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt
        return f
    if 7 in logical or conv in (7, 8):  # TIME
        if 7 in logical:
            unit = logical[7].get(2) or {}
            div = 1000 if 1 in unit else (10 ** 6 if 2 in unit else 10 ** 9)
        else:
            div = 1000 if conv == 7 else 10 ** 6

        def f(v, div=div):
            secs, rem = divmod(v, div)
            micros = rem * 10 ** 6 // div
            h, r = divmod(secs, 3600)
            m, s = divmod(r, 60)
            return datetime.time(h % 24, m, s, micros)
        return f
    if 10 in logical and ptype in (1, 2):  # INTEGER (unsigned handling)
        it = logical[10]
        bits = it.get(1, 64)
        signed = it.get(2, True)
        if not signed:
            mod = 1 << (32 if ptype == 1 else 64)
            return lambda v, mod=mod: v % mod if v < 0 else v
        return None
    if conv in (11, 12, 13, 14) and ptype in (1, 2):  # UINT_*
        mod = 1 << (32 if ptype == 1 else 64)
        return lambda v, mod=mod: v % mod if v < 0 else v
    if ptype == 3:
        def f(v):
            _, jday, nanos = v
            days = jday - 2440588
            return _EPOCH + datetime.timedelta(days=days, microseconds=nanos // 1000)
        return f
    return None


# --------------------------------------------------------------------------
# Reader
# --------------------------------------------------------------------------

def _read_column_chunk(data, cmeta, el, num_rows_hint):
    ptype = cmeta.get(1)
    codec = cmeta.get(4, 0)
    num_values = cmeta.get(5, 0)
    start = cmeta.get(9)
    dict_off = cmeta.get(11)
    if dict_off is not None and 0 < dict_off < start:
        start = dict_off
    type_length = el.get(2) or 0
    optional = el.get(3, 0) != 0
    max_def = 1 if optional else 0
    dictionary = None
    values = []
    pos = start
    got = 0
    while got < num_values:
        tr = _Thrift(data, pos)
        hdr = tr.struct()
        pos = tr.pos
        ptype_page = hdr.get(1)
        usize = hdr.get(2, 0)
        csize = hdr.get(3, 0)
        body = data[pos:pos + csize]
        pos += csize
        if ptype_page == 2:  # dictionary
            dh = hdr.get(7, {})
            raw = _decompress(codec, bytes(body), usize)
            dictionary = _plain(raw, ptype, dh.get(1, 0), type_length)[0]
            continue
        if ptype_page == 0:  # data page v1
            dh = hdr.get(5, {})
            n = dh.get(1, 0)
            enc = dh.get(2, 0)
            raw = _decompress(codec, bytes(body), usize)
            p = 0
            if max_def:
                ln = struct.unpack_from("<i", raw, p)[0]
                p += 4
                defs = _rle_hybrid(raw, p, p + ln, 1, n)
                p += ln
            else:
                defs = None
        elif ptype_page == 3:  # data page v2
            dh = hdr.get(8, {})
            n = dh.get(1, 0)
            enc = dh.get(4, 0)
            dl = dh.get(5, 0)
            rl = dh.get(6, 0)
            compressed = dh.get(7, True)
            levels = bytes(body[:dl + rl])
            rest = bytes(body[dl + rl:])
            if compressed and codec != 0:
                rest = _decompress(codec, rest, usize - dl - rl)
            if max_def:
                defs = _rle_hybrid(levels, rl, rl + dl, 1, n)
            else:
                defs = None
            raw = rest
            p = 0
        else:
            continue
        if defs is None:
            vals = _decode_values(raw, p, len(raw), enc, ptype, n, type_length, dictionary)
            values.extend(vals)
        else:
            present = sum(1 for d in defs if d == max_def)
            vals = _decode_values(raw, p, len(raw), enc, ptype, present, type_length, dictionary)
            it = iter(vals)
            values.extend(next(it) if d == max_def else None for d in defs)
        got += n
    return values


def read_parquet_bytes(data):
    """Return (header, columns) where columns is a list of python value lists."""
    if len(data) < 12 or data[:4] != b"PAR1" or data[-4:] != b"PAR1":
        raise ParquetError("Not a Parquet file")
    meta_len = struct.unpack_from("<i", data, len(data) - 8)[0]
    meta_start = len(data) - 8 - meta_len
    if meta_start < 4:
        raise ParquetError("Corrupt footer")
    meta = _Thrift(data, meta_start).struct()
    schema = meta.get(2) or []
    if not schema:
        raise ParquetError("Missing schema")
    root = schema[0]
    leaves = schema[1:]
    if (root.get(5) or 0) != len(leaves):
        raise ParquetUnsupported("nested schema")
    for el in leaves:
        if el.get(5):
            raise ParquetUnsupported("nested schema")
        if el.get(3, 0) == 2:
            raise ParquetUnsupported("repeated field")
    names = [el.get(4, b"").decode("utf-8") for el in leaves]
    convs = [_make_converter(el) for el in leaves]
    columns = [[] for _ in leaves]
    for rg in meta.get(4) or []:
        chunks = rg.get(1) or []
        if len(chunks) != len(leaves):
            raise ParquetError("Row group column mismatch")
        nrows = rg.get(3, 0)
        for ci, ch in enumerate(chunks):
            if ch.get(1):
                raise ParquetUnsupported("external column chunk")
            cm = ch.get(3)
            if cm is None:
                raise ParquetUnsupported("missing column metadata")
            vals = _read_column_chunk(data, cm, leaves[ci], nrows)
            if len(vals) != nrows:
                raise ParquetError("Column length mismatch")
            columns[ci].extend(vals)
    for ci, conv in enumerate(convs):
        if conv is not None:
            columns[ci] = [None if v is None else conv(v) for v in columns[ci]]
    return names, columns
