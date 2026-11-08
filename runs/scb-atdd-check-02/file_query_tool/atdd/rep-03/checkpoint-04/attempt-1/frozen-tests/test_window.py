"""Acceptance tests for window functions (checkpoint 4)."""

from conftest import HERE, query_fails, query_ok, run_query

WDATA = HERE / "data_window"


def q(sql):
    return query_ok(sql, data=WDATA)


def by_id(rows):
    return {r[0]: r[1:] for r in rows}


def col_by_id(sql):
    header, rows = q(sql)
    assert len(header) == 2
    return {r[0]: r[1] for r in rows}


def assert_close(actual, expected):
    assert abs(float(actual) - expected) < 1e-6, (actual, expected)


def window_error(sql):
    res = query_fails(sql, data=WDATA)
    assert res.returncode == 3, (
        f"expected WINDOW_ERROR exit code 3, got {res.returncode}\n"
        f"stdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return res


# ---------------------------------------------------------------- spec examples


def test_spec_running_total():
    header, rows = q("""SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date""")
    assert header == ["region", "product", "sales", "running_total"]
    assert rows == [
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ]


def test_spec_window_over_entire_result():
    header, rows = q("""SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales""")
    assert header == ["region", "product", "sales", "total_sales"]
    assert sorted(rows) == sorted([
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ])


def test_spec_rank_within_partitions():
    header, rows = q("""SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank""")
    assert header == ["region", "product", "sales", "sales_rank"]
    assert rows == [
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ]


def test_spec_multiple_windows_with_frame_clause():
    header, rows = q("""SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num""")
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert [r[:5] for r in rows] == [
        ["EU", "Widget B", "1200", "1", "2"],
        ["EU", "Widget A", "900", "2", "4"],
        ["EU", "Widget A", "800", "3", "5"],
        ["NA", "Widget B", "1500", "1", "1"],
        ["NA", "Widget A", "1200", "2", "2"],
        ["NA", "Widget A", "1000", "3", "3"],
    ]
    expected = [1050, 2900 / 3, 850, 1350, 3700 / 3, 1100]
    for r, e in zip(rows, expected):
        assert_close(r[5], e)


# ---------------------------------------------------------------- frames


def test_sliding_rows_frame_with_order_by():
    header, rows = q("""SELECT region, date,
    AVG(sales) OVER (PARTITION BY region ORDER BY date
                     ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS ma
FROM sales ORDER BY region, date""")
    assert header == ["region", "date", "ma"]
    expected = [1000, 2900 / 3, 1050, 1250, 3700 / 3, 1350]
    assert [r[:2] for r in rows] == [
        ["EU", "2023-01-01"], ["EU", "2023-01-02"], ["EU", "2023-01-03"],
        ["NA", "2023-01-01"], ["NA", "2023-01-02"], ["NA", "2023-01-03"],
    ]
    for r, e in zip(rows, expected):
        assert_close(r[2], e)


def test_default_range_frame_includes_peers():
    got = col_by_id("SELECT id, SUM(val) OVER (ORDER BY score) AS s FROM scores")
    assert got == {"4": "1", "1": "6", "2": "13", "3": "13", "6": "16", "7": "20", "5": "22"}


def test_explicit_range_frames_include_peers():
    for frame in ("RANGE UNBOUNDED PRECEDING",
                  "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        got = col_by_id(f"SELECT id, COUNT(*) OVER (ORDER BY score {frame}) AS c FROM scores")
        assert got == {"4": "1", "1": "2", "2": "4", "3": "4", "6": "5", "7": "6", "5": "7"}, frame


def test_rows_frames_running_sum_and_count():
    for frame in ("ROWS UNBOUNDED PRECEDING",
                  "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"):
        header, rows = q(f"""SELECT id,
    SUM(val) OVER (ORDER BY id {frame}) AS s,
    COUNT(val) OVER (ORDER BY id {frame}) AS c
FROM scores ORDER BY id""")
        assert header == ["id", "s", "c"]
        assert rows == [
            ["1", "5", "1"], ["2", "5", "1"], ["3", "12", "2"], ["4", "13", "3"],
            ["5", "15", "4"], ["6", "18", "5"], ["7", "22", "6"],
        ], frame


def test_running_min_max():
    header, rows = q("""SELECT id,
    MIN(score) OVER (ORDER BY id) AS lo,
    MAX(score) OVER (ORDER BY id) AS hi
FROM scores ORDER BY id""")
    assert header == ["id", "lo", "hi"]
    assert rows == [
        ["1", "10", "10"], ["2", "10", "20"], ["3", "10", "20"], ["4", "5", "20"],
        ["5", "5", "20"], ["6", "5", "30"], ["7", "5", "40"],
    ]


# ---------------------------------------------------------------- ranking


def test_rank_and_dense_rank_ties_nulls_last_desc():
    header, rows = q("""SELECT id,
    RANK() OVER (ORDER BY score DESC) AS r,
    DENSE_RANK() OVER (ORDER BY score DESC) AS dr
FROM scores ORDER BY id""")
    assert header == ["id", "r", "dr"]
    assert by_id(rows) == {
        "1": ["5", "4"], "2": ["3", "3"], "3": ["3", "3"], "4": ["6", "5"],
        "5": ["7", "6"], "6": ["2", "2"], "7": ["1", "1"],
    }


def test_rank_nulls_last_asc():
    got = col_by_id("SELECT id, RANK() OVER (ORDER BY score ASC) AS r FROM scores")
    assert got == {"4": "1", "1": "2", "2": "3", "3": "3", "6": "5", "7": "6", "5": "7"}


def test_row_number_multi_key_order():
    got = col_by_id("SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id) AS rn FROM scores")
    assert got == {"7": "1", "6": "2", "2": "3", "3": "4", "1": "5", "4": "6", "5": "7"}
    got = col_by_id("SELECT id, ROW_NUMBER() OVER (ORDER BY score, id DESC) AS rn FROM scores")
    assert got == {"4": "1", "1": "2", "3": "3", "2": "4", "6": "5", "7": "6", "5": "7"}


def test_row_number_partitioned_with_null_partition():
    got = col_by_id(
        "SELECT id, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY id) AS rn FROM scores"
    )
    assert got == {"1": "1", "2": "2", "3": "3", "4": "1", "5": "2", "6": "1", "7": "2"}


# ---------------------------------------------------------------- partitions


def test_partition_aggregates_with_null_partition_key():
    header, rows = q("""SELECT id,
    COUNT(*) OVER (PARTITION BY grp) AS n,
    COUNT(val) OVER (PARTITION BY grp) AS nv,
    SUM(val) OVER (PARTITION BY grp) AS s,
    MIN(score) OVER (PARTITION BY grp) AS lo,
    MAX(score) OVER (PARTITION BY grp) AS hi
FROM scores ORDER BY id""")
    assert header == ["id", "n", "nv", "s", "lo", "hi"]
    assert rows == [
        ["1", "3", "2", "12", "10", "20"],
        ["2", "3", "2", "12", "10", "20"],
        ["3", "3", "2", "12", "10", "20"],
        ["4", "2", "2", "3", "5", "5"],
        ["5", "2", "2", "3", "5", "5"],
        ["6", "2", "2", "7", "30", "40"],
        ["7", "2", "2", "7", "30", "40"],
    ]


def test_partition_avg():
    got = col_by_id("SELECT id, AVG(score) OVER (PARTITION BY grp) AS a FROM scores")
    expected = {"1": 50 / 3, "2": 50 / 3, "3": 50 / 3, "4": 5, "5": 5, "6": 35, "7": 35}
    assert set(got) == set(expected)
    for k, e in expected.items():
        assert_close(got[k], e)


def test_qualified_partition_column_and_alias():
    got = col_by_id("""SELECT s.id, COUNT(*) OVER (PARTITION BY s.grp ORDER BY s.id) AS c
FROM scores AS s""")
    assert got == {"1": "1", "2": "2", "3": "3", "4": "1", "5": "2", "6": "1", "7": "2"}


def test_window_applied_after_where():
    got = col_by_id("""SELECT id, COUNT(*) OVER () AS c FROM scores WHERE grp = 'a'""")
    assert got == {"1": "3", "2": "3", "3": "3"}


def test_lowercase_window_keywords():
    got = col_by_id("""select id, row_number() over (partition by grp order by id desc) as rn
from scores""")
    assert got == {"3": "1", "2": "2", "1": "3", "5": "1", "4": "2", "7": "1", "6": "2"}


# ---------------------------------------------------------------- errors


def test_nested_window_function_is_window_error():
    window_error(
        "SELECT id, SUM(ROW_NUMBER() OVER (ORDER BY id)) OVER () AS x FROM scores"
    )


def test_frame_start_after_end_is_window_error():
    window_error(
        "SELECT id, SUM(val) OVER (ORDER BY id ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING) AS x FROM scores"
    )


def test_frame_starting_unbounded_following_is_window_error():
    window_error(
        "SELECT id, SUM(val) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW) AS x FROM scores"
    )


def test_misordered_window_spec_is_window_error():
    window_error(
        "SELECT id, SUM(val) OVER (ORDER BY id PARTITION BY grp) AS x FROM scores"
    )


def test_window_function_in_where_fails():
    query_fails(
        "SELECT id FROM scores WHERE ROW_NUMBER() OVER (ORDER BY id) = 1", data=WDATA
    )


def test_plain_query_on_window_data_still_works():
    header, rows = q("SELECT id, score FROM scores WHERE id = 1")
    assert header == ["id", "score"]
    assert rows == [["1", "10"]]
