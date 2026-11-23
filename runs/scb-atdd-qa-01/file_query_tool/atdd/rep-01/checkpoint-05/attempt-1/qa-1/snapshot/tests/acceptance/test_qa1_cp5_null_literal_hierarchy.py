"""QA round 1, checkpoint 5: recursive CTEs over data whose NULLs are spelled
as the literal ``NULL`` in the CSV (exactly as the spec's employees table shows).

QA observed "Row count mismatch: got 0, expected 8" for the recursive
``level`` / hierarchy scenarios: the anchor ``WHERE manager_id IS NULL`` found
no rows because the CSV token ``NULL`` was not read as a null value.
"""
from pathlib import Path

from test_query_files import assert_rows, query_ok

HERE = Path(__file__).resolve().parent
NDATA = HERE / "data_cte_null"


def nq(sql):
    return query_ok(sql, data=NDATA)


def test_csv_null_literal_matches_is_null():
    header, rows = nq(
        "SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name"
    )
    assert header == ["name"]
    assert_rows(rows, [["Alice"], ["Frank"]])


def test_csv_null_literal_does_not_match_is_not_null():
    header, rows = nq(
        "SELECT COUNT(*) AS c FROM employees WHERE manager_id IS NOT NULL"
    )
    assert_rows(rows, [["6"]])


def test_recursive_cte_level_spec_example_3_with_null_literal():
    sql = """
    WITH RECURSIVE employee_hierarchy AS (
        SELECT id, name, manager_id, department, salary, 0 as level
        FROM employees
        WHERE manager_id IS NULL

        UNION ALL

        SELECT e.id, e.name, e.manager_id, e.department, e.salary, eh.level + 1
        FROM employees e
        JOIN employee_hierarchy eh ON e.manager_id = eh.id
    )
    SELECT name, level, department, salary
    FROM employee_hierarchy
    ORDER BY department, level, name
    """
    header, rows = nq(sql)
    assert header == ["name", "level", "department", "salary"]
    assert_rows(
        rows,
        [
            ["Alice", "0", "Engineering", "120000"],
            ["Bob", "1", "Engineering", "90000"],
            ["Charlie", "1", "Engineering", "95000"],
            ["David", "2", "Engineering", "80000"],
            ["Eve", "3", "Engineering", "85000"],
            ["Frank", "0", "Sales", "110000"],
            ["Grace", "1", "Sales", "75000"],
            ["Henry", "1", "Sales", "70000"],
        ],
    )


def test_recursive_cte_hierarchy_top_manager_with_null_literal():
    sql = """
    WITH RECURSIVE hierarchy AS (
        SELECT id, name, id AS root_id, 1 AS depth
        FROM employees
        WHERE manager_id IS NULL
        UNION ALL
        SELECT e.id, e.name, h.root_id, h.depth + 1
        FROM employees e
        JOIN hierarchy h ON e.manager_id = h.id
    )
    SELECT name, root_id, depth
    FROM hierarchy
    ORDER BY id
    """
    header, rows = nq(sql)
    assert header == ["name", "root_id", "depth"]
    assert_rows(
        rows,
        [
            ["Alice", "1", "1"],
            ["Bob", "1", "2"],
            ["Charlie", "1", "2"],
            ["David", "1", "3"],
            ["Eve", "1", "4"],
            ["Frank", "6", "1"],
            ["Grace", "6", "2"],
            ["Henry", "6", "2"],
        ],
    )
