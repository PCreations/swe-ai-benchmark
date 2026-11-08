"""Acceptance tests for CTEs, subqueries and filtered aggregates (checkpoint 5)."""

from conftest import HERE, query_fails, query_ok

CDATA = HERE / "data_cte"


def q(sql):
    return query_ok(sql, data=CDATA)


def fails_with(sql, code):
    res = query_fails(sql, data=CDATA)
    assert res.returncode == code, (
        f"expected exit code {code}, got {res.returncode}\n"
        f"stdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return res


def close(actual, expected):
    return abs(float(actual) - expected) < 1e-6


# ---------------------------------------------------------------- spec examples


def test_spec_basic_cte():
    header, rows = q("""WITH dept_totals AS (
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
    assert rows == [["Engineering", "470000", "5"], ["Sales", "255000", "3"]]


def test_spec_multiple_ctes_with_in_subquery():
    header, rows = q("""WITH high_earners AS (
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
    # The spec example omits Bob, but Bob (id 2) is David's manager in the data
    # (as spec Example 3's hierarchy also shows), so standard SQL returns him.
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Frank", "Sales", "110000"],
        ["Bob", "Engineering", "90000"],
    ]


def test_spec_recursive_cte():
    header, rows = q("""WITH RECURSIVE employee_hierarchy AS (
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
    assert rows == [
        ["Alice", "0", "Engineering", "120000"],
        ["Bob", "1", "Engineering", "90000"],
        ["Charlie", "1", "Engineering", "95000"],
        ["David", "2", "Engineering", "80000"],
        ["Eve", "3", "Engineering", "85000"],
        ["Frank", "0", "Sales", "110000"],
        ["Grace", "1", "Sales", "75000"],
        ["Henry", "1", "Sales", "70000"],
    ]


def test_spec_scalar_subqueries_in_select():
    header, rows = q("""SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC""")
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert [r[0] for r in rows] == [
        "Alice", "Frank", "Charlie", "Bob", "Eve", "David", "Grace", "Henry"
    ]
    assert [r[1] for r in rows] == [
        "120000", "110000", "95000", "90000", "85000", "80000", "75000", "70000"
    ]
    assert all(close(r[2], 90625) for r in rows)
    assert [r[3] for r in rows] == ["0", "1", "2", "3", "4", "5", "6", "7"]


def test_spec_correlated_subquery_select_and_where():
    header, rows = q("""SELECT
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
    assert [r[:3] for r in rows] == [
        ["Alice", "120000", "Engineering"],
        ["Charlie", "95000", "Engineering"],
        ["Frank", "110000", "Sales"],
    ]
    assert close(rows[0][3], 94000)
    assert close(rows[1][3], 94000)
    assert close(rows[2][3], 85000)


def test_spec_exists_subquery():
    header, rows = q("""SELECT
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
    # The spec example lists Charlie instead of David, but in the data David
    # (id 4) manages Eve and nobody reports to Charlie (id 3); see Example 3.
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["David", "Engineering", "80000"],
        ["Frank", "Sales", "110000"],
    ]


def test_spec_derived_table():
    header, rows = q("""SELECT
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
    assert rows == [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ]


# ---------------------------------------------------------------- more CTE behavior


def test_not_exists_subquery():
    header, rows = q("""SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name""")
    assert header == ["name"]
    # Complement of the EXISTS test: Charlie has no reports, David manages Eve.
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_not_in_subquery():
    header, rows = q("""SELECT name FROM employees
WHERE id NOT IN (SELECT emp_id FROM orders)
ORDER BY name""")
    assert rows == [["Alice"], ["David"], ["Eve"], ["Frank"]]


def test_cte_column_list_renames_columns():
    header, rows = q("""WITH t (dept, n) AS (
    SELECT department, COUNT(*) FROM employees GROUP BY department
)
SELECT dept, n FROM t ORDER BY dept""")
    assert header == ["dept", "n"]
    assert rows == [["Engineering", "5"], ["Sales", "3"]]


def test_later_cte_references_earlier_cte():
    header, rows = q("""WITH eng AS (
    SELECT id, name, salary FROM employees WHERE department = 'Engineering'
),
rich_eng AS (
    SELECT name FROM eng WHERE salary >= 90000
)
SELECT name FROM rich_eng ORDER BY name""")
    assert rows == [["Alice"], ["Bob"], ["Charlie"]]


def test_cte_shadows_table_with_same_name():
    header, rows = q("""WITH employees AS (
    SELECT name FROM employees WHERE department = 'Sales'
)
SELECT name FROM employees ORDER BY name""")
    assert header == ["name"]
    assert rows == [["Frank"], ["Grace"], ["Henry"]]


def test_cte_joined_with_base_table():
    header, rows = q("""WITH totals AS (
    SELECT emp_id, SUM(amount) AS total FROM orders GROUP BY emp_id
)
SELECT e.name, t.total
FROM employees e
JOIN totals t ON e.id = t.emp_id
ORDER BY e.name""")
    assert header == ["name", "total"]
    assert rows == [["Bob", "150"], ["Charlie", "200"], ["Grace", "100"], ["Henry", "40"]]


def test_cte_used_in_scalar_subquery():
    header, rows = q("""WITH avg_sal AS (SELECT AVG(salary) AS a FROM employees)
SELECT name FROM employees
WHERE salary > (SELECT a FROM avg_sal)
ORDER BY name""")
    assert rows == [["Alice"], ["Charlie"], ["Frank"]]


def test_derived_table_with_where_on_outer():
    header, rows = q("""SELECT d.department, d.n
FROM (SELECT department, COUNT(*) AS n FROM employees GROUP BY department) d
WHERE d.n > 3""")
    assert header == ["department", "n"]
    assert rows == [["Engineering", "5"]]


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = q("""SELECT name,
    (SELECT SUM(amount) FROM orders o WHERE o.emp_id = e.id) AS total
FROM employees e
ORDER BY id""")
    assert header == ["name", "total"]
    assert [r[1] for r in rows] == ["NULL", "150", "200", "NULL", "NULL", "NULL", "100", "40"]


def test_scalar_subquery_zero_rows_non_aggregate_is_null():
    header, rows = q("""SELECT name,
    (SELECT o.amount FROM orders o WHERE o.emp_id = e.id AND o.status = 'closed') AS closed_amt
FROM employees e
WHERE e.department = 'Sales'
ORDER BY id""")
    assert rows == [["Frank", "NULL"], ["Grace", "NULL"], ["Henry", "40"]]


def test_scalar_subquery_in_having():
    header, rows = q("""SELECT department, COUNT(*) AS n
FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)""")
    assert rows == [["Engineering", "5"]]


def test_correlated_exists_against_other_table():
    header, rows = q("""SELECT name FROM employees e
WHERE EXISTS (SELECT 1 FROM orders o WHERE o.emp_id = e.id AND o.status = 'active')
ORDER BY name""")
    assert rows == [["Bob"], ["Charlie"], ["Grace"]]


# ---------------------------------------------------------------- recursive CTEs


def test_recursive_union_distinct_terminates_on_cycle():
    header, rows = q("""WITH RECURSIVE reach AS (
    SELECT src AS node FROM edges WHERE src = 1
    UNION
    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
)
SELECT node FROM reach ORDER BY node""")
    assert header == ["node"]
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_recursive_counter_with_column_list():
    header, rows = q("""WITH RECURSIVE nums (n) AS (
    SELECT id FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 5
)
SELECT n FROM nums ORDER BY n""")
    assert header == ["n"]
    assert rows == [["1"], ["2"], ["3"], ["4"], ["5"]]


def test_recursive_aggregate_in_main_query():
    header, rows = q("""WITH RECURSIVE sub AS (
    SELECT id FROM employees WHERE id = 2
    UNION ALL
    SELECT e.id FROM employees e JOIN sub s ON e.manager_id = s.id
)
SELECT COUNT(*) AS n FROM sub""")
    assert rows == [["3"]]


# ---------------------------------------------------------------- filtered aggregates


def test_count_star_filter():
    header, rows = q("""SELECT COUNT(*) AS total,
    COUNT(*) FILTER (WHERE status = 'active') AS active
FROM orders""")
    assert header == ["total", "active"]
    assert rows == [["6", "4"]]


def test_sum_filter_with_group_by():
    header, rows = q("""SELECT emp_id,
    SUM(amount) FILTER (WHERE status = 'active') AS active_amt,
    SUM(amount) AS all_amt
FROM orders
GROUP BY emp_id
ORDER BY emp_id""")
    assert rows == [
        ["2", "100", "150"],
        ["3", "200", "200"],
        ["7", "100", "100"],
        ["8", "NULL", "40"],
    ]


# ---------------------------------------------------------------- errors


def test_scalar_subquery_multiple_rows_is_subquery_error():
    fails_with("""SELECT name, (SELECT amount FROM orders) AS x FROM employees""", 5)


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    fails_with("""SELECT name FROM employees
WHERE salary > (SELECT salary FROM employees WHERE department = 'Sales')""", 5)


def test_infinite_recursion_is_cte_error():
    fails_with("""WITH RECURSIVE r AS (
    SELECT id AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM r
)
SELECT n FROM r""", 4)


def test_cte_missing_as_is_cte_error():
    fails_with("""WITH t (SELECT * FROM employees) SELECT * FROM t""", 4)


def test_cte_missing_parentheses_is_cte_error():
    fails_with("""WITH t AS SELECT * FROM employees SELECT * FROM t""", 4)


def test_with_without_main_query_is_cte_error():
    fails_with("""WITH t AS (SELECT * FROM employees)""", 4)


def test_cyclic_reference_between_non_recursive_ctes_is_cte_error():
    fails_with("""WITH a AS (SELECT * FROM b),
b AS (SELECT * FROM a)
SELECT * FROM a""", 4)
