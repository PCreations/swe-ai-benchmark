"""QA round 1: membership predicate `column_ref IN (literal, ...)` in boolean_expr."""
from conftest import check, run_query

AR_CH_BY_NAME = [
    ["Brady", "AR", "Mazda"],
    ["Cristabel", "CH", "Ferarri"],
    ["Darin", "AR", "Ferarri"],
    ["Gaylene", "AR", "Toyota"],
    ["Irita", "AR", "Mazda"],
    ["Juanita", "AR", "Chevy"],
    ["Mirelle", "AR", "Toyota"],
    ["Olivia", "AR", "Ferarri"],
    ["Osmond", "AR", "Ford"],
    ["Othilia", "AR", "Ferarri"],
    ["Rori", "AR", "Chevy"],
    ["Sheilah", "CH", "Ford"],
    ["Wilden", "AR", "Ford"],
]


def test_in_string_list_with_column_aliases_order_by_alias(tmp_path):
    sql = tmp_path / "query.sql"
    sql.write_text(
        "SELECT first_name AS name, country AS location, car AS vehicle "
        "FROM users WHERE country IN ('AR', 'CH') ORDER BY name\n"
    )
    check(run_query(sql), ["name", "location", "vehicle"], AR_CH_BY_NAME, ordered=True)


def test_in_string_list_order_by_multiple():
    sql = (
        "SELECT country, first_name, id FROM users "
        "WHERE country IN ('AR', 'CH') ORDER BY country DESC, first_name ASC"
    )
    expected = [
        ["CH", "Cristabel", "45"],
        ["CH", "Sheilah", "3"],
        ["AR", "Brady", "44"],
        ["AR", "Darin", "2"],
        ["AR", "Gaylene", "32"],
        ["AR", "Irita", "48"],
        ["AR", "Juanita", "49"],
        ["AR", "Mirelle", "5"],
        ["AR", "Olivia", "50"],
        ["AR", "Osmond", "33"],
        ["AR", "Othilia", "31"],
        ["AR", "Rori", "1"],
        ["AR", "Wilden", "47"],
    ]
    check(run_query(sql), ["country", "first_name", "id"], expected, ordered=True)


def test_in_integer_list():
    sql = "SELECT first_name FROM users WHERE id IN (1, 2)"
    check(run_query(sql), ["first_name"], [["Rori"], ["Darin"]])


def test_in_matches_equivalent_or_query():
    in_sql = "SELECT id, first_name FROM users WHERE country IN ('AR', 'CH') ORDER BY id"
    or_sql = (
        "SELECT id, first_name FROM users "
        "WHERE country = 'AR' OR country = 'CH' ORDER BY id"
    )
    r_in = run_query(in_sql)
    r_or = run_query(or_sql)
    assert r_or.returncode == 0, r_or.stderr
    assert r_in.returncode == 0, r_in.stderr
    assert r_in.stdout == r_or.stdout


def test_in_single_literal_and_qualified_column():
    sql = "SELECT u.first_name FROM users AS u WHERE u.country IN ('FR')"
    check(run_query(sql), ["first_name"], [["Darryl"]])


def test_in_combined_with_and_not_parentheses():
    sql = (
        "SELECT id FROM users "
        "WHERE (country IN ('AR', 'CH') AND NOT id IN (1, 2, 3)) OR id IN (19)"
    )
    expected = [[i] for i in
                ["5", "19", "31", "32", "33", "44", "45", "47", "48", "49", "50"]]
    check(run_query(sql), ["id"], expected)


def test_in_no_match_returns_empty_table():
    sql = "SELECT first_name FROM users WHERE country IN ('ZZ', 'YY')"
    check(run_query(sql), ["first_name"], [])


def test_in_in_having():
    sql = (
        "SELECT country, COUNT(*) AS n FROM users "
        "GROUP BY country HAVING country IN ('CH', 'DE')"
    )
    check(run_query(sql), ["country", "n"], [["CH", "2"], ["DE", "2"]])
