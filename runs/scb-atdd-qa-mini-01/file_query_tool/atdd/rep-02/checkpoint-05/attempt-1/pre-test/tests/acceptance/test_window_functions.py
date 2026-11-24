"""Acceptance tests for window functions (checkpoint 4)."""
from collections import Counter
from pathlib import Path

from conftest import norm_rows, parse_markdown, read_csv, run_query

WDATA = Path(__file__).resolve().parent / "window_data"


def ok(sql, **kw):
    kw.setdefault("data", WDATA)
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def fail(sql, **kw):
    kw.setdefault("data", WDATA)
    return run_query(sql, **kw)


def same_multiset(a, b):
    return Counter(norm_rows(a)) == Counter(norm_rows(b))


# ---------------------------------------------------------------- spec examples

def test_example1_running_total():
    header, rows = ok(
        "SELECT \n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total\n"
        "FROM sales\nORDER BY region, date"
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert norm_rows(rows) == norm_rows([
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ])


def test_example2_window_over_entire_result():
    header, rows = ok(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER () as total_sales\nFROM sales"
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert same_multiset(rows, [
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ])


def test_example3_rank_within_partitions():
    header, rows = ok(
        "SELECT \n    region,\n    product,\n    sales,\n"
        "    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank\n"
        "FROM sales\nORDER BY region, sales_rank"
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert norm_rows(rows) == norm_rows([
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ])


def test_example4_multiple_windows_with_frame():
    header, rows = ok(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num"
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert norm_rows(rows) == norm_rows([
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ])


# ---------------------------------------------------------------- aggregates over partitions

def test_partition_aggregates_count_min_max_avg():
    header, rows = ok(
        "SELECT player, COUNT(*) OVER (PARTITION BY team) AS n, "
        "COUNT(score) OVER (PARTITION BY team) AS c, "
        "MIN(score) OVER (PARTITION BY team) AS lo, "
        "MAX(score) OVER (PARTITION BY team) AS hi, "
        "AVG(score) OVER (PARTITION BY team) AS av, "
        "SUM(score) OVER (PARTITION BY team) AS s "
        "FROM scores ORDER BY player"
    )
    assert header == ["player", "n", "c", "lo", "hi", "av", "s"]
    a = ["4", "3", "10", "20", "16.666666666667", "50"]
    b = ["3", "2", "5", "15", "10", "20"]
    z = ["2", "2", "3", "7", "5", "10"]
    assert norm_rows(rows) == norm_rows([
        ["p1"] + a, ["p2"] + a, ["p3"] + a, ["p4"] + a,
        ["p5"] + b, ["p6"] + b,
        ["p7"] + z, ["p8"] + z,
        ["p9"] + b,
    ])


def test_null_partition_key_forms_own_partition():
    _, rows = ok(
        "SELECT player, COUNT(*) OVER (PARTITION BY team) AS n FROM scores "
        "WHERE team IS NULL OR team = 'B' ORDER BY player"
    )
    assert norm_rows(rows) == norm_rows(
        [["p5", "3"], ["p6", "3"], ["p7", "2"], ["p8", "2"], ["p9", "3"]]
    )


def test_partition_by_multiple_columns():
    _, rows = ok(
        "SELECT region, product, date, COUNT(*) OVER (PARTITION BY region, product) AS n, "
        "SUM(sales) OVER (PARTITION BY region, product) AS s "
        "FROM sales ORDER BY region, date"
    )
    assert norm_rows(rows) == norm_rows([
        ["EU", "Widget A", "2023-01-01", "2", "1700"],
        ["EU", "Widget B", "2023-01-02", "1", "1200"],
        ["EU", "Widget A", "2023-01-03", "2", "1700"],
        ["NA", "Widget A", "2023-01-01", "2", "2200"],
        ["NA", "Widget B", "2023-01-02", "1", "1500"],
        ["NA", "Widget A", "2023-01-03", "2", "2200"],
    ])


def test_window_computed_after_where():
    _, rows = ok(
        "SELECT region, sales, SUM(sales) OVER () AS total, COUNT(*) OVER () AS n "
        "FROM sales WHERE region = 'EU' ORDER BY sales"
    )
    assert norm_rows(rows) == norm_rows([
        ["EU", "800", "2900", "3"],
        ["EU", "900", "2900", "3"],
        ["EU", "1200", "2900", "3"],
    ])


def test_running_min_max_count():
    _, rows = ok(
        "SELECT date, sales, MIN(sales) OVER (PARTITION BY region ORDER BY date) AS lo, "
        "MAX(sales) OVER (PARTITION BY region ORDER BY date) AS hi, "
        "COUNT(*) OVER (PARTITION BY region ORDER BY date) AS n "
        "FROM sales WHERE region = 'NA' ORDER BY date"
    )
    assert norm_rows(rows) == norm_rows([
        ["2023-01-01", "1000", "1000", "1000", "1"],
        ["2023-01-02", "1500", "1000", "1500", "2"],
        ["2023-01-03", "1200", "1000", "1500", "3"],
    ])


# ---------------------------------------------------------------- ranking

def test_rank_and_dense_rank_with_ties_nulls_last_desc():
    _, rows = ok(
        "SELECT player, RANK() OVER (PARTITION BY team ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS d "
        "FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == norm_rows([
        ["p1", "3", "2"],
        ["p2", "1", "1"],
        ["p3", "1", "1"],
        ["p4", "4", "3"],
        ["p5", "2", "2"],
        ["p6", "1", "1"],
        ["p7", "1", "1"],
        ["p8", "2", "2"],
        ["p9", "3", "3"],
    ])


def test_rank_nulls_last_asc():
    _, rows = ok(
        "SELECT player, RANK() OVER (PARTITION BY team ORDER BY score ASC) AS r "
        "FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == norm_rows([
        ["p1", "1"], ["p2", "2"], ["p3", "2"], ["p4", "4"],
        ["p5", "1"], ["p6", "2"],
        ["p7", "2"], ["p8", "1"],
        ["p9", "3"],
    ])


def test_row_number_with_tiebreaker():
    _, rows = ok(
        "SELECT player, ROW_NUMBER() OVER (PARTITION BY team ORDER BY score DESC, player DESC) AS rn "
        "FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == norm_rows([
        ["p1", "3"], ["p2", "2"], ["p3", "1"], ["p4", "4"],
        ["p5", "2"], ["p6", "1"],
        ["p7", "1"], ["p8", "2"],
        ["p9", "3"],
    ])


def test_row_number_over_whole_result_is_permutation():
    _, rows = ok("SELECT ROW_NUMBER() OVER () AS rn FROM scores")
    assert sorted(int(r[0]) for r in rows) == list(range(1, 10))


def test_dense_rank_global_order():
    _, rows = ok(
        "SELECT player, DENSE_RANK() OVER (ORDER BY score) AS d FROM scores ORDER BY player"
    )
    # scores asc: 3,5,7,10,15,20,20,NULL,NULL
    assert norm_rows(rows) == norm_rows([
        ["p1", "4"], ["p2", "6"], ["p3", "6"], ["p4", "7"],
        ["p5", "2"], ["p6", "5"], ["p7", "3"], ["p8", "1"], ["p9", "7"],
    ])


def test_order_by_window_alias_desc():
    _, rows = ok(
        "SELECT region, date, RANK() OVER (ORDER BY sales DESC) AS r FROM sales "
        "ORDER BY r DESC"
    )
    assert norm_rows(rows) == norm_rows([
        ["EU", "2023-01-01", "6"],
        ["EU", "2023-01-03", "5"],
        ["NA", "2023-01-01", "4"],
    ] + rows[3:5] + [["NA", "2023-01-02", "1"]])
    assert same_multiset(rows[3:5], [["EU", "2023-01-02", "2"], ["NA", "2023-01-03", "2"]])


# ---------------------------------------------------------------- frames

def test_default_range_frame_includes_peers():
    _, rows = ok(
        "SELECT player, SUM(score) OVER (PARTITION BY team ORDER BY score) AS s "
        "FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == norm_rows([
        ["p1", "10"], ["p2", "50"], ["p3", "50"], ["p4", "50"],
        ["p5", "5"], ["p6", "20"],
        ["p7", "10"], ["p8", "3"],
        ["p9", "20"],
    ])


def test_explicit_range_frames_match_default():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = ok(
            "SELECT player, SUM(score) OVER (PARTITION BY team ORDER BY score "
            + frame + ") AS s, COUNT(*) OVER (PARTITION BY team ORDER BY score "
            + frame + ") AS n FROM scores WHERE team = 'A' ORDER BY player"
        )
        assert norm_rows(rows) == norm_rows(
            [["p1", "10", "1"], ["p2", "50", "3"], ["p3", "50", "3"], ["p4", "50", "4"]]
        ), frame


def test_rows_frames_do_not_include_peers():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = ok(
            "SELECT team, SUM(score) OVER (PARTITION BY team ORDER BY score "
            + frame + ") AS s, COUNT(*) OVER (PARTITION BY team ORDER BY score "
            + frame + ") AS n FROM scores"
        )
        assert same_multiset(rows, [
            ["A", "10", "1"], ["A", "30", "2"], ["A", "50", "3"], ["A", "50", "4"],
            ["B", "5", "1"], ["B", "20", "2"], ["B", "20", "3"],
            ["NULL", "3", "1"], ["NULL", "10", "2"],
        ]), frame


def test_rows_frame_with_unique_order_is_exact():
    _, rows = ok(
        "SELECT region, date, SUM(sales) OVER (PARTITION BY region ORDER BY date "
        "ROWS UNBOUNDED PRECEDING) AS s FROM sales ORDER BY region, date"
    )
    assert norm_rows(rows) == norm_rows([
        ["EU", "2023-01-01", "800"],
        ["EU", "2023-01-02", "2000"],
        ["EU", "2023-01-03", "2900"],
        ["NA", "2023-01-01", "1000"],
        ["NA", "2023-01-02", "2500"],
        ["NA", "2023-01-03", "3700"],
    ])


# ---------------------------------------------------------------- output

def test_window_results_written_to_csv(tmp_path):
    out = tmp_path / "w.csv"
    ok(
        "SELECT region, date, ROW_NUMBER() OVER (PARTITION BY region ORDER BY date) AS rn "
        "FROM sales ORDER BY region, date",
        out=out,
    )
    h, rows = read_csv(out)
    assert h == ["region", "date", "rn"]
    assert norm_rows(rows) == norm_rows([
        ["EU", "2023-01-01", "1"], ["EU", "2023-01-02", "2"], ["EU", "2023-01-03", "3"],
        ["NA", "2023-01-01", "1"], ["NA", "2023-01-02", "2"], ["NA", "2023-01-03", "3"],
    ])


# ---------------------------------------------------------------- errors

def test_nested_window_function_is_window_error():
    res = fail("SELECT SUM(SUM(sales) OVER ()) OVER () AS x FROM sales")
    assert res.returncode == 3, res.stderr


def test_nested_window_in_partition_by_is_window_error():
    res = fail(
        "SELECT RANK() OVER (PARTITION BY ROW_NUMBER() OVER () ORDER BY sales) AS x FROM sales"
    )
    assert res.returncode == 3, res.stderr


def test_frame_start_after_end_is_window_error():
    res = fail(
        "SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN CURRENT ROW AND "
        "UNBOUNDED PRECEDING) AS x FROM sales"
    )
    assert res.returncode == 3, res.stderr


def test_frame_unbounded_following_start_is_window_error():
    res = fail(
        "SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN UNBOUNDED FOLLOWING AND "
        "CURRENT ROW) AS x FROM sales"
    )
    assert res.returncode == 3, res.stderr


def test_window_function_in_where_is_rejected():
    res = fail("SELECT region FROM sales WHERE ROW_NUMBER() OVER () > 1")
    assert res.returncode != 0


# ---------------------------------------------------------------- additional (implementation phase)

def test_window_over_grouped_rows():
    _, rows = ok(
        "SELECT region, SUM(sales) AS s, RANK() OVER (ORDER BY SUM(sales) DESC) AS r "
        "FROM sales GROUP BY region ORDER BY r"
    )
    assert norm_rows(rows) == norm_rows([["NA", "3700", "1"], ["EU", "2900", "2"]])


def test_avg_printed_with_15_significant_digits():
    res = run_query(
        "SELECT region, AVG(sales) OVER (PARTITION BY region) AS a FROM sales "
        "WHERE sales < 1500 ORDER BY region LIMIT 1",
        data=WDATA,
    )
    assert res.returncode == 0, res.stderr
    _, rows = parse_markdown(res.stdout)
    assert rows == [["EU", "966.666666666667"]]


def test_ranking_without_over_is_window_error():
    assert fail("SELECT RANK() AS r FROM sales").returncode == 3


def test_window_in_group_by_is_window_error():
    assert fail("SELECT region FROM sales GROUP BY ROW_NUMBER() OVER ()").returncode == 3


def test_frame_start_following_end_current_is_window_error():
    res = fail("SELECT SUM(sales) OVER (ORDER BY date ROWS 2 FOLLOWING) AS x FROM sales")
    assert res.returncode == 3
