"""Checkpoint 4: window functions (aggregate + ranking) with PARTITION BY,
ORDER BY and frame clauses, plus WINDOW_ERROR (exit code 3) handling."""
import csv

from test_query_files import HERE, norm_rows, query_ok, run

WIN = HERE / "data_window"


def q(sql):
    return query_ok(sql, data=WIN)


def by_name(header, rows, key="name"):
    """Map key column value -> normalized row dict."""
    idx = header.index(key)
    return {r[idx]: dict(zip(header, r)) for r in norm_rows(rows)}


# ------------------------------------------------------------ spec examples
def test_spec_running_total():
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


def test_spec_window_over_entire_result():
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


def test_spec_rank_within_partitions():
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


def test_spec_multiple_windows_with_frame():
    header, rows = q(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num"
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert norm_rows(rows) == [
        ("EU", "Widget B", 1200, 1, 2, 1050),
        ("EU", "Widget A", 900, 2, 4, round(2900 / 3, 6)),
        ("EU", "Widget A", 800, 3, 5, 850),
        ("NA", "Widget B", 1500, 1, 1, 1350),
        ("NA", "Widget A", 1200, 2, 2, round(3700 / 3, 6)),
        ("NA", "Widget A", 1000, 3, 3, 1100),
    ]


# ------------------------------------------------------------ ranking
def test_row_number_nulls_last_desc_and_null_partition():
    header, rows = q(
        "SELECT grp, name, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC) AS rn "
        "FROM scores"
    )
    assert header == ["grp", "name", "rn"]
    m = by_name(header, rows)
    assert len(m) == 8
    assert {m["a3"]["rn"], m["a4"]["rn"]} == {1, 2}
    assert m["a1"]["rn"] == 3
    assert m["a2"]["rn"] == 4  # NULL score sorts last even in DESC
    assert m["b1"]["rn"] == 1 and m["b2"]["rn"] == 2
    # NULL grp rows form their own partition
    assert m["n1"]["rn"] == 1 and m["n2"]["rn"] == 2
    assert m["n1"]["grp"] == "NULL"


def test_row_number_nulls_last_asc():
    header, rows = q(
        "SELECT name, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score ASC) AS rn FROM scores"
    )
    m = by_name(header, rows)
    assert m["a1"]["rn"] == 1
    assert {m["a3"]["rn"], m["a4"]["rn"]} == {2, 3}
    assert m["a2"]["rn"] == 4
    assert m["b1"]["rn"] == 1 and m["b2"]["rn"] == 2
    assert m["n2"]["rn"] == 1 and m["n1"]["rn"] == 2


def test_rank_and_dense_rank_with_ties():
    header, rows = q(
        "SELECT name, RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS dr "
        "FROM scores WHERE grp = 'A'"
    )
    assert header == ["name", "r", "dr"]
    m = by_name(header, rows)
    assert len(m) == 4
    assert (m["a3"]["r"], m["a3"]["dr"]) == (1, 1)
    assert (m["a4"]["r"], m["a4"]["dr"]) == (1, 1)
    assert (m["a1"]["r"], m["a1"]["dr"]) == (3, 2)
    assert (m["a2"]["r"], m["a2"]["dr"]) == (4, 3)


def test_row_number_multiple_order_items_used_in_outer_order():
    header, rows = q(
        "SELECT region, sales, ROW_NUMBER() OVER (ORDER BY region DESC, sales) AS rn "
        "FROM sales ORDER BY rn"
    )
    assert header == ["region", "sales", "rn"]
    assert norm_rows(rows) == [
        ("NA", 1000, 1), ("NA", 1200, 2), ("NA", 1500, 3),
        ("EU", 800, 4), ("EU", 900, 5), ("EU", 1200, 6),
    ]


# ------------------------------------------------------------ aggregates
def test_count_star_and_count_column_skip_nulls():
    header, rows = q(
        "SELECT name, COUNT(*) OVER (PARTITION BY grp) AS c_all, "
        "COUNT(score) OVER (PARTITION BY grp) AS c_score FROM scores"
    )
    assert header == ["name", "c_all", "c_score"]
    m = by_name(header, rows)
    for n in ("a1", "a2", "a3", "a4"):
        assert (m[n]["c_all"], m[n]["c_score"]) == (4, 3)
    for n in ("b1", "b2"):
        assert (m[n]["c_all"], m[n]["c_score"]) == (2, 1)
    for n in ("n1", "n2"):
        assert (m[n]["c_all"], m[n]["c_score"]) == (2, 2)


def test_min_max_avg_over_partition():
    header, rows = q(
        "SELECT name, MIN(score) OVER (PARTITION BY grp) AS lo, "
        "MAX(score) OVER (PARTITION BY grp) AS hi, "
        "AVG(score) OVER (PARTITION BY grp) AS av FROM scores"
    )
    m = by_name(header, rows)
    assert (m["a2"]["lo"], m["a2"]["hi"], m["a2"]["av"]) == (10, 20, round(50 / 3, 6))
    assert (m["b2"]["lo"], m["b2"]["hi"], m["b2"]["av"]) == (5, 5, 5)
    assert (m["n1"]["lo"], m["n1"]["hi"], m["n1"]["av"]) == (3, 7, 5)


def test_partition_by_multiple_columns_qualified():
    header, rows = q(
        "SELECT s.region, s.product, SUM(s.sales) OVER (PARTITION BY s.region, s.product) AS tot "
        "FROM sales AS s"
    )
    assert header == ["region", "product", "tot"]
    assert len(rows) == 6
    assert sorted(set(norm_rows(rows))) == [
        ("EU", "Widget A", 1700), ("EU", "Widget B", 1200),
        ("NA", "Widget A", 2200), ("NA", "Widget B", 1500),
    ]


def test_window_applies_after_where():
    header, rows = q(
        "SELECT product, SUM(sales) OVER () AS t, COUNT(*) OVER () AS n "
        "FROM sales WHERE region = 'NA'"
    )
    assert header == ["product", "t", "n"]
    assert len(rows) == 3
    assert {(r[1], r[2]) for r in norm_rows(rows)} == {(3700, 3)}


# ------------------------------------------------------------ frames
def test_default_frame_is_range_includes_peers():
    header, rows = q(
        "SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score) AS s "
        "FROM scores WHERE grp = 'A'"
    )
    m = by_name(header, rows)
    assert m["a1"]["s"] == 10
    assert m["a3"]["s"] == 50 and m["a4"]["s"] == 50
    assert m["a2"]["s"] == 50


def test_range_unbounded_preceding_explicit():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        header, rows = q(
            f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS s, "
            f"COUNT(*) OVER (PARTITION BY grp ORDER BY score {frame}) AS c "
            "FROM scores WHERE grp = 'A'"
        )
        m = by_name(header, rows)
        assert (m["a1"]["s"], m["a1"]["c"]) == (10, 1), frame
        assert (m["a3"]["s"], m["a3"]["c"]) == (50, 3), frame
        assert (m["a4"]["s"], m["a4"]["c"]) == (50, 3), frame
        assert (m["a2"]["s"], m["a2"]["c"]) == (50, 4), frame


def test_rows_unbounded_preceding_excludes_peers():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        header, rows = q(
            f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS s, "
            f"COUNT(*) OVER (PARTITION BY grp ORDER BY score {frame}) AS c "
            "FROM scores WHERE grp = 'A'"
        )
        m = by_name(header, rows)
        assert (m["a1"]["s"], m["a1"]["c"]) == (10, 1), frame
        got = {(m["a3"]["s"], m["a3"]["c"]), (m["a4"]["s"], m["a4"]["c"])}
        assert got == {(30, 2), (50, 3)}, frame
        assert (m["a2"]["s"], m["a2"]["c"]) == (50, 4), frame


def test_running_max_rows_frame():
    header, rows = q(
        "SELECT date, region, MAX(sales) OVER (ORDER BY date, region "
        "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS m "
        "FROM sales ORDER BY date, region"
    )
    assert [r[2] for r in norm_rows(rows)] == [800, 1000, 1200, 1500, 1500, 1500]


def test_window_result_written_to_out_csv(tmp_path):
    out = tmp_path / "w.csv"
    query_ok(
        "SELECT region, sales, DENSE_RANK() OVER (ORDER BY sales DESC) AS r "
        "FROM sales ORDER BY r, region",
        data=WIN, out=out,
    )
    with out.open(newline="") as fh:
        data = list(csv.reader(fh))
    assert data[0] == ["region", "sales", "r"]
    assert norm_rows(data[1:]) == [
        ("NA", 1500, 1), ("EU", 1200, 2), ("NA", 1200, 2),
        ("NA", 1000, 3), ("EU", 900, 4), ("EU", 800, 5),
    ]


# ------------------------------------------------------------ errors (WINDOW_ERROR = 3)
def _window_error(sql):
    res = run(sql, data=WIN)
    assert res.returncode == 3, (res.returncode, res.stdout, res.stderr)
    assert res.stderr.strip()
    assert "|" not in res.stdout


def test_nested_window_function_is_error():
    _window_error(
        "SELECT region, SUM(SUM(sales) OVER (PARTITION BY region)) OVER () AS x FROM sales"
    )


def test_window_inside_window_spec_is_error():
    _window_error(
        "SELECT region, ROW_NUMBER() OVER (ORDER BY RANK() OVER (ORDER BY sales)) AS x FROM sales"
    )


def test_frame_start_after_end_is_error():
    _window_error(
        "SELECT region, SUM(sales) OVER (ORDER BY date "
        "ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) AS x FROM sales"
    )


def test_frame_unbounded_following_start_is_error():
    _window_error(
        "SELECT region, SUM(sales) OVER (ORDER BY date "
        "ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW) AS x FROM sales"
    )
