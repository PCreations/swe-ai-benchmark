"""Extra tests for CTEs / subqueries (checkpoint 5)."""

from conftest import HERE, query_fails, query_ok

CDATA = HERE / "data_cte"


def q(sql):
    return query_ok(sql, data=CDATA)


def test_doubly_nested_correlated_subquery():
    _, rows = q("""SELECT name FROM employees e1
WHERE EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id
    AND EXISTS (SELECT 1 FROM orders o WHERE o.emp_id = e2.id AND o.amount > e1.id * 10))
ORDER BY name""")
    assert rows == [["Alice"], ["Frank"]]


def test_recursive_anchor_without_from():
    header, rows = q("""WITH RECURSIVE c (n) AS (
    SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 4
) SELECT n FROM c""")
    assert header == ["n"]
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_union_distinct_with_order_and_limit():
    _, rows = q("""SELECT id FROM employees WHERE id < 3
UNION SELECT emp_id FROM orders ORDER BY id DESC LIMIT 3""")
    assert rows == [["8"], ["7"], ["3"]]


def test_unknown_cte_is_cte_error():
    res = query_fails("WITH a AS (SELECT * FROM missing) SELECT * FROM a", data=CDATA)
    assert res.returncode == 4


def test_unknown_column_in_subquery_is_subquery_error():
    res = query_fails("SELECT (SELECT nope FROM orders) AS x FROM employees", data=CDATA)
    assert res.returncode == 5
