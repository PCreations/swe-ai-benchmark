"""Additional window-function tests (grouping, offset frames, misplaced windows)."""

from conftest import ACCEPTANCE_DIR, norm_rows, query_ok, run_query

WDATA = ACCEPTANCE_DIR / "data_window"


def test_window_over_grouped_result():
    _, rows = query_ok(
        """SELECT region, SUM(sales) AS s,
    RANK() OVER (ORDER BY SUM(sales) DESC) AS r,
    SUM(SUM(sales)) OVER () AS tot
FROM sales GROUP BY region ORDER BY r""",
        data=WDATA,
    )
    assert norm_rows(rows) == norm_rows([["NA", "3700", "1", "6600"], ["EU", "2900", "2", "6600"]])


def test_range_offset_and_rows_following_frames():
    _, rows = query_ok(
        """SELECT sales,
    SUM(sales) OVER (ORDER BY sales RANGE BETWEEN 200 PRECEDING AND 100 FOLLOWING) AS s,
    COUNT(*) OVER (ORDER BY sales, date ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS c
FROM sales ORDER BY sales, date""",
        data=WDATA,
    )
    assert norm_rows(rows) == norm_rows(
        [["800", "1700", "5"], ["900", "2700", "4"], ["1000", "2700", "3"],
         ["1200", "3400", "2"], ["1200", "3400", "1"], ["1500", "1500", "0"]]
    )


def test_window_in_where_is_window_error():
    res = run_query("SELECT * FROM sales WHERE ROW_NUMBER() OVER () = 1", data=WDATA)
    assert res.returncode == 3


def test_ranking_function_without_over_is_window_error():
    res = run_query("SELECT RANK() FROM sales", data=WDATA)
    assert res.returncode == 3
