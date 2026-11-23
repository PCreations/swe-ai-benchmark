"""Acceptance tests for checkpoint 5: CTEs and subqueries.

Only the public CLI is exercised (``python query_files.py --data ... --sql ...``).
"""
from pathlib import Path

from test_query_files import assert_rows, query_ok, run

HERE = Path(__file__).resolve().parent
CDATA = HERE / "data_cte"


def cq(sql, out=None):
    return query_ok(sql, data=CDATA, out=out)


def crun(sql):
    return run(sql, data=CDATA)


# ---------------------------------------------------------------- spec examples

def test_spec_example_1_basic_cte():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["department", "total_salary", "employee_count"]
    assert_rows(rows, [["Engineering", "470000", "5"], ["Sales", "255000", "3"]])


def test_spec_example_2_multiple_ctes_with_in_subquery():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["name", "department", "salary"]
    # The spec's printed result omits Bob, but with the spec's own data Bob
    # (id 2, salary 90000 > 85000) manages David, so standard SQL returns him.
    assert_rows(rows, [
        ["Alice", "Engineering", "120000"],
        ["Frank", "Sales", "110000"],
        ["Bob", "Engineering", "90000"],
    ])


def test_spec_example_3_recursive_cte():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["name", "level", "department", "salary"]
    assert_rows(rows, [
        ["Alice", "0", "Engineering", "120000"],
        ["Bob", "1", "Engineering", "90000"],
        ["Charlie", "1", "Engineering", "95000"],
        ["David", "2", "Engineering", "80000"],
        ["Eve", "3", "Engineering", "85000"],
        ["Frank", "0", "Sales", "110000"],
        ["Grace", "1", "Sales", "75000"],
        ["Henry", "1", "Sales", "70000"],
    ])


def test_spec_example_4_scalar_subqueries_in_select():
    sql = """
    SELECT
        name,
        salary,
        (SELECT AVG(salary) FROM employees) as company_avg,
        (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
    FROM employees e1
    ORDER BY salary DESC
    """
    header, rows = cq(sql)
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert_rows(rows, [
        ["Alice", "120000", "90625", "0"],
        ["Frank", "110000", "90625", "1"],
        ["Charlie", "95000", "90625", "2"],
        ["Bob", "90000", "90625", "3"],
        ["Eve", "85000", "90625", "4"],
        ["David", "80000", "90625", "5"],
        ["Grace", "75000", "90625", "6"],
        ["Henry", "70000", "90625", "7"],
    ])


def test_spec_example_5_correlated_subquery_in_where_and_select():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["name", "salary", "department", "dept_avg"]
    assert_rows(rows, [
        ["Alice", "120000", "Engineering", "94000.0"],
        ["Charlie", "95000", "Engineering", "94000.0"],
        ["Frank", "110000", "Sales", "85000.0"],
    ])


def test_spec_example_6_exists():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["name", "department", "salary"]
    # The spec's printed result lists Charlie instead of David, but with the
    # spec's own data David (id 4) manages Eve and Charlie manages nobody.
    assert_rows(rows, [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["David", "Engineering", "80000"],
        ["Frank", "Sales", "110000"],
    ])


def test_spec_example_7_derived_table():
    sql = """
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
    """
    header, rows = cq(sql)
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # Both ranges are 40000, so the relative order is not determined.
    assert_rows(rows, [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ], ordered=False)


# ---------------------------------------------------------------- more CTE behaviour

def test_cte_with_column_list_renames_columns():
    sql = """
    WITH d(dept, total) AS (
        SELECT department, SUM(salary) FROM employees GROUP BY department
    )
    SELECT dept, total FROM d ORDER BY dept
    """
    header, rows = cq(sql)
    assert header == ["dept", "total"]
    assert_rows(rows, [["Engineering", "470000"], ["Sales", "255000"]])


def test_later_cte_can_reference_earlier_cte():
    sql = """
    WITH eng AS (
        SELECT id, name, salary FROM employees WHERE department = 'Engineering'
    ),
    rich_eng AS (
        SELECT name FROM eng WHERE salary >= 90000
    )
    SELECT name FROM rich_eng ORDER BY name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Alice"], ["Bob"], ["Charlie"]])


def test_cte_joined_with_base_table():
    sql = """
    WITH dept_avg AS (
        SELECT department, AVG(salary) as avg_sal FROM employees GROUP BY department
    )
    SELECT e.name
    FROM employees e
    JOIN dept_avg d ON e.department = d.department
    WHERE e.salary < d.avg_sal
    ORDER BY e.name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Bob"], ["David"], ["Eve"], ["Grace"], ["Henry"]])


def test_cte_shadows_table_with_same_name():
    sql = """
    WITH employees AS (
        SELECT id, name FROM employees WHERE department = 'Sales'
    )
    SELECT name FROM employees ORDER BY name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Frank"], ["Grace"], ["Henry"]])


def test_cte_result_written_to_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    sql = """
    WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')
    SELECT name, salary FROM s ORDER BY salary DESC
    """
    cq(sql, out=out)
    lines = out.read_text().splitlines()
    assert lines[0] == "name,salary"
    assert [l.split(",")[0] for l in lines[1:]] == ["Frank", "Grace", "Henry"]


def test_recursive_cte_union_distinct_terminates_on_cycle():
    sql = """
    WITH RECURSIVE reach AS (
        SELECT dst AS node FROM edges WHERE src = 1
        UNION
        SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
    )
    SELECT node FROM reach ORDER BY node
    """
    header, rows = cq(sql)
    assert header == ["node"]
    assert_rows(rows, [["1"], ["2"], ["3"], ["4"]])


def test_recursive_cte_counter_with_where_termination():
    sql = """
    WITH RECURSIVE nums AS (
        SELECT id AS n FROM employees WHERE id = 1
        UNION ALL
        SELECT n + 1 FROM nums WHERE n < 5
    )
    SELECT n FROM nums ORDER BY n
    """
    header, rows = cq(sql)
    assert header == ["n"]
    assert_rows(rows, [["1"], ["2"], ["3"], ["4"], ["5"]])


def test_recursive_cte_chain_of_managers_aggregated():
    sql = """
    WITH RECURSIVE chain AS (
        SELECT id, manager_id, 0 AS depth FROM employees WHERE id = 5
        UNION ALL
        SELECT e.id, e.manager_id, c.depth + 1
        FROM employees e JOIN chain c ON e.id = c.manager_id
    )
    SELECT COUNT(*) AS n, MAX(depth) AS d FROM chain
    """
    header, rows = cq(sql)
    assert header == ["n", "d"]
    assert_rows(rows, [["4", "3"]])


# ---------------------------------------------------------------- subqueries

def test_not_exists_subquery():
    sql = """
    SELECT name FROM employees e1
    WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
    ORDER BY name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Charlie"], ["Eve"], ["Grace"], ["Henry"]])


def test_not_in_subquery():
    sql = """
    SELECT name FROM employees
    WHERE department NOT IN (SELECT department FROM employees WHERE salary > 115000)
    ORDER BY name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Frank"], ["Grace"], ["Henry"]])


def test_scalar_subquery_in_where_uncorrelated():
    sql = """
    SELECT name FROM employees
    WHERE salary = (SELECT MAX(salary) FROM employees WHERE department = 'Sales')
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Frank"]])


def test_scalar_subquery_with_no_rows_is_null():
    sql = """
    SELECT name, (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss
    FROM employees e1
    ORDER BY e1.id
    """
    header, rows = cq(sql)
    assert header == ["name", "boss"]
    assert_rows(rows, [
        ["Alice", "NULL"],
        ["Bob", "Alice"],
        ["Charlie", "Alice"],
        ["David", "Bob"],
        ["Eve", "David"],
        ["Frank", "NULL"],
        ["Grace", "Frank"],
        ["Henry", "Frank"],
    ])


def test_scalar_subquery_in_having():
    sql = """
    SELECT department, AVG(salary) AS a
    FROM employees
    GROUP BY department
    HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)
    """
    header, rows = cq(sql)
    assert header == ["department", "a"]
    assert_rows(rows, [["Engineering", "94000"]])


def test_derived_table_with_where_on_outer_query():
    sql = """
    SELECT t.name, t.bonus
    FROM (SELECT name, salary / 10 AS bonus FROM employees) AS t
    WHERE t.bonus >= 10000
    ORDER BY t.bonus DESC
    """
    header, rows = cq(sql)
    assert header == ["name", "bonus"]
    assert_rows(rows, [["Alice", "12000"], ["Frank", "11000"]])


def test_derived_table_joined_with_table():
    sql = """
    SELECT e.name, s.cnt
    FROM employees e
    JOIN (SELECT manager_id, COUNT(*) AS cnt FROM employees
          WHERE manager_id IS NOT NULL GROUP BY manager_id) s
      ON s.manager_id = e.id
    ORDER BY e.name
    """
    header, rows = cq(sql)
    assert header == ["name", "cnt"]
    assert_rows(rows, [
        ["Alice", "2"], ["Bob", "1"], ["David", "1"], ["Frank", "2"],
    ])


# ---------------------------------------------------------------- FILTER aggregates

def test_filtered_aggregates_with_group_by():
    sql = """
    SELECT
        department,
        COUNT(*) AS total,
        COUNT(*) FILTER (WHERE salary >= 90000) AS high,
        SUM(salary) FILTER (WHERE manager_id IS NOT NULL) AS sub_total
    FROM employees
    GROUP BY department
    ORDER BY department
    """
    header, rows = cq(sql)
    assert header == ["department", "total", "high", "sub_total"]
    assert_rows(rows, [
        ["Engineering", "5", "3", "350000"],
        ["Sales", "3", "1", "145000"],
    ])


def test_filtered_aggregate_without_group_by():
    sql = """
    SELECT COUNT(*) FILTER (WHERE department = 'Sales') AS sales_n,
           MAX(salary) FILTER (WHERE department = 'Engineering' AND id > 1) AS m
    FROM employees
    """
    header, rows = cq(sql)
    assert header == ["sales_n", "m"]
    assert_rows(rows, [["3", "95000"]])


# ---------------------------------------------------------------- errors

def test_scalar_subquery_multiple_rows_is_subquery_error():
    sql = "SELECT name, (SELECT id FROM employees) AS x FROM employees"
    res = crun(sql)
    assert res.returncode == 5, res.stderr
    assert res.stderr.strip()


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    sql = "SELECT name FROM employees WHERE salary > (SELECT salary FROM employees)"
    res = crun(sql)
    assert res.returncode == 5, res.stderr
    assert res.stderr.strip()


def test_recursive_depth_exceeded_is_cte_error():
    sql = """
    WITH RECURSIVE forever AS (
        SELECT id AS n FROM employees WHERE id = 1
        UNION ALL
        SELECT n + 1 FROM forever
    )
    SELECT COUNT(*) AS c FROM forever
    """
    res = crun(sql)
    assert res.returncode == 4, res.stderr
    assert res.stderr.strip()


def test_cte_missing_parentheses_is_cte_error():
    sql = "WITH x AS SELECT id FROM employees SELECT id FROM x"
    res = crun(sql)
    assert res.returncode == 4, res.stderr
    assert res.stderr.strip()


# ---------------------------------------------------------------- additional edge cases

def test_unknown_table_inside_with_is_cte_not_found():
    res = crun("WITH a AS (SELECT id FROM employees) SELECT * FROM nope")
    assert res.returncode == 4, res.stderr
    assert res.stderr.strip()


def test_mutually_referencing_ctes_are_cyclic_reference():
    res = crun("WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a")
    assert res.returncode == 4, res.stderr
    assert res.stderr.strip()


def test_derived_table_without_alias_is_subquery_error():
    res = crun("SELECT * FROM (SELECT id FROM employees)")
    assert res.returncode == 5, res.stderr
    assert res.stderr.strip()


def test_recursive_cte_with_column_list_and_select_without_from():
    sql = """
    WITH RECURSIVE n(k) AS (
        SELECT 1
        UNION ALL
        SELECT k + 1 FROM n WHERE k < 4
    )
    SELECT k, k * 10 AS t FROM n ORDER BY k
    """
    header, rows = cq(sql)
    assert header == ["k", "t"]
    assert_rows(rows, [["1", "10"], ["2", "20"], ["3", "30"], ["4", "40"]])


def test_nested_correlated_subquery_references_two_levels_up():
    sql = """
    SELECT name FROM employees e1
    WHERE EXISTS (
        SELECT 1 FROM employees e2
        WHERE e2.manager_id = e1.id
          AND EXISTS (SELECT 1 FROM employees e3
                      WHERE e3.manager_id = e2.id AND e3.department = e1.department)
    )
    ORDER BY name
    """
    header, rows = cq(sql)
    assert header == ["name"]
    assert_rows(rows, [["Alice"], ["Bob"]])


def test_not_in_subquery_containing_null_matches_nothing():
    sql = "SELECT name FROM employees WHERE id NOT IN (SELECT manager_id FROM employees)"
    header, rows = cq(sql)
    assert header == ["name"]
    assert rows == []
