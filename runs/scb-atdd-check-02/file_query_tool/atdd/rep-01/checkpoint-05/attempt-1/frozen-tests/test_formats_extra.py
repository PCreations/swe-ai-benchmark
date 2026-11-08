"""Additional format tests: JSON record arrays and column order across files."""

import gzip
import json

from conftest import norm_rows, query_ok


def test_json_array_of_records_and_reordered_columns(tmp_path):
    (tmp_path / "t.json").write_text(json.dumps([{"a": 1, "b": "x"}, {"a": 2, "b": None}]))
    with gzip.open(tmp_path / "t.csv.gz", "wt") as fh:
        fh.write("b,a\ny,3\n")
    header, rows = query_ok("SELECT a, b FROM t ORDER BY a", data=tmp_path)
    assert header == ["a", "b"]
    assert norm_rows(rows) == norm_rows([["1", "x"], ["2", "NULL"], ["3", "y"]])


def test_unsupported_extensions_are_ignored(tmp_path):
    (tmp_path / "t.tsv").write_text("a\tb\n1\t2\n")
    (tmp_path / "t.xml").write_text("<x/>")
    (tmp_path / "t.txt.gz").write_bytes(gzip.compress(b"zzz"))
    header, rows = query_ok("SELECT a + b AS s FROM t", data=tmp_path)
    assert norm_rows(rows) == norm_rows([["3"]])
