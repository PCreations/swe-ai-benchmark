"""Acceptance tests for checkpoint 4: window functions.

Supported: COUNT(*)/COUNT(col)/SUM/AVG/MIN/MAX/ROW_NUMBER/RANK/DENSE_RANK
with OVER ([PARTITION BY ...] [ORDER BY ...] [frame]). Window errors exit
with code 3 (WINDOW_ERROR group).

Only the public CLI is used.
"""
import csv
from pathlib import Path

import pytest

from test_query_files import norm, norm_rows, query, run

HERE = Path(__file__).resolve().parent
WDATA = HERE / "data_window"


def wq(sql):
    return query(sql, data=WDATA)


def by_name(header, rows, key="name"):
    """Map key column -> dict(column -> normalized value)."""
    i = header.index(key)
    return {r[i]: {h: norm(c) for h, c in zip(header, r)} for r in rows}


# ---------------------------------------------------------------- spec examples


def test_spec_running_total():
    header, rows = wq(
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
    header, rows = wq(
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
    header, rows = wq(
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


def test_spec_multiple_window_functions_with_frame():
    res = run(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num",
        data=WDATA,
    )
    assert res.returncode == 0, res.stderr
    from test_query_files import parse_markdown

    header, rows = parse_markdown(res.stdout)
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    assert norm_rows(rows) == [
        ("EU", "Widget B", 1200, 1, 2, 1050),
        ("EU", "Widget A", 900, 2, 4, round(2900 / 3, 6)),
        ("EU", "Widget A", 800, 3, 5, 850),
        ("NA", "Widget B", 1500, 1, 1, 1350),
        ("NA", "Widget A", 1200, 2, 2, round(3700 / 3, 6)),
        ("NA", "Widget A", 1000, 3, 3, 1100),
    ]
    # Whole-number averages render without a fractional part.
    assert rows[0][5] == "1050"


# ---------------------------------------------------------------- ranking


def test_rank_dense_rank_row_number_with_ties():
    header, rows = wq(
        "SELECT name, "
        "RANK() OVER (PARTITION BY grp ORDER BY score) AS r, "
        "DENSE_RANK() OVER (PARTITION BY grp ORDER BY score) AS dr, "
        "ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score) AS rn "
        "FROM scores WHERE grp = 'A'"
    )
    m = by_name(header, rows)
    assert (m["a1"]["r"], m["a1"]["dr"], m["a1"]["rn"]) == (1, 1, 1)
    assert (m["a2"]["r"], m["a2"]["dr"]) == (2, 2)
    assert (m["a3"]["r"], m["a3"]["dr"]) == (2, 2)
    assert {m["a2"]["rn"], m["a3"]["rn"]} == {2, 3}
    assert (m["a4"]["r"], m["a4"]["dr"], m["a4"]["rn"]) == (4, 3, 4)


def test_row_number_without_partition_is_sequential():
    header, rows = wq(
        "SELECT region, sales, ROW_NUMBER() OVER (ORDER BY sales) AS rn "
        "FROM sales ORDER BY rn"
    )
    assert norm_rows(rows) == [
        ("EU", 800, 1), ("EU", 900, 2), ("NA", 1000, 3),
        ("EU", 1200, 4), ("NA", 1200, 5), ("NA", 1500, 6),
    ] or norm_rows(rows) == [
        ("EU", 800, 1), ("EU", 900, 2), ("NA", 1000, 3),
        ("NA", 1200, 4), ("EU", 1200, 5), ("NA", 1500, 6),
    ]


def test_order_by_multiple_items_in_window():
    header, rows = wq(
        "SELECT region, product, sales, "
        "ROW_NUMBER() OVER (ORDER BY region DESC, sales ASC) AS rn "
        "FROM sales ORDER BY rn"
    )
    assert norm_rows(rows) == [
        ("NA", "Widget A", 1000, 1),
        ("NA", "Widget A", 1200, 2),
        ("NA", "Widget B", 1500, 3),
        ("EU", "Widget A", 800, 4),
        ("EU", "Widget A", 900, 5),
        ("EU", "Widget B", 1200, 6),
    ]


# ---------------------------------------------------------------- NULL handling


@pytest.mark.parametrize("direction", ["ASC", "DESC"])
def test_nulls_sort_last_in_window_order_regardless_of_direction(direction):
    header, rows = wq(
        "SELECT name, ROW_NUMBER() OVER (PARTITION BY grp ORDER BY score %s) AS rn "
        "FROM scores WHERE grp = 'B'" % direction
    )
    m = by_name(header, rows)
    assert m["b1"]["rn"] == 1
    assert m["b2"]["rn"] == 2


def test_nulls_last_desc_with_rank():
    header, rows = wq(
        "SELECT name, RANK() OVER (ORDER BY score DESC) AS r FROM scores"
    )
    m = by_name(header, rows)
    assert m["a4"]["r"] == 1
    assert m["a2"]["r"] == 2 and m["a3"]["r"] == 2
    assert m["n2"]["r"] == 7
    assert m["b2"]["r"] == 8


def test_null_partition_key_forms_own_partition():
    header, rows = wq(
        "SELECT grp, name, COUNT(*) OVER (PARTITION BY grp) AS c, "
        "SUM(score) OVER (PARTITION BY grp) AS s FROM scores"
    )
    m = by_name(header, rows)
    assert m["n1"]["grp"] == "NULL"
    assert (m["n1"]["c"], m["n1"]["s"]) == (2, 10)
    assert (m["n2"]["c"], m["n2"]["s"]) == (2, 10)
    assert (m["a1"]["c"], m["a1"]["s"]) == (4, 80)
    assert (m["b2"]["c"], m["b2"]["s"]) == (2, 5)


# ---------------------------------------------------------------- aggregates


def test_count_column_over_skips_nulls():
    header, rows = wq(
        "SELECT name, COUNT(score) OVER (PARTITION BY grp) AS c, "
        "COUNT(*) OVER (PARTITION BY grp) AS cs FROM scores WHERE grp = 'B'"
    )
    m = by_name(header, rows)
    assert (m["b1"]["c"], m["b1"]["cs"]) == (1, 2)
    assert (m["b2"]["c"], m["b2"]["cs"]) == (1, 2)


def test_min_max_avg_over_partition():
    header, rows = wq(
        "SELECT name, MIN(score) OVER (PARTITION BY grp) AS mn, "
        "MAX(score) OVER (PARTITION BY grp) AS mx, "
        "AVG(score) OVER (PARTITION BY grp) AS av FROM scores"
    )
    m = by_name(header, rows)
    assert (m["a3"]["mn"], m["a3"]["mx"], m["a3"]["av"]) == (10, 30, 20)
    assert (m["b2"]["mn"], m["b2"]["mx"], m["b2"]["av"]) == (5, 5, 5)
    assert (m["n1"]["mn"], m["n1"]["mx"], m["n1"]["av"]) == (3, 7, 5)


def test_avg_over_whole_result_ignores_nulls():
    header, rows = wq("SELECT name, AVG(score) OVER () AS av FROM scores")
    assert len(rows) == 8
    for r in rows:
        assert norm(r[1]) == round(95 / 7, 6)


def test_partition_by_multiple_columns():
    header, rows = wq(
        "SELECT region, product, sales, "
        "COUNT(*) OVER (PARTITION BY region, product) AS c, "
        "SUM(sales) OVER (PARTITION BY region, product) AS s "
        "FROM sales ORDER BY region, product, sales"
    )
    assert norm_rows(rows) == [
        ("EU", "Widget A", 800, 2, 1700),
        ("EU", "Widget A", 900, 2, 1700),
        ("EU", "Widget B", 1200, 1, 1200),
        ("NA", "Widget A", 1000, 2, 2200),
        ("NA", "Widget A", 1200, 2, 2200),
        ("NA", "Widget B", 1500, 1, 1500),
    ]


def test_running_min_max_count():
    header, rows = wq(
        "SELECT date, sales, MIN(sales) OVER (PARTITION BY region ORDER BY date) AS mn, "
        "MAX(sales) OVER (PARTITION BY region ORDER BY date) AS mx, "
        "COUNT(*) OVER (PARTITION BY region ORDER BY date) AS c "
        "FROM sales WHERE region = 'NA' ORDER BY date"
    )
    assert norm_rows(rows) == [
        ("2023-01-01", 1000, 1000, 1000, 1),
        ("2023-01-02", 1500, 1000, 1500, 2),
        ("2023-01-03", 1200, 1000, 1500, 3),
    ]


# ---------------------------------------------------------------- frames


def running(frame=""):
    header, rows = wq(
        "SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score %s) AS s "
        "FROM scores WHERE grp = 'A'" % frame
    )
    return by_name(header, rows)


@pytest.mark.parametrize("frame", [
    "",
    "RANGE UNBOUNDED PRECEDING",
    "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_range_frame_includes_peers(frame):
    m = running(frame)
    assert m["a1"]["s"] == 10
    assert m["a2"]["s"] == 50
    assert m["a3"]["s"] == 50
    assert m["a4"]["s"] == 80


@pytest.mark.parametrize("frame", [
    "ROWS UNBOUNDED PRECEDING",
    "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW",
])
def test_rows_frame_excludes_later_peers(frame):
    m = running(frame)
    assert m["a1"]["s"] == 10
    assert sorted([m["a2"]["s"], m["a3"]["s"]]) == [30, 50]
    assert m["a4"]["s"] == 80


def test_rows_frame_lowercase_keywords():
    header, rows = wq(
        "select date, sum(sales) over (partition by region order by date "
        "rows between unbounded preceding and current row) as s "
        "from sales where region = 'EU' order by date"
    )
    assert norm_rows(rows) == [("2023-01-01", 800), ("2023-01-02", 2000), ("2023-01-03", 2900)]


def test_running_sum_with_null_values_in_order():
    header, rows = wq(
        "SELECT name, SUM(score) OVER (PARTITION BY grp ORDER BY score) AS s, "
        "COUNT(score) OVER (PARTITION BY grp ORDER BY score) AS c "
        "FROM scores WHERE grp = 'B'"
    )
    m = by_name(header, rows)
    assert (m["b1"]["s"], m["b1"]["c"]) == (5, 1)
    assert (m["b2"]["s"], m["b2"]["c"]) == (5, 1)


# ---------------------------------------------------------------- interaction


def test_where_filters_before_window():
    header, rows = wq(
        "SELECT product, SUM(sales) OVER () AS t FROM sales WHERE region = 'EU'"
    )
    assert len(rows) == 3
    assert all(norm(r[1]) == 2900 for r in rows)


def test_order_by_window_alias_desc_and_limit():
    header, rows = wq(
        "SELECT region, sales, RANK() OVER (ORDER BY sales) AS r "
        "FROM sales ORDER BY r DESC LIMIT 2"
    )
    assert header == ["region", "sales", "r"]
    assert norm_rows(rows) == [("NA", 1500, 6)] + [norm_rows(rows)[1]]
    assert norm_rows(rows)[1][1:] == (1200, 4)


def test_window_with_qualified_columns_and_table_alias():
    header, rows = wq(
        "SELECT s.region, s.sales, "
        "SUM(s.sales) OVER (PARTITION BY s.region ORDER BY s.date) AS rt "
        "FROM sales AS s WHERE s.region = 'NA' ORDER BY s.date"
    )
    assert norm_rows(rows) == [("NA", 1000, 1000), ("NA", 1500, 2500), ("NA", 1200, 3700)]


def test_window_result_written_to_out_file(tmp_path):
    out = tmp_path / "res.csv"
    res = run(
        "SELECT region, date, SUM(sales) OVER (PARTITION BY region ORDER BY date) AS rt "
        "FROM sales ORDER BY region, date",
        data=WDATA, out=out,
    )
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        got = list(csv.reader(fh))
    assert got[0] == ["region", "date", "rt"]
    assert [tuple(norm(c) for c in r) for r in got[1:]] == [
        ("EU", "2023-01-01", 800), ("EU", "2023-01-02", 2000), ("EU", "2023-01-03", 2900),
        ("NA", "2023-01-01", 1000), ("NA", "2023-01-02", 2500), ("NA", "2023-01-03", 3700),
    ]


def test_window_from_sql_file(tmp_path):
    f = tmp_path / "w.sql"
    f.write_text(
        "SELECT region, COUNT(*) OVER (PARTITION BY region) AS n\n"
        "FROM sales\nORDER BY region\n"
    )
    res = run(f, data=WDATA)
    assert res.returncode == 0, res.stderr
    assert "| EU" in res.stdout and "3" in res.stdout


# ---------------------------------------------------------------- errors


def assert_window_error(sql):
    res = run(sql, data=WDATA)
    assert res.returncode == 3, (
        f"expected exit 3, got {res.returncode}\nstderr:\n{res.stderr}\nstdout:\n{res.stdout}"
    )
    assert res.stderr.strip(), "expected an error message on stderr"


@pytest.mark.parametrize("frame", [
    "ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW",
    "ROWS UNBOUNDED FOLLOWING",
    "RANGE BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING",
])
def test_invalid_frame_is_window_error(frame):
    assert_window_error(
        "SELECT SUM(sales) OVER (PARTITION BY region ORDER BY date %s) AS s FROM sales" % frame
    )


def test_nested_window_function_is_window_error():
    assert_window_error(
        "SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS s FROM sales"
    )


def test_window_function_inside_window_spec_is_window_error():
    assert_window_error(
        "SELECT ROW_NUMBER() OVER (ORDER BY SUM(sales) OVER ()) AS s FROM sales"
    )


def test_empty_partition_by_is_window_error():
    assert_window_error("SELECT SUM(sales) OVER (PARTITION BY) AS s FROM sales")


def test_window_function_in_where_is_rejected():
    res = run(
        "SELECT region FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1",
        data=WDATA,
    )
    assert res.returncode != 0
    assert res.stderr.strip()
