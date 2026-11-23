"""Acceptance tests for checkpoint: window functions (OVER clauses)."""
from test_query_files import run, ok, assert_ordered, assert_unordered, HERE

WDATA = HERE / "window_data"


def wok(sql):
    return ok(sql, data=WDATA)


# --------------------------------------------------------------------------
# Spec examples
# --------------------------------------------------------------------------

def test_spec_running_total():
    sql = ("SELECT \n    region,\n    product,\n    sales,\n"
           "    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total\n"
           "FROM sales\nORDER BY region, date")
    header, rows = wok(sql)
    assert header == ["region", "product", "sales", "running_total"]
    assert_ordered(rows, [
        ("EU", "Widget A", 800, 800), ("EU", "Widget B", 1200, 2000),
        ("EU", "Widget A", 900, 2900), ("NA", "Widget A", 1000, 1000),
        ("NA", "Widget B", 1500, 2500), ("NA", "Widget A", 1200, 3700),
    ])


def test_spec_window_over_entire_result():
    sql = ("SELECT\n    region,\n    product,\n    sales,\n"
           "    SUM(sales) OVER () as total_sales\nFROM sales")
    header, rows = wok(sql)
    assert header == ["region", "product", "sales", "total_sales"]
    assert_unordered(rows, [
        ("EU", "Widget A", 800, 6600), ("EU", "Widget B", 1200, 6600),
        ("NA", "Widget A", 1000, 6600), ("NA", "Widget B", 1500, 6600),
        ("NA", "Widget A", 1200, 6600), ("EU", "Widget A", 900, 6600),
    ])


def test_spec_rank_within_partitions():
    sql = ("SELECT \n    region,\n    product,\n    sales,\n"
           "    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank\n"
           "FROM sales\nORDER BY region, sales_rank")
    header, rows = wok(sql)
    assert header == ["region", "product", "sales", "sales_rank"]
    assert_ordered(rows, [
        ("EU", "Widget B", 1200, 1), ("EU", "Widget A", 900, 2),
        ("EU", "Widget A", 800, 3), ("NA", "Widget B", 1500, 1),
        ("NA", "Widget A", 1200, 2), ("NA", "Widget A", 1000, 3),
    ])


def test_spec_multiple_windows_with_frame_clause():
    sql = ("SELECT\n    region,\n    product,\n    sales,\n"
           "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
           "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
           "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
           "FROM sales\nORDER BY region, row_num")
    header, rows = wok(sql)
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert_ordered(rows, [
        ("EU", "Widget B", 1200, 1, 2, 1050),
        ("EU", "Widget A", 900, 2, 4, 966.666666666667),
        ("EU", "Widget A", 800, 3, 5, 850),
        ("NA", "Widget B", 1500, 1, 1, 1350),
        ("NA", "Widget A", 1200, 2, 2, 1233.33333333333),
        ("NA", "Widget A", 1000, 3, 3, 1100),
    ])


# --------------------------------------------------------------------------
# Ranking functions: ties, NULL ordering, NULL partitions
# --------------------------------------------------------------------------

def test_rank_dense_rank_with_ties_and_nulls_last_desc():
    sql = ("SELECT player,\n"
           "  RANK() OVER (PARTITION BY team ORDER BY score DESC) AS r,\n"
           "  DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS dr,\n"
           "  ROW_NUMBER() OVER (PARTITION BY team ORDER BY score DESC, player) AS rn\n"
           "FROM scores ORDER BY player")
    header, rows = wok(sql)
    assert header == ["player", "r", "dr", "rn"]
    assert_ordered(rows, [
        ("p1", 4, 3, 4), ("p2", 2, 2, 2), ("p3", 2, 2, 3), ("p4", 1, 1, 1),
        ("p5", 1, 1, 1), ("p6", 3, 2, 3), ("p7", 1, 1, 2),
        ("p8", 1, 1, 1), ("p9", 2, 2, 2),
    ])


def test_nulls_sort_last_in_ascending_window_order():
    sql = ("SELECT player,\n"
           "  RANK() OVER (PARTITION BY team ORDER BY score ASC) AS r,\n"
           "  ROW_NUMBER() OVER (PARTITION BY team ORDER BY score, player) AS rn\n"
           "FROM scores ORDER BY player")
    _, rows = wok(sql)
    assert_ordered(rows, [
        ("p1", 1, 1), ("p2", 2, 2), ("p3", 2, 3), ("p4", 4, 4),
        ("p5", 1, 1), ("p6", 3, 3), ("p7", 1, 2),
        ("p8", 2, 2), ("p9", 1, 1),
    ])


def test_row_number_over_whole_result_without_partition():
    sql = ("SELECT player, ROW_NUMBER() OVER (ORDER BY player DESC) AS rn "
           "FROM scores ORDER BY rn")
    _, rows = wok(sql)
    assert_ordered(rows, [(f"p{i}", 10 - i) for i in range(9, 0, -1)])


# --------------------------------------------------------------------------
# Aggregate window functions and frames
# --------------------------------------------------------------------------

def test_aggregates_over_partition_without_order_ignore_nulls():
    sql = ("SELECT player,\n"
           "  COUNT(*) OVER (PARTITION BY team) AS c_all,\n"
           "  COUNT(score) OVER (PARTITION BY team) AS c_score,\n"
           "  SUM(score) OVER (PARTITION BY team) AS s,\n"
           "  AVG(score) OVER (PARTITION BY team) AS a,\n"
           "  MIN(score) OVER (PARTITION BY team) AS mn,\n"
           "  MAX(score) OVER (PARTITION BY team) AS mx\n"
           "FROM scores ORDER BY player")
    header, rows = wok(sql)
    assert header == ["player", "c_all", "c_score", "s", "a", "mn", "mx"]
    a = (4, 4, 80, 20, 10, 30)
    b = (3, 2, 10, 5, 5, 5)
    n = (2, 2, 10, 5, 3, 7)
    assert_ordered(rows, [
        ("p1",) + a, ("p2",) + a, ("p3",) + a, ("p4",) + a,
        ("p5",) + b, ("p6",) + b, ("p7",) + b,
        ("p8",) + n, ("p9",) + n,
    ])


def test_default_range_frame_includes_peers():
    sql = ("SELECT player,\n"
           "  COUNT(*) OVER (PARTITION BY team ORDER BY score) AS c_all,\n"
           "  COUNT(score) OVER (PARTITION BY team ORDER BY score) AS c_score,\n"
           "  SUM(score) OVER (PARTITION BY team ORDER BY score) AS s\n"
           "FROM scores WHERE team IS NOT NULL ORDER BY player")
    _, rows = wok(sql)
    assert_ordered(rows, [
        ("p1", 1, 1, 10), ("p2", 3, 3, 50), ("p3", 3, 3, 50), ("p4", 4, 4, 80),
        ("p5", 2, 2, 10), ("p6", 3, 2, 10), ("p7", 2, 2, 10),
    ])


def test_explicit_range_frames_match_default():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        sql = ("SELECT player, SUM(score) OVER (PARTITION BY team ORDER BY score "
               + frame + ") AS s FROM scores WHERE team = 'A' ORDER BY player")
        _, rows = wok(sql)
        assert_ordered(rows, [("p1", 10), ("p2", 50), ("p3", 50), ("p4", 80)]), frame


def test_rows_frames_are_physical_running_aggregates():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        sql = ("SELECT player,\n"
               "  SUM(score) OVER (PARTITION BY team ORDER BY score, player " + frame + ") AS s,\n"
               "  COUNT(*) OVER (PARTITION BY team ORDER BY score, player " + frame + ") AS c,\n"
               "  MIN(score) OVER (PARTITION BY team ORDER BY score DESC, player " + frame + ") AS mn,\n"
               "  MAX(score) OVER (PARTITION BY team ORDER BY score, player " + frame + ") AS mx\n"
               "FROM scores WHERE team = 'A' ORDER BY player")
        _, rows = wok(sql)
        assert_ordered(rows, [
            ("p1", 10, 1, 10, 10), ("p2", 30, 2, 20, 20),
            ("p3", 50, 3, 20, 20), ("p4", 80, 4, 30, 30),
        ])


def test_running_average_with_rows_frame():
    sql = ("SELECT product, date, AVG(sales) OVER (PARTITION BY region ORDER BY date "
           "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS ra "
           "FROM sales WHERE region = 'NA' ORDER BY date")
    _, rows = wok(sql)
    assert_ordered(rows, [
        ("Widget A", "2023-01-01", 1000), ("Widget B", "2023-01-02", 1250),
        ("Widget A", "2023-01-03", 1233.33333333333),
    ])


def test_window_sees_rows_after_where_filter():
    sql = ("SELECT product, sales, COUNT(*) OVER () AS n, SUM(sales) OVER () AS t "
           "FROM sales WHERE sales >= 1000 ORDER BY sales, product")
    _, rows = wok(sql)
    assert_ordered(rows, [
        ("Widget A", 1000, 4, 4900), ("Widget A", 1200, 4, 4900),
        ("Widget B", 1200, 4, 4900), ("Widget B", 1500, 4, 4900),
    ])


def test_window_after_where_filter_values():
    sql = ("SELECT region, sales, COUNT(*) OVER () AS n, SUM(sales) OVER () AS t "
           "FROM sales WHERE sales >= 1000")
    _, rows = wok(sql)
    assert_unordered(rows, [
        ("NA", 1000, 4, 4900), ("NA", 1500, 4, 4900),
        ("EU", 1200, 4, 4900), ("NA", 1200, 4, 4900),
    ])


def test_partition_by_multiple_columns_with_alias_and_qualified_refs():
    sql = ("SELECT s.region, s.product, s.sales,\n"
           "  COUNT(*) OVER (PARTITION BY s.region, s.product) AS cnt,\n"
           "  SUM(s.sales) OVER (PARTITION BY s.region, s.product ORDER BY s.date) AS rt\n"
           "FROM sales AS s ORDER BY s.region, s.product, s.date")
    header, rows = wok(sql)
    assert header == ["region", "product", "sales", "cnt", "rt"]
    assert_ordered(rows, [
        ("EU", "Widget A", 800, 2, 800), ("EU", "Widget A", 900, 2, 1700),
        ("EU", "Widget B", 1200, 1, 1200),
        ("NA", "Widget A", 1000, 2, 1000), ("NA", "Widget A", 1200, 2, 2200),
        ("NA", "Widget B", 1500, 1, 1500),
    ])


def test_lowercase_window_syntax():
    sql = ("select region, date, row_number() over (partition by region order by date desc) as rn, "
           "sum(sales) over (partition by region order by date rows between unbounded preceding and current row) as rt "
           "from sales order by region, rn")
    _, rows = wok(sql)
    assert_ordered(rows, [
        ("EU", "2023-01-03", 1, 2900), ("EU", "2023-01-02", 2, 2000),
        ("EU", "2023-01-01", 3, 800),
        ("NA", "2023-01-03", 1, 3700), ("NA", "2023-01-02", 2, 2500),
        ("NA", "2023-01-01", 3, 1000),
    ])


def test_order_by_window_alias_with_limit():
    sql = ("SELECT product, sales, RANK() OVER (ORDER BY sales DESC) AS r "
           "FROM sales ORDER BY r, product LIMIT 3")
    _, rows = wok(sql)
    assert_ordered(rows, [("Widget B", 1500, 1), ("Widget A", 1200, 2),
                          ("Widget B", 1200, 2)])


# --------------------------------------------------------------------------
# Errors: WINDOW_ERROR -> exit code 3
# --------------------------------------------------------------------------

def _window_error(sql):
    res = run(sql, data=WDATA)
    assert res.returncode == 3, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    assert res.stderr.strip() != ""


def test_nested_window_function_is_error():
    _window_error("SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS x FROM sales")


def test_frame_start_unbounded_following_is_error():
    _window_error("SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN UNBOUNDED FOLLOWING "
                  "AND CURRENT ROW) AS x FROM sales")


def test_frame_end_before_start_is_error():
    _window_error("SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN CURRENT ROW "
                  "AND UNBOUNDED PRECEDING) AS x FROM sales")
