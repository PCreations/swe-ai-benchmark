"""Acceptance tests for query_files.py (checkpoint 1).

Only the public CLI is used:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import csv
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data" / "data"          # users.csv + payments/pampas.csv
EXTRA = HERE / "data" / "extra"        # customers.csv + orders/q1.2024.csv
QUERY_FILE = HERE / "data" / "query.sql"

SEP_RE = re.compile(r"^\|?[\s:\-|]+\|?$")


def run(sql, data=DATA, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


def parse_md(stdout):
    """Parse a markdown table from stdout into (header, rows)."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, "no markdown table found in stdout:\n" + stdout
    table = []
    for line in lines:
        if SEP_RE.match(line) and "-" in line:
            continue
        cells = line.strip()
        if cells.startswith("|"):
            cells = cells[1:]
        if cells.endswith("|"):
            cells = cells[:-1]
        table.append([c.strip() for c in cells.split("|")])
    return table[0], table[1:]


def ok(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def as_set(rows):
    return sorted(tuple(r) for r in rows)


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_example_distinct_like_from_sql_file():
    header, rows = ok(QUERY_FILE)
    assert header == ["country"]
    assert as_set(rows) == [("AR",), ("FR",)]


def test_example_distinct_like_raw_query():
    header, rows = ok("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'")
    assert header == ["country"]
    assert as_set(rows) == [("AR",), ("FR",)]


def test_example_group_by_count_with_quoted_alias():
    header, rows = ok(
        'SELECT country, COUNT(*) as "People"\n'
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert as_set(rows) == [("AR", "3"), ("FR", "1")]


JOIN_GROUP = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)

EXPECTED_SPENT_DESC = [
    ["4", "335.93", "Teodor"],
    ["33", "108.96", "Osmond"],
    ["3", "74.46", "Sheilah"],
    ["19", "54.97", "Darryl"],
    ["31", "53.47", "Othilia"],
    ["2", "48.97", "Darin"],
    ["5", "39.48", "Mirelle"],
    ["32", "6.78", "Gaylene"],
    ["1", "5.49", "Rori"],
]


def test_example_nested_table_inner_join_group_sum():
    header, rows = ok(JOIN_GROUP)
    assert header == ["id", "spent", "first_name"]
    assert as_set(rows) == as_set(EXPECTED_SPENT_DESC)


def test_example_order_by_alias_desc():
    header, rows = ok(JOIN_GROUP + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert rows == EXPECTED_SPENT_DESC


def test_example_out_csv_written_and_stdout_printed(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_GROUP + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_md(res.stdout)
    assert md_rows == EXPECTED_SPENT_DESC
    assert out.exists()
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert len(data[0]) == 3
    assert data[1:] == EXPECTED_SPENT_DESC


def test_out_csv_header_matches_select_list_and_overwrites(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("garbage,that,should,be,replaced\n1,2,3,4,5\n6,7,8,9,10\n")
    res = run("SELECT first_name, id FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["first_name", "id"], ["Rori", "1"], ["Darin", "2"]]


def test_no_out_does_not_create_file(tmp_path):
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(DATA), "--sql", "SELECT id FROM users"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=60,
    )
    assert res.returncode == 0, res.stderr
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# Projection / ordering / paging
# --------------------------------------------------------------------------

def test_column_order_follows_select_list():
    header, rows = ok("SELECT car, id, first_name FROM users WHERE id = 3")
    assert header == ["car", "id", "first_name"]
    assert rows == [["Ford", "3", "Sheilah"]]


def test_leading_whitespace_in_query_is_ignored():
    header, rows = ok("   \n    SELECT id\n      FROM users\n   WHERE id = 1")
    assert header == ["id"]
    assert rows == [["1"]]


def test_integer_order_is_numeric_and_limit_offset():
    header, rows = ok("SELECT id FROM users ORDER BY id DESC LIMIT 3 OFFSET 2")
    assert header == ["id"]
    assert rows == [["48"], ["47"], ["46"]]


def test_limit_only():
    _, rows = ok("SELECT id FROM users ORDER BY id LIMIT 4")
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_limit_zero_returns_header_only(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT id, first_name FROM users LIMIT 0", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        assert list(csv.reader(f)) == [["id", "first_name"]]


def test_order_by_multiple_items_asc_desc():
    _, rows = ok(
        "SELECT country, first_name FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, first_name ASC"
    )
    assert rows == [
        ["DE", "Joice"],
        ["DE", "Willard"],
        ["CH", "Cristabel"],
        ["CH", "Sheilah"],
    ]


def test_order_by_qualified_column_with_alias_table():
    _, rows = ok("SELECT u.first_name FROM users AS u WHERE u.id > 45 ORDER BY u.id")
    assert rows == [["Joice"], ["Wilden"], ["Irita"], ["Juanita"], ["Olivia"]]


# --------------------------------------------------------------------------
# WHERE boolean expressions
# --------------------------------------------------------------------------

def test_where_and_or_not_parentheses():
    _, rows = ok(
        "SELECT id FROM users "
        "WHERE (car = 'Ford' OR car = 'Toyota') AND NOT country = 'AR' ORDER BY id"
    )
    assert rows == [["3"], ["46"]]


@pytest.mark.parametrize(
    "cond,expected",
    [
        ("id = 19", ["19"]),
        ("id != 1 AND id < 4", ["2", "3"]),
        ("id < 3", ["1", "2"]),
        ("id <= 3", ["1", "2", "3"]),
        ("id > 48", ["49", "50"]),
        ("id >= 48", ["48", "49", "50"]),
    ],
)
def test_where_comparison_operators(cond, expected):
    _, rows = ok(f"SELECT id FROM users WHERE {cond} ORDER BY id")
    assert [r[0] for r in rows] == expected


def test_where_like_prefix_pattern():
    _, rows = ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%' ORDER BY first_name")
    assert rows == [["Darin"], ["Darryl"]]


def test_where_string_equality_and_float_comparison():
    _, rows = ok(
        "SELECT product, price FROM payments.pampas WHERE price > 60 ORDER BY price DESC"
    )
    assert rows == [["CPU", "99.99"], ["GPU", "69.99"]]


def test_keywords_are_case_insensitive():
    _, rows = ok("select first_name from users where id = 2 and country = 'AR'")
    assert rows == [["Darin"]]


# --------------------------------------------------------------------------
# Aggregates / GROUP BY / HAVING
# --------------------------------------------------------------------------

def test_count_star_vs_count_column_skips_nulls():
    header, rows = ok("SELECT COUNT(*) AS n, COUNT(country) AS c FROM users")
    assert header == ["n", "c"]
    assert rows == [["17", "16"]]


def test_min_max_sum_aggregates():
    header, rows = ok(
        "SELECT MIN(price) AS lo, MAX(price) AS hi, SUM(id) AS s FROM payments.pampas WHERE id = 4"
    )
    assert header == ["lo", "hi", "s"]
    assert rows == [["5.99", "99.99", "32"]]


def test_group_by_having_count():
    _, rows = ok(
        "SELECT country, COUNT(*) AS n FROM users GROUP BY country HAVING COUNT(*) >= 2 "
        "ORDER BY n DESC, country"
    )
    assert rows == [["AR", "11"], ["CH", "2"], ["DE", "2"]]


def test_having_with_boolean_ops_on_aggregates():
    _, rows = ok(
        "SELECT id, COUNT(*) AS n, SUM(price) AS total FROM payments.pampas "
        "GROUP BY id HAVING COUNT(*) > 3 AND NOT SUM(price) > 100 ORDER BY id"
    )
    assert rows == [["3", "4", "74.46"]]


def test_group_by_null_key_prints_null():
    _, rows = ok(
        "SELECT country, COUNT(*) AS n FROM users WHERE car = 'Ferarri' GROUP BY country ORDER BY n DESC"
    )
    assert as_set(rows) == as_set([["AR", "3"], ["CH", "1"], ["NULL", "1"]])
    assert rows[0] == ["AR", "3"]


# --------------------------------------------------------------------------
# NULL handling
# --------------------------------------------------------------------------

def test_empty_field_printed_as_null():
    _, rows = ok("SELECT first_name, country FROM users WHERE id = 4")
    assert rows == [["Teodor", "NULL"]]


# --------------------------------------------------------------------------
# Joins (with nested table whose filename contains a dot)
# --------------------------------------------------------------------------

def test_nested_table_with_dot_in_filename():
    header, rows = ok("SELECT oid, amount FROM orders.q1_2024 ORDER BY oid", data=EXTRA)
    assert header == ["oid", "amount"]
    assert rows == [["10", "100"], ["11", "50"], ["12", "25"], ["13", "7"]]


def test_non_csv_files_ignored():
    _, rows = ok("SELECT COUNT(*) AS n FROM customers", data=EXTRA)
    assert rows == [["3"]]


def test_inner_join():
    _, rows = ok(
        "SELECT c.name, o.oid FROM customers AS c INNER JOIN orders.q1_2024 AS o ON c.cid = o.cid",
        data=EXTRA,
    )
    assert as_set(rows) == as_set([["Ann", "10"], ["Ann", "11"], ["Bob", "12"]])


def test_left_join_unmatched_is_null():
    _, rows = ok(
        "SELECT c.name, o.oid FROM customers AS c LEFT JOIN orders.q1_2024 AS o ON c.cid = o.cid",
        data=EXTRA,
    )
    assert as_set(rows) == as_set([["Ann", "10"], ["Ann", "11"], ["Bob", "12"], ["Cid", "NULL"]])


def test_right_join_unmatched_is_null():
    _, rows = ok(
        "SELECT c.name, o.oid FROM customers AS c RIGHT JOIN orders.q1_2024 AS o ON c.cid = o.cid",
        data=EXTRA,
    )
    assert as_set(rows) == as_set([["Ann", "10"], ["Ann", "11"], ["Bob", "12"], ["NULL", "13"]])


def test_full_join_both_sides_unmatched():
    _, rows = ok(
        "SELECT c.name, o.oid FROM customers AS c FULL JOIN orders.q1_2024 AS o ON c.cid = o.cid",
        data=EXTRA,
    )
    assert as_set(rows) == as_set(
        [["Ann", "10"], ["Ann", "11"], ["Bob", "12"], ["Cid", "NULL"], ["NULL", "13"]]
    )


def test_join_with_group_by_and_where():
    _, rows = ok(
        "SELECT c.name, SUM(o.amount) AS total FROM customers AS c "
        "LEFT JOIN orders.q1_2024 AS o ON c.cid = o.cid "
        "WHERE c.cid < 3 GROUP BY c.name ORDER BY total DESC",
        data=EXTRA,
    )
    assert rows == [["Ann", "150"], ["Bob", "25"]]


# --------------------------------------------------------------------------
# Invalid queries
# --------------------------------------------------------------------------

def test_non_grouped_column_is_error():
    res = run(
        "SELECT p.id, sum(p.price) as spent, u.first_name "
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id "
        "GROUP BY p.id"
    )
    assert res.returncode != 0


def test_unknown_table_is_error():
    res = run("SELECT id FROM no_such_table")
    assert res.returncode != 0


def test_aggregate_in_where_is_error():
    res = run("SELECT country FROM users WHERE COUNT(*) > 1 GROUP BY country")
    assert res.returncode != 0
