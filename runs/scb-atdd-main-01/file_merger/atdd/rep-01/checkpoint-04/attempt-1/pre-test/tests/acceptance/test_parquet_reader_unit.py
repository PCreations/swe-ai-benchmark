"""Unit tests for decoding paths of the bundled Parquet reader that the
fixture writer (PLAIN, uncompressed only) does not exercise."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import parquet_reader as pr  # noqa: E402


def test_snappy_literal_and_overlapping_copy():
    # "abcabcabcabcX": literal "abc", copy(len=9, off=3), literal "X"
    data = bytes([13, (3 - 1) << 2]) + b"abc" + bytes([((9 - 4) << 2) | 1, 3]) \
        + bytes([0]) + b"X"
    assert pr.snappy_decompress(data) == b"abcabcabcabcX"


def test_rle_hybrid_run_and_bitpacked():
    # RLE run of 3 x value 5 (width 3), then one bit-packed group of 8 values.
    vals = [1, 2, 3, 4, 5, 6, 7, 0]
    packed = 0
    for i, v in enumerate(vals):
        packed |= v << (3 * i)
    buf = bytes([3 << 1, 5]) + bytes([(1 << 1) | 1]) + packed.to_bytes(3, "little")
    assert pr._rle_hybrid(buf, 0, len(buf), 3, 11) == [5, 5, 5] + vals


def _thrift_page(page_type, size, sub_fid, sub):
    def zz(n):
        return pr_varint((n << 1) ^ (n >> 63))
    out = bytearray()
    out += bytes([0x15]) + zz(page_type)
    out += bytes([0x15]) + zz(size)
    out += bytes([0x15]) + zz(size)
    out += bytes([((sub_fid - 3) << 4) | 12])
    last = 0
    for fid, v in sub:
        out += bytes([((fid - last) << 4) | 5]) + zz(v)
        last = fid
    out += b"\x00\x00"
    return bytes(out)


def pr_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def test_dictionary_encoded_column(tmp_path):
    words = [b"x", b"yy"]
    dict_body = b"".join(struct.pack("<I", len(w)) + w for w in words)
    dict_page = _thrift_page(2, len(dict_body), 7, [(1, 2), (2, 0)]) + dict_body
    # 4 values, def levels all 1 except third (null): RLE runs.
    defs = bytes([2 << 1, 1, 1 << 1, 0, 1 << 1, 1])
    idx = bytes([1]) + bytes([3 << 1, 1])  # width 1, run of 3 x index 1
    body = struct.pack("<I", len(defs)) + defs + idx
    data_page = _thrift_page(0, len(body), 5, [(1, 4), (2, 8), (3, 3), (4, 3)]) + body
    path = tmp_path / "d.parquet"
    path.write_bytes(b"PAR1" + dict_page + data_page)

    col = pr.Column({1: pr.BYTE_ARRAY, 3: 1, 4: b"w", 6: 0})
    md = {4: 0, 5: 4, 7: len(dict_page) + len(data_page), 9: 4 + len(dict_page), 11: 4}
    with open(path, "rb") as fh:
        vals = list(pr.ParquetFile._column_values(pr.ParquetFile, fh, col, md, 4))
    assert vals == ["yy", "yy", None, "yy"]
