"""Acceptance tests for query_files.py (checkpoint 1).

Only the public CLI is exercised: ``python query_files.py --data ... --sql ... [--out ...]``.
"""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
DATA_DOTS = HERE / "data_dots"
TIMEOUT = 50


def run(sql, data=DATA, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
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


def parse_markdown(stdout):
    """Return (header, rows) from a markdown table on stdout."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"

    def cells(line):
        line = line.strip()
        assert line.startswith("|") and line.endswith("|"), line
        return [c.strip() for c in line[1:-1].split("|")]

    header = cells(lines[0])
    sep = cells(lines[1])
    assert len(sep) == len(header)
    for s in sep:
        assert s and set(s) <= set(":-") and "-" in s, f"bad separator row: {lines[1]}"
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r} vs {header}"
    return header, rows


def norm(value):
    """Normalize a cell so numeric formatting differences (5 vs 5.0, float noise) don't matter."""
    v = str(value).strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return ("num", round(f, 6))


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def assert_rows(actual, expected, ordered=True):
    a = norm_rows(actual)
    e = norm_rows(expected)
    if ordered:
        assert a == e
    else:
        assert sorted(a, key=repr) == sorted(e, key=repr)


def query_ok(sql, data=DATA, out=None):
    res = run(sql, data=data, out=out)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


# ---------------------------------------------------------------- spec examples

def test_distinct_with_like_from_sql_file(tmp_path):
    sql_file = tmp_path / "query.sql"
    sql_file.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query_ok(sql_file)
    assert header == ["country"]
    assert_rows(rows, [["AR"], ["FR"]], ordered=False)


def test_group_by_count_star_with_quoted_alias():
    sql = (
        'SELECT country, COUNT(*) as "People"\n'
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    header, rows = query_ok(sql)
    assert header == ["country", "People"]
    assert_rows(rows, [["AR", "3"], ["FR", "1"]], ordered=False)


SPENT = [
    ["1", "5.49", "Rori"],
    ["2", "48.97", "Darin"],
    ["3", "74.46", "Sheilah"],
    ["4", "335.93", "Teodor"],
    ["5", "39.48", "Mirelle"],
    ["19", "54.97", "Darryl"],
    ["31", "53.47", "Othilia"],
    ["32", "6.78", "Gaylene"],
    ["33", "108.96", "Osmond"],
]


def test_inner_join_nested_table_group_by_sum():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id, u.first_name"
    )
    header, rows = query_ok(sql)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT, ordered=False)


ORDERED_SPENT = sorted(SPENT, key=lambda r: -float(r[1]))


def test_order_by_alias_desc():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id, u.first_name\n"
        "ORDER BY spent desc"
    )
    header, rows = query_ok(sql)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, ORDERED_SPENT, ordered=True)


def test_out_file_written_as_csv(tmp_path):
    out = tmp_path / "out.csv"
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id, u.first_name\n"
        "ORDER BY spent desc"
    )
    header, rows = query_ok(sql, out=out)
    assert out.exists()
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert_rows(data[1:], ORDERED_SPENT, ordered=True)


def test_out_file_overwritten_and_header_matches_select(tmp_path):
    out = tmp_path / "result.csv"
    out.write_text("old,content\n1,2\n3,4\n5,6\n")
    query_ok("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["id", "first_name"]
    assert_rows(data[1:], [["1", "Rori"], ["2", "Darin"]])


def test_no_out_file_written_when_not_requested(tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(DATA), "--sql", "SELECT id FROM users"],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path),
        stdin=subprocess.DEVNULL,
    )
    assert res.returncode == 0, res.stderr
    assert sorted(p.name for p in tmp_path.iterdir()) == before


# ---------------------------------------------------------------- SELECT basics

def test_select_columns_in_select_list_order():
    header, rows = query_ok("SELECT first_name, id FROM users WHERE id = 3")
    assert header == ["first_name", "id"]
    assert_rows(rows, [["Sheilah", "3"]])


def test_leading_whitespace_and_lowercase_keywords():
    sql = "\n\n    select id, car\n   from users\n     where country = 'CH'\n  order by id"
    header, rows = query_ok(sql)
    assert header == ["id", "car"]
    assert_rows(rows, [["3", "Ford"],["45", "Ferarri"]])


def test_table_alias_without_as():
    header, rows = query_ok("SELECT u.first_name FROM users u WHERE u.id = 44")
    assert header == ["first_name"]
    assert_rows(rows, [["Brady"]])


def test_non_csv_files_are_ignored():
    # data/ contains readme.txt; querying should still work normally
    header, rows = query_ok("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert_rows(rows, [["17"]])


# ---------------------------------------------------------------- WHERE

def test_where_integer_comparison_is_numeric():
    header, rows = query_ok("SELECT id FROM users WHERE id > 45 ORDER BY id")
    assert_rows(rows, [["46"], ["47"], ["48"], ["49"], ["50"]])


@pytest.mark.parametrize(
    "op,expected",
    [
        ("=", ["5"]),
        ("!=", ["1", "2", "3", "4"]),
        ("<", ["1", "2", "3", "4"]),
        ("<=", ["1", "2", "3", "4", "5"]),
        (">", []),
        (">=", ["5"]),
    ],
)
def test_where_comparison_operators(op, expected):
    header, rows = query_ok(f"SELECT id FROM users WHERE id {op} 5 AND id < 10 ORDER BY id")
    assert header == ["id"]
    assert_rows(rows, [[e] for e in expected])


def test_where_and_or_not_with_parentheses():
    sql = (
        "SELECT id FROM users "
        "WHERE (country = 'CH' OR country = 'DE') AND NOT (car = 'Ford') "
        "ORDER BY id"
    )
    header, rows = query_ok(sql)
    assert_rows(rows, [["43"], ["45"]])


def test_where_or_precedence_lower_than_and():
    sql = "SELECT id FROM users WHERE country = 'FR' OR country = 'CH' AND car = 'Ford' ORDER BY id"
    header, rows = query_ok(sql)
    assert_rows(rows, [["3"], ["19"]])


def test_like_prefix_and_underscore():
    header, rows = query_ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%' ORDER BY id")
    assert_rows(rows, [["Darin"], ["Darryl"]])
    header, rows = query_ok("SELECT first_name FROM users WHERE first_name LIKE 'R_ri'")
    assert_rows(rows, [["Rori"]])


def test_where_string_comparison():
    header, rows = query_ok("SELECT id FROM users WHERE car = 'Mazda' ORDER BY id")
    assert_rows(rows, [["44"], ["48"]])


# ---------------------------------------------------------------- aggregates

def test_aggregates_sum_min_max_count():
    sql = (
        "SELECT product, COUNT(*) AS n, SUM(price) AS total, MIN(price) AS lo, MAX(price) AS hi "
        "FROM payments.pampas GROUP BY product ORDER BY product"
    )
    header, rows = query_ok(sql)
    assert header == ["product", "n", "total", "lo", "hi"]
    assert_rows(
        rows,
        [
            ["CPU", "7", "186.73", "3.49", "99.99"],
            ["GPU", "6", "173.44", "3.99", "69.99"],
            ["HDMI", "7", "166.43", "2.49", "49.99"],
            ["HDU", "5", "90.96", "4.99", "30"],
            ["TPU", "5", "110.95", "5.49", "59.99"],
        ],
    )


def test_aggregate_without_group_by():
    header, rows = query_ok("SELECT COUNT(*) AS c, MAX(id) AS m FROM users WHERE country = 'DE'")
    assert header == ["c", "m"]
    assert_rows(rows, [["2", "46"]])


def test_having_with_aggregate():
    sql = (
        "SELECT p.id, COUNT(*) AS n FROM payments.pampas AS p "
        "GROUP BY p.id HAVING COUNT(*) >= 4 ORDER BY p.id"
    )
    header, rows = query_ok(sql)
    assert header == ["id", "n"]
    assert_rows(rows, [["3", "4"], ["4", "8"], ["33", "4"]])


def test_having_with_sum_and_boolean():
    sql = (
        "SELECT id, SUM(price) AS s FROM payments.pampas "
        "GROUP BY id HAVING SUM(price) > 100 OR COUNT(*) = 1 ORDER BY id"
    )
    header, rows = query_ok(sql)
    assert_rows(rows, [["1", "5.49"], ["4", "335.93"], ["33", "108.96"]])


def test_count_column_skips_nulls():
    sql = (
        "SELECT COUNT(*) AS total, COUNT(p.product) AS matched "
        "FROM users AS u LEFT JOIN payments.pampas AS p ON u.id = p.id"
    )
    header, rows = query_ok(sql)
    assert header == ["total", "matched"]
    # 30 payment rows matched + 8 users without any payment
    assert_rows(rows, [["38", "30"]])


def test_non_grouped_column_is_an_error():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    res = run(sql)
    assert res.returncode != 0


# ---------------------------------------------------------------- joins

def test_left_join_prints_null():
    sql = (
        "SELECT u.id, p.product FROM users AS u LEFT JOIN payments.pampas AS p "
        "ON u.id = p.id WHERE u.id >= 43 ORDER BY u.id"
    )
    header, rows = query_ok(sql)
    assert header == ["id", "product"]
    assert_rows(rows, [[str(i), "NULL"] for i in (43, 44, 45, 46, 47, 48, 49, 50)])


def test_inner_join_drops_unmatched():
    sql = (
        "SELECT t.team_name, u.first_name FROM teams AS t "
        "INNER JOIN users AS u ON t.lead_id = u.id ORDER BY t.team_id"
    )
    header, rows = query_ok(sql)
    assert header == ["team_name", "first_name"]
    assert_rows(rows, [["Alpha", "Rori"], ["Beta", "Sheilah"]])


def test_right_join():
    sql = (
        "SELECT u.first_name, t.team_name FROM users AS u "
        "RIGHT JOIN teams AS t ON u.id = t.lead_id ORDER BY t.team_id"
    )
    header, rows = query_ok(sql)
    assert header == ["first_name", "team_name"]
    assert_rows(rows, [["Rori", "Alpha"], ["Sheilah", "Beta"], ["NULL", "Gamma"]])


def test_full_join():
    sql = (
        "SELECT t.team_name, u.id FROM teams AS t "
        "FULL JOIN users AS u ON t.lead_id = u.id WHERE u.id <= 3 OR u.id > 1000 OR t.team_id = 3"
    )
    header, rows = query_ok(sql)
    assert header == ["team_name", "id"]
    assert_rows(
        rows,
        [["Alpha", "1"], ["NULL", "2"], ["Beta", "3"], ["Gamma", "NULL"]],
        ordered=False,
    )


def test_full_join_total_row_count():
    sql = "SELECT COUNT(*) AS n FROM teams AS t FULL JOIN users AS u ON t.lead_id = u.id"
    header, rows = query_ok(sql)
    # 2 matched + 1 unmatched team + 15 unmatched users
    assert_rows(rows, [["18"]])


# ---------------------------------------------------------------- ORDER / LIMIT / OFFSET

def test_order_by_multiple_keys_mixed_direction():
    sql = (
        "SELECT country, first_name FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, first_name ASC"
    )
    header, rows = query_ok(sql)
    assert_rows(rows, [["DE", "Joice"], ["DE", "Willard"], ["CH", "Cristabel"], ["CH", "Sheilah"]])


def test_order_by_numeric_not_lexicographic():
    header, rows = query_ok("SELECT id FROM users WHERE id < 40 AND id > 3 ORDER BY id")
    assert_rows(rows, [["4"], ["5"], ["19"], ["31"], ["32"], ["33"]])


def test_limit_and_offset():
    header, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert_rows(rows, [["3"], ["4"], ["5"]])


def test_limit_only():
    header, rows = query_ok("SELECT id FROM users ORDER BY id DESC LIMIT 2")
    assert_rows(rows, [["50"], ["49"]])


def test_limit_zero_gives_header_only(tmp_path):
    out = tmp_path / "o.csv"
    header, rows = query_ok("SELECT id, car FROM users LIMIT 0", out=out)
    assert header == ["id", "car"]
    assert rows == []
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data == [["id", "car"]]


# ---------------------------------------------------------------- table naming

def test_dot_in_filename_replaced_with_underscore():
    header, rows = query_ok(
        "SELECT region, SUM(amount) AS total FROM sales_q1 GROUP BY region ORDER BY region",
        data=DATA_DOTS,
    )
    assert header == ["region", "total"]
    assert_rows(rows, [["north", "15"], ["south", "20"]])


def test_nested_dir_with_dot_in_filename():
    header, rows = query_ok(
        "SELECT sku, qty FROM nested.my_items ORDER BY sku", data=DATA_DOTS
    )
    assert header == ["sku", "qty"]
    assert_rows(rows, [["a", "1"], ["b", "2"]])
