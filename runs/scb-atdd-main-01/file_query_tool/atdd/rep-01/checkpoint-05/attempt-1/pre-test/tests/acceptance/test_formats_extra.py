"""Extra checks for the multi-format loader and the built-in Parquet reader."""
import bz2
import gzip
import json
import sys
from pathlib import Path

from make_fixtures import write_parquet
from test_query_files import ROOT, query, run

sys.path.insert(0, str(ROOT))
import parquet_reader  # noqa: E402


def test_snappy_literal_and_overlapping_copy():
    # len=12, literal "abcd", copy(len=8, offset=4)
    data = bytes([12, 0x0C]) + b"abcd" + bytes([0x11, 4])
    assert parquet_reader._snappy(data) == b"abcdabcdabcd"


def test_rle_hybrid_run_and_bitpacked():
    # run of 3 x value 5 (bit width 3), then one bit-packed group of 8 values 0..7
    packed = 0
    for i in range(8):
        packed |= i << (3 * i)
    buf = bytes([3 << 1, 5]) + bytes([(1 << 1) | 1]) + packed.to_bytes(3, "little")
    assert parquet_reader._rle_hybrid(buf, 0, len(buf), 3, 11) == [5, 5, 5, 0, 1, 2, 3, 4, 5, 6, 7]


def test_parquet_float_and_null_columns(tmp_path):
    write_parquet(tmp_path / "m.parquet", ["k", "x"], [(1, 1.5), (2, None), (3, 2.25)])
    _, rows = query("SELECT k, x FROM m WHERE x > 1.6 OR x IS NULL ORDER BY k", data=tmp_path)
    assert rows == [["2", "NULL"], ["3", "2.25"]]


def test_json_records_with_missing_keys(tmp_path):
    (tmp_path / "r.json").write_text(json.dumps([{"a": 1, "b": "x"}, {"a": 2}, {"c": True}]))
    header, rows = query("SELECT * FROM r", data=tmp_path)
    assert header == ["a", "b", "c"]
    assert rows == [["1", "x", "NULL"], ["2", "NULL", "NULL"], ["NULL", "NULL", "true"]]


def test_json_pandas_split_and_index_orientations(tmp_path):
    (tmp_path / "s.json").write_text(json.dumps(
        {"columns": ["a", "b"], "index": [0, 1], "data": [[1, "x"], [2, None]]}))
    (tmp_path / "c.json").write_text(json.dumps(
        {"a": {"0": 1, "1": 2}, "b": {"0": "x", "1": None}}))
    for t in ("s", "c"):
        header, rows = query(f"SELECT * FROM {t} ORDER BY a", data=tmp_path)
        assert header == ["a", "b"]
        assert rows == [["1", "x"], ["2", "NULL"]]


def test_uppercase_extensions_and_compressed_union(tmp_path):
    (tmp_path / "T.CSV").write_text("a\n1\n")
    (tmp_path / "t.tsv.gz").write_bytes(gzip.compress(b"a\n2\n"))
    (tmp_path / "t.jsonl.bz2").write_bytes(bz2.compress(b'{"a": 3}\n'))
    _, rows = query("SELECT SUM(a) AS s, COUNT(*) AS n FROM t", data=tmp_path)
    assert rows == [["6", "3"]]


def test_same_columns_different_order_is_error(tmp_path):
    (tmp_path / "p.csv").write_text("a,b\n1,2\n")
    (tmp_path / "p.jsonl").write_text('{"b": 3, "a": 4}\n')
    res = run("SELECT * FROM p", data=tmp_path)
    assert res.returncode != 0
    assert "different columns" in res.stderr


def test_corrupt_parquet_is_clean_error(tmp_path):
    (tmp_path / "bad.parquet").write_bytes(b"PAR1garbage")
    res = run("SELECT * FROM bad", data=tmp_path)
    assert res.returncode != 0
    assert "Traceback" not in res.stderr


def test_unrelated_table_unaffected_by_mismatch(tmp_path):
    (tmp_path / "p.csv").write_text("a\n1\n")
    (tmp_path / "p.tsv").write_text("z\n1\n")
    (tmp_path / "ok.csv").write_text("a\n5\n")
    _, rows = query("SELECT a FROM ok", data=tmp_path)
    assert rows == [["5"]]


def test_parquet_reader_is_importable_from_other_cwd(tmp_path):
    write_parquet(tmp_path / "q.parquet", ["v"], [("hi",)])
    res = run("SELECT v FROM q", data=tmp_path, cwd=Path(tmp_path))
    assert res.returncode == 0, res.stderr
