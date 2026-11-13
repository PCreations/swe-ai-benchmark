"""Extra checks for CTE/subquery support beyond the spec examples."""
from test_cte_subqueries import cerror, cquery


def test_recursive_cte_without_from_and_arithmetic():
    _, rows = cquery(
        "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < 4) "
        "SELECT x, x * 10 - 1 AS y FROM n ORDER BY x"
    )
    assert rows == [["1", "9"], ["2", "19"], ["3", "29"], ["4", "39"]]


def test_in_list_and_union_with_order():
    _, rows = cquery(
        "SELECT name FROM employees WHERE id IN (1, 3) "
        "UNION SELECT name FROM employees WHERE id = 1 ORDER BY name DESC"
    )
    assert rows == [["Charlie"], ["Alice"]]


def test_cte_inside_correlated_subquery_sees_outer_row():
    _, rows = cquery(
        "SELECT name FROM employees e WHERE salary > (WITH s AS (SELECT salary FROM "
        "employees WHERE department = e.department) SELECT AVG(salary) FROM s) "
        "ORDER BY name"
    )
    assert rows == [["Alice"], ["Charlie"], ["Frank"]]


def test_in_subquery_with_two_columns_is_subquery_error():
    res = cerror("SELECT name FROM employees WHERE id IN (SELECT id, name FROM employees)")
    assert res.returncode == 5, res.stderr
