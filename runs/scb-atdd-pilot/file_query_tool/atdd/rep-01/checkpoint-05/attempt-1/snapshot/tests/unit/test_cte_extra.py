"""Extra CTE / subquery checks (beyond acceptance)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CDATA = ROOT / "tests" / "acceptance" / "data_cte"


def run(sql):
    return subprocess.run(
        [sys.executable, str(ROOT / "query_files.py"), "--data", str(CDATA), "--sql", sql],
        capture_output=True, text=True, timeout=60)


def rows(sql):
    res = run(sql)
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def test_non_recursive_cte_naming_itself_reads_table():
    assert rows("WITH employees AS (SELECT name FROM employees WHERE id < 3) "
                "SELECT name FROM employees ORDER BY name") == [["Alice"], ["Bob"]]


def test_union_and_union_all():
    sql = "SELECT department FROM employees WHERE id IN (1, 6) {} " \
          "SELECT department FROM employees WHERE id IN (2, 7) ORDER BY 1"
    assert rows(sql.format("UNION")) == [["Engineering"], ["Sales"]]
    assert len(rows(sql.format("UNION ALL"))) == 4


def test_arithmetic_and_unary_minus():
    assert rows("SELECT -salary / 4 + 1 AS x, salary % 7 AS m FROM employees WHERE id = 1") \
        == [["-29999", "6"]]


def test_doubly_nested_correlation():
    got = rows("SELECT name FROM employees e WHERE EXISTS (SELECT 1 FROM departments d "
               "WHERE d.name = e.department AND EXISTS (SELECT 1 FROM employees x "
               "WHERE x.manager_id = e.id AND x.department = d.name)) ORDER BY name")
    assert got == [["Alice"], ["Bob"], ["David"], ["Frank"]]


def test_unknown_column_in_subquery_is_subquery_error():
    assert run("SELECT name FROM employees WHERE id IN "
               "(SELECT nope FROM employees)").returncode == 5


def test_cte_column_list_count_mismatch_is_cte_error():
    assert run("WITH c (a, b) AS (SELECT name FROM employees) SELECT a FROM c").returncode == 4


def test_unknown_table_with_cte_is_cte_not_found():
    assert run("WITH c AS (SELECT name FROM employees) SELECT * FROM missing").returncode == 4
