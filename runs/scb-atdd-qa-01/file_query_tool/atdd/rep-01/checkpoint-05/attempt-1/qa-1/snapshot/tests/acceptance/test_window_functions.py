"""Acceptance tests for checkpoint 4: window functions.

Only the public CLI is exercised (``python query_files.py --data ... --sql ...``).
"""
import csv
from pathlib import Path

from test_query_files import assert_rows, norm_rows, query_ok, run

HERE = Path(__file__).resolve().parent
WDATA = HERE / "data_window"


def wq(sql, out=None):
    return query_ok(sql, data=WDATA, out=out)


def wrun(sql):
    return run(sql, data=WDATA)


def by_id(rows):
    """Sort rows by their first (integer id) column."""
    return sorted(rows, key=lambda r: int(r[0]))


# ---------------------------------------------------------------- spec examples

def test_spec_example_running_total():
    sql = """
    SELECT
        region,
        product,
        sales,
        SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
    FROM sales
    ORDER BY region, date
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "sales", "running_total"]
    assert_rows(rows, [
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ])


def test_spec_example_window_over_entire_result():
    sql = """
    SELECT
        region,
        product,
        sales,
        SUM(sales) OVER () as total_sales
    FROM sales
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "sales", "total_sales"]
    assert_rows(rows, [
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ], ordered=False)


def test_spec_example_rank_within_partitions():
    sql = """
    SELECT
        region,
        product,
        sales,
        RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
    FROM sales
    ORDER BY region, sales_rank
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "sales", "sales_rank"]
    assert_rows(rows, [
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ])


def test_spec_example_multiple_window_functions():
    sql = """
    SELECT
        region,
        product,
        sales,
        ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
        DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank
    FROM sales
    ORDER BY region, row_num
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "sales", "row_num", "overall_rank"]
    assert_rows(rows, [
        ["EU", "Widget B", "1200", "1", "2"],
        ["EU", "Widget A", "900", "2", "4"],
        ["EU", "Widget A", "800", "3", "5"],
        ["NA", "Widget B", "1500", "1", "1"],
        ["NA", "Widget A", "1200", "2", "2"],
        ["NA", "Widget A", "1000", "3", "3"],
    ])


def test_moving_average_rows_between_n_preceding_and_following():
    sql = """
    SELECT region, date, sales,
        AVG(sales) OVER (PARTITION BY region ORDER BY date
                         ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
    FROM sales
    ORDER BY region, date
    """
    header, rows = wq(sql)
    assert header == ["region", "date", "sales", "moving_avg"]
    assert_rows(rows, [
        ["EU", "2023-01-01", "800", "1000"],
        ["EU", "2023-01-02", "1200", str(2900 / 3)],
        ["EU", "2023-01-03", "900", "1050"],
        ["NA", "2023-01-01", "1000", "1250"],
        ["NA", "2023-01-02", "1500", str(3700 / 3)],
        ["NA", "2023-01-03", "1200", "1350"],
    ])


# ---------------------------------------------------------------- aggregates

def test_partition_without_order_uses_whole_partition():
    sql = """
    SELECT id,
        COUNT(*) OVER (PARTITION BY grp) as c_all,
        COUNT(score) OVER (PARTITION BY grp) as c_score,
        SUM(score) OVER (PARTITION BY grp) as s,
        AVG(score) OVER (PARTITION BY grp) as a,
        MIN(score) OVER (PARTITION BY grp) as mn,
        MAX(score) OVER (PARTITION BY grp) as mx
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "c_all", "c_score", "s", "a", "mn", "mx"]
    ga = ["4", "3", "50", str(50 / 3), "10", "20"]
    gb = ["2", "1", "5", "5", "5", "5"]
    gnull = ["2", "2", "10", "5", "3", "7"]  # NULL grp forms its own partition
    assert norm_rows(by_id(rows)) == norm_rows([
        ["1"] + ga, ["2"] + ga, ["3"] + ga, ["4"] + ga,
        ["5"] + gb, ["6"] + gb,
        ["7"] + gnull, ["8"] + gnull,
    ])


def test_default_range_frame_includes_peers_and_nulls_last():
    sql = """
    SELECT id, SUM(score) OVER (PARTITION BY grp ORDER BY score) as s
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "s"]
    assert norm_rows(by_id(rows)) == norm_rows([
        ["1", "10"], ["2", "50"], ["3", "50"], ["4", "50"],
        ["5", "5"], ["6", "5"],
        ["7", "10"], ["8", "3"],
    ])


def test_explicit_range_frame_same_as_default():
    sql = """
    SELECT id,
        SUM(score) OVER (PARTITION BY grp ORDER BY score
                         RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as s1,
        COUNT(*) OVER (PARTITION BY grp ORDER BY score RANGE UNBOUNDED PRECEDING) as c1
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "s1", "c1"]
    assert norm_rows(by_id(rows)) == norm_rows([
        ["1", "10", "1"], ["2", "50", "3"], ["3", "50", "3"], ["4", "50", "4"],
        ["5", "5", "1"], ["6", "5", "2"],
        ["7", "10", "2"], ["8", "3", "1"],
    ])


def test_rows_unbounded_preceding_running_aggregates():
    sql = """
    SELECT id,
        SUM(score) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING) as s,
        COUNT(score) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as cs,
        COUNT(*) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING) as c,
        MAX(score) OVER (ORDER BY id ROWS UNBOUNDED PRECEDING) as mx,
        MIN(score) OVER (ORDER BY id DESC ROWS UNBOUNDED PRECEDING) as mn_rev
    FROM scores
    ORDER BY id
    """
    header, rows = wq(sql)
    assert header == ["id", "s", "cs", "c", "mx", "mn_rev"]
    assert_rows(rows, [
        ["1", "10", "1", "1", "10", "3"],
        ["2", "30", "2", "2", "20", "3"],
        ["3", "50", "3", "3", "20", "3"],
        ["4", "50", "3", "4", "20", "3"],
        ["5", "55", "4", "5", "20", "3"],
        ["6", "55", "4", "6", "20", "3"],
        ["7", "62", "5", "7", "20", "3"],
        ["8", "65", "6", "8", "20", "3"],
    ])


def test_rows_frame_does_not_include_peers():
    sql = """
    SELECT id,
        COUNT(*) OVER (PARTITION BY grp ORDER BY score
                       ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) as c
    FROM scores
    WHERE grp = 'a'
    """
    header, rows = wq(sql)
    assert header == ["id", "c"]
    got = {r[0]: int(float(r[1])) for r in rows}
    assert got["1"] == 1
    assert got["4"] == 4
    # ids 2 and 3 are peers (score 20); ROWS counts them one by one
    assert sorted([got["2"], got["3"]]) == [2, 3]


def test_all_null_frame_aggregates():
    sql = """
    SELECT id,
        SUM(score) OVER (PARTITION BY grp ORDER BY id DESC ROWS UNBOUNDED PRECEDING) as s,
        COUNT(score) OVER (PARTITION BY grp ORDER BY id DESC ROWS UNBOUNDED PRECEDING) as c
    FROM scores
    WHERE grp = 'b'
    ORDER BY id
    """
    header, rows = wq(sql)
    assert header == ["id", "s", "c"]
    assert_rows(rows, [["5", "5", "1"], ["6", "NULL", "0"]])


def test_window_applies_after_where():
    sql = """
    SELECT id, COUNT(*) OVER () as n, SUM(score) OVER () as total
    FROM scores
    WHERE score IS NOT NULL
    ORDER BY id
    """
    header, rows = wq(sql)
    assert header == ["id", "n", "total"]
    assert_rows(rows, [[i, "6", "65"] for i in ["1", "2", "3", "5", "7", "8"]])


def test_multiple_partition_columns():
    sql = """
    SELECT region, product, date,
        SUM(sales) OVER (PARTITION BY region, product ORDER BY date) as rt,
        COUNT(*) OVER (PARTITION BY region, product) as n
    FROM sales
    ORDER BY region, product, date
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "date", "rt", "n"]
    assert_rows(rows, [
        ["EU", "Widget A", "2023-01-01", "800", "2"],
        ["EU", "Widget A", "2023-01-03", "1700", "2"],
        ["EU", "Widget B", "2023-01-02", "1200", "1"],
        ["NA", "Widget A", "2023-01-01", "1000", "2"],
        ["NA", "Widget A", "2023-01-03", "2200", "2"],
        ["NA", "Widget B", "2023-01-02", "1500", "1"],
    ])


# ---------------------------------------------------------------- ranking

def test_rank_dense_rank_with_ties_and_null_last_desc():
    sql = """
    SELECT id,
        RANK() OVER (PARTITION BY grp ORDER BY score DESC) as r,
        DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) as dr
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "r", "dr"]
    assert norm_rows(by_id(rows)) == norm_rows([
        ["1", "3", "2"], ["2", "1", "1"], ["3", "1", "1"], ["4", "4", "3"],
        ["5", "1", "1"], ["6", "2", "2"],
        ["7", "1", "1"], ["8", "2", "2"],
    ])


def test_rank_with_ties_and_null_last_asc():
    sql = """
    SELECT id,
        RANK() OVER (PARTITION BY grp ORDER BY score) as r,
        DENSE_RANK() OVER (PARTITION BY grp ORDER BY score ASC) as dr
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "r", "dr"]
    assert norm_rows(by_id(rows)) == norm_rows([
        ["1", "1", "1"], ["2", "2", "2"], ["3", "2", "2"], ["4", "4", "3"],
        ["5", "1", "1"], ["6", "2", "2"],
        ["7", "2", "2"], ["8", "1", "1"],
    ])


def test_row_number_unique_within_partition():
    sql = """
    SELECT id, grp, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC) as rn
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "grp", "rn"]
    got = {r[0]: int(float(r[2])) for r in rows}
    assert sorted([got["2"], got["3"]]) == [1, 2]
    assert got["1"] == 3 and got["4"] == 4
    assert got["5"] == 1 and got["6"] == 2
    assert got["7"] == 1 and got["8"] == 2


def test_row_number_multiple_order_items():
    sql = """
    SELECT id, ROW_NUMBER() OVER (ORDER BY grp DESC, score DESC) as rn
    FROM scores
    """
    header, rows = wq(sql)
    assert header == ["id", "rn"]
    # grp DESC: b, a, then NULL; within grp score DESC with NULLs last
    got = {r[0]: int(float(r[1])) for r in rows}
    assert got["5"] == 1 and got["6"] == 2
    assert sorted([got["2"], got["3"]]) == [3, 4]
    assert got["1"] == 5 and got["4"] == 6
    assert got["7"] == 7 and got["8"] == 8


def test_window_result_written_to_out_csv(tmp_path):
    out = tmp_path / "res.csv"
    sql = """
    SELECT region, sales, RANK() OVER (ORDER BY sales DESC) as rk
    FROM sales ORDER BY rk, region
    """
    header, rows = wq(sql, out=out)
    assert header == ["region", "sales", "rk"]
    with open(out, newline="", encoding="utf-8") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["region", "sales", "rk"]
    assert norm_rows(data[1:]) == norm_rows([
        ["NA", "1500", "1"], ["EU", "1200", "2"], ["NA", "1200", "2"],
        ["NA", "1000", "4"], ["EU", "900", "5"], ["EU", "800", "6"],
    ])


# ---------------------------------------------------------------- errors

def test_nested_window_function_is_window_error():
    sql = "SELECT SUM(SUM(sales) OVER ()) OVER () as x FROM sales"
    res = wrun(sql)
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_frame_starting_unbounded_following_is_window_error():
    sql = """
    SELECT SUM(sales) OVER (ORDER BY date
        ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW) as x
    FROM sales
    """
    res = wrun(sql)
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_frame_ending_unbounded_preceding_is_window_error():
    sql = """
    SELECT SUM(sales) OVER (ORDER BY date
        ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) as x
    FROM sales
    """
    res = wrun(sql)
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_spec_example_4_full_with_moving_average():
    sql = """
    SELECT
        region,
        product,
        sales,
        ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
        DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
        AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
    FROM sales
    ORDER BY region, row_num
    """
    header, rows = wq(sql)
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert_rows(rows, [
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ])


def test_ranking_without_over_is_window_error():
    res = wrun("SELECT region, RANK() AS r FROM sales")
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_window_in_where_is_window_error():
    res = wrun("SELECT region FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1")
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()
