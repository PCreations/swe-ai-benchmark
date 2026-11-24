"""Checkpoint 5: CTEs, recursive CTEs, subqueries, filtered aggregates."""
from pathlib import Path

import pytest

from test_query_files import ok, read_csv, rows_of, run

CDATA = Path(__file__).resolve().parent / "data_cte"


def q(sql):
    return ok(run(sql, data=CDATA))


def err(sql, code, kinds):
    res = run(sql, data=CDATA)
    assert res.returncode == code, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    if isinstance(kinds, str):
        kinds = [kinds]
    text = res.stderr + res.stdout
    assert any(k in text for k in kinds), text


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_example1_basic_cte():
    header, rows = q("""
WITH dept_totals AS (
    SELECT
        department,
        SUM(salary) as total_salary,
        COUNT(*) as employee_count
    FROM employees
    GROUP BY department
)
SELECT
    department,
    total_salary,
    employee_count
FROM dept_totals
ORDER BY total_salary DESC
""")
    assert header == ["department", "total_salary", "employee_count"]
    assert rows == rows_of(("Engineering", 470000, 5), ("Sales", 255000, 3))


def test_example2_multiple_ctes_with_in_subquery():
    header, rows = q("""
WITH high_earners AS (
    SELECT * FROM employees WHERE salary > 85000
),
managers AS (
    SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL
)
SELECT
    e.name,
    e.department,
    e.salary
FROM high_earners e
WHERE e.id IN (SELECT manager_id FROM managers)
ORDER BY e.salary DESC
""")
    assert header == ["name", "department", "salary"]
    # Bob (id 2, salary 90000) manages David, so he qualifies too.
    assert rows == rows_of(
        ("Alice", "Engineering", 120000),
        ("Frank", "Sales", 110000),
        ("Bob", "Engineering", 90000),
    )


def test_example3_recursive_cte_hierarchy():
    header, rows = q("""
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
""")
    assert header == ["name", "level", "department", "salary"]
    assert rows == rows_of(
        ("Alice", 0, "Engineering", 120000), ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000), ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000), ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000), ("Henry", 1, "Sales", 70000),
    )


def test_example4_scalar_subqueries_in_select():
    header, rows = q("""
SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC
""")
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert rows == rows_of(
        ("Alice", 120000, 90625, 0), ("Frank", 110000, 90625, 1),
        ("Charlie", 95000, 90625, 2), ("Bob", 90000, 90625, 3),
        ("Eve", 85000, 90625, 4), ("David", 80000, 90625, 5),
        ("Grace", 75000, 90625, 6), ("Henry", 70000, 90625, 7),
    )


def test_example5_correlated_subquery_in_select_and_where():
    header, rows = q("""
SELECT 
    name,
    salary,
    department,
    (SELECT AVG(salary) 
     FROM employees e2 
     WHERE e2.department = e1.department) as dept_avg
FROM employees e1
WHERE salary > (
    SELECT AVG(salary) 
    FROM employees e2 
    WHERE e2.department = e1.department
)
ORDER BY department, salary DESC
""")
    assert header == ["name", "salary", "department", "dept_avg"]
    assert rows == rows_of(
        ("Alice", 120000, "Engineering", 94000),
        ("Charlie", 95000, "Engineering", 94000),
        ("Frank", 110000, "Sales", 85000),
    )


def test_example6_exists_subquery():
    header, rows = q("""
SELECT 
    name,
    department,
    salary
FROM employees e1
WHERE EXISTS (
    SELECT 1 
    FROM employees e2 
    WHERE e2.manager_id = e1.id
)
ORDER BY department, name
""")
    assert header == ["name", "department", "salary"]
    # Managers in the data are ids 1, 2, 4 and 6.
    assert rows == rows_of(
        ("Alice", "Engineering", 120000), ("Bob", "Engineering", 90000),
        ("David", "Engineering", 80000), ("Frank", "Sales", 110000),
    )


def test_example7_derived_table():
    header, rows = q("""
SELECT
    dept_name,
    max_salary,
    min_salary,
    max_salary - min_salary as salary_range
FROM (
    SELECT
        department as dept_name,
        MAX(salary) as max_salary,
        MIN(salary) as min_salary
    FROM employees
    GROUP BY department
) dept_stats
ORDER BY salary_range DESC
""")
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # Both ranges are 40000, so the relative order is not specified.
    assert sorted(rows) == rows_of(
        ("Engineering", 120000, 80000, 40000), ("Sales", 110000, 70000, 40000),
    )


# --------------------------------------------------------------------------
# CTEs
# --------------------------------------------------------------------------

def test_cte_from_sql_file(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')\n"
        "SELECT name FROM s WHERE salary > 72000 ORDER BY name\n"
    )
    header, rows = ok(run(f, data=CDATA))
    assert header == ["name"]
    assert rows == rows_of(("Frank",), ("Grace",))


def test_cte_with_column_list():
    header, rows = q(
        "WITH t(dept, n) AS (SELECT department, COUNT(*) FROM employees "
        "GROUP BY department) SELECT dept, n FROM t ORDER BY dept"
    )
    assert header == ["dept", "n"]
    assert rows == rows_of(("Engineering", 5), ("Sales", 3))


def test_cte_referencing_earlier_cte():
    header, rows = q(
        "WITH a AS (SELECT department, SUM(salary) AS total FROM employees "
        "GROUP BY department), "
        "b AS (SELECT department FROM a WHERE total > 300000) "
        "SELECT department FROM b"
    )
    assert header == ["department"]
    assert rows == rows_of(("Engineering",))


def test_cte_self_join_used_twice():
    header, rows = q(
        "WITH s AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name AS emp, b.name AS mgr FROM s a JOIN s b "
        "ON a.manager_id = b.id ORDER BY emp"
    )
    assert header == ["emp", "mgr"]
    assert rows == rows_of(
        ("Bob", "Alice"), ("Charlie", "Alice"), ("David", "Bob"),
        ("Eve", "David"), ("Grace", "Frank"), ("Henry", "Frank"),
    )


def test_cte_name_shadows_table():
    header, rows = q(
        "WITH projects AS (SELECT id FROM employees WHERE id < 3) "
        "SELECT COUNT(*) AS c FROM projects"
    )
    assert header == ["c"]
    assert rows == rows_of((2,))


def test_cte_joined_with_real_table():
    header, rows = q(
        "WITH active AS (SELECT owner_id, budget FROM projects WHERE status = 'active') "
        "SELECT e.name, a.budget FROM employees e JOIN active a ON e.id = a.owner_id "
        "ORDER BY a.budget DESC"
    )
    assert header == ["name", "budget"]
    assert rows == rows_of(("Alice", 5000), ("Bob", 2000), ("Grace", 1000))


def test_cte_result_written_to_csv(tmp_path):
    out = tmp_path / "out.csv"
    res = run(
        "WITH t AS (SELECT department, COUNT(*) AS n FROM employees GROUP BY department) "
        "SELECT department, n FROM t ORDER BY n",
        data=CDATA, out=out,
    )
    assert res.returncode == 0, res.stderr
    assert read_csv(out) == [["department", "n"], ["Sales", "3"], ["Engineering", "5"]]


# --------------------------------------------------------------------------
# Recursive CTEs
# --------------------------------------------------------------------------

def test_recursive_counter_with_column_list():
    header, rows = q(
        "WITH RECURSIVE n(x) AS (SELECT id FROM employees WHERE id = 1 "
        "UNION ALL SELECT x + 1 FROM n WHERE x < 10) "
        "SELECT COUNT(*) AS c, SUM(x) AS s FROM n"
    )
    assert header == ["c", "s"]
    assert rows == rows_of((10, 55))


def test_recursive_walk_up_management_chain():
    header, rows = q(
        "WITH RECURSIVE chain AS ("
        "SELECT id, manager_id, 0 AS depth FROM employees WHERE id = 5 "
        "UNION ALL "
        "SELECT e.id, e.manager_id, c.depth + 1 FROM employees e "
        "JOIN chain c ON e.id = c.manager_id) "
        "SELECT id, depth FROM chain ORDER BY depth"
    )
    assert header == ["id", "depth"]
    assert rows == rows_of((5, 0), (4, 1), (2, 2), (1, 3))


def test_recursive_union_deduplicates_and_terminates_on_cycle():
    header, rows = q(
        "WITH RECURSIVE reach(node) AS ("
        "SELECT dst FROM edges WHERE src = 1 "
        "UNION "
        "SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) "
        "SELECT node FROM reach ORDER BY node"
    )
    assert header == ["node"]
    assert rows == rows_of((1,), (2,), (3,), (4,))


def test_recursive_depth_exceeded_on_infinite_union_all():
    err(
        "WITH RECURSIVE w AS (SELECT src, dst FROM edges WHERE src = 1 "
        "UNION ALL SELECT e.src, e.dst FROM edges e JOIN w ON e.src = w.dst) "
        "SELECT COUNT(*) AS c FROM w",
        4, "RECURSIVE_DEPTH_EXCEEDED",
    )


# --------------------------------------------------------------------------
# Subqueries
# --------------------------------------------------------------------------

def test_scalar_subquery_in_where():
    header, rows = q(
        "SELECT name FROM employees "
        "WHERE salary > (SELECT AVG(salary) FROM employees) ORDER BY name"
    )
    assert header == ["name"]
    assert rows == rows_of(("Alice",), ("Charlie",), ("Frank",))


def test_scalar_subquery_in_having():
    header, rows = q(
        "SELECT department, AVG(salary) AS a FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert header == ["department", "a"]
    assert rows == rows_of(("Engineering", 94000))


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = q(
        "SELECT name, (SELECT p.budget FROM projects p WHERE p.owner_id = e.id "
        "AND p.status = 'active') AS active_budget FROM employees e ORDER BY id"
    )
    assert header == ["name", "active_budget"]
    assert rows == rows_of(
        ("Alice", 5000), ("Bob", 2000), ("Charlie", "NULL"), ("David", "NULL"),
        ("Eve", "NULL"), ("Frank", "NULL"), ("Grace", 1000), ("Henry", "NULL"),
    )


def test_not_in_subquery():
    header, rows = q(
        "SELECT name FROM employees WHERE id NOT IN "
        "(SELECT owner_id FROM projects) ORDER BY name"
    )
    assert header == ["name"]
    assert rows == rows_of(("David",), ("Eve",), ("Frank",), ("Henry",))


def test_exists_against_other_table():
    header, rows = q(
        "SELECT name FROM employees e WHERE EXISTS (SELECT 1 FROM projects p "
        "WHERE p.owner_id = e.id AND p.status = 'active') ORDER BY name"
    )
    assert header == ["name"]
    assert rows == rows_of(("Alice",), ("Bob",), ("Grace",))


def test_not_exists_subquery():
    header, rows = q(
        "SELECT name FROM employees e1 WHERE NOT EXISTS "
        "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name"
    )
    assert header == ["name"]
    assert rows == rows_of(("Charlie",), ("Eve",), ("Grace",), ("Henry",))


def test_derived_table_joined_with_table():
    header, rows = q(
        "SELECT e.name, d.cnt FROM employees e JOIN "
        "(SELECT owner_id, COUNT(*) AS cnt FROM projects GROUP BY owner_id) d "
        "ON e.id = d.owner_id ORDER BY e.name"
    )
    assert header == ["name", "cnt"]
    assert rows == rows_of(("Alice", 2), ("Bob", 1), ("Charlie", 1), ("Grace", 2))


def test_derived_table_from_cte():
    header, rows = q(
        "WITH t AS (SELECT department, salary FROM employees) "
        "SELECT COUNT(*) AS c FROM (SELECT * FROM t WHERE salary >= 90000) x"
    )
    assert header == ["c"]
    assert rows == rows_of((4,))


def test_scalar_subquery_multiple_rows_error():
    err(
        "SELECT name, (SELECT budget FROM projects p WHERE p.owner_id = e.id) AS b "
        "FROM employees e",
        5, "SCALAR_SUBQUERY_MULTIPLE_ROWS",
    )


def test_uncorrelated_scalar_subquery_multiple_rows_error():
    err(
        "SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)",
        5, "SCALAR_SUBQUERY_MULTIPLE_ROWS",
    )


# --------------------------------------------------------------------------
# Filtered aggregates
# --------------------------------------------------------------------------

def test_filtered_aggregates_without_group_by():
    header, rows = q(
        "SELECT COUNT(*) FILTER (WHERE status = 'active') AS active_n, "
        "SUM(budget) FILTER (WHERE status = 'done') AS done_budget, "
        "COUNT(*) AS total FROM projects"
    )
    assert header == ["active_n", "done_budget", "total"]
    assert rows == rows_of((3, 8500, 6))


def test_filtered_aggregates_with_group_by():
    header, rows = q(
        "SELECT department, COUNT(*) FILTER (WHERE salary > 85000) AS high, "
        "SUM(salary) FILTER (WHERE manager_id IS NULL) AS top_salary "
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "high", "top_salary"]
    assert rows == rows_of(("Engineering", 3, 120000), ("Sales", 1, 110000))


def test_filtered_aggregate_in_correlated_subquery():
    header, rows = q(
        "SELECT name, (SELECT COUNT(*) FILTER (WHERE status = 'done') FROM projects p "
        "WHERE p.owner_id = e.id) AS done_n FROM employees e WHERE id IN (1, 2, 3, 7) "
        "ORDER BY id"
    )
    assert header == ["name", "done_n"]
    assert rows == rows_of(("Alice", 1), ("Bob", 0), ("Charlie", 1), ("Grace", 1))


# --------------------------------------------------------------------------
# CTE errors (exit code 4)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "WITH a AS SELECT id FROM employees SELECT * FROM a",
    "WITH a AS (SELECT id FROM employees)",
    "WITH a (SELECT id FROM employees) SELECT * FROM a",
])
def test_invalid_cte_syntax(sql):
    err(sql, 4, "INVALID_CTE_SYNTAX")


def test_cyclic_cte_reference():
    err(
        "WITH RECURSIVE a AS (SELECT * FROM b), b AS (SELECT * FROM a) "
        "SELECT * FROM a",
        4, "CYCLIC_REFERENCE",
    )


# --------------------------------------------------------------------------
# Additional implementation-phase coverage
# --------------------------------------------------------------------------

def test_recursive_anchor_without_from_and_arithmetic():
    header, rows = q(
        "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 5) "
        "SELECT n, n * 2 AS d FROM t ORDER BY n"
    )
    assert header == ["n", "d"]
    assert rows == rows_of((1, 2), (2, 4), (3, 6), (4, 8), (5, 10))


def test_union_with_trailing_order_by():
    header, rows = q(
        "SELECT name FROM employees WHERE id = 1 "
        "UNION SELECT name FROM employees WHERE id < 3 ORDER BY name DESC"
    )
    assert header == ["name"]
    assert rows == rows_of(("Bob",), ("Alice",))


def test_nested_correlated_exists():
    header, rows = q(
        "SELECT name FROM employees e WHERE EXISTS (SELECT 1 FROM projects p "
        "WHERE p.owner_id = e.id AND EXISTS "
        "(SELECT 1 FROM employees m WHERE m.id = e.manager_id)) ORDER BY name"
    )
    assert rows == rows_of(("Bob",), ("Charlie",), ("Grace",))


def test_cte_not_found():
    err("WITH a AS (SELECT id FROM employees) SELECT * FROM missing", 4, "CTE_NOT_FOUND")


def test_cte_column_list_count_mismatch():
    err("WITH a(x, y) AS (SELECT id FROM employees) SELECT * FROM a",
        4, "INVALID_CTE_SYNTAX")
