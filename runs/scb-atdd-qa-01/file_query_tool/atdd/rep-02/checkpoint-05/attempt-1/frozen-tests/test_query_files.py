"""Acceptance tests for query_files.py (checkpoint 1).

Tests only use the public CLI: python query_files.py --data ... --sql ... [--out ...]
"""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
TIMEOUT = 50


def run(sql, data=DATA, out=None, cwd=ROOT):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT,
        cwd=str(cwd), stdin=subprocess.DEVNULL,
    )


def norm(cell):
    """Normalize a cell: numbers compare numerically, strings are stripped."""
    cell = str(cell).strip()
    try:
        return ("num", round(float(cell), 6))
    except ValueError:
        return ("str", cell)


def _cells(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def parse_markdown(stdout):
    lines = [ln.strip() for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    sep = _cells(lines[1])
    assert all(c and set(c) <= set(":-") and "-" in c for c in sep), f"bad separator: {lines[1]}"
    assert len(sep) == len(header)
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r} vs {header}"
    return header, rows


def ok(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def _n(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def assert_ordered(rows, expected):
    assert _n(rows) == _n(expected)


def assert_unordered(rows, expected):
    assert sorted(_n(rows)) == sorted(_n(expected))


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_distinct_like_from_sql_file(tmp_path):
    q = tmp_path / "query.sql"
    q.write_text("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n")
    header, rows = ok(str(q))
    assert header == ["country"]
    assert_unordered(rows, [("AR",), ("FR",)])


def test_group_by_count_with_quoted_alias():
    sql = ("SELECT country, COUNT(*) as \"People\"\n"
           "FROM users\n"
           "WHERE users.job LIKE '%Assistant%'\n"
           "GROUP BY users.country")
    header, rows = ok(sql)
    assert header == ["country", "People"]
    assert_unordered(rows, [("AR", 3), ("FR", 1)])


JOIN_SQL = ("SELECT p.id, sum(p.price) as spent, u.first_name\n"
            "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
            "GROUP BY p.id, u.first_name")

JOIN_EXPECTED_DESC = [
    (4, 335.93, "Teodor"), (33, 108.96, "Osmond"), (3, 74.46, "Sheilah"),
    (19, 54.97, "Darryl"), (31, 53.47, "Othilia"), (2, 48.97, "Darin"),
    (5, 39.48, "Mirelle"), (32, 6.78, "Gaylene"), (1, 5.49, "Rori"),
]


def test_inner_join_nested_table_group_by_sum():
    header, rows = ok(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert_unordered(rows, JOIN_EXPECTED_DESC)


def test_sum_values_printed_without_float_noise():
    _, rows = ok(JOIN_SQL + "\nORDER BY spent desc")
    assert [r[1] for r in rows] == ["335.93", "108.96", "74.46", "54.97", "53.47",
                                    "48.97", "39.48", "6.78", "5.49"]


def test_order_by_alias_desc():
    header, rows = ok(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, JOIN_EXPECTED_DESC)


def test_out_writes_csv_and_still_prints(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_markdown(res.stdout)
    assert_ordered(md_rows, JOIN_EXPECTED_DESC)
    with out.open(newline="") as f:
        data = list(csv.reader(f))
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert_ordered(data[1:], JOIN_EXPECTED_DESC)


def test_out_overwrites_existing_file(tmp_path):
    out = tmp_path / "result.csv"
    out.write_text("garbage\nmore garbage\nand more\n" * 50)
    res = run("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as f:
        data = list(csv.reader(f))
    assert data[0] == ["id", "first_name"]
    assert_ordered(data[1:], [(1, "Rori"), (2, "Darin")])


def test_no_out_creates_no_file(tmp_path):
    res = run("SELECT id FROM users WHERE id = 1", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------
# Additional behaviour
# --------------------------------------------------------------------------

def test_select_column_order_follows_select_list():
    header, rows = ok("SELECT phone, first_name, id FROM users WHERE id = 3")
    assert header == ["phone", "first_name", "id"]
    assert_ordered(rows, [("Samsung", "Sheilah", 3)])


def test_null_printed_as_NULL():
    header, rows = ok("SELECT first_name, country FROM users WHERE id = 4")
    assert header == ["first_name", "country"]
    assert_ordered(rows, [("Teodor", "NULL")])


def test_leading_whitespace_and_lowercase_keywords():
    _, rows = ok("    \n   select id, first_name\n      from users\n   where id = 19")
    assert_ordered(rows, [(19, "Darryl")])


def test_integer_comparison_is_numeric():
    _, rows = ok("SELECT id FROM users WHERE id > 30 AND id < 44 ORDER BY id")
    assert_ordered(rows, [(31,), (32,), (33,), (43,)])


def test_order_by_integer_column_numeric_asc_default():
    _, rows = ok("SELECT id FROM users WHERE id < 40 ORDER BY id")
    assert_ordered(rows, [(1,), (2,), (3,), (4,), (5,), (19,), (31,), (32,), (33,)])


def test_limit_offset():
    _, rows = ok("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert_ordered(rows, [(3,), (4,), (5,)])


def test_limit_only_with_desc():
    _, rows = ok("SELECT id FROM users ORDER BY id DESC LIMIT 2")
    assert_ordered(rows, [(50,), (49,)])


def test_limit_zero_gives_header_only():
    header, rows = ok("SELECT id, first_name FROM users LIMIT 0")
    assert header == ["id", "first_name"]
    assert rows == []


def test_where_and_or_not_parentheses():
    sql = ("SELECT id, first_name FROM users "
           "WHERE (country = 'CH' OR country = 'DE') AND NOT car = 'Ford' ORDER BY id")
    _, rows = ok(sql)
    assert_ordered(rows, [(43, "Willard"), (45, "Cristabel")])


def test_not_equal_operator_excludes_nulls():
    _, rows = ok("SELECT id FROM users WHERE country != 'AR' AND id <= 19 ORDER BY id")
    assert_ordered(rows, [(3,), (19,)])


def test_comparisons_le_ge():
    _, rows = ok("SELECT id FROM users WHERE id >= 45 AND id <= 47 ORDER BY id")
    assert_ordered(rows, [(45,), (46,), (47,)])


def test_like_prefix_pattern():
    _, rows = ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%' ORDER BY first_name")
    assert_ordered(rows, [("Darin",), ("Darryl",)])


def test_aggregates_count_column_skips_nulls_min_max():
    sql = ("SELECT product, COUNT(*) AS n, COUNT(department) AS d, "
           "MIN(price) AS lo, MAX(price) AS hi "
           "FROM payments.pampas GROUP BY product ORDER BY product")
    header, rows = ok(sql)
    assert header == ["product", "n", "d", "lo", "hi"]
    assert_ordered(rows, [
        ("CPU", 7, 2, 3.49, 99.99), ("GPU", 6, 3, 3.99, 69.99),
        ("HDMI", 7, 4, 2.49, 49.99), ("HDU", 5, 2, 4.99, 30),
        ("TPU", 5, 3, 5.49, 59.99),
    ])


def test_aggregate_without_group_by():
    header, rows = ok("SELECT COUNT(*) AS total FROM users")
    assert header == ["total"]
    assert_ordered(rows, [(17,)])


def test_having_with_aggregate():
    sql = ("SELECT u.country, COUNT(*) AS n FROM users AS u "
           "GROUP BY u.country HAVING COUNT(*) >= 2 ORDER BY n DESC, country")
    header, rows = ok(sql)
    assert header == ["country", "n"]
    assert_ordered(rows, [("AR", 11), ("CH", 2), ("DE", 2)])


def test_having_aggregate_not_in_select():
    sql = ("SELECT p.id, COUNT(*) AS c FROM payments.pampas AS p "
           "GROUP BY p.id HAVING SUM(p.price) > 60 ORDER BY c DESC, p.id")
    _, rows = ok(sql)
    assert_ordered(rows, [(4, 8), (3, 4), (33, 4)])


def test_left_join_produces_nulls():
    sql = ("SELECT u.id, p.product FROM users AS u "
           "LEFT JOIN payments.pampas AS p ON u.id = p.id "
           "WHERE u.id >= 43 ORDER BY u.id")
    header, rows = ok(sql)
    assert header == ["id", "product"]
    assert_ordered(rows, [(i, "NULL") for i in (43, 44, 45, 46, 47, 48, 49, 50)])


def test_right_join():
    sql = ("SELECT p.product, u.first_name FROM payments.pampas AS p "
           "RIGHT JOIN users AS u ON p.id = u.id WHERE u.id = 44 OR u.id = 1")
    _, rows = ok(sql)
    assert_unordered(rows, [("TPU", "Rori"), ("NULL", "Brady")])


def test_full_join_row_count():
    sql = ("SELECT COUNT(*) AS c FROM users AS u "
           "FULL JOIN payments.pampas AS p ON u.id = p.id")
    _, rows = ok(sql)
    assert_ordered(rows, [(38,)])


def test_dot_in_filename_replaced_with_underscore():
    header, rows = ok("SELECT region, SUM(amount) AS total FROM sales_2023 "
                      "GROUP BY region ORDER BY region")
    assert header == ["region", "total"]
    assert_ordered(rows, [("north", 17), ("south", 25)])


def test_non_csv_files_ignored(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "t.csv").write_text("a,b\n1,x\n2,y\n")
    (d / "t.txt").write_text("a,b\n9,z\n")
    (d / "README.md").write_text("# hello\n")
    _, rows = ok("SELECT a, b FROM t ORDER BY a", data=d)
    assert_ordered(rows, [(1, "x"), (2, "y")])


def test_deeply_nested_table_name(tmp_path):
    d = tmp_path / "root"
    (d / "a" / "b").mkdir(parents=True)
    (d / "a" / "b" / "items.csv").write_text("k,v\n1,one\n2,two\n")
    _, rows = ok("SELECT v FROM a.b.items WHERE k = 2", data=d)
    assert_ordered(rows, [("two",)])


def test_unknown_table_is_error():
    assert run("SELECT id FROM does_not_exist").returncode != 0


def test_non_grouped_column_is_error():
    sql = ("SELECT p.id, sum(p.price) as spent, u.first_name "
           "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id "
           "GROUP BY p.id")
    assert run(sql).returncode != 0


def test_aggregate_in_where_is_error():
    assert run("SELECT country FROM users WHERE COUNT(*) > 1 GROUP BY country").returncode != 0
