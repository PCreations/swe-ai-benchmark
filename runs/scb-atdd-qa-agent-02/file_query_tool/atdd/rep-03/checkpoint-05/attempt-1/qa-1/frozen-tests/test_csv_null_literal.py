"""QA round 1: a CSV cell whose text is exactly NULL must be read as SQL NULL
(like an empty cell). The checkpoint 5 spec's employees.csv writes the top
managers' manager_id as NULL and Example 3 anchors on `manager_id IS NULL`.

Data: cte_null_data/employees.csv (same rows as cte_data, but with the
literal text NULL instead of empty fields).
"""
from conftest import HERE, check, run_query

NULL_DATA = HERE / "cte_null_data"


def q(tmp_path, query):
    p = tmp_path / "q.sql"
    p.write_text(query, encoding="utf-8")
    return run_query(p, data=NULL_DATA)


EXAMPLE3 = """WITH RECURSIVE employee_hierarchy AS (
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
ORDER BY department, level, name"""


def test_example3_recursive_with_null_literal(tmp_path):
    check(
        q(tmp_path, EXAMPLE3),
        ["name", "level", "department", "salary"],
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
        ordered=True,
    )


def test_recursive_root_id_and_level_limit_with_null_literal(tmp_path):
    sql = """WITH RECURSIVE h AS (
    SELECT id, name, id as root_id, 0 as level
    FROM employees
    WHERE manager_id IS NULL
    UNION ALL
    SELECT e.id, e.name, eh.root_id, eh.level + 1
    FROM employees e
    JOIN h eh ON e.manager_id = eh.id
    WHERE eh.level < 10
)
SELECT name, root_id, level FROM h ORDER BY root_id, level, name"""
    check(
        q(tmp_path, sql),
        ["name", "root_id", "level"],
        [
            ["Alice", "1", "0"],
            ["Bob", "1", "1"],
            ["Charlie", "1", "1"],
            ["David", "1", "2"],
            ["Eve", "1", "3"],
            ["Frank", "6", "0"],
            ["Grace", "6", "1"],
            ["Henry", "6", "1"],
        ],
        ordered=True,
    )


def test_is_null_matches_null_literal_cells(tmp_path):
    check(
        q(tmp_path, "SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name"),
        ["name"],
        [["Alice"], ["Frank"]],
        ordered=True,
    )


def test_is_not_null_and_count_skip_null_literal_cells(tmp_path):
    check(
        q(tmp_path, "SELECT COUNT(*) AS n FROM employees WHERE manager_id IS NOT NULL"),
        ["n"],
        [["6"]],
    )
    check(
        q(tmp_path, "SELECT COUNT(manager_id) AS c, COUNT(*) AS t FROM employees"),
        ["c", "t"],
        [["6", "8"]],
    )


def test_null_literal_not_equal_to_string_null(tmp_path):
    check(
        q(tmp_path, "SELECT COUNT(*) AS n FROM employees WHERE manager_id = 'NULL'"),
        ["n"],
        [["0"]],
    )
