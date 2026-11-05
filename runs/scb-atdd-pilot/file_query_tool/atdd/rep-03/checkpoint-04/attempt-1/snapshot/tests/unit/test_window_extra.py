"""Extra window-function tests (beyond the acceptance suite)."""
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "query_files.py"
DATA = Path(__file__).resolve().parents[1] / "acceptance" / "data" / "window"


def run(sql):
    return subprocess.run([sys.executable, str(SCRIPT), "--data", str(DATA), "--sql", sql],
                          capture_output=True, text=True, timeout=60)


def rows(stdout):
    lines = [l for l in stdout.splitlines() if l.startswith("|")][2:]
    return [[c.strip() for c in l.strip("|").split("|")] for l in lines]


def test_window_over_grouped_rows():
    res = run("SELECT region, RANK() OVER (ORDER BY SUM(sales) DESC) AS rk, "
              "SUM(SUM(sales)) OVER () AS tot FROM sales GROUP BY region ORDER BY rk")
    assert res.returncode == 0, res.stderr
    assert rows(res.stdout) == [["NA", "1", "6600"], ["EU", "2", "6600"]]


def test_sliding_rows_frame_following_only():
    res = run("SELECT id, SUM(score) OVER (ORDER BY id ROWS BETWEEN 1 FOLLOWING AND 2 FOLLOWING) "
              "AS s FROM scores WHERE grp = 'a' ORDER BY id")
    assert res.returncode == 0, res.stderr
    assert rows(res.stdout) == [["1", "40"], ["2", "50"], ["3", "30"], ["4", "NULL"]]


def test_window_in_where_is_window_error():
    res = run("SELECT id FROM scores WHERE ROW_NUMBER() OVER () > 1")
    assert res.returncode == 3


def test_window_inside_plain_aggregate_is_nested_error():
    res = run("SELECT SUM(ROW_NUMBER() OVER ()) FROM scores")
    assert res.returncode == 3
    assert "NESTED_WINDOW_ERROR" in res.stderr


def test_ranking_without_over_is_window_error():
    assert run("SELECT RANK() FROM scores").returncode == 3


def test_plain_avg_aggregate():
    res = run("SELECT grp, AVG(score) AS a FROM scores GROUP BY grp ORDER BY grp")
    assert res.returncode == 0, res.stderr
    assert rows(res.stdout) == [["NULL", "8"], ["a", "20"], ["b", "10"]]
