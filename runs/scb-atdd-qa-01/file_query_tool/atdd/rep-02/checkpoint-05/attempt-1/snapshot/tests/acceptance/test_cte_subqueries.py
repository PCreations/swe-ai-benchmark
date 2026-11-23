"""Acceptance tests for checkpoint: CTEs, recursive CTEs, subqueries, FILTER aggregates.

Note on spec examples 2 and 6: the published expected outputs are inconsistent
with the published data (Bob (id 2) manages David and David (id 4) manages
Eve, while Charlie (id 3) manages nobody).  The tests below assert the
SQL-correct results for those queries.
"""
from test_query_files import run, ok, assert_ordered, assert_unordered, HERE

CDATA = HERE / "cte_data"


def cok(sql):
    return ok(sql, data=CDATA)


def cerr(sql, code):
    res = run(sql, data=CDATA)
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}")
    assert res.stderr.strip() != ""
    return res


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_spec_basic_cte():
    sql = """WITH dept_totals AS (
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
    header, rows = cok(sql)
    assert header == ["department", "total_salary", "employee_count"]
    assert_ordered(rows, [("Engineering", 470000, 5), ("Sales", 255000, 3)])


def test_spec_multiple_ctes_with_in_subquery():
    sql = """WITH high_earners AS (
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
    header, rows = cok(sql)
    assert header == ["name", "department", "salary"]
    # Bob (id 2, salary 90000) manages David, so he qualifies too.
    assert_ordered(rows, [("Alice", "Engineering", 120000),
                          ("Frank", "Sales", 110000),
                          ("Bob", "Engineering", 90000)])


def test_spec_recursive_hierarchy():
    sql = """WITH RECURSIVE employee_hierarchy AS (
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
    header, rows = cok(sql)
    assert header == ["name", "level", "department", "salary"]
    assert_ordered(rows, [
        ("Alice", 0, "Engineering", 120000), ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000), ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000), ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000), ("Henry", 1, "Sales", 70000),
    ])


def test_spec_scalar_subqueries_in_select():
    sql = """SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC"""
    header, rows = cok(sql)
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert_ordered(rows, [
        ("Alice", 120000, 90625, 0), ("Frank", 110000, 90625, 1),
        ("Charlie", 95000, 90625, 2), ("Bob", 90000, 90625, 3),
        ("Eve", 85000, 90625, 4), ("David", 80000, 90625, 5),
        ("Grace", 75000, 90625, 6), ("Henry", 70000, 90625, 7),
    ])


def test_spec_correlated_subquery_in_select_and_where():
    sql = """SELECT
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
    header, rows = cok(sql)
    assert header == ["name", "salary", "department", "dept_avg"]
    assert_ordered(rows, [
        ("Alice", 120000, "Engineering", 94000),
        ("Charlie", 95000, "Engineering", 94000),
        ("Frank", 110000, "Sales", 85000),
    ])


def test_spec_exists_subquery():
    sql = """SELECT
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
    header, rows = cok(sql)
    assert header == ["name", "department", "salary"]
    # Managers are ids 1, 2, 4, 6 (Alice, Bob, David, Frank).
    assert_ordered(rows, [
        ("Alice", "Engineering", 120000), ("Bob", "Engineering", 90000),
        ("David", "Engineering", 80000), ("Frank", "Sales", 110000),
    ])


def test_spec_derived_table():
    sql = """SELECT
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
    header, rows = cok(sql)
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # Both ranges are 40000, so the order between them is unspecified.
    assert_unordered(rows, [("Engineering", 120000, 80000, 40000),
                            ("Sales", 110000, 70000, 40000)])


# --------------------------------------------------------------------------
# CTEs
# --------------------------------------------------------------------------

def test_cte_with_column_list():
    sql = ("WITH t(d, total) AS (SELECT department, SUM(salary) FROM employees "
           "GROUP BY department) SELECT d, total FROM t ORDER BY d")
    header, rows = cok(sql)
    assert header == ["d", "total"]
    assert_ordered(rows, [("Engineering", 470000), ("Sales", 255000)])


def test_cte_references_earlier_cte():
    sql = ("WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering'),\n"
           "rich AS (SELECT name, salary FROM eng WHERE salary >= 90000)\n"
           "SELECT name FROM rich ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Bob",), ("Charlie",)])


def test_cte_joined_with_base_table():
    sql = ("WITH dept_avg AS (SELECT department, AVG(salary) AS avg_sal FROM employees "
           "GROUP BY department)\n"
           "SELECT e.name FROM employees e JOIN dept_avg d ON e.department = d.department "
           "WHERE e.salary > d.avg_sal ORDER BY e.name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Charlie",), ("Frank",)])


def test_cte_self_join_used_twice():
    sql = ("WITH m AS (SELECT id, name, manager_id FROM employees)\n"
           "SELECT a.name, b.name AS boss FROM m a JOIN m b ON a.manager_id = b.id "
           "ORDER BY a.name")
    header, rows = cok(sql)
    assert header == ["name", "boss"]
    assert_ordered(rows, [("Bob", "Alice"), ("Charlie", "Alice"), ("David", "Bob"),
                          ("Eve", "David"), ("Grace", "Frank"), ("Henry", "Frank")])


def test_cte_lowercase_keywords():
    sql = ("with s as (select name, salary from employees where department = 'Sales') "
           "select name from s where salary > 72000 order by name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Frank",), ("Grace",)])


def test_cte_from_sql_file(tmp_path):
    q = tmp_path / "q.sql"
    q.write_text("WITH c AS (\n  SELECT department, COUNT(*) AS n\n  FROM employees\n"
                 "  GROUP BY department\n)\nSELECT department, n FROM c ORDER BY n\n")
    header, rows = cok(str(q))
    assert header == ["department", "n"]
    assert_ordered(rows, [("Sales", 3), ("Engineering", 5)])


def test_cte_with_window_function_in_main_query():
    sql = ("WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')\n"
           "SELECT name, RANK() OVER (ORDER BY salary DESC) AS r FROM s ORDER BY r")
    header, rows = cok(sql)
    assert header == ["name", "r"]
    assert_ordered(rows, [("Frank", 1), ("Grace", 2), ("Henry", 3)])


def test_cte_result_written_to_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    sql = ("WITH c AS (SELECT department, COUNT(*) AS n FROM employees GROUP BY department)\n"
           "SELECT department, n FROM c ORDER BY department")
    res = run(sql, data=CDATA, out=out)
    assert res.returncode == 0, res.stderr
    lines = out.read_text().strip().splitlines()
    assert lines == ["department,n", "Engineering,5", "Sales,3"]


# --------------------------------------------------------------------------
# Recursive CTEs
# --------------------------------------------------------------------------

def test_recursive_walk_up_management_chain():
    sql = ("WITH RECURSIVE chain AS (\n"
           "  SELECT id, name, manager_id, 1 AS depth FROM employees WHERE name = 'Eve'\n"
           "  UNION ALL\n"
           "  SELECT e.id, e.name, e.manager_id, c.depth + 1 FROM employees e "
           "JOIN chain c ON e.id = c.manager_id\n"
           ")\nSELECT name, depth FROM chain ORDER BY depth")
    header, rows = cok(sql)
    assert header == ["name", "depth"]
    assert_ordered(rows, [("Eve", 1), ("David", 2), ("Bob", 3), ("Alice", 4)])


def test_recursive_counter_terminates_via_where_and_aggregates():
    sql = ("WITH RECURSIVE nums AS (\n"
           "  SELECT id AS n FROM employees WHERE id = 1\n"
           "  UNION ALL\n"
           "  SELECT n + 1 FROM nums WHERE n < 10\n"
           ")\nSELECT COUNT(*) AS c, SUM(n) AS s FROM nums")
    header, rows = cok(sql)
    assert header == ["c", "s"]
    assert_ordered(rows, [(10, 55)])


def test_recursive_with_column_list():
    sql = ("WITH RECURSIVE nums(n) AS (\n"
           "  SELECT id FROM employees WHERE id = 1\n"
           "  UNION ALL\n"
           "  SELECT n + 1 FROM nums WHERE n < 5\n"
           ")\nSELECT n FROM nums ORDER BY n")
    header, rows = cok(sql)
    assert header == ["n"]
    assert_ordered(rows, [(1,), (2,), (3,), (4,), (5,)])


def test_recursive_union_distinct_terminates_on_cyclic_graph():
    sql = ("WITH RECURSIVE reach AS (\n"
           "  SELECT dst AS node FROM edges WHERE src = 1\n"
           "  UNION\n"
           "  SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node\n"
           ")\nSELECT node FROM reach ORDER BY node")
    header, rows = cok(sql)
    assert header == ["node"]
    assert_ordered(rows, [(1,), (2,), (3,), (4,)])


def test_recursive_subtree_aggregate():
    sql = ("WITH RECURSIVE sub AS (\n"
           "  SELECT id, salary FROM employees WHERE name = 'Bob'\n"
           "  UNION ALL\n"
           "  SELECT e.id, e.salary FROM employees e JOIN sub s ON e.manager_id = s.id\n"
           ")\nSELECT COUNT(*) AS n, SUM(salary) AS total FROM sub")
    header, rows = cok(sql)
    assert header == ["n", "total"]
    assert_ordered(rows, [(3, 255000)])


# --------------------------------------------------------------------------
# Subqueries
# --------------------------------------------------------------------------

def test_scalar_subquery_in_where():
    sql = "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",)])


def test_correlated_scalar_subquery_with_no_rows_yields_null():
    sql = ("SELECT name, (SELECT salary FROM employees e2 WHERE e2.id = e1.manager_id) "
           "AS boss_salary FROM employees e1 WHERE department = 'Sales' ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name", "boss_salary"]
    assert [r[0] for r in rows] == ["Frank", "Grace", "Henry"]
    assert rows[0][1] in ("", "NULL")
    assert_ordered([r[1:] for r in rows[1:]], [(110000,), (110000,)])


def test_scalar_subquery_in_having():
    sql = ("SELECT department, COUNT(*) AS c FROM employees GROUP BY department "
           "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)")
    header, rows = cok(sql)
    assert header == ["department", "c"]
    assert_ordered(rows, [("Engineering", 5)])


def test_nested_scalar_subqueries():
    sql = ("SELECT name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees "
           "WHERE department = (SELECT department FROM employees WHERE name = 'Frank')) "
           "ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Bob",), ("Charlie",), ("Frank",)])


def test_correlated_count_of_direct_reports():
    sql = ("SELECT name, (SELECT COUNT(*) FROM employees r WHERE r.manager_id = m.id) "
           "AS reports FROM employees m ORDER BY id")
    header, rows = cok(sql)
    assert header == ["name", "reports"]
    assert_ordered(rows, [("Alice", 2), ("Bob", 1), ("Charlie", 0), ("David", 1),
                          ("Eve", 0), ("Frank", 2), ("Grace", 0), ("Henry", 0)])


def test_not_exists_subquery():
    sql = ("SELECT name FROM employees e1 WHERE NOT EXISTS "
           "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Charlie",), ("Eve",), ("Grace",), ("Henry",)])


def test_exists_against_cte_with_correlation():
    sql = ("WITH active AS (SELECT * FROM orders WHERE status = 'active')\n"
           "SELECT name FROM employees e WHERE EXISTS "
           "(SELECT 1 FROM active a WHERE a.emp_id = e.id) ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Bob",), ("Charlie",), ("Grace",)])


def test_in_subquery_over_other_table():
    sql = ("SELECT name FROM employees WHERE id IN "
           "(SELECT emp_id FROM orders WHERE status = 'cancelled') ORDER BY name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Bob",), ("Grace",), ("Henry",)])


def test_not_in_subquery():
    sql = "SELECT name FROM employees WHERE id NOT IN (SELECT emp_id FROM orders) ORDER BY name"
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("David",), ("Eve",), ("Frank",)])


def test_derived_table_joined_with_base_table():
    sql = ("SELECT e.name, t.total FROM employees e JOIN "
           "(SELECT emp_id, SUM(amount) AS total FROM orders GROUP BY emp_id) t "
           "ON t.emp_id = e.id WHERE t.total > 100 ORDER BY t.total DESC")
    header, rows = cok(sql)
    assert header == ["name", "total"]
    assert_ordered(rows, [("Bob", 800), ("Charlie", 700), ("Grace", 300)])


def test_derived_table_with_as_alias():
    sql = "SELECT COUNT(*) AS n FROM (SELECT DISTINCT department FROM employees) AS d"
    header, rows = cok(sql)
    assert header == ["n"]
    assert_ordered(rows, [(2,)])


def test_derived_table_qualified_columns_and_filter():
    sql = ("SELECT x.name FROM (SELECT name, salary * 2 AS double_pay FROM employees) x "
           "WHERE x.double_pay >= 220000 ORDER BY x.name")
    header, rows = cok(sql)
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Frank",)])


# --------------------------------------------------------------------------
# FILTER aggregates
# --------------------------------------------------------------------------

def test_filter_aggregates_with_group_by():
    sql = ("SELECT department, COUNT(*) AS total,\n"
           "  COUNT(*) FILTER (WHERE salary >= 90000) AS high,\n"
           "  SUM(salary) FILTER (WHERE manager_id IS NOT NULL) AS non_root\n"
           "FROM employees GROUP BY department ORDER BY department")
    header, rows = cok(sql)
    assert header == ["department", "total", "high", "non_root"]
    assert_ordered(rows, [("Engineering", 5, 3, 350000), ("Sales", 3, 1, 145000)])


def test_filter_aggregates_without_group_by():
    sql = ("SELECT COUNT(*) FILTER (WHERE status = 'active') AS active,\n"
           "  SUM(amount) FILTER (WHERE status = 'cancelled') AS cancelled_amt\n"
           "FROM orders")
    header, rows = cok(sql)
    assert header == ["active", "cancelled_amt"]
    assert_ordered(rows, [(3, 450)])


def test_filter_count_with_no_matching_rows_is_zero():
    sql = ("SELECT status, COUNT(*) FILTER (WHERE amount > 600) AS big FROM orders "
           "GROUP BY status ORDER BY status")
    header, rows = cok(sql)
    assert header == ["status", "big"]
    assert_ordered(rows, [("active", 1), ("cancelled", 0)])


# --------------------------------------------------------------------------
# Errors: CTE_ERROR -> exit 4, SUBQUERY_ERROR -> exit 5
# --------------------------------------------------------------------------

def test_scalar_subquery_returning_multiple_rows_is_error():
    cerr("SELECT name, (SELECT salary FROM employees) AS s FROM employees", 5)


def test_scalar_subquery_multiple_rows_in_where_is_error():
    cerr("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees "
         "WHERE department = 'Sales')", 5)


def test_infinite_recursion_is_depth_exceeded_error():
    sql = ("WITH RECURSIVE n AS (\n"
           "  SELECT id AS x FROM employees WHERE id = 1\n"
           "  UNION ALL\n"
           "  SELECT x + 1 FROM n\n"
           ")\nSELECT COUNT(*) AS c FROM n")
    cerr(sql, 4)


def test_cte_body_without_parentheses_is_syntax_error():
    cerr("WITH t AS SELECT * FROM employees SELECT * FROM t", 4)


def test_cte_missing_as_is_syntax_error():
    cerr("WITH t (SELECT * FROM employees) SELECT * FROM t", 4)


def test_mutually_referencing_ctes_is_error():
    cerr("WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a", 4)


# --------------------------------------------------------------------------
# Additional coverage (implementation phase)
# --------------------------------------------------------------------------

def test_cte_may_shadow_base_table_name():
    sql = ("WITH employees AS (SELECT * FROM employees WHERE department = 'Sales')\n"
           "SELECT COUNT(*) AS c FROM employees")
    header, rows = cok(sql)
    assert header == ["c"]
    assert_ordered(rows, [(3,)])


def test_subquery_correlated_two_levels_up():
    sql = ("SELECT name FROM employees e WHERE EXISTS (SELECT 1 FROM orders o "
           "WHERE o.emp_id = e.id AND EXISTS (SELECT 1 FROM employees m "
           "WHERE m.id = e.manager_id AND m.salary > 100000)) ORDER BY name")
    header, rows = cok(sql)
    assert_ordered(rows, [("Bob",), ("Charlie",), ("Grace",), ("Henry",)])


def test_cte_over_window_function_result():
    sql = ("WITH r AS (SELECT department, salary, RANK() OVER "
           "(PARTITION BY department ORDER BY salary DESC) AS rk FROM employees)\n"
           "SELECT department, salary FROM r WHERE rk = 1 ORDER BY department")
    header, rows = cok(sql)
    assert_ordered(rows, [("Engineering", 120000), ("Sales", 110000)])


def test_unknown_table_inside_with_query_is_cte_error():
    cerr("WITH a AS (SELECT id FROM employees) SELECT * FROM nope", 4)


def test_cte_column_list_count_mismatch_is_cte_error():
    cerr("WITH t(a, b) AS (SELECT id FROM employees) SELECT * FROM t", 4)
