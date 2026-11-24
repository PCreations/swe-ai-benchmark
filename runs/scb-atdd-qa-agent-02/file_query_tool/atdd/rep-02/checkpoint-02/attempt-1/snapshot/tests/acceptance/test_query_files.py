import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
TIMEOUT = 50


def run(sql, data=DATA, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT)
    )


def norm(cell):
    cell = cell.strip()
    try:
        f = float(cell)
    except ValueError:
        return cell
    return f"{round(f, 6):g}"


def parse_md(stdout):
    """Parse a markdown table into (header, rows); tolerant to alignment markers."""
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table in output:\n{stdout}"
    table = []
    for line in lines:
        inner = line[1:]
        if inner.endswith("|"):
            inner = inner[:-1]
        cells = [c.strip() for c in inner.split("|")]
        if all(c and set(c) <= set(":- ") for c in cells):
            continue  # separator row
        table.append(cells)
    header, rows = table[0], table[1:]
    return header, [[norm(c) for c in r] for r in rows]


def ok(res):
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def rows_of(*rows):
    return [[norm(str(c)) for c in r] for r in rows]


def read_csv(path):
    with open(path, newline="") as fh:
        return list(csv.reader(fh))


JOIN_SPENT = rows_of(
    (1, 5.49, "Rori"), (2, 48.97, "Darin"), (3, 74.46, "Sheilah"),
    (4, 335.93, "Teodor"), (5, 39.48, "Mirelle"), (19, 54.97, "Darryl"),
    (31, 53.47, "Othilia"), (32, 6.78, "Gaylene"), (33, 108.96, "Osmond"),
)


def test_distinct_like_from_sql_file(tmp_path):
    q = tmp_path / "query.sql"
    q.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = ok(run(q))
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_group_by_count_with_alias():
    sql = (
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    header, rows = ok(run(sql))
    assert header == ["country", "People"]
    assert sorted(rows) == rows_of(("AR", 3), ("FR", 1))


def test_inner_join_nested_table_sum():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id, u.first_name"
    )
    header, rows = ok(run(sql))
    assert header == ["id", "spent", "first_name"]
    assert sorted(rows, key=lambda r: float(r[0])) == JOIN_SPENT


def test_join_order_by_alias_desc_and_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id, u.first_name\nORDER BY spent desc"
    )
    header, rows = ok(run(sql, out=out))
    expected = sorted(JOIN_SPENT, key=lambda r: -float(r[1]))
    assert header == ["id", "spent", "first_name"]
    assert rows == expected
    assert out.exists()
    data = read_csv(out)
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert [[norm(c) for c in r] for r in data[1:]] == expected


def test_out_overwrites_existing_file(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("old,content\n1,2\n3,4\n5,6\n")
    ok(run("SELECT id FROM users WHERE id = 1", out=out))
    data = read_csv(out)
    assert data[0] == ["id"]
    assert [[norm(c) for c in r] for r in data[1:]] == [["1"]]


def test_out_creates_file_in_new_location(tmp_path):
    out = tmp_path / "result.csv"
    ok(run("SELECT first_name FROM users WHERE id = 2", out=out))
    assert read_csv(out) == [["first_name"], ["Darin"]]


def test_null_printed_for_empty_value():
    header, rows = ok(run("SELECT first_name, country FROM users WHERE id = 4"))
    assert header == ["first_name", "country"]
    assert rows == [["Teodor", "NULL"]]


def test_where_and_or_not_parentheses():
    sql = (
        "SELECT id, first_name FROM users "
        "WHERE (country = 'CH' OR country = 'DE') AND NOT car = 'Ford' ORDER BY id"
    )
    header, rows = ok(run(sql))
    assert header == ["id", "first_name"]
    assert rows == rows_of((43, "Willard"), (45, "Cristabel"))


def test_numeric_comparisons():
    header, rows = ok(
        run("SELECT id FROM users WHERE id >= 31 AND id < 44 AND id != 32 ORDER BY id")
    )
    assert rows == rows_of((31,), (33,), (43,))


def test_greater_and_less_equal():
    header, rows = ok(run("SELECT id FROM users WHERE id > 45 AND id <= 47 ORDER BY id"))
    assert rows == rows_of((46,), (47,))


def test_order_by_limit_offset_numeric():
    header, rows = ok(run("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 4"))
    assert header == ["id"]
    assert rows == rows_of((5,), (19,), (31,))


def test_limit_only():
    header, rows = ok(run("SELECT first_name FROM users ORDER BY id DESC LIMIT 2"))
    assert rows == [["Olivia"], ["Juanita"]]


def test_limit_zero_gives_header_only():
    header, rows = ok(run("SELECT first_name FROM users ORDER BY id LIMIT 0"))
    assert header == ["first_name"]
    assert rows == []


def test_order_by_multiple_items_and_aggregate():
    sql = (
        "SELECT car, COUNT(*) AS n FROM users GROUP BY car "
        "ORDER BY COUNT(*) DESC, car ASC"
    )
    header, rows = ok(run(sql))
    assert header == ["car", "n"]
    assert rows == rows_of(
        ("Ferarri", 5), ("Ford", 4), ("Chevy", 2), ("Mazda", 2),
        ("Toyota", 2), ("Dodge", 1), ("Honda", 1),
    )


def test_aggregates_count_column_skips_nulls_min_max():
    sql = (
        "SELECT product, COUNT(*) AS n, COUNT(department) AS d, "
        "MIN(price) AS lo, MAX(price) AS hi FROM payments.pampas "
        "GROUP BY product ORDER BY product"
    )
    header, rows = ok(run(sql))
    assert header == ["product", "n", "d", "lo", "hi"]
    assert rows == rows_of(
        ("CPU", 7, 2, 3.49, 99.99), ("GPU", 6, 3, 3.99, 69.99),
        ("HDMI", 7, 4, 2.49, 49.99), ("HDU", 5, 2, 4.99, 30),
        ("TPU", 5, 3, 5.49, 59.99),
    )


def test_aggregate_without_group_by():
    header, rows = ok(run("SELECT COUNT(*) AS c FROM users"))
    assert header == ["c"]
    assert rows == [["17"]]


def test_having_with_aggregate():
    sql = (
        "SELECT p.id, SUM(p.price) AS s FROM payments.pampas AS p "
        "GROUP BY p.id HAVING COUNT(*) >= 4 ORDER BY p.id"
    )
    header, rows = ok(run(sql))
    assert header == ["id", "s"]
    assert rows == rows_of((3, 74.46), (4, 335.93), (33, 108.96))


def test_left_join_unmatched_rows_null():
    sql = (
        "SELECT u.id, u.first_name, p.product FROM users AS u "
        "LEFT JOIN payments.pampas AS p ON u.id = p.id WHERE u.id > 40 ORDER BY u.id"
    )
    header, rows = ok(run(sql))
    assert header == ["id", "first_name", "product"]
    assert rows == rows_of(
        (43, "Willard", "NULL"), (44, "Brady", "NULL"), (45, "Cristabel", "NULL"),
        (46, "Joice", "NULL"), (47, "Wilden", "NULL"), (48, "Irita", "NULL"),
        (49, "Juanita", "NULL"), (50, "Olivia", "NULL"),
    )


def test_right_join_unmatched_rows_null():
    sql = (
        "SELECT u.id, p.product FROM payments.pampas AS p "
        "RIGHT JOIN users AS u ON p.id = u.id WHERE u.id >= 46 ORDER BY u.id"
    )
    header, rows = ok(run(sql))
    assert header == ["id", "product"]
    assert rows == rows_of(
        (46, "NULL"), (47, "NULL"), (48, "NULL"), (49, "NULL"), (50, "NULL")
    )


def test_full_join_count():
    sql = (
        "SELECT COUNT(*) AS c FROM users AS u "
        "FULL JOIN payments.pampas AS p ON u.id = p.id"
    )
    header, rows = ok(run(sql))
    # 30 matched payment rows + 8 users without payments
    assert rows == [["38"]]


def test_like_prefix_order_desc():
    header, rows = ok(
        run("SELECT first_name FROM users WHERE job LIKE 'Senior%' ORDER BY first_name DESC")
    )
    assert rows == [["Joice"], ["Irita"]]


def test_dot_in_filename_replaced_with_underscore():
    header, rows = ok(
        run(
            "SELECT region, SUM(amount) AS total FROM sales.q1_2024 "
            "GROUP BY region ORDER BY region"
        )
    )
    assert header == ["region", "total"]
    assert rows == rows_of(("north", 17), ("south", 25))


def test_leading_whitespace_and_lowercase_keywords():
    header, rows = ok(run("   \n\t  select id from users where id = 2"))
    assert header == ["id"]
    assert rows == [["2"]]


def test_select_star_column_order():
    header, rows = ok(run("SELECT * FROM users WHERE id = 1"))
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert rows == [["1", "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"]]


def test_select_column_order_follows_select_list():
    header, rows = ok(run("SELECT phone, id, first_name FROM users WHERE id = 3"))
    assert header == ["phone", "id", "first_name"]
    assert rows == [["Samsung", "3", "Sheilah"]]


def test_non_grouped_column_is_error():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    assert run(sql).returncode != 0


def test_unknown_table_is_error():
    assert run("SELECT id FROM does_not_exist").returncode != 0


def test_non_csv_file_is_not_a_table():
    # data/notes.txt exists but must not be loaded as a table
    assert run("SELECT * FROM notes").returncode != 0


def test_missing_required_args_is_error():
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--sql", "SELECT id FROM users"],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
    )
    assert res.returncode != 0
