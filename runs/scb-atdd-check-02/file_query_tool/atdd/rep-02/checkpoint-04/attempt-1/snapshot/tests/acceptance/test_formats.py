"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Supported formats: CSV, TSV, Parquet, JSON (column-oriented object), JSONL;
each optionally compressed with gzip (.gz) or bzip2 (.bz2). Files sharing a
table name but differing in suffix/compression form one table and must have
exactly the same columns.
"""
import bz2
import csv
import gzip
import json
import shutil
from pathlib import Path

from test_query_files import assert_rows, parse_markdown, query, run

HERE = Path(__file__).resolve().parent
FMT = HERE / "formats"


def write(path, text, comp=None):
    data = text.encode("utf-8")
    if comp == "gz":
        # mtime=0 keeps the bytes deterministic
        data = gzip.compress(data, mtime=0)
    elif comp == "bz2":
        data = bz2.compress(data)
    path.write_bytes(data)


def jsonl(records):
    return "".join(json.dumps(r) + "\n" for r in records)


# --------------------------------------------------------------------------- spec examples
def test_spec_group_by_over_csv_and_parquet():
    header, rows = query(
        """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country""",
        data=FMT,
    )
    assert header == ["country", "People"]
    assert_rows(rows, [["AR", 3], ["FR", 1]], ordered=False)


def test_spec_distinct_limit_one():
    header, rows = query("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=FMT)
    assert header == ["car"]
    assert_rows(rows, [["Chevy"]])


def test_spec_json_column_oriented_with_nulls():
    header, rows = query("SELECT * FROM data", data=FMT)
    assert header == ["name", "country"]
    assert_rows(rows, [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]])


# --------------------------------------------------------------------------- parquet
def test_csv_and_parquet_rows_are_combined():
    header, rows = query("SELECT COUNT(*) AS n FROM users", data=FMT)
    assert_rows(rows, [[17]])


def test_parquet_rows_are_queryable_numerically():
    header, rows = query(
        "SELECT id, first_name FROM users WHERE id > 45 ORDER BY id DESC", data=FMT
    )
    assert header == ["id", "first_name"]
    assert_rows(
        rows,
        [[50, "Olivia"], [49, "Juanita"], [48, "Irita"], [47, "Wilden"], [46, "Joice"]],
    )


def test_parquet_only_table_in_subdirectory():
    header, rows = query(
        "SELECT sku, qty, price FROM sales.items WHERE qty > 6 ORDER BY qty", data=FMT
    )
    assert header == ["sku", "qty", "price"]
    assert_rows(rows, [["C3", 7, 10], ["B2", 12, 2.25]])


def test_parquet_sum_aggregate():
    header, rows = query("SELECT SUM(qty) AS total FROM sales.items", data=FMT)
    assert header == ["total"]
    assert_rows(rows, [[24]])


def test_parquet_null_is_printed_as_null():
    header, rows = query("SELECT phone FROM users WHERE id = 48", data=FMT)
    assert header == ["phone"]
    assert rows in ([["NULL"]], [[""]])


def test_parquet_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT sku, qty FROM sales.items ORDER BY sku", data=FMT, out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        assert list(csv.reader(f)) == [["sku", "qty"], ["A1", "5"], ["B2", "12"], ["C3", "7"]]


def test_mismatched_columns_csv_vs_parquet_is_error():
    res = run("SELECT * FROM broken", data=FMT)
    assert res.returncode != 0


# --------------------------------------------------------------------------- tsv / json / jsonl
def test_tsv_table(tmp_path):
    write(tmp_path / "people.tsv", "id\tname\tcity\n1\tAnn Lee\tParis, FR\n2\tBob\tRome\n")
    header, rows = query("SELECT name, city FROM people ORDER BY id", data=tmp_path)
    assert header == ["name", "city"]
    assert_rows(rows, [["Ann Lee", "Paris, FR"], ["Bob", "Rome"]])


def test_jsonl_table(tmp_path):
    write(
        tmp_path / "events.jsonl",
        jsonl([
            {"id": 1, "kind": "click", "value": 2.5},
            {"id": 2, "kind": "view", "value": None},
            {"id": 3, "kind": "click", "value": 4},
        ]),
    )
    header, rows = query(
        "SELECT kind, COUNT(*) AS n, COUNT(value) AS nv FROM events GROUP BY kind ORDER BY kind",
        data=tmp_path,
    )
    assert header == ["kind", "n", "nv"]
    assert_rows(rows, [["click", 2, 2], ["view", 1, 0]])


def test_jsonl_null_printed_as_null(tmp_path):
    write(tmp_path / "events.jsonl", jsonl([{"id": 1, "v": None}, {"id": 2, "v": "x"}]))
    header, rows = query("SELECT id, v FROM events ORDER BY id", data=tmp_path)
    assert_rows(rows, [[1, "NULL"], [2, "x"]])


def test_json_numeric_columns(tmp_path):
    write(tmp_path / "m.json", json.dumps({"k": ["a", "b", "c"], "v": [10, 3, 7]}))
    header, rows = query("SELECT k FROM m WHERE v > 5 ORDER BY v", data=tmp_path)
    assert header == ["k"]
    assert_rows(rows, [["c"], ["a"]])


# --------------------------------------------------------------------------- compression
def test_csv_gz(tmp_path):
    write(tmp_path / "t.csv.gz", "a,b\n1,x\n2,y\n", "gz")
    header, rows = query("SELECT b FROM t WHERE a = 2", data=tmp_path)
    assert header == ["b"]
    assert_rows(rows, [["y"]])


def test_csv_bz2(tmp_path):
    write(tmp_path / "t.csv.bz2", "a,b\n1,x\n2,y\n", "bz2")
    header, rows = query("SELECT b FROM t ORDER BY a DESC", data=tmp_path)
    assert_rows(rows, [["y"], ["x"]])


def test_tsv_gz(tmp_path):
    write(tmp_path / "t.tsv.gz", "a\tb\n1\tx\n2\ty\n", "gz")
    header, rows = query("SELECT a, b FROM t ORDER BY a", data=tmp_path)
    assert header == ["a", "b"]
    assert_rows(rows, [[1, "x"], [2, "y"]])


def test_jsonl_bz2(tmp_path):
    write(tmp_path / "t.jsonl.bz2", jsonl([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]), "bz2")
    header, rows = query("SELECT SUM(a) AS s FROM t", data=tmp_path)
    assert_rows(rows, [[3]])


def test_json_gz(tmp_path):
    write(tmp_path / "t.json.gz", json.dumps({"a": [1, 2], "b": ["x", None]}), "gz")
    header, rows = query("SELECT * FROM t ORDER BY a", data=tmp_path)
    assert header == ["a", "b"]
    assert_rows(rows, [[1, "x"], [2, "NULL"]])


def test_parquet_gz(tmp_path):
    raw = (FMT / "sales" / "items.parquet").read_bytes()
    (tmp_path / "items.parquet.gz").write_bytes(gzip.compress(raw, mtime=0))
    header, rows = query("SELECT sku FROM items WHERE qty = 12", data=tmp_path)
    assert_rows(rows, [["B2"]])


def test_compressed_dotted_name_uses_underscore(tmp_path):
    write(tmp_path / "ship.2024.csv.gz", "id,carrier\n1,DHL\n", "gz")
    header, rows = query("SELECT carrier FROM ship_2024", data=tmp_path)
    assert_rows(rows, [["DHL"]])


# --------------------------------------------------------------------------- same name, different formats
def test_same_name_many_formats_combined(tmp_path):
    write(tmp_path / "s.csv", "id,name\n1,a\n")
    write(tmp_path / "s.tsv.gz", "id\tname\n2\tb\n", "gz")
    write(tmp_path / "s.jsonl.bz2", jsonl([{"id": 3, "name": "c"}]), "bz2")
    write(tmp_path / "s.json", json.dumps({"id": [4], "name": ["d"]}))
    shutil.copy(FMT / "sales" / "items.parquet", tmp_path / "other.parquet")
    header, rows = query("SELECT id, name FROM s ORDER BY id", data=tmp_path)
    assert header == ["id", "name"]
    assert_rows(rows, [[1, "a"], [2, "b"], [3, "c"], [4, "d"]])


def test_same_name_csv_and_gz_combined(tmp_path):
    write(tmp_path / "s.csv", "id,name\n1,a\n")
    write(tmp_path / "s.csv.gz", "id,name\n2,b\n", "gz")
    header, rows = query("SELECT COUNT(*) AS n FROM s", data=tmp_path)
    assert_rows(rows, [[2]])


def test_mismatched_columns_csv_vs_tsv_is_error(tmp_path):
    write(tmp_path / "s.csv", "id,name\n1,a\n")
    write(tmp_path / "s.tsv", "id\tlabel\n2\tb\n")
    res = run("SELECT * FROM s", data=tmp_path)
    assert res.returncode != 0


def test_extra_column_is_mismatch(tmp_path):
    write(tmp_path / "s.csv", "id,name\n1,a\n")
    write(tmp_path / "s.jsonl.gz", jsonl([{"id": 2, "name": "b", "extra": 1}]), "gz")
    res = run("SELECT id FROM s", data=tmp_path)
    assert res.returncode != 0


def test_join_across_formats(tmp_path):
    write(tmp_path / "u.jsonl", jsonl([{"id": 1, "n": "Ann"}, {"id": 2, "n": "Bob"}]))
    write(tmp_path / "o.tsv.bz2", "uid\tamt\n1\t5\n1\t7\n2\t1\n", "bz2")
    header, rows = query(
        "SELECT u.n, SUM(o.amt) AS total FROM u INNER JOIN o ON u.id = o.uid "
        "GROUP BY u.n ORDER BY total DESC",
        data=tmp_path,
    )
    assert header == ["n", "total"]
    assert_rows(rows, [["Ann", 12], ["Bob", 1]])


def test_unsupported_extension_still_ignored(tmp_path):
    write(tmp_path / "x.txt", "a,b\n1,2\n")
    write(tmp_path / "y.txt.gz", "a,b\n1,2\n", "gz")
    assert run("SELECT * FROM x", data=tmp_path).returncode != 0
    assert run("SELECT * FROM y", data=tmp_path).returncode != 0
