"""Acceptance tests for CTEs, recursive CTEs, subqueries and filtered
aggregates (checkpoint 5).

Data: cte_data/employees.csv (the spec's hierarchical organization data;
NULL manager_id is stored as an empty CSV field).
"""
import pytest

from conftest import HERE, check, parse_csv_file, assert_rows, run_query

EMP = HERE / "cte_data"


def _sql(tmp_path, query):
    p = tmp_path / "q.sql"
    p.write_text(query, encoding="utf-8")
    return p


def q(tmp_path, query, **kw):
    return run_query(_sql(tmp_path, query), data=EMP, **kw)


def _assert_error(res, code=None, group=None):
    assert res.returncode != 0, (
        f"expected failure, got exit 0\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert "|" not in res.stdout, f"no table expected on error:\n{res.stdout}"
    if code is not None:
        assert res.returncode == code, (res.returncode, res.stderr)
    if group is not None:
        assert group in res.stderr, res.stderr


# ---------------------------------------------------------------- spec examples

def test_example1_basic_cte(tmp_path):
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
    check(
        q(tmp_path, sql),
        ["department", "total_salary", "employee_count"],
        [["Engineering", "470000", "5"], ["Sales", "255000", "3"]],
        ordered=True,
    )


def test_example2_multiple_ctes_and_in_subquery(tmp_path):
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
    # The spec's printed result omits Bob, but with the spec's own data Bob
    # (salary 90000 > 85000) manages David (see Example 3's hierarchy), so
    # standard SQL semantics include him.
    check(
        q(tmp_path, sql),
        ["name", "department", "salary"],
        [["Alice", "Engineering", "120000"], ["Frank", "Sales", "110000"],
         ["Bob", "Engineering", "90000"]],
        ordered=True,
    )


EXAMPLE3 = """WITH RECURSIVE employee_hierarchy AS (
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

EXAMPLE3_ROWS = [
    ["Alice", "0", "Engineering", "120000"],
    ["Bob", "1", "Engineering", "90000"],
    ["Charlie", "1", "Engineering", "95000"],
    ["David", "2", "Engineering", "80000"],
    ["Eve", "3", "Engineering", "85000"],
    ["Frank", "0", "Sales", "110000"],
    ["Grace", "1", "Sales", "75000"],
    ["Henry", "1", "Sales", "70000"],
]


def test_example3_recursive_cte(tmp_path):
    check(q(tmp_path, EXAMPLE3), ["name", "level", "department", "salary"],
          EXAMPLE3_ROWS, ordered=True)


def test_example4_scalar_subqueries_in_select(tmp_path):
    sql = """SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC"""
    names = ["Alice", "Frank", "Charlie", "Bob", "Eve", "David", "Grace", "Henry"]
    sals = ["120000", "110000", "95000", "90000", "85000", "80000", "75000", "70000"]
    rows = [[n, s, "90625", str(i)] for i, (n, s) in enumerate(zip(names, sals))]
    check(q(tmp_path, sql), ["name", "salary", "company_avg", "people_earning_more"],
          rows, ordered=True)


def test_example5_correlated_subquery_select_and_where(tmp_path):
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
    check(
        q(tmp_path, sql),
        ["name", "salary", "department", "dept_avg"],
        [
            ["Alice", "120000", "Engineering", "94000.0"],
            ["Charlie", "95000", "Engineering", "94000.0"],
            ["Frank", "110000", "Sales", "85000.0"],
        ],
        ordered=True,
    )


def test_example6_exists(tmp_path):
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
    check(
        q(tmp_path, sql),
        ["name", "department", "salary"],
        [
            ["Alice", "Engineering", "120000"],
            ["Bob", "Engineering", "90000"],
            ["David", "Engineering", "80000"],
            ["Frank", "Sales", "110000"],
        ],
        ordered=True,
    )


def test_example7_derived_table(tmp_path):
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
    # Both ranges are 40000, so the relative order is a tie.
    check(
        q(tmp_path, sql),
        ["dept_name", "max_salary", "min_salary", "salary_range"],
        [["Engineering", "120000", "80000", "40000"], ["Sales", "110000", "70000", "40000"]],
    )


# ---------------------------------------------------------------- CTEs

def test_cte_with_column_list(tmp_path):
    sql = """WITH d (dept, total) AS (
    SELECT department, SUM(salary) FROM employees GROUP BY department
)
SELECT dept, total FROM d ORDER BY dept"""
    check(q(tmp_path, sql), ["dept", "total"],
          [["Engineering", "470000"], ["Sales", "255000"]], ordered=True)


def test_cte_references_earlier_cte(tmp_path):
    sql = """WITH eng AS (
    SELECT id, name, salary FROM employees WHERE department = 'Engineering'
), rich_eng AS (
    SELECT name FROM eng WHERE salary >= 90000
)
SELECT name FROM rich_eng ORDER BY name"""
    check(q(tmp_path, sql), ["name"], [["Alice"], ["Bob"], ["Charlie"]], ordered=True)


def test_cte_joined_with_base_table(tmp_path):
    sql = """WITH dept_avg AS (
    SELECT department, AVG(salary) AS avg_sal FROM employees GROUP BY department
)
SELECT e.name, d.avg_sal
FROM employees e JOIN dept_avg d ON e.department = d.department
WHERE e.salary < d.avg_sal
ORDER BY e.name"""
    check(
        q(tmp_path, sql),
        ["name", "avg_sal"],
        [["Bob", "94000"], ["David", "94000"], ["Eve", "94000"],
         ["Grace", "85000"], ["Henry", "85000"]],
        ordered=True,
    )


def test_cte_referenced_twice_self_join(tmp_path):
    sql = """WITH s AS (SELECT id, name, manager_id FROM employees WHERE department = 'Sales')
SELECT a.name AS emp, b.name AS boss
FROM s a JOIN s b ON a.manager_id = b.id
ORDER BY emp"""
    check(q(tmp_path, sql), ["emp", "boss"],
          [["Grace", "Frank"], ["Henry", "Frank"]], ordered=True)


def test_cte_shadows_base_table(tmp_path):
    sql = """WITH employees AS (SELECT name FROM employees WHERE department = 'Sales')
SELECT COUNT(*) AS n FROM employees"""
    check(q(tmp_path, sql), ["n"], [["3"]])


def test_cte_lowercase_keywords(tmp_path):
    sql = """with t as (select name, salary from employees where salary > 100000)
select name from t order by name"""
    check(q(tmp_path, sql), ["name"], [["Alice"], ["Frank"]], ordered=True)


def test_cte_with_window_function_and_limit(tmp_path):
    sql = """WITH ranked AS (
    SELECT name, department,
           ROW_NUMBER() OVER (PARTITION BY department ORDER BY salary DESC) AS rn
    FROM employees
)
SELECT department, name FROM ranked WHERE rn = 1 ORDER BY department"""
    check(q(tmp_path, sql), ["department", "name"],
          [["Engineering", "Alice"], ["Sales", "Frank"]], ordered=True)


def test_cte_result_written_to_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    sql = """WITH t AS (SELECT department, COUNT(*) AS c FROM employees GROUP BY department)
SELECT department, c FROM t ORDER BY department"""
    expected = [["Engineering", "5"], ["Sales", "3"]]
    check(q(tmp_path, sql, out=out), ["department", "c"], expected, ordered=True)
    header, rows = parse_csv_file(out)
    assert header == ["department", "c"]
    assert_rows(rows, expected, ordered=True)


def test_cte_inline_sql_string():
    sql = "WITH t AS (SELECT name FROM employees WHERE id = 3) SELECT name FROM t"
    check(run_query(sql, data=EMP), ["name"], [["Charlie"]])


# ---------------------------------------------------------------- recursive CTEs

def test_recursive_counter(tmp_path):
    sql = """WITH RECURSIVE nums AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 5
)
SELECT n FROM nums ORDER BY n"""
    check(q(tmp_path, sql), ["n"], [["1"], ["2"], ["3"], ["4"], ["5"]], ordered=True)


def test_recursive_with_column_list(tmp_path):
    sql = """WITH RECURSIVE chain (eid, depth) AS (
    SELECT id, 0 FROM employees WHERE name = 'Eve'
    UNION ALL
    SELECT e.manager_id, c.depth + 1
    FROM chain c JOIN employees e ON e.id = c.eid
    WHERE e.manager_id IS NOT NULL
)
SELECT eid, depth FROM chain ORDER BY depth"""
    # Eve(5) -> David(4) -> Bob(2) -> Alice(1)
    check(q(tmp_path, sql), ["eid", "depth"],
          [["5", "0"], ["4", "1"], ["2", "2"], ["1", "3"]], ordered=True)


def test_recursive_union_distinct_terminates_on_no_new_rows(tmp_path):
    sql = """WITH RECURSIVE r AS (
    SELECT department FROM employees WHERE id = 1
    UNION
    SELECT department FROM r
)
SELECT department FROM r"""
    check(q(tmp_path, sql, timeout=50), ["department"], [["Engineering"]])


def test_recursive_subtree_aggregate(tmp_path):
    sql = """WITH RECURSIVE sub AS (
    SELECT id, salary FROM employees WHERE name = 'Bob'
    UNION ALL
    SELECT e.id, e.salary FROM employees e JOIN sub s ON e.manager_id = s.id
)
SELECT COUNT(*) AS n, SUM(salary) AS total FROM sub"""
    # Bob, David, Eve
    check(q(tmp_path, sql), ["n", "total"], [["3", "255000"]])


def test_recursive_cte_followed_by_plain_cte(tmp_path):
    sql = """WITH RECURSIVE h AS (
    SELECT id, 0 AS lvl FROM employees WHERE manager_id IS NULL
    UNION ALL
    SELECT e.id, h.lvl + 1 FROM employees e JOIN h ON e.manager_id = h.id
), per_level AS (
    SELECT lvl, COUNT(*) AS c FROM h GROUP BY lvl
)
SELECT lvl, c FROM per_level ORDER BY lvl"""
    check(q(tmp_path, sql), ["lvl", "c"],
          [["0", "2"], ["1", "4"], ["2", "1"], ["3", "1"]], ordered=True)


# ---------------------------------------------------------------- subqueries

def test_scalar_subquery_in_where_uncorrelated(tmp_path):
    sql = """SELECT name FROM employees
WHERE salary = (SELECT MAX(salary) FROM employees)"""
    check(q(tmp_path, sql), ["name"], [["Alice"]])


def test_scalar_subquery_in_having(tmp_path):
    sql = """SELECT department, COUNT(*) AS c FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"""
    check(q(tmp_path, sql), ["department", "c"], [["Engineering", "5"]])


def test_scalar_subquery_no_rows_yields_null(tmp_path):
    sql = """SELECT e1.name,
       (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS manager
FROM employees e1
WHERE e1.department = 'Sales'
ORDER BY e1.id"""
    check(q(tmp_path, sql), ["name", "manager"],
          [["Frank", "NULL"], ["Grace", "Frank"], ["Henry", "Frank"]], ordered=True)


def test_scalar_subquery_in_arithmetic(tmp_path):
    sql = """SELECT name, salary - (SELECT MIN(salary) FROM employees) AS above_min
FROM employees WHERE department = 'Sales' ORDER BY name"""
    check(q(tmp_path, sql), ["name", "above_min"],
          [["Frank", "40000"], ["Grace", "5000"], ["Henry", "0"]], ordered=True)


def test_not_exists(tmp_path):
    sql = """SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name"""
    check(q(tmp_path, sql), ["name"],
          [["Charlie"], ["Eve"], ["Grace"], ["Henry"]], ordered=True)


def test_exists_uncorrelated(tmp_path):
    sql = """SELECT COUNT(*) AS n FROM employees
WHERE EXISTS (SELECT 1 FROM employees WHERE salary > 1000000)"""
    check(q(tmp_path, sql), ["n"], [["0"]])


def test_exists_combined_with_and(tmp_path):
    sql = """SELECT name FROM employees e1
WHERE e1.department = 'Engineering'
  AND EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id AND e2.salary > 82000)
ORDER BY name"""
    # Alice manages Bob/Charlie, Bob manages David (80000), David manages Eve (85000)
    check(q(tmp_path, sql), ["name"], [["Alice"], ["David"]], ordered=True)


def test_in_subquery_uncorrelated(tmp_path):
    sql = """SELECT name FROM employees
WHERE manager_id IN (SELECT id FROM employees WHERE department = 'Sales')
ORDER BY name"""
    check(q(tmp_path, sql), ["name"], [["Grace"], ["Henry"]], ordered=True)


def test_not_in_subquery(tmp_path):
    sql = """SELECT name FROM employees
WHERE id NOT IN (SELECT manager_id FROM employees WHERE manager_id IS NOT NULL)
ORDER BY name"""
    check(q(tmp_path, sql), ["name"],
          [["Charlie"], ["Eve"], ["Grace"], ["Henry"]], ordered=True)


def test_correlated_in_subquery(tmp_path):
    sql = """SELECT e1.name FROM employees e1
WHERE e1.salary IN (SELECT MAX(e2.salary) FROM employees e2
                    WHERE e2.department = e1.department)
ORDER BY e1.name"""
    check(q(tmp_path, sql), ["name"], [["Alice"], ["Frank"]], ordered=True)


def test_derived_table_with_where_and_join(tmp_path):
    sql = """SELECT e.name, d.cnt
FROM employees e
JOIN (SELECT manager_id, COUNT(*) AS cnt FROM employees
      WHERE manager_id IS NOT NULL GROUP BY manager_id) AS d
  ON d.manager_id = e.id
WHERE d.cnt > 1
ORDER BY e.name"""
    check(q(tmp_path, sql), ["name", "cnt"], [["Alice", "2"], ["Frank", "2"]], ordered=True)


def test_nested_derived_tables(tmp_path):
    sql = """SELECT COUNT(*) AS n FROM (
    SELECT name FROM (SELECT name, salary FROM employees WHERE salary > 80000) a
    WHERE salary < 100000
) b"""
    check(q(tmp_path, sql), ["n"], [["3"]])


def test_derived_table_select_star(tmp_path):
    sql = """SELECT * FROM (SELECT name, department FROM employees WHERE id <= 2) t
ORDER BY name"""
    check(q(tmp_path, sql), ["name", "department"],
          [["Alice", "Engineering"], ["Bob", "Engineering"]], ordered=True)


def test_subquery_referencing_cte(tmp_path):
    sql = """WITH sales AS (SELECT * FROM employees WHERE department = 'Sales')
SELECT name FROM employees
WHERE salary > (SELECT MAX(salary) FROM sales)
ORDER BY name"""
    check(q(tmp_path, sql), ["name"], [["Alice"]])


# ---------------------------------------------------------------- FILTER

def test_filtered_aggregates_grouped(tmp_path):
    sql = """SELECT department,
       COUNT(*) FILTER (WHERE salary > 85000) AS high,
       SUM(salary) FILTER (WHERE manager_id IS NULL) AS head_salary,
       COUNT(*) AS total
FROM employees
GROUP BY department
ORDER BY department"""
    check(q(tmp_path, sql), ["department", "high", "head_salary", "total"],
          [["Engineering", "3", "120000", "5"], ["Sales", "1", "110000", "3"]],
          ordered=True)


def test_filtered_aggregates_ungrouped(tmp_path):
    sql = """SELECT COUNT(*) FILTER (WHERE department = 'Sales') AS sales_n,
       MAX(salary) FILTER (WHERE department = 'Sales') AS sales_max,
       MIN(salary) FILTER (WHERE department = 'Engineering') AS eng_min,
       COUNT(*) AS n
FROM employees"""
    check(q(tmp_path, sql), ["sales_n", "sales_max", "eng_min", "n"],
          [["3", "110000", "80000", "8"]])


def test_filtered_aggregate_matching_no_rows(tmp_path):
    sql = """SELECT COUNT(*) FILTER (WHERE salary > 1000000) AS c,
       SUM(salary) FILTER (WHERE salary > 1000000) AS s
FROM employees"""
    check(q(tmp_path, sql), ["c", "s"], [["0", "NULL"]])


def test_filtered_avg_lowercase(tmp_path):
    sql = """select avg(salary) filter (where department = 'Sales') as a from employees"""
    check(q(tmp_path, sql), ["a"], [["85000"]])


# ---------------------------------------------------------------- errors

def test_scalar_subquery_multiple_rows_is_subquery_error(tmp_path):
    sql = "SELECT name, (SELECT id FROM employees) AS x FROM employees"
    _assert_error(q(tmp_path, sql), code=5, group="SUBQUERY_ERROR")


def test_scalar_subquery_multiple_rows_in_where(tmp_path):
    sql = "SELECT name FROM employees WHERE salary > (SELECT salary FROM employees)"
    _assert_error(q(tmp_path, sql), code=5, group="SUBQUERY_ERROR")


def test_scalar_subquery_multiple_rows_message(tmp_path):
    sql = "SELECT (SELECT name FROM employees WHERE department = 'Sales') AS x FROM employees"
    res = q(tmp_path, sql)
    _assert_error(res, code=5)
    assert "SCALAR_SUBQUERY_MULTIPLE_ROWS" in res.stderr, res.stderr


@pytest.mark.parametrize("sql", [
    "WITH t AS SELECT name FROM employees SELECT * FROM t",
    "WITH t (SELECT name FROM employees) SELECT * FROM t",
    "WITH t AS (SELECT name FROM employees) , SELECT * FROM t",
    "WITH AS (SELECT name FROM employees) SELECT * FROM t",
])
def test_invalid_cte_syntax(tmp_path, sql):
    _assert_error(q(tmp_path, sql), code=4, group="CTE_ERROR")


def test_invalid_cte_syntax_message(tmp_path):
    res = q(tmp_path, "WITH t AS SELECT name FROM employees SELECT * FROM t")
    _assert_error(res, code=4)
    assert "INVALID_CTE_SYNTAX" in res.stderr, res.stderr


def test_recursive_depth_exceeded(tmp_path):
    sql = """WITH RECURSIVE r AS (
    SELECT 1 AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM r
)
SELECT n FROM r"""
    res = q(tmp_path, sql, timeout=50)
    _assert_error(res, code=4, group="CTE_ERROR")
    assert "RECURSIVE_DEPTH_EXCEEDED" in res.stderr, res.stderr


def test_mutually_referencing_ctes_are_cte_error(tmp_path):
    sql = """WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a)
SELECT * FROM a"""
    _assert_error(q(tmp_path, sql, timeout=50), code=4, group="CTE_ERROR")


def test_derived_table_internal_alias_not_visible_outside(tmp_path):
    sql = "SELECT x.name FROM (SELECT x.name FROM employees x) d"
    _assert_error(q(tmp_path, sql))


# ---------------------------------------------------------------- additional (implementation phase)

def test_arithmetic_precedence_and_select_without_from(tmp_path):
    check(q(tmp_path, "SELECT 1 + 2 * 3 AS x, (1 + 2) * 3 AS y, 6 / 3 AS z"),
          ["x", "y", "z"], [["7", "9", "2"]])


def test_derived_table_inside_subquery_sees_outer_query(tmp_path):
    sql = """SELECT name FROM employees e1
WHERE EXISTS (SELECT 1 FROM (SELECT * FROM employees e2 WHERE e2.manager_id = e1.id) d)
ORDER BY name"""
    check(q(tmp_path, sql), ["name"],
          [["Alice"], ["Bob"], ["David"], ["Frank"]], ordered=True)


def test_derived_table_referencing_sibling_from_item_is_subquery_error(tmp_path):
    sql = """SELECT e1.name FROM employees e1
JOIN (SELECT * FROM employees e2 WHERE e2.id = e1.manager_id) d ON d.id = e1.id"""
    _assert_error(q(tmp_path, sql), code=5, group="SUBQUERY_ERROR")


def test_scalar_subquery_with_two_columns_is_subquery_error(tmp_path):
    sql = "SELECT (SELECT id, name FROM employees WHERE id = 1) AS x FROM employees"
    _assert_error(q(tmp_path, sql), code=5, group="SUBQUERY_ERROR")


def test_self_referencing_cte_without_recursive_is_cte_error(tmp_path):
    sql = "WITH a AS (SELECT * FROM a) SELECT * FROM a"
    _assert_error(q(tmp_path, sql), code=4, group="CTE_ERROR")


def test_cte_column_list_count_mismatch_is_cte_error(tmp_path):
    sql = "WITH t (a, b) AS (SELECT id FROM employees) SELECT * FROM t"
    _assert_error(q(tmp_path, sql), code=4, group="CTE_ERROR")


def test_union_all_and_union_in_main_query(tmp_path):
    sql = """SELECT department AS d FROM employees WHERE id = 1
UNION ALL SELECT department FROM employees WHERE id = 2
UNION SELECT department FROM employees WHERE id = 6
ORDER BY d"""
    check(q(tmp_path, sql), ["d"], [["Engineering"], ["Sales"]], ordered=True)
