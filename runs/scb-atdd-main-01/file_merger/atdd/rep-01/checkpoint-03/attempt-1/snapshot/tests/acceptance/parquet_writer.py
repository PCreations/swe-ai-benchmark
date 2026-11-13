"""Minimal pure-Python Parquet writer used to build test fixtures.

Supports flat and (for negative tests) nested group schemas, PLAIN encoding,
no compression, data page v1, optional/required leaf columns and multiple
row groups. Physical types: BOOLEAN, INT32, INT64, DOUBLE, BYTE_ARRAY.
"""
import struct

# Physical types
BOOLEAN, INT32, INT64, DOUBLE, BYTE_ARRAY = 0, 1, 2, 5, 6
# Converted types
UTF8, DATE, TIMESTAMP_MILLIS = 0, 6, 9
REQUIRED, OPTIONAL = 0, 1

# Thrift compact type codes
_T_BOOL_TRUE, _T_BOOL_FALSE, _T_I32, _T_I64, _T_BIN, _T_LIST, _T_STRUCT = 1, 2, 5, 6, 8, 9, 12


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _zz(n):
    return (n << 1) ^ (n >> 63)


def _value(ttype, val):
    if ttype in (_T_I32, _T_I64):
        return _varint(_zz(val))
    if ttype == _T_BIN:
        if isinstance(val, str):
            val = val.encode("utf-8")
        return _varint(len(val)) + val
    if ttype == _T_STRUCT:
        return _struct(val)
    if ttype == _T_LIST:
        etype, items = val
        n = len(items)
        head = bytes([(n << 4) | etype]) if n < 15 else bytes([0xF0 | etype]) + _varint(n)
        return head + b"".join(_value(etype, it) for it in items)
    raise ValueError(ttype)


def _struct(fields):
    out = bytearray()
    last = 0
    for fid, ttype, val in fields:
        if val is None:
            continue
        code = ttype
        if ttype == "bool":
            code = _T_BOOL_TRUE if val else _T_BOOL_FALSE
        delta = fid - last
        if 0 < delta <= 15:
            out.append((delta << 4) | code)
        else:
            out.append(code)
            out += _varint(_zz(fid))
        last = fid
        if ttype != "bool":
            out += _value(ttype, val)
    out.append(0)
    return bytes(out)


def _rle_levels(levels, max_level):
    width = max(1, max_level.bit_length())
    nbytes = (width + 7) // 8
    out = bytearray()
    i = 0
    while i < len(levels):
        j = i
        while j < len(levels) and levels[j] == levels[i]:
            j += 1
        out += _varint((j - i) << 1)
        out += levels[i].to_bytes(nbytes, "little")
        i = j
    return struct.pack("<I", len(out)) + bytes(out)


def _plain(ptype, values):
    if ptype == BOOLEAN:
        out = bytearray((len(values) + 7) // 8)
        for i, v in enumerate(values):
            if v:
                out[i // 8] |= 1 << (i % 8)
        return bytes(out)
    if ptype == INT32:
        return b"".join(struct.pack("<i", v) for v in values)
    if ptype == INT64:
        return b"".join(struct.pack("<q", v) for v in values)
    if ptype == DOUBLE:
        return b"".join(struct.pack("<d", v) for v in values)
    if ptype == BYTE_ARRAY:
        parts = []
        for v in values:
            b = v.encode("utf-8") if isinstance(v, str) else v
            parts.append(struct.pack("<I", len(b)) + b)
        return b"".join(parts)
    raise ValueError(ptype)


def _leaves(fields, path=(), max_def=0):
    """Yield (path, ptype, max_def) for leaf columns."""
    for f in fields:
        d = max_def + (1 if f.get("repetition", OPTIONAL) == OPTIONAL else 0)
        if "children" in f:
            yield from _leaves(f["children"], path + (f["name"],), d)
        else:
            yield path + (f["name"],), f["type"], d


def _schema_elements(fields):
    out = []
    for f in fields:
        rep = f.get("repetition", OPTIONAL)
        if "children" in f:
            out.append([(3, _T_I32, rep), (4, _T_BIN, f["name"]),
                        (5, _T_I32, len(f["children"]))])
            out.extend(_schema_elements(f["children"]))
        else:
            out.append([(1, _T_I32, f["type"]), (3, _T_I32, rep), (4, _T_BIN, f["name"]),
                        (6, _T_I32, f.get("converted"))])
    return out


def _lookup(row, path):
    """Return (def_level_reached, value) walking nested dicts along path."""
    cur = row
    level = 0
    for name in path:
        if not isinstance(cur, dict) or cur.get(name) is None:
            return level, None
        cur = cur[name]
        level += 1
    return level, cur


def write_parquet(path, fields, row_groups):
    """fields: list of dicts {name, type, converted?, repetition?, children?}.

    row_groups: list of lists of row dicts (nested dicts for group fields).
    Every field level is OPTIONAL unless repetition=REQUIRED is given; this
    writer assumes all levels are OPTIONAL when computing definition levels.
    """
    leaves = list(_leaves(fields))
    buf = bytearray(b"PAR1")
    rg_meta = []
    total_rows = 0
    for rows in row_groups:
        chunks = []
        rg_bytes = 0
        for lpath, ptype, max_def in leaves:
            levels = []
            vals = []
            for r in rows:
                lvl, v = _lookup(r, lpath)
                levels.append(lvl)
                if lvl == max_def:
                    vals.append(v)
            body = b""
            if max_def > 0:
                body += _rle_levels(levels, max_def)
            body += _plain(ptype, vals)
            header = _struct([
                (1, _T_I32, 0),  # DATA_PAGE
                (2, _T_I32, len(body)),
                (3, _T_I32, len(body)),
                (5, _T_STRUCT, [
                    (1, _T_I32, len(rows)),
                    (2, _T_I32, 0),  # PLAIN
                    (3, _T_I32, 3),  # RLE
                    (4, _T_I32, 3),  # RLE
                ]),
            ])
            offset = len(buf)
            buf += header + body
            size = len(header) + len(body)
            rg_bytes += size
            meta = [
                (1, _T_I32, ptype),
                (2, _T_LIST, (_T_I32, [0, 3])),
                (3, _T_LIST, (_T_BIN, list(lpath))),
                (4, _T_I32, 0),  # UNCOMPRESSED
                (5, _T_I64, len(rows)),
                (6, _T_I64, size),
                (7, _T_I64, size),
                (9, _T_I64, offset),
            ]
            chunks.append([(2, _T_I64, offset), (3, _T_STRUCT, meta)])
        rg_meta.append([
            (1, _T_LIST, (_T_STRUCT, chunks)),
            (2, _T_I64, rg_bytes),
            (3, _T_I64, len(rows)),
        ])
        total_rows += len(rows)
    schema = [[(4, _T_BIN, "schema"), (5, _T_I32, len(fields))]] + _schema_elements(fields)
    footer = _struct([
        (1, _T_I32, 1),
        (2, _T_LIST, (_T_STRUCT, schema)),
        (3, _T_I64, total_rows),
        (4, _T_LIST, (_T_STRUCT, rg_meta)),
        (6, _T_BIN, "acceptance-test-writer"),
    ])
    buf += footer + struct.pack("<I", len(footer)) + b"PAR1"
    with open(path, "wb") as fh:
        fh.write(bytes(buf))
    return path
