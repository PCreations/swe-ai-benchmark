"""Acceptance tests for checkpoint 5: CTEs, recursive CTEs, subqueries and
filtered aggregates.

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query|file>
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data_cte"
TIMEOUT = 50

# employees.csv (empty manager_id = NULL):
#   1 Alice   -  Engineering 120000
#   2 Bob     1  Engineering  90000
#   3 Charlie 1  Engineering  95000
#   4 David   2  Engineering  80000
#   5 Eve     4  Engineering  85000
#   6 Frank   -  Sales       110000
#   7 Grace   6  Sales        75000
#   8 Henry   6  Sales        70000
# edges.csv: 1->2, 2->3, 3->1 (cycle), 3->4


def run(sql, data=DATA):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    cells = lambda l: [c.strip() for c in l[1:-1].split("|")]
    header = cells(lines[0])
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    v = str(v).strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return round(f, 6)


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=DATA):
    res = run(sql, data)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def assert_ordered(rows, expected):
    assert norm_rows(rows) == norm_rows(expected)


def assert_unordered(rows, expected):
    assert sorted(norm_rows(rows), key=repr) == sorted(norm_rows(expected), key=repr)


# ---------------------------------------------------------------- spec examples

def test_spec_example1_basic_cte():
    header, rows = query(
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
    assert_ordered(rows, [("Engineering", 470000, 5), ("Sales", 255000, 3)])


def test_spec_example2_multiple_ctes_with_in_subquery():
    header, rows = query(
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
    # The spec's printed result omits Bob, but with the spec's own data Bob
    # (salary 90000 > 85000) is the manager of David, so he must be included.
    assert_ordered(
        rows,
        [("Alice", "Engineering", 120000), ("Frank", "Sales", 110000), ("Bob", "Engineering", 90000)],
    )


def test_spec_example3_recursive_cte():
    header, rows = query(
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
    assert_ordered(
        rows,
        [
            ("Alice", 0, "Engineering", 120000),
            ("Bob", 1, "Engineering", 90000),
            ("Charlie", 1, "Engineering", 95000),
            ("David", 2, "Engineering", 80000),
            ("Eve", 3, "Engineering", 85000),
            ("Frank", 0, "Sales", 110000),
            ("Grace", 1, "Sales", 75000),
            ("Henry", 1, "Sales", 70000),
        ],
    )


def test_spec_example4_scalar_subqueries_in_select():
    header, rows = query(
        """SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC"""
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert_ordered(
        rows,
        [
            ("Alice", 120000, 90625, 0),
            ("Frank", 110000, 90625, 1),
            ("Charlie", 95000, 90625, 2),
            ("Bob", 90000, 90625, 3),
            ("Eve", 85000, 90625, 4),
            ("David", 80000, 90625, 5),
            ("Grace", 75000, 90625, 6),
            ("Henry", 70000, 90625, 7),
        ],
    )


def test_spec_example5_correlated_subquery():
    header, rows = query(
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
    assert_ordered(
        rows,
        [
            ("Alice", 120000, "Engineering", 94000),
            ("Charlie", 95000, "Engineering", 94000),
            ("Frank", 110000, "Sales", 85000),
        ],
    )


def test_spec_example6_exists():
    header, rows = query(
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
    # The spec's printed result lists Charlie, but in the spec's data nobody
    # reports to Charlie (id 3) while Eve reports to David (id 4); the managers
    # are therefore Alice, Bob, David and Frank (consistent with Example 3).
    assert_ordered(
        rows,
        [
            ("Alice", "Engineering", 120000),
            ("Bob", "Engineering", 90000),
            ("David", "Engineering", 80000),
            ("Frank", "Sales", 110000),
        ],
    )


def test_spec_example7_derived_table():
    header, rows = query(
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
    # both ranges are 40000, so row order between them is not asserted
    assert_unordered(
        rows,
        [("Engineering", 120000, 80000, 40000), ("Sales", 110000, 70000, 40000)],
    )


# ---------------------------------------------------------------- more CTE behavior

def test_cte_with_column_list_renames_columns():
    header, rows = query(
        """WITH t (dept, n) AS (
    SELECT department, COUNT(*) FROM employees GROUP BY department
)
SELECT dept, n FROM t ORDER BY dept"""
    )
    assert header == ["dept", "n"]
    assert_ordered(rows, [("Engineering", 5), ("Sales", 3)])


def test_cte_can_reference_earlier_cte():
    header, rows = query(
        """WITH eng AS (
    SELECT id, name, salary FROM employees WHERE department = 'Engineering'
),
rich_eng AS (
    SELECT name FROM eng WHERE salary >= 90000
)
SELECT name FROM rich_eng ORDER BY name"""
    )
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Bob",), ("Charlie",)])


def test_cte_joined_with_base_table():
    header, rows = query(
        """WITH dept_avg AS (
    SELECT department, AVG(salary) AS avg_sal FROM employees GROUP BY department
)
SELECT e.name, d.avg_sal
FROM employees e
JOIN dept_avg d ON e.department = d.department
WHERE e.salary < d.avg_sal
ORDER BY e.name"""
    )
    assert header == ["name", "avg_sal"]
    assert_ordered(
        rows,
        [("Bob", 94000), ("David", 94000), ("Eve", 94000), ("Grace", 85000), ("Henry", 85000)],
    )


def test_cte_referenced_twice_in_self_join():
    header, rows = query(
        """WITH s AS (SELECT id, name, manager_id FROM employees WHERE department = 'Sales')
SELECT a.name AS emp, b.name AS boss
FROM s a JOIN s b ON a.manager_id = b.id
ORDER BY emp"""
    )
    assert header == ["emp", "boss"]
    assert_ordered(rows, [("Grace", "Frank"), ("Henry", "Frank")])


def test_recursive_cte_counter():
    header, rows = query(
        """WITH RECURSIVE nums AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 5
)
SELECT n FROM nums ORDER BY n"""
    )
    assert header == ["n"]
    assert_ordered(rows, [(1,), (2,), (3,), (4,), (5,)])


def test_recursive_cte_union_distinct_terminates_on_cycle():
    header, rows = query(
        """WITH RECURSIVE reach AS (
    SELECT dst AS node FROM edges WHERE src = 1
    UNION
    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
)
SELECT node FROM reach ORDER BY node"""
    )
    assert header == ["node"]
    assert_ordered(rows, [(1,), (2,), (3,), (4,)])


def test_recursive_cte_with_column_list():
    header, rows = query(
        """WITH RECURSIVE chain (emp_id, depth) AS (
    SELECT id, 0 FROM employees WHERE name = 'Eve'
    UNION ALL
    SELECT e.manager_id, c.depth + 1
    FROM chain c JOIN employees e ON e.id = c.emp_id
    WHERE e.manager_id IS NOT NULL
)
SELECT emp_id, depth FROM chain ORDER BY depth"""
    )
    assert header == ["emp_id", "depth"]
    assert_ordered(rows, [(5, 0), (4, 1), (2, 2), (1, 3)])


# ---------------------------------------------------------------- subqueries

def test_not_exists_subquery():
    header, rows = query(
        """SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name"""
    )
    assert header == ["name"]
    assert_ordered(rows, [("Charlie",), ("Eve",), ("Grace",), ("Henry",)])


def test_uncorrelated_exists_true_and_false():
    _, rows = query(
        """SELECT name FROM employees
WHERE EXISTS (SELECT 1 FROM employees WHERE salary > 100000)
ORDER BY id LIMIT 2"""
    )
    assert_ordered(rows, [("Alice",), ("Bob",)])
    header, rows = query(
        """SELECT name FROM employees
WHERE EXISTS (SELECT 1 FROM employees WHERE salary > 1000000)"""
    )
    assert header == ["name"]
    assert rows == []


def test_scalar_subquery_in_where():
    header, rows = query(
        """SELECT name FROM employees
WHERE salary = (SELECT MAX(salary) FROM employees)"""
    )
    assert header == ["name"]
    assert_ordered(rows, [("Alice",)])


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = query(
        """SELECT name, (SELECT salary FROM employees e2 WHERE e2.id = e1.manager_id) AS boss_salary
FROM employees e1
WHERE department = 'Sales'
ORDER BY name"""
    )
    assert header == ["name", "boss_salary"]
    assert_ordered(rows, [("Frank", "NULL"), ("Grace", 110000), ("Henry", 110000)])


def test_scalar_subquery_in_having():
    header, rows = query(
        """SELECT department, AVG(salary) AS avg_sal
FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"""
    )
    assert header == ["department", "avg_sal"]
    assert_ordered(rows, [("Engineering", 94000)])


def test_in_subquery_and_not_in_subquery():
    _, rows = query(
        """SELECT name FROM employees
WHERE id IN (SELECT manager_id FROM employees WHERE department = 'Engineering')
ORDER BY name"""
    )
    assert_ordered(rows, [("Alice",), ("Bob",), ("David",)])
    _, rows = query(
        """SELECT name FROM employees
WHERE id NOT IN (SELECT manager_id FROM employees WHERE manager_id IS NOT NULL)
ORDER BY name"""
    )
    assert_ordered(rows, [("Charlie",), ("Eve",), ("Grace",), ("Henry",)])


def test_derived_table_with_where_on_outer_query():
    header, rows = query(
        """SELECT t.name, t.salary
FROM (SELECT name, salary, department FROM employees WHERE department = 'Engineering') AS t
WHERE t.salary > 85000
ORDER BY t.salary"""
    )
    assert header == ["name", "salary"]
    assert_ordered(rows, [("Bob", 90000), ("Charlie", 95000), ("Alice", 120000)])


def test_derived_table_joined_with_table():
    header, rows = query(
        """SELECT e.name, m.cnt
FROM employees e
JOIN (SELECT manager_id, COUNT(*) AS cnt FROM employees GROUP BY manager_id) m
  ON m.manager_id = e.id
ORDER BY e.name"""
    )
    assert header == ["name", "cnt"]
    assert_ordered(
        rows,
        [("Alice", 2), ("Bob", 1), ("David", 1), ("Frank", 2)],
    )


def test_subquery_over_cte_in_main_query():
    header, rows = query(
        """WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering')
SELECT name FROM eng
WHERE salary > (SELECT AVG(salary) FROM eng)
ORDER BY name"""
    )
    assert header == ["name"]
    assert_ordered(rows, [("Alice",), ("Charlie",)])


# ---------------------------------------------------------------- filtered aggregates

def test_filtered_aggregates_grouped():
    header, rows = query(
        """SELECT department,
       COUNT(*) AS total,
       COUNT(*) FILTER (WHERE salary >= 90000) AS high,
       SUM(salary) FILTER (WHERE manager_id IS NOT NULL) AS reports_salary
FROM employees
GROUP BY department
ORDER BY department"""
    )
    assert header == ["department", "total", "high", "reports_salary"]
    assert_ordered(
        rows,
        [("Engineering", 5, 3, 350000), ("Sales", 3, 1, 145000)],
    )


def test_filtered_aggregate_without_group_by():
    header, rows = query(
        """SELECT COUNT(*) FILTER (WHERE department = 'Sales') AS sales_n,
       MAX(salary) FILTER (WHERE department = 'Sales') AS sales_max,
       AVG(salary) FILTER (WHERE department = 'Engineering') AS eng_avg
FROM employees"""
    )
    assert header == ["sales_n", "sales_max", "eng_avg"]
    assert_ordered(rows, [(3, 110000, 94000)])


def test_filtered_count_matching_nothing_is_zero():
    _, rows = query(
        """SELECT COUNT(*) FILTER (WHERE salary > 1000000) AS n FROM employees"""
    )
    assert_ordered(rows, [(0,)])


# ---------------------------------------------------------------- errors

def test_scalar_subquery_multiple_rows_is_subquery_error():
    res = run("SELECT name, (SELECT salary FROM employees) AS s FROM employees")
    assert res.returncode == 5, f"stdout:{res.stdout}\nstderr:{res.stderr}"
    assert "SCALAR_SUBQUERY_MULTIPLE_ROWS" in res.stderr


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    res = run(
        "SELECT name FROM employees WHERE salary > (SELECT salary FROM employees WHERE department = 'Sales')"
    )
    assert res.returncode == 5, f"stdout:{res.stdout}\nstderr:{res.stderr}"


@pytest.mark.parametrize(
    "sql",
    [
        "WITH t SELECT * FROM employees",
        "WITH t AS SELECT * FROM employees SELECT * FROM t",
        "WITH t AS (SELECT * FROM employees)",
    ],
)
def test_invalid_cte_syntax_is_cte_error(sql):
    res = run(sql)
    assert res.returncode == 4, f"stdout:{res.stdout}\nstderr:{res.stderr}"


def test_unbounded_recursion_is_recursive_depth_exceeded():
    res = run(
        """WITH RECURSIVE nums AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums
)
SELECT n FROM nums"""
    )
    assert res.returncode == 4, f"stdout:{res.stdout[:500]}\nstderr:{res.stderr}"
    assert "RECURSIVE_DEPTH_EXCEEDED" in res.stderr


# ---------------------------------------------------------------- added in implementation phase

def test_forward_reference_to_later_cte_is_cte_not_found():
    res = run(
        "WITH a AS (SELECT * FROM b), b AS (SELECT id FROM employees) SELECT * FROM a"
    )
    assert res.returncode == 4, f"stdout:{res.stdout}\nstderr:{res.stderr}"
    assert "CTE_NOT_FOUND" in res.stderr


def test_mutually_referencing_ctes_is_cyclic_reference():
    res = run("WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a")
    assert res.returncode == 4, f"stdout:{res.stdout}\nstderr:{res.stderr}"
    assert "CYCLIC_REFERENCE" in res.stderr


def test_unresolvable_reference_in_subquery_is_subquery_error():
    res = run(
        "SELECT name FROM employees e1 WHERE EXISTS "
        "(SELECT 1 FROM employees e2 WHERE e2.id = zz.manager_id)"
    )
    assert res.returncode == 5, f"stdout:{res.stdout}\nstderr:{res.stderr}"


def test_correlated_reference_two_levels_deep_and_inside_subquery_cte():
    header, rows = query(
        """SELECT name,
       (WITH t AS (SELECT * FROM employees e2 WHERE e2.manager_id = e1.id)
        SELECT COUNT(*) FROM t) AS reports,
       (SELECT COUNT(*) FROM employees e2
        WHERE e2.manager_id = e1.id
          AND EXISTS (SELECT 1 FROM employees e3 WHERE e3.manager_id = e2.id)) AS mgr_reports
FROM employees e1
WHERE id <= 3
ORDER BY id"""
    )
    assert header == ["name", "reports", "mgr_reports"]
    assert_ordered(rows, [("Alice", 2, 1), ("Bob", 1, 1), ("Charlie", 0, 0)])


def test_top_level_union_with_order_by():
    header, rows = query(
        """SELECT name FROM employees WHERE id = 1
UNION
SELECT name FROM employees WHERE id <= 2
ORDER BY name DESC"""
    )
    assert header == ["name"]
    assert_ordered(rows, [("Bob",), ("Alice",)])
