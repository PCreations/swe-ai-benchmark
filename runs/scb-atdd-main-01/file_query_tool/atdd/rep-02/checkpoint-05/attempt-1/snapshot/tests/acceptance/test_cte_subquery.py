"""Acceptance tests: CTEs (incl. recursive), subqueries and FILTER aggregates."""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
CD = HERE / "data_cte"
TIMEOUT = 50


def run(sql, data=CD, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_md(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    sep = _cells(lines[1])
    assert all(c and set(c) <= set("-:") for c in sep), f"bad separator:\n{stdout}"
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} vs {header}"
    return header, rows


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def close(a, b):
    return abs(float(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))


def assert_error(sql, code):
    res = run(sql)
    assert res.returncode == code, (
        f"expected exit code {code}, got rc={res.returncode}\n"
        f"stdout:{res.stdout}\nstderr:{res.stderr}"
    )
    assert res.stderr.strip(), "expected an error message on stderr"


# ------------------------------------------------------------- spec examples


def test_spec_example_basic_cte():
    header, rows = query(
        "WITH dept_totals AS (\n    SELECT\n        department,\n"
        "        SUM(salary) as total_salary,\n        COUNT(*) as employee_count\n"
        "    FROM employees\n    GROUP BY department\n)\nSELECT\n    department,\n"
        "    total_salary,\n    employee_count\nFROM dept_totals\n"
        "ORDER BY total_salary DESC"
    )
    assert header == ["department", "total_salary", "employee_count"]
    assert rows == [["Engineering", "470000", "5"], ["Sales", "255000", "3"]]


def test_spec_example_multiple_ctes():
    header, rows = query(
        "WITH high_earners AS (\n    SELECT * FROM employees WHERE salary > 85000\n),\n"
        "managers AS (\n    SELECT DISTINCT manager_id FROM employees "
        "WHERE manager_id IS NOT NULL\n)\nSELECT\n    e.name,\n    e.department,\n"
        "    e.salary\nFROM high_earners e\n"
        "WHERE e.id IN (SELECT manager_id FROM managers)\nORDER BY e.salary DESC"
    )
    assert header == ["name", "department", "salary"]
    # The spec example output omits Bob, but per its own data Bob (id 2, salary
    # 90000 > 85000) manages David (see Example 3's hierarchy), so he qualifies.
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Frank", "Sales", "110000"],
        ["Bob", "Engineering", "90000"],
    ]


def test_spec_example_recursive_cte():
    header, rows = query(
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


def test_spec_example_scalar_subquery():
    header, rows = query(
        "SELECT\n    name,\n    salary,\n    (SELECT AVG(salary) FROM employees) as company_avg,\n"
        "    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) "
        "as people_earning_more\nFROM employees e1\nORDER BY salary DESC"
    )
    assert header == ["name", "salary", "company_avg", "people_earning_more"]
    expected = [
        ("Alice", "120000", "0"), ("Frank", "110000", "1"), ("Charlie", "95000", "2"),
        ("Bob", "90000", "3"), ("Eve", "85000", "4"), ("David", "80000", "5"),
        ("Grace", "75000", "6"), ("Henry", "70000", "7"),
    ]
    assert len(rows) == len(expected)
    for row, (n, s, more) in zip(rows, expected):
        assert row[0] == n and row[1] == s and row[3] == more, row
        assert close(row[2], 90625), row


def test_spec_example_correlated_subquery():
    header, rows = query(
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
    assert close(rows[0][3], 94000) and close(rows[1][3], 94000)
    assert close(rows[2][3], 85000)


def test_spec_example_exists_subquery():
    header, rows = query(
        "SELECT \n    name,\n    department,\n    salary\nFROM employees e1\n"
        "WHERE EXISTS (\n    SELECT 1 \n    FROM employees e2 \n"
        "    WHERE e2.manager_id = e1.id\n)\nORDER BY department, name"
    )
    assert header == ["name", "department", "salary"]
    # The spec example output lists Charlie, but per its own data Charlie has no
    # reports while David manages Eve (manager_id 4; see Example 3's hierarchy).
    assert rows == [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["David", "Engineering", "80000"],
        ["Frank", "Sales", "110000"],
    ]


def test_spec_example_derived_table():
    header, rows = query(
        "SELECT\n    dept_name,\n    max_salary,\n    min_salary,\n"
        "    max_salary - min_salary as salary_range\nFROM (\n    SELECT\n"
        "        department as dept_name,\n        MAX(salary) as max_salary,\n"
        "        MIN(salary) as min_salary\n    FROM employees\n"
        "    GROUP BY department\n) dept_stats\nORDER BY salary_range DESC"
    )
    assert header == ["dept_name", "max_salary", "min_salary", "salary_range"]
    assert sorted(rows) == [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ]


# ------------------------------------------------------------------- CTEs


def test_cte_with_column_list():
    header, rows = query(
        "WITH t(dept, n) AS (SELECT department, COUNT(*) FROM employees "
        "GROUP BY department) SELECT dept, n FROM t ORDER BY dept"
    )
    assert header == ["dept", "n"]
    assert rows == [["Engineering", "5"], ["Sales", "3"]]


def test_cte_referencing_previous_cte():
    header, rows = query(
        "WITH a AS (SELECT department, salary FROM employees WHERE salary >= 90000), "
        "b AS (SELECT department, COUNT(*) AS c FROM a GROUP BY department) "
        "SELECT department, c FROM b ORDER BY department"
    )
    assert header == ["department", "c"]
    assert rows == [["Engineering", "3"], ["Sales", "1"]]


def test_cte_joined_with_base_table():
    header, rows = query(
        "WITH task_totals AS (SELECT owner_id, SUM(points) AS pts FROM tasks "
        "GROUP BY owner_id) "
        "SELECT e.name, t.pts FROM employees e JOIN task_totals t "
        "ON e.id = t.owner_id ORDER BY t.pts DESC, e.name"
    )
    assert header == ["name", "pts"]
    assert rows == [
        ["Alice", "10"], ["Bob", "8"], ["David", "8"], ["Henry", "4"], ["Grace", "3"],
    ]


def test_cte_referenced_twice_self_join():
    header, rows = query(
        "WITH s AS (SELECT id, name, manager_id FROM employees) "
        "SELECT a.name, b.name AS manager FROM s a JOIN s b ON a.manager_id = b.id "
        "ORDER BY a.id"
    )
    assert header == ["name", "manager"]
    assert rows == [
        ["Bob", "Alice"], ["Charlie", "Alice"], ["David", "Bob"],
        ["Eve", "David"], ["Grace", "Frank"], ["Henry", "Frank"],
    ]


def test_window_function_over_cte():
    header, rows = query(
        "WITH d AS (SELECT department, SUM(salary) AS total FROM employees "
        "GROUP BY department) "
        "SELECT department, RANK() OVER (ORDER BY total DESC) AS r FROM d ORDER BY r"
    )
    assert header == ["department", "r"]
    assert rows == [["Engineering", "1"], ["Sales", "2"]]


def test_cte_result_written_to_out_file(tmp_path):
    out = tmp_path / "res.csv"
    res = run(
        "WITH s AS (SELECT department, COUNT(*) AS n FROM employees "
        "GROUP BY department) SELECT department, n FROM s ORDER BY department",
        out=out,
    )
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        assert list(csv.reader(f)) == [
            ["department", "n"], ["Engineering", "5"], ["Sales", "3"],
        ]


# --------------------------------------------------------- recursive CTEs


def test_recursive_counter_with_column_list():
    header, rows = query(
        "WITH RECURSIVE nums(n) AS (SELECT id FROM employees WHERE id = 1 "
        "UNION ALL SELECT n + 1 FROM nums WHERE n < 10) "
        "SELECT COUNT(*) AS c, SUM(n) AS s, MAX(n) AS m FROM nums"
    )
    assert header == ["c", "s", "m"]
    assert rows == [["10", "55", "10"]]


def test_recursive_union_distinct_terminates_on_cycle():
    header, rows = query(
        "WITH RECURSIVE reach(node) AS ("
        "SELECT dst FROM edges WHERE src = 1 "
        "UNION "
        "SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node) "
        "SELECT node FROM reach ORDER BY node"
    )
    assert header == ["node"]
    assert rows == [["1"], ["2"], ["3"], ["4"]]


def test_recursive_subordinates_of_one_manager():
    header, rows = query(
        "WITH RECURSIVE sub AS ("
        "SELECT id, name FROM employees WHERE id = 2 "
        "UNION ALL "
        "SELECT e.id, e.name FROM employees e JOIN sub s ON e.manager_id = s.id) "
        "SELECT name FROM sub ORDER BY id"
    )
    assert header == ["name"]
    assert rows == [["Bob"], ["David"], ["Eve"]]


# ------------------------------------------------------------- subqueries


def test_uncorrelated_scalar_subquery_in_where():
    header, rows = query(
        "SELECT name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees) "
        "ORDER BY name"
    )
    assert header == ["name"]
    assert rows == [["Alice"], ["Charlie"], ["Frank"]]


def test_scalar_subquery_in_having():
    header, rows = query(
        "SELECT department, COUNT(*) AS n FROM employees GROUP BY department "
        "HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"
    )
    assert header == ["department", "n"]
    assert rows == [["Engineering", "5"]]


def test_scalar_subquery_with_no_rows_is_null():
    header, rows = query(
        "SELECT e.name, (SELECT t.points FROM tasks t WHERE t.owner_id = e.id "
        "AND t.status = 'blocked') AS bp FROM employees e WHERE e.id >= 7 ORDER BY e.id"
    )
    assert header == ["name", "bp"]
    assert rows == [["Grace", "NULL"], ["Henry", "4"]]


def test_not_exists_subquery():
    header, rows = query(
        "SELECT name FROM employees e WHERE NOT EXISTS "
        "(SELECT 1 FROM tasks t WHERE t.owner_id = e.id) ORDER BY id"
    )
    assert header == ["name"]
    assert rows == [["Charlie"], ["Eve"], ["Frank"]]


def test_in_subquery_against_base_table():
    header, rows = query(
        "SELECT name FROM employees WHERE id IN "
        "(SELECT owner_id FROM tasks WHERE status = 'active') ORDER BY id"
    )
    assert header == ["name"]
    assert rows == [["Bob"], ["David"], ["Grace"]]


def test_not_in_subquery():
    header, rows = query(
        "SELECT name FROM employees WHERE id NOT IN "
        "(SELECT owner_id FROM tasks) ORDER BY id"
    )
    assert header == ["name"]
    assert rows == [["Charlie"], ["Eve"], ["Frank"]]


def test_derived_table_joined_with_base_table():
    header, rows = query(
        "SELECT e.name FROM employees e JOIN "
        "(SELECT department, AVG(salary) AS avg_sal FROM employees GROUP BY department) d "
        "ON e.department = d.department WHERE e.salary < d.avg_sal ORDER BY e.name"
    )
    assert header == ["name"]
    assert rows == [["Bob"], ["David"], ["Eve"], ["Grace"], ["Henry"]]


def test_nested_derived_tables():
    header, rows = query(
        "SELECT COUNT(*) AS n FROM (SELECT department FROM "
        "(SELECT * FROM employees WHERE salary > 80000) x) y"
    )
    assert header == ["n"]
    assert rows == [["5"]]


def test_correlated_count_subquery_in_select():
    header, rows = query(
        "SELECT m.name, (SELECT COUNT(*) FROM employees r WHERE r.manager_id = m.id) "
        "AS reports FROM employees m WHERE m.department = 'Sales' ORDER BY m.id"
    )
    assert header == ["name", "reports"]
    assert rows == [["Frank", "2"], ["Grace", "0"], ["Henry", "0"]]


# ------------------------------------------------------- FILTER aggregates


def test_filter_aggregates_grouped():
    header, rows = query(
        "SELECT department, COUNT(*) AS n, "
        "COUNT(*) FILTER (WHERE salary > 85000) AS hi, "
        "SUM(salary) FILTER (WHERE manager_id IS NOT NULL) AS sub "
        "FROM employees GROUP BY department ORDER BY department"
    )
    assert header == ["department", "n", "hi", "sub"]
    assert rows == [["Engineering", "5", "3", "350000"], ["Sales", "3", "1", "145000"]]


def test_filter_aggregates_ungrouped():
    header, rows = query(
        "SELECT COUNT(*) FILTER (WHERE status = 'active') AS active, "
        "SUM(points) FILTER (WHERE status = 'done') AS done_pts, "
        "COUNT(*) FILTER (WHERE status = 'missing') AS none_cnt FROM tasks"
    )
    assert header == ["active", "done_pts", "none_cnt"]
    assert rows == [["3", "17", "0"]]


# ------------------------------------------------------------------ errors


def test_scalar_subquery_multiple_rows_error():
    assert_error("SELECT name, (SELECT id FROM tasks) AS x FROM employees", 5)


def test_recursive_depth_exceeded_error():
    assert_error(
        "WITH RECURSIVE r(n) AS (SELECT id FROM employees WHERE id = 1 "
        "UNION ALL SELECT n + 1 FROM r) SELECT COUNT(*) FROM r",
        4,
    )


def test_cyclic_cte_reference_error():
    assert_error(
        "WITH a AS (SELECT * FROM b), b AS (SELECT * FROM a) SELECT * FROM a", 4
    )


def test_invalid_cte_syntax_error():
    assert_error("WITH x AS SELECT * FROM employees SELECT * FROM x", 4)
