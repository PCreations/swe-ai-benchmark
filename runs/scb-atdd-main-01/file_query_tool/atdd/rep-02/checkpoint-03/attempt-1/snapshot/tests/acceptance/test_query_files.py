import csv
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
TIMEOUT = 50


def run(sql, data=DATA, out=None, cwd=ROOT):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
    )


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_sep(cells):
    return all(c and set(c) <= set("-:") for c in cells)


def parse_md(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    assert _is_sep(_cells(lines[1])), f"missing separator row:\n{stdout}"
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} vs {header}"
    return header, rows


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.reader(f))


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
SPENT_DESC = sorted(SPENT, key=lambda r: -float(r[1]))

JOIN_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)


# ---------------------------------------------------------------- spec examples


def test_distinct_like_from_sql_file():
    header, rows = query(DATA / "query.sql")
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_distinct_like_raw_sql():
    header, rows = query(
        "SELECT DISTINCT country FROM users WHERE users.job LIKE '%Assistant%'"
    )
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_group_by_count_star_with_quoted_alias():
    header, rows = query(
        "SELECT country, COUNT(*) as \"People\"\nFROM users\n"
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert sorted(rows) == [["AR", "3"], ["FR", "1"]]


def test_inner_join_nested_table_group_sum():
    header, rows = query(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert sorted(rows, key=lambda r: int(r[0])) == SPENT


def test_join_order_by_alias_desc():
    header, rows = query(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert rows == SPENT_DESC


def test_out_file_written(tmp_path):
    out = tmp_path / "out.csv"
    _, rows = query(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert out.exists()
    data = read_csv(out)
    assert len(data) == 1 + len(SPENT)
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert data[1:] == SPENT_DESC
    assert data[1:] == rows


def test_out_file_overwritten_and_header(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("old,content\n1,2\n3,4\n5,6\n")
    query("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert read_csv(out) == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


def test_no_out_file_not_created(tmp_path):
    res = run("SELECT id FROM users WHERE id = 1", cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert list(tmp_path.iterdir()) == []
    assert parse_md(res.stdout) == (["id"], [["1"]])


# ---------------------------------------------------------------- basics


def test_select_columns():
    header, rows = query("SELECT id, first_name, car FROM users WHERE id = 3")
    assert header == ["id", "first_name", "car"]
    assert rows == [["3", "Sheilah", "Ford"]]


def test_select_list_order_respected():
    header, rows = query("SELECT car, id FROM users WHERE id = 3")
    assert header == ["car", "id"]
    assert rows == [["Ford", "3"]]


def test_leading_whitespace_ignored():
    header, rows = query(
        "   \n\n    SELECT first_name\n      FROM users\n   WHERE id = 1"
    )
    assert header == ["first_name"]
    assert rows == [["Rori"]]


def test_leading_whitespace_in_sql_file(tmp_path):
    q = tmp_path / "q.sql"
    q.write_text("\n\n   SELECT first_name\n   FROM users\n   WHERE id = 2\n")
    _, rows = query(q)
    assert rows == [["Darin"]]


def test_integer_comparison_is_numeric():
    _, rows = query("SELECT id FROM users WHERE id < 10 ORDER BY id")
    assert rows == [["1"], ["2"], ["3"], ["4"], ["5"]]


def test_order_by_numeric_not_lexicographic():
    _, rows = query("SELECT id FROM users WHERE id < 20 ORDER BY id DESC")
    assert rows == [["19"], ["5"], ["4"], ["3"], ["2"], ["1"]]


def test_comparison_operators():
    _, rows = query("SELECT id FROM users WHERE id >= 46 AND id != 48 ORDER BY id")
    assert rows == [["46"], ["47"], ["49"], ["50"]]
    _, rows = query("SELECT id FROM users WHERE id > 48 ORDER BY id")
    assert rows == [["49"], ["50"]]
    _, rows = query("SELECT id FROM users WHERE id <= 2 ORDER BY id")
    assert rows == [["1"], ["2"]]


def test_string_equality():
    _, rows = query("SELECT first_name FROM users WHERE country = 'FR'")
    assert rows == [["Darryl"]]


def test_boolean_or_not_parentheses():
    _, rows = query(
        "SELECT id FROM users WHERE (country = 'CH' OR country = 'DE') "
        "AND NOT (car = 'Ford') ORDER BY id"
    )
    assert rows == [["43"], ["45"]]


def test_and_binds_tighter_than_or():
    _, rows = query(
        "SELECT id FROM users WHERE country = 'FR' OR country = 'DE' AND car = 'Ford' "
        "ORDER BY id"
    )
    assert rows == [["19"], ["46"]]


def test_not_like():
    _, rows = query(
        "SELECT id FROM users WHERE country = 'AR' AND NOT job LIKE '%Engineer%' "
        "AND id < 40 ORDER BY id"
    )
    assert rows == [["2"], ["5"], ["32"]]


def test_like_prefix_and_underscore():
    _, rows = query(
        "SELECT first_name FROM users WHERE first_name LIKE 'O%' ORDER BY first_name"
    )
    assert rows == [["Olivia"], ["Osmond"], ["Othilia"]]
    _, rows = query("SELECT first_name FROM users WHERE first_name LIKE 'Ror_'")
    assert rows == [["Rori"]]


def test_order_by_multiple_items():
    _, rows = query(
        "SELECT country, first_name FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, first_name ASC"
    )
    assert rows == [
        ["DE", "Joice"],
        ["DE", "Willard"],
        ["CH", "Cristabel"],
        ["CH", "Sheilah"],
    ]


def test_limit():
    _, rows = query("SELECT id FROM users ORDER BY id LIMIT 3")
    assert rows == [["1"], ["2"], ["3"]]


def test_limit_offset():
    _, rows = query("SELECT id FROM users ORDER BY id LIMIT 2 OFFSET 3")
    assert rows == [["4"], ["5"]]


def test_limit_zero_gives_header_only():
    header, rows = query("SELECT id, first_name FROM users LIMIT 0")
    assert header == ["id", "first_name"]
    assert rows == []


def test_offset_without_limit():
    _, rows = query("SELECT id FROM users ORDER BY id DESC OFFSET 15")
    assert rows == [["2"], ["1"]]


def test_column_alias():
    header, rows = query("SELECT first_name AS name FROM users WHERE id = 1")
    assert header == ["name"]
    assert rows == [["Rori"]]


def test_table_alias_qualified_columns():
    _, rows = query("SELECT u.first_name FROM users AS u WHERE u.id = 2")
    assert rows == [["Darin"]]


def test_keywords_case_insensitive():
    _, rows = query("select first_name from users where id = 2")
    assert rows == [["Darin"]]


# ---------------------------------------------------------------- aggregates


def test_count_star_no_group():
    header, rows = query("SELECT COUNT(*) FROM users")
    assert len(header) == 1
    assert rows == [["17"]]


def test_count_star_on_filter():
    _, rows = query("SELECT COUNT(*) AS n FROM payments.pampas WHERE product = 'CPU'")
    assert rows == [["7"]]


def test_min_max_sum():
    header, rows = query(
        "SELECT MIN(price) AS lo, MAX(price) AS hi, SUM(price) AS total "
        "FROM payments.pampas WHERE product = 'HDMI'"
    )
    assert header == ["lo", "hi", "total"]
    assert rows == [["2.49", "49.99", "166.43"]]


def test_min_max_integer_column():
    _, rows = query("SELECT MIN(id) AS lo, MAX(id) AS hi FROM users WHERE country = 'AR'")
    assert rows == [["1", "50"]]


def test_sum_integer_column():
    _, rows = query("SELECT SUM(id) AS s FROM users WHERE id < 10")
    assert rows == [["15"]]


def test_group_by_with_having():
    header, rows = query(
        "SELECT product, COUNT(*) AS n FROM payments.pampas "
        "GROUP BY product HAVING COUNT(*) > 6 ORDER BY product"
    )
    assert header == ["product", "n"]
    assert rows == [["CPU", "7"], ["HDMI", "7"]]


def test_having_with_boolean_logic_and_sum():
    _, rows = query(
        "SELECT id, SUM(price) AS total FROM payments.pampas GROUP BY id "
        "HAVING SUM(price) > 70 AND NOT (COUNT(*) > 5) ORDER BY id"
    )
    assert rows == [["3", "74.46"], ["33", "108.96"]]


def test_group_by_order_by_aggregate_and_limit():
    _, rows = query(
        "SELECT equipment_used, COUNT(*) AS n FROM payments.pampas "
        "GROUP BY equipment_used ORDER BY n DESC LIMIT 1"
    )
    assert rows == [["Forklift", "13"]]


def test_group_by_multiple_columns():
    _, rows = query(
        "SELECT country, car, COUNT(*) AS n FROM users "
        "WHERE country = 'DE' OR country = 'CH' "
        "GROUP BY country, car ORDER BY country, car"
    )
    assert rows == [
        ["CH", "Ferarri", "1"],
        ["CH", "Ford", "1"],
        ["DE", "Ford", "1"],
        ["DE", "Honda", "1"],
    ]


def test_non_grouped_column_is_error():
    res = run(
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    assert res.returncode != 0


# ---------------------------------------------------------------- joins / NULL


def test_left_join_count_column_ignores_null():
    header, rows = query(
        "SELECT u.id, COUNT(p.product) AS n FROM users AS u "
        "LEFT JOIN payments.pampas AS p ON u.id = p.id "
        "WHERE u.id > 40 GROUP BY u.id ORDER BY u.id"
    )
    assert header == ["id", "n"]
    assert rows == [[str(i), "0"] for i in (43, 44, 45, 46, 47, 48, 49, 50)]


def test_left_join_prints_null():
    _, rows = query(
        "SELECT u.first_name, p.product FROM users AS u "
        "LEFT JOIN payments.pampas AS p ON u.id = p.id WHERE u.id = 43"
    )
    assert rows == [["Willard", "NULL"]]


def test_inner_join_basic():
    _, rows = query(
        "SELECT l.k, l.lv, r.rv FROM misc.left_side AS l "
        "INNER JOIN misc.right_side AS r ON l.k = r.k ORDER BY l.k"
    )
    assert rows == [["2", "b", "x"], ["3", "c", "y"]]


def test_left_join():
    _, rows = query(
        "SELECT l.k, l.lv, r.rv FROM misc.left_side AS l "
        "LEFT JOIN misc.right_side AS r ON l.k = r.k ORDER BY l.k"
    )
    assert rows == [["1", "a", "NULL"], ["2", "b", "x"], ["3", "c", "y"]]


def test_right_join():
    _, rows = query(
        "SELECT r.k, l.lv, r.rv FROM misc.left_side AS l "
        "RIGHT JOIN misc.right_side AS r ON l.k = r.k ORDER BY r.k"
    )
    assert rows == [["2", "b", "x"], ["3", "c", "y"], ["4", "NULL", "z"]]


def test_full_join():
    _, rows = query(
        "SELECT l.k AS lk, r.k AS rk, l.lv, r.rv FROM misc.left_side AS l "
        "FULL JOIN misc.right_side AS r ON l.k = r.k"
    )
    assert sorted(rows) == sorted(
        [
            ["1", "NULL", "a", "NULL"],
            ["2", "2", "b", "x"],
            ["3", "3", "c", "y"],
            ["NULL", "4", "NULL", "z"],
        ]
    )


def test_join_out_csv_shape(tmp_path):
    out = tmp_path / "o.csv"
    query(
        "SELECT l.k, r.rv FROM misc.left_side AS l "
        "LEFT JOIN misc.right_side AS r ON l.k = r.k ORDER BY l.k",
        out=out,
    )
    data = read_csv(out)
    assert data[0] == ["k", "rv"]
    assert len(data) == 4
    assert data[2] == ["2", "x"]
    assert data[3] == ["3", "y"]


# ---------------------------------------------------------------- table naming


def test_dot_in_filename_replaced_by_underscore():
    header, rows = query(
        "SELECT region, SUM(amount) AS total FROM misc.sales_2024 "
        "GROUP BY region ORDER BY region"
    )
    assert header == ["region", "total"]
    assert rows == [["north", "15"], ["south", "20"]]


def test_top_level_dot_filename(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "q1.final.csv").write_text("a,b\n1,x\n2,y\n")
    _, rows = query("SELECT b FROM q1_final WHERE a = 2", data=d)
    assert rows == [["y"]]


def test_deeply_nested_directory(tmp_path):
    d = tmp_path / "root"
    (d / "x" / "y").mkdir(parents=True)
    (d / "x" / "y" / "t.csv").write_text("a\n7\n8\n")
    _, rows = query("SELECT a FROM x.y.t ORDER BY a DESC", data=d)
    assert rows == [["8"], ["7"]]


def test_non_csv_files_ignored(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    shutil.copy(DATA / "users.csv", d / "users.csv")
    (d / "users.txt").write_text("garbage\n")
    (d / "readme.md").write_text("# hi\n")
    _, rows = query("SELECT COUNT(*) AS n FROM users", data=d)
    assert rows == [["17"]]


def test_unknown_table_is_error():
    res = run("SELECT a FROM does_not_exist")
    assert res.returncode != 0
