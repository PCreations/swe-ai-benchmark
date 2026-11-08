"""Acceptance tests for checkpoint 5: CTEs, subqueries, FILTER aggregates."""

from conftest import ACCEPTANCE_DIR, norm_rows, query_ok, run_query

CDATA = ACCEPTANCE_DIR / "data_cte"


def q(sql):
    return query_ok(sql, data=CDATA)


def as_set(rows):
    return sorted(norm_rows(rows), key=repr)


def _error(sql, code):
    res = run_query(sql, data=CDATA)
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )


# ---------------------------------------------------------------- spec examples


def test_example1_basic_cte():
    header, rows = q(
        """WITH dept_totals AS (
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
ORDER BY total_salary DESC"""
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert norm_rows(rows) == norm_rows(
        [["Engineering", "470000", "5"], ["Sales", "255000", "3"]]
    )


def test_example2_multiple_ctes_with_in_subquery():
    header, rows = q(
        """WITH high_earners AS (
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
ORDER BY e.salary DESC"""
    )
    assert header == ["name", "department", "salary"]
    # NOTE: the spec example omits Bob, but Bob (id 2, salary 90000 > 85000) manages
    # David, so standard IN semantics (and SQLite) include him.
    assert norm_rows(rows) == norm_rows(
        [
            ["Alice", "Engineering", "120000"],
            ["Frank", "Sales", "110000"],
            ["Bob", "Engineering", "90000"],
        ]
    )


def test_example3_recursive_cte_hierarchy():
    header, rows = q(
        """WITH RECURSIVE employee_hierarchy AS (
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
    )
    assert header == ["name", "level", "department", "salary"]
    assert norm_rows(rows) == norm_rows(
        [
            ["Alice", "0", "Engineering", "120000"],
            ["Bob", "1", "Engineering", "90000"],
            ["Charlie", "1", "Engineering", "95000"],
            ["David", "2", "Engineering", "80000"],
            ["Eve", "3", "Engineering", "85000"],
            ["Frank", "0", "Sales", "110000"],
            ["Grace", "1", "Sales", "75000"],
            ["Henry", "1", "Sales", "70000"],
        ]
    )


def test_example4_scalar_subqueries_in_select():
    header, rows = q(
        """SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC"""
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert norm_rows(rows) == norm_rows(
        [
            ["Alice", "120000", "90625", "0"],
            ["Frank", "110000", "90625", "1"],
            ["Charlie", "95000", "90625", "2"],
            ["Bob", "90000", "90625", "3"],
            ["Eve", "85000", "90625", "4"],
            ["David", "80000", "90625", "5"],
            ["Grace", "75000", "90625", "6"],
            ["Henry", "70000", "90625", "7"],
        ]
    )


def test_example5_correlated_subquery_in_select_and_where():
    header, rows = q(
        """SELECT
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
ORDER BY department, salary DESC"""
    )
    assert header == ["name", "salary", "department", "dept_avg"]
    assert norm_rows(rows) == norm_rows(
        [
            ["Alice", "120000", "Engineering", "94000.0"],
            ["Charlie", "95000", "Engineering", "94000.0"],
            ["Frank", "110000", "Sales", "85000.0"],
        ]
    )


def test_example6_exists():
    header, rows = q(
        """SELECT
    name,
    department,
    salary
FROM employees e1
WHERE EXISTS (
    SELECT 1
    FROM employees e2
    WHERE e2.manager_id = e1.id
)
ORDER BY department, name"""
    )
    assert header == ["name", "department", "salary"]
    assert norm_rows(rows) == norm_rows(
        [
            # NOTE: the spec example lists Charlie instead of David, but in the data
            # Charlie manages nobody while David (id 4) manages Eve (standard
            # EXISTS semantics, confirmed with SQLite).
            ["Alice", "Engineering", "120000"],
            ["Bob", "Engineering", "90000"],
            ["David", "Engineering", "80000"],
            ["Frank", "Sales", "110000"],
        ]
    )


def test_example7_derived_table():
    header, rows = q(
        """SELECT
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
ORDER BY salary_range DESC"""
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # both ranges tie at 40000, so row order is not determined
    assert as_set(rows) == as_set(
        [
            ["Engineering", "120000", "80000", "40000"],
            ["Sales", "110000", "70000", "40000"],
        ]
    )


# ---------------------------------------------------------------- further CTE behaviour


def test_cte_with_column_list_renames_columns():
    header, rows = q(
        """WITH d (dept, n) AS (
    SELECT department, COUNT(*) FROM employees GROUP BY department
)
SELECT dept, n FROM d ORDER BY dept"""
    )
    assert header == ["dept", "n"]
    assert norm_rows(rows) == norm_rows([["Engineering", "5"], ["Sales", "3"]])


def test_later_cte_can_reference_earlier_cte():
    header, rows = q(
        """WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering'),
rich_eng AS (SELECT name, salary FROM eng WHERE salary >= 90000)
SELECT name FROM rich_eng ORDER BY name"""
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Bob"], ["Charlie"]]


def test_cte_joined_with_base_table():
    header, rows = q(
        """WITH avg_by_dept AS (
    SELECT department, AVG(salary) AS avg_sal FROM employees GROUP BY department
)
SELECT e.name FROM employees e JOIN avg_by_dept a ON e.department = a.department
WHERE e.salary < a.avg_sal
ORDER BY e.name"""
    )
    assert header == ["name"]
    assert rows == [["Bob"], ["David"], ["Eve"], ["Grace"], ["Henry"]]


def test_cte_shadows_real_table_name():
    header, rows = q(
        """WITH employees AS (SELECT id, name FROM employees WHERE id <= 2)
SELECT name FROM employees ORDER BY id"""
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Bob"]]


def test_cte_referenced_twice_in_self_join():
    header, rows = q(
        """WITH s AS (SELECT id, name, manager_id FROM employees WHERE department = 'Sales')
SELECT a.name AS emp, b.name AS boss FROM s a JOIN s b ON a.manager_id = b.id
ORDER BY emp"""
    )
    assert header == ["emp", "boss"]
    assert rows == [["Grace", "Frank"], ["Henry", "Frank"]]


def test_recursive_cte_counter():
    header, rows = q(
        """WITH RECURSIVE nums AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 50
)
SELECT COUNT(*) AS c, SUM(n) AS s, MAX(n) AS m FROM nums"""
    )
    assert header == ["c", "s", "m"]
    assert norm_rows(rows) == norm_rows([["50", "1275", "50"]])


def test_recursive_union_distinct_terminates_on_cycle():
    header, rows = q(
        """WITH RECURSIVE reach AS (
    SELECT dst AS node FROM edges WHERE src = 1
    UNION
    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
)
SELECT node FROM reach ORDER BY node"""
    )
    assert header == ["node"]
    assert norm_rows(rows) == norm_rows([["1"], ["2"], ["3"], ["4"]])


def test_recursive_cte_with_column_list():
    header, rows = q(
        """WITH RECURSIVE chain (id, name, mgr, depth) AS (
    SELECT id, name, manager_id, 0 FROM employees WHERE id = 5
    UNION ALL
    SELECT e.id, e.name, e.manager_id, c.depth + 1
    FROM employees e JOIN chain c ON e.id = c.mgr
)
SELECT name, depth FROM chain ORDER BY depth"""
    )
    assert header == ["name", "depth"]
    assert norm_rows(rows) == norm_rows(
        [["Eve", "0"], ["David", "1"], ["Bob", "2"], ["Alice", "3"]]
    )


def test_cte_output_to_csv_file(tmp_path):
    out = tmp_path / "r.csv"
    res = run_query(
        "WITH s AS (SELECT name FROM employees WHERE department = 'Sales') "
        "SELECT name FROM s ORDER BY name",
        data=CDATA,
        out=out,
    )
    assert res.returncode == 0, res.stderr
    assert out.read_text().splitlines() == ["name", "Frank", "Grace", "Henry"]


def test_cte_sql_from_file(tmp_path):
    sql_file = tmp_path / "q.sql"
    sql_file.write_text(
        "WITH t AS (SELECT department, MAX(salary) AS m FROM employees GROUP BY department)\n"
        "SELECT department, m FROM t ORDER BY m\n"
    )
    header, rows = query_ok(str(sql_file), data=CDATA)
    assert header == ["department", "m"]
    assert norm_rows(rows) == norm_rows([["Sales", "110000"], ["Engineering", "120000"]])


# ---------------------------------------------------------------- subqueries


def test_scalar_subquery_in_where_uncorrelated():
    header, rows = q(
        "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    )
    assert header == ["name"]
    assert rows == [["Alice"]]


def test_scalar_subquery_empty_result_is_null():
    header, rows = q(
        "SELECT name, (SELECT name FROM employees x WHERE x.id = e.manager_id) AS boss "
        "FROM employees e WHERE e.department = 'Sales' ORDER BY e.id"
    )
    assert header == ["name", "boss"]
    assert rows == [["Frank", "NULL"], ["Grace", "Frank"], ["Henry", "Frank"]]


def test_not_exists():
    header, rows = q(
        """SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name"""
    )
    assert header == ["name"]
    # David manages Eve; Charlie manages nobody
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_not_in_subquery():
    header, rows = q(
        """SELECT name FROM employees
WHERE id NOT IN (SELECT manager_id FROM employees WHERE manager_id IS NOT NULL)
ORDER BY name"""
    )
    # manager ids are {1, 2, 4, 6}; Charlie (3) is not a manager
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_scalar_subquery_in_having():
    header, rows = q(
        """SELECT department, COUNT(*) AS c FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"""
    )
    assert header == ["department", "c"]
    assert norm_rows(rows) == norm_rows([["Engineering", "5"]])


def test_derived_table_with_where_and_join():
    header, rows = q(
        """SELECT e.name, d.cnt
FROM employees e
JOIN (SELECT manager_id AS mid, COUNT(*) AS cnt FROM employees
      WHERE manager_id IS NOT NULL GROUP BY manager_id) d
  ON e.id = d.mid
WHERE d.cnt >= 2
ORDER BY e.name"""
    )
    assert header == ["name", "cnt"]
    assert norm_rows(rows) == norm_rows([["Alice", "2"], ["Frank", "2"]])


def test_derived_table_with_as_alias_and_qualified_columns():
    header, rows = q(
        """SELECT t.department, t.total FROM (
    SELECT department, SUM(salary) AS total FROM employees GROUP BY department
) AS t WHERE t.total > 300000"""
    )
    assert header == ["department", "total"]
    assert norm_rows(rows) == norm_rows([["Engineering", "470000"]])


def test_nested_derived_tables():
    header, rows = q(
        """SELECT COUNT(*) AS n FROM (
    SELECT name FROM (SELECT * FROM employees WHERE salary > 80000) a WHERE a.department = 'Engineering'
) b"""
    )
    assert norm_rows(rows) == norm_rows([["4"]])


def test_subquery_referencing_cte():
    header, rows = q(
        """WITH sales AS (SELECT * FROM employees WHERE department = 'Sales')
SELECT name, (SELECT COUNT(*) FROM sales) AS n FROM employees WHERE id IN (SELECT id FROM sales)
ORDER BY name"""
    )
    assert header == ["name", "n"]
    assert norm_rows(rows) == norm_rows([["Frank", "3"], ["Grace", "3"], ["Henry", "3"]])


def test_cte_body_with_window_function():
    header, rows = q(
        """WITH ranked AS (
    SELECT name, department, ROW_NUMBER() OVER (PARTITION BY department ORDER BY salary DESC) AS rn
    FROM employees
)
SELECT department, name FROM ranked WHERE rn = 1 ORDER BY department"""
    )
    assert rows == [["Engineering", "Alice"], ["Sales", "Frank"]]


# ---------------------------------------------------------------- FILTER aggregates


def test_count_star_filter():
    header, rows = q(
        """SELECT customer,
    COUNT(*) FILTER (WHERE status = 'active') AS active_cnt,
    COUNT(*) AS total
FROM orders GROUP BY customer ORDER BY customer"""
    )
    assert header == ["customer", "active_cnt", "total"]
    assert norm_rows(rows) == norm_rows(
        [["acme", "2", "3"], ["globex", "0", "2"], ["initech", "1", "1"]]
    )


def test_sum_filter_without_group_by():
    header, rows = q(
        """SELECT SUM(amount) FILTER (WHERE status = 'active') AS active_amt,
    SUM(amount) FILTER (WHERE status = 'cancelled') AS cancelled_amt
FROM orders"""
    )
    assert header == ["active_amt", "cancelled_amt"]
    assert norm_rows(rows) == norm_rows([["135", "150"]])


# ---------------------------------------------------------------- errors


def test_scalar_subquery_multiple_rows_is_subquery_error():
    _error("SELECT name, (SELECT name FROM employees) AS x FROM employees", 5)


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    _error("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)", 5)


def test_infinite_recursion_is_cte_error():
    _error(
        """WITH RECURSIVE r AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM r
)
SELECT COUNT(*) FROM r""",
        4,
    )


def test_cyclic_cte_reference_is_cte_error():
    _error(
        """WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a)
SELECT * FROM a""",
        4,
    )


def test_cte_missing_parentheses_is_cte_error():
    _error("WITH a AS SELECT * FROM employees SELECT * FROM a", 4)
