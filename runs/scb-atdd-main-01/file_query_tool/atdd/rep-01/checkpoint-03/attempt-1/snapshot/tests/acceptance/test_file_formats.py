"""Checkpoint 2: Parquet / TSV / JSON / JSONL inputs and gz/bz2 compression.

Fixtures live in ``data_formats/`` (regenerate with ``make_fixtures.py``).
"""
from pathlib import Path

import pytest

from test_query_files import query, run

FMT = Path(__file__).resolve().parent / "data_formats"
MIXED = FMT / "mixed"
EACH = FMT / "each"
UNION = FMT / "union"


# ---------------------------------------------------------------- spec examples

def test_spec_group_by_over_csv_and_parquet():
    sql = (
        "SELECT country, COUNT(*) as \"People\"\n"
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    header, rows = query(sql, data=MIXED)
    assert header == ["country", "People"]
    assert sorted(rows) == [["AR", "3"], ["FR", "1"]]


def test_spec_distinct_limit_one():
    header, rows = query("SELECT DISTINCT car\nFROM users\nLIMIT 1", data=MIXED)
    assert header == ["car"]
    assert rows == [["Chevy"]]


def test_spec_json_column_oriented():
    header, rows = query("SELECT * FROM data", data=FMT / "json_example")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


# ---------------------------------------------------------------- csv + parquet union

def test_csv_and_parquet_rows_are_combined():
    _, rows = query("SELECT COUNT(*) AS n FROM users", data=MIXED)
    assert rows == [["17"]]


def test_parquet_rows_filter_and_order_numerically():
    _, rows = query(
        "SELECT id, first_name FROM users WHERE id > 40 AND id < 46 ORDER BY id DESC",
        data=MIXED,
    )
    assert rows == [["45", "Cristabel"], ["44", "Brady"], ["43", "Willard"]]


def test_parquet_null_prints_null():
    _, rows = query("SELECT first_name, phone FROM users WHERE id = 48", data=MIXED)
    assert rows == [["Irita", "NULL"]]


def test_parquet_null_is_null_in_group_by():
    _, rows = query(
        "SELECT phone, COUNT(*) AS n FROM users WHERE id >= 47 "
        "GROUP BY phone ORDER BY phone",
        data=MIXED,
    )
    assert sorted(rows) == sorted([["NULL", "1"], ["Maxon", "1"], ["Motorola", "1"],
                                   ["Samsung", "1"]])


def test_nested_parquet_join_with_mixed_table():
    sql = (
        "SELECT u.first_name, SUM(o.amount) AS total "
        "FROM shop.orders AS o INNER JOIN users AS u ON o.user_id = u.id "
        "GROUP BY u.first_name ORDER BY total DESC"
    )
    header, rows = query(sql, data=MIXED)
    assert header == ["first_name", "total"]
    assert rows == [["Osmond", "25"], ["Rori", "15"], ["Irita", "7"], ["Darin", "3"]]


# ---------------------------------------------------------------- each format

SMALL_ROWS = [["1", "Ann", "Rome, IT"], ["2", "Bob", "NULL"], ["3", "Cy", "Paris"]]

EACH_TABLES = [
    "t_csv_gz",
    "t_csv_bz2",
    "t_tsv",
    "t_tsv_gz",
    "t_tsv_bz2",
    "t_json",
    "t_json_gz",
    "t_json_bz2",
    "t_json_records",
    "t_jsonl",
    "t_jsonl_gz",
    "t_jsonl_bz2",
    "t_parquet",
    "sub.t_nested",
]


@pytest.mark.parametrize("table", EACH_TABLES)
def test_each_format_select_star(table):
    header, rows = query(f"SELECT * FROM {table} ORDER BY id", data=EACH)
    assert header == ["id", "name", "city"]
    assert rows == SMALL_ROWS


@pytest.mark.parametrize("table", EACH_TABLES)
def test_each_format_numeric_where_and_aggregate(table):
    _, rows = query(
        f"SELECT COUNT(*) AS n, SUM(id) AS s FROM {table} WHERE id >= 2", data=EACH
    )
    assert rows == [["2", "5"]]


@pytest.mark.parametrize("table", EACH_TABLES)
def test_each_format_empty_or_null_cell_is_null(table):
    _, rows = query(
        f"SELECT city, COUNT(*) AS n FROM {table} GROUP BY city ORDER BY city",
        data=EACH,
    )
    assert rows == [["NULL", "1"], ["Paris", "1"], ["Rome, IT", "1"]]


def test_join_across_formats():
    sql = (
        "SELECT a.name, b.city FROM t_parquet AS a "
        "INNER JOIN t_jsonl_bz2 AS b ON a.id = b.id "
        "WHERE a.id <> 2 ORDER BY a.id"
    )
    _, rows = query(sql, data=EACH)
    assert rows == [["Ann", "Rome, IT"], ["Cy", "Paris"]]


def test_out_csv_from_compressed_source(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT name FROM t_tsv_gz ORDER BY id", data=EACH, out=out)
    assert res.returncode == 0, res.stderr
    assert out.read_text().splitlines() == ["name", "Ann", "Bob", "Cy"]


# ---------------------------------------------------------------- same name, many files

def test_union_all_formats_and_compressions_same_table():
    _, rows = query("SELECT COUNT(*) AS n, SUM(qty) AS total FROM items", data=UNION)
    assert rows == [["8", "255"]]


def test_union_rows_from_every_file_visible():
    header, rows = query("SELECT sku, qty FROM items ORDER BY qty", data=UNION)
    assert header == ["sku", "qty"]
    assert rows == [
        ["a", "1"], ["b", "2"], ["c", "4"], ["d", "8"],
        ["e", "16"], ["f", "32"], ["g", "64"], ["h", "128"],
    ]


@pytest.mark.parametrize(
    "case",
    ["mismatch_name", "mismatch_extra", "mismatch_gz", "mismatch_tsv"],
)
def test_same_name_different_columns_is_error(case):
    res = run("SELECT * FROM people", data=FMT / case)
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
