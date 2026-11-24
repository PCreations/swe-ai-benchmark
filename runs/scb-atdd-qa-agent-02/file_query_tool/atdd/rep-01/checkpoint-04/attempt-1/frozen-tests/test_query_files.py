"""Acceptance tests for query_files.py (checkpoint 1).

Only the public CLI interface is exercised:
    python query_files.py --data <dir> --sql <query|file> [--out <file>]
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
DATA_FULL = HERE / "data_full"
TIMEOUT = 50


def run(sql, data=DATA, out=None, cwd=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd or ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    """Parse a markdown table from stdout into (header, rows)."""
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
    """Normalize a cell value: numbers compare numerically (rounded)."""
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


SPENT = [
    ("1", "5.49", "Rori"),
    ("2", "48.97", "Darin"),
    ("3", "74.46", "Sheilah"),
    ("4", "335.93", "Teodor"),
    ("5", "39.48", "Mirelle"),
    ("19", "54.97", "Darryl"),
    ("31", "53.47", "Othilia"),
    ("32", "6.78", "Gaylene"),
    ("33", "108.96", "Osmond"),
]
SPENT_DESC = sorted(SPENT, key=lambda r: -float(r[1]))

JOIN_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""


# ---------------------------------------------------------------- spec examples

def test_distinct_like_from_sql_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query(f)
    assert header == ["country"]
    assert_unordered(rows, [("AR",), ("FR",)])


def test_group_by_count_star_with_quoted_alias():
    header, rows = query(
        """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    )
    assert header == ["country", "People"]
    assert_unordered(rows, [("AR", "3"), ("FR", "1")])


def test_inner_join_nested_table_sum():
    header, rows = query(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert_unordered(rows, SPENT)


def test_inner_join_order_by_alias_desc():
    header, rows = query(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPENT_DESC)


def test_out_writes_csv(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_md(res.stdout)
    assert_ordered(md_rows, SPENT_DESC)
    assert out.exists()
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    header, rows = data[0], data[1:]
    assert len(header) == 3
    assert header[0] == "id" and header[2] == "first_name"
    assert_ordered(rows, SPENT_DESC)


def test_out_overwrites_existing_file(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("garbage\nmore,garbage,here\n" * 50)
    res = run("SELECT id FROM users WHERE id < 3 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["id"]
    assert_ordered(data[1:], [("1",), ("2",)])


def test_out_csv_single_header_row(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT first_name, country FROM users WHERE id = 4", out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["first_name", "country"]
    assert len(data) == 2
    assert data[1][0] == "Teodor"


# ---------------------------------------------------------------- basics

def test_select_columns_in_select_order():
    header, rows = query("SELECT phone, id FROM users WHERE id = 3")
    assert header == ["phone", "id"]
    assert_ordered(rows, [("Samsung", "3")])


def test_select_star():
    header, rows = query("SELECT * FROM users WHERE id = 1")
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert_ordered(rows, [("1", "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat")])


def test_null_printed_as_NULL():
    header, rows = query("SELECT first_name, country FROM users WHERE id = 4")
    assert header == ["first_name", "country"]
    assert_ordered(rows, [("Teodor", "NULL")])


def test_leading_whitespace_and_lowercase_keywords():
    header, rows = query("   \n\t  select first_name from users where id = 2")
    assert header == ["first_name"]
    assert_ordered(rows, [("Darin",)])


def test_sql_file_with_leading_whitespace(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text("\n\n    SELECT first_name\n    FROM users\n    WHERE id = 5\n")
    _, rows = query(f)
    assert_ordered(rows, [("Mirelle",)])


def test_column_alias():
    header, rows = query("SELECT first_name AS name FROM users WHERE id = 1")
    assert header == ["name"]
    assert_ordered(rows, [("Rori",)])


def test_table_alias_qualified_columns():
    header, rows = query("SELECT u.first_name FROM users AS u WHERE u.id = 19")
    assert header == ["first_name"]
    assert_ordered(rows, [("Darryl",)])


def test_dotted_filename_table_uses_underscore():
    header, rows = query("SELECT region, amount FROM sales_2024 ORDER BY amount")
    assert header == ["region", "amount"]
    assert_ordered(rows, [("north", "5"), ("north", "10"), ("south", "20")])


# ---------------------------------------------------------------- WHERE

def test_integer_comparison_is_numeric():
    _, rows = query("SELECT id FROM users WHERE id > 40 ORDER BY id")
    assert_ordered(rows, [(str(i),) for i in (43, 44, 45, 46, 47, 48, 49, 50)])


@pytest.mark.parametrize(
    "op,expected",
    [
        ("=", [5]),
        ("!=", [1, 2, 3, 4, 19]),
        ("<", [1, 2, 3, 4]),
        ("<=", [1, 2, 3, 4, 5]),
        (">", [19]),
        (">=", [5, 19]),
    ],
)
def test_comparison_operators(op, expected):
    _, rows = query(f"SELECT id FROM users WHERE id < 20 AND id {op} 5 ORDER BY id")
    assert_ordered(rows, [(str(i),) for i in expected])


def test_string_equality():
    _, rows = query("SELECT id FROM users WHERE car = 'Mazda' ORDER BY id")
    assert_ordered(rows, [("44",), ("48",)])


def test_and_or_not_parentheses():
    _, rows = query(
        "SELECT id FROM users WHERE (country = 'CH' OR country = 'DE') "
        "AND NOT (car = 'Ford') ORDER BY id"
    )
    assert_ordered(rows, [("43",), ("45",)])


def test_like_prefix_and_suffix():
    _, rows = query("SELECT id FROM users WHERE job LIKE 'Senior%' ORDER BY id")
    assert_ordered(rows, [("46",), ("48",)])
    _, rows = query("SELECT id FROM users WHERE job LIKE '%Engineer' ORDER BY id")
    assert_ordered(rows, [("1",), ("31",), ("33",), ("46",)])


# ---------------------------------------------------------------- aggregates

def test_count_star_and_count_column_skips_null():
    header, rows = query("SELECT COUNT(*) AS n, COUNT(country) AS c, COUNT(phone) AS p FROM users")
    assert header == ["n", "c", "p"]
    assert_ordered(rows, [("17", "16", "16")])


def test_min_max_numeric():
    header, rows = query("SELECT MIN(price) AS lo, MAX(price) AS hi FROM payments.pampas")
    assert header == ["lo", "hi"]
    assert_ordered(rows, [("2.49", "99.99")])


def test_sum_group_by():
    _, rows = query(
        "SELECT product, SUM(price) AS total FROM payments.pampas GROUP BY product ORDER BY product"
    )
    expected = {}
    with (DATA / "payments" / "pampas.csv").open(newline="") as fh:
        for r in csv.DictReader(fh):
            expected[r["product"]] = expected.get(r["product"], 0) + float(r["price"])
    exp = [(k, str(round(v, 2))) for k, v in sorted(expected.items())]
    got = [(r[0], round(float(r[1]), 2)) for r in rows]
    assert got == [(k, float(v)) for k, v in exp]


def test_having():
    header, rows = query(
        "SELECT country, COUNT(*) AS n FROM users GROUP BY country HAVING COUNT(*) >= 2"
    )
    assert header == ["country", "n"]
    assert_unordered(rows, [("AR", "11"), ("CH", "2"), ("DE", "2")])


def test_group_by_includes_null_group():
    _, rows = query("SELECT country, COUNT(*) AS n FROM users GROUP BY country")
    assert_unordered(
        rows, [("AR", "11"), ("CH", "2"), ("DE", "2"), ("FR", "1"), ("NULL", "1")]
    )


def test_non_grouped_column_is_error():
    res = run(
        "SELECT p.id, sum(p.price) as spent, u.first_name "
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id GROUP BY p.id"
    )
    assert res.returncode != 0


# ---------------------------------------------------------------- ORDER / LIMIT / OFFSET

def test_order_by_multiple_items():
    _, rows = query(
        "SELECT country, id FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, id ASC"
    )
    assert_ordered(rows, [("DE", "43"), ("DE", "46"), ("CH", "3"), ("CH", "45")])


def test_limit_offset():
    _, rows = query("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert_ordered(rows, [("3",), ("4",), ("5",)])


def test_limit_only():
    _, rows = query("SELECT id FROM users ORDER BY id DESC LIMIT 2")
    assert_ordered(rows, [("50",), ("49",)])


def test_limit_zero_gives_header_only():
    header, rows = query("SELECT id, first_name FROM users LIMIT 0")
    assert header == ["id", "first_name"]
    assert rows == []


def test_join_order_limit():
    _, rows = query(JOIN_SQL + "\nORDER BY spent DESC LIMIT 2 OFFSET 1")
    assert_ordered(rows, SPENT_DESC[1:3])


# ---------------------------------------------------------------- joins

def test_left_join_unmatched_null():
    _, rows = query(
        "SELECT u.id, p.product FROM users AS u LEFT JOIN payments.pampas AS p "
        "ON u.id = p.id WHERE u.id > 40 AND u.id < 45 ORDER BY u.id"
    )
    assert_ordered(rows, [("43", "NULL"), ("44", "NULL")])


def test_right_join_unmatched_null():
    _, rows = query(
        "SELECT u.id, p.product FROM payments.pampas AS p RIGHT JOIN users AS u "
        "ON p.id = u.id WHERE u.id >= 49 ORDER BY u.id"
    )
    assert_ordered(rows, [("49", "NULL"), ("50", "NULL")])


def test_full_join():
    header, rows = query(
        "SELECT l.k, l.lv, r.k, r.rv FROM lefty AS l FULL JOIN righty AS r ON l.k = r.k",
        data=DATA_FULL,
    )
    assert len(header) == 4
    assert_unordered(
        rows,
        [("1", "a", "NULL", "NULL"), ("2", "b", "2", "x"), ("NULL", "NULL", "3", "y")],
    )


def test_inner_join_count():
    _, rows = query(
        "SELECT COUNT(*) AS n FROM payments.pampas AS p INNER JOIN users AS u ON p.id = u.id"
    )
    assert_ordered(rows, [("30",)])


def test_no_out_does_not_create_file(tmp_path):
    res = run("SELECT id FROM users LIMIT 1", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert list(tmp_path.iterdir()) == []


def test_group_by_without_order_matches_spec_row_order():
    # The specification's example output lists the groups in id order.
    _, rows = query(JOIN_SQL)
    assert_ordered(rows, SPENT)


def test_unknown_table_is_error():
    res = run("SELECT id FROM does_not_exist")
    assert res.returncode != 0
