"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Formats: CSV, Parquet, TSV, JSON, JSONL; each optionally compressed with
gz or bz2. Files sharing a table name (different suffix/compression) are
combined and must have exactly the same columns.
"""
import bz2
import gzip
import json
import shutil
from pathlib import Path

from test_query_files import ok, run, assert_ordered, assert_unordered

HERE = Path(__file__).resolve().parent
FMT = HERE / "data_formats"  # users.csv + users.parquet (spec example), stock.parquet


def _write(path, text, comp=None):
    data = text.encode("utf-8")
    if comp == "gz":
        path = path.with_name(path.name + ".gz")
        path.write_bytes(gzip.compress(data, mtime=0))
    elif comp == "bz2":
        path = path.with_name(path.name + ".bz2")
        path.write_bytes(bz2.compress(data))
    else:
        path.write_bytes(data)
    return path


def _mkdir(tmp_path, name="d"):
    d = tmp_path / name
    d.mkdir()
    return d


# --------------------------------------------------------------------------
# Spec examples: users.csv + users.parquet combined into one table
# --------------------------------------------------------------------------

def test_spec_group_by_over_csv_and_parquet():
    sql = ("SELECT country, COUNT(*) as \"People\"\n"
           "FROM users\n"
           "WHERE users.job LIKE '%Assistant%'\n"
           "GROUP BY users.country")
    header, rows = ok(sql, data=FMT)
    assert header == ["country", "People"]
    assert_unordered(rows, [("AR", 3), ("FR", 1)])


def test_spec_distinct_limit_one():
    header, rows = ok("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=FMT)
    assert header == ["car"]
    assert_ordered(rows, [("Chevy",)])


def test_csv_and_parquet_rows_are_combined():
    header, rows = ok("SELECT COUNT(*) AS n FROM users", data=FMT)
    assert header == ["n"]
    assert_ordered(rows, [(17,)])


def test_parquet_rows_selectable_and_ids_numeric():
    _, rows = ok("SELECT id, first_name FROM users WHERE id > 32 AND id < 46 ORDER BY id",
                 data=FMT)
    assert_ordered(rows, [(33, "Osmond"), (43, "Willard"), (44, "Brady"), (45, "Cristabel")])


def test_parquet_null_printed_as_NULL():
    _, rows = ok("SELECT first_name, phone FROM users WHERE id = 48", data=FMT)
    assert_ordered(rows, [("Irita", "NULL")])


def test_csv_and_parquet_nulls_both_handled():
    _, rows = ok("SELECT id FROM users WHERE country IS NULL OR phone IS NULL ORDER BY id",
                 data=FMT)
    assert_ordered(rows, [(4,), (48,)])


def test_parquet_only_table_numeric_types():
    sql = "SELECT sku, qty, price FROM stock WHERE qty >= 5 ORDER BY qty DESC"
    header, rows = ok(sql, data=FMT)
    assert header == ["sku", "qty", "price"]
    assert_ordered(rows, [("B2", 10, 1.25), ("D4", 7, "NULL")])


def test_parquet_aggregates():
    _, rows = ok("SELECT SUM(qty) AS q, COUNT(price) AS c, MAX(price) AS m FROM stock",
                 data=FMT)
    assert_ordered(rows, [(20, 3, 9.99)])


def test_join_csv_parquet_table_with_parquet_table(tmp_path):
    d = _mkdir(tmp_path)
    shutil.copy(FMT / "users.parquet", d / "users.parquet")
    _write(d / "orders.tsv", "uid\tamount\n44\t10\n44\t5\n49\t7\n99\t1\n")
    sql = ("SELECT u.first_name, SUM(o.amount) AS total FROM orders AS o "
           "INNER JOIN users AS u ON o.uid = u.id GROUP BY u.first_name ORDER BY total DESC")
    _, rows = ok(sql, data=d)
    assert_ordered(rows, [("Brady", 15), ("Juanita", 7)])


# --------------------------------------------------------------------------
# JSON / JSONL
# --------------------------------------------------------------------------

def test_spec_json_columnar_with_nulls(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "data.json", json.dumps(
        {"name": ["A", "B", None], "country": ["AR", None, "AR"]}, indent=4))
    header, rows = ok("SELECT * FROM data", data=d)
    assert header == ["name", "country"]
    assert_ordered(rows, [("A", "AR"), ("B", "NULL"), ("NULL", "AR")])


def test_json_numeric_filter_and_order(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "scores.json", json.dumps(
        {"player": ["x", "y", "z", "w"], "points": [10, 3, 25, 7]}))
    _, rows = ok("SELECT player FROM scores WHERE points > 5 ORDER BY points DESC", data=d)
    assert_ordered(rows, [("z",), ("x",), ("w",)])


def test_jsonl_records(tmp_path):
    d = _mkdir(tmp_path)
    lines = [{"id": 1, "city": "Paris"}, {"id": 2, "city": None}, {"id": 3, "city": "Lima"}]
    _write(d / "cities.jsonl", "".join(json.dumps(r) + "\n" for r in lines))
    header, rows = ok("SELECT id, city FROM cities ORDER BY id DESC", data=d)
    assert header == ["id", "city"]
    assert_ordered(rows, [(3, "Lima"), (2, "NULL"), (1, "Paris")])


def test_jsonl_aggregate(tmp_path):
    d = _mkdir(tmp_path)
    lines = [{"k": "a", "v": 1}, {"k": "b", "v": 2}, {"k": "a", "v": 4}]
    _write(d / "kv.jsonl", "".join(json.dumps(r) + "\n" for r in lines))
    _, rows = ok("SELECT k, SUM(v) AS s FROM kv GROUP BY k ORDER BY k", data=d)
    assert_ordered(rows, [("a", 5), ("b", 2)])


# --------------------------------------------------------------------------
# TSV
# --------------------------------------------------------------------------

def test_tsv_basic_with_spaces_and_commas(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "people.tsv",
           "id\tname\tnote\n1\tAnn Lee\thello, world\n2\tBob\t\n3\tCyd\tok\n")
    header, rows = ok("SELECT id, name, note FROM people ORDER BY id", data=d)
    assert header == ["id", "name", "note"]
    assert_ordered(rows, [(1, "Ann Lee", "hello, world"), (2, "Bob", "NULL"), (3, "Cyd", "ok")])


def test_tsv_numeric_comparison(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "nums.tsv", "n\n9\n10\n100\n2\n")
    _, rows = ok("SELECT n FROM nums WHERE n > 5 ORDER BY n", data=d)
    assert_ordered(rows, [(9,), (10,), (100,)])


# --------------------------------------------------------------------------
# Compression
# --------------------------------------------------------------------------

def test_csv_gz(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "a,b\n1,x\n2,y\n", comp="gz")
    _, rows = ok("SELECT a, b FROM t ORDER BY a", data=d)
    assert_ordered(rows, [(1, "x"), (2, "y")])


def test_csv_bz2(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "a,b\n1,x\n2,y\n", comp="bz2")
    _, rows = ok("SELECT b FROM t WHERE a = 2", data=d)
    assert_ordered(rows, [("y",)])


def test_tsv_gz(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.tsv", "a\tb\n1\tx y\n2\tz\n", comp="gz")
    _, rows = ok("SELECT a, b FROM t ORDER BY a DESC", data=d)
    assert_ordered(rows, [(2, "z"), (1, "x y")])


def test_tsv_bz2(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.tsv", "a\tb\n1\tx\n2\tz\n", comp="bz2")
    _, rows = ok("SELECT COUNT(*) AS n FROM t", data=d)
    assert_ordered(rows, [(2,)])


def test_json_gz(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "j.json", json.dumps({"a": [1, 2, 3], "b": ["p", None, "r"]}), comp="gz")
    _, rows = ok("SELECT a, b FROM j ORDER BY a", data=d)
    assert_ordered(rows, [(1, "p"), (2, "NULL"), (3, "r")])


def test_jsonl_bz2(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "j.jsonl", '{"a": 5, "b": "q"}\n{"a": 6, "b": "s"}\n', comp="bz2")
    _, rows = ok("SELECT b FROM j WHERE a = 6", data=d)
    assert_ordered(rows, [("s",)])


def test_compressed_file_in_nested_dir_with_dotted_name(tmp_path):
    d = _mkdir(tmp_path)
    (d / "sub").mkdir()
    _write(d / "sub" / "sales.2024.csv", "region,amount\nnorth,3\nnorth,4\n", comp="gz")
    _, rows = ok("SELECT region, SUM(amount) AS s FROM sub.sales_2024 GROUP BY region", data=d)
    assert_ordered(rows, [("north", 7)])


# --------------------------------------------------------------------------
# Same table name across several suffixes / compressions
# --------------------------------------------------------------------------

def test_same_name_across_all_formats_combined(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "id,v\n1,a\n")
    _write(d / "t.csv", "id,v\n2,b\n", comp="gz")
    _write(d / "t.tsv", "id\tv\n3\tc\n", comp="bz2")
    _write(d / "t.json", json.dumps({"id": [4], "v": ["d"]}))
    _write(d / "t.jsonl", '{"id": 5, "v": "e"}\n', comp="gz")
    shutil.copy(FMT / "stock.parquet", d / "other.parquet")
    _, rows = ok("SELECT id, v FROM t ORDER BY id", data=d)
    assert_ordered(rows, [(1, "a"), (2, "b"), (3, "c"), (4, "d"), (5, "e")])


def test_same_name_combined_aggregate(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "m.csv", "g,x\nA,1\nB,2\n")
    _write(d / "m.tsv", "g\tx\nA\t10\nB\t20\n", comp="gz")
    _, rows = ok("SELECT g, SUM(x) AS s FROM m GROUP BY g ORDER BY g", data=d)
    assert_ordered(rows, [("A", 11), ("B", 22)])


def test_same_name_different_columns_is_error(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "id,v\n1,a\n")
    _write(d / "t.tsv", "id\tw\n2\tb\n")
    res = run("SELECT id FROM t", data=d)
    assert res.returncode != 0
    assert res.stderr.strip() != ""


def test_same_name_extra_column_is_error(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "id,v\n1,a\n")
    _write(d / "t.json", json.dumps({"id": [2], "v": ["b"], "extra": [0]}))
    assert run("SELECT id FROM t", data=d).returncode != 0


def test_same_name_compressed_vs_plain_mismatch_is_error(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "id,v\n1,a\n")
    _write(d / "t.csv", "id\n2\n", comp="bz2")
    assert run("SELECT id FROM t", data=d).returncode != 0


def test_parquet_vs_csv_column_mismatch_is_error(tmp_path):
    d = _mkdir(tmp_path)
    shutil.copy(FMT / "users.parquet", d / "users.parquet")
    _write(d / "users.csv", "id,first_name\n1,Rori\n")
    assert run("SELECT id FROM users", data=d).returncode != 0


def test_unsupported_extensions_still_ignored(tmp_path):
    d = _mkdir(tmp_path)
    _write(d / "t.csv", "a\n1\n")
    _write(d / "t.txt", "a\n9\n")
    _write(d / "t.txt", "a\n8\n", comp="gz")
    (d / "t.zip").write_bytes(b"PK\x03\x04garbage")
    _, rows = ok("SELECT a FROM t", data=d)
    assert_ordered(rows, [(1,)])


def test_out_csv_from_parquet(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT sku, qty FROM stock ORDER BY sku", data=FMT, out=out)
    assert res.returncode == 0, res.stderr
    text = out.read_text().splitlines()
    assert text[0] == "sku,qty"
    assert text[1] == "A1,3"
    assert text[2] == "B2,10"
    assert len(text) == 5
