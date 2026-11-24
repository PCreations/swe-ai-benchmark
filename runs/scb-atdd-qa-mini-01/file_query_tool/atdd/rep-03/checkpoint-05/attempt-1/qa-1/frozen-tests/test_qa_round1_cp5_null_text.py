"""QA round 1, checkpoint 5: recursive hierarchy ("level" / "hierarchy" scenarios)
returned 0 rows instead of 8.

The spec's sample employees table writes the root managers' manager_id as the
literal ``NULL``. A CSV cell containing ``NULL`` must be read as SQL NULL, so
``WHERE manager_id IS NULL`` selects Alice and Frank as the recursion anchors.
"""
from conftest import HERE, norm_rows, query_ok

DATA = HERE / "data_cte_nulltext"

HIERARCHY = (
    "WITH RECURSIVE employee_hierarchy AS (\n"
    "    SELECT id, name, manager_id, department, salary, 0 as level\n"
    "    FROM employees\n    WHERE manager_id IS NULL\n\n    UNION ALL\n\n"
    "    SELECT e.id, e.name, e.manager_id, e.department, e.salary, eh.level + 1\n"
    "    FROM employees e\n"
    "    JOIN employee_hierarchy eh ON e.manager_id = eh.id\n)\n"
)

EXPECTED = [
    ("Alice", 0, "Engineering", 120000),
    ("Bob", 1, "Engineering", 90000),
    ("Charlie", 1, "Engineering", 95000),
    ("David", 2, "Engineering", 80000),
    ("Eve", 3, "Engineering", 85000),
    ("Frank", 0, "Sales", 110000),
    ("Grace", 1, "Sales", 75000),
    ("Henry", 1, "Sales", 70000),
]


def test_recursive_hierarchy_level_with_literal_null_text():
    header, rows = query_ok(
        HIERARCHY + "SELECT name, level, department, salary\n"
        "FROM employee_hierarchy\nORDER BY department, level, name",
        data=DATA,
    )
    assert header == ["name", "level", "department", "salary"]
    assert norm_rows(rows) == EXPECTED


def test_recursive_hierarchy_row_count_with_literal_null_text():
    _, rows = query_ok(HIERARCHY + "SELECT id FROM employee_hierarchy ORDER BY id", data=DATA)
    assert norm_rows(rows) == [(i,) for i in range(1, 9)]


def test_is_null_matches_literal_null_text_cell():
    _, rows = query_ok(
        "SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name", data=DATA)
    assert rows == [["Alice"], ["Frank"]]


def test_is_not_null_excludes_literal_null_text_cell():
    _, rows = query_ok(
        "SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL "
        "ORDER BY manager_id", data=DATA)
    assert norm_rows(rows) == [(1,), (2,), (4,), (6,)]
