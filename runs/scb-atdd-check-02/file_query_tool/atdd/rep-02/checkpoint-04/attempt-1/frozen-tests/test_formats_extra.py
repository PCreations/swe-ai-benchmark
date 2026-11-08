"""Additional format tests: JSON record arrays, column order, decoding details."""
import gzip
import json
import shutil
from pathlib import Path

from test_query_files import assert_rows, query, run

FMT = Path(__file__).resolve().parent / "formats"


def test_json_array_of_records(tmp_path):
    (tmp_path / "r.json").write_text(json.dumps([{"a": 1, "b": "x"}, {"a": 2}]))
    header, rows = query("SELECT a, b FROM r ORDER BY a", data=tmp_path)
    assert header == ["a", "b"]
    assert_rows(rows, [[1, "x"], [2, "NULL"]])


def test_same_columns_different_order_is_combined(tmp_path):
    (tmp_path / "s.csv").write_text("id,name\n1,a\n")
    (tmp_path / "s.jsonl").write_text(json.dumps({"name": "b", "id": 2}) + "\n")
    header, rows = query("SELECT * FROM s ORDER BY id", data=tmp_path)
    assert header == ["id", "name"]
    assert_rows(rows, [[1, "a"], [2, "b"]])


def test_parquet_and_its_gz_copy_combined(tmp_path):
    raw = (FMT / "sales" / "items.parquet").read_bytes()
    shutil.copy(FMT / "sales" / "items.parquet", tmp_path / "items.parquet")
    (tmp_path / "items.parquet.bz2.txt").write_bytes(raw)  # ignored
    (tmp_path / "items.parquet.gz").write_bytes(gzip.compress(raw, mtime=0))
    header, rows = query("SELECT COUNT(*) AS n, SUM(price) AS p FROM items", data=tmp_path)
    assert_rows(rows, [[6, 27.5]])


def test_corrupt_parquet_is_error(tmp_path):
    (tmp_path / "bad.parquet").write_bytes(b"PAR1 not really parquet PAR1")
    res = run("SELECT * FROM bad", data=tmp_path)
    assert res.returncode != 0
    assert "Traceback" not in res.stderr


def test_corrupt_gzip_is_error(tmp_path):
    (tmp_path / "bad.csv.gz").write_bytes(b"not gzip")
    res = run("SELECT * FROM bad", data=tmp_path)
    assert res.returncode != 0
    assert "Traceback" not in res.stderr
