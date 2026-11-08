"""Acceptance tests for window functions (checkpoint 4)."""

from conftest import ACCEPTANCE_DIR, norm_rows, parse_markdown, query_ok, read_csv, run_query

WDATA = ACCEPTANCE_DIR / "data_window"


def q(sql):
    return query_ok(sql, data=WDATA)


def as_set(rows):
    return sorted(norm_rows(rows), key=repr)


# ---------------------------------------------------------------- spec examples


def test_example1_running_total():
    header, rows = q(
        """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date"""
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert norm_rows(rows) == norm_rows(
        [
            ["EU", "Widget A", "800", "800"],
            ["EU", "Widget B", "1200", "2000"],
            ["EU", "Widget A", "900", "2900"],
            ["NA", "Widget A", "1000", "1000"],
            ["NA", "Widget B", "1500", "2500"],
            ["NA", "Widget A", "1200", "3700"],
        ]
    )


def test_example2_window_over_entire_result():
    header, rows = q(
        """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales"""
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert as_set(rows) == as_set(
        [
            ["EU", "Widget A", "800", "6600"],
            ["EU", "Widget B", "1200", "6600"],
            ["NA", "Widget A", "1000", "6600"],
            ["NA", "Widget B", "1500", "6600"],
            ["NA", "Widget A", "1200", "6600"],
            ["EU", "Widget A", "900", "6600"],
        ]
    )


def test_example3_rank_within_partitions():
    header, rows = q(
        """SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank"""
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert norm_rows(rows) == norm_rows(
        [
            ["EU", "Widget B", "1200", "1"],
            ["EU", "Widget A", "900", "2"],
            ["EU", "Widget A", "800", "3"],
            ["NA", "Widget B", "1500", "1"],
            ["NA", "Widget A", "1200", "2"],
            ["NA", "Widget A", "1000", "3"],
        ]
    )


EX4_EXPECTED = [
    ["EU", "Widget B", "1200", "1", "2", "1050"],
    ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
    ["EU", "Widget A", "800", "3", "5", "850"],
    ["NA", "Widget B", "1500", "1", "1", "1350"],
    ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
    ["NA", "Widget A", "1000", "3", "3", "1100"],
]


def test_example4_multiple_windows_with_frame_clause():
    header, rows = q(
        """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num"""
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert norm_rows(rows) == norm_rows(EX4_EXPECTED)


def test_moving_average_with_explicit_order():
    header, rows = q(
        """SELECT region, product, sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ORDER BY sales DESC
                     ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num"""
    )
    assert norm_rows(rows) == norm_rows(EX4_EXPECTED)


# ---------------------------------------------------------------- ranking


def test_rank_dense_rank_ties_and_nulls_last_desc():
    header, rows = q(
        """SELECT name,
    RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS r,
    DENSE_RANK() OVER (PARTITION BY grp ORDER BY score DESC) AS dr
FROM scores"""
    )
    assert header == ["name", "r", "dr"]
    assert as_set(rows) == as_set(
        [
            ["a1", "3", "2"],
            ["a2", "1", "1"],
            ["a3", "1", "1"],
            ["a4", "4", "3"],
            ["b1", "1", "1"],
            ["b3", "1", "1"],
            ["b2", "3", "2"],
            ["n1", "1", "1"],
            ["n2", "2", "2"],
        ]
    )


def test_rank_nulls_last_asc():
    header, rows = q(
        """SELECT name, RANK() OVER (PARTITION BY grp ORDER BY score ASC) AS r
FROM scores"""
    )
    assert as_set(rows) == as_set(
        [
            ["a1", "1"],
            ["a2", "2"],
            ["a3", "2"],
            ["a4", "4"],
            ["b1", "1"],
            ["b3", "1"],
            ["b2", "3"],
            ["n2", "1"],
            ["n1", "2"],
        ]
    )


def test_row_number_unique_order_and_null_partition():
    header, rows = q(
        """SELECT grp, name,
    ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC, name) AS rn
FROM scores
ORDER BY name"""
    )
    assert header == ["grp", "name", "rn"]
    assert norm_rows(rows) == norm_rows(
        [
            ["A", "a1", "3"],
            ["A", "a2", "1"],
            ["A", "a3", "2"],
            ["A", "a4", "4"],
            ["B", "b1", "1"],
            ["B", "b2", "3"],
            ["B", "b3", "2"],
            ["NULL", "n1", "1"],
            ["NULL", "n2", "2"],
        ]
    )


def test_row_number_ties_are_distinct_numbers():
    header, rows = q(
        """SELECT grp, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score) AS rn
FROM scores"""
    )
    by_grp = {}
    for g, rn in rows:
        by_grp.setdefault(g, []).append(int(rn))
    assert {g: sorted(v) for g, v in by_grp.items()} == {
        "A": [1, 2, 3, 4],
        "B": [1, 2, 3],
        "NULL": [1, 2],
    }


def test_row_number_over_whole_result_with_order():
    header, rows = q(
        "SELECT name, ROW_NUMBER() OVER (ORDER BY name DESC) AS rn FROM scores ORDER BY rn"
    )
    assert [r[0] for r in rows] == ["n2", "n1", "b3", "b2", "b1", "a4", "a3", "a2", "a1"]
    assert [r[1] for r in rows] == [str(i) for i in range(1, 10)]


# ---------------------------------------------------------------- aggregates


def test_partition_aggregates_without_order():
    header, rows = q(
        """SELECT name,
    COUNT(*) OVER (PARTITION BY grp) AS c_all,
    COUNT(score) OVER (PARTITION BY grp) AS c_score,
    SUM(score) OVER (PARTITION BY grp) AS s,
    MIN(score) OVER (PARTITION BY grp) AS mn,
    MAX(score) OVER (PARTITION BY grp) AS mx,
    AVG(score) OVER (PARTITION BY grp) AS av
FROM scores"""
    )
    assert header == ["name", "c_all", "c_score", "s", "mn", "mx", "av"]
    a = ["4", "3", "50", "10", "20", "16.6666666667"]
    b = ["3", "2", "10", "5", "5", "5"]
    n = ["2", "2", "10", "3", "7", "5"]
    assert as_set(rows) == as_set(
        [["a1", *a], ["a2", *a], ["a3", *a], ["a4", *a],
         ["b1", *b], ["b2", *b], ["b3", *b],
         ["n1", *n], ["n2", *n]]
    )


def test_count_star_over_empty_window():
    header, rows = q("SELECT name, COUNT(*) OVER () AS c FROM scores")
    assert len(rows) == 9
    assert {r[1] for r in rows} == {"9"}


def test_default_range_frame_includes_peers():
    header, rows = q(
        """SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score) AS s,
    COUNT(*) OVER (PARTITION BY grp ORDER BY score) AS c
FROM scores"""
    )
    assert as_set(rows) == as_set(
        [
            ["a1", "10", "1"],
            ["a2", "50", "3"],
            ["a3", "50", "3"],
            ["a4", "50", "4"],
            ["b1", "10", "2"],
            ["b3", "10", "2"],
            ["b2", "10", "3"],
            ["n2", "3", "1"],
            ["n1", "10", "2"],
        ]
    )


def test_explicit_range_frames_match_default():
    expected = as_set(
        [["a1", "10"], ["a2", "50"], ["a3", "50"], ["a4", "50"],
         ["b1", "10"], ["b3", "10"], ["b2", "10"], ["n2", "3"], ["n1", "10"]]
    )
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        header, rows = q(
            f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS s "
            "FROM scores"
        )
        assert as_set(rows) == expected, frame


def test_rows_frames_running_sum_unique_order():
    expected = as_set(
        [["a1", "10"], ["a2", "30"], ["a3", "50"], ["a4", "50"],
         ["b1", "5"], ["b3", "10"], ["b2", "10"], ["n2", "3"], ["n1", "10"]]
    )
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        header, rows = q(
            f"SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score, name {frame}) AS s "
            "FROM scores"
        )
        assert as_set(rows) == expected, frame


def test_rows_frame_does_not_include_peers():
    header, rows = q(
        """SELECT grp, COUNT(*) OVER (PARTITION BY grp ORDER BY score ROWS UNBOUNDED PRECEDING) AS c
FROM scores"""
    )
    by_grp = {}
    for g, c in rows:
        by_grp.setdefault(g, []).append(int(c))
    assert {g: sorted(v) for g, v in by_grp.items()} == {
        "A": [1, 2, 3, 4],
        "B": [1, 2, 3],
        "NULL": [1, 2],
    }


def test_running_min_max_avg():
    header, rows = q(
        """SELECT region, date,
    MIN(sales) OVER (PARTITION BY region ORDER BY date) AS mn,
    MAX(sales) OVER (PARTITION BY region ORDER BY date) AS mx,
    AVG(sales) OVER (PARTITION BY region ORDER BY date) AS av
FROM sales
ORDER BY region, date"""
    )
    assert header == ["region", "date", "mn", "mx", "av"]
    assert norm_rows(rows) == norm_rows(
        [
            ["EU", "2023-01-01", "800", "800", "800"],
            ["EU", "2023-01-02", "800", "1200", "1000"],
            ["EU", "2023-01-03", "800", "1200", "966.666666666667"],
            ["NA", "2023-01-01", "1000", "1000", "1000"],
            ["NA", "2023-01-02", "1000", "1500", "1250"],
            ["NA", "2023-01-03", "1000", "1500", "1233.33333333333"],
        ]
    )


def test_partition_by_multiple_columns():
    header, rows = q(
        """SELECT region, product, SUM(sales) OVER (PARTITION BY region, product) AS s
FROM sales"""
    )
    assert as_set(rows) == as_set(
        [
            ["NA", "Widget A", "2200"],
            ["NA", "Widget B", "1500"],
            ["EU", "Widget A", "1700"],
            ["EU", "Widget B", "1200"],
            ["NA", "Widget A", "2200"],
            ["EU", "Widget A", "1700"],
        ]
    )


def test_where_is_applied_before_window():
    header, rows = q(
        """SELECT name, COUNT(*) OVER () AS c, SUM(score) OVER () AS s
FROM scores WHERE grp = 'A'"""
    )
    assert as_set(rows) == as_set(
        [["a1", "4", "50"], ["a2", "4", "50"], ["a3", "4", "50"], ["a4", "4", "50"]]
    )


def test_qualified_column_refs_in_window_spec():
    header, rows = q(
        """SELECT s.region, s.sales,
    RANK() OVER (PARTITION BY s.region ORDER BY s.sales) AS r
FROM sales AS s
ORDER BY s.region, r"""
    )
    assert norm_rows(rows) == norm_rows(
        [
            ["EU", "800", "1"],
            ["EU", "900", "2"],
            ["EU", "1200", "3"],
            ["NA", "1000", "1"],
            ["NA", "1200", "2"],
            ["NA", "1500", "3"],
        ]
    )


def test_order_by_window_alias_desc_with_limit():
    header, rows = q(
        """SELECT product, sales, ROW_NUMBER() OVER (ORDER BY sales) AS rn
FROM sales ORDER BY rn DESC LIMIT 2"""
    )
    assert norm_rows(rows) == norm_rows([["Widget B", "1500", "6"], ["Widget B", "1200", "5"]]) \
        or norm_rows(rows) == norm_rows([["Widget B", "1500", "6"], ["Widget A", "1200", "5"]])
    assert rows[0] == ["Widget B", "1500", "6"]


def test_window_result_written_to_out_csv(tmp_path):
    out = tmp_path / "w.csv"
    res = run_query(
        """SELECT region, sales, RANK() OVER (PARTITION BY region ORDER BY sales DESC) AS rk
FROM sales ORDER BY region, rk""",
        data=WDATA,
        out=out,
    )
    assert res.returncode == 0, res.stderr
    expected = [
        ["EU", "1200", "1"], ["EU", "900", "2"], ["EU", "800", "3"],
        ["NA", "1500", "1"], ["NA", "1200", "2"], ["NA", "1000", "3"],
    ]
    _, rows = parse_markdown(res.stdout)
    assert norm_rows(rows) == norm_rows(expected)
    content = read_csv(out)
    assert content[0] == ["region", "sales", "rk"]
    assert norm_rows(content[1:]) == norm_rows(expected)


def test_keywords_case_insensitive():
    header, rows = q(
        """select region, sum(sales) over (partition by region order by date
    rows between unbounded preceding and current row) as rt
from sales order by region, rt"""
    )
    assert norm_rows(rows) == norm_rows(
        [["EU", "800"], ["EU", "2000"], ["EU", "2900"],
         ["NA", "1000"], ["NA", "2500"], ["NA", "3700"]]
    )


# ---------------------------------------------------------------- errors (exit code 3)


def _window_error(sql):
    res = run_query(sql, data=WDATA)
    assert res.returncode == 3, (
        f"expected exit 3, got {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )


def test_nested_window_function_is_error():
    _window_error(
        "SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS x FROM sales"
    )


def test_nested_window_in_window_spec_is_error():
    _window_error(
        "SELECT RANK() OVER (ORDER BY SUM(sales) OVER ()) AS x FROM sales"
    )


def test_frame_end_before_start_is_error():
    _window_error(
        """SELECT SUM(sales) OVER (ORDER BY date
    ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) AS x FROM sales"""
    )


def test_frame_start_unbounded_following_is_error():
    _window_error(
        "SELECT SUM(sales) OVER (ORDER BY date ROWS UNBOUNDED FOLLOWING) AS x FROM sales"
    )


def test_order_by_before_partition_by_is_invalid_spec():
    _window_error(
        "SELECT SUM(sales) OVER (ORDER BY date PARTITION BY region) AS x FROM sales"
    )

