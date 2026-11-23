"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Formats: CSV, TSV, Parquet, JSON (column-oriented object), JSONL, each optionally
compressed with gzip (``.gz``) or bzip2 (``.bz2``). Files sharing a table name but
with different suffixes/compressions are combined and must have identical columns.

Only the public CLI is exercised.
"""
import bz2
import csv
import gzip
import json
from pathlib import Path

from test_query_files import assert_rows, parse_markdown, run, query_ok

HERE = Path(__file__).resolve().parent
FORMATS = HERE / "data_formats"      # users.csv + users.parquet, shop/orders.parquet
MISMATCH = HERE / "data_mismatch"    # items.csv (sku,qty) vs items.parquet (sku,price)


def write_text(path, text, compression=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    if compression == "gz":
        # mtime=0 keeps the archive bytes deterministic
        with open(path, "wb") as fh:
            with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as gz:
                gz.write(data)
    elif compression == "bz2":
        path.write_bytes(bz2.compress(data))
    else:
        path.write_bytes(data)


def tsv(rows):
    return "".join("\t".join(r) + "\n" for r in rows)


def csv_text(rows):
    return "".join(",".join(r) + "\n" for r in rows)


def jsonl(records):
    return "".join(json.dumps(r) + "\n" for r in records)


# ---------------------------------------------------------------- spec examples (csv + parquet)

def test_spec_group_by_over_csv_and_parquet():
    sql = (
        'SELECT country, COUNT(*) as "People"\n'
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    header, rows = query_ok(sql, data=FORMATS)
    assert header == ["country", "People"]
    assert_rows(rows, [["AR", "3"], ["FR", "1"]], ordered=False)


def test_spec_distinct_limit_over_csv_and_parquet():
    header, rows = query_ok("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=FORMATS)
    assert header == ["car"]
    assert_rows(rows, [["Chevy"]])


def test_csv_and_parquet_rows_are_combined():
    header, rows = query_ok("SELECT COUNT(*) AS n FROM users", data=FORMATS)
    assert header == ["n"]
    assert_rows(rows, [["17"]])


def test_rows_from_parquet_part_are_queryable():
    header, rows = query_ok(
        "SELECT id, first_name FROM users WHERE id >= 46 ORDER BY id", data=FORMATS
    )
    assert header == ["id", "first_name"]
    assert_rows(rows, [["46", "Joice"], ["47", "Wilden"], ["48", "Irita"],
                       ["49", "Juanita"], ["50", "Olivia"]])


def test_group_by_across_csv_and_parquet():
    header, rows = query_ok(
        "SELECT car, COUNT(*) AS n FROM users GROUP BY car ORDER BY car", data=FORMATS
    )
    assert header == ["car", "n"]
    assert_rows(rows, [["Chevy", "2"], ["Dodge", "1"], ["Ferarri", "5"], ["Ford", "4"],
                       ["Honda", "1"], ["Mazda", "2"], ["Toyota", "2"]])


# ---------------------------------------------------------------- parquet

def test_parquet_nested_dir_table_numeric_and_null():
    header, rows = query_ok(
        "SELECT order_id, amount, note FROM shop.orders ORDER BY order_id", data=FORMATS
    )
    assert header == ["order_id", "amount", "note"]
    assert_rows(rows, [["1", "10.5", "first"], ["2", "20", "NULL"], ["3", "4.5", "third"],
                       ["4", "NULL", "fourth"], ["5", "7.25", "NULL"]])


def test_parquet_numeric_where_and_sum():
    header, rows = query_ok(
        "SELECT SUM(amount) AS total, COUNT(amount) AS c FROM shop.orders WHERE amount > 5",
        data=FORMATS,
    )
    assert header == ["total", "c"]
    assert_rows(rows, [["37.75", "3"]])


def test_parquet_is_null():
    header, rows = query_ok(
        "SELECT order_id FROM shop.orders WHERE note IS NULL ORDER BY order_id", data=FORMATS
    )
    assert header == ["order_id"]
    assert_rows(rows, [["2"], ["5"]])


def test_join_parquet_with_mixed_table():
    sql = (
        "SELECT u.first_name, SUM(o.amount) AS spent\n"
        "FROM shop.orders AS o INNER JOIN users AS u ON o.user_id = u.id\n"
        "WHERE o.amount IS NOT NULL\n"
        "GROUP BY u.first_name ORDER BY u.first_name"
    )
    header, rows = query_ok(sql, data=FORMATS)
    assert header == ["first_name", "spent"]
    assert_rows(rows, [["Osmond", "20"], ["Rori", "15"]])


def test_parquet_source_out_file_is_csv(tmp_path):
    out = tmp_path / "res.csv"
    res = run("SELECT order_id, note FROM shop.orders WHERE order_id <= 2 ORDER BY order_id",
              data=FORMATS, out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["order_id", "note"]
    assert rows[1] == ["1", "first"]
    assert len(rows) == 3 and rows[2][0] == "2"


def test_csv_parquet_column_mismatch_is_error():
    res = run("SELECT * FROM items", data=MISMATCH)
    assert res.returncode != 0


# ---------------------------------------------------------------- json / jsonl

def test_spec_json_columnar_with_nulls(tmp_path):
    (tmp_path / "data.json").write_text(
        '{\n    "name":["A","B",null],\n    "country":["AR",null,"AR"]\n}\n'
    )
    header, rows = query_ok("SELECT * FROM data", data=tmp_path)
    assert header == ["name", "country"]
    assert_rows(rows, [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]])


def test_json_numeric_values(tmp_path):
    (tmp_path / "scores.json").write_text(
        json.dumps({"player": ["x", "y", "z", "w"], "score": [9, 10, 100, None]})
    )
    header, rows = query_ok(
        "SELECT player, score FROM scores WHERE score > 9 ORDER BY score DESC", data=tmp_path
    )
    assert header == ["player", "score"]
    assert_rows(rows, [["z", "100"], ["y", "10"]])


def test_json_null_is_null(tmp_path):
    (tmp_path / "data.json").write_text(
        json.dumps({"name": ["A", "B", None], "country": ["AR", None, "AR"]})
    )
    header, rows = query_ok("SELECT name FROM data WHERE country IS NULL", data=tmp_path)
    assert header == ["name"]
    assert_rows(rows, [["B"]])


def test_jsonl_records(tmp_path):
    write_text(tmp_path / "events.jsonl", jsonl([
        {"id": 1, "kind": "click", "value": 2.5},
        {"id": 2, "kind": "view", "value": 1},
        {"id": 3, "kind": "click", "value": 4},
    ]))
    header, rows = query_ok(
        "SELECT kind, SUM(value) AS total FROM events GROUP BY kind ORDER BY kind",
        data=tmp_path,
    )
    assert header == ["kind", "total"]
    assert_rows(rows, [["click", "6.5"], ["view", "1"]])


def test_jsonl_null_value(tmp_path):
    write_text(tmp_path / "events.jsonl", jsonl([
        {"id": 1, "kind": "click", "tag": None},
        {"id": 2, "kind": "view", "tag": "t"},
    ]))
    header, rows = query_ok("SELECT id, tag FROM events ORDER BY id", data=tmp_path)
    assert header == ["id", "tag"]
    assert_rows(rows, [["1", "NULL"], ["2", "t"]])


# ---------------------------------------------------------------- tsv

def test_tsv_table_with_spaces_and_commas(tmp_path):
    write_text(tmp_path / "people.tsv", tsv([
        ["id", "name", "city"],
        ["1", "Ann Lee", "Paris, FR"],
        ["2", "Bob", "Lyon"],
        ["10", "Cy", "Nice"],
    ]))
    header, rows = query_ok(
        "SELECT name, city FROM people WHERE id > 1 ORDER BY id DESC", data=tmp_path
    )
    assert header == ["name", "city"]
    assert_rows(rows, [["Cy", "Nice"], ["Bob", "Lyon"]])
    header, rows = query_ok("SELECT city FROM people WHERE id = 1", data=tmp_path)
    assert_rows(rows, [["Paris, FR"]])


# ---------------------------------------------------------------- compression

def test_csv_gz(tmp_path):
    write_text(tmp_path / "t.csv.gz", csv_text([["a", "b"], ["1", "x"], ["2", "y"]]), "gz")
    header, rows = query_ok("SELECT b FROM t WHERE a = 2", data=tmp_path)
    assert header == ["b"]
    assert_rows(rows, [["y"]])


def test_csv_bz2(tmp_path):
    write_text(tmp_path / "t.csv.bz2", csv_text([["a", "b"], ["1", "x"], ["2", "y"]]), "bz2")
    header, rows = query_ok("SELECT a, b FROM t ORDER BY a DESC", data=tmp_path)
    assert header == ["a", "b"]
    assert_rows(rows, [["2", "y"], ["1", "x"]])


def test_tsv_gz_and_bz2(tmp_path):
    write_text(tmp_path / "g.tsv.gz", tsv([["k", "v"], ["a", "1"]]), "gz")
    write_text(tmp_path / "b.tsv.bz2", tsv([["k", "v"], ["b", "1"]]), "bz2")
    header, rows = query_ok(
        "SELECT g.k, b.k AS bk FROM g INNER JOIN b ON g.v = b.v", data=tmp_path
    )
    assert header == ["k", "bk"]
    assert_rows(rows, [["a", "b"]])


def test_json_gz(tmp_path):
    write_text(tmp_path / "d.json.gz", json.dumps({"x": [1, 2, 3], "y": ["a", None, "c"]}), "gz")
    header, rows = query_ok("SELECT x, y FROM d ORDER BY x", data=tmp_path)
    assert header == ["x", "y"]
    assert_rows(rows, [["1", "a"], ["2", "NULL"], ["3", "c"]])


def test_jsonl_bz2(tmp_path):
    write_text(tmp_path / "d.jsonl.bz2", jsonl([{"x": 5, "y": "p"}, {"x": 6, "y": "q"}]), "bz2")
    header, rows = query_ok("SELECT SUM(x) AS s FROM d", data=tmp_path)
    assert header == ["s"]
    assert_rows(rows, [["11"]])


def test_compressed_file_in_nested_dir(tmp_path):
    write_text(tmp_path / "sub" / "inv.tsv.gz", tsv([["sku", "qty"], ["a", "3"]]), "gz")
    header, rows = query_ok("SELECT sku, qty FROM sub.inv", data=tmp_path)
    assert header == ["sku", "qty"]
    assert_rows(rows, [["a", "3"]])


def test_compressed_file_with_dot_in_name(tmp_path):
    write_text(tmp_path / "sales.q1.csv.gz", csv_text([["r", "n"], ["north", "4"]]), "gz")
    header, rows = query_ok("SELECT r, n FROM sales_q1", data=tmp_path)
    assert header == ["r", "n"]
    assert_rows(rows, [["north", "4"]])


# ---------------------------------------------------------------- same table, many files

def test_same_name_across_formats_and_compressions_are_combined(tmp_path):
    write_text(tmp_path / "m.csv", csv_text([["id", "name"], ["1", "a"]]))
    write_text(tmp_path / "m.csv.gz", csv_text([["id", "name"], ["2", "b"]]), "gz")
    write_text(tmp_path / "m.tsv.bz2", tsv([["id", "name"], ["3", "c"]]), "bz2")
    write_text(tmp_path / "m.jsonl", jsonl([{"id": 4, "name": "d"}]))
    write_text(tmp_path / "m.json.gz", json.dumps({"id": [5], "name": ["e"]}), "gz")
    header, rows = query_ok("SELECT id, name FROM m ORDER BY id", data=tmp_path)
    assert header == ["id", "name"]
    assert_rows(rows, [["1", "a"], ["2", "b"], ["3", "c"], ["4", "d"], ["5", "e"]])


def test_same_name_mismatched_columns_text_formats_is_error(tmp_path):
    write_text(tmp_path / "m.csv", csv_text([["id", "name"], ["1", "a"]]))
    write_text(tmp_path / "m.jsonl", jsonl([{"id": 2, "title": "b"}]))
    res = run("SELECT id FROM m", data=tmp_path)
    assert res.returncode != 0


def test_same_name_extra_column_in_compressed_is_error(tmp_path):
    write_text(tmp_path / "m.tsv", tsv([["id", "name"], ["1", "a"]]))
    write_text(tmp_path / "m.tsv.gz", tsv([["id", "name", "extra"], ["2", "b", "z"]]), "gz")
    res = run("SELECT id FROM m", data=tmp_path)
    assert res.returncode != 0
