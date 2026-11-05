"""Extra CTE / subquery tests beyond the acceptance suite."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "tests" / "acceptance" / "data" / "cte"


def run(sql):
    return subprocess.run([sys.executable, str(ROOT / "query_files.py"), "--data", str(DATA),
                           "--sql", sql], capture_output=True, text=True, timeout=60)


def rows(sql):
    res = run(sql)
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def test_exists_matches_actual_managers():
    assert rows("SELECT name FROM employees e1 WHERE EXISTS "
                "(SELECT 1 FROM employees e2 WHERE e2.manager_id = e1.id) ORDER BY id") == \
        [["Alice"], ["Bob"], ["David"], ["Frank"]]


def test_in_subquery_over_cte():
    assert rows("WITH m AS (SELECT DISTINCT manager_id FROM employees WHERE manager_id IS NOT NULL) "
                "SELECT name FROM employees WHERE salary > 85000 AND id IN (SELECT manager_id FROM m) "
                "ORDER BY salary DESC") == [["Alice"], ["Frank"], ["Bob"]]


def test_union_with_order_and_limit():
    assert rows("SELECT id FROM employees WHERE id < 3 UNION SELECT owner_id FROM projects "
                "ORDER BY id DESC LIMIT 3") == [["99"], ["7"], ["3"]]


def test_in_list_and_arithmetic():
    assert rows("SELECT (salary + 1000) * 2 / 4 AS x FROM employees WHERE id IN (1, 8) ORDER BY id") == \
        [["60500"], ["35500"]]


def test_unknown_cte_is_cte_error():
    res = run("WITH a AS (SELECT id FROM employees) SELECT * FROM nope")
    assert res.returncode == 4 and "CTE_NOT_FOUND" in res.stderr


def test_unknown_column_in_subquery_is_subquery_error():
    res = run("SELECT name FROM employees e WHERE (SELECT COUNT(*) FROM projects p "
              "WHERE p.owner_id = e.idx) > 0")
    assert res.returncode == 5 and "INVALID_SUBQUERY_REFERENCE" in res.stderr
