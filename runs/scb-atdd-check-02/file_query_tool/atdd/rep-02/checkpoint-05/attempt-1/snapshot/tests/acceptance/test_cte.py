"""Acceptance tests for checkpoint 5: CTEs, subqueries and filtered aggregates.

Data lives in tests/acceptance/cte_data/:
  employees.csv   - the spec's hierarchical organisation example
  edges.csv       - small directed graph containing a cycle (1->2->3->1, 3->4)
  departments.csv - department budgets (Marketing has no employees)
"""
from pathlib import Path

from test_query_files import assert_rows, query, run

CDATA = Path(__file__).resolve().parent / "cte_data"


def cq(sql):
    return query(sql, data=CDATA)


def cerr(sql):
    return run(sql, data=CDATA)


def assert_exit(res, code):
    assert res.returncode == code, (
        f"exit {res.returncode}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert res.stderr.strip()


# --------------------------------------------------------------------------- spec examples
def test_basic_cte_example():
    header, rows = cq("""WITH dept_totals AS (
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
ORDER BY total_salary DESC""")
    assert header == ["department", "total_salary", "employee_count"]
    assert_rows(rows, [["Engineering", 470000, 5], ["Sales", 255000, 3]])


def test_multiple_ctes_example():
    header, rows = cq("""WITH high_earners AS (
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
ORDER BY e.salary DESC""")
    assert header == ["name", "department", "salary"]
    # NOTE: the spec's printed result omits Bob, but per the given data Bob
    # (id 2) manages David and earns 90000 > 85000, so he must be included.
    assert_rows(rows, [
        ["Alice", "Engineering", 120000],
        ["Frank", "Sales", 110000],
        ["Bob", "Engineering", 90000],
    ])


def test_recursive_cte_example():
    header, rows = cq("""WITH RECURSIVE employee_hierarchy AS (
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
ORDER BY department, level, name""")
    assert header == ["name", "level", "department", "salary"]
    assert_rows(rows, [
        ["Alice", 0, "Engineering", 120000],
        ["Bob", 1, "Engineering", 90000],
        ["Charlie", 1, "Engineering", 95000],
        ["David", 2, "Engineering", 80000],
        ["Eve", 3, "Engineering", 85000],
        ["Frank", 0, "Sales", 110000],
        ["Grace", 1, "Sales", 75000],
        ["Henry", 1, "Sales", 70000],
    ])


def test_scalar_subquery_example():
    header, rows = cq("""SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC""")
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert_rows(rows, [
        ["Alice", 120000, 90625, 0],
        ["Frank", 110000, 90625, 1],
        ["Charlie", 95000, 90625, 2],
        ["Bob", 90000, 90625, 3],
        ["Eve", 85000, 90625, 4],
        ["David", 80000, 90625, 5],
        ["Grace", 75000, 90625, 6],
        ["Henry", 70000, 90625, 7],
    ])


def test_correlated_subquery_example():
    header, rows = cq("""SELECT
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
ORDER BY department, salary DESC""")
    assert header == ["name", "salary", "department", "dept_avg"]
    assert_rows(rows, [
        ["Alice", 120000, "Engineering", 94000],
        ["Charlie", 95000, "Engineering", 94000],
        ["Frank", 110000, "Sales", 85000],
    ])


def test_exists_subquery_example():
    header, rows = cq("""SELECT
    name,
    department,
    salary
FROM employees e1
WHERE EXISTS (
    SELECT 1
    FROM employees e2
    WHERE e2.manager_id = e1.id
)
ORDER BY department, name""")
    assert header == ["name", "department", "salary"]
    # NOTE: the spec's printed result lists Charlie instead of David, but per
    # the given data David (id 4) manages Eve and nobody reports to Charlie.
    assert_rows(rows, [
        ["Alice", "Engineering", 120000],
        ["Bob", "Engineering", 90000],
        ["David", "Engineering", 80000],
        ["Frank", "Sales", 110000],
    ])


def test_derived_table_example():
    header, rows = cq("""SELECT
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
ORDER BY salary_range DESC, dept_name""")
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    assert_rows(rows, [
        ["Engineering", 120000, 80000, 40000],
        ["Sales", 110000, 70000, 40000],
    ])


# --------------------------------------------------------------------------- CTEs
def test_cte_with_column_list_renames_columns():
    header, rows = cq("""WITH d(dept, n) AS (
    SELECT department, COUNT(*) FROM employees GROUP BY department
)
SELECT dept, n FROM d ORDER BY dept""")
    assert header == ["dept", "n"]
    assert_rows(rows, [["Engineering", 5], ["Sales", 3]])


def test_cte_can_reference_earlier_cte():
    header, rows = cq("""WITH eng AS (
    SELECT id, name, salary FROM employees WHERE department = 'Engineering'
),
rich_eng AS (
    SELECT name FROM eng WHERE salary >= 90000
)
SELECT name FROM rich_eng ORDER BY name""")
    assert header == ["name"]
    assert_rows(rows, [["Alice"], ["Bob"], ["Charlie"]])


def test_cte_can_be_joined_with_table_and_used_twice():
    header, rows = cq("""WITH sales_people AS (
    SELECT id, name, manager_id FROM employees WHERE department = 'Sales'
)
SELECT w.name AS worker, m.name AS boss
FROM sales_people w
JOIN sales_people m ON w.manager_id = m.id
ORDER BY worker""")
    assert header == ["worker", "boss"]
    assert_rows(rows, [["Grace", "Frank"], ["Henry", "Frank"]])


def test_cte_shadows_table_with_same_name():
    header, rows = cq("""WITH employees AS (
    SELECT name FROM employees WHERE department = 'Sales'
)
SELECT name FROM employees ORDER BY name""")
    assert header == ["name"]
    assert_rows(rows, [["Frank"], ["Grace"], ["Henry"]])


def test_cte_joined_with_regular_table_left_join():
    header, rows = cq("""WITH totals AS (
    SELECT department, SUM(salary) AS spent FROM employees GROUP BY department
)
SELECT d.department, d.budget, t.spent
FROM departments d LEFT JOIN totals t ON d.department = t.department
ORDER BY d.department""")
    assert header == ["department", "budget", "spent"]
    assert_rows(rows, [
        ["Engineering", 500000, 470000],
        ["Marketing", 100000, "NULL"],
        ["Sales", 200000, 255000],
    ])


def test_recursive_cte_counter_with_column_list():
    header, rows = cq("""WITH RECURSIVE nums(n) AS (
    SELECT 1 FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 5
)
SELECT n FROM nums ORDER BY n""")
    assert header == ["n"]
    assert_rows(rows, [[1], [2], [3], [4], [5]])


def test_recursive_union_deduplicates_and_terminates_on_cycle():
    header, rows = cq("""WITH RECURSIVE reach(node) AS (
    SELECT dst FROM edges WHERE src = 1
    UNION
    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
)
SELECT node FROM reach ORDER BY node""")
    assert header == ["node"]
    assert_rows(rows, [[1], [2], [3], [4]])


def test_recursive_subordinates_of_bob_with_aggregate():
    header, rows = cq("""WITH RECURSIVE subs AS (
    SELECT id, salary FROM employees WHERE manager_id = 2
    UNION ALL
    SELECT e.id, e.salary FROM employees e JOIN subs s ON e.manager_id = s.id
)
SELECT COUNT(*) AS n, SUM(salary) AS total FROM subs""")
    assert header == ["n", "total"]
    assert_rows(rows, [[2, 165000]])


# --------------------------------------------------------------------------- subqueries
def test_not_exists_subquery():
    header, rows = cq("""SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name""")
    assert header == ["name"]
    assert_rows(rows, [["Charlie"], ["Eve"], ["Grace"], ["Henry"]])


def test_in_subquery_without_cte():
    header, rows = cq("""SELECT name FROM employees
WHERE id IN (SELECT manager_id FROM employees WHERE department = 'Sales')
ORDER BY name""")
    assert header == ["name"]
    assert_rows(rows, [["Frank"]])


def test_not_in_subquery():
    header, rows = cq("""SELECT department FROM departments
WHERE department NOT IN (SELECT department FROM employees)""")
    assert header == ["department"]
    assert_rows(rows, [["Marketing"]])


def test_uncorrelated_scalar_subquery_in_where():
    header, rows = cq("""SELECT name FROM employees
WHERE salary = (SELECT MAX(salary) FROM employees WHERE department = 'Sales')""")
    assert header == ["name"]
    assert_rows(rows, [["Frank"]])


def test_scalar_subquery_in_having():
    header, rows = cq("""SELECT department, AVG(salary) AS avg_sal
FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)""")
    assert header == ["department", "avg_sal"]
    assert_rows(rows, [["Engineering", 94000]])


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = cq("""SELECT name,
    (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss
FROM employees e1
WHERE e1.department = 'Sales'
ORDER BY name""")
    assert header == ["name", "boss"]
    assert_rows(rows, [["Frank", "NULL"], ["Grace", "Frank"], ["Henry", "Frank"]])


def test_correlated_subquery_against_other_table():
    header, rows = cq("""SELECT d.department,
    (SELECT COUNT(*) FROM employees e WHERE e.department = d.department) AS headcount
FROM departments d
ORDER BY d.department""")
    assert header == ["department", "headcount"]
    assert_rows(rows, [["Engineering", 5], ["Marketing", 0], ["Sales", 3]])


def test_derived_table_joined_with_table():
    header, rows = cq("""SELECT d.department, d.budget - t.spent AS remaining
FROM departments d
JOIN (SELECT department, SUM(salary) AS spent FROM employees GROUP BY department) t
  ON d.department = t.department
ORDER BY d.department""")
    assert header == ["department", "remaining"]
    assert_rows(rows, [["Engineering", 30000], ["Sales", -55000]])


def test_derived_table_with_as_alias_and_where():
    header, rows = cq("""SELECT x.name FROM (
    SELECT name, salary FROM employees WHERE department = 'Engineering'
) AS x
WHERE x.salary < 90000
ORDER BY x.name""")
    assert header == ["name"]
    assert_rows(rows, [["David"], ["Eve"]])


def test_subquery_inside_cte():
    header, rows = cq("""WITH above_avg AS (
    SELECT name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees)
)
SELECT name FROM above_avg ORDER BY name""")
    assert header == ["name"]
    assert_rows(rows, [["Alice"], ["Charlie"], ["Frank"]])


# --------------------------------------------------------------------------- FILTER
def test_count_star_filter():
    header, rows = cq("""SELECT
    COUNT(*) AS total,
    COUNT(*) FILTER (WHERE department = 'Sales') AS sales_count
FROM employees""")
    assert header == ["total", "sales_count"]
    assert_rows(rows, [[8, 3]])


def test_filtered_aggregates_grouped():
    header, rows = cq("""SELECT department,
    SUM(salary) FILTER (WHERE salary >= 90000) AS high_total,
    COUNT(manager_id) FILTER (WHERE salary < 100000) AS managed_low
FROM employees
GROUP BY department
ORDER BY department""")
    assert header == ["department", "high_total", "managed_low"]
    assert_rows(rows, [["Engineering", 305000, 4], ["Sales", 110000, 2]])


# --------------------------------------------------------------------------- errors
def test_scalar_subquery_multiple_rows_is_subquery_error():
    res = cerr("SELECT name, (SELECT id FROM employees) AS x FROM employees")
    assert_exit(res, 5)


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    res = cerr("SELECT name FROM employees WHERE salary > (SELECT salary FROM employees)")
    assert_exit(res, 5)


def test_invalid_cte_syntax_is_cte_error():
    res = cerr("WITH x AS SELECT * FROM employees SELECT * FROM x")
    assert_exit(res, 4)


def test_infinite_recursion_is_cte_error():
    res = cerr("""WITH RECURSIVE r(n) AS (
    SELECT 1 FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM r
)
SELECT n FROM r""")
    assert_exit(res, 4)


def test_cyclic_cte_reference_is_cte_error():
    res = cerr("""WITH a AS (SELECT * FROM b),
b AS (SELECT * FROM a)
SELECT * FROM a""")
    assert_exit(res, 4)


# --------------------------------------------------------------------------- extra coverage
def test_nested_correlated_subquery_referencing_outermost_query():
    header, rows = cq("""SELECT e1.name,
    (SELECT COUNT(*) FROM employees e2
     WHERE e2.manager_id = e1.id
       AND EXISTS (SELECT 1 FROM departments d
                   WHERE d.department = e1.department AND d.budget > 150000)) AS c
FROM employees e1 WHERE e1.id IN (1, 2, 6, 7) ORDER BY e1.id""")
    assert header == ["name", "c"]
    assert_rows(rows, [["Alice", 2], ["Bob", 1], ["Frank", 2], ["Grace", 0]])


def test_arithmetic_precedence_and_parentheses():
    header, rows = cq("""SELECT 1 + 2 * 3 AS a, (1 + 2) * 3 AS b, salary / 1000 AS k
FROM employees WHERE id = 1""")
    assert header == ["a", "b", "k"]
    assert_rows(rows, [[7, 9, 120]])


def test_union_of_queries_with_order_and_limit():
    header, rows = cq("""SELECT department FROM employees
UNION
SELECT department FROM departments
ORDER BY department DESC LIMIT 2""")
    assert header == ["department"]
    assert_rows(rows, [["Sales"], ["Marketing"]])


def test_recursive_cte_long_series_within_limit():
    header, rows = cq("""WITH RECURSIVE r(n) AS (
    SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 500
)
SELECT COUNT(*) AS c, SUM(n) AS s FROM r""")
    assert_rows(rows, [[500, 125250]])
