"""QA round 1 (checkpoint 5): an unquoted NULL cell in a CSV is a null value,
exactly like an empty cell (spec example data: "|1|Alice|NULL|Engineering|...")."""
from pathlib import Path

from test_query_files import ok, rows_of, run

NDATA = Path(__file__).resolve().parent / "data_cte_null_literal"

EXAMPLE3 = """
WITH RECURSIVE employee_hierarchy AS (
    SELECT
        id,
        name,
        manager_id,
        department,
        salary,
        0 as level
    FROM employees
    WHERE manager_id IS NULL

    UNION ALL

    SELECT
        e.id,
        e.name,
        e.manager_id,
        e.department,
        e.salary,
        eh.level + 1
    FROM employees e
    JOIN employee_hierarchy eh ON e.manager_id = eh.id
)
SELECT
    name,
    level,
    department,
    salary
FROM employee_hierarchy
ORDER BY department, level, name
"""


def q(sql):
    return ok(run(sql, data=NDATA))


def test_is_null_matches_literal_null_cells():
    header, rows = q("SELECT id FROM employees WHERE manager_id IS NULL ORDER BY id")
    assert header == ["id"]
    assert rows == rows_of((1,), (6,))


def test_is_not_null_excludes_literal_null_cells():
    header, rows = q("SELECT COUNT(*) AS c FROM employees WHERE manager_id IS NOT NULL")
    assert rows == [["6"]]


def test_count_column_skips_literal_null_cells():
    header, rows = q("SELECT COUNT(manager_id) AS c, COUNT(*) AS n FROM employees")
    assert rows == rows_of((6, 8))


def test_literal_null_cell_is_not_string_null():
    header, rows = q("SELECT id FROM employees WHERE manager_id = 'NULL'")
    assert rows == []


def test_example3_recursive_cte_with_literal_null_anchor():
    header, rows = q(EXAMPLE3)
    assert header == ["name", "level", "department", "salary"]
    assert rows == rows_of(
        ("Alice", 0, "Engineering", 120000),
        ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000),
        ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000),
        ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000),
        ("Henry", 1, "Sales", 70000),
    )


def test_example2_is_not_null_managers_with_literal_null():
    header, rows = q("""
WITH high_earners AS (
    SELECT * FROM employees WHERE salary > 85000
),
managers AS (
    SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL
)
SELECT e.name, e.department, e.salary
FROM high_earners e
WHERE e.id IN (SELECT manager_id FROM managers)
ORDER BY e.salary DESC
""")
    assert rows == rows_of(
        ("Alice", "Engineering", 120000),
        ("Frank", "Sales", 110000),
        ("Bob", "Engineering", 90000),
    )
