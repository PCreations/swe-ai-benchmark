"""Checkpoint 5 extras: CTE / subquery error groups and arithmetic used by CTE queries."""
from conftest import HERE, norm_rows, query_ok, run_query

CTE = HERE / "data_cte"


def err(sql):
    return run_query(sql, data=CTE, timeout=50)


def test_forward_reference_to_later_cte_is_cte_not_found():
    res = err("WITH a AS (SELECT * FROM b), b AS (SELECT id FROM employees) SELECT * FROM a")
    assert res.returncode == 4, res.stderr
    assert "CTE_NOT_FOUND" in res.stderr


def test_non_recursive_self_reference_is_cyclic_reference():
    res = err("WITH a AS (SELECT * FROM a) SELECT * FROM a")
    assert res.returncode == 4, res.stderr
    assert "CYCLIC_REFERENCE" in res.stderr


def test_cte_column_list_count_mismatch_exit_4():
    res = err("WITH a(x, y) AS (SELECT id FROM employees) SELECT * FROM a")
    assert res.returncode == 4, res.stderr


def test_in_subquery_with_two_columns_exit_5():
    res = err("SELECT name FROM employees WHERE id IN (SELECT id, name FROM employees)")
    assert res.returncode == 5, res.stderr


def test_unknown_table_still_exit_1():
    res = err("SELECT * FROM nope")
    assert res.returncode == 1, res.stderr


def test_arithmetic_operators():
    _, rows = query_ok(
        "SELECT id, salary / 1000 AS k, salary % 7 AS m, -salary AS neg, salary * 2 + 1 AS d "
        "FROM employees WHERE id < 3 ORDER BY id", data=CTE)
    assert norm_rows(rows) == [(1, 120, 6, -120000, 240001), (2, 90, 1, -90000, 180001)]


def test_recursive_member_without_self_reference_runs_once():
    _, rows = query_ok(
        "WITH RECURSIVE t AS (SELECT id FROM employees WHERE id = 1 "
        "UNION ALL SELECT id FROM employees WHERE id = 2) SELECT id FROM t ORDER BY id", data=CTE)
    assert norm_rows(rows) == [(1,), (2,)]
