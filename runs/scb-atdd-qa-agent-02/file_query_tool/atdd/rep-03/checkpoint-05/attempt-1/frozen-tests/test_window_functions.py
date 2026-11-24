"""Acceptance tests for window functions (checkpoint 4)."""
import json

import pytest

from conftest import HERE, check, parse_csv_file, parse_markdown, run_query, assert_rows

SALES = HERE / "window_data"


def _setup(tmp_path, files, query):
    data = tmp_path / "data"
    data.mkdir()
    for name, content in files.items():
        (data / name).write_text(content, encoding="utf-8")
    sql = tmp_path / "query.sql"
    sql.write_text(query, encoding="utf-8")
    return data, sql


def _sql(tmp_path, query):
    p = tmp_path / "q.sql"
    p.write_text(query, encoding="utf-8")
    return p


def _assert_error(res):
    assert res.returncode != 0, (
        f"expected failure, got exit 0\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    assert "|" not in res.stdout, f"no table expected on error:\n{res.stdout}"


# ---------- Spec examples ----------

def test_example1_running_total(tmp_path):
    q = """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "product", "sales", "running_total"],
        [
            ["EU", "Widget A", "800", "800"],
            ["EU", "Widget B", "1200", "2000"],
            ["EU", "Widget A", "900", "2900"],
            ["NA", "Widget A", "1000", "1000"],
            ["NA", "Widget B", "1500", "2500"],
            ["NA", "Widget A", "1200", "3700"],
        ],
        ordered=True,
    )


def test_example2_window_over_entire_result(tmp_path):
    q = """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "product", "sales", "total_sales"],
        [
            ["EU", "Widget A", "800", "6600"],
            ["EU", "Widget B", "1200", "6600"],
            ["NA", "Widget A", "1000", "6600"],
            ["NA", "Widget B", "1500", "6600"],
            ["NA", "Widget A", "1200", "6600"],
            ["EU", "Widget A", "900", "6600"],
        ],
        ordered=False,
    )


def test_example3_rank_within_partitions(tmp_path):
    q = """SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "product", "sales", "sales_rank"],
        [
            ["EU", "Widget B", "1200", "1"],
            ["EU", "Widget A", "900", "2"],
            ["EU", "Widget A", "800", "3"],
            ["NA", "Widget B", "1500", "1"],
            ["NA", "Widget A", "1200", "2"],
            ["NA", "Widget A", "1000", "3"],
        ],
        ordered=True,
    )


def test_example4_multiple_windows_with_sliding_frame(tmp_path):
    # Same as spec example 4 but with an explicit ORDER BY in the sliding
    # window so that the frame contents are deterministic.
    q = """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ORDER BY sales DESC
                     ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"],
        [
            ["EU", "Widget B", "1200", "1", "2", "1050"],
            ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
            ["EU", "Widget A", "800", "3", "5", "850"],
            ["NA", "Widget B", "1500", "1", "1", "1350"],
            ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
            ["NA", "Widget A", "1000", "3", "3", "1100"],
        ],
        ordered=True,
    )


# ---------- Ranking with ties ----------

TIES_CSV = "name,grp,score\na,x,10\nb,x,20\nc,x,20\nd,x,30\ne,y,5\nf,y,5\n"


def test_row_number_rank_dense_rank_with_ties(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        """SELECT name,
       RANK() OVER (ORDER BY score DESC) AS rk,
       DENSE_RANK() OVER (ORDER BY score DESC) AS drk
FROM t ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "rk", "drk"],
        [
            ["a", "4", "3"],
            ["b", "2", "2"],
            ["c", "2", "2"],
            ["d", "1", "1"],
            ["e", "5", "4"],
            ["f", "5", "4"],
        ],
        ordered=True,
    )


def test_row_number_is_unique_sequence_per_partition(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        """SELECT grp, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score) AS rn
FROM t ORDER BY grp, rn""",
    )
    check(
        run_query(sql, data=data),
        ["grp", "rn"],
        [["x", "1"], ["x", "2"], ["x", "3"], ["x", "4"], ["y", "1"], ["y", "2"]],
        ordered=True,
    )


def test_row_number_with_multi_key_order(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        """SELECT name,
       ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score DESC, name DESC) AS rn
FROM t ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "rn"],
        [["a", "4"], ["b", "3"], ["c", "2"], ["d", "1"], ["e", "2"], ["f", "1"]],
        ordered=True,
    )


# ---------- Aggregate windows ----------

def test_partition_aggregates_without_order(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        """SELECT name,
       COUNT(*) OVER (PARTITION BY grp) AS cnt,
       SUM(score) OVER (PARTITION BY grp) AS total,
       AVG(score) OVER (PARTITION BY grp) AS mean,
       MIN(score) OVER (PARTITION BY grp) AS lo,
       MAX(score) OVER (PARTITION BY grp) AS hi
FROM t ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "cnt", "total", "mean", "lo", "hi"],
        [
            ["a", "4", "80", "20", "10", "30"],
            ["b", "4", "80", "20", "10", "30"],
            ["c", "4", "80", "20", "10", "30"],
            ["d", "4", "80", "20", "10", "30"],
            ["e", "2", "10", "5", "5", "5"],
            ["f", "2", "10", "5", "5", "5"],
        ],
        ordered=True,
    )


def test_default_range_frame_includes_peers(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        """SELECT name,
       SUM(score) OVER (PARTITION BY grp ORDER BY score) AS run_sum,
       COUNT(*) OVER (PARTITION BY grp ORDER BY score) AS run_cnt
FROM t ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "run_sum", "run_cnt"],
        [
            ["a", "10", "1"],
            ["b", "50", "3"],
            ["c", "50", "3"],
            ["d", "80", "4"],
            ["e", "10", "2"],
            ["f", "10", "2"],
        ],
        ordered=True,
    )


@pytest.mark.parametrize(
    "frame",
    ["RANGE UNBOUNDED PRECEDING", "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"],
)
def test_explicit_range_frames_include_peers(tmp_path, frame):
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        f"""SELECT name,
       SUM(score) OVER (PARTITION BY grp ORDER BY score {frame}) AS run_sum
FROM t WHERE grp = 'x' ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "run_sum"],
        [["a", "10"], ["b", "50"], ["c", "50"], ["d", "80"]],
        ordered=True,
    )


@pytest.mark.parametrize(
    "frame",
    ["ROWS UNBOUNDED PRECEDING", "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"],
)
def test_rows_frames_are_physical(tmp_path, frame):
    # Ties are broken by name in the window ORDER BY so ROWS is deterministic.
    data, sql = _setup(
        tmp_path,
        {"t.csv": TIES_CSV},
        f"""SELECT name,
       SUM(score) OVER (ORDER BY score, name {frame}) AS run_sum,
       COUNT(*) OVER (ORDER BY score, name {frame}) AS run_cnt
FROM t ORDER BY name""",
    )
    check(
        run_query(sql, data=data),
        ["name", "run_sum", "run_cnt"],
        [
            ["a", "20", "3"],
            ["b", "40", "4"],
            ["c", "60", "5"],
            ["d", "90", "6"],
            ["e", "5", "1"],
            ["f", "10", "2"],
        ],
        ordered=True,
    )


def test_running_min_max(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": "seq,v\n1,5\n2,3\n3,8\n4,1\n5,9\n"},
        """SELECT seq,
       MIN(v) OVER (ORDER BY seq) AS lo,
       MAX(v) OVER (ORDER BY seq) AS hi
FROM t ORDER BY seq""",
    )
    check(
        run_query(sql, data=data),
        ["seq", "lo", "hi"],
        [["1", "5", "5"], ["2", "3", "5"], ["3", "3", "8"], ["4", "1", "8"], ["5", "1", "9"]],
        ordered=True,
    )


def test_count_column_skips_nulls(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": "id,g,v\n1,a,10\n2,a,\n3,a,30\n4,b,\n"},
        """SELECT id,
       COUNT(v) OVER (PARTITION BY g) AS cv,
       COUNT(*) OVER (PARTITION BY g) AS ca,
       SUM(v) OVER (PARTITION BY g) AS sv,
       AVG(v) OVER (PARTITION BY g) AS av
FROM t ORDER BY id""",
    )
    check(
        run_query(sql, data=data),
        ["id", "cv", "ca", "sv", "av"],
        [
            ["1", "2", "3", "40", "20"],
            ["2", "2", "3", "40", "20"],
            ["3", "2", "3", "40", "20"],
            ["4", "0", "1", "NULL", "NULL"],
        ],
        ordered=True,
    )


def test_partition_by_multiple_columns(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": "a,b,v\n1,x,1\n1,x,2\n1,y,4\n2,x,8\n"},
        """SELECT a, b, v, SUM(v) OVER (PARTITION BY a, b) AS s
FROM t ORDER BY v""",
    )
    check(
        run_query(sql, data=data),
        ["a", "b", "v", "s"],
        [["1", "x", "1", "3"], ["1", "x", "2", "3"], ["1", "y", "4", "4"], ["2", "x", "8", "8"]],
        ordered=True,
    )


def test_sliding_rows_frame_sum(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.csv": "seq,v\n1,1\n2,2\n3,4\n4,8\n"},
        """SELECT seq,
       SUM(v) OVER (ORDER BY seq ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS s
FROM t ORDER BY seq""",
    )
    check(
        run_query(sql, data=data),
        ["seq", "s"],
        [["1", "3"], ["2", "7"], ["3", "14"], ["4", "12"]],
        ordered=True,
    )


# ---------- NULL handling ----------

def test_null_order_key_sorts_last_ascending(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.json": json.dumps([
            {"id": 1, "v": 20},
            {"id": 2, "v": None},
            {"id": 3, "v": 10},
        ])},
        "SELECT id, ROW_NUMBER() OVER (ORDER BY v) AS rn FROM t ORDER BY id",
    )
    check(
        run_query(sql, data=data),
        ["id", "rn"],
        [["1", "2"], ["2", "3"], ["3", "1"]],
        ordered=True,
    )


def test_null_order_key_sorts_last_descending(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.json": json.dumps([
            {"id": 1, "v": 20},
            {"id": 2, "v": None},
            {"id": 3, "v": 10},
        ])},
        "SELECT id, ROW_NUMBER() OVER (ORDER BY v DESC) AS rn FROM t ORDER BY id",
    )
    check(
        run_query(sql, data=data),
        ["id", "rn"],
        [["1", "1"], ["2", "3"], ["3", "2"]],
        ordered=True,
    )


def test_null_partition_key_forms_own_partition(tmp_path):
    data, sql = _setup(
        tmp_path,
        {"t.json": json.dumps([
            {"id": 1, "g": "a", "v": 1},
            {"id": 2, "g": None, "v": 2},
            {"id": 3, "g": "a", "v": 4},
            {"id": 4, "g": None, "v": 8},
        ])},
        """SELECT id, SUM(v) OVER (PARTITION BY g) AS s,
       COUNT(*) OVER (PARTITION BY g) AS c
FROM t ORDER BY id""",
    )
    check(
        run_query(sql, data=data),
        ["id", "s", "c"],
        [["1", "5", "2"], ["2", "10", "2"], ["3", "5", "2"], ["4", "10", "2"]],
        ordered=True,
    )


# ---------- Interaction with other clauses ----------

def test_window_applies_after_where(tmp_path):
    q = """SELECT region, sales, COUNT(*) OVER () AS n, SUM(sales) OVER () AS total
FROM sales WHERE sales >= 1000"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "sales", "n", "total"],
        [
            ["NA", "1000", "4", "4900"],
            ["NA", "1500", "4", "4900"],
            ["EU", "1200", "4", "4900"],
            ["NA", "1200", "4", "4900"],
        ],
        ordered=False,
    )


def test_window_with_limit_computed_before_limit(tmp_path):
    q = """SELECT sales, COUNT(*) OVER () AS n
FROM sales ORDER BY sales DESC LIMIT 2"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["sales", "n"],
        [["1500", "6"], ["1200", "6"]],
        ordered=True,
    )


def test_window_with_qualified_columns(tmp_path):
    q = """SELECT s.region, s.sales,
       RANK() OVER (PARTITION BY s.region ORDER BY s.sales) AS r
FROM sales AS s ORDER BY s.region, r"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "sales", "r"],
        [
            ["EU", "800", "1"],
            ["EU", "900", "2"],
            ["EU", "1200", "3"],
            ["NA", "1000", "1"],
            ["NA", "1200", "2"],
            ["NA", "1500", "3"],
        ],
        ordered=True,
    )


def test_lowercase_window_keywords(tmp_path):
    q = """select region, sales,
       row_number() over (partition by region order by sales desc) as rn
from sales order by region, rn"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "sales", "rn"],
        [
            ["EU", "1200", "1"],
            ["EU", "900", "2"],
            ["EU", "800", "3"],
            ["NA", "1500", "1"],
            ["NA", "1200", "2"],
            ["NA", "1000", "3"],
        ],
        ordered=True,
    )


def test_window_results_written_to_csv(tmp_path):
    out = tmp_path / "out.csv"
    q = """SELECT region, sales,
       SUM(sales) OVER (PARTITION BY region ORDER BY date) AS running_total
FROM sales ORDER BY region, date"""
    res = run_query(_sql(tmp_path, q), data=SALES, out=out)
    assert res.returncode == 0, res.stderr
    header, rows = parse_csv_file(out)
    assert header == ["region", "sales", "running_total"]
    assert_rows(
        rows,
        [
            ["EU", "800", "800"],
            ["EU", "1200", "2000"],
            ["EU", "900", "2900"],
            ["NA", "1000", "1000"],
            ["NA", "1500", "2500"],
            ["NA", "1200", "3700"],
        ],
        ordered=True,
    )


def test_inline_sql_string_with_window(tmp_path):
    res = run_query(
        "SELECT region, COUNT(*) OVER (PARTITION BY region) AS c FROM sales ORDER BY region",
        data=SALES,
    )
    check(
        res,
        ["region", "c"],
        [["EU", "3"], ["EU", "3"], ["EU", "3"], ["NA", "3"], ["NA", "3"], ["NA", "3"]],
        ordered=True,
    )


# ---------- Errors ----------

@pytest.mark.parametrize(
    "query",
    [
        # ranking function without OVER
        "SELECT region, ROW_NUMBER() AS rn FROM sales",
        "SELECT region, RANK() FROM sales",
        # unknown column in window spec
        "SELECT region, SUM(sales) OVER (PARTITION BY nope) AS s FROM sales",
        "SELECT region, SUM(sales) OVER (ORDER BY nope) AS s FROM sales",
        # malformed window spec
        "SELECT region, SUM(sales) OVER (PARTITION region) AS s FROM sales",
        "SELECT region, SUM(sales) OVER (ORDER BY sales AS s FROM sales",
    ],
)
def test_invalid_window_spec_is_error(tmp_path, query):
    _assert_error(run_query(_sql(tmp_path, query), data=SALES))


@pytest.mark.parametrize(
    "frame",
    [
        "ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING",
        "ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW",
        "ROWS BETWEEN UNBOUNDED PRECEDING",
        "ROWS SIDEWAYS",
    ],
)
def test_invalid_frame_is_error(tmp_path, frame):
    q = f"SELECT region, SUM(sales) OVER (ORDER BY date {frame}) AS s FROM sales"
    _assert_error(run_query(_sql(tmp_path, q), data=SALES))


@pytest.mark.parametrize(
    "query",
    [
        "SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS x FROM sales",
        "SELECT MAX(SUM(sales) OVER ()) OVER () AS x FROM sales",
    ],
)
def test_nested_window_is_error(tmp_path, query):
    _assert_error(run_query(_sql(tmp_path, query), data=SALES))


def test_window_in_where_is_error(tmp_path):
    q = "SELECT region FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1"
    _assert_error(run_query(_sql(tmp_path, q), data=SALES))


# ---------- Added in implementation phase ----------

def test_example4_verbatim_from_spec(tmp_path):
    # Spec example 4 exactly as written: the sliding window has no ORDER BY;
    # the expected values correspond to the row order of the sibling window
    # over the same partition (ORDER BY sales DESC).
    q = """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"],
        [
            ["EU", "Widget B", "1200", "1", "2", "1050"],
            ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
            ["EU", "Widget A", "800", "3", "5", "850"],
            ["NA", "Widget B", "1500", "1", "1", "1350"],
            ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
            ["NA", "Widget A", "1000", "3", "3", "1100"],
        ],
        ordered=True,
    )


@pytest.mark.parametrize(
    "query",
    [
        "SELECT region, RANK() FROM sales",
        "SELECT region, SUM(sales) OVER (ORDER BY date ROWS SIDEWAYS) AS s FROM sales",
        "SELECT MAX(SUM(sales) OVER ()) OVER () AS x FROM sales",
    ],
)
def test_window_errors_use_exit_code_3(tmp_path, query):
    res = run_query(_sql(tmp_path, query), data=SALES)
    assert res.returncode == 3, (res.returncode, res.stderr)
    assert "WINDOW_ERROR" in res.stderr


def test_window_over_grouped_rows(tmp_path):
    q = """SELECT region, COUNT(*) AS n, RANK() OVER (ORDER BY region DESC) AS r
FROM sales GROUP BY region ORDER BY region"""
    check(
        run_query(_sql(tmp_path, q), data=SALES),
        ["region", "n", "r"],
        [["EU", "3", "2"], ["NA", "3", "1"]],
        ordered=True,
    )
