import csv
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "query_files.py"
DATA = Path(__file__).resolve().parent / "data"

SEP_CELL = re.compile(r"^:?-+:?$")


def run(sql, data=DATA, out=None, cwd=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=50,
        cwd=str(cwd) if cwd else str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    """Parse a markdown table from stdout -> (header, rows)."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table in output:\n{stdout}"
    table = []
    for line in lines:
        body = line[1:]
        if body.endswith("|"):
            body = body[:-1]
        table.append([c.strip() for c in body.split("|")])
    header = table[0]
    assert len(table) >= 2 and all(SEP_CELL.match(c) for c in table[1]), (
        f"missing separator row:\n{stdout}"
    )
    rows = table[2:]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} in:\n{stdout}"
    return header, rows


def run_expect_error(sql):
    assert SCRIPT.is_file(), f"program not found: {SCRIPT}"
    res = run(sql)
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
    return res


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


JOIN_SPENT = [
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
JOIN_SPENT_DESC = sorted(JOIN_SPENT, key=lambda r: -float(r[1]))

JOIN_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)


# ---------------------------------------------------------------- spec examples

def test_distinct_with_like_from_sql_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query(f)
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_group_by_count_with_quoted_alias():
    sql = (
        "SELECT country, COUNT(*) as \"People\"\n"
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    header, rows = query(sql)
    assert header == ["country", "People"]
    assert sorted(rows) == [["AR", "3"], ["FR", "1"]]


def test_inner_join_nested_table_group_sum():
    header, rows = query(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert sorted(rows, key=lambda r: int(r[0])) == JOIN_SPENT


def test_join_order_by_alias_desc():
    header, rows = query(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert rows == JOIN_SPENT_DESC


def test_out_file_written_as_csv(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("stale,content\n1,2\n3,4\n")  # must be overwritten
    res = run(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_md(res.stdout)
    assert md_rows == JOIN_SPENT_DESC
    with out.open(newline="") as fh:
        rows = list(csv.reader(fh))
    assert len(rows[0]) == 3
    assert rows[0][0] == "id" and rows[0][2] == "first_name"
    assert rows[1:] == JOIN_SPENT_DESC


def test_out_file_created_in_new_location(tmp_path):
    out = tmp_path / "result.csv"
    res = run("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


def test_no_out_creates_no_file(tmp_path):
    res = run("SELECT id FROM users WHERE id = 1", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert list(tmp_path.iterdir()) == []
    _, rows = parse_md(res.stdout)
    assert rows == [["1"]]


def test_group_by_missing_non_aggregated_column_is_error():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    run_expect_error(sql)


# ---------------------------------------------------------------- general behavior

def test_select_column_order_follows_select_list():
    header, rows = query("SELECT phone, id, first_name FROM users WHERE id = 3")
    assert header == ["phone", "id", "first_name"]
    assert rows == [["Samsung", "3", "Sheilah"]]


def test_leading_whitespace_and_lowercase_keywords():
    header, rows = query("   \n\t  select first_name from users where id = 2")
    assert header == ["first_name"]
    assert rows == [["Darin"]]


def test_integer_comparison_is_numeric():
    _, rows = query("SELECT id FROM users WHERE id < 5")
    assert sorted(int(r[0]) for r in rows) == [1, 2, 3, 4]


def test_order_by_numeric_column():
    _, rows = query("SELECT id FROM users WHERE id <= 33 ORDER BY id")
    assert [r[0] for r in rows] == ["1", "2", "3", "4", "5", "19", "31", "32", "33"]


def test_order_by_multiple_items():
    sql = (
        "SELECT country, id FROM users "
        "WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country ASC, id DESC"
    )
    _, rows = query(sql)
    assert rows == [["CH", "45"], ["CH", "3"], ["DE", "46"], ["DE", "43"]]


def test_not_or_parentheses():
    sql = (
        "SELECT id, country FROM users "
        "WHERE NOT (country = 'AR' OR country = 'CH') AND id > 10 AND id < 47 "
        "ORDER BY id"
    )
    _, rows = query(sql)
    assert rows == [["19", "FR"], ["43", "DE"], ["46", "DE"]]


def test_not_equal_and_ge_operators():
    _, rows = query("SELECT id FROM users WHERE id >= 45 AND car != 'Ford' ORDER BY id")
    assert [r[0] for r in rows] == ["45", "48", "49", "50"]


def test_like_prefix_pattern():
    _, rows = query(
        "SELECT first_name FROM users WHERE first_name LIKE 'D%' ORDER BY first_name"
    )
    assert rows == [["Darin"], ["Darryl"]]


def test_limit_offset():
    _, rows = query("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert rows == [["3"], ["4"], ["5"]]


def test_limit_zero_gives_header_only():
    header, rows = query("SELECT id, first_name FROM users ORDER BY id LIMIT 0")
    assert header == ["id", "first_name"]
    assert rows == []


def test_count_star_without_group_by():
    header, rows = query("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert rows == [["17"]]


def test_min_max_count_aggregates():
    header, rows = query(
        "SELECT MIN(price) AS lo, MAX(price) AS hi, COUNT(product) AS c "
        "FROM payments.pampas"
    )
    assert header == ["lo", "hi", "c"]
    assert rows == [["2.49", "99.99", "30"]]


def test_having_with_aggregate():
    sql = (
        "SELECT country, COUNT(*) AS n FROM users "
        "GROUP BY country HAVING COUNT(*) >= 2 ORDER BY country"
    )
    _, rows = query(sql)
    assert rows == [["AR", "11"], ["CH", "2"], ["DE", "2"]]


def test_left_join_unmatched_prints_null():
    sql = (
        "SELECT u.id, p.product FROM users AS u "
        "LEFT JOIN payments.pampas AS p ON u.id = p.id "
        "WHERE u.id > 42 ORDER BY u.id"
    )
    header, rows = query(sql)
    assert header == ["id", "product"]
    assert rows == [[str(i), "NULL"] for i in (43, 44, 45, 46, 47, 48, 49, 50)]


def test_right_join_unmatched_prints_null():
    sql = (
        "SELECT u.first_name, p.price FROM payments.pampas AS p "
        "RIGHT JOIN users AS u ON p.id = u.id "
        "WHERE u.id >= 49 ORDER BY u.first_name"
    )
    _, rows = query(sql)
    assert rows == [["Juanita", "NULL"], ["Olivia", "NULL"]]


def test_full_join_row_count():
    _, rows = query(
        "SELECT COUNT(*) AS n FROM users AS u "
        "FULL JOIN payments.pampas AS p ON u.id = p.id"
    )
    assert rows == [["38"]]


def test_inner_join_row_count():
    _, rows = query(
        "SELECT COUNT(*) AS n FROM users AS u "
        "INNER JOIN payments.pampas AS p ON u.id = p.id"
    )
    assert rows == [["30"]]


def test_nested_table_with_dot_in_filename():
    sql = (
        "SELECT region, SUM(amount) AS total FROM archive.q1_sales "
        "GROUP BY region ORDER BY region"
    )
    header, rows = query(sql)
    assert header == ["region", "total"]
    assert rows == [["east", "3"], ["north", "17"], ["south", "25"]]


def test_non_csv_files_are_not_tables():
    run_expect_error("SELECT id FROM notes")


def test_unknown_table_is_error():
    run_expect_error("SELECT id FROM does_not_exist")


def test_multiline_sql_file(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text("SELECT id\n  FROM users\n  WHERE country = 'FR'\n")
    _, rows = query(f)
    assert rows == [["19"]]
