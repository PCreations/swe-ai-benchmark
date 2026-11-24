"""Acceptance tests for checkpoint 2: multiple file formats and compression.

Supported formats: CSV, Parquet, TSV, JSON (column-oriented object), JSONL,
each optionally compressed with gz or bz2. Files that share a table name but
differ in suffix/compression are combined into one table, and must have the
exact same columns (otherwise it is an error).

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query> [--out <file>]
"""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data_formats"
MISMATCH = HERE / "data_formats_mismatch"
TIMEOUT = 50


def run(sql, data=DATA, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"

    def cells(line):
        s = line.strip()
        assert s.startswith("|") and s.endswith("|"), f"bad row: {line!r}"
        return [c.strip() for c in s[1:-1].split("|")]

    header = cells(lines[0])
    sep = cells(lines[1])
    assert len(sep) == len(header)
    for c in sep:
        assert c and set(c) <= set("-:"), f"bad separator row: {lines[1]!r}"
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    v = str(v).strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return round(f, 6)


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=DATA):
    res = run(sql, data=data)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def assert_unordered(rows, expected):
    assert sorted(norm_rows(rows), key=repr) == sorted(norm_rows(expected), key=repr)


def assert_ordered(rows, expected):
    assert norm_rows(rows) == norm_rows(expected)


# ---------------------------------------------------------------- spec examples

def test_spec_csv_and_parquet_same_name_group_by():
    header, rows = query(
        'SELECT country, COUNT(*) as "People"\n'
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert_unordered(rows, [("AR", "3"), ("FR", "1")])


def test_spec_distinct_car_limit_1():
    header, rows = query("SELECT DISTINCT car\nFROM users\nLIMIT 1")
    assert header == ["car"]
    assert_ordered(rows, [("Chevy",)])


def test_spec_json_column_oriented_select_star():
    header, rows = query("SELECT * FROM data")
    assert header == ["name", "country"]
    assert_ordered(rows, [("A", "AR"), ("B", "NULL"), ("NULL", "AR")])


# ---------------------------------------------------------------- csv + parquet union

def test_csv_and_parquet_union_count():
    header, rows = query("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert_ordered(rows, [("17",)])


def test_parquet_rows_are_queryable_with_numeric_where():
    header, rows = query("SELECT first_name FROM users WHERE id >= 45 AND id < 48 ORDER BY id")
    assert header == ["first_name"]
    assert_ordered(rows, [("Cristabel",), ("Joice",), ("Wilden",)])


def test_union_order_by_spans_both_files():
    header, rows = query("SELECT id, first_name FROM users WHERE country = 'CH' ORDER BY id DESC")
    assert_ordered(rows, [("45", "Cristabel"), ("3", "Sheilah")])


def test_parquet_null_printed_as_NULL():
    header, rows = query("SELECT first_name, phone FROM users WHERE id = 48")
    assert header == ["first_name", "phone"]
    assert_ordered(rows, [("Irita", "NULL")])


def test_union_group_by_all_countries():
    header, rows = query("SELECT country, COUNT(*) AS c FROM users GROUP BY country")
    assert_unordered(
        rows, [("AR", "11"), ("CH", "2"), ("DE", "2"), ("FR", "1"), ("NULL", "1")]
    )


# ---------------------------------------------------------------- parquet alone

def test_parquet_float_column_aggregates():
    header, rows = query("SELECT SUM(price) AS s, MAX(qty) AS m, COUNT(price) AS c FROM products")
    assert header == ["s", "m", "c"]
    assert_ordered(rows, [("19.75", "4", "3")])


def test_parquet_float_comparison():
    header, rows = query("SELECT sku FROM products WHERE price > 5 ORDER BY sku")
    assert_ordered(rows, [("B2",), ("C3",)])


# ---------------------------------------------------------------- tsv

def test_tsv_select_star_commas_are_data():
    header, rows = query("SELECT * FROM items ORDER BY item_id")
    assert header == ["item_id", "label", "weight"]
    assert_ordered(
        rows,
        [("1", "Bolt, small", "5"), ("2", "Nut", "12"), ("3", "Washer, flat", "NULL"), ("4", "Screw", "30")],
    )


def test_tsv_numeric_comparison():
    header, rows = query("SELECT label FROM items WHERE weight > 9 ORDER BY weight")
    assert_ordered(rows, [("Nut",), ("Screw",)])


def test_tsv_in_subdirectory_dotted_name():
    header, rows = query("SELECT sku, onhand FROM sub.stock ORDER BY sku")
    assert header == ["sku", "onhand"]
    assert_ordered(rows, [("A1", "7"), ("B2", "0")])


# ---------------------------------------------------------------- json / jsonl

def test_json_where_includes_null_valued_rows():
    header, rows = query("SELECT name FROM data WHERE country = 'AR' ORDER BY name")
    # NULL name row is included; ordering of NULL relative to 'A' is not asserted
    assert sorted(r[0] for r in rows) == ["A", "NULL"]


def test_jsonl_records():
    header, rows = query("SELECT pid, name, age FROM people ORDER BY pid")
    assert header == ["pid", "name", "age"]
    assert_ordered(
        rows, [("1", "Ana", "30"), ("2", "Ben", "25"), ("3", "Cid", "NULL"), ("4", "Dee", "41")]
    )


def test_jsonl_numeric_where_and_aggregate():
    header, rows = query("SELECT COUNT(age) AS c, SUM(age) AS s FROM people WHERE age > 26")
    assert_ordered(rows, [("2", "71")])


# ---------------------------------------------------------------- compression

def test_gzip_csv_bz2_tsv_gzip_jsonl_same_name_union():
    header, rows = query("SELECT order_id, sku, amount FROM orders ORDER BY order_id")
    assert header == ["order_id", "sku", "amount"]
    assert_ordered(
        rows,
        [("1", "A1", "100"), ("2", "B2", "250"), ("3", "C3", "75"), ("4", "A1", "40"), ("5", "D4", "10")],
    )


def test_compressed_union_group_by_sum():
    header, rows = query("SELECT sku, SUM(amount) AS total FROM orders GROUP BY sku")
    assert_unordered(rows, [("A1", "140"), ("B2", "250"), ("C3", "75"), ("D4", "10")])


def test_bz2_csv():
    header, rows = query("SELECT kind, COUNT(*) AS n FROM events GROUP BY kind")
    assert header == ["kind", "n"]
    assert_unordered(rows, [("click", "2"), ("view", "1")])


def test_gz_tsv():
    header, rows = query("SELECT lid FROM logs WHERE level = 'INFO' ORDER BY lid")
    assert_ordered(rows, [("1",), ("3",)])


def test_bz2_json():
    header, rows = query("SELECT player, score FROM scores ORDER BY score DESC LIMIT 2")
    assert header == ["player", "score"]
    assert_ordered(rows, [("p2", "30"), ("p3", "20")])


# ---------------------------------------------------------------- cross-format joins / out

def test_join_compressed_jsonl_with_parquet():
    header, rows = query(
        "SELECT o.order_id, p.price FROM orders AS o INNER JOIN products AS p "
        "ON o.sku = p.sku WHERE p.price > 5 ORDER BY o.order_id"
    )
    assert header == ["order_id", "price"]
    assert_ordered(rows, [("2", "10.0"), ("3", "7.25")])


def test_join_tsv_subdir_with_parquet():
    header, rows = query(
        "SELECT s.sku, p.qty FROM sub.stock AS s INNER JOIN products AS p ON s.sku = p.sku ORDER BY s.sku"
    )
    assert_ordered(rows, [("A1", "3"), ("B2", "1")])


def test_out_csv_from_parquet_union(tmp_path):
    out = tmp_path / "res.csv"
    res = run("SELECT id, first_name FROM users WHERE id > 45 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["id", "first_name"]
    assert norm_rows(data[1:]) == norm_rows(
        [("46", "Joice"), ("47", "Wilden"), ("48", "Irita"), ("49", "Juanita"), ("50", "Olivia")]
    )


# ---------------------------------------------------------------- column mismatch

def test_same_name_extra_column_is_error():
    res = run("SELECT id FROM things", data=MISMATCH)
    assert res.returncode != 0
    assert "| id" not in res.stdout


def test_same_name_different_column_name_is_error():
    res = run("SELECT id FROM widgets", data=MISMATCH)
    assert res.returncode != 0
    assert "| id" not in res.stdout
