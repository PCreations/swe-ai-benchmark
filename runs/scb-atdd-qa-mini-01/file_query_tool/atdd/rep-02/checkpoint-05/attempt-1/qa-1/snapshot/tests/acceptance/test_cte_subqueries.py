"""Acceptance tests for CTEs, subqueries and filtered aggregates (checkpoint 5)."""
from collections import Counter
from pathlib import Path

from conftest import norm_rows, parse_markdown, read_csv, run_query

CDATA = Path(__file__).resolve().parent / "cte_data"


def ok(sql, **kw):
    kw.setdefault("data", CDATA)
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def fail(sql, **kw):
    kw.setdefault("data", CDATA)
    kw.setdefault("timeout", 50)
    return run_query(sql, **kw)


def same_multiset(a, b):
    return Counter(norm_rows(a)) == Counter(norm_rows(b))


# ---------------------------------------------------------------- spec examples

def test_example1_basic_cte():
    header, rows = ok(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\n"
        "SELECT\n    department,\n    total_salary,\n    employee_count\n"
        "FROM dept_totals\nORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert norm_rows(rows) == norm_rows([
        ["Engineering", "470000", "5"],
        ["Sales", "255000", "3"],
    ])


def test_example2_multiple_ctes():
    header, rows = ok(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 85000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL\n)\n"
        "SELECT\n    e.name,\n    e.department,\n    e.salary\n"
        "FROM high_earners e\nWHERE e.id IN (SELECT manager_id FROM managers)\n"
        "ORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    # The spec lists only Alice and Frank, but with the spec's own data Bob
    # (salary 90000 > 85000) manages David (manager_id = 2), so he qualifies too.
    assert norm_rows(rows) == norm_rows([
        ["Alice", "Engineering", "120000"],
        ["Frank", "Sales", "110000"],
        ["Bob", "Engineering", "90000"],
    ])


def test_example3_recursive_cte():
    header, rows = ok(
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
    assert norm_rows(rows) == norm_rows([
        ["Alice", "0", "Engineering", "120000"],
        ["Bob", "1", "Engineering", "90000"],
        ["Charlie", "1", "Engineering", "95000"],
        ["David", "2", "Engineering", "80000"],
        ["Eve", "3", "Engineering", "85000"],
        ["Frank", "0", "Sales", "110000"],
        ["Grace", "1", "Sales", "75000"],
        ["Henry", "1", "Sales", "70000"],
    ])


def test_example4_scalar_subqueries_in_select():
    header, rows = ok(
        "SELECT\n    name,\n    salary,\n    (SELECT AVG(salary) FROM employees) as company_avg,\n"
        "    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more\n"
        "FROM employees e1\nORDER BY salary DESC"
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    assert norm_rows(rows) == norm_rows([
        ["Alice", "120000", "90625", "0"],
        ["Frank", "110000", "90625", "1"],
        ["Charlie", "95000", "90625", "2"],
        ["Bob", "90000", "90625", "3"],
        ["Eve", "85000", "90625", "4"],
        ["David", "80000", "90625", "5"],
        ["Grace", "75000", "90625", "6"],
        ["Henry", "70000", "90625", "7"],
    ])


def test_example5_correlated_subquery():
    header, rows = ok(
        "SELECT \n    name,\n    salary,\n    department,\n    (SELECT AVG(salary) \n"
        "     FROM employees e2 \n     WHERE e2.department = e1.department) as dept_avg\n"
        "FROM employees e1\nWHERE salary > (\n    SELECT AVG(salary) \n"
        "    FROM employees e2 \n    WHERE e2.department = e1.department\n)\n"
        "ORDER BY department, salary DESC"
    )
    assert header == ["name", "salary", "department", "dept_avg"]
    assert norm_rows(rows) == norm_rows([
        ["Alice", "120000", "Engineering", "94000.0"],
        ["Charlie", "95000", "Engineering", "94000.0"],
        ["Frank", "110000", "Sales", "85000.0"],
    ])


def test_example6_exists_subquery():
    header, rows = ok(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\n"
        "WHERE EXISTS (\n    SELECT 1 \n    FROM employees e2 \n"
        "    WHERE e2.manager_id = e1.id\n)\nORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    # The spec lists Charlie instead of David, but with the spec's data
    # Charlie (id 3) manages nobody while David (id 4) manages Eve; this is
    # consistent with the hierarchy in Example 3 (Eve at level 3 under David).
    assert norm_rows(rows) == norm_rows([
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["David", "Engineering", "80000"],
        ["Frank", "Sales", "110000"],
    ])


def test_example7_derived_table():
    header, rows = ok(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n    GROUP BY department\n"
        ") dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # Both ranges are 40000, so the order between them is not specified.
    assert same_multiset(rows, [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ])


# ---------------------------------------------------------------- CTEs

def test_cte_with_column_list():
    header, rows = ok(
        "WITH t(dept, n) AS (SELECT department, COUNT(*) FROM employees GROUP BY department) "
        "SELECT dept, n FROM t ORDER BY dept"
    )
    assert header == ["dept", "n"]
    assert norm_rows(rows) == norm_rows([["Engineering", "5"], ["Sales", "3"]])


def test_cte_referencing_earlier_cte():
    header, rows = ok(
        "WITH eng AS (SELECT name, salary FROM employees WHERE department = 'Engineering'), "
        "rich_eng AS (SELECT name FROM eng WHERE salary >= 90000) "
        "SELECT name FROM rich_eng ORDER BY name"
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Bob"], ["Charlie"]]


def test_cte_used_twice_in_join():
    header, rows = ok(
        "WITH s AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name AS emp, b.name AS boss FROM s a JOIN s b ON a.manager_id = b.id "
        "WHERE a.id >= 5 ORDER BY emp"
    )
    assert header == ["emp", "boss"]
    assert rows == [["Eve", "David"], ["Grace", "Frank"], ["Henry", "Frank"]]


def test_cte_joined_with_base_table():
    header, rows = ok(
        "WITH dept_max AS (SELECT department, MAX(salary) AS mx FROM employees GROUP BY department) "
        "SELECT e.name, d.mx FROM employees e JOIN dept_max d "
        "ON e.department = d.department WHERE e.salary = d.mx ORDER BY e.name"
    )
    assert header == ["name", "mx"]
    assert norm_rows(rows) == norm_rows([["Alice", "120000"], ["Frank", "110000"]])


def test_cte_result_written_to_out_csv(tmp_path):
    out = tmp_path / "out.csv"
    header, rows = ok(
        "WITH x AS (SELECT name, salary FROM employees WHERE department = 'Sales') "
        "SELECT name, salary FROM x ORDER BY salary",
        out=out,
    )
    ch, crows = read_csv(out)
    assert ch == ["name", "salary"]
    assert norm_rows(crows) == norm_rows([
        ["Henry", "70000"], ["Grace", "75000"], ["Frank", "110000"],
    ])
    assert norm_rows(rows) == norm_rows(crows)


def test_recursive_cte_counter():
    header, rows = ok(
        "WITH RECURSIVE nums(n) AS (SELECT 1 FROM edges WHERE src = 1 "
        "UNION ALL SELECT n + 1 FROM nums WHERE n < 10) "
        "SELECT SUM(n) AS s, COUNT(*) AS c, MAX(n) AS m FROM nums"
    )
    assert header == ["s", "c", "m"]
    assert norm_rows(rows) == norm_rows([["55", "10", "10"]])


def test_recursive_union_deduplicates_and_terminates_on_cycle():
    header, rows = ok(
        "WITH RECURSIVE reach(node) AS (SELECT src FROM edges WHERE src = 1 "
        "UNION SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) "
        "SELECT node FROM reach ORDER BY node"
    )
    assert header == ["node"]
    assert norm_rows(rows) == norm_rows([["1"], ["2"], ["3"], ["4"]])


def test_recursive_cte_path_depth_aggregated():
    _, rows = ok(
        "WITH RECURSIVE h AS (SELECT id, 0 AS lvl FROM employees WHERE manager_id IS NULL "
        "UNION ALL SELECT e.id, h.lvl + 1 FROM employees e JOIN h ON e.manager_id = h.id) "
        "SELECT lvl, COUNT(*) AS c FROM h GROUP BY lvl ORDER BY lvl"
    )
    assert norm_rows(rows) == norm_rows([["0", "2"], ["1", "4"], ["2", "1"], ["3", "1"]])


# ---------------------------------------------------------------- subqueries

def test_uncorrelated_scalar_subquery_in_where():
    _, rows = ok(
        "SELECT name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees) "
        "ORDER BY name"
    )
    assert rows == [["Alice"], ["Charlie"], ["Frank"]]


def test_scalar_subquery_in_having():
    header, rows = ok(
        "SELECT department, AVG(salary) AS a FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert header == ["department", "a"]
    assert norm_rows(rows) == norm_rows([["Engineering", "94000"]])


def test_scalar_subquery_with_no_rows_is_null():
    _, rows = ok(
        "SELECT name, (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss "
        "FROM employees e1 WHERE e1.id IN (1, 2) ORDER BY e1.id"
    )
    assert rows == [["Alice", "NULL"], ["Bob", "Alice"]]


def test_correlated_scalar_subquery_returns_manager_name():
    _, rows = ok(
        "SELECT e1.name, (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss "
        "FROM employees e1 WHERE e1.manager_id IS NOT NULL ORDER BY e1.name"
    )
    assert rows == [
        ["Bob", "Alice"], ["Charlie", "Alice"], ["David", "Bob"], ["Eve", "David"],
        ["Grace", "Frank"], ["Henry", "Frank"],
    ]


def test_not_exists_subquery():
    _, rows = ok(
        "SELECT name FROM employees e1 WHERE NOT EXISTS "
        "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name"
    )
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_in_subquery_directly_on_table():
    _, rows = ok(
        "SELECT name FROM employees WHERE id IN "
        "(SELECT manager_id FROM employees WHERE department = 'Sales') ORDER BY name"
    )
    assert rows == [["Frank"]]


def test_not_in_subquery():
    _, rows = ok(
        "SELECT name FROM employees WHERE id NOT IN "
        "(SELECT manager_id FROM employees WHERE manager_id IS NOT NULL) ORDER BY name"
    )
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_derived_table_joined_with_table():
    header, rows = ok(
        "SELECT e.name, d.mx FROM employees e JOIN "
        "(SELECT department, MAX(salary) AS mx FROM employees GROUP BY department) d "
        "ON e.department = d.department WHERE e.salary = d.mx ORDER BY e.name"
    )
    assert header == ["name", "mx"]
    assert norm_rows(rows) == norm_rows([["Alice", "120000"], ["Frank", "110000"]])


def test_derived_table_with_as_alias_and_where():
    _, rows = ok(
        "SELECT t.name FROM (SELECT name, salary FROM employees WHERE department = 'Sales') AS t "
        "WHERE t.salary > 72000 ORDER BY t.name"
    )
    assert rows == [["Frank"], ["Grace"]]


def test_subquery_inside_cte():
    _, rows = ok(
        "WITH above AS (SELECT name, department FROM employees "
        "WHERE salary > (SELECT AVG(salary) FROM employees)) "
        "SELECT department, COUNT(*) AS c FROM above GROUP BY department ORDER BY department"
    )
    assert norm_rows(rows) == norm_rows([["Engineering", "2"], ["Sales", "1"]])


# ---------------------------------------------------------------- filtered aggregates

def test_count_star_filter():
    header, rows = ok(
        "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE department = 'Sales') AS sales "
        "FROM employees"
    )
    assert header == ["total", "sales"]
    assert norm_rows(rows) == norm_rows([["8", "3"]])


def test_sum_filter_with_group_by():
    header, rows = ok(
        "SELECT department, SUM(salary) FILTER (WHERE salary >= 90000) AS big, "
        "COUNT(*) FILTER (WHERE manager_id IS NULL) AS heads "
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "big", "heads"]
    assert norm_rows(rows) == norm_rows([
        ["Engineering", "305000", "1"],
        ["Sales", "110000", "1"],
    ])


def test_filter_matching_no_rows():
    _, rows = ok(
        "SELECT COUNT(*) FILTER (WHERE salary > 1000000) AS c, "
        "SUM(salary) FILTER (WHERE salary > 1000000) AS s FROM employees"
    )
    assert rows == [["0", "NULL"]]


# ---------------------------------------------------------------- errors

def test_scalar_subquery_multiple_rows_is_subquery_error():
    res = fail("SELECT name, (SELECT salary FROM employees) AS x FROM employees")
    assert res.returncode == 5, res.stderr


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    res = fail(
        "SELECT name FROM employees WHERE salary > (SELECT salary FROM employees WHERE "
        "department = 'Sales')"
    )
    assert res.returncode == 5, res.stderr


def test_infinite_recursion_is_cte_error():
    res = fail(
        "WITH RECURSIVE r(n) AS (SELECT 1 FROM edges WHERE src = 1 "
        "UNION ALL SELECT n + 1 FROM r) SELECT COUNT(*) AS c FROM r"
    )
    assert res.returncode == 4, res.stderr


def test_cte_missing_parentheses_is_cte_error():
    res = fail("WITH x AS SELECT * FROM employees SELECT * FROM x")
    assert res.returncode == 4, res.stderr


def test_cte_missing_main_query_is_cte_error():
    res = fail("WITH x AS (SELECT * FROM employees)")
    assert res.returncode == 4, res.stderr


def test_cyclic_cte_reference_is_cte_error():
    res = fail(
        "WITH RECURSIVE a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a"
    )
    assert res.returncode == 4, res.stderr


# ---------------------------------------------------------------- additional (implementation phase)

def test_non_recursive_cte_may_shadow_table_it_reads():
    _, rows = ok(
        "WITH employees AS (SELECT * FROM employees WHERE department = 'Sales') "
        "SELECT COUNT(*) AS c FROM employees"
    )
    assert norm_rows(rows) == norm_rows([["3"]])


def test_union_and_union_all_at_top_level():
    _, rows = ok(
        "SELECT department AS d FROM employees UNION SELECT department FROM employees "
        "UNION ALL SELECT 'Sales' ORDER BY d"
    )
    assert rows == [["Engineering"], ["Sales"], ["Sales"]]


def test_recursive_cte_with_multiplication():
    _, rows = ok(
        "WITH RECURSIVE f(n, fact) AS (SELECT 1, 1 UNION ALL "
        "SELECT n + 1, fact * (n + 1) FROM f WHERE n < 5) SELECT n, fact FROM f ORDER BY n"
    )
    assert norm_rows(rows) == norm_rows(
        [["1", "1"], ["2", "2"], ["3", "6"], ["4", "24"], ["5", "120"]])


def test_unknown_cte_reference_is_cte_error():
    res = fail("WITH a AS (SELECT id FROM employees) SELECT * FROM b")
    assert res.returncode == 4, res.stderr


def test_cte_column_list_count_mismatch_is_cte_error():
    res = fail("WITH x(a, b) AS (SELECT id FROM employees) SELECT * FROM x")
    assert res.returncode == 4, res.stderr


def test_scalar_subquery_with_two_columns_is_subquery_error():
    res = fail("SELECT (SELECT id, name FROM employees WHERE id = 1) AS x FROM employees")
    assert res.returncode == 5, res.stderr


def test_unknown_column_in_correlated_subquery_is_subquery_error():
    res = fail(
        "SELECT name FROM employees e1 WHERE salary > "
        "(SELECT AVG(salary) FROM employees e2 WHERE e2.department = e1.dept)"
    )
    assert res.returncode == 5, res.stderr
