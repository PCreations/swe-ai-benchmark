"""Acceptance tests: window functions (aggregate + ranking) with OVER (...)."""
import csv
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
WD = HERE / "data_window"
TIMEOUT = 50


def run(sql, data=WD, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_md(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    sep = _cells(lines[1])
    assert all(c and set(c) <= set("-:") for c in sep), f"bad separator:\n{stdout}"
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} vs {header}"
    return header, rows


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def num(s):
    return float(s)


def close(a, b):
    return abs(num(a) - float(b)) <= 1e-9 * max(1.0, abs(float(b)))


def assert_window_error(sql):
    res = run(sql)
    assert res.returncode == 3, (
        f"expected WINDOW_ERROR exit code 3, got rc={res.returncode}\n"
        f"stdout:{res.stdout}\nstderr:{res.stderr}"
    )
    assert res.stderr.strip(), "expected an error message on stderr"


# ------------------------------------------------------------- spec examples


def test_spec_example_running_total():
    header, rows = query(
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


def test_spec_example_window_over_entire_result():
    header, rows = query(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    SUM(sales) OVER () as total_sales\nFROM sales"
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


def test_spec_example_rank_within_partitions():
    header, rows = query(
        "SELECT \n    region,\n    product,\n    sales,\n"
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


def test_spec_example_multiple_windows_with_frame():
    header, rows = query(
        "SELECT\n    region,\n    product,\n    sales,\n"
        "    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,\n"
        "    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank,\n"
        "    AVG(sales) OVER (PARTITION BY region ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) as moving_avg\n"
        "FROM sales\nORDER BY region, row_num"
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank", "moving_avg"]
    expected = [
        ["EU", "Widget B", "1200", "1", "2", 1050],
        ["EU", "Widget A", "900", "2", "4", 2900 / 3],
        ["EU", "Widget A", "800", "3", "5", 850],
        ["NA", "Widget B", "1500", "1", "1", 1350],
        ["NA", "Widget A", "1200", "2", "2", 3700 / 3],
        ["NA", "Widget A", "1000", "3", "3", 1100],
    ]
    assert len(rows) == len(expected)
    for got, exp in zip(rows, expected):
        assert got[:5] == exp[:5], (got, exp)
        assert close(got[5], exp[5]), (got, exp)


# ------------------------------------------------------------- ranking


def test_ranking_ties_and_nulls_last_desc():
    header, rows = query(
        "SELECT player, score, "
        "RANK() OVER (ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (ORDER BY score DESC) AS dr, "
        "ROW_NUMBER() OVER (ORDER BY score DESC, id) AS rn "
        "FROM scores ORDER BY rn"
    )
    assert header == ["player", "score", "r", "dr", "rn"]
    assert rows == [
        ["eve", "90", "1", "1", "1"],
        ["ivy", "80", "2", "2", "2"],
        ["bob", "70", "3", "3", "3"],
        ["cid", "70", "3", "3", "4"],
        ["gus", "60", "5", "4", "5"],
        ["ann", "50", "6", "5", "6"],
        ["dee", "40", "7", "6", "7"],
        ["hal", "30", "8", "7", "8"],
        ["fay", "NULL", "9", "8", "9"],
    ]


def test_ranking_nulls_last_asc():
    header, rows = query(
        "SELECT player, RANK() OVER (ORDER BY score ASC) AS r, "
        "ROW_NUMBER() OVER (ORDER BY score, id) AS rn "
        "FROM scores ORDER BY rn"
    )
    assert header == ["player", "r", "rn"]
    assert rows == [
        ["hal", "1", "1"],
        ["dee", "2", "2"],
        ["ann", "3", "3"],
        ["gus", "4", "4"],
        ["bob", "5", "5"],
        ["cid", "5", "6"],
        ["ivy", "7", "7"],
        ["eve", "8", "8"],
        ["fay", "9", "9"],
    ]


def test_ranking_partitioned_with_null_partition_key():
    header, rows = query(
        "SELECT team, player, "
        "RANK() OVER (PARTITION BY team ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS dr "
        "FROM scores ORDER BY id"
    )
    assert header == ["team", "player", "r", "dr"]
    assert rows == [
        ["red", "ann", "3", "2"],
        ["red", "bob", "1", "1"],
        ["red", "cid", "1", "1"],
        ["red", "dee", "4", "3"],
        ["blue", "eve", "1", "1"],
        ["blue", "fay", "3", "3"],
        ["blue", "gus", "2", "2"],
        ["NULL", "hal", "2", "2"],
        ["NULL", "ivy", "1", "1"],
    ]


def test_row_number_partitioned_qualified_columns():
    header, rows = query(
        "SELECT s.player, ROW_NUMBER() OVER (PARTITION BY s.team ORDER BY s.id DESC) AS rn "
        "FROM scores AS s ORDER BY s.id"
    )
    assert header == ["player", "rn"]
    assert [r[1] for r in rows] == ["4", "3", "2", "1", "3", "2", "1", "2", "1"]


# ------------------------------------------------------------- aggregates


def test_aggregate_windows_per_partition():
    header, rows = query(
        "SELECT player, "
        "COUNT(*) OVER (PARTITION BY team) AS c_all, "
        "COUNT(bonus) OVER (PARTITION BY team) AS c_bonus, "
        "SUM(score) OVER (PARTITION BY team) AS s, "
        "MIN(score) OVER (PARTITION BY team) AS mn, "
        "MAX(score) OVER (PARTITION BY team) AS mx, "
        "AVG(score) OVER (PARTITION BY team) AS a "
        "FROM scores ORDER BY id"
    )
    assert header == ["player", "c_all", "c_bonus", "s", "mn", "mx", "a"]
    red = ["4", "3", "230", "40", "70", 57.5]
    blue = ["3", "2", "150", "60", "90", 75]
    nul = ["2", "1", "110", "30", "80", 55]
    expected = [
        ["ann"] + red, ["bob"] + red, ["cid"] + red, ["dee"] + red,
        ["eve"] + blue, ["fay"] + blue, ["gus"] + blue,
        ["hal"] + nul, ["ivy"] + nul,
    ]
    assert len(rows) == len(expected)
    for got, exp in zip(rows, expected):
        assert got[:6] == exp[:6], (got, exp)
        assert close(got[6], exp[6]), (got, exp)


def test_running_aggregates_with_null_order_keys_last():
    header, rows = query(
        "SELECT player, "
        "COUNT(*) OVER (ORDER BY bonus) AS c, "
        "COUNT(bonus) OVER (ORDER BY bonus) AS cb, "
        "SUM(bonus) OVER (ORDER BY bonus) AS sb "
        "FROM scores ORDER BY id"
    )
    assert header == ["player", "c", "cb", "sb"]
    assert rows == [
        ["ann", "1", "1", "1"],
        ["bob", "9", "6", "21"],
        ["cid", "2", "2", "3"],
        ["dee", "3", "3", "6"],
        ["eve", "9", "6", "21"],
        ["fay", "4", "4", "10"],
        ["gus", "5", "5", "15"],
        ["hal", "6", "6", "21"],
        ["ivy", "9", "6", "21"],
    ]


def test_running_min_max_partitioned():
    header, rows = query(
        "SELECT player, "
        "MIN(score) OVER (PARTITION BY team ORDER BY id) AS mn, "
        "MAX(score) OVER (PARTITION BY team ORDER BY id) AS mx "
        "FROM scores ORDER BY id"
    )
    assert header == ["player", "mn", "mx"]
    assert rows == [
        ["ann", "50", "50"],
        ["bob", "50", "70"],
        ["cid", "50", "70"],
        ["dee", "40", "70"],
        ["eve", "90", "90"],
        ["fay", "90", "90"],
        ["gus", "60", "90"],
        ["hal", "30", "30"],
        ["ivy", "30", "80"],
    ]


def test_partition_by_multiple_columns():
    header, rows = query(
        "SELECT region, product, sales, "
        "COUNT(*) OVER (PARTITION BY region, product) AS n, "
        "SUM(sales) OVER (PARTITION BY region, product) AS total "
        "FROM sales ORDER BY region, product, sales"
    )
    assert header == ["region", "product", "sales", "n", "total"]
    assert rows == [
        ["EU", "Widget A", "800", "2", "1700"],
        ["EU", "Widget A", "900", "2", "1700"],
        ["EU", "Widget B", "1200", "1", "1200"],
        ["NA", "Widget A", "1000", "2", "2200"],
        ["NA", "Widget A", "1200", "2", "2200"],
        ["NA", "Widget B", "1500", "1", "1500"],
    ]


def test_window_applies_after_where():
    header, rows = query(
        "SELECT region, sales, COUNT(*) OVER () AS c, SUM(sales) OVER () AS t "
        "FROM sales WHERE sales >= 1000 ORDER BY sales"
    )
    assert header == ["region", "sales", "c", "t"]
    assert rows == [
        ["NA", "1000", "4", "4900"],
        ["EU", "1200", "4", "4900"],
        ["NA", "1200", "4", "4900"],
        ["NA", "1500", "4", "4900"],
    ] or rows == [
        ["NA", "1000", "4", "4900"],
        ["NA", "1200", "4", "4900"],
        ["EU", "1200", "4", "4900"],
        ["NA", "1500", "4", "4900"],
    ]


def test_order_by_window_alias_with_limit():
    header, rows = query(
        "SELECT player, ROW_NUMBER() OVER (ORDER BY score DESC, id) AS rn "
        "FROM scores ORDER BY rn DESC LIMIT 3"
    )
    assert header == ["player", "rn"]
    assert rows == [["fay", "9"], ["hal", "8"], ["dee", "7"]]


# ------------------------------------------------------------- frames


def _by_k(rows):
    out = {}
    for k, v in rows:
        out.setdefault(k, []).append(v)
    return {k: sorted(v, key=float) for k, v in out.items()}


def test_default_frame_is_range_including_peers():
    header, rows = query("SELECT k, SUM(amount) OVER (ORDER BY k) AS s FROM ticks")
    assert header == ["k", "s"]
    assert _by_k(rows) == {"1": ["10"], "2": ["50", "50"], "3": ["55"]}


def test_explicit_range_unbounded_preceding():
    header, rows = query(
        "SELECT k, SUM(amount) OVER (ORDER BY k RANGE UNBOUNDED PRECEDING) AS s FROM ticks"
    )
    assert _by_k(rows) == {"1": ["10"], "2": ["50", "50"], "3": ["55"]}


def test_explicit_range_between_unbounded_preceding_and_current_row():
    header, rows = query(
        "SELECT k, SUM(amount) OVER (ORDER BY k RANGE BETWEEN UNBOUNDED PRECEDING "
        "AND CURRENT ROW) AS s FROM ticks"
    )
    assert _by_k(rows) == {"1": ["10"], "2": ["50", "50"], "3": ["55"]}


def test_rows_unbounded_preceding_excludes_later_peers():
    header, rows = query(
        "SELECT k, SUM(amount) OVER (ORDER BY k ROWS UNBOUNDED PRECEDING) AS s FROM ticks"
    )
    assert _by_k(rows) == {"1": ["10"], "2": ["30", "50"], "3": ["55"]}


def test_rows_between_unbounded_preceding_and_current_row():
    header, rows = query(
        "SELECT id, SUM(amount) OVER (ORDER BY k, id ROWS BETWEEN UNBOUNDED PRECEDING "
        "AND CURRENT ROW) AS s, "
        "COUNT(*) OVER (ORDER BY k, id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS c "
        "FROM ticks ORDER BY id"
    )
    assert header == ["id", "s", "c"]
    assert rows == [["1", "10", "1"], ["2", "30", "2"], ["3", "50", "3"], ["4", "55", "4"]]


def test_rows_between_n_preceding_and_n_following():
    header, rows = query(
        "SELECT id, SUM(amount) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING) AS s "
        "FROM ticks ORDER BY id"
    )
    assert header == ["id", "s"]
    assert rows == [["1", "30"], ["2", "50"], ["3", "45"], ["4", "25"]]


def test_window_result_written_to_csv(tmp_path):
    out = tmp_path / "out.csv"
    header, rows = query(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY amount DESC, id) AS rn FROM ticks ORDER BY id",
        out=out,
    )
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["id", "rn"], ["1", "3"], ["2", "1"], ["3", "2"], ["4", "4"]]


# ------------------------------------------------------------- errors


def test_nested_window_in_window_argument_is_error():
    assert_window_error(
        "SELECT SUM(ROW_NUMBER() OVER (ORDER BY sales)) OVER () AS x FROM sales"
    )


def test_nested_window_in_window_order_by_is_error():
    assert_window_error(
        "SELECT ROW_NUMBER() OVER (ORDER BY RANK() OVER (ORDER BY sales)) AS x FROM sales"
    )


def test_frame_end_before_start_is_error():
    assert_window_error(
        "SELECT SUM(sales) OVER (ORDER BY date ROWS BETWEEN CURRENT ROW "
        "AND UNBOUNDED PRECEDING) AS x FROM sales"
    )


def test_frame_starting_unbounded_following_is_error():
    assert_window_error(
        "SELECT SUM(sales) OVER (ORDER BY date RANGE BETWEEN UNBOUNDED FOLLOWING "
        "AND CURRENT ROW) AS x FROM sales"
    )


def test_ranking_function_without_over_is_error():
    assert_window_error("SELECT region, ROW_NUMBER() AS x FROM sales")


def test_window_function_in_where_is_error():
    res = run("SELECT region FROM sales WHERE ROW_NUMBER() OVER (ORDER BY sales) = 1")
    assert res.returncode != 0
    assert res.stderr.strip()
