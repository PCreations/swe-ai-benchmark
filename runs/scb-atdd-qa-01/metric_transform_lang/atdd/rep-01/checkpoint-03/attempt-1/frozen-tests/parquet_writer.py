"""Minimal, dependency-free Parquet writer used to build test fixtures.

Writes a single row group, one uncompressed PLAIN-encoded DATA_PAGE (v1) per
column; every column is OPTIONAL (nullable). Supported column kinds:

  ("int32", values)          INT32
  ("int64", values)          INT64
  ("float", values)          FLOAT
  ("double", values)         DOUBLE
  ("bool", values)           BOOLEAN
  ("string", values)         BYTE_ARRAY + STRING logical type
  ("ts", unit, utc, values)  INT64 + TIMESTAMP(unit in ms/us/ns, isAdjustedToUTC=utc)
                             values are integers in that unit since the epoch
"""
import struct

# ------------------------------------------------------------ thrift compact

T_TRUE, T_FALSE, T_I32, T_I64, T_BINARY, T_LIST, T_STRUCT = 1, 2, 5, 6, 8, 9, 12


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


def _zigzag(n):
    return (n << 1) ^ (n >> 63)


class _Struct:
    """fields: list of (field_id, type, value) in increasing id order."""

    def __init__(self, *fields):
        self.fields = [f for f in fields if f is not None]


class _List:
    def __init__(self, elem_type, items):
        self.elem_type = elem_type
        self.items = items


def _enc_value(t, v):
    if t in (T_I32, T_I64):
        return _varint(_zigzag(v))
    if t == T_BINARY:
        if isinstance(v, str):
            v = v.encode("utf-8")
        return _varint(len(v)) + v
    if t == T_STRUCT:
        return _enc_struct(v)
    if t == T_LIST:
        n = len(v.items)
        et = v.elem_type
        head = bytes([(n << 4) | et]) if n < 15 else bytes([0xF0 | et]) + _varint(n)
        body = b""
        for it in v.items:
            if et in (T_TRUE, T_FALSE):
                body += bytes([1 if it else 2])
            else:
                body += _enc_value(et, it)
        return head + body
    raise ValueError(t)


def _enc_struct(s):
    out = bytearray()
    last = 0
    for fid, t, v in s.fields:
        if t in (T_TRUE, T_FALSE):
            t = T_TRUE if v else T_FALSE
            payload = b""
        else:
            payload = _enc_value(t, v)
        delta = fid - last
        if 0 < delta <= 15:
            out.append((delta << 4) | t)
        else:
            out.append(t)
            out += _varint(_zigzag(fid))
        out += payload
        last = fid
    out.append(0)
    return bytes(out)


# ------------------------------------------------------------ parquet

BOOLEAN, INT32, INT64, FLOAT, DOUBLE, BYTE_ARRAY = 0, 1, 2, 4, 5, 6


def _phys(kind):
    return {"int32": INT32, "int64": INT64, "float": FLOAT, "double": DOUBLE,
            "bool": BOOLEAN, "string": BYTE_ARRAY, "ts": INT64}[kind]


def _plain(kind, values):
    if kind == "int32":
        return b"".join(struct.pack("<i", v) for v in values)
    if kind in ("int64", "ts"):
        return b"".join(struct.pack("<q", v) for v in values)
    if kind == "float":
        return b"".join(struct.pack("<f", v) for v in values)
    if kind == "double":
        return b"".join(struct.pack("<d", v) for v in values)
    if kind == "string":
        out = b""
        for v in values:
            b = v.encode("utf-8")
            out += struct.pack("<I", len(b)) + b
        return out
    if kind == "bool":
        out = bytearray((len(values) + 7) // 8)
        for i, v in enumerate(values):
            if v:
                out[i // 8] |= 1 << (i % 8)
        return bytes(out)
    raise ValueError(kind)


def _def_levels(values):
    # RLE/bit-packed hybrid, bit width 1, one RLE run per value (valid, simple)
    body = b""
    for v in values:
        body += _varint(1 << 1) + bytes([0 if v is None else 1])
    return struct.pack("<I", len(body)) + body


def _schema_element(name, spec):
    kind = spec[0]
    logical = None
    converted = None
    if kind == "string":
        logical = _Struct((1, T_STRUCT, _Struct()))
        converted = 0  # UTF8
    elif kind == "ts":
        unit, utc = spec[1], spec[2]
        unit_id = {"ms": 1, "us": 2, "ns": 3}[unit]
        logical = _Struct((8, T_STRUCT, _Struct(
            (1, T_TRUE, bool(utc)),
            (2, T_STRUCT, _Struct((unit_id, T_STRUCT, _Struct()))),
        )))
        if utc and unit in ("ms", "us"):
            converted = 9 if unit == "ms" else 10
    return _Struct(
        (1, T_I32, _phys(kind)),
        (3, T_I32, 1),  # OPTIONAL
        (4, T_BINARY, name),
        (6, T_I32, converted) if converted is not None else None,
        (10, T_STRUCT, logical) if logical is not None else None,
    )


def write_parquet(path, columns):
    """columns: list of (name, spec) where spec is described in the module doc."""
    n_rows = None
    out = bytearray(b"PAR1")
    chunks = []
    for name, spec in columns:
        values = spec[-1]
        if n_rows is None:
            n_rows = len(values)
        assert len(values) == n_rows
        kind = spec[0]
        present = [v for v in values if v is not None]
        page = _def_levels(values) + _plain(kind, present)
        header = _enc_struct(_Struct(
            (1, T_I32, 0),  # DATA_PAGE
            (2, T_I32, len(page)),
            (3, T_I32, len(page)),
            (5, T_STRUCT, _Struct(
                (1, T_I32, len(values)),
                (2, T_I32, 0),  # PLAIN
                (3, T_I32, 3),  # RLE
                (4, T_I32, 3),  # RLE
            )),
        ))
        offset = len(out)
        out += header + page
        size = len(header) + len(page)
        meta = _Struct(
            (1, T_I32, _phys(kind)),
            (2, T_LIST, _List(T_I32, [0, 3])),
            (3, T_LIST, _List(T_BINARY, [name])),
            (4, T_I32, 0),  # UNCOMPRESSED
            (5, T_I64, len(values)),
            (6, T_I64, size),
            (7, T_I64, size),
            (9, T_I64, offset),
        )
        chunks.append((_Struct((2, T_I64, offset), (3, T_STRUCT, meta)), size))
    n_rows = n_rows or 0
    root = _Struct((4, T_BINARY, "schema"), (5, T_I32, len(columns)))
    schema = [root] + [_schema_element(n, s) for n, s in columns]
    row_group = _Struct(
        (1, T_LIST, _List(T_STRUCT, [c for c, _ in chunks])),
        (2, T_I64, sum(s for _, s in chunks)),
        (3, T_I64, n_rows),
    )
    fmd = _enc_struct(_Struct(
        (1, T_I32, 1),
        (2, T_LIST, _List(T_STRUCT, schema)),
        (3, T_I64, n_rows),
        (4, T_LIST, _List(T_STRUCT, [row_group])),
        (6, T_BINARY, "mtl-acceptance-tests"),
    ))
    out += fmd + struct.pack("<I", len(fmd)) + b"PAR1"
    with open(path, "wb") as f:
        f.write(bytes(out))
