"""Acceptance tests for checkpoint 4: window functions.

Data under data/window/:
  sales.csv   - the sales table from the specification
  scores.csv  - id,grp,score with ties, a NULL score (id 6) and NULL grp (ids 8, 9)
"""
import subprocess
import sys
from pathlib import Path

import pytest

from test_query_files import SCRIPT, ROOT, parse_md, as_set

WIN = Path(__file__).resolve().parent / "data" / "window"


def run(sql):
    cmd = [sys.executable, str(SCRIPT), "--data", str(WIN), "--sql", sql]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)


def ok(sql):
    res = run(sql)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def by_id(rows):
    return {r[0]: r[1:] for r in rows}


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_spec_example_running_total():
    header, rows = ok(
        "SELECT region, product, sales,\n"
        "    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total\n"
        "FROM sales\nORDER BY region, date"
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert rows == [
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ]


def test_spec_example_window_over_entire_result():
    header, rows = ok(
        "SELECT region, product, sales, SUM(sales) OVER () as total_sales FROM sales"
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert as_set(rows) == as_set([
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ])


def test_spec_example_rank_within_partitions():
    header, rows = ok(
        "SELECT region, product, sales,\n"
        "    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank\n"
        "FROM sales\nORDER BY region, sales_rank"
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert rows == [
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ]


def test_spec_example_multiple_windows_with_frame():
    header, rows = ok(
        "SELECT region, product, sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num"
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert rows == [
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ]


# --------------------------------------------------------------------------
# Ranking functions
# --------------------------------------------------------------------------

def test_rank_and_dense_rank_with_ties():
    _, rows = ok(
        "SELECT id, RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS r,\n"
        "       DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS dr\n"
        "FROM scores WHERE grp = 'a'"
    )
    assert by_id(rows) == {"4": ["1", "1"], "2": ["2", "2"], "3": ["2", "2"], "1": ["4", "3"]}


def test_row_number_is_unique_sequence_within_partition():
    _, rows = ok(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC) AS rn\n"
        "FROM scores WHERE grp = 'a'"
    )
    m = by_id(rows)
    assert m["4"] == ["1"]
    assert m["1"] == ["4"]
    assert sorted([m["2"][0], m["3"][0]]) == ["2", "3"]


def test_row_number_with_multiple_order_items():
    _, rows = ok(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id ASC) AS rn\n"
        "FROM scores WHERE grp = 'a' ORDER BY rn"
    )
    assert rows == [["4", "1"], ["2", "2"], ["3", "3"], ["1", "4"]]


def test_nulls_sort_last_in_desc_window_order():
    _, rows = ok(
        "SELECT id, RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS r\n"
        "FROM scores WHERE grp = 'b'"
    )
    assert by_id(rows) == {"7": ["1"], "5": ["2"], "6": ["3"]}


def test_nulls_sort_last_in_asc_window_order():
    _, rows = ok(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score ASC) AS rn\n"
        "FROM scores WHERE grp = 'b'"
    )
    assert by_id(rows) == {"5": ["1"], "7": ["2"], "6": ["3"]}


def test_null_partition_key_forms_its_own_partition():
    _, rows = ok(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score) AS rn,\n"
        "       COUNT(*) OVER (PARTITION BY grp) AS n\n"
        "FROM scores"
    )
    m = by_id(rows)
    assert m["8"] == ["1", "2"]
    assert m["9"] == ["2", "2"]
    assert m["5"] == ["1", "3"]
    assert m["1"] == ["1", "4"]


# --------------------------------------------------------------------------
# Aggregate window functions
# --------------------------------------------------------------------------

def test_count_star_vs_count_column_over_partition():
    _, rows = ok(
        "SELECT id, COUNT(*) OVER (PARTITION BY grp) AS c_all,\n"
        "       COUNT(score) OVER (PARTITION BY grp) AS c_score\n"
        "FROM scores WHERE grp = 'b'"
    )
    assert by_id(rows) == {"5": ["3", "2"], "6": ["3", "2"], "7": ["3", "2"]}


def test_min_max_over_partition():
    _, rows = ok(
        "SELECT id, MIN(score) OVER (PARTITION BY grp) AS lo,\n"
        "       MAX(score) OVER (PARTITION BY grp) AS hi\n"
        "FROM scores"
    )
    m = by_id(rows)
    for i in ("1", "2", "3", "4"):
        assert m[i] == ["10", "30"]
    for i in ("5", "6", "7"):
        assert m[i] == ["5", "15"]
    for i in ("8", "9"):
        assert m[i] == ["7", "9"]


def test_avg_over_whole_result_ignores_nulls():
    _, rows = ok("SELECT id, AVG(score) OVER () AS a FROM scores")
    assert len(rows) == 9
    assert {r[1] for r in rows} == {"14.5"}


def test_window_applies_after_where():
    _, rows = ok("SELECT id, COUNT(*) OVER () AS n, SUM(score) OVER () AS s FROM scores WHERE grp = 'a'")
    assert len(rows) == 4
    assert {(r[1], r[2]) for r in rows} == {("4", "80")}


# --------------------------------------------------------------------------
# Frames
# --------------------------------------------------------------------------

def test_default_frame_is_range_peers_share_value():
    _, rows = ok(
        "SELECT id, SUM(score) OVER (PARTITION BY grp ORDER BY score) AS s\n"
        "FROM scores WHERE grp = 'a'"
    )
    assert by_id(rows) == {"1": ["10"], "2": ["50"], "3": ["50"], "4": ["80"]}


def test_explicit_range_between_matches_default():
    _, rows = ok(
        "SELECT id, SUM(score) OVER (PARTITION BY grp ORDER BY score\n"
        "    RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS s\n"
        "FROM scores WHERE grp = 'a'"
    )
    assert by_id(rows) == {"1": ["10"], "2": ["50"], "3": ["50"], "4": ["80"]}


def test_range_unbounded_preceding_short_form():
    _, rows = ok(
        "SELECT id, COUNT(*) OVER (ORDER BY score RANGE UNBOUNDED PRECEDING) AS c\n"
        "FROM scores WHERE grp = 'a'"
    )
    assert by_id(rows) == {"1": ["1"], "2": ["3"], "3": ["3"], "4": ["4"]}


@pytest.mark.parametrize("frame", [
    "ROWS UNBOUNDED PRECEDING",
    "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_rows_frame_counts_physical_rows(frame):
    _, rows = ok(
        f"SELECT id, SUM(score) OVER (PARTITION BY grp ORDER BY score, id {frame}) AS s,\n"
        f"       COUNT(*) OVER (PARTITION BY grp ORDER BY score, id {frame}) AS c\n"
        "FROM scores WHERE grp = 'a'"
    )
    assert by_id(rows) == {"1": ["10", "1"], "2": ["30", "2"], "3": ["50", "3"], "4": ["80", "4"]}


def test_running_max_with_rows_frame_ordered_output():
    _, rows = ok(
        "SELECT region, date, MAX(sales) OVER (PARTITION BY region ORDER BY date\n"
        "    ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS m\n"
        "FROM sales ORDER BY region, date"
    )
    assert [r[2] for r in rows] == ["800", "1200", "1200", "1000", "1500", "1500"]


# --------------------------------------------------------------------------
# Errors (WINDOW_ERROR group -> exit code 3)
# --------------------------------------------------------------------------

def test_nested_window_function_is_window_error():
    res = run("SELECT SUM(ROW_NUMBER() OVER (ORDER BY id)) OVER () AS x FROM scores")
    assert res.returncode == 3, f"exit {res.returncode}\nstderr:{res.stderr}"
    assert res.stderr.strip() != ""


def test_invalid_frame_bounds_is_window_error():
    res = run(
        "SELECT id, SUM(score) OVER (ORDER BY id ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) AS s "
        "FROM scores"
    )
    assert res.returncode == 3, f"exit {res.returncode}\nstderr:{res.stderr}"
    assert res.stderr.strip() != ""


def test_frame_starting_unbounded_following_is_window_error():
    res = run("SELECT id, SUM(score) OVER (ORDER BY id ROWS UNBOUNDED FOLLOWING) AS s FROM scores")
    assert res.returncode == 3, f"exit {res.returncode}\nstderr:{res.stderr}"
    assert res.stderr.strip() != ""


def test_ranking_function_with_argument_is_error():
    res = run("SELECT id, RANK(score) OVER (ORDER BY score) AS r FROM scores")
    assert res.returncode != 0
    assert res.stderr.strip() != ""
