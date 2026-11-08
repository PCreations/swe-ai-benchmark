"""Acceptance tests for query_files.py (checkpoint 1).

Tests only use the public CLI:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import csv
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"

SEP_CELL = re.compile(r"^:?-+:?$")


# --------------------------------------------------------------------------- helpers
def run(sql, data=DATA, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )


def parse_markdown(stdout):
    """Return (header, rows) from a markdown table printed on stdout."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table found in stdout:\n{stdout}"
    table = []
    for line in lines:
        inner = line[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        table.append([c.strip() for c in inner.split("|")])
    assert len(table) >= 2, "markdown table must have a separator row"
    header = table[0]
    assert all(SEP_CELL.match(c) for c in table[1]), f"bad separator row: {table[1]}"
    rows = table[2:]
    for r in rows:
        assert len(r) == len(header), f"row {r} does not match header {header}"
    return header, rows


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def same_value(actual, expected):
    expected = str(expected)
    if actual == expected:
        return True
    a, e = _num(actual), _num(expected)
    if a is not None and e is not None:
        return abs(a - e) < 1e-6
    return False


def _sort_key(r):
    return [(_num(x) is None, _num(x) or 0.0, x) for x in r]


def assert_rows(actual, expected, ordered=True):
    expected = [[str(x) for x in r] for r in expected]
    assert len(actual) == len(expected), f"got {actual}, expected {expected}"
    if not ordered:
        actual = sorted(actual, key=_sort_key)
        expected = sorted(expected, key=_sort_key)
    for a, e in zip(actual, expected):
        assert len(a) == len(e), f"got row {a}, expected {e}"
        assert all(same_value(x, y) for x, y in zip(a, e)), (
            f"got row {a}, expected {e}\nall: {actual}"
        )


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    return parse_markdown(res.stdout)


SPENT = [
    [1, "5.49", "Rori"],
    [2, "48.97", "Darin"],
    [3, "74.46", "Sheilah"],
    [4, "335.93", "Teodor"],
    [5, "39.48", "Mirelle"],
    [19, "54.97", "Darryl"],
    [31, "53.47", "Othilia"],
    [32, "6.78", "Gaylene"],
    [33, "108.96", "Osmond"],
]
SPENT_DESC = sorted(SPENT, key=lambda r: -float(r[1]))

JOIN_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""


# --------------------------------------------------------------------------- spec examples
def test_distinct_with_like_from_sql_file(tmp_path):
    sql_file = tmp_path / "query.sql"
    sql_file.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query(sql_file)
    assert header == ["country"]
    assert_rows(rows, [["AR"], ["FR"]], ordered=False)


def test_group_by_count_with_quoted_alias():
    header, rows = query(
        """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    )
    assert header == ["country", "People"]
    assert_rows(rows, [["AR", 3], ["FR", 1]], ordered=False)


def test_inner_join_nested_table_sum():
    header, rows = query(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT, ordered=False)


def test_order_by_alias_desc():
    header, rows = query(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT_DESC, ordered=True)


def test_out_file_written_as_csv(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    assert out.exists()
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert_rows(data[1:], SPENT_DESC, ordered=True)
    header, rows = parse_markdown(res.stdout)
    assert len(rows) == 9


def test_out_file_overwritten(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("garbage,data\n1,2\n3,4\n5,6\n")
    res = run("SELECT id, first_name FROM users WHERE id < 3 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


def test_out_file_in_new_location(tmp_path):
    out = tmp_path / "result.csv"
    res = run("SELECT carrier FROM shipments_2024 WHERE id = 2", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        assert list(csv.reader(f)) == [["carrier"], ["UPS"]]


# --------------------------------------------------------------------------- basic select
def test_select_columns_in_select_list_order():
    header, rows = query("SELECT first_name, id FROM users WHERE id = 3")
    assert header == ["first_name", "id"]
    assert_rows(rows, [["Sheilah", 3]])


def test_select_star():
    header, rows = query("SELECT * FROM shipments_2024 ORDER BY id")
    assert header == ["id", "carrier"]
    assert_rows(rows, [[1, "DHL"], [2, "UPS"], [99, "FedEx"]])


def test_leading_whitespace_and_lowercase_keywords():
    header, rows = query("   \n   select first_name from users where id = 19")
    assert header == ["first_name"]
    assert_rows(rows, [["Darryl"]])


def test_raw_sql_vs_file_same_result(tmp_path):
    sql = "SELECT id, car FROM users WHERE country = 'CH' ORDER BY id"
    f = tmp_path / "q.sql"
    f.write_text(sql)
    header, rows = query(sql)
    assert header == ["id", "car"]
    assert_rows(rows, [[3, "Ford"], [45, "Ferarri"]])
    assert query(f) == (header, rows)


def test_table_name_dot_in_filename_replaced_with_underscore():
    header, rows = query("SELECT carrier FROM shipments_2024 WHERE id = 99")
    assert header == ["carrier"]
    assert_rows(rows, [["FedEx"]])


def test_non_csv_file_is_not_a_table():
    res = run("SELECT * FROM notes")
    assert res.returncode != 0


def test_unknown_table_is_error():
    res = run("SELECT * FROM does_not_exist")
    assert res.returncode != 0


def test_nested_directory_two_levels(tmp_path):
    d = tmp_path / "root" / "a" / "b"
    d.mkdir(parents=True)
    (d / "items.csv").write_text("k,v\nx,1\ny,2\n")
    header, rows = query("SELECT k FROM a.b.items WHERE v = 2", data=tmp_path / "root")
    assert header == ["k"]
    assert_rows(rows, [["y"]])


def test_empty_result_still_prints_header():
    header, rows = query("SELECT id, first_name FROM users WHERE country = 'ZZ'")
    assert header == ["id", "first_name"]
    assert rows == []


# --------------------------------------------------------------------------- where
def test_numeric_comparison_on_integer_column():
    header, rows = query("SELECT id FROM users WHERE id > 45 ORDER BY id")
    assert_rows(rows, [[46], [47], [48], [49], [50]])


def test_and_or_not_parentheses():
    header, rows = query(
        "SELECT first_name FROM users "
        "WHERE (country = 'CH' OR country = 'DE') AND NOT car = 'Ford' "
        "ORDER BY first_name"
    )
    assert_rows(rows, [["Cristabel"], ["Willard"]])


def test_comparison_operators():
    header, rows = query(
        "SELECT id, first_name FROM users "
        "WHERE id >= 33 AND id != 44 AND id <= 47 ORDER BY id"
    )
    assert_rows(
        rows,
        [[33, "Osmond"], [43, "Willard"], [45, "Cristabel"], [46, "Joice"], [47, "Wilden"]],
    )


def test_like_prefix():
    header, rows = query(
        "SELECT first_name FROM users WHERE first_name LIKE 'O%' ORDER BY first_name"
    )
    assert_rows(rows, [["Olivia"], ["Osmond"], ["Othilia"]])


def test_float_comparison():
    header, rows = query(
        "SELECT product, price FROM payments.pampas WHERE price > 50 ORDER BY price"
    )
    assert_rows(rows, [["TPU", "59.99"], ["GPU", "69.99"], ["CPU", "99.99"]])


# --------------------------------------------------------------------------- aggregates
def test_count_min_max_by_group():
    header, rows = query(
        "SELECT product, COUNT(*) AS n, MIN(price) AS lo, MAX(price) AS hi "
        "FROM payments.pampas GROUP BY product ORDER BY product"
    )
    assert header == ["product", "n", "lo", "hi"]
    assert_rows(
        rows,
        [
            ["CPU", 7, "3.49", "99.99"],
            ["GPU", 6, "3.99", "69.99"],
            ["HDMI", 7, "2.49", "49.99"],
            ["HDU", 5, "4.99", "30"],
            ["TPU", 5, "5.49", "59.99"],
        ],
    )


def test_having_with_aggregate():
    header, rows = query(
        "SELECT id, COUNT(*) AS n FROM payments.pampas "
        "GROUP BY id HAVING COUNT(*) >= 4 ORDER BY id"
    )
    assert header == ["id", "n"]
    assert_rows(rows, [[3, 4], [4, 8], [33, 4]])


def test_aggregate_without_group_by():
    header, rows = query("SELECT COUNT(*) AS n, SUM(price) AS total FROM payments.pampas")
    assert header == ["n", "total"]
    assert_rows(rows, [[30, "728.51"]])


def test_count_column_skips_empty_values():
    header, rows = query("SELECT COUNT(country) AS c, COUNT(*) AS n FROM users")
    assert header == ["c", "n"]
    assert_rows(rows, [[16, 17]])


def test_group_by_multiple_columns_order_by_multiple_items():
    header, rows = query(
        "SELECT country, car, COUNT(*) AS n FROM users WHERE country = 'AR' "
        "GROUP BY country, car ORDER BY n DESC, car ASC"
    )
    assert header == ["country", "car", "n"]
    assert_rows(
        rows,
        [["AR", "Ferarri", 3], ["AR", "Chevy", 2], ["AR", "Ford", 2],
         ["AR", "Mazda", 2], ["AR", "Toyota", 2]],
    )


def test_non_grouped_column_is_invalid():
    res = run(
        """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    )
    assert res.returncode != 0


def test_aggregate_in_where_is_invalid():
    res = run("SELECT id FROM payments.pampas WHERE COUNT(*) > 1")
    assert res.returncode != 0


# --------------------------------------------------------------------------- order / limit / offset
def test_order_by_integer_is_numeric():
    header, rows = query("SELECT id FROM users WHERE id < 20 ORDER BY id DESC")
    assert_rows(rows, [[19], [5], [4], [3], [2], [1]])


def test_limit_offset():
    header, rows = query("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert_rows(rows, [[3], [4], [5]])


def test_limit_zero():
    header, rows = query("SELECT id FROM users ORDER BY id LIMIT 0")
    assert header == ["id"]
    assert rows == []


def test_order_by_string_desc_with_limit():
    header, rows = query(
        "SELECT id, first_name FROM users WHERE id >= 33 AND id != 44 "
        "ORDER BY first_name DESC LIMIT 4"
    )
    assert_rows(rows, [[43, "Willard"], [47, "Wilden"], [33, "Osmond"], [50, "Olivia"]])


# --------------------------------------------------------------------------- joins
def test_left_join_prints_null():
    header, rows = query(
        "SELECT u.id, s.carrier FROM users AS u "
        "LEFT JOIN shipments_2024 AS s ON u.id = s.id "
        "WHERE u.id <= 5 ORDER BY u.id"
    )
    assert header == ["id", "carrier"]
    assert_rows(rows, [[1, "DHL"], [2, "UPS"], [3, "NULL"], [4, "NULL"], [5, "NULL"]])


def test_right_join():
    header, rows = query(
        "SELECT u.first_name, s.carrier FROM users AS u "
        "RIGHT JOIN shipments_2024 AS s ON u.id = s.id ORDER BY s.carrier"
    )
    assert header == ["first_name", "carrier"]
    assert_rows(rows, [["Rori", "DHL"], ["NULL", "FedEx"], ["Darin", "UPS"]])


def test_full_join():
    header, rows = query(
        "SELECT u.first_name, s.carrier FROM users AS u "
        "FULL JOIN shipments_2024 AS s ON u.id = s.id"
    )
    assert header == ["first_name", "carrier"]
    assert len(rows) == 18
    assert ["NULL", "FedEx"] in rows
    assert ["Rori", "DHL"] in rows
    assert ["Darin", "UPS"] in rows
    assert ["Sheilah", "NULL"] in rows
    assert sum(1 for r in rows if r[1] == "NULL") == 15


def test_left_join_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    res = run(
        "SELECT u.id, s.carrier FROM users AS u "
        "LEFT JOIN shipments_2024 AS s ON u.id = s.id "
        "WHERE u.id <= 3 ORDER BY u.id",
        out=out,
    )
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data[0] == ["id", "carrier"]
    assert data[1] == ["1", "DHL"]
    assert data[2] == ["2", "UPS"]
    assert len(data) == 4
