"""Checkpoint 5: CTEs (incl. RECURSIVE), scalar / derived / correlated / EXISTS
subqueries, filtered aggregates, CTE_ERROR (code 4) and SUBQUERY_ERROR (code 5)."""
from conftest import HERE, norm, norm_rows, query_ok, read_csv, run_query

CTE = HERE / "data_cte"
NULLS = ("", "NULL", "null", "None")


def q(sql, **kw):
    return query_ok(sql, data=CTE, **kw)


def err(sql, timeout=50):
    return run_query(sql, data=CTE, timeout=timeout)


# ---------------------------------------------------------------- spec examples

def test_spec_example1_basic_cte():
    header, rows = q(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\nSELECT\n    department,\n"
        "    total_salary,\n    employee_count\nFROM dept_totals\nORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert norm_rows(rows) == [("Engineering", 470000, 5), ("Sales", 255000, 3)]


def test_spec_example2_multiple_ctes_with_in_subquery():
    header, rows = q(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 85000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL\n)\n"
        "SELECT\n    e.name,\n    e.department,\n    e.salary\nFROM high_earners e\n"
        "WHERE e.id IN (SELECT manager_id FROM managers)\nORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    # The spec's printed result omits Bob, but Bob (id 2, salary 90000 > 85000)
    # manages David, so he is both a high earner and a manager in this data.
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Frank", "Sales", 110000),
        ("Bob", "Engineering", 90000),
    ]


RECURSIVE_HIERARCHY = (
    "WITH RECURSIVE employee_hierarchy AS (\n    SELECT\n        id,\n        name,\n"
    "        manager_id,\n        department,\n        salary,\n        0 as level\n"
    "    FROM employees\n    WHERE manager_id IS NULL\n\n    UNION ALL\n\n    SELECT\n"
    "        e.id,\n        e.name,\n        e.manager_id,\n        e.department,\n"
    "        e.salary,\n        eh.level + 1\n    FROM employees e\n"
    "    JOIN employee_hierarchy eh ON e.manager_id = eh.id\n)\n"
)


def test_spec_example3_recursive_cte():
    header, rows = q(
        RECURSIVE_HIERARCHY
        + "SELECT\n    name,\n    level,\n    department,\n    salary\n"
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


def test_spec_example4_scalar_subqueries_in_select():
    header, rows = q(
        "SELECT\n    name,\n    salary,\n    (SELECT AVG(salary) FROM employees) as company_avg,\n"
        "    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more\n"
        "FROM employees e1\nORDER BY salary DESC"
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


def test_spec_example5_correlated_subquery_in_where_and_select():
    header, rows = q(
        "SELECT \n    name,\n    salary,\n    department,\n    (SELECT AVG(salary) \n"
        "     FROM employees e2 \n     WHERE e2.department = e1.department) as dept_avg\n"
        "FROM employees e1\nWHERE salary > (\n    SELECT AVG(salary) \n    FROM employees e2 \n"
        "    WHERE e2.department = e1.department\n)\nORDER BY department, salary DESC"
    )
    assert header == ["name", "salary", "department", "dept_avg"]
    assert norm_rows(rows) == [
        ("Alice", 120000, "Engineering", 94000),
        ("Charlie", 95000, "Engineering", 94000),
        ("Frank", 110000, "Sales", 85000),
    ]


def test_spec_example6_exists():
    header, rows = q(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\nWHERE EXISTS (\n"
        "    SELECT 1 \n    FROM employees e2 \n    WHERE e2.manager_id = e1.id\n)\n"
        "ORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    # The spec's printed result lists Charlie instead of David, which contradicts
    # its own data: nobody reports to Charlie (id 3), while Eve reports to David (id 4).
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Bob", "Engineering", 90000),
        ("David", "Engineering", 80000),
        ("Frank", "Sales", 110000),
    ]


def test_spec_example7_derived_table():
    header, rows = q(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n    GROUP BY department\n"
        ") dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # both ranges tie at 40000, so order between them is not asserted
    assert sorted(norm_rows(rows)) == [
        ("Engineering", 120000, 80000, 40000),
        ("Sales", 110000, 70000, 40000),
    ]


# ---------------------------------------------------------------- more CTE behaviour

def test_cte_with_column_list_renames_columns():
    header, rows = q(
        "WITH d(dept, n) AS (SELECT department, COUNT(*) FROM employees GROUP BY department) "
        "SELECT dept, n FROM d ORDER BY dept"
    )
    assert header == ["dept", "n"]
    assert norm_rows(rows) == [("Engineering", 5), ("Sales", 3)]


def test_cte_referencing_earlier_cte():
    _, rows = q(
        "WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering'), "
        "rich_eng AS (SELECT name, salary FROM eng WHERE salary >= 90000) "
        "SELECT name FROM rich_eng ORDER BY salary"
    )
    assert rows == [["Bob"], ["Charlie"], ["Alice"]]


def test_cte_joined_with_base_table():
    _, rows = q(
        "WITH totals AS (SELECT emp_id, SUM(amount) AS total FROM orders GROUP BY emp_id) "
        "SELECT e.name, t.total FROM employees e JOIN totals t ON e.id = t.emp_id "
        "ORDER BY t.total DESC"
    )
    assert norm_rows(rows) == [("Bob", 800), ("Charlie", 700), ("Grace", 300), ("Henry", 50)]


def test_cte_referenced_twice_self_join():
    _, rows = q(
        "WITH s AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name, b.name AS boss FROM s a JOIN s b ON a.manager_id = b.id "
        "WHERE a.id > 4 ORDER BY a.name"
    )
    assert rows == [["Eve", "David"], ["Grace", "Frank"], ["Henry", "Frank"]]


def test_cte_name_shadows_table():
    _, rows = q(
        "WITH employees AS (SELECT name FROM employees WHERE department = 'Sales') "
        "SELECT COUNT(*) AS n FROM employees"
    )
    assert norm_rows(rows) == [(3,)]


def test_cte_result_written_to_csv(tmp_out):
    q(
        "WITH t AS (SELECT department, MAX(salary) AS m FROM employees GROUP BY department) "
        "SELECT department, m FROM t ORDER BY department",
        out=tmp_out,
    )
    h, r = read_csv(tmp_out)
    assert h == ["department", "m"]
    assert [(x[0], norm(x[1])) for x in r] == [("Engineering", 120000), ("Sales", 110000)]


def test_cte_from_sql_file(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text(
        "WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')\n"
        "SELECT name FROM s ORDER BY salary DESC\n"
    )
    _, rows = q(str(f))
    assert rows == [["Frank"], ["Grace"], ["Henry"]]


# ---------------------------------------------------------------- recursive CTEs

def test_recursive_counter_with_termination():
    header, rows = q(
        "WITH RECURSIVE nums AS ("
        " SELECT id AS n FROM employees WHERE id = 1"
        " UNION ALL"
        " SELECT n + 1 FROM nums WHERE n < 5"
        ") SELECT n FROM nums ORDER BY n"
    )
    assert header == ["n"]
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,), (5,)]


def test_recursive_union_distinct_terminates_on_cycle():
    _, rows = q(
        "WITH RECURSIVE reach AS ("
        " SELECT dst AS node FROM edges WHERE src = 1"
        " UNION"
        " SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node"
        ") SELECT node FROM reach ORDER BY node"
    )
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,)]


def test_recursive_result_aggregated():
    _, rows = q(
        RECURSIVE_HIERARCHY
        + "SELECT department, MAX(level) AS depth, COUNT(*) AS n FROM employee_hierarchy "
        "GROUP BY department ORDER BY department"
    )
    assert norm_rows(rows) == [("Engineering", 3, 5), ("Sales", 1, 3)]


def test_recursive_cte_with_column_list():
    header, rows = q(
        "WITH RECURSIVE up(id, mgr) AS ("
        " SELECT id, manager_id FROM employees WHERE id = 5"
        " UNION ALL"
        " SELECT e.id, e.manager_id FROM employees e JOIN up ON e.id = up.mgr"
        ") SELECT id FROM up ORDER BY id"
    )
    assert header == ["id"]
    assert norm_rows(rows) == [(1,), (2,), (4,), (5,)]


# ---------------------------------------------------------------- subqueries

def test_scalar_subquery_in_where_uncorrelated():
    _, rows = q(
        "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    )
    assert rows == [["Alice"]]


def test_scalar_subquery_empty_result_is_null():
    _, rows = q(
        "SELECT name, (SELECT salary FROM employees x WHERE x.id = 999) AS s "
        "FROM employees WHERE id = 1"
    )
    assert len(rows) == 1 and rows[0][0] == "Alice"
    assert rows[0][1] in NULLS


def test_scalar_subquery_in_having():
    _, rows = q(
        "SELECT department, AVG(salary) AS a FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert norm_rows(rows) == [("Engineering", 94000)]


def test_scalar_subquery_in_arithmetic_expression():
    _, rows = q(
        "SELECT name, salary - (SELECT MIN(salary) FROM employees) AS above_min "
        "FROM employees WHERE department = 'Sales' ORDER BY name"
    )
    assert norm_rows(rows) == [("Frank", 40000), ("Grace", 5000), ("Henry", 0)]


def test_not_exists_correlated():
    _, rows = q(
        "SELECT name FROM employees e1 WHERE NOT EXISTS "
        "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY name"
    )
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_exists_uncorrelated_true_and_false():
    _, rows = q(
        "SELECT COUNT(*) AS n FROM employees WHERE EXISTS (SELECT 1 FROM orders WHERE amount > 600)"
    )
    assert norm_rows(rows) == [(8,)]
    _, rows = q(
        "SELECT COUNT(*) AS n FROM employees WHERE EXISTS (SELECT 1 FROM orders WHERE amount > 6000)"
    )
    assert norm_rows(rows) == [(0,)]


def test_in_subquery_against_other_table():
    _, rows = q(
        "SELECT name FROM employees WHERE id IN "
        "(SELECT emp_id FROM orders WHERE status = 'active') ORDER BY name"
    )
    assert rows == [["Bob"], ["Charlie"], ["Grace"]]


def test_not_in_subquery():
    _, rows = q(
        "SELECT name FROM employees WHERE id NOT IN (SELECT emp_id FROM orders) ORDER BY id"
    )
    assert rows == [["Alice"], ["David"], ["Eve"], ["Frank"]]


def test_correlated_subquery_against_other_table():
    _, rows = q(
        "SELECT e.name, (SELECT COUNT(*) FROM orders o WHERE o.emp_id = e.id) AS n "
        "FROM employees e WHERE e.department = 'Sales' ORDER BY e.name"
    )
    assert norm_rows(rows) == [("Frank", 0), ("Grace", 2), ("Henry", 1)]


def test_derived_table_joined_to_table():
    _, rows = q(
        "SELECT e.name, d.avg_sal FROM employees e "
        "JOIN (SELECT department, AVG(salary) AS avg_sal FROM employees GROUP BY department) d "
        "ON e.department = d.department WHERE e.manager_id IS NULL ORDER BY e.name"
    )
    assert norm_rows(rows) == [("Alice", 94000), ("Frank", 85000)]


def test_derived_table_with_as_alias_and_where():
    _, rows = q(
        "SELECT t.name FROM (SELECT name, salary FROM employees WHERE department = 'Engineering') "
        "AS t WHERE t.salary < 90000 ORDER BY t.name"
    )
    assert rows == [["David"], ["Eve"]]


def test_subquery_inside_cte():
    _, rows = q(
        "WITH above AS (SELECT name, salary FROM employees "
        "WHERE salary > (SELECT AVG(salary) FROM employees)) "
        "SELECT name FROM above ORDER BY salary DESC"
    )
    assert rows == [["Alice"], ["Frank"], ["Charlie"]]


# ---------------------------------------------------------------- filtered aggregates

def test_count_star_filter():
    header, rows = q(
        "SELECT COUNT(*) FILTER (WHERE status = 'active') AS active, "
        "COUNT(*) FILTER (WHERE status = 'cancelled') AS cancelled, COUNT(*) AS total FROM orders"
    )
    assert header == ["active", "cancelled", "total"]
    assert norm_rows(rows) == [(3, 3, 6)]


def test_sum_filter_with_group_by():
    _, rows = q(
        "SELECT emp_id, SUM(amount) FILTER (WHERE status = 'active') AS active_amt, "
        "SUM(amount) AS all_amt FROM orders GROUP BY emp_id ORDER BY emp_id"
    )
    got = [(norm(r[0]), None if r[1] in NULLS else norm(r[1]), norm(r[2])) for r in rows]
    assert got == [(2, 500, 800), (3, 700, 700), (7, 200, 300), (8, None, 50)]


def test_filtered_aggregate_in_cte():
    _, rows = q(
        "WITH s AS (SELECT department, COUNT(*) FILTER (WHERE salary >= 90000) AS hi "
        "FROM employees GROUP BY department) SELECT department, hi FROM s ORDER BY department"
    )
    assert norm_rows(rows) == [("Engineering", 3), ("Sales", 1)]


# ---------------------------------------------------------------- errors

def test_scalar_subquery_multiple_rows_in_select_exit_5():
    res = err("SELECT name, (SELECT salary FROM employees) AS s FROM employees")
    assert res.returncode == 5, res.stderr
    assert "| s" not in res.stdout


def test_scalar_subquery_multiple_rows_in_where_exit_5():
    res = err("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)")
    assert res.returncode == 5, res.stderr


def test_recursive_depth_exceeded_exit_4():
    res = err(
        "WITH RECURSIVE inf AS ("
        " SELECT id AS n FROM employees WHERE id = 1"
        " UNION ALL"
        " SELECT n + 1 FROM inf"
        ") SELECT n FROM inf"
    )
    assert res.returncode == 4, res.stderr
    assert "| n" not in res.stdout


def test_invalid_cte_syntax_missing_parentheses_exit_4():
    res = err("WITH x AS SELECT * FROM employees SELECT * FROM x")
    assert res.returncode == 4, res.stderr


def test_invalid_cte_syntax_missing_main_query_exit_4():
    res = err("WITH x AS (SELECT * FROM employees)")
    assert res.returncode == 4, res.stderr
