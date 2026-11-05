"""Acceptance tests for CTEs, subqueries and filtered aggregates (checkpoint 5).

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
CTE = HERE / "data" / "cte"


# --------------------------------------------------------------------------- helpers
def run(sql, data=CTE, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(ROOT))


def parse_markdown(text):
    lines = [l.strip() for l in text.splitlines() if l.strip().startswith("|")]
    assert lines, "no markdown table found in stdout:\n" + text
    table = []
    for body in lines:
        body = body[1:]
        if body.endswith("|"):
            body = body[:-1]
        table.append([c.strip() for c in body.split("|")])
    assert len(table) >= 2, "missing separator row"
    sep = table[1]
    assert all(c and set(c) <= set(":-") and "-" in c for c in sep), "bad separator row: %r" % (sep,)
    return table[0], table[2:]


def norm(cell):
    try:
        return round(float(cell), 6)
    except (TypeError, ValueError):
        return cell


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=CTE):
    res = run(sql, data=data)
    assert res.returncode == 0, "exit %s\nstdout:\n%s\nstderr:\n%s" % (res.returncode, res.stdout, res.stderr)
    return parse_markdown(res.stdout)


def assert_ordered(sql, header, rows, data=CTE):
    h, r = query(sql, data)
    assert h == header
    assert norm_rows(r) == norm_rows(rows)


def assert_unordered(sql, header, rows, data=CTE):
    h, r = query(sql, data)
    assert h == header
    assert sorted(norm_rows(r), key=repr) == sorted(norm_rows(rows), key=repr)


# --------------------------------------------------------------------------- spec examples
def test_spec_example1_basic_cte():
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
    assert_ordered(sql, ["department", "total_salary", "employee_count"], [
        ["Engineering", "470000", "5"],
        ["Sales", "255000", "3"],
    ])


def test_spec_example2_multiple_ctes_and_in_subquery():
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
    assert_ordered(sql, ["name", "department", "salary"], [
        ["Alice", "Engineering", "120000"],
        ["Frank", "Sales", "110000"],
    ])


def test_spec_example3_recursive_cte():
    sql = """WITH RECURSIVE employee_hierarchy AS (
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
    assert_ordered(sql, ["name", "level", "department", "salary"], [
        ["Alice", "0", "Engineering", "120000"],
        ["Bob", "1", "Engineering", "90000"],
        ["Charlie", "1", "Engineering", "95000"],
        ["David", "2", "Engineering", "80000"],
        ["Eve", "3", "Engineering", "85000"],
        ["Frank", "0", "Sales", "110000"],
        ["Grace", "1", "Sales", "75000"],
        ["Henry", "1", "Sales", "70000"],
    ])


def test_spec_example4_scalar_subqueries_in_select():
    sql = """SELECT
    name,
    salary,
    (SELECT AVG(salary) FROM employees) as company_avg,
    (SELECT COUNT(*) FROM employees e2 WHERE e2.salary > e1.salary) as people_earning_more
FROM employees e1
ORDER BY salary DESC"""
    assert_ordered(sql, ["name", "salary", "company_avg", "people_earning_more"], [
        ["Alice", "120000", "90625", "0"],
        ["Frank", "110000", "90625", "1"],
        ["Charlie", "95000", "90625", "2"],
        ["Bob", "90000", "90625", "3"],
        ["Eve", "85000", "90625", "4"],
        ["David", "80000", "90625", "5"],
        ["Grace", "75000", "90625", "6"],
        ["Henry", "70000", "90625", "7"],
    ])


def test_spec_example5_correlated_subquery():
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
    assert_ordered(sql, ["name", "salary", "department", "dept_avg"], [
        ["Alice", "120000", "Engineering", "94000.0"],
        ["Charlie", "95000", "Engineering", "94000.0"],
        ["Frank", "110000", "Sales", "85000.0"],
    ])


def test_spec_example6_exists():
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
    assert_ordered(sql, ["name", "department", "salary"], [
        ["Alice", "Engineering", "120000"],
        ["Bob", "Engineering", "90000"],
        ["Charlie", "Engineering", "95000"],
        ["Frank", "Sales", "110000"],
    ])


def test_spec_example7_derived_table():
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
    # both ranges are 40000, so the relative order is a tie
    assert_unordered(sql, ["dept_name", "max_salary", "min_salary", "salary_range"], [
        ["Engineering", "120000", "80000", "40000"],
        ["Sales", "110000", "70000", "40000"],
    ])


def test_sql_from_file(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text("WITH s AS (SELECT name, salary FROM employees WHERE department = 'Sales')\n"
                 "SELECT name FROM s ORDER BY salary DESC")
    assert_ordered(f, ["name"], [["Frank"], ["Grace"], ["Henry"]])


def test_cte_result_written_to_out_file(tmp_path):
    out = tmp_path / "o.csv"
    res = run("WITH t AS (SELECT department, COUNT(*) AS n FROM employees GROUP BY department) "
              "SELECT department, n FROM t ORDER BY department", out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows == [["department", "n"], ["Engineering", "5"], ["Sales", "3"]]


# --------------------------------------------------------------------------- CTE features
def test_cte_column_list_renames_columns():
    sql = """WITH d (dept, total) AS (
    SELECT department, SUM(salary) FROM employees GROUP BY department
)
SELECT dept, total FROM d ORDER BY dept"""
    assert_ordered(sql, ["dept", "total"], [["Engineering", "470000"], ["Sales", "255000"]])


def test_cte_references_earlier_cte():
    sql = """WITH eng AS (SELECT * FROM employees WHERE department = 'Engineering'),
     rich_eng AS (SELECT name, salary FROM eng WHERE salary >= 90000)
SELECT name FROM rich_eng ORDER BY salary"""
    assert_ordered(sql, ["name"], [["Bob"], ["Charlie"], ["Alice"]])


def test_cte_referenced_twice_with_join():
    sql = """WITH e AS (SELECT id, name, manager_id FROM employees)
SELECT a.name AS emp, b.name AS boss
FROM e a JOIN e b ON a.manager_id = b.id
ORDER BY a.id"""
    assert_ordered(sql, ["emp", "boss"], [
        ["Bob", "Alice"], ["Charlie", "Alice"], ["David", "Bob"], ["Eve", "David"],
        ["Grace", "Frank"], ["Henry", "Frank"],
    ])


def test_cte_joined_with_real_table():
    sql = """WITH totals AS (SELECT owner_id, SUM(budget) AS b FROM projects GROUP BY owner_id)
SELECT e.name, t.b FROM employees e JOIN totals t ON e.id = t.owner_id ORDER BY e.name"""
    assert_ordered(sql, ["name", "b"], [["Bob", "150"], ["Charlie", "200"], ["Grace", "30"]])


def test_cte_shadows_table_of_same_name():
    sql = """WITH employees AS (SELECT name FROM employees WHERE department = 'Sales')
SELECT COUNT(*) AS n FROM employees"""
    assert_ordered(sql, ["n"], [["3"]])


def test_lowercase_with_keywords():
    sql = """with t as (select name, salary from employees where salary < 80000)
select name from t order by name"""
    assert_ordered(sql, ["name"], [["Grace"], ["Henry"]])


def test_cte_with_window_function():
    sql = """WITH r AS (
    SELECT name, department, RANK() OVER (PARTITION BY department ORDER BY salary DESC) AS rk
    FROM employees
)
SELECT name, department FROM r WHERE rk = 1 ORDER BY department"""
    assert_ordered(sql, ["name", "department"], [["Alice", "Engineering"], ["Frank", "Sales"]])


# --------------------------------------------------------------------------- recursive CTEs
def test_recursive_counter_with_termination_condition():
    sql = """WITH RECURSIVE nums AS (
    SELECT id AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM nums WHERE n < 5
)
SELECT n FROM nums ORDER BY n"""
    assert_ordered(sql, ["n"], [["1"], ["2"], ["3"], ["4"], ["5"]])


def test_recursive_path_accumulation():
    sql = """WITH RECURSIVE chain AS (
    SELECT id, name, 1 AS depth FROM employees WHERE name = 'Eve'
    UNION ALL
    SELECT m.id, m.name, c.depth + 1
    FROM employees m JOIN employees x ON x.manager_id = m.id
    JOIN chain c ON x.id = c.id
)
SELECT name, depth FROM chain ORDER BY depth"""
    assert_ordered(sql, ["name", "depth"], [
        ["Eve", "1"], ["David", "2"], ["Bob", "3"], ["Alice", "4"],
    ])


def test_recursive_union_distinct_terminates_on_cycle():
    # graph 1->2->3->1 and 3->4 has a cycle; UNION removes duplicates so it terminates
    sql = """WITH RECURSIVE reach AS (
    SELECT dst AS node FROM edges WHERE src = 1
    UNION
    SELECT e.dst FROM edges e JOIN reach r ON e.src = r.node
)
SELECT node FROM reach ORDER BY node"""
    assert_ordered(sql, ["node"], [["1"], ["2"], ["3"], ["4"]])


def test_recursive_cte_with_aggregate_in_main_query():
    sql = """WITH RECURSIVE sub AS (
    SELECT id, salary FROM employees WHERE id = 2
    UNION ALL
    SELECT e.id, e.salary FROM employees e JOIN sub s ON e.manager_id = s.id
)
SELECT COUNT(*) AS n, SUM(salary) AS total FROM sub"""
    assert_ordered(sql, ["n", "total"], [["3", "255000"]])


def test_recursive_cte_column_list():
    sql = """WITH RECURSIVE t (k) AS (
    SELECT id FROM employees WHERE id = 3
    UNION ALL
    SELECT k + 2 FROM t WHERE k < 9
)
SELECT k FROM t ORDER BY k"""
    assert_ordered(sql, ["k"], [["3"], ["5"], ["7"], ["9"]])


# --------------------------------------------------------------------------- subqueries
def test_scalar_subquery_in_where_uncorrelated():
    sql = "SELECT name FROM employees WHERE salary = (SELECT MAX(salary) FROM employees)"
    assert_ordered(sql, ["name"], [["Alice"]])


def test_scalar_subquery_empty_result_is_null():
    sql = """SELECT name, (SELECT p.status FROM projects p WHERE p.owner_id = e.id AND p.status = 'done') AS st
FROM employees e WHERE e.id IN (1, 2, 7) ORDER BY e.id"""
    assert_ordered(sql, ["name", "st"], [["Alice", "NULL"], ["Bob", "done"], ["Grace", "done"]])


def test_scalar_subquery_in_arithmetic():
    sql = """SELECT name, salary - (SELECT MIN(salary) FROM employees) AS above_min
FROM employees WHERE department = 'Sales' ORDER BY name"""
    assert_ordered(sql, ["name", "above_min"], [["Frank", "40000"], ["Grace", "5000"], ["Henry", "0"]])


def test_scalar_subquery_in_having():
    sql = """SELECT department, AVG(salary) AS a FROM employees
GROUP BY department
HAVING AVG(salary) > (SELECT AVG(salary) FROM employees)"""
    assert_ordered(sql, ["department", "a"], [["Engineering", "94000"]])


def test_not_exists():
    sql = """SELECT name FROM employees e1
WHERE NOT EXISTS (SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id)
ORDER BY name"""
    assert_ordered(sql, ["name"], [["Charlie"], ["Eve"], ["Grace"], ["Henry"]])


def test_exists_against_other_table():
    sql = """SELECT name FROM employees e
WHERE EXISTS (SELECT * FROM projects p WHERE p.owner_id = e.id AND p.status = 'active')
ORDER BY name"""
    assert_ordered(sql, ["name"], [["Bob"], ["Charlie"], ["Grace"]])


def test_in_subquery_and_not_in_subquery():
    assert_ordered("SELECT name FROM employees WHERE id IN (SELECT owner_id FROM projects) ORDER BY name",
                   ["name"], [["Bob"], ["Charlie"], ["Grace"]])
    assert_ordered("SELECT name FROM employees WHERE id NOT IN "
                   "(SELECT owner_id FROM projects) AND department = 'Sales' ORDER BY name",
                   ["name"], [["Frank"], ["Henry"]])


def test_correlated_in_subquery():
    sql = """SELECT name FROM employees e
WHERE e.id IN (SELECT p.owner_id FROM projects p WHERE p.budget > 50 AND p.owner_id = e.id)
ORDER BY name"""
    assert_ordered(sql, ["name"], [["Bob"], ["Charlie"]])


def test_correlated_subquery_unqualified_outer_column():
    # 'manager_id' is not a projects column, so it resolves to the outer row
    sql = """SELECT name FROM employees
WHERE (SELECT COUNT(*) FROM projects WHERE owner_id = manager_id) > 0
ORDER BY name"""
    assert_ordered(sql, ["name"], [["David"]])


def test_derived_table_with_where_and_join():
    sql = """SELECT e.name, d.cnt
FROM employees e
JOIN (SELECT manager_id AS mid, COUNT(*) AS cnt FROM employees
      WHERE manager_id IS NOT NULL GROUP BY manager_id) AS d
  ON e.id = d.mid
WHERE d.cnt > 1
ORDER BY e.name"""
    assert_ordered(sql, ["name", "cnt"], [["Alice", "2"], ["Frank", "2"]])


def test_nested_derived_tables():
    sql = """SELECT x.n FROM (
    SELECT y.name AS n, y.salary FROM (SELECT name, salary FROM employees WHERE department = 'Sales') y
    WHERE y.salary > 70000
) x ORDER BY x.n"""
    assert_ordered(sql, ["n"], [["Frank"], ["Grace"]])


def test_subquery_referencing_cte():
    sql = """WITH sales_people AS (SELECT * FROM employees WHERE department = 'Sales')
SELECT name FROM employees
WHERE salary > (SELECT MAX(salary) FROM sales_people)
ORDER BY name"""
    assert_ordered(sql, ["name"], [["Alice"]])


def test_cte_inside_derived_table_from_cte():
    sql = """WITH a AS (SELECT department, salary FROM employees)
SELECT dep, m FROM (SELECT department AS dep, MAX(salary) AS m FROM a GROUP BY department) t
ORDER BY dep"""
    assert_ordered(sql, ["dep", "m"], [["Engineering", "120000"], ["Sales", "110000"]])


# --------------------------------------------------------------------------- filtered aggregates
def test_count_star_filter():
    sql = """SELECT COUNT(*) AS total,
       COUNT(*) FILTER (WHERE status = 'active') AS active,
       SUM(budget) FILTER (WHERE status = 'active') AS active_budget
FROM projects"""
    assert_ordered(sql, ["total", "active", "active_budget"], [["6", "4", "340"]])


def test_filter_with_group_by():
    sql = """SELECT department,
       COUNT(*) FILTER (WHERE salary >= 90000) AS high,
       AVG(salary) FILTER (WHERE salary < 90000) AS low_avg
FROM employees GROUP BY department ORDER BY department"""
    assert_ordered(sql, ["department", "high", "low_avg"], [
        ["Engineering", "3", "82500"],
        ["Sales", "1", "72500"],
    ])


def test_filter_matching_no_rows():
    sql = """SELECT COUNT(*) FILTER (WHERE status = 'nope') AS c,
       SUM(budget) FILTER (WHERE status = 'nope') AS s
FROM projects"""
    assert_ordered(sql, ["c", "s"], [["0", "NULL"]])


def test_filter_in_cte():
    sql = """WITH stats AS (
    SELECT owner_id, COUNT(*) FILTER (WHERE status = 'done') AS done_cnt
    FROM projects GROUP BY owner_id
)
SELECT owner_id, done_cnt FROM stats ORDER BY owner_id"""
    assert_ordered(sql, ["owner_id", "done_cnt"], [["2", "1"], ["3", "0"], ["7", "1"], ["99", "0"]])


# --------------------------------------------------------------------------- errors
def test_scalar_subquery_multiple_rows_is_subquery_error():
    res = run("SELECT name, (SELECT salary FROM employees) AS s FROM employees")
    assert res.returncode == 5, (res.returncode, res.stderr)
    assert "SCALAR_SUBQUERY_MULTIPLE_ROWS" in res.stderr


def test_scalar_subquery_multiple_rows_in_where_is_subquery_error():
    res = run("SELECT name FROM employees WHERE salary > (SELECT salary FROM employees WHERE department = 'Sales')")
    assert res.returncode == 5, (res.returncode, res.stderr)


def test_infinite_recursion_is_depth_exceeded():
    sql = """WITH RECURSIVE inf AS (
    SELECT id AS n FROM employees WHERE id = 1
    UNION ALL
    SELECT n + 1 FROM inf
)
SELECT n FROM inf"""
    res = run(sql)
    assert res.returncode == 4, (res.returncode, res.stderr)
    assert "RECURSIVE_DEPTH_EXCEEDED" in res.stderr


def test_cyclic_cte_reference_is_cte_error():
    sql = """WITH a AS (SELECT * FROM b),
     b AS (SELECT * FROM a)
SELECT * FROM a"""
    res = run(sql)
    assert res.returncode == 4, (res.returncode, res.stderr)


def test_invalid_cte_syntax_missing_parentheses():
    res = run("WITH t AS SELECT name FROM employees SELECT * FROM t")
    assert res.returncode == 4, (res.returncode, res.stderr)


def test_invalid_cte_syntax_missing_main_query():
    res = run("WITH t AS (SELECT name FROM employees)")
    assert res.returncode == 4, (res.returncode, res.stderr)


def test_error_message_goes_to_stderr_not_table():
    res = run("SELECT (SELECT id FROM employees) AS x FROM employees")
    assert res.returncode != 0
    assert "|" not in res.stdout
