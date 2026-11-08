"""Acceptance tests for query_files.py (checkpoint 1)."""

from conftest import (
    DATA_DIR,
    norm_rows,
    parse_markdown,
    query_ok,
    read_csv,
    run_query,
)


def as_set(rows):
    return sorted(norm_rows(rows), key=repr)


# ---------------------------------------------------------------- spec examples


def test_distinct_like_from_sql_file():
    header, rows = query_ok(str(DATA_DIR / "query_assistants.sql"))
    assert header == ["country"]
    assert as_set(rows) == as_set([["AR"], ["FR"]])


def test_group_by_count_with_quoted_alias():
    sql = """SELECT country, COUNT(*) as "People"
FROM users
WHERE users.job LIKE '%Assistant%'
GROUP BY users.country"""
    header, rows = query_ok(sql)
    assert header == ["country", "People"]
    assert as_set(rows) == as_set([["AR", "3"], ["FR", "1"]])


JOIN_SQL = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id, u.first_name"""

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


def test_inner_join_nested_table_group_by_sum():
    header, rows = query_ok(JOIN_SQL)
    assert header == ["id", "spent", "first_name"]
    assert as_set(rows) == as_set(JOIN_EXPECTED_DESC)


def test_inner_join_order_by_alias_desc():
    header, rows = query_ok(JOIN_SQL + "\nORDER BY spent desc")
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(JOIN_EXPECTED_DESC)


def test_out_overwrites_csv_matching_stdout(tmp_path):
    out = tmp_path / "out.csv"
    out.write_text("stale,content\n" + "".join(f"{i},{i}\n" for i in range(20)))
    res = run_query(JOIN_SQL + "\nORDER BY spent desc", out=out)
    assert res.returncode == 0, res.stderr
    header, rows = parse_markdown(res.stdout)
    assert norm_rows(rows) == norm_rows(JOIN_EXPECTED_DESC)
    content = read_csv(out)
    assert content[0] == ["id", "spent", "first_name"]
    assert norm_rows(content[1:]) == norm_rows(JOIN_EXPECTED_DESC)


def test_out_creates_new_file(tmp_path):
    out = tmp_path / "result.csv"
    res = run_query("SELECT id, first_name FROM users WHERE id <= 2 ORDER BY id", out=out)
    assert res.returncode == 0, res.stderr
    assert out.exists()
    assert read_csv(out) == [["id", "first_name"], ["1", "Rori"], ["2", "Darin"]]


# ---------------------------------------------------------------- projection


def test_column_order_follows_select_list():
    header, rows = query_ok("SELECT first_name, id FROM users WHERE id = 1")
    assert header == ["first_name", "id"]
    assert norm_rows(rows) == norm_rows([["Rori", "1"]])


def test_null_printed_for_empty_values():
    header, rows = query_ok("SELECT id, country FROM users WHERE id = 4")
    assert header == ["id", "country"]
    assert norm_rows(rows) == norm_rows([["4", "NULL"]])


def test_leading_whitespace_is_ignored():
    sql = "   SELECT id\n      FROM users\n\t WHERE id = 3"
    header, rows = query_ok(sql)
    assert header == ["id"]
    assert norm_rows(rows) == norm_rows([["3"]])


def test_non_csv_files_are_ignored():
    # data dir also contains notes.txt and a .sql file
    header, rows = query_ok("SELECT COUNT(*) AS n FROM users")
    assert header == ["n"]
    assert norm_rows(rows) == norm_rows([["17"]])


def test_dotted_file_name_in_nested_dir():
    sql = """SELECT region, SUM(amount) AS total
FROM reports.q1_2024
GROUP BY region
ORDER BY region"""
    header, rows = query_ok(sql)
    assert header == ["region", "total"]
    assert norm_rows(rows) == norm_rows([["north", "15"], ["south", "25"]])


# ---------------------------------------------------------------- WHERE


def test_where_numeric_comparison():
    header, rows = query_ok("SELECT id, product FROM payments.pampas WHERE price > 50")
    assert header == ["id", "product"]
    assert as_set(rows) == as_set([["33", "GPU"], ["4", "TPU"], ["4", "CPU"]])


def test_where_not_with_parentheses_and_and():
    sql = """SELECT id FROM users
WHERE NOT (car = 'Ford' OR car = 'Ferarri') AND country = 'AR'
ORDER BY id"""
    header, rows = query_ok(sql)
    assert header == ["id"]
    assert norm_rows(rows) == norm_rows([[x] for x in ["1", "5", "32", "44", "48", "49"]])


def test_where_like_prefix():
    header, rows = query_ok("SELECT first_name FROM users WHERE first_name LIKE 'Dar%'")
    assert as_set(rows) == as_set([["Darin"], ["Darryl"]])


def test_where_not_equal_and_le_ge():
    sql = "SELECT id FROM users WHERE id >= 31 AND id <= 33 AND first_name != 'Gaylene' ORDER BY id"
    header, rows = query_ok(sql)
    assert norm_rows(rows) == norm_rows([["31"], ["33"]])


# ---------------------------------------------------------------- ORDER / LIMIT


def test_order_by_multiple_keys():
    sql = """SELECT country, first_name FROM users
WHERE country = 'CH' OR country = 'DE' OR country = 'FR'
ORDER BY country, first_name DESC"""
    header, rows = query_ok(sql)
    assert header == ["country", "first_name"]
    assert rows == [
        ["CH", "Sheilah"],
        ["CH", "Cristabel"],
        ["DE", "Willard"],
        ["DE", "Joice"],
        ["FR", "Darryl"],
    ]


def test_order_by_numeric_limit():
    sql = "SELECT price FROM payments.pampas WHERE id = 4 ORDER BY price DESC LIMIT 3"
    header, rows = query_ok(sql)
    assert norm_rows(rows) == norm_rows([["99.99"], ["59.99"], ["49.99"]])


def test_limit_offset():
    sql = "SELECT price FROM payments.pampas WHERE id = 4 ORDER BY price DESC LIMIT 3 OFFSET 1"
    header, rows = query_ok(sql)
    assert norm_rows(rows) == norm_rows([["59.99"], ["49.99"], ["39.99"]])


def test_limit_zero_returns_header_only():
    header, rows = query_ok("SELECT id FROM users LIMIT 0")
    assert header == ["id"]
    assert rows == []


# ---------------------------------------------------------------- aggregates


def test_min_max_are_numeric():
    sql = """SELECT product, MIN(price) AS lo, MAX(price) AS hi
FROM payments.pampas
GROUP BY product
ORDER BY product"""
    header, rows = query_ok(sql)
    assert header == ["product", "lo", "hi"]
    assert norm_rows(rows) == norm_rows(
        [
            ["CPU", "3.49", "99.99"],
            ["GPU", "3.99", "69.99"],
            ["HDMI", "2.49", "49.99"],
            ["HDU", "4.99", "30"],
            ["TPU", "5.49", "59.99"],
        ]
    )


def test_count_column_skips_nulls_without_group_by():
    sql = "SELECT COUNT(department) AS c, COUNT(*) AS total FROM payments.pampas"
    header, rows = query_ok(sql)
    assert header == ["c", "total"]
    assert norm_rows(rows) == norm_rows([["14", "30"]])


def test_having_on_aggregate():
    sql = """SELECT p.id, COUNT(*) AS n
FROM payments.pampas AS p
GROUP BY p.id
HAVING COUNT(*) >= 4
ORDER BY p.id"""
    header, rows = query_ok(sql)
    assert header == ["id", "n"]
    assert norm_rows(rows) == norm_rows([["3", "4"], ["4", "8"], ["33", "4"]])


# ---------------------------------------------------------------- joins


def test_left_join_produces_nulls():
    sql = """SELECT u.id, p.product
FROM users AS u LEFT JOIN payments.pampas AS p ON u.id = p.id
WHERE u.id >= 43"""
    header, rows = query_ok(sql)
    assert header == ["id", "product"]
    assert as_set(rows) == as_set([[str(i), "NULL"] for i in range(43, 51)])


def test_right_join():
    sql = "SELECT l.va, r.vb FROM left_t AS l RIGHT JOIN right_t AS r ON l.k = r.k"
    header, rows = query_ok(sql)
    assert header == ["va", "vb"]
    assert as_set(rows) == as_set([["y", "p"], ["NULL", "q"]])


def test_full_join():
    sql = "SELECT l.va, r.vb FROM left_t AS l FULL JOIN right_t AS r ON l.k = r.k"
    header, rows = query_ok(sql)
    assert header == ["va", "vb"]
    assert as_set(rows) == as_set([["x", "NULL"], ["y", "p"], ["NULL", "q"]])


def test_inner_join_excludes_unmatched():
    sql = "SELECT l.va, r.vb FROM left_t AS l INNER JOIN right_t AS r ON l.k = r.k"
    header, rows = query_ok(sql)
    assert as_set(rows) == as_set([["y", "p"]])


# ---------------------------------------------------------------- errors


def test_non_grouped_column_is_an_error():
    sql = """SELECT p.id, sum(p.price) as spent, u.first_name
FROM payments.pampas as p INNER JOIN users as u on p.id = u.id
GROUP BY p.id"""
    res = run_query(sql)
    assert res.returncode != 0


def test_unknown_table_is_an_error():
    res = run_query("SELECT id FROM does_not_exist")
    assert res.returncode != 0
