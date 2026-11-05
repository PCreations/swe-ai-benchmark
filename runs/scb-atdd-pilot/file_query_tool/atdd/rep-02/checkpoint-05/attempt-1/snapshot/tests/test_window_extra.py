"""Extra window-function tests beyond the acceptance suite."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "tests" / "acceptance" / "data" / "window"


def run(sql):
    return subprocess.run([sys.executable, str(ROOT / "query_files.py"), "--data", str(DATA),
                           "--sql", sql], capture_output=True, text=True, timeout=60)


def rows(sql):
    res = run(sql)
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def test_window_over_grouped_result():
    assert rows("SELECT region, RANK() OVER (ORDER BY SUM(sales) DESC) AS r, "
                "SUM(SUM(sales)) OVER () AS t FROM sales GROUP BY region ORDER BY r") == [
        ["NA", "1", "6600"], ["EU", "2", "6600"]]


def test_window_directly_in_order_by():
    assert rows("SELECT id FROM scores ORDER BY ROW_NUMBER() OVER (ORDER BY id DESC) LIMIT 2") == [
        ["8"], ["7"]]


def test_sliding_rows_and_range_offsets():
    got = rows("SELECT id, SUM(id) OVER (ORDER BY id RANGE BETWEEN 1 PRECEDING AND 1 FOLLOWING) s, "
               "SUM(id) OVER (ORDER BY id ROWS 2 PRECEDING) r FROM scores ORDER BY id")
    assert got[0] == ["1", "3", "1"] and got[3] == ["4", "12", "9"] and got[7] == ["8", "15", "21"]


def test_window_error_codes():
    assert run("SELECT RANK() FROM scores").returncode == 3
    assert run("SELECT SUM(id) OVER (ROWS BETWEEN CURRENT ROW AND 1 PRECEDING) FROM scores").returncode == 3
    assert run("SELECT SUM(id) OVER (ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) FROM scores").returncode == 3
    assert run("SELECT id FROM scores HAVING COUNT(*) OVER () > 1").returncode == 3
