"""Acceptance tests for checkpoint 2: multiple file formats & compression.

Formats: CSV, TSV, Parquet, JSON (column-oriented object), JSONL (one record
per line), each optionally compressed with gz or bz2. Files sharing the same
name (ignoring suffix/compression) form a single table and must have exactly
the same columns.

Data under data/formats/ (generated once and committed as static files).
"""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

from test_query_files import SCRIPT, ROOT, parse_md, as_set

FMT = Path(__file__).resolve().parent / "data" / "formats"

ALL_USERS = [
    ("1", "Rori", "AR"), ("2", "Darin", "AR"), ("3", "Sheilah", "CH"),
    ("4", "Teodor", "NULL"), ("5", "Mirelle", "AR"), ("19", "Darryl", "FR"),
    ("31", "Othilia", "AR"), ("32", "Gaylene", "AR"), ("33", "Osmond", "AR"),
    ("43", "Willard", "DE"), ("44", "Brady", "AR"), ("45", "Cristabel", "CH"),
    ("46", "Joice", "DE"), ("47", "Wilden", "AR"), ("48", "Irita", "AR"),
    ("49", "Juanita", "AR"), ("50", "Olivia", "AR"),
]
ALL_IDS_ORDERED = [r[0] for r in ALL_USERS]


def run(sql, data, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


def ok(sql, data, **kw):
    res = run(sql, data, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


# --------------------------------------------------------------------------
# Spec examples: users.csv + users.parquet form one table
# --------------------------------------------------------------------------

def test_spec_csv_plus_parquet_group_by():
    header, rows = ok(
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country",
        FMT / "split",
    )
    assert header == ["country", "People"]
    assert as_set(rows) == [("AR", "3"), ("FR", "1")]


def test_spec_distinct_limit_one():
    header, rows = ok("SELECT DISTINCT car\nFROM users\nLIMIT 1", FMT / "split")
    assert header == ["car"]
    assert len(rows) == 1
    assert rows[0][0] in {"Chevy", "Ferarri", "Ford", "Toyota", "Dodge", "Honda", "Mazda"}


def test_csv_plus_parquet_union_contains_all_rows():
    header, rows = ok("SELECT id, first_name, country FROM users ORDER BY id", FMT / "split")
    assert header == ["id", "first_name", "country"]
    assert [tuple(r) for r in rows] == ALL_USERS


def test_csv_plus_parquet_count_and_null_from_parquet():
    _, rows = ok("SELECT COUNT(*) AS n, COUNT(phone) AS p FROM users", FMT / "split")
    assert rows == [["17", "16"]]
    _, rows = ok("SELECT first_name, phone FROM users WHERE id = 48", FMT / "split")
    assert rows == [["Irita", "NULL"]]


def test_csv_plus_parquet_where_spans_both_files():
    _, rows = ok("SELECT first_name FROM users WHERE id >= 30 AND id <= 34 ORDER BY id",
                 FMT / "split")
    assert rows == [["Othilia"], ["Gaylene"], ["Osmond"]]


# --------------------------------------------------------------------------
# JSON spec example
# --------------------------------------------------------------------------

def test_spec_json_select_star_with_nulls():
    header, rows = ok("SELECT * FROM data", FMT / "json")
    assert header == ["name", "country"]
    assert rows == [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]]


def test_json_is_null_and_count():
    _, rows = ok("SELECT COUNT(*) AS n, COUNT(name) AS c FROM data", FMT / "json")
    assert rows == [["3", "2"]]


# --------------------------------------------------------------------------
# Each single format / compression yields the full users table
# --------------------------------------------------------------------------

SINGLE_DIRS = ["parquet", "tsv", "json", "jsonl", "gz", "bz2", "tsvgz", "jsonbz2", "jsonlgz"]


@pytest.mark.parametrize("sub", SINGLE_DIRS)
def test_single_format_full_table(sub):
    header, rows = ok("SELECT id, first_name, country FROM users ORDER BY id", FMT / sub)
    assert header == ["id", "first_name", "country"]
    assert [tuple(r) for r in rows] == ALL_USERS


@pytest.mark.parametrize("sub", SINGLE_DIRS)
def test_single_format_numeric_ordering_and_group_by(sub):
    # id must be numeric: 5 < 19 < 31 (string ordering would differ)
    _, rows = ok("SELECT id FROM users WHERE id < 40 ORDER BY id DESC", FMT / sub)
    assert [r[0] for r in rows] == ["33", "32", "31", "19", "5", "4", "3", "2", "1"]
    _, rows = ok(
        'SELECT country, COUNT(*) as "People" FROM users '
        "WHERE users.job LIKE '%Assistant%' GROUP BY users.country",
        FMT / sub,
    )
    assert as_set(rows) == [("AR", "3"), ("FR", "1")]


@pytest.mark.parametrize("sub", SINGLE_DIRS)
def test_single_format_null_values(sub):
    _, rows = ok("SELECT first_name, country, phone FROM users WHERE id = 4 OR id = 48 ORDER BY id",
                 FMT / sub)
    assert rows == [["Teodor", "NULL", "TCL"], ["Irita", "AR", "NULL"]]


def test_tsv_values_containing_commas_are_kept():
    _, rows = ok("SELECT job FROM users WHERE id = 2", FMT / "tsv")
    assert rows == [["Marketing, Assistant"]]


# --------------------------------------------------------------------------
# Mixed formats + compressions in one directory, nested compressed table
# --------------------------------------------------------------------------

def test_multi_format_union_all_rows():
    header, rows = ok("SELECT id, first_name, country FROM users ORDER BY id", FMT / "multi")
    assert header == ["id", "first_name", "country"]
    assert [tuple(r) for r in rows] == ALL_USERS


def test_multi_format_aggregates():
    _, rows = ok("SELECT COUNT(*) AS n, COUNT(country) AS c, MIN(id) AS lo, MAX(id) AS hi FROM users",
                 FMT / "multi")
    assert rows == [["17", "16", "1", "50"]]


def test_multi_format_group_by_across_files():
    _, rows = ok("SELECT car, COUNT(*) AS n FROM users GROUP BY car ORDER BY n DESC, car",
                 FMT / "multi")
    assert rows == [["Ferarri", "5"], ["Ford", "4"], ["Chevy", "2"], ["Mazda", "2"],
                    ["Toyota", "2"], ["Dodge", "1"], ["Honda", "1"]]


def test_nested_compressed_jsonl_with_dotted_name_and_join():
    header, rows = ok(
        "SELECT u.first_name, COUNT(*) AS n, MAX(p.price) AS top\n"
        "FROM payments.q1_2024 AS p INNER JOIN users AS u ON p.id = u.id\n"
        "GROUP BY u.first_name ORDER BY u.first_name",
        FMT / "multi",
    )
    assert header == ["first_name", "n", "top"]
    assert rows == [["Darin", "1", "8.99"], ["Olivia", "1", "1.5"],
                    ["Osmond", "1", "108.96"], ["Teodor", "2", "49.99"]]


def test_multi_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT id, first_name FROM users WHERE id > 45 ORDER BY id", FMT / "multi", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["id", "first_name"], ["46", "Joice"], ["47", "Wilden"], ["48", "Irita"],
                    ["49", "Juanita"], ["50", "Olivia"]]


# --------------------------------------------------------------------------
# Column mismatch between same-named files is an error
# --------------------------------------------------------------------------

@pytest.mark.parametrize("sub", ["mismatch", "mismatch_extra"])
def test_same_name_different_columns_is_error(sub):
    res = run("SELECT * FROM users", FMT / sub)
    assert res.returncode != 0
    assert res.stderr.strip() != ""
    assert "|" not in res.stdout
