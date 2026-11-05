"""Acceptance tests for query_files.py (checkpoint 1).

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import csv
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
MAIN = HERE / "data" / "main"
SMALL = HERE / "data" / "small"
NESTED = HERE / "data" / "nested"


# --------------------------------------------------------------------------- helpers
def run(sql, data=MAIN, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(ROOT))


def parse_markdown(text):
    """Parse a markdown table from stdout -> (header, rows). Alignment-agnostic."""
    lines = [l.strip() for l in text.splitlines() if l.strip().startswith("|")]
    assert lines, "no markdown table found in stdout:\n" + text
    table = []
    for body in lines:
        body = body[1:]
        if body.endswith("|"):
            body = body[:-1]
        table.append([c.strip() for c in body.split("|")])
    assert len(table) >= 2, "missing separator row"
    sep = table[1]
    assert all(c and set(c) <= set(":-") and "-" in c for c in sep), "bad separator row: %r" % (sep,)
    return table[0], table[2:]


def norm(cell):
    """Normalise numbers so that '30', '30.0' and float noise compare equal."""
    try:
        return round(float(cell), 6)
    except (TypeError, ValueError):
        return cell


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=MAIN):
    res = run(sql, data=data)
    assert res.returncode == 0, "exit %s\nstdout:\n%s\nstderr:\n%s" % (res.returncode, res.stdout, res.stderr)
    return parse_markdown(res.stdout)


def assert_ordered(sql, header, rows, data=MAIN):
    h, r = query(sql, data)
    assert h == header
    assert norm_rows(r) == norm_rows(rows)


def assert_unordered(sql, header, rows, data=MAIN):
    h, r = query(sql, data)
    assert h == header
    assert sorted(norm_rows(r), key=repr) == sorted(norm_rows(rows), key=repr)


SPENT_BY_USER = [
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

JOIN_GROUP_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""


# --------------------------------------------------------------------------- spec examples
def test_spec_distinct_like_from_sql_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n")
    assert_unordered(f, ["country"], [["AR"], ["FR"]])


def test_spec_group_by_count_with_quoted_alias():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    assert_unordered(sql, ["country", "People"], [["AR", "3"], ["FR", "1"]])


def test_spec_join_nested_table_group_by_sum():
    assert_unordered(JOIN_GROUP_SQL, ["id", "spent", "first_name"], SPENT_BY_USER)


def test_spec_join_order_by_alias_desc():
    assert_ordered(JOIN_GROUP_SQL + "\nORDER BY spent desc", ["id", "spent", "first_name"], SPENT_BY_USER)


def test_spec_out_file_written(tmp_path):
    out = tmp_path / "out.csv"
    res = run(JOIN_GROUP_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    _, md_rows = parse_markdown(res.stdout)  # stdout still printed
    assert norm_rows(md_rows) == norm_rows(SPENT_BY_USER)
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert len(rows) == 1 + len(SPENT_BY_USER)
    assert len(rows[0]) == 3
    assert rows[0][0] == "id" and rows[0][2] == "first_name"
    assert norm_rows(rows[1:]) == norm_rows(SPENT_BY_USER)


def test_ungrouped_column_is_an_error():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    assert run(sql).returncode != 0


# --------------------------------------------------------------------------- output
def test_no_out_file_created_without_flag():
    before = set(os.listdir(ROOT))
    res = run("SELECT id FROM users WHERE id = 1")
    assert res.returncode == 0, res.stderr
    assert set(os.listdir(ROOT)) == before


def test_out_file_overwritten_and_header_matches_select(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("old,content\n1,2\n3,4\n5,6\n")
    res = run("SELECT first_name, id FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows == [["first_name", "id"], ["Rori", "1"], ["Darin", "2"]]


def test_null_printed_for_empty_value():
    assert_ordered("SELECT id, country FROM users WHERE id = 4", ["id", "country"], [["4", "NULL"]])


def test_column_order_follows_select_list():
    assert_ordered(
        "SELECT phone, first_name, id FROM users WHERE id = 3",
        ["phone", "first_name", "id"],
        [["Samsung", "Sheilah", "3"]],
    )


def test_column_alias_without_quotes():
    assert_ordered("SELECT first_name AS name FROM users WHERE id = 5", ["name"], [["Mirelle"]])


def test_empty_result_prints_header_only():
    h, r = query("SELECT id, first_name FROM users WHERE id = 999")
    assert h == ["id", "first_name"]
    assert r == []


# --------------------------------------------------------------------------- query syntax
def test_leading_whitespace_and_lowercase_keywords():
    assert_ordered("   \n\t  select first_name from users where id = 2", ["first_name"], [["Darin"]])


def test_trailing_semicolon_accepted_in_file(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text("SELECT first_name FROM users WHERE id = 1;\n")
    assert_ordered(f, ["first_name"], [["Rori"]])


def test_numeric_comparisons():
    assert_unordered("SELECT id FROM users WHERE id > 45", ["id"], [["46"], ["47"], ["48"], ["49"], ["50"]])
    assert_unordered("SELECT id FROM users WHERE id >= 49", ["id"], [["49"], ["50"]])
    assert_unordered("SELECT id FROM users WHERE id < 3", ["id"], [["1"], ["2"]])
    assert_unordered("SELECT id FROM users WHERE id <= 2", ["id"], [["1"], ["2"]])


def test_string_equality_and_inequality():
    assert_unordered("SELECT first_name FROM users WHERE country = 'DE'", ["first_name"], [["Willard"], ["Joice"]])
    assert_unordered(
        "SELECT first_name FROM users WHERE car != 'Ford' AND country = 'CH'",
        ["first_name"], [["Cristabel"]],
    )


def test_boolean_and_or_not_parentheses():
    sql = """SELECT id FROM users
WHERE (country = 'CH' OR country = 'DE') AND NOT (car = 'Ford')"""
    assert_unordered(sql, ["id"], [["43"], ["45"]])


def test_and_binds_tighter_than_or():
    sql = "SELECT id FROM users WHERE country = 'FR' OR country = 'CH' AND car = 'Ford'"
    assert_unordered(sql, ["id"], [["3"], ["19"]])


def test_like_prefix_and_underscore():
    assert_unordered("SELECT first_name FROM users WHERE first_name LIKE 'Dar%'", ["first_name"], [["Darin"], ["Darryl"]])
    assert_unordered("SELECT first_name FROM users WHERE first_name LIKE 'Ir_ta'", ["first_name"], [["Irita"]])


def test_table_qualified_columns_without_alias():
    assert_ordered("SELECT users.first_name FROM users WHERE users.id = 43", ["first_name"], [["Willard"]])


# --------------------------------------------------------------------------- aggregates
def test_aggregates_without_group_by():
    h, r = query("SELECT COUNT(*), MIN(price), MAX(price), SUM(price) FROM payments.pampas WHERE id = 4")
    assert len(h) == 4
    assert norm_rows(r) == norm_rows([["8", "5.99", "99.99", "335.93"]])


def test_count_column_ignores_nulls():
    assert_ordered(
        "SELECT COUNT(department) AS n, COUNT(*) AS total FROM payments.pampas",
        ["n", "total"], [["14", "30"]],
    )


def test_min_max_on_strings():
    assert_ordered(
        "SELECT MIN(first_name) AS lo, MAX(first_name) AS hi FROM users",
        ["lo", "hi"], [["Brady", "Willard"]],
    )


def test_having_with_aggregate():
    sql = """SELECT car, COUNT(*) AS n FROM users
GROUP BY car
HAVING COUNT(*) >= 4"""
    assert_unordered(sql, ["car", "n"], [["Ferarri", "5"], ["Ford", "4"]])


def test_having_with_boolean_logic():
    sql = """SELECT id, SUM(price) AS total FROM payments.pampas
GROUP BY id
HAVING SUM(price) > 60 AND NOT COUNT(*) > 5"""
    assert_unordered(sql, ["id", "total"], [["3", "74.46"], ["33", "108.96"]])


def test_group_by_multiple_columns():
    sql = """SELECT country, car, COUNT(*) AS n FROM users
WHERE country = 'AR' AND (car = 'Ford' OR car = 'Mazda')
GROUP BY country, car"""
    assert_unordered(sql, ["country", "car", "n"], [["AR", "Ford", "2"], ["AR", "Mazda", "2"]])


# --------------------------------------------------------------------------- ordering / paging
def test_order_by_numeric_not_lexicographic():
    assert_ordered(
        "SELECT id FROM users WHERE id < 40 ORDER BY id DESC",
        ["id"], [["33"], ["32"], ["31"], ["19"], ["5"], ["4"], ["3"], ["2"], ["1"]],
    )


def test_order_by_multiple_items():
    sql = ("SELECT country, first_name FROM users WHERE country = 'CH' OR country = 'DE' "
           "ORDER BY country DESC, first_name ASC")
    assert_ordered(
        sql, ["country", "first_name"],
        [["DE", "Joice"], ["DE", "Willard"], ["CH", "Cristabel"], ["CH", "Sheilah"]],
    )


def test_order_by_default_ascending():
    assert_ordered(
        "SELECT first_name FROM users WHERE country = 'DE' ORDER BY first_name",
        ["first_name"], [["Joice"], ["Willard"]],
    )


def test_limit_and_offset():
    assert_ordered("SELECT id FROM users ORDER BY id LIMIT 3", ["id"], [["1"], ["2"], ["3"]])
    assert_ordered("SELECT id FROM users ORDER BY id LIMIT 2 OFFSET 3", ["id"], [["4"], ["5"]])
    assert_ordered("SELECT id FROM users ORDER BY id LIMIT 0", ["id"], [])
    assert_ordered("SELECT id FROM users ORDER BY id LIMIT 5 OFFSET 15", ["id"], [["49"], ["50"]])


# --------------------------------------------------------------------------- joins
def test_inner_join():
    sql = "SELECT p.name, o.item FROM people AS p INNER JOIN orders AS o ON p.id = o.pid"
    assert_unordered(sql, ["name", "item"], [["Bob", "Pen"], ["Cid", "Cup"], ["Cid", "Hat"]], data=SMALL)


def test_left_join_fills_null():
    sql = "SELECT p.name, o.item FROM people AS p LEFT JOIN orders AS o ON p.id = o.pid"
    assert_unordered(sql, ["name", "item"],
                     [["Ann", "NULL"], ["Bob", "Pen"], ["Cid", "Cup"], ["Cid", "Hat"]], data=SMALL)


def test_right_join_fills_null():
    sql = "SELECT p.name, o.item FROM people AS p RIGHT JOIN orders AS o ON p.id = o.pid"
    assert_unordered(sql, ["name", "item"],
                     [["Bob", "Pen"], ["Cid", "Cup"], ["Cid", "Hat"], ["NULL", "Box"]], data=SMALL)


def test_full_join_fills_null_both_sides():
    sql = "SELECT p.name, o.item FROM people AS p FULL JOIN orders AS o ON p.id = o.pid"
    assert_unordered(sql, ["name", "item"],
                     [["Ann", "NULL"], ["Bob", "Pen"], ["Cid", "Cup"], ["Cid", "Hat"], ["NULL", "Box"]],
                     data=SMALL)


def test_left_join_count_column_with_group_by():
    sql = """SELECT p.name, COUNT(o.item) AS n FROM people AS p LEFT JOIN orders AS o ON p.id = o.pid
GROUP BY p.name ORDER BY p.name"""
    assert_ordered(sql, ["name", "n"], [["Ann", "0"], ["Bob", "1"], ["Cid", "2"]], data=SMALL)


def test_join_with_where_and_order():
    sql = """SELECT u.first_name, p.product, p.price
FROM users AS u INNER JOIN payments.pampas AS p ON u.id = p.id
WHERE u.id = 32
ORDER BY p.price DESC"""
    assert_ordered(sql, ["first_name", "product", "price"],
                   [["Gaylene", "CPU", "4.29"], ["Gaylene", "HDMI", "2.49"]])


# --------------------------------------------------------------------------- table naming
def test_nested_table_with_dot_in_filename():
    assert_unordered("SELECT city FROM region.eu.cities_v2", ["city"], [["Paris"], ["Berlin"]], data=NESTED)


def test_nested_table_one_level():
    assert_ordered("SELECT code, city FROM region.top", ["code", "city"], [["7", "Lima"]], data=NESTED)


def test_unknown_table_is_an_error():
    assert run("SELECT id FROM nope").returncode != 0


def test_non_csv_files_ignored():
    assert run("SELECT x FROM payments.ignored").returncode != 0
