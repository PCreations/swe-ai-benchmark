import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
DATA_DOTTED = HERE / "data_dotted"
DATA_JOIN = HERE / "data_join"


def run(sql, data=DATA, out=None):
    assert SCRIPT.exists(), f"{SCRIPT} does not exist"
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=50, cwd=str(ROOT))


def parse_md(stdout):
    """Parse a markdown table into (header, rows). Tolerates alignment styles."""
    lines = [l.strip() for l in stdout.strip().splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output: {stdout!r}"
    table = [[c.strip() for c in line.strip("|").split("|")] for line in lines]
    sep = table[1]
    assert all(set(c) <= set(":-") and "-" in c for c in sep), f"bad separator: {sep}"
    return table[0], table[2:]


def norm(v):
    """Normalize numeric representations so '5' == '5.0'."""
    try:
        return round(float(v), 6)
    except ValueError:
        return v


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query_ok(sql, data=DATA, out=None):
    res = run(sql, data, out)
    assert res.returncode == 0, res.stderr
    return parse_md(res.stdout)


SPENT = [
    (1, 5.49, "Rori"), (2, 48.97, "Darin"), (3, 74.46, "Sheilah"),
    (4, 335.93, "Teodor"), (5, 39.48, "Mirelle"), (19, 54.97, "Darryl"),
    (31, 53.47, "Othilia"), (32, 6.78, "Gaylene"), (33, 108.96, "Osmond"),
]
JOIN_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)


def test_distinct_like():
    header, rows = query_ok(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'"
    )
    assert header == ["country"]
    assert sorted(norm_rows(rows)) == [("AR",), ("FR",)]


def test_sql_from_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n")
    header, rows = query_ok(f)
    assert header == ["country"]
    assert sorted(norm_rows(rows)) == [("AR",), ("FR",)]


def test_group_by_count_alias():
    header, rows = query_ok(
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]


def test_join_nested_table_sum():
    header, rows = query_ok(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert sorted(norm_rows(rows)) == sorted(SPENT)


def test_order_by_desc_alias():
    header, rows = query_ok(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == sorted(SPENT, key=lambda r: -r[1])


def test_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    _, md_rows = query_ok(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert out.exists()
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert len(data[0]) == 3
    assert norm_rows(data[1:]) == sorted(SPENT, key=lambda r: -r[1])
    assert norm_rows(md_rows) == norm_rows(data[1:])


def test_out_overwrites_and_header(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("garbage\nmore garbage\nx\ny\nz\n")
    query_ok("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["id", "first_name"]
    assert norm_rows(data[1:]) == [(1, "Rori"), (2, "Darin")]


def test_out_creates_new_file(tmp_path):
    out = tmp_path / "fresh.csv"
    query_ok("SELECT first_name FROM users WHERE id = 5", out=out)
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data == [["first_name"], ["Mirelle"]]


def test_column_order_follows_select():
    header, rows = query_ok("SELECT first_name, id FROM users WHERE id = 3")
    assert header == ["first_name", "id"]
    assert norm_rows(rows) == [("Sheilah", 3)]


def test_select_star():
    header, rows = query_ok("SELECT * FROM users WHERE id = 1")
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert norm_rows(rows) == [(1, "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat")]


def test_where_and_or_not_parens():
    _, rows = query_ok(
        "SELECT id FROM users WHERE (country = 'CH' OR country = 'DE') "
        "AND NOT car = 'Ford' ORDER BY id"
    )
    assert norm_rows(rows) == [(43,), (45,)]


def test_comparisons_integer():
    _, rows = query_ok("SELECT id FROM users WHERE id > 5 AND id < 33 ORDER BY id")
    assert norm_rows(rows) == [(19,), (31,), (32,)]
    _, rows = query_ok("SELECT id FROM users WHERE id >= 48 ORDER BY id")
    assert norm_rows(rows) == [(48,), (49,), (50,)]
    _, rows = query_ok("SELECT id FROM users WHERE id != 1 AND id <= 3 ORDER BY id")
    assert norm_rows(rows) == [(2,), (3,)]


def test_numeric_not_lexicographic_ordering():
    _, rows = query_ok("SELECT id FROM users WHERE id < 10 OR id > 45 ORDER BY id DESC")
    assert norm_rows(rows) == [(50,), (49,), (48,), (47,), (46,), (5,), (4,), (3,), (2,), (1,)]


def test_limit_offset():
    _, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert norm_rows(rows) == [(3,), (4,), (5,)]


def test_limit_zero():
    header, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 0")
    assert header == ["id"]
    assert rows == []


def test_order_by_multiple():
    _, rows = query_ok(
        "SELECT country, id FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, id ASC"
    )
    assert norm_rows(rows) == [("DE", 43), ("DE", 46), ("CH", 3), ("CH", 45)]


def test_aggregates_min_max_count():
    header, rows = query_ok(
        "SELECT product, COUNT(price) AS c, MIN(price) AS lo, MAX(price) AS hi, COUNT(*) AS n "
        "FROM payments.pampas GROUP BY product ORDER BY product"
    )
    assert header == ["product", "c", "lo", "hi", "n"]
    assert norm_rows(rows) == [
        ("CPU", 7, 3.49, 99.99, 7),
        ("GPU", 6, 3.99, 69.99, 6),
        ("HDMI", 7, 2.49, 49.99, 7),
        ("HDU", 5, 4.99, 30, 5),
        ("TPU", 5, 5.49, 59.99, 5),
    ]


def test_aggregate_without_group_by():
    header, rows = query_ok("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert norm_rows(rows) == [(17,)]


def test_having():
    _, rows = query_ok(
        "SELECT id, COUNT(*) AS n FROM payments.pampas GROUP BY id "
        "HAVING COUNT(*) >= 4 ORDER BY id"
    )
    assert norm_rows(rows) == [(3, 4), (4, 8), (33, 4)]


def test_left_join_null():
    header, rows = query_ok(
        "SELECT p.id, p.name, o.item FROM people AS p LEFT JOIN orders AS o ON p.id = o.pid",
        data=DATA_JOIN,
    )
    assert header == ["id", "name", "item"]
    assert sorted(norm_rows(rows), key=str) == sorted(
        [(1, "Ann", "pen"), (1, "Ann", "cup"), (2, "Bob", "NULL"), (3, "Cid", "NULL")], key=str
    )


def test_right_join_null():
    _, rows = query_ok(
        "SELECT p.name, o.item FROM people AS p RIGHT JOIN orders AS o ON p.id = o.pid",
        data=DATA_JOIN,
    )
    assert sorted(norm_rows(rows)) == sorted([("Ann", "pen"), ("Ann", "cup"), ("NULL", "hat")])


def test_full_join_null():
    _, rows = query_ok(
        "SELECT p.name, o.item FROM people AS p FULL JOIN orders AS o ON p.id = o.pid",
        data=DATA_JOIN,
    )
    assert sorted(norm_rows(rows)) == sorted(
        [("Ann", "pen"), ("Ann", "cup"), ("Bob", "NULL"), ("Cid", "NULL"), ("NULL", "hat")]
    )


def test_inner_join_drops_unmatched():
    _, rows = query_ok(
        "SELECT p.name, o.item FROM people AS p INNER JOIN orders AS o ON p.id = o.pid",
        data=DATA_JOIN,
    )
    assert sorted(norm_rows(rows)) == sorted([("Ann", "pen"), ("Ann", "cup")])


def test_dotted_filename_in_nested_dir():
    header, rows = query_ok("SELECT name FROM sub.my_file WHERE id = 2", data=DATA_DOTTED)
    assert header == ["name"]
    assert norm_rows(rows) == [("b",)]


def test_leading_whitespace_ignored():
    _, rows = query_ok("   \n   SELECT id\n      FROM users\n   WHERE id = 1")
    assert norm_rows(rows) == [(1,)]


def test_like_patterns():
    _, rows = query_ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar__'")
    assert norm_rows(rows) == [("Darin",)]
    _, rows = query_ok(
        "SELECT first_name FROM users WHERE first_name LIKE 'Dar%' ORDER BY first_name"
    )
    assert norm_rows(rows) == [("Darin",), ("Darryl",)]


def test_non_csv_file_not_a_table():
    assert run("SELECT id FROM notes").returncode != 0


def test_group_by_violation_is_error():
    res = run(
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    assert res.returncode != 0


def test_unknown_table_is_error():
    assert run("SELECT id FROM nope").returncode != 0
