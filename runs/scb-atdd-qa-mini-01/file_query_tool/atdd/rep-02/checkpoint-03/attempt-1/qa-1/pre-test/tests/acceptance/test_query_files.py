from collections import Counter

from conftest import DATA, norm_rows, parse_markdown, read_csv, run_query


def ok(sql, **kw):
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def same_multiset(a, b):
    return Counter(norm_rows(a)) == Counter(norm_rows(b))


# ---------------------------------------------------------------- spec examples

def test_distinct_with_like():
    header, rows = ok(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'"
    )
    assert header == ["country"]
    assert same_multiset(rows, [["AR"], ["FR"]])


def test_group_by_count_with_quoted_alias():
    header, rows = ok(
        'SELECT country, COUNT(*) as "People"\nFROM users\n'
        "WHERE users.job LIKE '%Assistant%'\nGROUP BY users.country"
    )
    assert header == ["country", "People"]
    assert same_multiset(rows, [["AR", "3"], ["FR", "1"]])


JOIN_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name\n"
    "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
    "GROUP BY p.id, u.first_name"
)

JOIN_EXPECTED_DESC = [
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


def test_nested_table_inner_join_group_sum():
    header, rows = ok(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert same_multiset(rows, JOIN_EXPECTED_DESC)


def test_order_by_alias_desc():
    header, rows = ok(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(JOIN_EXPECTED_DESC)


def test_out_csv_written(tmp_path):
    out = tmp_path / "out.csv"
    header, rows = ok(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert norm_rows(rows) == norm_rows(JOIN_EXPECTED_DESC)
    assert out.exists()
    csv_header, csv_rows = read_csv(out)
    assert len(csv_header) == 3
    assert norm_rows(csv_rows) == norm_rows(JOIN_EXPECTED_DESC)


def test_sum_printed_without_float_noise():
    res = run_query(JOIN_SQL + "\nORDER BY spent desc")
    assert res.returncode == 0, res.stderr
    _, rows = parse_markdown(res.stdout)
    assert [r[1] for r in rows] == [r[1] for r in JOIN_EXPECTED_DESC]


# ---------------------------------------------------------------- inputs

def test_sql_from_file(tmp_path):
    q = tmp_path / "query.sql"
    q.write_text("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n")
    header, rows = ok(q)
    assert header == ["country"]
    assert same_multiset(rows, [["AR"], ["FR"]])


def test_leading_whitespace_ignored():
    header, rows = ok("   \n\t  SELECT first_name\n      FROM users\n   WHERE id = 3")
    assert header == ["first_name"]
    assert rows == [["Sheilah"]]


def test_dot_in_filename_replaced_with_underscore():
    header, rows = ok(
        "SELECT region, SUM(amount) AS total FROM misc.sales_2024 "
        "GROUP BY region ORDER BY region"
    )
    assert header == ["region", "total"]
    assert norm_rows(rows) == norm_rows([["north", "15"], ["south", "20"]])


def test_out_overwrites_existing_file(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("garbage\n1\n2\n3\n4\n5\n")
    ok("SELECT team_id, name FROM teams ORDER BY team_id", out=out)
    h, rows = read_csv(out)
    assert h == ["team_id", "name"]
    assert rows == [["1", "Red"], ["2", "Blue"], ["3", "Green"]]


def test_no_out_file_created_without_flag(tmp_path):
    data = tmp_path / "d"
    data.mkdir()
    (data / "t.csv").write_text("a,b\n1,x\n")
    before = sorted(p.name for p in tmp_path.rglob("*"))
    ok("SELECT a, b FROM t", data=data)
    after = sorted(p.name for p in tmp_path.rglob("*"))
    assert before == after


def test_csv_header_and_column_order_follow_select(tmp_path):
    out = tmp_path / "o.csv"
    header, rows = ok("SELECT name, team_id FROM teams ORDER BY name", out=out)
    assert header == ["name", "team_id"]
    assert rows == [["Blue", "2"], ["Green", "3"], ["Red", "1"]]
    h, r = read_csv(out)
    assert h == ["name", "team_id"]
    assert r == [["Blue", "2"], ["Green", "3"], ["Red", "1"]]


# ---------------------------------------------------------------- where / boolean

def test_where_and_or_not_parentheses_order_limit_offset():
    header, rows = ok(
        "SELECT first_name FROM users "
        "WHERE (country = 'AR' OR country = 'CH') AND NOT car = 'Ferarri' "
        "ORDER BY first_name LIMIT 3 OFFSET 2"
    )
    assert header == ["first_name"]
    assert rows == [["Irita"], ["Juanita"], ["Mirelle"]]


def test_integer_comparisons_are_numeric():
    header, rows = ok(
        "SELECT id, first_name FROM users WHERE id >= 33 AND id < 47 ORDER BY id DESC"
    )
    assert header == ["id", "first_name"]
    assert rows == [
        ["46", "Joice"],
        ["45", "Cristabel"],
        ["44", "Brady"],
        ["43", "Willard"],
        ["33", "Osmond"],
    ]


def test_not_equal_and_le_gt():
    _, rows = ok("SELECT id FROM users WHERE id != 1 AND id <= 3 ORDER BY id")
    assert rows == [["2"], ["3"]]
    _, rows = ok("SELECT id FROM users WHERE id > 48 ORDER BY id")
    assert rows == [["49"], ["50"]]


def test_limit_zero():
    res = run_query("SELECT id FROM users LIMIT 0")
    assert res.returncode == 0, res.stderr
    header, rows = parse_markdown(res.stdout)
    assert header == ["id"]
    assert rows == []


def test_like_prefix():
    _, rows = ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%' ORDER BY first_name")
    assert rows == [["Darin"], ["Darryl"]]


# ---------------------------------------------------------------- aggregates

def test_aggregates_count_sum_min_max():
    header, rows = ok(
        "SELECT product, COUNT(*) AS n, SUM(price) AS total, MIN(price) AS lo, "
        "MAX(price) AS hi FROM payments.pampas GROUP BY product ORDER BY product"
    )
    assert header == ["product", "n", "total", "lo", "hi"]
    assert norm_rows(rows) == norm_rows([
        ["CPU", "7", "186.73", "3.49", "99.99"],
        ["GPU", "6", "173.44", "3.99", "69.99"],
        ["HDMI", "7", "166.43", "2.49", "49.99"],
        ["HDU", "5", "90.96", "4.99", "30"],
        ["TPU", "5", "110.95", "5.49", "59.99"],
    ])


def test_count_column_skips_nulls():
    header, rows = ok(
        "SELECT COUNT(department) AS d, COUNT(*) AS c FROM payments.pampas"
    )
    assert header == ["d", "c"]
    assert norm_rows(rows) == norm_rows([["14", "30"]])


def test_having_with_aggregate():
    header, rows = ok(
        "SELECT product, COUNT(*) AS n FROM payments.pampas "
        "GROUP BY product HAVING COUNT(*) >= 7 ORDER BY product"
    )
    assert header == ["product", "n"]
    assert norm_rows(rows) == norm_rows([["CPU", "7"], ["HDMI", "7"]])


def test_group_by_null_group_printed_as_null():
    _, rows = ok("SELECT country, COUNT(*) AS n FROM users GROUP BY country")
    assert same_multiset(
        rows,
        [["NULL", "1"], ["AR", "11"], ["CH", "2"], ["DE", "2"], ["FR", "1"]],
    )


# ---------------------------------------------------------------- joins

def test_inner_join():
    header, rows = ok(
        "SELECT m.member, t.name FROM members AS m INNER JOIN teams AS t "
        "ON m.team_id = t.team_id"
    )
    assert header == ["member", "name"]
    assert same_multiset(rows, [["Ann", "Red"], ["Bob", "Red"], ["Cid", "Blue"]])


def test_left_join_nulls():
    _, rows = ok(
        "SELECT m.member, t.name FROM members AS m LEFT JOIN teams AS t "
        "ON m.team_id = t.team_id"
    )
    assert same_multiset(
        rows, [["Ann", "Red"], ["Bob", "Red"], ["Cid", "Blue"], ["Dee", "NULL"]]
    )


def test_right_join_nulls():
    _, rows = ok(
        "SELECT m.member, t.name FROM members AS m RIGHT JOIN teams AS t "
        "ON m.team_id = t.team_id"
    )
    assert same_multiset(
        rows, [["Ann", "Red"], ["Bob", "Red"], ["Cid", "Blue"], ["NULL", "Green"]]
    )


def test_full_join_nulls():
    _, rows = ok(
        "SELECT m.member, t.name FROM members AS m FULL JOIN teams AS t "
        "ON m.team_id = t.team_id"
    )
    assert same_multiset(
        rows,
        [
            ["Ann", "Red"],
            ["Bob", "Red"],
            ["Cid", "Blue"],
            ["Dee", "NULL"],
            ["NULL", "Green"],
        ],
    )


def test_left_join_users_without_payments():
    _, rows = ok(
        "SELECT u.first_name, p.product FROM users AS u LEFT JOIN payments.pampas AS p "
        "ON u.id = p.id WHERE u.id > 40 ORDER BY u.id"
    )
    assert rows == [
        [n, "NULL"]
        for n in ["Willard", "Brady", "Cristabel", "Joice", "Wilden", "Irita", "Juanita", "Olivia"]
    ]


def test_null_written_in_csv_output(tmp_path):
    out = tmp_path / "n.csv"
    ok(
        "SELECT m.member, t.name FROM members AS m LEFT JOIN teams AS t "
        "ON m.team_id = t.team_id ORDER BY m.member",
        out=out,
    )
    h, rows = read_csv(out)
    assert h == ["member", "name"]
    assert len(rows) == 4
    assert rows[0] == ["Ann", "Red"]
    assert rows[3][0] == "Dee"


# ---------------------------------------------------------------- invalid queries

def test_non_grouped_column_is_rejected():
    res = run_query(
        "SELECT p.id, sum(p.price) as spent, u.first_name\n"
        "FROM payments.pampas as p INNER JOIN users as u on p.id = u.id\n"
        "GROUP BY p.id"
    )
    assert res.returncode != 0


def test_aggregate_in_where_is_rejected():
    res = run_query("SELECT country FROM users WHERE COUNT(*) > 1")
    assert res.returncode != 0
