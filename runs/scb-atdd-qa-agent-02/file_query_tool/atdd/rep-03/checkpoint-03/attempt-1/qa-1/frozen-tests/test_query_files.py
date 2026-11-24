from conftest import (
    DATA,
    assert_rows,
    check,
    parse_csv_file,
    parse_markdown,
    run_query,
)

SPENT_ROWS = [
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

JOIN_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""


# ---------- spec examples ----------

def test_distinct_with_like_from_sql_file(tmp_path):
    sql = tmp_path / "query.sql"
    sql.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    check(run_query(sql), ["country"], [["AR"], ["FR"]])


def test_group_by_count_star_with_quoted_alias():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    check(run_query(sql), ["country", "People"], [["AR", "3"], ["FR", "1"]])


def test_inner_join_nested_table_group_sum():
    check(run_query(JOIN_SQL), ["id", "spent", "first_name"], SPENT_ROWS)


def test_order_by_alias_desc():
    sql = JOIN_SQL + "\nORDER BY spent desc"
    check(run_query(sql), ["id", "spent", "first_name"], SPENT_ROWS, ordered=True)


def test_out_file_written_and_stdout_printed(tmp_path):
    out = tmp_path / "out.csv"
    sql = JOIN_SQL + "\nORDER BY spent desc"
    res = run_query(sql, out=out)
    check(res, ["id", "spent", "first_name"], SPENT_ROWS, ordered=True)
    assert out.exists()
    header, rows = parse_csv_file(out)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT_ROWS, ordered=True)


def test_out_file_overwritten(tmp_path):
    out = tmp_path / "result.csv"
    out.write_text("garbage,data\n1,2\n3,4\n5,6\n")
    res = run_query("SELECT id, first_name FROM users WHERE country = 'DE'", out=out)
    check(res, ["id", "first_name"], [["43", "Willard"], ["46", "Joice"]])
    header, rows = parse_csv_file(out)
    assert header == ["id", "first_name"]
    assert_rows(rows, [["43", "Willard"], ["46", "Joice"]], ordered=False)


def test_no_out_file_created_without_flag(tmp_path):
    before = sorted(p.name for p in DATA.rglob("*"))
    res = run_query("SELECT id FROM users WHERE id = 1")
    check(res, ["id"], [["1"]])
    assert sorted(p.name for p in DATA.rglob("*")) == before


# ---------- table naming ----------

def test_dot_in_filename_replaced_with_underscore():
    sql = "SELECT region, SUM(amount) AS total FROM archive.sales_2024 GROUP BY region"
    check(run_query(sql), ["region", "total"], [["north", "17"], ["south", "25"]])


def test_non_csv_files_ignored():
    res = run_query("SELECT id FROM notes")
    assert res.returncode != 0


def test_leading_whitespace_ignored():
    sql = "    SELECT id\n        FROM users\n   WHERE id = 3\n"
    check(run_query(sql), ["id"], [["3"]])


def test_lowercase_keywords():
    sql = "select first_name from users where country = 'FR'"
    check(run_query(sql), ["first_name"], [["Darryl"]])


# ---------- aggregates ----------

def test_count_column_skips_nulls_and_min_max_sum():
    sql = (
        "SELECT COUNT(*) AS n, COUNT(country) AS c, COUNT(phone) AS ph, "
        "MIN(id) AS lo, MAX(id) AS hi, SUM(id) AS s FROM users"
    )
    check(
        run_query(sql),
        ["n", "c", "ph", "lo", "hi", "s"],
        [["17", "16", "16", "1", "50", "502"]],
    )


def test_min_max_per_group():
    sql = (
        "SELECT product, MIN(price) AS lo, MAX(price) AS hi "
        "FROM payments.pampas GROUP BY product"
    )
    check(
        run_query(sql),
        ["product", "lo", "hi"],
        [
            ["CPU", "3.49", "99.99"],
            ["GPU", "3.99", "69.99"],
            ["HDMI", "2.49", "49.99"],
            ["HDU", "4.99", "30"],
            ["TPU", "5.49", "59.99"],
        ],
    )


def test_having_with_aggregate():
    sql = (
        "SELECT country, COUNT(*) AS cnt FROM users "
        "GROUP BY country HAVING COUNT(*) >= 2"
    )
    check(
        run_query(sql),
        ["country", "cnt"],
        [["AR", "11"], ["CH", "2"], ["DE", "2"]],
    )


def test_group_by_missing_column_is_error():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    res = run_query(sql)
    assert res.returncode != 0


def test_aggregate_in_where_is_error():
    res = run_query("SELECT country FROM users WHERE COUNT(*) > 1 GROUP BY country")
    assert res.returncode != 0


# ---------- WHERE expressions ----------

def test_where_and_or_not_parentheses_numeric_compare():
    sql = (
        "SELECT first_name FROM users WHERE id > 30 AND "
        "(country = 'DE' OR car = 'Mazda') AND NOT first_name = 'Brady'"
    )
    check(run_query(sql), ["first_name"], [["Willard"], ["Joice"], ["Irita"]])


def test_comparison_operators():
    q = "SELECT id FROM users WHERE id {op} 5 AND id {op2} 1"
    check(run_query(q.format(op="<=", op2=">=")), ["id"], [[str(i)] for i in range(1, 6)])
    check(run_query(q.format(op="<", op2=">")), ["id"], [["2"], ["3"], ["4"]])
    check(
        run_query("SELECT id FROM users WHERE id < 6 AND car != 'Ferarri'"),
        ["id"],
        [["1"], ["3"], ["5"]],
    )


# ---------- ORDER BY / LIMIT / OFFSET ----------

def test_order_limit_offset():
    sql = "SELECT id, first_name FROM users ORDER BY id DESC LIMIT 3 OFFSET 2"
    check(
        run_query(sql),
        ["id", "first_name"],
        [["48", "Irita"], ["47", "Wilden"], ["46", "Joice"]],
        ordered=True,
    )


def test_order_by_multiple_items():
    sql = (
        "SELECT car, COUNT(*) AS c FROM users GROUP BY car "
        "ORDER BY c DESC, car ASC"
    )
    check(
        run_query(sql),
        ["car", "c"],
        [
            ["Ferarri", "5"],
            ["Ford", "4"],
            ["Chevy", "2"],
            ["Mazda", "2"],
            ["Toyota", "2"],
            ["Dodge", "1"],
            ["Honda", "1"],
        ],
        ordered=True,
    )


def test_limit_zero_gives_header_only():
    res = run_query("SELECT id FROM users LIMIT 0")
    header, rows = check(res, ["id"], [])
    assert rows == []


# ---------- joins and NULL ----------

def test_left_join_prints_null():
    sql = (
        "SELECT u.id, u.first_name, p.product FROM users AS u "
        "LEFT JOIN payments.pampas AS p ON u.id = p.id WHERE u.id >= 43"
    )
    names = ["Willard", "Brady", "Cristabel", "Joice", "Wilden", "Irita", "Juanita", "Olivia"]
    ids = [43, 44, 45, 46, 47, 48, 49, 50]
    check(
        run_query(sql),
        ["id", "first_name", "product"],
        [[str(i), n, "NULL"] for i, n in zip(ids, names)],
    )


def test_inner_join_simple():
    sql = (
        "SELECT m.member, t.team_name FROM members AS m "
        "INNER JOIN teams AS t ON m.team_id = t.team_id"
    )
    check(
        run_query(sql),
        ["member", "team_name"],
        [["Ann", "Alpha"], ["Bob", "Beta"], ["Cid", "Beta"]],
    )


def test_left_join_simple():
    sql = (
        "SELECT m.member, t.team_name FROM members AS m "
        "LEFT JOIN teams AS t ON m.team_id = t.team_id"
    )
    check(
        run_query(sql),
        ["member", "team_name"],
        [["Ann", "Alpha"], ["Bob", "Beta"], ["Cid", "Beta"], ["Dee", "NULL"]],
    )


def test_right_join():
    sql = (
        "SELECT m.member, t.team_name FROM members AS m "
        "RIGHT JOIN teams AS t ON m.team_id = t.team_id"
    )
    check(
        run_query(sql),
        ["member", "team_name"],
        [["Ann", "Alpha"], ["Bob", "Beta"], ["Cid", "Beta"], ["NULL", "Omega"]],
    )


def test_full_join():
    sql = (
        "SELECT m.member, t.team_name FROM members AS m "
        "FULL JOIN teams AS t ON m.team_id = t.team_id"
    )
    check(
        run_query(sql),
        ["member", "team_name"],
        [
            ["Ann", "Alpha"],
            ["Bob", "Beta"],
            ["Cid", "Beta"],
            ["Dee", "NULL"],
            ["NULL", "Omega"],
        ],
    )


def test_empty_value_prints_null():
    sql = "SELECT first_name, country FROM users WHERE id = 4"
    check(run_query(sql), ["first_name", "country"], [["Teodor", "NULL"]])


# ---------- invalid input ----------

def test_unknown_table_is_error():
    res = run_query("SELECT id FROM nope")
    assert res.returncode != 0


def test_csv_without_header_is_error(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "empty.csv").write_text("")
    res = run_query("SELECT a FROM empty", data=d)
    assert res.returncode != 0


def test_missing_required_args():
    import subprocess
    import sys
    from conftest import ROOT, SCRIPT

    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--sql", "SELECT id FROM users"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    assert res.returncode != 0


# ---------- additional coverage ----------

def test_trailing_semicolon_allowed():
    check(run_query("SELECT id FROM users WHERE id = 2;"), ["id"], [["2"]])


def test_not_like():
    sql = (
        "SELECT first_name FROM users WHERE country = 'AR' "
        "AND NOT job LIKE '%Engineer%' AND id < 10"
    )
    check(run_query(sql), ["first_name"], [["Darin"], ["Mirelle"]])


def test_having_sum_with_join():
    sql = """SELECT u.first_name, SUM(p.price) AS total
FROM users AS u INNER JOIN payments.pampas AS p ON u.id = p.id
GROUP BY u.first_name
HAVING SUM(p.price) > 100"""
    check(run_query(sql), ["first_name", "total"], [["Teodor", "335.93"], ["Osmond", "108.96"]])
