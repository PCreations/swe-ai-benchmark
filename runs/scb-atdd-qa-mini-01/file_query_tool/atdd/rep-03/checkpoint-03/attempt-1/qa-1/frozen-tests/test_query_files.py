from conftest import (
    DATA,
    DATA_MISC,
    norm_rows,
    query_ok,
    read_csv,
    run_query,
)

JOIN_EXPECTED = [
    ("4", "335.93", "Teodor"),
    ("33", "108.96", "Osmond"),
    ("3", "74.46", "Sheilah"),
    ("19", "54.97", "Darryl"),
    ("31", "53.47", "Othilia"),
    ("2", "48.97", "Darin"),
    ("5", "39.48", "Mirelle"),
    ("32", "6.78", "Gaylene"),
    ("1", "5.49", "Rori"),
]

JOIN_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""


# ---------- spec examples ----------

def test_distinct_with_like():
    header, rows = query_ok(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'"
    )
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_sql_from_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n"
    )
    header, rows = query_ok(f)
    assert header == ["country"]
    assert sorted(rows) == [["AR"], ["FR"]]


def test_group_by_count_with_quoted_alias():
    header, rows = query_ok(
        """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    )
    assert header == ["country", "People"]
    assert sorted(norm_rows(rows)) == [("AR", 3), ("FR", 1)]


def test_inner_join_group_sum_nested_table():
    header, rows = query_ok(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert sorted(norm_rows(rows)) == sorted(norm_rows(JOIN_EXPECTED))


def test_join_order_by_alias_desc():
    header, rows = query_ok(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(JOIN_EXPECTED)


def test_out_file_written(tmp_out):
    header, rows = query_ok(JOIN_SQL + "\nORDER BY spent desc", out=tmp_out)
    assert tmp_out.exists()
    csv_header, csv_rows = read_csv(tmp_out)
    assert len(csv_header) == 3
    assert csv_header[0] == "id" and csv_header[2] == "first_name"
    assert norm_rows(csv_rows) == norm_rows(JOIN_EXPECTED)


def test_out_file_overwritten(tmp_out):
    tmp_out.write_text("garbage\nmore,garbage,here\n")
    query_ok("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=tmp_out)
    h, r = read_csv(tmp_out)
    assert h == ["id", "first_name"]
    assert norm_rows(r) == [(1, "Rori"), (2, "Darin")]


def test_group_by_without_all_columns_is_invalid():
    res = run_query(
        """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    )
    assert res.returncode != 0


# ---------- general behaviour ----------

def test_select_column_order_follows_select_list():
    header, rows = query_ok("SELECT first_name, id FROM users WHERE id = 3")
    assert header == ["first_name", "id"]
    assert norm_rows(rows) == [("Sheilah", 3)]


def test_leading_whitespace_and_lowercase_keywords():
    header, rows = query_ok(
        "   select id\n      from users\n   where first_name = 'Brady'"
    )
    assert header == ["id"]
    assert norm_rows(rows) == [(44,)]


def test_null_printed_for_empty_value():
    header, rows = query_ok("SELECT id, country FROM users WHERE id = 4")
    assert rows == [["4", "NULL"]]


def test_where_and_or_not_parentheses():
    header, rows = query_ok(
        "SELECT id FROM users WHERE (country = 'CH' OR country = 'DE') "
        "AND NOT car = 'Ford' ORDER BY id"
    )
    assert norm_rows(rows) == [(43,), (45,)]


def test_comparison_operators():
    _, rows = query_ok("SELECT id FROM users WHERE id >= 45 AND id < 49 ORDER BY id")
    assert norm_rows(rows) == [(45,), (46,), (47,), (48,)]
    _, rows = query_ok("SELECT id FROM users WHERE id != 1 AND id <= 3 ORDER BY id")
    assert norm_rows(rows) == [(2,), (3,)]
    _, rows = query_ok("SELECT id FROM users WHERE id > 47 ORDER BY id")
    assert norm_rows(rows) == [(48,), (49,), (50,)]


def test_numeric_ordering():
    _, rows = query_ok("SELECT id FROM users WHERE id < 40 ORDER BY id DESC")
    assert norm_rows(rows) == [(33,), (32,), (31,), (19,), (5,), (4,), (3,), (2,), (1,)]


def test_like_prefix():
    _, rows = query_ok(
        "SELECT first_name FROM users WHERE first_name LIKE 'D%' ORDER BY first_name"
    )
    assert rows == [["Darin"], ["Darryl"]]


def test_limit_offset():
    _, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert norm_rows(rows) == [(3,), (4,), (5,)]


def test_limit_only_and_zero():
    _, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 2")
    assert norm_rows(rows) == [(1,), (2,)]
    res = run_query("SELECT id FROM users ORDER BY id LIMIT 0")
    assert res.returncode == 0
    assert "Rori" not in res.stdout and "| 1" not in res.stdout


def test_order_by_multiple_keys():
    _, rows = query_ok(
        "SELECT country, first_name FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, first_name ASC"
    )
    assert rows == [
        ["DE", "Joice"],
        ["DE", "Willard"],
        ["CH", "Cristabel"],
        ["CH", "Sheilah"],
    ]


def test_having_with_aggregate():
    header, rows = query_ok(
        "SELECT car, COUNT(*) AS n FROM users GROUP BY car HAVING COUNT(*) >= 3 ORDER BY car"
    )
    assert header == ["car", "n"]
    assert norm_rows(rows) == [("Ferarri", 5), ("Ford", 4)]


def test_aggregates_without_group_by():
    header, rows = query_ok(
        "SELECT COUNT(*) AS total, COUNT(country) AS with_country, "
        "MIN(id) AS lo, MAX(id) AS hi, SUM(id) AS s FROM users"
    )
    assert header == ["total", "with_country", "lo", "hi", "s"]
    assert norm_rows(rows) == [(17, 16, 1, 50, 502)]


def test_min_max_on_join_group():
    _, rows = query_ok(
        "SELECT u.first_name, MIN(p.price) AS lo, MAX(p.price) AS hi "
        "FROM users AS u INNER JOIN payments.pampas AS p ON u.id = p.id "
        "WHERE u.id = 4 GROUP BY u.first_name"
    )
    assert norm_rows(rows) == [("Teodor", 5.99, 99.99)]


def test_inner_join_count():
    _, rows = query_ok(
        "SELECT COUNT(*) AS n FROM payments.pampas AS p INNER JOIN users AS u ON p.id = u.id"
    )
    assert norm_rows(rows) == [(30,)]


def test_left_join_nulls():
    _, rows = query_ok(
        "SELECT u.id, p.product FROM users AS u LEFT JOIN payments.pampas AS p "
        "ON u.id = p.id WHERE u.id > 40 ORDER BY u.id"
    )
    assert rows == [[str(i), "NULL"] for i in range(43, 51)]


def test_right_join_nulls():
    _, rows = query_ok(
        "SELECT u.id, p.product FROM payments.pampas AS p RIGHT JOIN users AS u "
        "ON p.id = u.id WHERE u.id > 40 ORDER BY u.id"
    )
    assert rows == [[str(i), "NULL"] for i in range(43, 51)]


def test_full_join():
    _, rows = query_ok(
        "SELECT a.k, a.v, b.k, b.w FROM a FULL JOIN b ON a.k = b.k", data=DATA_MISC
    )
    assert sorted(map(tuple, rows)) == sorted(
        [
            ("1", "x", "NULL", "NULL"),
            ("2", "y", "2", "z"),
            ("NULL", "NULL", "3", "q"),
        ]
    )


def test_dot_in_filename_replaced_with_underscore():
    header, rows = query_ok(
        "SELECT region, SUM(amount) AS total FROM sub.sales_2023 GROUP BY region ORDER BY region",
        data=DATA_MISC,
    )
    assert header == ["region", "total"]
    assert norm_rows(rows) == [("north", 17), ("south", 5)]


def test_unknown_table_fails():
    res = run_query("SELECT * FROM does_not_exist")
    assert res.returncode != 0

