"""QA round 1: queries using `IN (...)` lists in WHERE were rejected with
"Expected comparison operator but found 'IN'" (scenarios column_alias and
order_by_multiple)."""
from test_query_files import norm_rows, query_ok


def test_column_alias_with_where_in(tmp_path):
    sql = tmp_path / "query.sql"
    sql.write_text(
        "SELECT first_name AS name, country AS c\n"
        "FROM users\n"
        "WHERE country IN ('CH', 'FR')\n"
        "ORDER BY id"
    )
    header, rows = query_ok(sql)
    assert header == ["name", "c"]
    assert rows == [["Sheilah", "CH"], ["Darryl", "FR"], ["Cristabel", "CH"]]


def test_order_by_multiple_with_where_in(tmp_path):
    sql = tmp_path / "query.sql"
    sql.write_text(
        "SELECT country, first_name\n"
        "FROM users\n"
        "WHERE country IN ('CH', 'DE', 'FR')\n"
        "ORDER BY country DESC, first_name ASC"
    )
    header, rows = query_ok(sql)
    assert header == ["country", "first_name"]
    assert rows == [
        ["FR", "Darryl"],
        ["DE", "Joice"],
        ["DE", "Willard"],
        ["CH", "Cristabel"],
        ["CH", "Sheilah"],
    ]


def test_where_in_integer_list():
    header, rows = query_ok(
        "SELECT id, first_name FROM users WHERE id IN (1, 19, 50) ORDER BY id"
    )
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == [(1, "Rori"), (19, "Darryl"), (50, "Olivia")]


def test_where_not_in_list():
    header, rows = query_ok(
        "SELECT id FROM users WHERE id < 10 AND id NOT IN (2, 4) ORDER BY id"
    )
    assert header == ["id"]
    assert norm_rows(rows) == [(1,), (3,), (5,)]


def test_where_in_combined_with_like_and_alias_order():
    header, rows = query_ok(
        "SELECT u.first_name AS who FROM users AS u "
        "WHERE u.car IN ('Ford', 'Honda') AND u.job LIKE '%Engineer%' "
        "ORDER BY who"
    )
    assert header == ["who"]
    assert rows == [["Joice"], ["Osmond"]]


def test_where_in_single_value_and_no_match():
    header, rows = query_ok("SELECT id FROM users WHERE country IN ('ZZ')")
    assert header == ["id"]
    assert rows == []
    header, rows = query_ok("SELECT id FROM users WHERE country IN ('FR')")
    assert norm_rows(rows) == [(19,)]
