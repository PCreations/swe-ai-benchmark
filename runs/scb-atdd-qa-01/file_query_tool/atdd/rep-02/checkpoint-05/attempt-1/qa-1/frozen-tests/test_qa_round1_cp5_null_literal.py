"""QA round 1 (checkpoint 5): hierarchy data whose root rows store the literal
``NULL`` in ``manager_id`` (as in the spec's example table).  Such cells must be
treated as SQL NULL, so ``manager_id IS NULL`` finds the roots and recursive
CTEs walk the hierarchy correctly.
"""
from test_query_files import ok, assert_ordered, HERE

NDATA = HERE / "cte_null_data"


def nok(sql):
    return ok(sql, data=NDATA)


def test_level_spec_example_3_with_null_literal():
    sql = """WITH RECURSIVE employee_hierarchy AS (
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
ORDER BY department, level, name"""
    header, rows = nok(sql)
    assert header == ["name", "level", "department", "salary"]
    assert_ordered(rows, [
        ("Alice", 0, "Engineering", 120000),
        ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000),
        ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000),
        ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000),
        ("Henry", 1, "Sales", 70000),
    ])


def test_hierarchy_path_with_null_literal():
    sql = """WITH RECURSIVE hierarchy AS (
    SELECT id, name, name AS top_manager, 1 AS depth
    FROM employees WHERE manager_id IS NULL
    UNION ALL
    SELECT e.id, e.name, h.top_manager, h.depth + 1
    FROM employees e JOIN hierarchy h ON e.manager_id = h.id
)
SELECT name, top_manager, depth FROM hierarchy ORDER BY id"""
    header, rows = nok(sql)
    assert header == ["name", "top_manager", "depth"]
    assert_ordered(rows, [
        ("Alice", "Alice", 1), ("Bob", "Alice", 2), ("Charlie", "Alice", 2),
        ("David", "Alice", 3), ("Eve", "Alice", 4), ("Frank", "Frank", 1),
        ("Grace", "Frank", 2), ("Henry", "Frank", 2),
    ])


def test_recursive_aggregation_chain_length_with_null_literal():
    # Walk each employee up to the root; deepest employee (Eve) comes first.
    sql = """WITH RECURSIVE chain AS (
    SELECT id AS emp_id, name, manager_id AS cur
    FROM employees
    UNION ALL
    SELECT c.emp_id, c.name, e.manager_id
    FROM chain c JOIN employees e ON e.id = c.cur
)
SELECT name, COUNT(*) AS chain_len
FROM chain
GROUP BY name
ORDER BY chain_len DESC, name"""
    header, rows = nok(sql)
    assert header == ["name", "chain_len"]
    assert_ordered(rows, [
        ("Eve", 4), ("David", 3), ("Bob", 2), ("Charlie", 2),
        ("Grace", 2), ("Henry", 2), ("Alice", 1), ("Frank", 1),
    ])


def test_null_literal_cell_is_null_in_is_null_filter():
    header, rows = nok("SELECT name FROM employees WHERE manager_id IS NULL ORDER BY name")
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Frank",)])
