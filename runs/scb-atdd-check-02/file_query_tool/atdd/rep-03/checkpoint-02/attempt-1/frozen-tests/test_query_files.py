import csv

from conftest import DATA_JOIN, ROOT, SCRIPT, query_fails, query_ok, run_query


def sorted_rows(rows):
    return sorted(rows)


# ---------------------------------------------------------------- spec examples


def test_spec_distinct_like():
    sql = """SELECT DISTINCT country
FROM users
WHERE users.job LIKE '%Assistant%'"""
    header, rows = query_ok(sql)
    assert header == ["country"]
    assert sorted_rows(rows) == [["AR"], ["FR"]]


def test_spec_group_by_count_with_quoted_alias():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    header, rows = query_ok(sql)
    assert header == ["country", "People"]
    assert sorted_rows(rows) == [["AR", "3"], ["FR", "1"]]


SPEND = [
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


def test_spec_nested_table_inner_join_group_sum():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""
    header, rows = query_ok(sql)
    assert header == ["id", "spent", "first_name"]
    assert sorted(rows, key=lambda r: int(r[0])) == SPEND


def test_spec_order_by_alias_desc():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name
ORDER BY spent desc"""
    header, rows = query_ok(sql)
    assert header == ["id", "spent", "first_name"]
    assert rows == sorted(SPEND, key=lambda r: -float(r[1]))


def test_spec_out_file_written(tmp_path):
    out = tmp_path / "out.csv"
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name
ORDER BY spent desc"""
    header, rows = query_ok(sql, out=out)
    assert out.exists()
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert len(data[0]) == 3
    assert data[0][0] == "id" and data[0][2] == "first_name"
    assert data[1:] == sorted(SPEND, key=lambda r: -float(r[1]))


def test_group_by_missing_non_aggregated_column_is_invalid():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    query_fails(sql)


# ---------------------------------------------------------------- inputs


def test_sql_from_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text("SELECT DISTINCT country\nFROM users\nWHERE users.job LIKE '%Assistant%'\n")
    header, rows = query_ok(str(f))
    assert header == ["country"]
    assert sorted_rows(rows) == [["AR"], ["FR"]]


def test_leading_whitespace_and_lowercase_keywords():
    sql = "   select id, first_name\n      from users\n   where id = 1"
    header, rows = query_ok(sql)
    assert header == ["id", "first_name"]
    assert rows == [["1", "Rori"]]


def test_dot_in_filename_replaced_with_underscore():
    sql = "SELECT region, SUM(amount) AS total FROM misc.sales_2024 GROUP BY region"
    header, rows = query_ok(sql)
    assert header == ["region", "total"]
    got = sorted((r[0], float(r[1])) for r in rows)
    assert got == [("north", 15.0), ("south", 20.0)]


def test_non_csv_files_are_not_tables():
    query_fails("SELECT region FROM misc.notes")


def test_unknown_table_fails():
    query_fails("SELECT id FROM nope")


def test_unknown_column_fails():
    query_fails("SELECT nope FROM users")


# ---------------------------------------------------------------- output


def test_null_printed_as_NULL():
    header, rows = query_ok("SELECT first_name, country FROM users WHERE id = 4")
    assert header == ["first_name", "country"]
    assert rows == [["Teodor", "NULL"]]


def test_select_column_order_respected():
    header, rows = query_ok("SELECT car, id FROM users WHERE id = 3")
    assert header == ["car", "id"]
    assert rows == [["Ford", "3"]]


def test_out_csv_simple_and_overwrite(tmp_path):
    out = tmp_path / "res.csv"
    out.write_text("old,content\n1,2\n3,4\n5,6\n")
    query_ok("SELECT id, first_name FROM users WHERE id < 3 ORDER BY id", out=out)
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


def test_no_out_still_prints():
    res = run_query("SELECT id FROM users WHERE id = 50")
    assert res.returncode == 0
    assert "50" in res.stdout


# ---------------------------------------------------------------- WHERE


def ids(rows, col=0):
    return sorted(int(r[col]) for r in rows)


def test_where_numeric_comparison_not_lexical():
    _, rows = query_ok("SELECT id FROM users WHERE id < 5")
    assert ids(rows) == [1, 2, 3, 4]


def test_where_and_comparisons():
    _, rows = query_ok("SELECT id FROM users WHERE id >= 45 AND id <= 47")
    assert ids(rows) == [45, 46, 47]
    _, rows = query_ok("SELECT id FROM users WHERE id != 1 AND id < 4")
    assert ids(rows) == [2, 3]
    _, rows = query_ok("SELECT id FROM users WHERE id > 40 AND country = 'DE'")
    assert ids(rows) == [43, 46]


def test_where_or():
    _, rows = query_ok("SELECT id FROM users WHERE country = 'CH' OR country = 'FR'")
    assert ids(rows) == [3, 19, 45]


def test_where_not_with_parentheses():
    _, rows = query_ok(
        "SELECT id FROM users WHERE NOT (car = 'Ford' OR car = 'Ferarri') AND id < 20"
    )
    assert ids(rows) == [1, 5, 19]


def test_where_precedence_and_binds_tighter_than_or():
    _, rows = query_ok(
        "SELECT id FROM users WHERE country = 'FR' OR country = 'DE' AND car = 'Ford'"
    )
    assert ids(rows) == [19, 46]


def test_where_like_patterns():
    _, rows = query_ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%'")
    assert sorted_rows(rows) == [["Darin"], ["Darryl"]]
    _, rows = query_ok("SELECT id FROM users WHERE car LIKE '_ord'")
    assert ids(rows) == [3, 33, 46, 47]


def test_where_string_equality():
    _, rows = query_ok("SELECT id FROM users WHERE first_name = 'Olivia'")
    assert rows == [["50"]]


# ---------------------------------------------------------------- aggregates


def test_aggregates_without_group_by():
    header, rows = query_ok(
        "SELECT COUNT(*) AS c, COUNT(country) AS cc, MIN(id) AS lo, MAX(id) AS hi, "
        "SUM(id) AS s FROM users"
    )
    assert header == ["c", "cc", "lo", "hi", "s"]
    assert len(rows) == 1
    assert [float(x) for x in rows[0]] == [17, 16, 1, 50, 502]


def test_having():
    header, rows = query_ok(
        "SELECT country, COUNT(*) AS n FROM users GROUP BY country HAVING COUNT(*) > 1"
    )
    assert header == ["country", "n"]
    assert sorted_rows(rows) == [["AR", "11"], ["CH", "2"], ["DE", "2"]]


def test_min_max_strings_grouped():
    _, rows = query_ok(
        "SELECT country, MIN(first_name) AS a, MAX(first_name) AS b FROM users "
        "WHERE country = 'CH' OR country = 'DE' GROUP BY country"
    )
    assert sorted_rows(rows) == [["CH", "Cristabel", "Sheilah"], ["DE", "Joice", "Willard"]]


# ---------------------------------------------------------------- ORDER / LIMIT


def test_order_by_numeric():
    _, rows = query_ok("SELECT name, score FROM misc.scores ORDER BY score")
    assert rows == [["b", "9"], ["a", "10"], ["d", "25"], ["c", "100"]]


def test_order_by_multiple_keys():
    _, rows = query_ok(
        "SELECT country, id FROM users WHERE country = 'CH' OR country = 'DE' "
        "ORDER BY country DESC, id ASC"
    )
    assert rows == [["DE", "43"], ["DE", "46"], ["CH", "3"], ["CH", "45"]]


def test_limit_offset():
    _, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 3 OFFSET 2")
    assert rows == [["3"], ["4"], ["5"]]


def test_limit_zero_gives_header_only():
    header, rows = query_ok("SELECT id FROM users ORDER BY id LIMIT 0")
    assert header == ["id"]
    assert rows == []


# ---------------------------------------------------------------- joins


def test_inner_join_with_where():
    _, rows = query_ok(
        "SELECT u.first_name, p.price FROM payments.pampas AS p "
        "INNER JOIN users AS u ON p.id = u.id WHERE p.product = 'TPU' AND p.price > 10"
    )
    assert sorted_rows(rows) == [["Mirelle", "29.99"], ["Teodor", "59.99"]]


def test_left_join():
    _, rows = query_ok(
        "SELECT l.k, l.lv, r.rv FROM left AS l LEFT JOIN right AS r ON l.k = r.k",
        data=DATA_JOIN,
    )
    assert sorted_rows(rows) == [["1", "a", "NULL"], ["2", "b", "x"], ["3", "c", "y"]]


def test_right_join():
    _, rows = query_ok(
        "SELECT l.lv, r.k, r.rv FROM left AS l RIGHT JOIN right AS r ON l.k = r.k",
        data=DATA_JOIN,
    )
    assert sorted_rows(rows) == [["NULL", "4", "z"], ["b", "2", "x"], ["c", "3", "y"]]


def test_full_join():
    _, rows = query_ok(
        "SELECT l.lv, r.rv FROM left AS l FULL JOIN right AS r ON l.k = r.k",
        data=DATA_JOIN,
    )
    assert sorted_rows(rows) == [["NULL", "z"], ["a", "NULL"], ["b", "x"], ["c", "y"]]
