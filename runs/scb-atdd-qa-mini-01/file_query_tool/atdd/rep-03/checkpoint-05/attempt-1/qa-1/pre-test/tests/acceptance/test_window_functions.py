"""Checkpoint 4: window functions (aggregate + ranking), PARTITION BY,
ORDER BY inside OVER (NULLS LAST), frame clauses and WINDOW_ERROR (code 3)."""
from conftest import HERE, norm, norm_rows, query_ok, read_csv, run_query

WIN = HERE / "data_window"


def q(sql, **kw):
    return query_ok(sql, data=WIN, **kw)


def err(sql):
    return run_query(sql, data=WIN)


# ---------------------------------------------------------------- spec examples

def test_spec_example1_running_total():
    header, rows = q(
        "SELECT \n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total\n"
        "FROM sales\nORDER BY region, date"
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert norm_rows(rows) == [
        ("EU", "Widget A", 800, 800),
        ("EU", "Widget B", 1200, 2000),
        ("EU", "Widget A", 900, 2900),
        ("NA", "Widget A", 1000, 1000),
        ("NA", "Widget B", 1500, 2500),
        ("NA", "Widget A", 1200, 3700),
    ]


def test_spec_example2_window_over_entire_result():
    header, rows = q(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER () as total_sales\nFROM sales"
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert sorted(norm_rows(rows)) == sorted([
        ("EU", "Widget A", 800, 6600),
        ("EU", "Widget B", 1200, 6600),
        ("NA", "Widget A", 1000, 6600),
        ("NA", "Widget B", 1500, 6600),
        ("NA", "Widget A", 1200, 6600),
        ("EU", "Widget A", 900, 6600),
    ])


def test_spec_example3_rank_within_partitions():
    header, rows = q(
        "SELECT \n    region,\n    product,\n    sales,\n"
        "    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank\n"
        "FROM sales\nORDER BY region, sales_rank"
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert norm_rows(rows) == [
        ("EU", "Widget B", 1200, 1),
        ("EU", "Widget A", 900, 2),
        ("EU", "Widget A", 800, 3),
        ("NA", "Widget B", 1500, 1),
        ("NA", "Widget A", 1200, 2),
        ("NA", "Widget A", 1000, 3),
    ]


def test_spec_example4_multiple_windows_ranking_columns():
    header, rows = q(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num"
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert [tuple(r[:5]) for r in norm_rows(rows)] == [
        ("EU", "Widget B", 1200, 1, 2),
        ("EU", "Widget A", 900, 2, 4),
        ("EU", "Widget A", 800, 3, 5),
        ("NA", "Widget B", 1500, 1, 1),
        ("NA", "Widget A", 1200, 2, 2),
        ("NA", "Widget A", 1000, 3, 3),
    ]


def test_moving_average_rows_between_with_explicit_order():
    _, rows = q(
        "SELECT region, sales, "
        "AVG(sales) OVER (PARTITION BY region ORDER BY sales DESC "
        "ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS moving_avg "
        "FROM sales ORDER BY region, sales DESC"
    )
    assert norm_rows(rows) == [
        ("EU", 1200, 1050),
        ("EU", 900, norm("966.666666666667")),
        ("EU", 800, 850),
        ("NA", 1500, 1350),
        ("NA", 1200, norm("1233.33333333333")),
        ("NA", 1000, 1100),
    ]


# ---------------------------------------------------------------- ranking

def test_rank_and_dense_rank_with_ties_over_whole_table():
    _, rows = q(
        "SELECT sales, RANK() OVER (ORDER BY sales DESC) AS r, "
        "DENSE_RANK() OVER (ORDER BY sales DESC) AS d FROM sales ORDER BY sales DESC"
    )
    assert norm_rows(rows) == [
        (1500, 1, 1), (1200, 2, 2), (1200, 2, 2), (1000, 4, 3), (900, 5, 4), (800, 6, 5)
    ]


def test_row_number_with_multiple_order_keys():
    _, rows = q(
        "SELECT player, ROW_NUMBER() OVER (PARTITION BY team ORDER BY pts DESC, player ASC) AS rn "
        "FROM scores WHERE team = 'A' ORDER BY rn"
    )
    assert rows == [["p2", "1"], ["p3", "2"], ["p1", "3"], ["p4", "4"]]


def test_nulls_sort_last_in_descending_window_order():
    _, rows = q(
        "SELECT player, RANK() OVER (PARTITION BY team ORDER BY pts DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY team ORDER BY pts DESC) AS d "
        "FROM scores WHERE team = 'A' ORDER BY player"
    )
    assert norm_rows(rows) == [("p1", 3, 2), ("p2", 1, 1), ("p3", 1, 1), ("p4", 4, 3)]


def test_nulls_sort_last_in_ascending_window_order():
    _, rows = q(
        "SELECT player, RANK() OVER (PARTITION BY team ORDER BY pts ASC) AS r "
        "FROM scores WHERE team = 'A' ORDER BY player"
    )
    assert norm_rows(rows) == [("p1", 1), ("p2", 2), ("p3", 2), ("p4", 4)]


# ---------------------------------------------------------------- partitions

def test_null_partition_keys_form_own_partition():
    _, rows = q(
        "SELECT player, COUNT(*) OVER (PARTITION BY team) AS n, "
        "SUM(pts) OVER (PARTITION BY team) AS s FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == [
        ("p1", 4, 50), ("p2", 4, 50), ("p3", 4, 50), ("p4", 4, 50),
        ("p5", 2, 35), ("p6", 2, 10), ("p7", 2, 10), ("p8", 2, 35),
    ]


def test_multiple_partition_columns():
    _, rows = q(
        "SELECT region, product, COUNT(*) OVER (PARTITION BY region, product) AS n "
        "FROM sales ORDER BY region, product, date"
    )
    assert norm_rows(rows) == [
        ("EU", "Widget A", 2), ("EU", "Widget A", 2), ("EU", "Widget B", 1),
        ("NA", "Widget A", 2), ("NA", "Widget A", 2), ("NA", "Widget B", 1),
    ]


def test_qualified_column_refs_with_table_alias():
    _, rows = q(
        "SELECT s.region, s.date, SUM(s.sales) OVER (PARTITION BY s.region ORDER BY s.date) AS rt "
        "FROM sales AS s ORDER BY s.region, s.date"
    )
    assert [r[2] for r in norm_rows(rows)] == [800, 2000, 2900, 1000, 2500, 3700]


def test_lowercase_keywords():
    _, rows = q(
        "select region, sum(sales) over (partition by region order by date "
        "rows between unbounded preceding and current row) as rt "
        "from sales order by region, rt"
    )
    assert [r[1] for r in norm_rows(rows)] == [800, 2000, 2900, 1000, 2500, 3700]


# ---------------------------------------------------------------- aggregates

def test_min_max_avg_over_partition():
    _, rows = q(
        "SELECT player, MIN(pts) OVER (PARTITION BY team) AS lo, "
        "MAX(pts) OVER (PARTITION BY team) AS hi, AVG(pts) OVER (PARTITION BY team) AS av "
        "FROM scores ORDER BY player"
    )
    a = round(50 / 3, 6)
    assert norm_rows(rows) == [
        ("p1", 10, 20, a), ("p2", 10, 20, a), ("p3", 10, 20, a), ("p4", 10, 20, a),
        ("p5", 5, 30, 17.5), ("p6", 3, 7, 5), ("p7", 3, 7, 5), ("p8", 5, 30, 17.5),
    ]


def test_running_min_max_without_partition():
    _, rows = q(
        "SELECT player, MIN(pts) OVER (ORDER BY player) AS lo, "
        "MAX(pts) OVER (ORDER BY player) AS hi FROM scores ORDER BY player"
    )
    assert norm_rows(rows) == [
        ("p1", 10, 10), ("p2", 10, 20), ("p3", 10, 20), ("p4", 10, 20),
        ("p5", 5, 20), ("p6", 5, 20), ("p7", 3, 20), ("p8", 3, 30),
    ]


def test_count_star_vs_count_column_running():
    _, rows = q(
        "SELECT player, COUNT(*) OVER (ORDER BY pts) AS c_all, "
        "COUNT(pts) OVER (ORDER BY pts) AS c_pts FROM scores WHERE team = 'A' ORDER BY player"
    )
    assert norm_rows(rows) == [("p1", 1, 1), ("p2", 3, 3), ("p3", 3, 3), ("p4", 4, 3)]


# ---------------------------------------------------------------- frames

def test_default_frame_is_range_including_peers():
    _, rows = q(
        "SELECT player, SUM(pts) OVER (PARTITION BY team ORDER BY pts) AS s "
        "FROM scores WHERE team = 'A' ORDER BY player"
    )
    assert norm_rows(rows) == [("p1", 10), ("p2", 50), ("p3", 50), ("p4", 50)]


def test_explicit_range_frames_match_default():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = q(
            f"SELECT player, SUM(pts) OVER (PARTITION BY team ORDER BY pts {frame}) AS s "
            "FROM scores WHERE team = 'A' ORDER BY player"
        )
        assert norm_rows(rows) == [("p1", 10), ("p2", 50), ("p3", 50), ("p4", 50)], frame


def test_rows_frames_are_physical():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        _, rows = q(
            f"SELECT player, SUM(pts) OVER (PARTITION BY team ORDER BY pts, player {frame}) AS s, "
            f"COUNT(*) OVER (PARTITION BY team ORDER BY pts, player {frame}) AS n "
            "FROM scores WHERE team = 'A' ORDER BY player"
        )
        assert norm_rows(rows) == [("p1", 10, 1), ("p2", 30, 2), ("p3", 50, 3), ("p4", 50, 4)], frame


# ---------------------------------------------------------------- interaction

def test_window_applies_after_where():
    _, rows = q(
        "SELECT product, SUM(sales) OVER () AS t, COUNT(*) OVER () AS n "
        "FROM sales WHERE region = 'NA' ORDER BY date"
    )
    assert norm_rows(rows) == [("Widget A", 3700, 3), ("Widget B", 3700, 3), ("Widget A", 3700, 3)]


def test_window_with_limit_computed_before_limit():
    _, rows = q(
        "SELECT sales, SUM(sales) OVER () AS t FROM sales ORDER BY sales DESC LIMIT 2"
    )
    assert norm_rows(rows) == [(1500, 6600), (1200, 6600)]


def test_window_result_written_to_csv(tmp_out):
    q(
        "SELECT region, date, ROW_NUMBER() OVER (PARTITION BY region ORDER BY date) AS rn "
        "FROM sales ORDER BY region, rn",
        out=tmp_out,
    )
    h, r = read_csv(tmp_out)
    assert h == ["region", "date", "rn"]
    assert [(x[0], norm(x[2])) for x in r] == [
        ("EU", 1), ("EU", 2), ("EU", 3), ("NA", 1), ("NA", 2), ("NA", 3)
    ]


# ---------------------------------------------------------------- errors (code 3)

def test_nested_window_error_exit_code_3():
    res = err("SELECT SUM(SUM(sales) OVER ()) OVER () AS x FROM sales")
    assert res.returncode == 3, res.stderr


def test_frame_end_before_start_is_frame_error():
    res = err(
        "SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) AS x "
        "FROM sales"
    )
    assert res.returncode == 3, res.stderr


def test_frame_starting_unbounded_following_is_frame_error():
    res = err("SELECT SUM(sales) OVER (ORDER BY date ROWS UNBOUNDED FOLLOWING) AS x FROM sales")
    assert res.returncode == 3, res.stderr


def test_invalid_window_spec_fails():
    res = err("SELECT RANK() OVER (PARTITION BY region ORDER BY) AS x FROM sales")
    assert res.returncode != 0
    assert "| x" not in res.stdout


def test_spec_example4_moving_avg_values():
    _, rows = q(
        "SELECT region, product, sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales ORDER BY region, row_num"
    )
    assert [r[5] for r in rows] == [
        "1050", "966.666666666667", "850", "1350", "1233.33333333333", "1100"
    ]
