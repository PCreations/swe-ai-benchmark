"""Checkpoint 5: CTEs (plain + recursive), subqueries (scalar, derived,
correlated, EXISTS, IN), filtered aggregates, plus CTE_ERROR (exit 4) and
SUBQUERY_ERROR (exit 5) handling."""
import csv

from test_query_files import HERE, norm_rows, query_ok, run

CTE = HERE / "data_cte"


def q(sql):
    return query_ok(sql, data=CTE)


# ------------------------------------------------------------ spec examples
def test_spec_basic_cte():
    header, rows = q(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\n"
        "SELECT\n    department,\n    total_salary,\n    employee_count\n"
        "FROM dept_totals\nORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert norm_rows(rows) == [("Engineering", 470000, 5), ("Sales", 255000, 3)]


def test_spec_multiple_ctes():
    header, rows = q(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 85000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL\n)\n"
        "SELECT\n    e.name,\n    e.department,\n    e.salary\n"
        "FROM high_earners e\nWHERE e.id IN (SELECT manager_id FROM managers)\n"
        "ORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    # The spec's printed result omits Bob, but with the spec's own data Bob
    # (id 2, salary 90000 > 85000) is David's manager, so standard SQL
    # semantics include him.
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Frank", "Sales", 110000),
        ("Bob", "Engineering", 90000),
    ]


def test_spec_recursive_cte():
    header, rows = q(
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


def test_spec_scalar_subquery():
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


def test_spec_correlated_subquery():
    header, rows = q(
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
    header, rows = q(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\n"
        "WHERE EXISTS (\n    SELECT 1 \n    FROM employees e2 \n    WHERE e2.manager_id = e1.id\n)\n"
        "ORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    # The spec's printed result lists Charlie instead of David, but in the
    # spec's own data nobody reports to Charlie (id 3) while Eve reports to
    # David (id 4); standard EXISTS semantics are asserted here.
    assert norm_rows(rows) == [
        ("Alice", "Engineering", 120000),
        ("Bob", "Engineering", 90000),
        ("David", "Engineering", 80000),
        ("Frank", "Sales", 110000),
    ]


def test_spec_derived_table():
    header, rows = q(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n    GROUP BY department\n"
        ") dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    # both ranges are 40000, so order between them is unspecified
    assert sorted(norm_rows(rows)) == [
        ("Engineering", 120000, 80000, 40000),
        ("Sales", 110000, 70000, 40000),
    ]


# ------------------------------------------------------------ additional behavior
def test_cte_with_column_list():
    header, rows = q(
        "WITH d (dept, n) AS (SELECT department, COUNT(*) FROM employees GROUP BY department)\n"
        "SELECT dept, n FROM d ORDER BY dept"
    )
    assert header == ["dept", "n"]
    assert norm_rows(rows) == [("Engineering", 5), ("Sales", 3)]


def test_cte_references_earlier_cte():
    header, rows = q(
        "WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering'),\n"
        "rich_eng AS (SELECT name, salary FROM eng WHERE salary >= 90000)\n"
        "SELECT name FROM rich_eng ORDER BY salary"
    )
    assert header == ["name"]
    assert rows == [["Bob"], ["Charlie"], ["Alice"]]


def test_cte_joined_with_base_table():
    header, rows = q(
        "WITH mgr AS (SELECT id, name FROM employees WHERE manager_id IS NULL)\n"
        "SELECT e.name, m.name AS boss FROM employees e JOIN mgr m ON e.manager_id = m.id\n"
        "ORDER BY e.name"
    )
    assert header == ["name", "boss"]
    assert rows == [["Bob", "Alice"], ["Charlie", "Alice"], ["Grace", "Frank"], ["Henry", "Frank"]]


def test_recursive_union_distinct_terminates_on_cycle():
    header, rows = q(
        "WITH RECURSIVE reach AS (\n"
        "    SELECT dst AS n FROM edges WHERE src = 1\n"
        "    UNION\n"
        "    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.n\n"
        ")\nSELECT n FROM reach ORDER BY n"
    )
    assert header == ["n"]
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,)]


def test_recursive_counter_with_where_bound():
    header, rows = q(
        "WITH RECURSIVE c AS (\n"
        "    SELECT 1 AS x FROM employees WHERE id = 1\n"
        "    UNION ALL\n"
        "    SELECT x + 1 FROM c WHERE x < 5\n"
        ")\nSELECT x FROM c ORDER BY x"
    )
    assert header == ["x"]
    assert norm_rows(rows) == [(1,), (2,), (3,), (4,), (5,)]


def test_not_exists_subquery():
    header, rows = q(
        "SELECT name FROM employees e1\n"
        "WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)\n"
        "ORDER BY name"
    )
    assert header == ["name"]
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_not_in_subquery():
    header, rows = q(
        "SELECT name FROM employees\n"
        "WHERE id NOT IN (SELECT manager_id FROM employees WHERE manager_id IS NOT NULL)\n"
        "ORDER BY name"
    )
    assert header == ["name"]
    assert rows == [["Charlie"], ["Eve"], ["Grace"], ["Henry"]]


def test_scalar_subquery_in_having():
    header, rows = q(
        "SELECT department, AVG(salary) AS a FROM employees GROUP BY department\n"
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert header == ["department", "a"]
    assert norm_rows(rows) == [("Engineering", 94000)]


def test_scalar_subquery_empty_is_null():
    header, rows = q(
        "SELECT name, (SELECT e2.name FROM employees e2 WHERE e2.id = e1.manager_id) AS boss\n"
        "FROM employees e1 WHERE e1.id IN (1, 2) ORDER BY e1.id"
    )
    assert header == ["name", "boss"]
    assert rows[1] == ["Bob", "Alice"]
    assert rows[0][0] == "Alice"
    assert rows[0][1] in ("", "NULL")


def test_scalar_subquery_in_where_uncorrelated():
    header, rows = q(
        "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    )
    assert header == ["name"]
    assert rows == [["Alice"]]


def test_derived_table_with_where_on_outer():
    header, rows = q(
        "SELECT t.name, t.dbl FROM (SELECT name, salary * 2 AS dbl FROM employees) AS t\n"
        "WHERE t.dbl > 200000 ORDER BY t.dbl DESC"
    )
    assert header == ["name", "dbl"]
    assert norm_rows(rows) == [("Alice", 240000), ("Frank", 220000)]


def test_filtered_aggregates():
    header, rows = q(
        "SELECT department,\n"
        "    COUNT(*) FILTER (WHERE salary > 85000) AS high,\n"
        "    SUM(salary) FILTER (WHERE salary <= 85000) AS low_total,\n"
        "    COUNT(*) AS total\n"
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "high", "low_total", "total"]
    assert norm_rows(rows) == [("Engineering", 3, 165000, 5), ("Sales", 1, 145000, 3)]


def test_filtered_aggregate_without_group_by():
    header, rows = q(
        "SELECT COUNT(*) FILTER (WHERE department = 'Sales') AS sales_n,\n"
        "       MAX(salary) FILTER (WHERE department = 'Sales') AS sales_max\n"
        "FROM employees"
    )
    assert header == ["sales_n", "sales_max"]
    assert norm_rows(rows) == [(3, 110000)]


def test_cte_output_to_csv(tmp_path):
    out = tmp_path / "o.csv"
    query_ok(
        "WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')\n"
        "SELECT name FROM s ORDER BY salary DESC",
        data=CTE, out=out,
    )
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data == [["name"], ["Frank"], ["Grace"], ["Henry"]]


# ------------------------------------------------------------ errors
def _error(sql, code):
    res = run(sql, data=CTE)
    assert res.returncode == code, (res.returncode, res.stdout, res.stderr)
    assert res.stderr.strip()
    assert "|" not in res.stdout
    return res


def test_scalar_subquery_multiple_rows_is_error():
    _error("SELECT name, (SELECT salary FROM employees) AS s FROM employees", 5)


def test_scalar_subquery_multiple_rows_in_where_is_error():
    _error("SELECT name FROM employees WHERE salary = (SELECT salary FROM employees)", 5)


def test_recursive_depth_exceeded_is_error():
    _error(
        "WITH RECURSIVE r AS (\n"
        "    SELECT 1 AS x FROM employees WHERE id = 1\n"
        "    UNION ALL\n"
        "    SELECT x + 1 FROM r\n"
        ")\nSELECT x FROM r",
        4,
    )


def test_cte_missing_parentheses_is_syntax_error():
    _error("WITH t AS SELECT * FROM employees SELECT * FROM t", 4)


def test_cte_missing_main_query_is_error():
    _error("WITH t AS (SELECT * FROM employees)", 4)


def test_mutually_referencing_ctes_is_cyclic_error():
    res = _error(
        "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a", 4)
    assert "CYCLIC_REFERENCE" in res.stderr


def test_unknown_name_with_ctes_is_cte_not_found():
    res = _error("WITH a AS (SELECT id FROM employees) SELECT * FROM missing_cte", 4)
    assert "CTE_NOT_FOUND" in res.stderr


def test_scalar_subquery_multiple_columns_is_error():
    _error("SELECT (SELECT id, name FROM employees WHERE id = 1) AS x FROM employees", 5)


def test_outer_query_cannot_reference_subquery_alias():
    _error(
        "SELECT e2.name FROM employees e1\n"
        "WHERE EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)",
        5,
    )


def test_recursive_cte_with_column_list_and_no_from_anchor():
    header, rows = q(
        "WITH RECURSIVE t (n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t WHERE n < 3)\n"
        "SELECT n FROM t ORDER BY n"
    )
    assert header == ["n"]
    assert norm_rows(rows) == [(1,), (2,), (3,)]
