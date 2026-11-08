"""Acceptance tests for checkpoint 4: window functions.

Data lives in tests/acceptance/window_data/:
  sales.csv  - the spec's sales example
  scores.csv - small table with ties, NULL scores and a NULL partition key
"""
from pathlib import Path

from test_query_files import assert_rows, query, run

WDATA = Path(__file__).resolve().parent / "window_data"


def wq(sql):
    return query(sql, data=WDATA)


def werr(sql):
    return run(sql, data=WDATA)


# --------------------------------------------------------------------------- spec examples
def test_running_total_example():
    header, rows = wq("""SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date""")
    assert header == ["region", "product", "sales", "running_total"]
    assert_rows(rows, [
        ["EU", "Widget A", 800, 800],
        ["EU", "Widget B", 1200, 2000],
        ["EU", "Widget A", 900, 2900],
        ["NA", "Widget A", 1000, 1000],
        ["NA", "Widget B", 1500, 2500],
        ["NA", "Widget A", 1200, 3700],
    ])


def test_window_over_entire_result_example():
    header, rows = wq("""SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales""")
    assert header == ["region", "product", "sales", "total_sales"]
    assert_rows(rows, [
        ["EU", "Widget A", 800, 6600],
        ["EU", "Widget B", 1200, 6600],
        ["NA", "Widget A", 1000, 6600],
        ["NA", "Widget B", 1500, 6600],
        ["NA", "Widget A", 1200, 6600],
        ["EU", "Widget A", 900, 6600],
    ], ordered=False)


def test_rank_within_partitions_example():
    header, rows = wq("""SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank""")
    assert header == ["region", "product", "sales", "sales_rank"]
    assert_rows(rows, [
        ["EU", "Widget B", 1200, 1],
        ["EU", "Widget A", 900, 2],
        ["EU", "Widget A", 800, 3],
        ["NA", "Widget B", 1500, 1],
        ["NA", "Widget A", 1200, 2],
        ["NA", "Widget A", 1000, 3],
    ])


def test_multiple_window_functions_with_moving_frame():
    # Same as spec example 4, with an explicit ORDER BY in the moving window
    # so the frame is deterministic.
    header, rows = wq("""SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ORDER BY sales DESC
                     ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num""")
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert_rows(rows, [
        ["EU", "Widget B", 1200, 1, 2, 1050],
        ["EU", "Widget A", 900, 2, 4, 966.666666666667],
        ["EU", "Widget A", 800, 3, 5, 850],
        ["NA", "Widget B", 1500, 1, 1, 1350],
        ["NA", "Widget A", 1200, 2, 2, 1233.33333333333],
        ["NA", "Widget A", 1000, 3, 3, 1100],
    ])


# --------------------------------------------------------------------------- ranking
def test_rank_and_dense_rank_with_ties_and_nulls_last_desc():
    header, rows = wq("""SELECT id,
    ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC, id) as rn,
    RANK() OVER (PARTITION BY grp ORDER BY score DESC) as rk,
    DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) as drk
FROM scores WHERE grp = 'a' ORDER BY id""")
    assert header == ["id", "rn", "rk", "drk"]
    assert_rows(rows, [
        [1, 3, 3, 2],
        [2, 1, 1, 1],
        [3, 2, 1, 1],
        [4, 4, 4, 3],
    ])


def test_rank_nulls_last_asc():
    _, rows = wq("""SELECT id,
    RANK() OVER (PARTITION BY grp ORDER BY score) as rk,
    DENSE_RANK() OVER (PARTITION BY grp ORDER BY score ASC) as drk,
    ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score ASC, id DESC) as rn
FROM scores WHERE grp = 'a' ORDER BY id""")
    assert_rows(rows, [
        [1, 1, 1, 1],
        [2, 2, 2, 3],
        [3, 2, 2, 2],
        [4, 4, 3, 4],
    ])


def test_row_number_over_whole_table():
    _, rows = wq("SELECT id, ROW_NUMBER() OVER (ORDER BY id DESC) as rn FROM scores ORDER BY id")
    assert_rows(rows, [[i, 9 - i] for i in range(1, 9)])


# --------------------------------------------------------------------------- aggregates
def test_count_star_vs_count_column_and_null_partition():
    _, rows = wq("""SELECT id, grp,
    COUNT(*) OVER (PARTITION BY grp) as n,
    COUNT(score) OVER (PARTITION BY grp) as nscore
FROM scores ORDER BY id""")
    assert_rows(rows, [
        [1, "a", 4, 3],
        [2, "a", 4, 3],
        [3, "a", 4, 3],
        [4, "a", 4, 3],
        [5, "b", 2, 2],
        [6, "b", 2, 2],
        [7, "NULL", 2, 2],
        [8, "NULL", 2, 2],
    ])


def test_min_max_sum_avg_over_partition_without_order():
    _, rows = wq("""SELECT id,
    MIN(score) OVER (PARTITION BY grp) as mn,
    MAX(score) OVER (PARTITION BY grp) as mx,
    SUM(score) OVER (PARTITION BY grp) as s,
    AVG(score) OVER (PARTITION BY grp) as av
FROM scores ORDER BY id""")
    a = [10, 20, 50, 50 / 3]
    b = [5, 5, 10, 5]
    n = [3, 7, 10, 5]
    assert_rows(rows, [[1] + a, [2] + a, [3] + a, [4] + a,
                       [5] + b, [6] + b, [7] + n, [8] + n])


def test_default_range_frame_includes_peers():
    _, rows = wq("""SELECT id,
    SUM(score) OVER (PARTITION BY grp ORDER BY score) as s,
    COUNT(*) OVER (PARTITION BY grp ORDER BY score) as c
FROM scores WHERE grp = 'a' ORDER BY id""")
    assert_rows(rows, [[1, 10, 1], [2, 50, 3], [3, 50, 3], [4, 50, 4]])


def test_explicit_range_frames_match_default():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = wq(f"""SELECT id,
    SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) as s
FROM scores WHERE grp = 'a' ORDER BY id""")
        assert_rows(rows, [[1, 10], [2, 50], [3, 50], [4, 50]])


def test_rows_frames_are_physical():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = wq(f"""SELECT id,
    SUM(score) OVER (PARTITION BY grp ORDER BY score, id {frame}) as s,
    COUNT(*) OVER (PARTITION BY grp ORDER BY score, id {frame}) as c
FROM scores WHERE grp = 'a' ORDER BY id""")
        assert_rows(rows, [[1, 10, 1], [2, 30, 2], [3, 50, 3], [4, 50, 4]])


def test_running_min_max_avg():
    _, rows = wq("""SELECT id,
    MIN(score) OVER (ORDER BY id) as mn,
    MAX(score) OVER (ORDER BY id) as mx,
    AVG(score) OVER (ORDER BY id) as av
FROM scores ORDER BY id""")
    assert_rows(rows, [
        [1, 10, 10, 10],
        [2, 10, 20, 15],
        [3, 10, 20, 50 / 3],
        [4, 10, 20, 50 / 3],
        [5, 5, 20, 55 / 4],
        [6, 5, 20, 60 / 5],
        [7, 5, 20, 67 / 6],
        [8, 3, 20, 70 / 7],
    ])


def test_window_applies_after_where():
    _, rows = wq("""SELECT region, sales,
    COUNT(*) OVER () as n,
    SUM(sales) OVER (PARTITION BY region) as total
FROM sales WHERE sales >= 1000 ORDER BY sales, region""")
    assert_rows(rows, [
        ["NA", 1000, 4, 3700],
        ["EU", 1200, 4, 1200],
        ["NA", 1200, 4, 3700],
        ["NA", 1500, 4, 3700],
    ])


def test_partition_by_multiple_columns():
    _, rows = wq("""SELECT region, product, date,
    COUNT(*) OVER (PARTITION BY region, product) as n,
    ROW_NUMBER() OVER (PARTITION BY region, product ORDER BY date) as rn
FROM sales ORDER BY region, product, date""")
    assert_rows(rows, [
        ["EU", "Widget A", "2023-01-01", 2, 1],
        ["EU", "Widget A", "2023-01-03", 2, 2],
        ["EU", "Widget B", "2023-01-02", 1, 1],
        ["NA", "Widget A", "2023-01-01", 2, 1],
        ["NA", "Widget A", "2023-01-03", 2, 2],
        ["NA", "Widget B", "2023-01-02", 1, 1],
    ])


def test_window_functions_lowercase_keywords():
    _, rows = wq("""select region, sales,
    rank() over (partition by region order by sales desc rows unbounded preceding) as r
from sales order by region, r""")
    assert_rows(rows, [
        ["EU", 1200, 1], ["EU", 900, 2], ["EU", 800, 3],
        ["NA", 1500, 1], ["NA", 1200, 2], ["NA", 1000, 3],
    ])


# --------------------------------------------------------------------------- errors
def test_nested_window_function_is_window_error():
    res = werr("SELECT SUM(SUM(sales) OVER ()) OVER () as x FROM sales")
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_frame_starting_unbounded_following_is_window_error():
    res = werr("""SELECT SUM(sales) OVER (ORDER BY date
        ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW) as x FROM sales""")
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


def test_frame_ending_unbounded_preceding_is_window_error():
    res = werr("""SELECT SUM(sales) OVER (ORDER BY date
        ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) as x FROM sales""")
    assert res.returncode == 3, res.stderr
    assert res.stderr.strip()


# --------------------------------------------------------------------------- extra
def test_window_over_grouped_result():
    _, rows = wq("""SELECT region, SUM(sales) as s,
    RANK() OVER (ORDER BY SUM(sales) DESC) as r,
    SUM(SUM(sales)) OVER () as t
FROM sales GROUP BY region ORDER BY region""")
    assert_rows(rows, [["EU", 2900, 2, 6600], ["NA", 3700, 1, 6600]])


def test_window_in_where_is_window_error():
    res = werr("SELECT id FROM scores WHERE ROW_NUMBER() OVER () = 1")
    assert res.returncode == 3, res.stderr


def test_ranking_without_over_is_window_error():
    res = werr("SELECT RANK() as r FROM scores")
    assert res.returncode == 3, res.stderr


def test_frame_start_after_end_is_window_error():
    res = werr("""SELECT SUM(score) OVER (ORDER BY id
        ROWS BETWEEN 1 FOLLOWING AND CURRENT ROW) as x FROM scores""")
    assert res.returncode == 3, res.stderr
