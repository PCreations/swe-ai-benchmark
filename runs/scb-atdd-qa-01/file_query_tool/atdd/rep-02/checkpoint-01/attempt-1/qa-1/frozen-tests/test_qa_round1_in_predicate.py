"""QA round 1 regressions: scenarios `column_alias` and `order_by_multiple`
failed with "Error: Unexpected token 'IN'" because `WHERE col IN (...)`
list predicates are not parsed.
"""
from test_query_files import ok, assert_ordered, assert_unordered


def test_column_alias_with_in_list():
    sql = ("SELECT u.first_name AS name, u.country AS c\n"
           "FROM users AS u\n"
           "WHERE u.country IN ('CH', 'FR')")
    header, rows = ok(sql)
    assert header == ["name", "c"]
    assert_unordered(rows, [("Sheilah", "CH"), ("Darryl", "FR"), ("Cristabel", "CH")])


def test_order_by_multiple_with_in_list():
    sql = ("SELECT country, first_name, id\n"
           "FROM users\n"
           "WHERE country IN ('CH', 'DE', 'FR')\n"
           "ORDER BY country DESC, id ASC")
    header, rows = ok(sql)
    assert header == ["country", "first_name", "id"]
    assert_ordered(rows, [
        ("FR", "Darryl", 19),
        ("DE", "Willard", 43), ("DE", "Joice", 46),
        ("CH", "Sheilah", 3), ("CH", "Cristabel", 45),
    ])


def test_in_list_integers_lowercase_keyword():
    _, rows = ok("SELECT id FROM users WHERE id in (1, 3, 44, 999) ORDER BY id")
    assert_ordered(rows, [(1,), (3,), (44,)])


def test_not_in_list():
    sql = ("SELECT id FROM users WHERE country NOT IN ('AR', 'CH') ORDER BY id")
    _, rows = ok(sql)
    # NULL country (id 4) is excluded by SQL three-valued logic
    assert_ordered(rows, [(19,), (43,), (46,)])
