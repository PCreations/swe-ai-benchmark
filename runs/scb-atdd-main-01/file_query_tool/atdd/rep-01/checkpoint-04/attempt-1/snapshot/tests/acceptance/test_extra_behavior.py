"""Additional behavior tests beyond the original acceptance suite."""
from test_query_files import query, run, run_expect_error


def test_ambiguous_unqualified_column_in_join_is_error():
    run_expect_error(
        "SELECT id FROM users AS u INNER JOIN payments.pampas AS p ON u.id = p.id"
    )


def test_aggregate_in_where_is_error():
    run_expect_error("SELECT id FROM users WHERE COUNT(*) > 1")


def test_unaggregated_column_without_group_by_is_error():
    run_expect_error("SELECT country, COUNT(*) FROM users")


def test_empty_cells_group_as_null():
    _, rows = query(
        "SELECT country, COUNT(*) AS n FROM users GROUP BY country "
        "HAVING COUNT(*) = 1 ORDER BY country"
    )
    assert rows == [["NULL", "1"], ["FR", "1"]]


def test_order_by_position_and_semicolon():
    _, rows = query("SELECT first_name, id FROM users WHERE id < 4 ORDER BY 2 DESC;")
    assert rows == [["Sheilah", "3"], ["Darin", "2"], ["Rori", "1"]]


def test_offset_without_limit():
    _, rows = query("SELECT id FROM users ORDER BY id DESC OFFSET 15")
    assert rows == [["2"], ["1"]]


def test_invalid_sql_is_error():
    res = run("SELECT id FROM users WHERE")
    assert res.returncode != 0
