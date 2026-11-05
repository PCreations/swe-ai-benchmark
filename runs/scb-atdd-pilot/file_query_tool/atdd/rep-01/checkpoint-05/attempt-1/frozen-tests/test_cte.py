"""Acceptance tests for checkpoint 5: CTEs, subqueries, FILTER aggregates.

CTE errors exit with code 4 (CTE_ERROR group); subquery errors exit with
code 5 (SUBQUERY_ERROR group). Only the public CLI is used.
"""
import csv
from pathlib import Path

import pytest

from test_query_files import norm_rows, parse_markdown, query, run

HERE = Path(__file__).resolve().parent
CDATA = HERE / "data_cte"


def cq(sql):
    return query(sql, data=CDATA)


def assert_exit(sql, code):
    res = run(sql, data=CDATA)
    assert res.returncode == code, (
        f"expected exit {code}, got {res.returncode}\n"
        f"stderr:\n{res.stderr}\nstdout:\n{res.stdout}"
    )
    assert res.stderr.strip(), "expected an error message on stderr"


# ---------------------------------------------------------------- spec examples


def test_spec_basic_cte():
    header, rows = cq(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\nSELECT\n    department,\n"
        "    total_salary,\n    employee_count\nFROM dept_totals\n"
        "ORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert norm_rows(rows) == [("Engineering", 470000, 5), ("Sales", 255000, 3)]


def test_spec_multiple_ctes_with_in_subquery():
    header, rows = cq(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 85000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees "
        "WHERE manager_id IS NOT NULL\n)\nSELECT\n    e.name,\n    e.department,\n"
        "    e.salary\nFROM high_earners e\n"
        "WHERE e.id IN (SELECT manager_id FROM managers)\nORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Frank", "Sales", 110000),
    ]


def test_spec_recursive_cte_hierarchy():
    header, rows = cq(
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
    assert norm_rows(rows) == [
        ("Alice", 0, "Engineering", 120000),
        ("Bob", 1, "Engineering", 90000),
        ("Charlie", 1, "Engineering", 95000),
        ("David", 2, "Engineering", 80000),
        ("Eve", 3, "Engineering", 85000),
        ("Frank", 0, "Sales", 110000),
        ("Grace", 1, "Sales", 75000),
        ("Henry", 1, "Sales", 70000),
    ]


def test_spec_scalar_subqueries_in_select():
    header, rows = cq(
        "SELECT\n    name,\n    salary,\n    (SELECT AVG(salary) FROM employees) as company_avg,\n"
        "    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) "
        "as people_earning_more\nFROM employees e1\nORDER BY salary DESC"
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert norm_rows(rows) == [
        ("Alice", 120000, 90625, 0),
        ("Frank", 110000, 90625, 1),
        ("Charlie", 95000, 90625, 2),
        ("Bob", 90000, 90625, 3),
        ("Eve", 85000, 90625, 4),
        ("David", 80000, 90625, 5),
        ("Grace", 75000, 90625, 6),
        ("Henry", 70000, 90625, 7),
    ]


def test_spec_correlated_subquery_in_select_and_where():
    header, rows = cq(
        "SELECT \n    name,\n    salary,\n    department,\n    (SELECT AVG(salary) \n"
        "     FROM employees e2 \n     WHERE e2.department = e1.department) as dept_avg\n"
        "FROM employees e1\nWHERE salary > (\n    SELECT AVG(salary) \n"
        "    FROM employees e2 \n    WHERE e2.department = e1.department\n)\n"
        "ORDER BY department, salary DESC"
    )
    assert header == ["name", "salary", "department", "dept_avg"]
    assert norm_rows(rows) == [
        ("Alice", 120000, "Engineering", 94000),
        ("Charlie", 95000, "Engineering", 94000),
        ("Frank", 110000, "Sales", 85000),
    ]


def test_spec_exists_subquery():
    header, rows = cq(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\n"
        "WHERE EXISTS (\n    SELECT 1 \n    FROM employees e2 \n"
        "    WHERE e2.manager_id = e1.id\n)\nORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Bob", "Engineering", 90000),
        ("Charlie", "Engineering", 95000),
        ("Frank", "Sales", 110000),
    ]


def test_spec_derived_table():
    header, rows = cq(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n    GROUP BY department\n"
        ") dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    assert sorted(norm_rows(rows)) == [
        ("Engineering", 120000, 80000, 40000),
        ("Sales", 110000, 70000, 40000),
    ]


# ---------------------------------------------------------------- CTEs


def test_cte_with_column_list_renames_columns():
    header, rows = cq(
        "WITH t (dept, total) AS (SELECT department, SUM(salary) FROM employees "
        "GROUP BY department) SELECT dept, total FROM t ORDER BY dept"
    )
    assert header == ["dept", "total"]
    assert norm_rows(rows) == [("Engineering", 470000), ("Sales", 255000)]


def test_cte_referencing_earlier_cte():
    header, rows = cq(
        "WITH eng AS (SELECT name, salary FROM employees WHERE department = 'Engineering'), "
        "rich_eng AS (SELECT name FROM eng WHERE salary >= 90000) "
        "SELECT name FROM rich_eng ORDER BY name"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Alice",), ("Bob",), ("Charlie",)]


def test_cte_joined_with_table_and_used_twice():
    header, rows = cq(
        "WITH totals AS (SELECT department, SUM(salary) AS total FROM employees "
        "GROUP BY department) "
        "SELECT d.name, t.total, d.budget - t.total AS remaining "
        "FROM departments d JOIN totals t ON d.name = t.department "
        "ORDER BY d.name"
    )
    assert header == ["name", "total", "remaining"]
    assert norm_rows(rows) == [("Engineering", 470000, 30000), ("Sales", 255000, -55000)]

    header, rows = cq(
        "WITH s AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name AS emp, b.name AS boss FROM s a JOIN s b ON a.manager_id = b.id "
        "WHERE a.manager_id = 6 ORDER BY emp"
    )
    assert header == ["emp", "boss"]
    assert norm_rows(rows) == [("Grace", "Frank"), ("Henry", "Frank")]


def test_cte_shadows_table_with_same_name():
    header, rows = cq(
        "WITH departments AS (SELECT DISTINCT department AS name FROM employees) "
        "SELECT name FROM departments ORDER BY name"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Engineering",), ("Sales",)]


def test_cte_name_is_case_insensitive_and_keywords_lowercase():
    header, rows = cq(
        "with Big as (select name from employees where salary > 100000) "
        "select name from BIG order by name"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Alice",), ("Frank",)]


def test_cte_result_written_to_csv(tmp_path):
    out = tmp_path / "out.csv"
    res = run(
        "WITH c AS (SELECT department, COUNT(*) AS n FROM employees GROUP BY department) "
        "SELECT department, n FROM c ORDER BY department",
        data=CDATA, out=out,
    )
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data[0] == ["department", "n"]
    assert norm_rows(data[1:]) == [("Engineering", 5), ("Sales", 3)]


def test_cte_from_sql_file(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text(
        "WITH c AS (\n  SELECT name FROM employees WHERE manager_id IS NULL\n)\n"
        "SELECT name FROM c ORDER BY name;\n"
    )
    header, rows = query(f, data=CDATA)
    assert header == ["name"]
    assert norm_rows(rows) == [("Alice",), ("Frank",)]


# ---------------------------------------------------------------- recursive CTEs


def test_recursive_counter_with_column_list():
    header, rows = cq(
        "WITH RECURSIVE nums (n) AS (SELECT 1 FROM employees WHERE id = 1 "
        "UNION ALL SELECT n + 1 FROM nums WHERE n < 6) "
        "SELECT n FROM nums ORDER BY n"
    )
    assert header == ["n"]
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,), (5,), (6,)]


def test_recursive_union_distinct_terminates_on_cycle():
    header, rows = cq(
        "WITH RECURSIVE reach AS (SELECT src AS node FROM edges WHERE src = 1 "
        "UNION SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) "
        "SELECT node FROM reach ORDER BY node"
    )
    assert header == ["node"]
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,)]


def test_recursive_cte_aggregated_in_main_query():
    header, rows = cq(
        "WITH RECURSIVE sub AS (SELECT id, name FROM employees WHERE id = 2 "
        "UNION ALL SELECT e.id, e.name FROM employees e JOIN sub s ON e.manager_id = s.id) "
        "SELECT COUNT(*) AS n, SUM(id) AS ids FROM sub"
    )
    assert header == ["n", "ids"]
    assert norm_rows(rows) == [(3, 11)]


def test_recursive_cte_infinite_recursion_is_cte_error():
    assert_exit(
        "WITH RECURSIVE r AS (SELECT 1 AS x FROM employees WHERE id = 1 "
        "UNION ALL SELECT x + 1 FROM r) SELECT x FROM r",
        4,
    )


# ---------------------------------------------------------------- subqueries


def test_not_in_subquery():
    header, rows = cq(
        "SELECT name FROM employees WHERE id NOT IN "
        "(SELECT manager_id FROM employees WHERE manager_id IS NOT NULL) ORDER BY name"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Charlie",), ("Eve",), ("Grace",), ("Henry",)]


def test_in_subquery_against_other_table():
    header, rows = cq(
        "SELECT name FROM departments WHERE name IN (SELECT department FROM employees) "
        "ORDER BY name"
    )
    assert norm_rows(rows) == [("Engineering",), ("Sales",)]


def test_not_exists_subquery():
    header, rows = cq(
        "SELECT d.name FROM departments d WHERE NOT EXISTS "
        "(SELECT 1 FROM employees e WHERE e.department = d.name)"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Marketing",)]


def test_uncorrelated_scalar_subquery_in_where():
    header, rows = cq(
        "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    )
    assert norm_rows(rows) == [("Alice",)]


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = cq(
        "SELECT name, (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss "
        "FROM employees e1 WHERE e1.id <= 2 ORDER BY name"
    )
    assert header == ["name", "boss"]
    assert norm_rows(rows) == [("Alice", "NULL"), ("Bob", "Alice")]


def test_scalar_subquery_in_having():
    header, rows = cq(
        "SELECT department, AVG(salary) AS a FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert header == ["department", "a"]
    assert norm_rows(rows) == [("Engineering", 94000)]


def test_derived_table_joined_with_table():
    header, rows = cq(
        "SELECT d.name, s.headcount FROM departments d "
        "LEFT JOIN (SELECT department, COUNT(*) AS headcount FROM employees "
        "GROUP BY department) s ON d.name = s.department ORDER BY d.name"
    )
    assert header == ["name", "headcount"]
    assert norm_rows(rows) == [("Engineering", 5), ("Marketing", "NULL"), ("Sales", 3)]


def test_nested_derived_tables():
    header, rows = cq(
        "SELECT x.name FROM (SELECT name, salary FROM "
        "(SELECT name, salary, department FROM employees WHERE department = 'Sales') AS inner_t "
        "WHERE salary > 72000) AS x ORDER BY x.name"
    )
    assert header == ["name"]
    assert norm_rows(rows) == [("Frank",), ("Grace",)]


def test_cte_used_inside_subquery():
    header, rows = cq(
        "WITH sales_staff AS (SELECT id FROM employees WHERE department = 'Sales') "
        "SELECT COUNT(*) AS n FROM employees WHERE id IN (SELECT id FROM sales_staff)"
    )
    assert norm_rows(rows) == [(3,)]


# ---------------------------------------------------------------- FILTER aggregates


def test_filtered_aggregates_without_group_by():
    header, rows = cq(
        "SELECT COUNT(*) AS total, "
        "COUNT(*) FILTER (WHERE department = 'Sales') AS sales_n, "
        "SUM(salary) FILTER (WHERE salary >= 90000) AS high_sum FROM employees"
    )
    assert header == ["total", "sales_n", "high_sum"]
    assert norm_rows(rows) == [(8, 3, 415000)]


def test_filtered_aggregates_with_group_by():
    header, rows = cq(
        "SELECT department, COUNT(*) FILTER (WHERE manager_id IS NULL) AS heads, "
        "MAX(salary) FILTER (WHERE manager_id IS NOT NULL) AS top_report, "
        "AVG(salary) FILTER (WHERE salary < 100000) AS avg_low "
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "heads", "top_report", "avg_low"]
    assert norm_rows(rows) == [("Engineering", 1, 95000, 87500), ("Sales", 1, 75000, 72500)]


def test_filtered_count_matching_nothing_is_zero():
    header, rows = cq(
        "SELECT COUNT(*) FILTER (WHERE salary > 1000000) AS n FROM employees"
    )
    assert norm_rows(rows) == [(0,)]


# ---------------------------------------------------------------- errors


def test_scalar_subquery_multiple_rows_is_subquery_error():
    assert_exit(
        "SELECT name, (SELECT salary FROM employees) AS s FROM employees", 5
    )


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    assert_exit(
        "SELECT name FROM employees WHERE salary = (SELECT salary FROM employees "
        "WHERE department = 'Sales')",
        5,
    )


@pytest.mark.parametrize("sql", [
    "WITH c AS SELECT name FROM employees SELECT name FROM c",
    "WITH c AS (SELECT name FROM employees)",
    "WITH AS (SELECT name FROM employees) SELECT name FROM employees",
])
def test_invalid_cte_syntax_is_cte_error(sql):
    assert_exit(sql, 4)


def test_cyclic_cte_reference_is_cte_error():
    assert_exit(
        "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a", 4
    )
