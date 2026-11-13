"""Acceptance tests for CTEs, recursive CTEs, subqueries and FILTER (checkpoint 5)."""
import csv
from pathlib import Path

from test_query_files import parse_md, run

CDATA = Path(__file__).resolve().parent / "data_cte"

# employees.csv (empty manager_id = NULL):
#   1 Alice   -  Engineering 120000
#   2 Bob     1  Engineering  90000
#   3 Charlie 1  Engineering  95000
#   4 David   2  Engineering  80000
#   5 Eve     4  Engineering  85000
#   6 Frank   -  Sales       110000
#   7 Grace   6  Sales        75000
#   8 Henry   6  Sales        70000
# departments.csv: Engineering 500000 / Sales 200000 / Marketing 100000
# edges.csv: 1->2, 2->3, 3->1, 3->4  (contains a cycle)


def cquery(sql, **kw):
    res = run(sql, data=CDATA, **kw)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def cerror(sql):
    res = run(sql, data=CDATA)
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
    return res


# ---------------------------------------------------------------- spec examples


def test_example_basic_cte():
    header, rows = cquery(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\nSELECT\n    department,\n"
        "    total_salary,\n    employee_count\nFROM dept_totals\n"
        "ORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert rows == [["Engineering", "470000", "5"], ["Sales", "255000", "3"]]


def test_example_multiple_ctes_with_in_subquery():
    header, rows = cquery(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 90000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees "
        "WHERE manager_id IS NOT NULL\n)\nSELECT\n    e.name,\n    e.department,\n"
        "    e.salary\nFROM high_earners e\n"
        "WHERE e.id IN (SELECT manager_id FROM managers)\nORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    assert rows == [["Alice", "Engineering", "120000"], ["Frank", "Sales", "110000"]]


def test_example_recursive_hierarchy():
    header, rows = cquery(
        "WITH RECURSIVE employee_hierarchy AS (\n    SELECT\n        id,\n        name,\n"
        "        manager_id,\n        department,\n        salary,\n        0 as level\n"
        "    FROM employees\n    WHERE manager_id IS NULL\n\n    UNION ALL\n\n"
        "    SELECT\n        e.id,\n        e.name,\n        e.manager_id,\n"
        "        e.department,\n        e.salary,\n        eh.level + 1\n"
        "    FROM employees e\n    JOIN employee_hierarchy eh ON e.manager_id = eh.id\n)\n"
        "SELECT\n    name,\n    level,\n    department,\n    salary\n"
        "FROM employee_hierarchy\nORDER BY department, level, name"
    )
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


def test_example_scalar_subqueries_in_select():
    header, rows = cquery(
        "SELECT\n    name,\n    salary,\n    (SELECT AVG(salary) FROM employees) as company_avg,\n"
        "    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) "
        "as people_earning_more\nFROM employees e1\nORDER BY salary DESC"
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    names = ["Alice", "Frank", "Charlie", "Bob", "Eve", "David", "Grace", "Henry"]
    salaries = ["120000", "110000", "95000", "90000", "85000", "80000", "75000", "70000"]
    assert [r[0] for r in rows] == names
    assert [r[1] for r in rows] == salaries
    assert all(float(r[2]) == 90625 for r in rows)
    assert [r[3] for r in rows] == [str(i) for i in range(8)]


def test_example_correlated_subquery_in_select_and_where():
    header, rows = cquery(
        "SELECT \n    name,\n    salary,\n    department,\n    (SELECT AVG(salary) \n"
        "     FROM employees e2 \n     WHERE e2.department = e1.department) as dept_avg\n"
        "FROM employees e1\nWHERE salary > (\n    SELECT AVG(salary) \n"
        "    FROM employees e2 \n    WHERE e2.department = e1.department\n)\n"
        "ORDER BY department, salary DESC"
    )
    assert header == ["name", "salary", "department", "dept_avg"]
    assert [r[:3] for r in rows] == [
        ["Alice", "120000", "Engineering"],
        ["Charlie", "95000", "Engineering"],
        ["Frank", "110000", "Sales"],
    ]
    assert [float(r[3]) for r in rows] == [94000.0, 94000.0, 85000.0]


def test_example_exists_subquery():
    header, rows = cquery(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\n"
        "WHERE EXISTS (\n    SELECT 1 \n    FROM employees e2 \n"
        "    WHERE e2.manager_id = e1.id\n)\nORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    # Managers are ids 1 (Alice), 2 (Bob), 4 (David), 6 (Frank).
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["David", "Engineering", "80000"],
        ["Frank", "Sales", "110000"],
    ]


def test_example_derived_table():
    header, rows = cquery(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n    GROUP BY department\n"
        ") dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    assert sorted(rows) == [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ]


# ---------------------------------------------------------------- CTEs


def test_cte_with_column_list():
    header, rows = cquery(
        "WITH t(dept, total) AS (SELECT department, SUM(salary) FROM employees "
        "GROUP BY department) SELECT dept, total FROM t ORDER BY dept"
    )
    assert header == ["dept", "total"]
    assert rows == [["Engineering", "470000"], ["Sales", "255000"]]


def test_cte_referencing_earlier_cte():
    header, rows = cquery(
        "WITH a AS (SELECT * FROM employees WHERE department = 'Engineering'), "
        "b AS (SELECT name, salary FROM a WHERE salary < 90000) "
        "SELECT name FROM b ORDER BY name"
    )
    assert rows == [["David"], ["Eve"]]


def test_cte_joined_with_table():
    header, rows = cquery(
        "WITH totals AS (SELECT department, SUM(salary) AS total FROM employees "
        "GROUP BY department) SELECT d.department, d.budget - t.total AS remaining "
        "FROM departments d JOIN totals t ON d.department = t.department "
        "ORDER BY d.department"
    )
    assert header == ["department", "remaining"]
    assert rows == [["Engineering", "30000"], ["Sales", "-55000"]]


def test_cte_shadows_table_with_same_name():
    header, rows = cquery(
        "WITH departments AS (SELECT department FROM employees WHERE salary > 100000) "
        "SELECT department FROM departments ORDER BY department"
    )
    assert rows == [["Engineering"], ["Sales"]]


def test_cte_referenced_twice_in_self_join():
    header, rows = cquery(
        "WITH t AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name, b.name AS mgr FROM t a JOIN t b ON a.manager_id = b.id "
        "ORDER BY a.id"
    )
    assert header == ["name", "mgr"]
    assert rows == [
        ["Bob", "Alice"], ["Charlie", "Alice"], ["David", "Bob"], ["Eve", "David"],
        ["Grace", "Frank"], ["Henry", "Frank"],
    ]


def test_window_function_over_cte():
    header, rows = cquery(
        "WITH t AS (SELECT department, name, salary FROM employees) "
        "SELECT name, RANK() OVER (PARTITION BY department ORDER BY salary DESC) AS r "
        "FROM t ORDER BY department, r"
    )
    assert rows == [
        ["Alice", "1"], ["Charlie", "2"], ["Bob", "3"], ["Eve", "4"], ["David", "5"],
        ["Frank", "1"], ["Grace", "2"], ["Henry", "3"],
    ]


def test_lowercase_with_keyword_and_aggregate_over_cte():
    header, rows = cquery(
        "with s as (select salary from employees where department = 'Sales') "
        "select count(*) as c, max(salary) as m from s"
    )
    assert rows == [["3", "110000"]]


def test_cte_result_written_to_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    header, rows = cquery(
        "WITH t AS (SELECT name, salary FROM employees WHERE department = 'Sales') "
        "SELECT name, salary FROM t ORDER BY salary DESC",
        out=out,
    )
    assert rows == [["Frank", "110000"], ["Grace", "75000"], ["Henry", "70000"]]
    with open(out, newline="") as f:
        got = list(csv.reader(f))
    assert got == [["name", "salary"], ["Frank", "110000"], ["Grace", "75000"],
                   ["Henry", "70000"]]


# ---------------------------------------------------------------- recursive CTEs


def test_recursive_counter_with_column_list():
    header, rows = cquery(
        "WITH RECURSIVE n(x) AS (SELECT 1 FROM departments WHERE department = 'Sales' "
        "UNION ALL SELECT x + 1 FROM n WHERE x < 5) SELECT x FROM n ORDER BY x"
    )
    assert header == ["x"]
    assert rows == [["1"], ["2"], ["3"], ["4"], ["5"]]


def test_recursive_union_dedupes_and_terminates_on_cycle():
    header, rows = cquery(
        "WITH RECURSIVE reach(n) AS (SELECT src FROM edges WHERE src = 1 "
        "UNION SELECT e.dst FROM edges e JOIN reach r ON e.src = r.n) "
        "SELECT n FROM reach ORDER BY n"
    )
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_recursive_chain_of_managers_upwards():
    header, rows = cquery(
        "WITH RECURSIVE chain AS (SELECT id, name, manager_id FROM employees "
        "WHERE name = 'Eve' UNION ALL SELECT e.id, e.name, e.manager_id "
        "FROM employees e JOIN chain c ON e.id = c.manager_id) "
        "SELECT name FROM chain ORDER BY id"
    )
    assert rows == [["Alice"], ["Bob"], ["David"], ["Eve"]]


def test_recursive_union_all_on_cycle_exceeds_depth():
    res = cerror(
        "WITH RECURSIVE walk(n) AS (SELECT src FROM edges WHERE src = 1 "
        "UNION ALL SELECT e.dst FROM edges e JOIN walk w ON e.src = w.n) "
        "SELECT n FROM walk"
    )
    assert res.returncode == 4, res.stderr


# ---------------------------------------------------------------- subqueries


def test_correlated_scalar_subquery_returns_null_when_empty():
    header, rows = cquery(
        "SELECT name, (SELECT name FROM employees e2 WHERE e2.id = e1.manager_id) AS mgr "
        "FROM employees e1 ORDER BY id"
    )
    assert header == ["name", "mgr"]
    assert rows == [
        ["Alice", "NULL"], ["Bob", "Alice"], ["Charlie", "Alice"], ["David", "Bob"],
        ["Eve", "David"], ["Frank", "NULL"], ["Grace", "Frank"], ["Henry", "Frank"],
    ]


def test_not_exists_subquery():
    header, rows = cquery(
        "SELECT name FROM employees e1 WHERE NOT EXISTS "
        "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name"
    )
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_not_in_subquery():
    header, rows = cquery(
        "SELECT department FROM departments WHERE department NOT IN "
        "(SELECT department FROM employees)"
    )
    assert rows == [["Marketing"]]


def test_scalar_subquery_in_having():
    header, rows = cquery(
        "SELECT department, COUNT(*) AS n FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert rows == [["Engineering", "5"]]


def test_nested_scalar_subqueries():
    header, rows = cquery(
        "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees "
        "WHERE salary < (SELECT MAX(salary) FROM employees))"
    )
    assert rows == [["Frank"]]


def test_derived_table_joined_with_table():
    header, rows = cquery(
        "SELECT e.name, e.salary FROM employees e JOIN (SELECT department, "
        "MAX(salary) AS m FROM employees GROUP BY department) AS mx "
        "ON e.department = mx.department WHERE e.salary = mx.m ORDER BY e.name"
    )
    assert rows == [["Alice", "120000"], ["Frank", "110000"]]


def test_subquery_referencing_cte():
    header, rows = cquery(
        "WITH sales AS (SELECT id FROM employees WHERE department = 'Sales') "
        "SELECT name FROM employees WHERE id IN (SELECT id FROM sales) "
        "AND salary < (SELECT MAX(salary) FROM employees) ORDER BY name"
    )
    assert rows == [["Frank"], ["Grace"], ["Henry"]]


# ---------------------------------------------------------------- FILTER


def test_filtered_aggregates_with_group_by():
    header, rows = cquery(
        "SELECT department, COUNT(*) FILTER (WHERE salary > 85000) AS hi, "
        "SUM(salary) FILTER (WHERE manager_id IS NOT NULL) AS s, COUNT(*) AS n "
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "hi", "s", "n"]
    assert rows == [["Engineering", "3", "350000", "5"], ["Sales", "1", "145000", "3"]]


def test_filtered_aggregates_without_group_by_and_no_matches():
    header, rows = cquery(
        "SELECT COUNT(*) FILTER (WHERE department = 'Sales') AS c, "
        "COUNT(*) FILTER (WHERE salary > 1000000) AS none_c, "
        "SUM(salary) FILTER (WHERE salary > 1000000) AS none_s FROM employees"
    )
    assert rows == [["3", "0", "NULL"]]


# ---------------------------------------------------------------- errors


def test_scalar_subquery_multiple_rows_error():
    res = cerror("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)")
    assert res.returncode == 5, res.stderr


def test_scalar_subquery_multiple_rows_in_select_error():
    res = cerror("SELECT name, (SELECT id FROM departments) AS x FROM employees")
    assert res.returncode == 5, res.stderr


def test_invalid_cte_syntax_missing_parentheses():
    res = cerror("WITH t AS SELECT * FROM employees SELECT * FROM t")
    assert res.returncode == 4, res.stderr


def test_cte_without_main_query_fails():
    cerror("WITH t AS (SELECT * FROM employees)")


def test_cyclic_cte_reference_without_recursive():
    res = cerror(
        "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a"
    )
    assert res.returncode == 4, res.stderr


def test_self_reference_without_recursive_keyword():
    res = cerror("WITH t AS (SELECT * FROM t) SELECT * FROM t")
    assert res.returncode == 4, res.stderr


def test_cte_column_list_count_mismatch_fails():
    cerror("WITH t(a, b, c) AS (SELECT id, name FROM employees) SELECT a FROM t")


def test_correlated_reference_to_unknown_alias_fails():
    cerror(
        "SELECT name, (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > zz.salary) "
        "AS c FROM employees e1"
    )


def test_unknown_table_outside_cte_still_code_1():
    res = cerror("SELECT * FROM nonexistent_table")
    assert res.returncode == 1, res.stderr
