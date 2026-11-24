"""QA round 1, checkpoint 5: recursive CTE over the spec's employees data.

QA's failing scenarios ("level", "hierarchy") returned 0 rows where 8 were
expected. The spec's sample data writes the root managers' manager_id as the
literal NULL. The existing data_cte fixture uses empty cells, which hid the
bug. With a literal NULL in the CSV, `WHERE manager_id IS NULL` matches
nothing, so the recursive anchor is empty and the whole CTE comes back empty.
The fixture data_cte_nullstr/employees.csv copies the spec's data exactly.
"""
from test_query_files import HERE, norm_rows, query_ok

DATA = HERE / "data_cte_nullstr"

SPEC_RECURSIVE = (
    "WITH RECURSIVE employee_hierarchy AS (\n    SELECT\n        id,\n        name,\n"
    "        manager_id,\n        department,\n        salary,\n        0 as level\n"
    "    FROM employees\n    WHERE manager_id IS NULL\n\n    UNION ALL\n\n"
    "    SELECT\n        e.id,\n        e.name,\n        e.manager_id,\n"
    "        e.department,\n        e.salary,\n        eh.level + 1\n"
    "    FROM employees e\n    JOIN employee_hierarchy eh ON e.manager_id = eh.id\n)\n"
    "SELECT\n    name,\n    level,\n    department,\n    salary\n"
    "FROM employee_hierarchy\nORDER BY department, level, name"
)


def test_literal_null_cell_is_sql_null():
    header, rows = query_ok(
        "SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name", data=DATA
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Frank"]]


def test_spec_recursive_level_with_literal_null():
    header, rows = query_ok(SPEC_RECURSIVE, data=DATA)
    assert header == ["name", "level", "department", "salary"]
    assert norm_rows(rows) == [
        ("Alice", 0, "Engineering", 120000),
        ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000),
        ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000),
        ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000),
        ("Henry", 1, "Sales", 70000),
    ]


def test_recursive_hierarchy_with_root_and_path():
    header, rows = query_ok(
        "WITH RECURSIVE h AS (\n"
        "    SELECT id, name, id AS root_id, 0 AS depth FROM employees WHERE manager_id IS NULL\n"
        "    UNION ALL\n"
        "    SELECT e.id, e.name, h.root_id, h.depth + 1\n"
        "    FROM employees e JOIN h ON e.manager_id = h.id\n"
        ")\nSELECT id, name, root_id, depth FROM h ORDER BY id",
        data=DATA,
    )
    assert header == ["id", "name", "root_id", "depth"]
    assert norm_rows(rows) == [
        (1, "Alice", 1, 0), (2, "Bob", 1, 1), (3, "Charlie", 1, 1), (4, "David", 1, 2),
        (5, "Eve", 1, 3), (6, "Frank", 6, 0), (7, "Grace", 6, 1), (8, "Henry", 6, 1),
    ]
