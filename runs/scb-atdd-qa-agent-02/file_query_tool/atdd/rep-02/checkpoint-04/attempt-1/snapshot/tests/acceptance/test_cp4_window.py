"""Checkpoint 4: window functions (OVER clauses) and window error handling."""
from pathlib import Path

import pytest

from test_query_files import ok, rows_of, run

WDATA = Path(__file__).resolve().parent / "data_window"


def q(sql):
    return ok(run(sql, data=WDATA))


def by_name(rows):
    return {r[0]: r[1:] for r in rows}


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_example1_running_total():
    header, rows = q(
        "SELECT region, product, sales, "
        "SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total "
        "FROM sales ORDER BY region, date"
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert rows == rows_of(
        ("EU", "Widget A", 800, 800), ("EU", "Widget B", 1200, 2000),
        ("EU", "Widget A", 900, 2900), ("NA", "Widget A", 1000, 1000),
        ("NA", "Widget B", 1500, 2500), ("NA", "Widget A", 1200, 3700),
    )


def test_example2_window_over_entire_result():
    header, rows = q(
        "SELECT region, product, sales, SUM(sales) OVER () as total_sales FROM sales"
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert sorted(rows) == sorted(rows_of(
        ("EU", "Widget A", 800, 6600), ("EU", "Widget B", 1200, 6600),
        ("NA", "Widget A", 1000, 6600), ("NA", "Widget B", 1500, 6600),
        ("NA", "Widget A", 1200, 6600), ("EU", "Widget A", 900, 6600),
    ))


def test_example3_rank_within_partitions():
    header, rows = q(
        "SELECT region, product, sales, "
        "RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank "
        "FROM sales ORDER BY region, sales_rank"
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert rows == rows_of(
        ("EU", "Widget B", 1200, 1), ("EU", "Widget A", 900, 2),
        ("EU", "Widget A", 800, 3), ("NA", "Widget B", 1500, 1),
        ("NA", "Widget A", 1200, 2), ("NA", "Widget A", 1000, 3),
    )


def test_example4_multiple_windows_with_moving_frame():
    # Same as spec example 4 but with an explicit ORDER BY in the moving
    # window so the frame contents are deterministic.
    header, rows = q(
        "SELECT region, product, sales, "
        "ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num, "
        "DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank, "
        "AVG(sales) OVER (PARTITION BY region ORDER BY sales DESC "
        "ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg "
        "FROM sales ORDER BY region, row_num"
    )
    assert header == [
        "region", "product", "sales", "row_num", "overall_rank", "moving_avg"
    ]
    assert rows == rows_of(
        ("EU", "Widget B", 1200, 1, 2, 1050),
        ("EU", "Widget A", 900, 2, 4, 966.666666666667),
        ("EU", "Widget A", 800, 3, 5, 850),
        ("NA", "Widget B", 1500, 1, 1, 1350),
        ("NA", "Widget A", 1200, 2, 2, 1233.33333333333),
        ("NA", "Widget A", 1000, 3, 3, 1100),
    )


# --------------------------------------------------------------------------
# Ranking functions, ties and NULLs
# --------------------------------------------------------------------------

def test_rank_and_dense_rank_with_ties_and_nulls():
    header, rows = q(
        "SELECT name, RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS dr "
        "FROM scores ORDER BY name"
    )
    assert header == ["name", "r", "dr"]
    assert rows == rows_of(
        ("a", 4, 3), ("b", 2, 2), ("c", 2, 2), ("d", 1, 1),
        ("e", 1, 1), ("f", 2, 2),  # NULL score sorts after non-NULL in DESC
        ("g", 1, 1), ("h", 1, 1),  # NULL grp is its own partition
    )


def test_nulls_sort_last_in_ascending_window_order():
    header, rows = q(
        "SELECT name, RANK() OVER (PARTITION BY grp ORDER BY score ASC) AS r "
        "FROM scores WHERE grp = 'y' ORDER BY name"
    )
    assert rows == rows_of(("e", 1), ("f", 2))


def test_row_number_is_sequential_per_partition():
    header, rows = q(
        "SELECT name, grp, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC) AS rn "
        "FROM scores"
    )
    assert header == ["name", "grp", "rn"]
    m = {r[0]: r[2] for r in rows}
    assert m["d"] == "1" and m["a"] == "4"
    assert sorted([m["b"], m["c"]]) == ["2", "3"]
    assert m["e"] == "1" and m["f"] == "2"
    assert sorted([m["g"], m["h"]]) == ["1", "2"]


def test_row_number_without_partition_over_whole_result():
    header, rows = q(
        "SELECT product, sales, ROW_NUMBER() OVER (ORDER BY sales) AS rn "
        "FROM sales ORDER BY rn"
    )
    assert rows == rows_of(
        ("Widget A", 800, 1), ("Widget A", 900, 2), ("Widget A", 1000, 3),
        ("Widget B", 1200, 4), ("Widget A", 1200, 5), ("Widget B", 1500, 6),
    ) or rows == rows_of(
        ("Widget A", 800, 1), ("Widget A", 900, 2), ("Widget A", 1000, 3),
        ("Widget A", 1200, 4), ("Widget B", 1200, 5), ("Widget B", 1500, 6),
    )


def test_multi_column_partition_and_order():
    header, rows = q(
        "SELECT region, product, sales, "
        "COUNT(*) OVER (PARTITION BY region, product) AS n, "
        "RANK() OVER (ORDER BY region ASC, sales DESC) AS r "
        "FROM sales ORDER BY r"
    )
    assert rows == rows_of(
        ("EU", "Widget B", 1200, 1, 1), ("EU", "Widget A", 900, 2, 2),
        ("EU", "Widget A", 800, 2, 3), ("NA", "Widget B", 1500, 1, 4),
        ("NA", "Widget A", 1200, 2, 5), ("NA", "Widget A", 1000, 2, 6),
    )


# --------------------------------------------------------------------------
# Aggregate window functions
# --------------------------------------------------------------------------

def test_partition_aggregates_without_order():
    header, rows = q(
        "SELECT name, COUNT(*) OVER (PARTITION BY grp) AS c_all, "
        "COUNT(score) OVER (PARTITION BY grp) AS c_score, "
        "SUM(score) OVER (PARTITION BY grp) AS s, "
        "AVG(score) OVER (PARTITION BY grp) AS av, "
        "MIN(score) OVER (PARTITION BY grp) AS lo, "
        "MAX(score) OVER (PARTITION BY grp) AS hi "
        "FROM scores ORDER BY name"
    )
    assert header == ["name", "c_all", "c_score", "s", "av", "lo", "hi"]
    x = (4, 4, 80, 20, 10, 30)
    y = (2, 1, 5, 5, 5, 5)
    n = (2, 2, 14, 7, 7, 7)
    assert rows == rows_of(
        ("a",) + x, ("b",) + x, ("c",) + x, ("d",) + x,
        ("e",) + y, ("f",) + y, ("g",) + n, ("h",) + n,
    )


def test_default_range_frame_includes_peers():
    header, rows = q(
        "SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score) AS s, "
        "COUNT(*) OVER (PARTITION BY grp ORDER BY score) AS c "
        "FROM scores ORDER BY name"
    )
    assert rows == rows_of(
        ("a", 10, 1), ("b", 50, 3), ("c", 50, 3), ("d", 80, 4),
        ("e", 5, 1), ("f", 5, 2), ("g", 14, 2), ("h", 14, 2),
    )


@pytest.mark.parametrize("frame", [
    "RANGE UNBOUNDED PRECEDING",
    "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_explicit_range_frames_include_peers(frame):
    header, rows = q(
        f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS s "
        "FROM scores WHERE grp = 'x' ORDER BY name"
    )
    assert rows == rows_of(("a", 10), ("b", 50), ("c", 50), ("d", 80))


@pytest.mark.parametrize("frame", [
    "ROWS UNBOUNDED PRECEDING",
    "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_rows_frames_exclude_later_peers(frame):
    header, rows = q(
        f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS s, "
        f"COUNT(*) OVER (PARTITION BY grp ORDER BY score {frame}) AS c "
        "FROM scores WHERE grp = 'x' ORDER BY name"
    )
    m = by_name(rows)
    assert m["a"] == ["10", "1"]
    assert m["d"] == ["80", "4"]
    # b and c are tied on score (both 20); one gets 30/2, the other 50/3
    assert sorted([m["b"], m["c"]]) == [["30", "2"], ["50", "3"]]


def test_running_min_max_descending():
    header, rows = q(
        "SELECT name, MIN(score) OVER (PARTITION BY grp ORDER BY score DESC) AS lo, "
        "MAX(score) OVER (PARTITION BY grp ORDER BY score) AS hi "
        "FROM scores WHERE grp = 'x' ORDER BY name"
    )
    assert rows == rows_of(("a", 10, 10), ("b", 20, 20), ("c", 20, 20), ("d", 30, 30))


def test_running_avg():
    header, rows = q(
        "SELECT sales, AVG(sales) OVER (ORDER BY sales) AS av FROM sales "
        "WHERE region = 'EU' ORDER BY sales"
    )
    assert rows == rows_of((800, 800), (900, 850), (1200, 966.666666666667))


# --------------------------------------------------------------------------
# Interaction with the rest of the query
# --------------------------------------------------------------------------

def test_window_applies_after_where():
    header, rows = q(
        "SELECT sales, COUNT(*) OVER () AS n, SUM(sales) OVER () AS t "
        "FROM sales WHERE region = 'NA' ORDER BY sales"
    )
    assert rows == rows_of((1000, 3, 3700), (1200, 3, 3700), (1500, 3, 3700))


def test_window_computed_before_limit():
    header, rows = q(
        "SELECT sales, COUNT(*) OVER () AS n, "
        "ROW_NUMBER() OVER (ORDER BY sales DESC) AS rn "
        "FROM sales ORDER BY sales LIMIT 2"
    )
    assert rows == rows_of((800, 6, 6), (900, 6, 5))


def test_lowercase_keywords_and_qualified_columns():
    header, rows = q(
        "select s.region, s.sales, "
        "dense_rank() over (partition by s.region order by s.sales desc) as dr, "
        "sum(s.sales) over (partition by s.region order by s.sales "
        "rows between unbounded preceding and current row) as rt "
        "from sales as s order by s.region, dr"
    )
    assert header == ["region", "sales", "dr", "rt"]
    assert rows == rows_of(
        ("EU", 1200, 1, 2900), ("EU", 900, 2, 1700), ("EU", 800, 3, 800),
        ("NA", 1500, 1, 3700), ("NA", 1200, 2, 2200), ("NA", 1000, 3, 1000),
    )


def test_window_written_to_out_csv(tmp_path):
    out = tmp_path / "w.csv"
    res = run(
        "SELECT region, SUM(sales) OVER (PARTITION BY region) AS t FROM sales "
        "ORDER BY region, t",
        data=WDATA, out=out,
    )
    ok(res)
    lines = out.read_text().splitlines()
    assert lines[0] == "region,t"
    assert [l.split(",")[0] for l in lines[1:]] == ["EU"] * 3 + ["NA"] * 3
    assert {float(l.split(",")[1]) for l in lines[1:4]} == {2900.0}
    assert {float(l.split(",")[1]) for l in lines[4:]} == {3700.0}


# --------------------------------------------------------------------------
# Errors (exit code 3, WINDOW_ERROR group)
# --------------------------------------------------------------------------

def window_err(sql, kind):
    res = run(sql, data=WDATA)
    assert res.returncode == 3, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    assert kind in res.stderr + res.stdout


def test_nested_window_function_error():
    window_err(
        "SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS x FROM sales",
        "NESTED_WINDOW_ERROR",
    )


def test_nested_window_in_window_order_by_error():
    window_err(
        "SELECT RANK() OVER (ORDER BY SUM(sales) OVER ()) AS x FROM sales",
        "NESTED_WINDOW_ERROR",
    )


@pytest.mark.parametrize("frame", [
    "ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING",
    "ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW",
    "RANGE BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING",
])
def test_invalid_frame_error(frame):
    window_err(
        f"SELECT SUM(sales) OVER (ORDER BY sales {frame}) AS x FROM sales",
        "FRAME_ERROR",
    )


@pytest.mark.parametrize("spec", [
    "PARTITION BY",
    "ORDER BY",
    "ORDER BY sales PARTITION BY region",
])
def test_invalid_window_spec_error(spec):
    window_err(
        f"SELECT SUM(sales) OVER ({spec}) AS x FROM sales",
        "INVALID_WINDOW_SPEC",
    )


def test_window_function_in_where_is_error():
    res = run(
        "SELECT sales FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1",
        data=WDATA,
    )
    assert res.returncode != 0


def test_example4_verbatim_from_spec():
    header, rows = q(
        "SELECT region, product, sales, "
        "ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num, "
        "DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank, "
        "AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) "
        "as moving_avg FROM sales ORDER BY region, row_num"
    )
    assert rows == rows_of(
        ("EU", "Widget B", 1200, 1, 2, 1050),
        ("EU", "Widget A", 900, 2, 4, 966.666666666667),
        ("EU", "Widget A", 800, 3, 5, 850),
        ("NA", "Widget B", 1500, 1, 1, 1350),
        ("NA", "Widget A", 1200, 2, 2, 1233.33333333333),
        ("NA", "Widget A", 1000, 3, 3, 1100),
    )


def test_window_over_grouped_aggregates():
    header, rows = q(
        "SELECT region, SUM(sales) AS s, RANK() OVER (ORDER BY SUM(sales) DESC) AS r, "
        "SUM(SUM(sales)) OVER () AS t FROM sales GROUP BY region ORDER BY r"
    )
    assert header == ["region", "s", "r", "t"]
    assert rows == rows_of(("NA", 3700, 1, 6600), ("EU", 2900, 2, 6600))


def test_ranking_function_without_over_is_window_error():
    window_err("SELECT RANK() AS r FROM sales", "INVALID_WINDOW_SPEC")
