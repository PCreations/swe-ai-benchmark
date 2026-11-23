"""QA round 1: WHERE ... IN (...) predicates.

QA's scenarios "column_alias" and "order_by_multiple" failed with
"Error: Expected comparison operator but found 'IN'", i.e. their queries use
an ``IN (list)`` predicate inside WHERE which the parser rejects.
"""
from test_query_files import assert_rows, query_ok, run


def test_column_alias_with_where_in_list():
    sql = (
        "SELECT first_name AS name, country AS c FROM users "
        "WHERE country IN ('CH', 'DE') ORDER BY name"
    )
    header, rows = query_ok(sql)
    assert header == ["name", "c"]
    assert_rows(rows, [["Cristabel", "CH"], ["Joice", "DE"], ["Sheilah", "CH"], ["Willard", "DE"]])


def test_order_by_multiple_with_where_in_list():
    sql = (
        "SELECT country, first_name FROM users WHERE users.country IN ('CH', 'DE', 'FR') "
        "ORDER BY country DESC, first_name ASC"
    )
    header, rows = query_ok(sql)
    assert header == ["country", "first_name"]
    assert_rows(
        rows,
        [["FR", "Darryl"], ["DE", "Joice"], ["DE", "Willard"], ["CH", "Cristabel"], ["CH", "Sheilah"]],
    )


def test_where_in_integer_list():
    header, rows = query_ok("SELECT id FROM users WHERE id IN (1, 19, 50, 999) ORDER BY id")
    assert_rows(rows, [["1"], ["19"], ["50"]])


def test_where_not_in_list():
    header, rows = query_ok(
        "SELECT id FROM users WHERE id < 20 AND id != 4 AND NOT country IN ('AR') ORDER BY id"
    )
    assert_rows(rows, [["3"], ["19"]])


def test_where_in_lowercase_keyword_with_alias():
    header, rows = query_ok(
        "select u.first_name as who from users u where u.id in (2, 3) order by who desc"
    )
    assert header == ["who"]
    assert_rows(rows, [["Sheilah"], ["Darin"]])
