"""Acceptance tests for query_files.py (checkpoint 1).

Tests only use the public CLI: python query_files.py --data ... --sql ... [--out ...]
"""
import csv
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"


def run(sql, data=DATA, out=None, cwd=ROOT):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=60)


def parse_markdown(stdout):
    """Return (header, rows) from a markdown table in stdout."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table in output:\n{stdout}"

    def cells(line):
        s = line.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        return [c.strip() for c in s.split("|")]

    header = cells(lines[0])
    assert len(lines) >= 2, "missing separator row"
    sep = cells(lines[1])
    assert all(c and set(c) <= set(":-") and "-" in c for c in sep), f"bad separator: {lines[1]}"
    assert len(sep) == len(header)
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    """Normalize a cell for comparison: numbers compared numerically."""
    try:
        return round(float(v), 6)
    except (TypeError, ValueError):
        return v


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, f"stderr:\n{res.stderr}\nstdout:\n{res.stdout}"
    return parse_markdown(res.stdout)


# ---------------------------------------------------------------- spec examples


def test_distinct_with_like_from_sql_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query(f)
    assert header == ["country"]
    assert sorted(norm_rows(rows)) == [("AR",), ("FR",)]


def test_group_by_count_star_with_quoted_alias():
    header, rows = query(
        "SELECT country, COUNT(*) as \"People\"\n"
        "FROM users\n"
        "WHERE users.job LIKE '%Assistant%'\n"
        "GROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]


EXPECTED_SPENT = [
    (1, 5.49, "Rori"),
    (2, 48.97, "Darin"),
    (3, 74.46, "Sheilah"),
    (4, 335.93, "Teodor"),
    (5, 39.48, "Mirelle"),
    (19, 54.97, "Darryl"),
    (31, 53.47, "Othilia"),
    (32, 6.78, "Gaylene"),
    (33, 108.96, "Osmond"),
]

JOIN_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)


def test_nested_table_inner_join_group_by_sum():
    header, rows = query(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert sorted(norm_rows(rows)) == sorted(EXPECTED_SPENT)


def test_order_by_alias_desc():
    header, rows = query(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == sorted(EXPECTED_SPENT, key=lambda r: -r[1])


def test_out_file_written_as_csv(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_markdown(res.stdout)  # still printed to stdout
    assert len(md_rows) == 9
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert len(rows) == 10  # single header + 9 data rows
    assert len(rows[0]) == 3
    assert rows[0][0] == "id" and rows[0][2] == "first_name"
    assert norm_rows(rows[1:]) == sorted(EXPECTED_SPENT, key=lambda r: -r[1])


def test_out_file_overwritten(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("garbage\nmore,garbage,here\n" * 20)
    res = run("SELECT id, first_name FROM users WHERE id = 1", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows == [["id", "first_name"], ["1", "Rori"]]


def test_no_out_file_created_when_not_requested(tmp_path):
    before = set(os.listdir(tmp_path))
    res = run("SELECT id FROM users WHERE id = 1", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert set(os.listdir(tmp_path)) == before


# ---------------------------------------------------------------- select / where


def test_select_column_order_follows_select_list():
    header, rows = query("SELECT phone, id, first_name FROM users WHERE id = 3")
    assert header == ["phone", "id", "first_name"]
    assert norm_rows(rows) == [("Samsung", 3, "Sheilah")]


def test_null_values_printed_as_NULL():
    header, rows = query("SELECT first_name, country FROM users WHERE id = 4")
    assert header == ["first_name", "country"]
    assert rows == [["Teodor", "NULL"]]


def test_leading_whitespace_ignored():
    header, rows = query("   SELECT id\n      FROM users\n         WHERE id = 2")
    assert header == ["id"]
    assert norm_rows(rows) == [(2,)]


def test_integer_comparison_is_numeric():
    _, rows = query("SELECT id FROM users WHERE id > 40 ORDER BY id")
    assert norm_rows(rows) == [(i,) for i in [43, 44, 45, 46, 47, 48, 49, 50]]


def test_boolean_and_or_not_parentheses():
    _, rows = query(
        "SELECT id, first_name FROM users "
        "WHERE id > 40 AND NOT (country = 'AR' OR car = 'Honda') ORDER BY id"
    )
    assert norm_rows(rows) == [(45, "Cristabel"), (46, "Joice")]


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
    assert norm_rows(rows) == [(i,) for i in expected]


def test_like_prefix_pattern():
    _, rows = query("SELECT first_name FROM users WHERE job LIKE 'Senior%' ORDER BY first_name")
    assert rows == [["Irita"], ["Joice"]]


def test_string_literal_equality():
    _, rows = query("SELECT id FROM users WHERE car = 'Honda'")
    assert norm_rows(rows) == [(43,)]


# ---------------------------------------------------------------- aggregates


def test_count_column_skips_nulls():
    header, rows = query("SELECT COUNT(country), COUNT(*), COUNT(phone) FROM users")
    assert len(header) == 3
    assert norm_rows(rows) == [(16, 17, 16)]


def test_min_max_sum_numeric():
    header, rows = query(
        "SELECT MIN(price) AS lo, MAX(price) AS hi, SUM(price) AS total, COUNT(*) AS n "
        "FROM payments.pampas"
    )
    assert header == ["lo", "hi", "total", "n"]
    assert norm_rows(rows) == [(2.49, 99.99, 728.51, 30)]


def test_having_with_aggregate():
    header, rows = query(
        "SELECT product, COUNT(*) AS c FROM payments.pampas "
        "GROUP BY product HAVING COUNT(*) >= 7 ORDER BY product"
    )
    assert header == ["product", "c"]
    assert norm_rows(rows) == [("CPU", 7), ("HDMI", 7)]


def test_order_by_multiple_items_mixed_direction():
    _, rows = query(
        "SELECT country, car, COUNT(*) AS n FROM users WHERE country = 'AR' "
        "GROUP BY country, car ORDER BY n DESC, car ASC"
    )
    assert norm_rows(rows) == [
        ("AR", "Ferarri", 3),
        ("AR", "Chevy", 2),
        ("AR", "Ford", 2),
        ("AR", "Mazda", 2),
        ("AR", "Toyota", 2),
    ]


def test_non_grouped_column_is_error():
    # control: the properly grouped query works
    query(JOIN_SQL)
    res = run(
        "SELECT p.id, sum(p.price) as spent, u.first_name "
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id "
        "GROUP BY p.id"
    )
    assert res.returncode != 0


# ---------------------------------------------------------------- limit / offset


def test_limit_and_offset():
    _, rows = query("SELECT id, first_name FROM users ORDER BY id DESC LIMIT 3 OFFSET 2")
    assert norm_rows(rows) == [(48, "Irita"), (47, "Wilden"), (46, "Joice")]


def test_limit_zero_gives_header_only():
    header, rows = query("SELECT id FROM users LIMIT 0")
    assert header == ["id"]
    assert rows == []


# ---------------------------------------------------------------- joins


@pytest.fixture
def join_data(tmp_path):
    d = tmp_path / "jd"
    d.mkdir()
    (d / "a.csv").write_text("k,av\n1,x\n2,y\n3,z\n")
    (d / "b.csv").write_text("k,bv\n2,B2\n3,B3\n4,B4\n")
    return d


def test_inner_join(join_data):
    _, rows = query("SELECT a.k, a.av, b.bv FROM a INNER JOIN b ON a.k = b.k ORDER BY a.k",
                    data=join_data)
    assert norm_rows(rows) == [(2, "y", "B2"), (3, "z", "B3")]


def test_left_join(join_data):
    _, rows = query("SELECT a.k, b.bv FROM a LEFT JOIN b ON a.k = b.k ORDER BY a.k",
                    data=join_data)
    assert norm_rows(rows) == [(1, "NULL"), (2, "B2"), (3, "B3")]


def test_right_join(join_data):
    _, rows = query("SELECT b.k, a.av FROM a RIGHT JOIN b ON a.k = b.k ORDER BY b.k",
                    data=join_data)
    assert norm_rows(rows) == [(2, "y"), (3, "z"), (4, "NULL")]


def test_full_join(join_data):
    _, rows = query("SELECT a.av, b.bv FROM a FULL JOIN b ON a.k = b.k", data=join_data)
    assert sorted(norm_rows(rows)) == sorted(
        [("x", "NULL"), ("y", "B2"), ("z", "B3"), ("NULL", "B4")]
    )


def test_left_join_users_payments_nulls():
    _, rows = query(
        "SELECT u.id, p.product FROM users AS u LEFT JOIN payments.pampas AS p "
        "ON u.id = p.id WHERE u.id > 40 ORDER BY u.id"
    )
    assert norm_rows(rows) == [(i, "NULL") for i in [43, 44, 45, 46, 47, 48, 49, 50]]


# ---------------------------------------------------------------- table naming


def test_dot_in_filename_replaced_with_underscore(tmp_path):
    d = tmp_path / "dd"
    (d / "sub").mkdir(parents=True)
    (d / "sales.2024.csv").write_text("id,amt\n1,10\n2,20\n")
    (d / "sub" / "x.y.csv").write_text("id,v\n7,seven\n")
    _, rows = query("SELECT SUM(amt) AS s FROM sales_2024", data=d)
    assert norm_rows(rows) == [(30,)]
    _, rows = query("SELECT v FROM sub.x_y", data=d)
    assert rows == [["seven"]]


def test_deeply_nested_table(tmp_path):
    d = tmp_path / "deep"
    (d / "a" / "b").mkdir(parents=True)
    (d / "a" / "b" / "t.csv").write_text("id,name\n1,one\n2,two\n")
    _, rows = query("SELECT name FROM a.b.t WHERE id = 2", data=d)
    assert rows == [["two"]]


def test_non_csv_files_ignored(tmp_path):
    d = tmp_path / "mixed"
    d.mkdir()
    (d / "t.csv").write_text("id\n1\n")
    (d / "notes.txt").write_text("id\n9\n")
    _, rows = query("SELECT id FROM t", data=d)
    assert norm_rows(rows) == [(1,)]
    res = run("SELECT id FROM notes", data=d)
    assert res.returncode != 0
