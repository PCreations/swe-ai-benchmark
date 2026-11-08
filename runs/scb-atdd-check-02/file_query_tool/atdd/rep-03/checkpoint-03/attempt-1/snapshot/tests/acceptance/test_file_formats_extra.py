"""Additional checks for multi-format loading (fixtures generated on the fly)."""

import bz2
import gzip
import json

from conftest import query_fails, query_ok


def test_json_records_list_and_reordered_columns_union(tmp_path):
    (tmp_path / "t.csv").write_text("id,name\n1,a\n")
    (tmp_path / "t.json").write_text(json.dumps([{"name": "b", "id": 2}, {"id": 3}]))
    header, rows = query_ok("SELECT * FROM t ORDER BY id", data=tmp_path)
    assert header == ["id", "name"]
    assert rows == [["1", "a"], ["2", "b"], ["3", "NULL"]]


def test_compressed_variants_union(tmp_path):
    with gzip.open(tmp_path / "t.tsv.gz", "wt") as f:
        f.write("id\tname\n1\ta\n")
    with bz2.open(tmp_path / "t.jsonl.bz2", "wt") as f:
        f.write('{"id": 2, "name": "b"}\n')
    header, rows = query_ok("SELECT COUNT(*) AS n, SUM(id) AS s FROM t", data=tmp_path)
    assert rows == [["2", "3"]]


def test_unrelated_extensions_are_ignored(tmp_path):
    (tmp_path / "t.csv").write_text("id\n1\n")
    (tmp_path / "t.txt").write_text("garbage\n")
    (tmp_path / "t.csv.zip").write_bytes(b"garbage")
    header, rows = query_ok("SELECT id FROM t", data=tmp_path)
    assert rows == [["1"]]


def test_corrupt_gzip_is_clean_error(tmp_path):
    (tmp_path / "t.csv.gz").write_bytes(b"not gzip at all")
    query_fails("SELECT * FROM t", data=tmp_path)


def test_invalid_json_is_clean_error(tmp_path):
    (tmp_path / "t.json").write_text("{not json")
    query_fails("SELECT * FROM t", data=tmp_path)
