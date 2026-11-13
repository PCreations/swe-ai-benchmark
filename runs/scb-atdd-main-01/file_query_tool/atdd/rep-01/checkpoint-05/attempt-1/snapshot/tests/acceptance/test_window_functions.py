"""Acceptance tests for window functions (checkpoint 4)."""
from pathlib import Path

from test_query_files import parse_md, run

WDATA = Path(__file__).resolve().parent / "data_window"

# scores.csv:
#   id,team,score
#   1,A,10 / 2,A,20 / 3,A,20 / 4,A,NULL / 5,B,5 / 6,B,15 / 7,NULL,7 / 8,NULL,3


def wquery(sql):
    res = run(sql, data=WDATA)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def wcol(sql, col="w"):
    """Return {id: value-of-col} for a query that selects id and col."""
    header, rows = wquery(sql)
    i, j = header.index("id"), header.index(col)
    return {int(r[i]): r[j] for r in rows}


def werror(sql):
    res = run(sql, data=WDATA)
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
    return res


# ---------------------------------------------------------------- spec examples


def test_example_running_total():
    header, rows = wquery(
        "SELECT \n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total\n"
        "FROM sales\nORDER BY region, date"
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert rows == [
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ]


def test_example_window_over_entire_result():
    header, rows = wquery(
        "SELECT region, product, sales, SUM(sales) OVER () as total_sales FROM sales"
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert sorted(rows) == sorted([
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ])


def test_example_rank_within_partitions():
    header, rows = wquery(
        "SELECT region, product, sales,\n"
        "    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank\n"
        "FROM sales\nORDER BY region, sales_rank"
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert rows == [
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ]


def test_example_multiple_windows_with_frame_clause():
    header, rows = wquery(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING)"
        " as moving_avg\nFROM sales\nORDER BY region, row_num"
    )
    assert header == [
        "region", "product", "sales", "row_num", "overall_rank", "moving_avg"
    ]
    assert rows == [
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ]


# ---------------------------------------------------------------- ranking


def test_row_number_over_order_by():
    got = wcol("SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS w FROM scores")
    assert got == {i: str(i) for i in range(1, 9)}


def test_row_number_desc_lowercase_keywords():
    got = wcol("select id, row_number() over (order by id desc) as w from scores")
    assert got == {i: str(9 - i) for i in range(1, 9)}


def test_rank_with_ties_and_nulls_last_desc():
    got = wcol(
        "SELECT id, RANK() OVER (PARTITION BY team ORDER BY score DESC) AS w "
        "FROM scores"
    )
    # NULL score sorts last even in DESC; NULL team is its own partition.
    assert got == {2: "1", 3: "1", 1: "3", 4: "4", 6: "1", 5: "2", 7: "1", 8: "2"}


def test_dense_rank_with_ties_and_nulls_last():
    got = wcol(
        "SELECT id, DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS w "
        "FROM scores"
    )
    assert got == {2: "1", 3: "1", 1: "2", 4: "3", 6: "1", 5: "2", 7: "1", 8: "2"}


def test_nulls_last_in_ascending_order():
    got = wcol("SELECT id, ROW_NUMBER() OVER (ORDER BY score ASC) AS w FROM scores")
    assert got[8] == "1" and got[5] == "2" and got[7] == "3"
    assert got[1] == "4" and got[6] == "5"
    assert {got[2], got[3]} == {"6", "7"}
    assert got[4] == "8"


def test_rank_without_partition():
    got = wcol("SELECT id, RANK() OVER (ORDER BY score) AS w FROM scores")
    assert got == {8: "1", 5: "2", 7: "3", 1: "4", 6: "5", 2: "6", 3: "6", 4: "8"}


def test_multi_column_order_by_in_window():
    got = wcol(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id DESC) AS w "
        "FROM scores"
    )
    assert got == {3: "1", 2: "2", 6: "3", 1: "4", 7: "5", 5: "6", 8: "7", 4: "8"}


# ---------------------------------------------------------------- aggregates


def test_partition_aggregates_without_order():
    header, rows = wquery(
        "SELECT id, COUNT(*) OVER (PARTITION BY team) AS c_all, "
        "COUNT(score) OVER (PARTITION BY team) AS c_score, "
        "SUM(score) OVER (PARTITION BY team) AS s, "
        "MIN(score) OVER (PARTITION BY team) AS lo, "
        "MAX(score) OVER (PARTITION BY team) AS hi "
        "FROM scores ORDER BY id"
    )
    assert header == ["id", "c_all", "c_score", "s", "lo", "hi"]
    a = ["4", "3", "50", "10", "20"]
    b = ["2", "2", "20", "5", "15"]
    n = ["2", "2", "10", "3", "7"]
    assert rows == [
        ["1"] + a, ["2"] + a, ["3"] + a, ["4"] + a,
        ["5"] + b, ["6"] + b, ["7"] + n, ["8"] + n,
    ]


def test_avg_over_partition_formatting():
    got = wcol("SELECT id, AVG(score) OVER (PARTITION BY team) AS w FROM scores")
    assert got == {
        1: "16.6666666666667", 2: "16.6666666666667",
        3: "16.6666666666667", 4: "16.6666666666667",
        5: "10", 6: "10", 7: "5", 8: "5",
    }


def test_count_star_over_empty_window():
    got = wcol("SELECT id, COUNT(*) OVER () AS w FROM scores")
    assert got == {i: "8" for i in range(1, 9)}


def test_default_range_frame_includes_peers():
    got = wcol(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY score) AS w "
        "FROM scores"
    )
    assert got == {1: "10", 2: "50", 3: "50", 4: "50",
                   5: "5", 6: "20", 8: "3", 7: "10"}


def test_explicit_range_unbounded_preceding():
    got = wcol(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY score "
        "RANGE UNBOUNDED PRECEDING) AS w FROM scores"
    )
    assert got == {1: "10", 2: "50", 3: "50", 4: "50",
                   5: "5", 6: "20", 8: "3", 7: "10"}


def test_range_between_unbounded_preceding_and_current_row():
    got = wcol(
        "SELECT id, COUNT(*) OVER (ORDER BY score RANGE BETWEEN UNBOUNDED "
        "PRECEDING AND CURRENT ROW) AS w FROM scores"
    )
    assert got == {8: "1", 5: "2", 7: "3", 1: "4", 6: "5", 2: "7", 3: "7", 4: "8"}


def test_rows_unbounded_preceding_excludes_peers():
    got = wcol(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY score "
        "ROWS UNBOUNDED PRECEDING) AS w FROM scores"
    )
    assert got[1] == "10"
    assert {got[2], got[3]} == {"30", "50"}
    assert got[4] == "50"
    assert got[5] == "5" and got[6] == "20"
    assert got[8] == "3" and got[7] == "10"


def test_rows_between_unbounded_preceding_and_current_row():
    got = wcol(
        "SELECT id, COUNT(*) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING "
        "AND CURRENT ROW) AS w FROM scores"
    )
    assert got == {i: str(i) for i in range(1, 9)}


def test_running_min_max_avg():
    header, rows = wquery(
        "SELECT id, MIN(score) OVER (ORDER BY id) AS lo, "
        "MAX(score) OVER (ORDER BY id) AS hi, "
        "AVG(score) OVER (ORDER BY id) AS av FROM scores ORDER BY id"
    )
    assert header == ["id", "lo", "hi", "av"]
    assert rows == [
        ["1", "10", "10", "10"],
        ["2", "10", "20", "15"],
        ["3", "10", "20", "16.6666666666667"],
        ["4", "10", "20", "16.6666666666667"],
        ["5", "5", "20", "13.75"],
        ["6", "5", "20", "14"],
        ["7", "5", "20", "12.8333333333333"],
        ["8", "3", "20", "11.4285714285714"],
    ]


# ---------------------------------------------------------------- interaction


def test_window_applies_after_where():
    got = wcol(
        "SELECT id, COUNT(*) OVER () AS c, ROW_NUMBER() OVER (ORDER BY id) AS w "
        "FROM scores WHERE team = 'A'"
    )
    assert got == {1: "1", 2: "2", 3: "3", 4: "4"}
    got = wcol("SELECT id, COUNT(*) OVER () AS w FROM scores WHERE team = 'A'")
    assert got == {1: "4", 2: "4", 3: "4", 4: "4"}


def test_window_computed_before_limit():
    header, rows = wquery(
        "SELECT id, COUNT(*) OVER () AS c FROM scores ORDER BY id LIMIT 2"
    )
    assert rows == [["1", "8"], ["2", "8"]]


def test_order_by_window_alias_desc():
    _, rows = wquery(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY id) AS rn FROM scores "
        "ORDER BY rn DESC LIMIT 3"
    )
    assert rows == [["8", "8"], ["7", "7"], ["6", "6"]]


def test_qualified_columns_in_window_spec():
    got = wcol(
        "SELECT s.id, RANK() OVER (PARTITION BY s.team ORDER BY s.score DESC) AS w "
        "FROM scores AS s"
    )
    assert got == {2: "1", 3: "1", 1: "3", 4: "4", 6: "1", 5: "2", 7: "1", 8: "2"}


def test_window_output_written_to_csv(tmp_path):
    out = tmp_path / "w.csv"
    res = run(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY id DESC) AS rn FROM scores "
        "WHERE id <= 3 ORDER BY id",
        data=WDATA, out=out,
    )
    assert res.returncode == 0, res.stderr
    assert out.read_text().splitlines() == ["id,rn", "1,3", "2,2", "3,1"]


# ---------------------------------------------------------------- errors


def test_nested_window_is_window_error():
    res = werror(
        "SELECT id, SUM(ROW_NUMBER() OVER (ORDER BY id)) OVER () AS w FROM scores"
    )
    assert res.returncode == 3, res.stderr


def test_invalid_frame_bounds_is_window_error():
    res = werror(
        "SELECT id, SUM(score) OVER (ORDER BY id ROWS BETWEEN CURRENT ROW AND "
        "UNBOUNDED PRECEDING) AS w FROM scores"
    )
    assert res.returncode == 3, res.stderr


def test_frame_starting_unbounded_following_is_window_error():
    res = werror(
        "SELECT id, SUM(score) OVER (ORDER BY id ROWS UNBOUNDED FOLLOWING) AS w "
        "FROM scores"
    )
    assert res.returncode == 3, res.stderr


def test_ranking_function_without_over_is_error():
    werror("SELECT id, ROW_NUMBER() AS w FROM scores")


def test_window_function_in_where_is_error():
    werror("SELECT id FROM scores WHERE ROW_NUMBER() OVER (ORDER BY id) = 1")


def test_unknown_column_in_partition_is_error():
    werror("SELECT id, COUNT(*) OVER (PARTITION BY nope) AS w FROM scores")


def test_unclosed_over_clause_is_error():
    werror("SELECT id, COUNT(*) OVER (ORDER BY id AS w FROM scores")
