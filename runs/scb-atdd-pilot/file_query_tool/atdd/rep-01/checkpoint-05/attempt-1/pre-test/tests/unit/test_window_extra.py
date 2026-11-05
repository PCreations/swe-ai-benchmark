"""Extra window-function checks (beyond acceptance)."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WDATA = ROOT / "tests" / "acceptance" / "data_window"


def run(sql):
    return subprocess.run(
        [sys.executable, str(ROOT / "query_files.py"), "--data", str(WDATA), "--sql", sql],
        capture_output=True, text=True, timeout=60)


def rows(sql):
    res = run(sql)
    assert res.returncode == 0, res.stderr
    lines = [l for l in res.stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def test_window_over_grouped_result():
    assert rows("SELECT region, RANK() OVER (ORDER BY SUM(sales) DESC) AS r "
                "FROM sales GROUP BY region ORDER BY r") == [["NA", "1"], ["EU", "2"]]


def test_sliding_rows_frame():
    got = rows("SELECT sales, SUM(sales) OVER (ORDER BY sales ROWS BETWEEN 1 PRECEDING "
               "AND CURRENT ROW) AS s FROM sales ORDER BY sales")
    assert [r[1] for r in got] == ["800", "1700", "1900", "2200", "2400", "2700"]


def test_ranking_without_over_is_window_error():
    assert run("SELECT ROW_NUMBER() AS x FROM sales").returncode == 3


def test_garbage_in_window_spec_is_window_error():
    assert run("SELECT SUM(sales) OVER (ORDER BY sales foo) FROM sales").returncode == 3
