"""Acceptance tests for window functions (checkpoint 4).

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query or file> [--out <file>]
"""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
WIN = HERE / "data" / "window"


# --------------------------------------------------------------------------- helpers
def run(sql, data=WIN, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(ROOT))


def parse_markdown(text):
    lines = [l.strip() for l in text.splitlines() if l.strip().startswith("|")]
    assert lines, "no markdown table found in stdout:\n" + text
    table = []
    for body in lines:
        body = body[1:]
        if body.endswith("|"):
            body = body[:-1]
        table.append([c.strip() for c in body.split("|")])
    assert len(table) >= 2, "missing separator row"
    sep = table[1]
    assert all(c and set(c) <= set(":-") and "-" in c for c in sep), "bad separator row: %r" % (sep,)
    return table[0], table[2:]


def norm(cell):
    try:
        return round(float(cell), 6)
    except (TypeError, ValueError):
        return cell


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=WIN):
    res = run(sql, data=data)
    assert res.returncode == 0, "exit %s\nstdout:\n%s\nstderr:\n%s" % (res.returncode, res.stdout, res.stderr)
    return parse_markdown(res.stdout)


def assert_ordered(sql, header, rows, data=WIN):
    h, r = query(sql, data)
    assert h == header
    assert norm_rows(r) == norm_rows(rows)


def assert_unordered(sql, header, rows, data=WIN):
    h, r = query(sql, data)
    assert h == header
    assert sorted(norm_rows(r), key=repr) == sorted(norm_rows(rows), key=repr)


# --------------------------------------------------------------------------- spec examples
def test_spec_example1_running_total():
    sql = """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date"""
    assert_ordered(sql, ["region", "product", "sales", "running_total"], [
        ["EU", "Widget A", "800", "800"],
        ["EU", "Widget B", "1200", "2000"],
        ["EU", "Widget A", "900", "2900"],
        ["NA", "Widget A", "1000", "1000"],
        ["NA", "Widget B", "1500", "2500"],
        ["NA", "Widget A", "1200", "3700"],
    ])


def test_spec_example2_window_over_entire_result():
    sql = """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales"""
    assert_unordered(sql, ["region", "product", "sales", "total_sales"], [
        ["EU", "Widget A", "800", "6600"],
        ["EU", "Widget B", "1200", "6600"],
        ["NA", "Widget A", "1000", "6600"],
        ["NA", "Widget B", "1500", "6600"],
        ["NA", "Widget A", "1200", "6600"],
        ["EU", "Widget A", "900", "6600"],
    ])


def test_spec_example3_rank_within_partitions():
    sql = """SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank"""
    assert_ordered(sql, ["region", "product", "sales", "sales_rank"], [
        ["EU", "Widget B", "1200", "1"],
        ["EU", "Widget A", "900", "2"],
        ["EU", "Widget A", "800", "3"],
        ["NA", "Widget B", "1500", "1"],
        ["NA", "Widget A", "1200", "2"],
        ["NA", "Widget A", "1000", "3"],
    ])


def test_spec_example4_row_number_and_dense_rank():
    sql = """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank
FROM sales
ORDER BY region, row_num"""
    assert_ordered(sql, ["region", "product", "sales", "row_num", "overall_rank"], [
        ["EU", "Widget B", "1200", "1", "2"],
        ["EU", "Widget A", "900", "2", "4"],
        ["EU", "Widget A", "800", "3", "5"],
        ["NA", "Widget B", "1500", "1", "1"],
        ["NA", "Widget A", "1200", "2", "2"],
        ["NA", "Widget A", "1000", "3", "3"],
    ])


def test_spec_example4_full_with_moving_average():
    # Verbatim spec example (includes a ROWS n PRECEDING / n FOLLOWING frame).
    sql = """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,
    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg
FROM sales
ORDER BY region, row_num"""
    assert_ordered(sql, ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"], [
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ])


# --------------------------------------------------------------------------- aggregate windows
def test_count_star_and_count_column_over_partition():
    sql = """SELECT player, COUNT(*) OVER (PARTITION BY team) AS n_all,
       COUNT(score) OVER (PARTITION BY team) AS n_score
FROM scores"""
    assert_unordered(sql, ["player", "n_all", "n_score"], [
        ["p1", "4", "3"], ["p2", "4", "3"], ["p3", "4", "3"], ["p4", "4", "3"],
        ["p5", "2", "2"], ["p6", "2", "2"],
        ["p7", "2", "2"], ["p8", "2", "2"],
    ])


def test_null_partition_key_forms_own_partition():
    sql = """SELECT team, player, SUM(score) OVER (PARTITION BY team) AS total
FROM scores"""
    assert_unordered(sql, ["team", "player", "total"], [
        ["A", "p1", "50"], ["A", "p2", "50"], ["A", "p3", "50"], ["A", "p4", "50"],
        ["B", "p5", "20"], ["B", "p6", "20"],
        ["NULL", "p7", "10"], ["NULL", "p8", "10"],
    ])


def test_avg_over_partition():
    sql = "SELECT player, AVG(score) OVER (PARTITION BY team) AS a FROM scores"
    assert_unordered(sql, ["player", "a"], [
        ["p1", "16.666666666667"], ["p2", "16.666666666667"],
        ["p3", "16.666666666667"], ["p4", "16.666666666667"],
        ["p5", "10"], ["p6", "10"], ["p7", "5"], ["p8", "5"],
    ])


def test_running_min_and_max():
    sql = """SELECT player,
       MIN(score) OVER (PARTITION BY team ORDER BY id) AS mn,
       MAX(score) OVER (PARTITION BY team ORDER BY id) AS mx
FROM scores ORDER BY id"""
    assert_ordered(sql, ["player", "mn", "mx"], [
        ["p1", "10", "10"], ["p2", "10", "20"], ["p3", "10", "20"], ["p4", "10", "20"],
        ["p5", "5", "5"], ["p6", "5", "15"],
        ["p7", "7", "7"], ["p8", "3", "7"],
    ])


def test_running_count_star():
    sql = "SELECT id, COUNT(*) OVER (ORDER BY id) AS c FROM scores ORDER BY id"
    assert_ordered(sql, ["id", "c"], [[str(i), str(i)] for i in range(1, 9)])


def test_multiple_partition_columns():
    sql = """SELECT region, product, sales,
       COUNT(*) OVER (PARTITION BY region, product) AS c
FROM sales"""
    assert_unordered(sql, ["region", "product", "sales", "c"], [
        ["NA", "Widget A", "1000", "2"], ["NA", "Widget B", "1500", "1"],
        ["EU", "Widget A", "800", "2"], ["EU", "Widget B", "1200", "1"],
        ["NA", "Widget A", "1200", "2"], ["EU", "Widget A", "900", "2"],
    ])


# --------------------------------------------------------------------------- ranking
def test_rank_dense_rank_with_ties_and_nulls_last_desc():
    sql = """SELECT player,
       RANK() OVER (PARTITION BY team ORDER BY score DESC) AS r,
       DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS dr
FROM scores"""
    assert_unordered(sql, ["player", "r", "dr"], [
        ["p2", "1", "1"], ["p3", "1", "1"], ["p1", "3", "2"], ["p4", "4", "3"],
        ["p6", "1", "1"], ["p5", "2", "2"],
        ["p7", "1", "1"], ["p8", "2", "2"],
    ])


def test_row_number_nulls_last_ascending():
    sql = """SELECT player, ROW_NUMBER() OVER (ORDER BY score, id) AS rn
FROM scores ORDER BY rn"""
    assert_ordered(sql, ["player", "rn"], [
        ["p8", "1"], ["p5", "2"], ["p7", "3"], ["p1", "4"],
        ["p6", "5"], ["p2", "6"], ["p3", "7"], ["p4", "8"],
    ])


def test_row_number_nulls_last_descending():
    sql = """SELECT player, ROW_NUMBER() OVER (ORDER BY score DESC, id ASC) AS rn
FROM scores ORDER BY rn"""
    assert_ordered(sql, ["player", "rn"], [
        ["p2", "1"], ["p3", "2"], ["p6", "3"], ["p1", "4"],
        ["p7", "5"], ["p5", "6"], ["p8", "7"], ["p4", "8"],
    ])


def test_window_order_by_multiple_items_mixed_directions():
    sql = """SELECT region, sales, ROW_NUMBER() OVER (ORDER BY region DESC, sales ASC) AS rn
FROM sales ORDER BY rn"""
    assert_ordered(sql, ["region", "sales", "rn"], [
        ["NA", "1000", "1"], ["NA", "1200", "2"], ["NA", "1500", "3"],
        ["EU", "800", "4"], ["EU", "900", "5"], ["EU", "1200", "6"],
    ])


# --------------------------------------------------------------------------- frames
RANGE_EXPECTED = [["p1", "10"], ["p2", "50"], ["p3", "50"], ["p4", "50"]]
ROWS_EXPECTED = [["p1", "10"], ["p2", "30"], ["p3", "50"], ["p4", "50"]]


def _frame_sql(frame, order="score"):
    return ("SELECT player, SUM(score) OVER (PARTITION BY team ORDER BY %s %s) AS s "
            "FROM scores WHERE team = 'A' ORDER BY id" % (order, frame))


def test_default_frame_is_range_peers_share_value():
    assert_ordered(_frame_sql(""), ["player", "s"], RANGE_EXPECTED)


def test_range_unbounded_preceding_explicit():
    assert_ordered(_frame_sql("RANGE UNBOUNDED PRECEDING"), ["player", "s"], RANGE_EXPECTED)


def test_range_between_unbounded_preceding_and_current_row():
    assert_ordered(_frame_sql("RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"),
                   ["player", "s"], RANGE_EXPECTED)


def test_rows_unbounded_preceding():
    assert_ordered(_frame_sql("ROWS UNBOUNDED PRECEDING", order="score, id"),
                   ["player", "s"], ROWS_EXPECTED)


def test_rows_between_unbounded_preceding_and_current_row():
    assert_ordered(_frame_sql("ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW", order="score, id"),
                   ["player", "s"], ROWS_EXPECTED)


# --------------------------------------------------------------------------- interaction with other clauses
def test_window_applied_after_where():
    sql = "SELECT player, COUNT(*) OVER () AS c FROM scores WHERE score > 10"
    assert_unordered(sql, ["player", "c"], [["p2", "3"], ["p3", "3"], ["p6", "3"]])


def test_window_computed_before_limit():
    sql = "SELECT sales, SUM(sales) OVER () AS t FROM sales ORDER BY sales LIMIT 2"
    assert_ordered(sql, ["sales", "t"], [["800", "6600"], ["900", "6600"]])


def test_lowercase_keywords_and_qualified_columns():
    sql = """select s.region, s.sales,
       sum(s.sales) over (partition by s.region order by s.date rows between unbounded preceding and current row) as rt
from sales as s
order by s.region, s.date"""
    assert_ordered(sql, ["region", "sales", "rt"], [
        ["EU", "800", "800"], ["EU", "1200", "2000"], ["EU", "900", "2900"],
        ["NA", "1000", "1000"], ["NA", "1500", "2500"], ["NA", "1200", "3700"],
    ])


def test_window_result_written_to_out_file(tmp_path):
    out = tmp_path / "w.csv"
    sql = "SELECT region, sales, RANK() OVER (ORDER BY sales DESC) AS r FROM sales ORDER BY r"
    res = run(sql, out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == ["region", "sales", "r"]
    assert norm_rows(rows[1:]) == norm_rows([
        ["NA", "1500", "1"], ["NA", "1200", "2"], ["EU", "1200", "2"],
        ["NA", "1000", "4"], ["EU", "900", "5"], ["EU", "800", "6"],
    ]) or norm_rows(rows[1:]) == norm_rows([
        ["NA", "1500", "1"], ["EU", "1200", "2"], ["NA", "1200", "2"],
        ["NA", "1000", "4"], ["EU", "900", "5"], ["EU", "800", "6"],
    ])


# --------------------------------------------------------------------------- errors
def test_nested_window_function_is_window_error():
    res = run("SELECT region, SUM(SUM(sales) OVER ()) OVER () AS x FROM sales")
    assert res.returncode == 3, (res.returncode, res.stderr)


def test_invalid_frame_bounds_is_window_error():
    res = run("SELECT region, SUM(sales) OVER (ORDER BY sales "
              "ROWS BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW) AS x FROM sales")
    assert res.returncode == 3, (res.returncode, res.stderr)


def test_window_function_in_where_is_error():
    res = run("SELECT region FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1")
    assert res.returncode != 0
