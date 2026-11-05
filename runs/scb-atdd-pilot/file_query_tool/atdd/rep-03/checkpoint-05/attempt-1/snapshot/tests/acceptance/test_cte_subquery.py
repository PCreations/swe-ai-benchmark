"""Acceptance tests for checkpoint 5: CTEs, subqueries and filtered aggregates.

Data under data/cte/:
  employees.csv - the employees table from the specification (empty manager_id = NULL)
  edges.csv     - small directed graph with a cycle 1->2->3->1 plus 3->4
  projects.csv  - pid,owner_id,status,budget (owners reference employees.id)
"""
import subprocess
import sys
from pathlib import Path

from test_query_files import SCRIPT, ROOT, parse_md, as_set

CTE = Path(__file__).resolve().parent / "data" / "cte"


def run(sql):
    cmd = [sys.executable, str(SCRIPT), "--data", str(CTE), "--sql", sql]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


def ok(sql):
    res = run(sql)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def fail(sql, code):
    res = run(sql)
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}")
    assert res.stderr.strip() != ""
    return res


def num(s):
    return float(s)


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_spec_example_basic_cte():
    header, rows = ok("""
        WITH dept_totals AS (
            SELECT department, SUM(salary) as total_salary, COUNT(*) as employee_count
            FROM employees
            GROUP BY department
        )
        SELECT department, total_salary, employee_count
        FROM dept_totals
        ORDER BY total_salary DESC
    """)
    assert header == ["department", "total_salary", "employee_count"]
    assert rows == [["Engineering", "470000", "5"], ["Sales", "255000", "3"]]


def test_spec_example_multiple_ctes_with_in_subquery():
    header, rows = ok("""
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
    assert header == ["name", "department", "salary"]
    assert rows == [["Alice", "Engineering", "120000"], ["Frank", "Sales", "110000"]]


def test_spec_example_recursive_cte():
    header, rows = ok("""
        WITH RECURSIVE employee_hierarchy AS (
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
        ORDER BY department, level, name
    """)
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


def test_spec_example_scalar_subqueries_in_select():
    header, rows = ok("""
        SELECT
            name,
            salary,
            (SELECT AVG(salary) FROM employees) as company_avg,
            (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
        FROM employees e1
        ORDER BY salary DESC
    """)
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    expected = [
        ("Alice", "120000", "0"), ("Frank", "110000", "1"), ("Charlie", "95000", "2"),
        ("Bob", "90000", "3"), ("Eve", "85000", "4"), ("David", "80000", "5"),
        ("Grace", "75000", "6"), ("Henry", "70000", "7"),
    ]
    assert [(r[0], r[1], r[3]) for r in rows] == expected
    assert all(num(r[2]) == 90625 for r in rows)


def test_spec_example_correlated_subquery():
    header, rows = ok("""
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
    assert [r[:3] for r in rows] == [
        ["Alice", "120000", "Engineering"],
        ["Charlie", "95000", "Engineering"],
        ["Frank", "110000", "Sales"],
    ]
    assert [num(r[3]) for r in rows] == [94000, 94000, 85000]


def test_spec_example_exists():
    header, rows = ok("""
        SELECT name, department, salary
        FROM employees e1
        WHERE EXISTS (
            SELECT 1
            FROM employees e2
            WHERE e2.manager_id = e1.id
        )
        ORDER BY department, name
    """)
    assert header == ["name", "department", "salary"]
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["Charlie", "Engineering", "95000"],
        ["Frank", "Sales", "110000"],
    ]


def test_spec_example_derived_table():
    header, rows = ok("""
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
    assert as_set(rows) == as_set([
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ])


# --------------------------------------------------------------------------
# CTEs
# --------------------------------------------------------------------------

def test_cte_with_column_list_renames_columns():
    header, rows = ok("""
        WITH d(dept, headcount) AS (
            SELECT department, COUNT(*) FROM employees GROUP BY department
        )
        SELECT dept, headcount FROM d ORDER BY dept
    """)
    assert header == ["dept", "headcount"]
    assert rows == [["Engineering", "5"], ["Sales", "3"]]


def test_cte_can_reference_earlier_cte():
    header, rows = ok("""
        WITH eng AS (SELECT id, name, salary FROM employees WHERE department = 'Engineering'),
             rich_eng AS (SELECT name FROM eng WHERE salary >= 90000)
        SELECT name FROM rich_eng ORDER BY name
    """)
    assert header == ["name"]
    assert rows == [["Alice"], ["Bob"], ["Charlie"]]


def test_cte_used_twice_in_self_join():
    header, rows = ok("""
        WITH s AS (SELECT id, name, manager_id FROM employees WHERE department = 'Sales')
        SELECT a.name, b.name AS boss
        FROM s a JOIN s b ON a.manager_id = b.id
        ORDER BY a.name
    """)
    assert header == ["name", "boss"]
    assert rows == [["Grace", "Frank"], ["Henry", "Frank"]]


def test_cte_name_shadows_table():
    header, rows = ok("""
        WITH employees AS (SELECT id, name FROM employees WHERE id <= 2)
        SELECT name FROM employees ORDER BY id
    """)
    assert header == ["name"]
    assert rows == [["Alice"], ["Bob"]]


def test_cte_joined_with_real_table():
    header, rows = ok("""
        WITH active AS (SELECT owner_id, budget FROM projects WHERE status = 'active')
        SELECT e.name, a.budget
        FROM employees e JOIN active a ON a.owner_id = e.id
        ORDER BY a.budget DESC
    """)
    assert header == ["name", "budget"]
    assert rows == [["Frank", "700"], ["Alice", "500"], ["Bob", "200"]]


def test_cte_case_insensitive_keywords():
    header, rows = ok(
        "with t as (select name from employees where salary > 100000) "
        "select name from t order by name"
    )
    assert rows == [["Alice"], ["Frank"]]


# --------------------------------------------------------------------------
# Recursive CTEs
# --------------------------------------------------------------------------

def test_recursive_counter_with_column_list():
    header, rows = ok("""
        WITH RECURSIVE n(x) AS (
            SELECT 1 FROM employees WHERE id = 1
            UNION ALL
            SELECT x + 1 FROM n WHERE x < 5
        )
        SELECT x FROM n ORDER BY x
    """)
    assert header == ["x"]
    assert rows == [["1"], ["2"], ["3"], ["4"], ["5"]]


def test_recursive_union_dedupes_and_terminates_on_cycle():
    header, rows = ok("""
        WITH RECURSIVE reach(node) AS (
            SELECT src FROM edges WHERE src = 1
            UNION
            SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
        )
        SELECT node FROM reach ORDER BY node
    """)
    assert header == ["node"]
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_recursive_cte_subtree_with_aggregate():
    header, rows = ok("""
        WITH RECURSIVE sub AS (
            SELECT id, salary FROM employees WHERE id = 2
            UNION ALL
            SELECT e.id, e.salary FROM employees e JOIN sub s ON e.manager_id = s.id
        )
        SELECT COUNT(*) AS n, SUM(salary) AS total FROM sub
    """)
    assert header == ["n", "total"]
    assert rows == [["3", "255000"]]


def test_recursive_infinite_is_depth_exceeded():
    fail("""
        WITH RECURSIVE r(x) AS (
            SELECT 1 FROM employees WHERE id = 1
            UNION ALL
            SELECT x + 1 FROM r
        )
        SELECT x FROM r
    """, 4)


# --------------------------------------------------------------------------
# Subqueries
# --------------------------------------------------------------------------

def test_scalar_subquery_in_where():
    header, rows = ok("""
        SELECT name FROM employees
        WHERE salary = (SELECT MAX(salary) FROM employees)
    """)
    assert rows == [["Alice"]]


def test_scalar_subquery_empty_result_is_null():
    header, rows = ok("""
        SELECT name, (SELECT name FROM employees x WHERE x.id = 999) AS missing
        FROM employees WHERE id = 1
    """)
    assert header == ["name", "missing"]
    assert rows == [["Alice", "NULL"]]


def test_scalar_subquery_in_having():
    header, rows = ok("""
        SELECT department, AVG(salary) AS avg_sal
        FROM employees
        GROUP BY department
        HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)
    """)
    assert [r[0] for r in rows] == ["Engineering"]
    assert num(rows[0][1]) == 94000


def test_not_exists():
    header, rows = ok("""
        SELECT name FROM employees e
        WHERE NOT EXISTS (SELECT 1 FROM projects p WHERE p.owner_id = e.id)
        ORDER BY name
    """)
    assert rows == [["Charlie"], ["David"], ["Eve"], ["Henry"]]


def test_not_in_subquery():
    header, rows = ok("""
        SELECT name FROM employees
        WHERE id NOT IN (SELECT owner_id FROM projects)
        ORDER BY name
    """)
    assert rows == [["Charlie"], ["David"], ["Eve"], ["Henry"]]


def test_in_subquery_with_where():
    header, rows = ok("""
        SELECT name FROM employees
        WHERE id IN (SELECT owner_id FROM projects WHERE status = 'done')
        ORDER BY name
    """)
    assert rows == [["Alice"], ["Grace"]]


def test_derived_table_filtered_in_outer_where():
    header, rows = ok("""
        SELECT d.owner_id, d.total
        FROM (SELECT owner_id, SUM(budget) AS total FROM projects GROUP BY owner_id) AS d
        WHERE d.total > 300
        ORDER BY d.owner_id
    """)
    assert header == ["owner_id", "total"]
    assert rows == [["1", "800"], ["6", "800"]]


def test_derived_table_joined_to_table():
    header, rows = ok("""
        SELECT e.name, p.cnt
        FROM employees e
        JOIN (SELECT owner_id, COUNT(*) AS cnt FROM projects GROUP BY owner_id) p
          ON p.owner_id = e.id
        ORDER BY e.name
    """)
    assert rows == [["Alice", "2"], ["Bob", "1"], ["Frank", "2"], ["Grace", "1"]]


def test_correlated_subquery_against_other_table():
    header, rows = ok("""
        SELECT name,
               (SELECT SUM(budget) FROM projects p WHERE p.owner_id = e.id) AS spend
        FROM employees e
        WHERE department = 'Sales'
        ORDER BY name
    """)
    assert rows == [["Frank", "800"], ["Grace", "50"], ["Henry", "NULL"]]


def test_subquery_inside_cte():
    header, rows = ok("""
        WITH top AS (
            SELECT name, salary FROM employees
            WHERE salary > (SELECT AVG(salary) FROM employees)
        )
        SELECT name FROM top ORDER BY salary DESC
    """)
    assert rows == [["Alice"], ["Frank"], ["Charlie"]]


# --------------------------------------------------------------------------
# Filtered aggregates
# --------------------------------------------------------------------------

def test_count_star_filter():
    header, rows = ok("""
        SELECT COUNT(*) AS total,
               COUNT(*) FILTER (WHERE status = 'active') AS active
        FROM projects
    """)
    assert header == ["total", "active"]
    assert rows == [["6", "3"]]


def test_sum_filter_with_group_by():
    header, rows = ok("""
        SELECT owner_id,
               SUM(budget) FILTER (WHERE status = 'active') AS active_budget,
               COUNT(*) FILTER (WHERE status <> 'active') AS other
        FROM projects
        GROUP BY owner_id
        ORDER BY owner_id
    """)
    assert header == ["owner_id", "active_budget", "other"]
    assert rows == [
        ["1", "500", "1"],
        ["2", "200", "0"],
        ["6", "700", "1"],
        ["7", "NULL", "1"],
    ]


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

def test_cte_missing_parentheses_is_cte_error():
    fail("WITH t AS SELECT name FROM employees SELECT * FROM t", 4)


def test_cte_missing_name_is_cte_error():
    fail("WITH AS (SELECT name FROM employees) SELECT name FROM employees", 4)


def test_cyclic_non_recursive_ctes_is_cte_error():
    fail("""
        WITH a AS (SELECT * FROM b),
             b AS (SELECT * FROM a)
        SELECT * FROM a
    """, 4)


def test_scalar_subquery_multiple_rows_is_subquery_error():
    fail("SELECT name, (SELECT salary FROM employees) AS s FROM employees", 5)


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    fail("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)", 5)
