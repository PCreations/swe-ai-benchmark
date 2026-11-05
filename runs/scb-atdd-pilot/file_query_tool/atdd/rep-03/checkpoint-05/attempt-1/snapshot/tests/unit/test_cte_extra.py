"""Extra CTE / subquery tests (beyond the acceptance suite)."""
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "query_files.py"
DATA = Path(__file__).resolve().parents[1] / "acceptance" / "data" / "cte"


def run(sql):
    return subprocess.run([sys.executable, str(SCRIPT), "--data", str(DATA), "--sql", sql],
                          capture_output=True, text=True, timeout=60)


def rows(stdout):
    lines = [l for l in stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def ok(sql):
    res = run(sql)
    assert res.returncode == 0, res.stderr
    return rows(res.stdout)


def test_exists_matches_actual_managers():
    assert ok("SELECT name FROM employees e1 WHERE EXISTS "
              "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY id") == [
        ["Alice"], ["Bob"], ["David"], ["Frank"]]


def test_union_distinct_with_order_by():
    assert ok("SELECT name FROM employees WHERE id IN (1, 3) UNION "
              "SELECT name FROM employees WHERE id IN (3, 8) ORDER BY name DESC") == [
        ["Henry"], ["Charlie"], ["Alice"]]


def test_union_all_keeps_duplicates():
    assert ok("SELECT id FROM employees WHERE id = 1 UNION ALL "
              "SELECT id FROM employees WHERE id = 1") == [["1"], ["1"]]


def test_two_level_correlation():
    assert ok("SELECT e1.name FROM employees e1 WHERE EXISTS (SELECT 1 FROM employees e2 "
              "WHERE e2.manager_id = e1.id AND EXISTS (SELECT 1 FROM projects p "
              "WHERE p.owner_id = e2.id AND p.budget > e1.salary / 1000))") == [["Alice"]]


def test_with_inside_derived_table_in_subquery():
    assert ok("SELECT name, (SELECT x.n FROM (WITH c AS (SELECT COUNT(*) AS n FROM projects) "
              "SELECT n FROM c) x) AS np FROM employees WHERE id < 3") == [
        ["Alice", "6"], ["Bob", "6"]]


def test_recursive_without_from_in_anchor():
    assert ok("WITH RECURSIVE f(n, fact) AS (SELECT 1, 1 UNION ALL "
              "SELECT n + 1, fact * (n + 1) FROM f WHERE n < 5) SELECT fact FROM f "
              "ORDER BY n DESC LIMIT 1") == [["120"]]


def test_in_list_with_null_semantics():
    assert ok("SELECT name FROM employees WHERE manager_id NOT IN (1, 2) ORDER BY id") == [
        ["Eve"], ["Grace"], ["Henry"]]


def test_unknown_table_with_cte_in_scope_is_cte_not_found():
    res = run("WITH a AS (SELECT 1 AS x) SELECT * FROM nope")
    assert res.returncode == 4 and "CTE_NOT_FOUND" in res.stderr


def test_unknown_table_without_cte_stays_generic():
    assert run("SELECT * FROM nope").returncode == 1


def test_cte_column_list_mismatch():
    res = run("WITH t(a, b) AS (SELECT 1) SELECT * FROM t")
    assert res.returncode == 4 and "INVALID_CTE_SYNTAX" in res.stderr


def test_with_without_main_query():
    assert run("WITH t AS (SELECT 1 AS a)").returncode == 4


def test_scalar_subquery_with_two_columns():
    res = run("SELECT name, (SELECT id, name FROM employees LIMIT 1) FROM employees")
    assert res.returncode == 5 and "INVALID_SUBQUERY_REFERENCE" in res.stderr


def test_unresolvable_column_in_subquery():
    res = run("SELECT name FROM employees e WHERE "
              "(SELECT 1 FROM projects p WHERE p.zz = e.id) = 1")
    assert res.returncode == 5 and "CORRELATED_SUBQUERY_ERROR" in res.stderr


def test_window_with_filter():
    assert ok("SELECT pid, COUNT(*) FILTER (WHERE status = 'active') OVER (ORDER BY pid) AS c "
              "FROM projects ORDER BY pid") == [
        ["10", "1"], ["11", "1"], ["12", "2"], ["13", "3"], ["14", "3"], ["15", "3"]]
