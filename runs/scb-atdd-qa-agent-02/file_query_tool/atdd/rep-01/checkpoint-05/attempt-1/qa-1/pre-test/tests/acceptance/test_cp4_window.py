"""Acceptance tests for checkpoint 4: window functions.

Only the public CLI is exercised:
    python query_files.py --data <dir> --sql <query|file>
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data_window"
TIMEOUT = 50

# scores.json partitions (by team):
#   red : id1 ann 10 d1 | id2 bob 20 d2 | id3 cat 20 d2 | id4 dan 5 d3
#   blue: id5 eve 7 d1  | id6 fay NULL d2 | id7 gus 9 d3
#   NULL: id8 hal 4 d1  | id9 ivy 6 d2


def run(sql, data=DATA):
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    cells = lambda l: [c.strip() for c in l[1:-1].split("|")]
    header = cells(lines[0])
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    v = str(v).strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return round(f, 6)


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, data=DATA):
    res = run(sql, data)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def assert_ordered(rows, expected):
    assert norm_rows(rows) == norm_rows(expected)


def assert_unordered(rows, expected):
    assert sorted(norm_rows(rows), key=repr) == sorted(norm_rows(expected), key=repr)


# ---------------------------------------------------------------- spec examples

def test_spec_example1_running_total():
    header, rows = query(
        """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER (PARTITION BY region ORDER BY date) as running_total
FROM sales
ORDER BY region, date"""
    )
    assert header == ["region", "product", "sales", "running_total"]
    assert_ordered(
        rows,
        [
            ("EU", "Widget A", 800, 800),
            ("EU", "Widget B", 1200, 2000),
            ("EU", "Widget A", 900, 2900),
            ("NA", "Widget A", 1000, 1000),
            ("NA", "Widget B", 1500, 2500),
            ("NA", "Widget A", 1200, 3700),
        ],
    )


def test_spec_example2_window_over_entire_result():
    header, rows = query(
        """SELECT
    region,
    product,
    sales,
    SUM(sales) OVER () as total_sales
FROM sales"""
    )
    assert header == ["region", "product", "sales", "total_sales"]
    assert_unordered(
        rows,
        [
            ("EU", "Widget A", 800, 6600),
            ("EU", "Widget B", 1200, 6600),
            ("NA", "Widget A", 1000, 6600),
            ("NA", "Widget B", 1500, 6600),
            ("NA", "Widget A", 1200, 6600),
            ("EU", "Widget A", 900, 6600),
        ],
    )


def test_spec_example3_rank_within_partitions():
    header, rows = query(
        """SELECT
    region,
    product,
    sales,
    RANK() OVER (PARTITION BY region ORDER BY sales DESC) as sales_rank
FROM sales
ORDER BY region, sales_rank"""
    )
    assert header == ["region", "product", "sales", "sales_rank"]
    assert_ordered(
        rows,
        [
            ("EU", "Widget B", 1200, 1),
            ("EU", "Widget A", 900, 2),
            ("EU", "Widget A", 800, 3),
            ("NA", "Widget B", 1500, 1),
            ("NA", "Widget A", 1200, 2),
            ("NA", "Widget A", 1000, 3),
        ],
    )


def test_spec_example4_row_number_and_dense_rank():
    header, rows = query(
        """SELECT
    region,
    product,
    sales,
    ROW_NUMBER() OVER (PARTITION BY region ORDER BY sales DESC) as row_num,
    DENSE_RANK() OVER (ORDER BY sales DESC) as overall_rank
FROM sales
ORDER BY region, row_num"""
    )
    assert header == ["region", "product", "sales", "row_num", "overall_rank"]
    assert_ordered(
        rows,
        [
            ("EU", "Widget B", 1200, 1, 2),
            ("EU", "Widget A", 900, 2, 4),
            ("EU", "Widget A", 800, 3, 5),
            ("NA", "Widget B", 1500, 1, 1),
            ("NA", "Widget A", 1200, 2, 2),
            ("NA", "Widget A", 1000, 3, 3),
        ],
    )


# ---------------------------------------------------------------- aggregates

def test_default_range_frame_includes_peers():
    _, rows = query(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY day) AS s "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [(1, 10), (2, 50), (3, 50), (4, 55), (5, 7), (6, 7), (7, 16), (8, 4), (9, 10)],
    )


def test_explicit_range_between_frame_matches_default():
    _, rows = query(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY day "
        "RANGE BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS s FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [(1, 10), (2, 50), (3, 50), (4, 55), (5, 7), (6, 7), (7, 16), (8, 4), (9, 10)],
    )


def test_range_unbounded_preceding_frame():
    _, rows = query(
        "SELECT id, COUNT(*) OVER (PARTITION BY team ORDER BY day "
        "RANGE UNBOUNDED PRECEDING) AS c FROM scores ORDER BY id"
    )
    assert_ordered(
        rows, [(1, 1), (2, 3), (3, 3), (4, 4), (5, 1), (6, 2), (7, 3), (8, 1), (9, 2)]
    )


def test_rows_unbounded_preceding_frame():
    _, rows = query(
        "SELECT id, SUM(score) OVER (PARTITION BY team ORDER BY id "
        "ROWS UNBOUNDED PRECEDING) AS s FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [(1, 10), (2, 30), (3, 50), (4, 55), (5, 7), (6, 7), (7, 16), (8, 4), (9, 10)],
    )


def test_rows_between_frame_does_not_include_later_peers():
    # Ordered by score; red has two rows with score 20 (ids 2 and 3).
    # Under ROWS framing, COUNT(*) increases by one per row even across ties.
    _, rows = query(
        "SELECT team, COUNT(*) OVER (PARTITION BY team ORDER BY score "
        "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS c "
        "FROM scores WHERE team = 'red' ORDER BY c"
    )
    assert_ordered(rows, [("red", 1), ("red", 2), ("red", 3), ("red", 4)])


def test_count_star_vs_count_column_running():
    _, rows = query(
        "SELECT id, COUNT(*) OVER (PARTITION BY team ORDER BY day) AS c_all, "
        "COUNT(score) OVER (PARTITION BY team ORDER BY day) AS c_score "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [
            (1, 1, 1), (2, 3, 3), (3, 3, 3), (4, 4, 4),
            (5, 1, 1), (6, 2, 1), (7, 3, 2),
            (8, 1, 1), (9, 2, 2),
        ],
    )


def test_avg_over_partition_without_order_ignores_nulls():
    _, rows = query(
        "SELECT id, AVG(score) OVER (PARTITION BY team) AS a FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [(1, 13.75), (2, 13.75), (3, 13.75), (4, 13.75),
         (5, 8), (6, 8), (7, 8), (8, 5), (9, 5)],
    )


def test_running_min_max_avg():
    _, rows = query(
        "SELECT id, MIN(score) OVER (PARTITION BY team ORDER BY id) AS mn, "
        "MAX(score) OVER (PARTITION BY team ORDER BY id) AS mx, "
        "AVG(score) OVER (PARTITION BY team ORDER BY id) AS av "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [
            (1, 10, 10, 10), (2, 10, 20, 15), (3, 10, 20, 50 / 3), (4, 5, 20, 13.75),
            (5, 7, 7, 7), (6, 7, 7, 7), (7, 7, 9, 8),
            (8, 4, 4, 4), (9, 4, 6, 5),
        ],
    )


def test_null_partition_key_forms_own_partition():
    _, rows = query(
        "SELECT player, SUM(score) OVER (PARTITION BY team) AS t, "
        "COUNT(*) OVER (PARTITION BY team) AS n FROM scores WHERE id >= 7 ORDER BY id"
    )
    assert_ordered(rows, [("gus", 9, 1), ("hal", 10, 2), ("ivy", 10, 2)])


def test_partition_by_multiple_columns():
    _, rows = query(
        "SELECT id, COUNT(*) OVER (PARTITION BY team, day) AS n, "
        "SUM(score) OVER (PARTITION BY team, day) AS s FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [(1, 1, 10), (2, 2, 40), (3, 2, 40), (4, 1, 5),
         (5, 1, 7), (6, 1, "NULL"), (7, 1, 9), (8, 1, 4), (9, 1, 6)],
    )


def test_window_applies_after_where():
    _, rows = query(
        "SELECT id, SUM(score) OVER () AS total, COUNT(*) OVER () AS n "
        "FROM scores WHERE score >= 10 ORDER BY id"
    )
    assert_ordered(rows, [(1, 50, 3), (2, 50, 3), (3, 50, 3)])


def test_qualified_column_refs_in_window_spec():
    _, rows = query(
        "SELECT s.id, SUM(s.score) OVER (PARTITION BY s.team ORDER BY s.id) AS r "
        "FROM scores AS s WHERE s.team = 'red' ORDER BY s.id"
    )
    assert_ordered(rows, [(1, 10), (2, 30), (3, 50), (4, 55)])


# ---------------------------------------------------------------- ranking

def test_rank_and_dense_rank_with_ties_and_nulls_desc():
    _, rows = query(
        "SELECT id, RANK() OVER (PARTITION BY team ORDER BY score DESC) AS r, "
        "DENSE_RANK() OVER (PARTITION BY team ORDER BY score DESC) AS d "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows,
        [
            (1, 3, 2), (2, 1, 1), (3, 1, 1), (4, 4, 3),
            (5, 2, 2), (6, 3, 3), (7, 1, 1),
            (8, 2, 2), (9, 1, 1),
        ],
    )


def test_rank_ascending_nulls_last():
    _, rows = query(
        "SELECT id, RANK() OVER (PARTITION BY team ORDER BY score) AS r "
        "FROM scores WHERE team IS NOT NULL ORDER BY id"
    )
    assert_ordered(rows, [(1, 2), (2, 3), (3, 3), (4, 1), (5, 1), (6, 3), (7, 2)])


def test_row_number_desc_nulls_last_multiple_order_items():
    _, rows = query(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY score DESC, id ASC) AS rn "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows, [(1, 3), (2, 1), (3, 2), (4, 7), (5, 5), (6, 9), (7, 4), (8, 8), (9, 6)]
    )


def test_row_number_asc_nulls_last():
    _, rows = query(
        "SELECT id, ROW_NUMBER() OVER (ORDER BY score, id DESC) AS rn "
        "FROM scores ORDER BY id"
    )
    assert_ordered(
        rows, [(1, 6), (2, 8), (3, 7), (4, 2), (5, 4), (6, 9), (7, 5), (8, 1), (9, 3)]
    )


def test_row_number_over_partition_is_sequential():
    _, rows = query(
        "SELECT team, id, ROW_NUMBER() OVER (PARTITION BY team ORDER BY id) AS rn "
        "FROM scores WHERE team = 'blue' ORDER BY rn"
    )
    assert_ordered(rows, [("blue", 5, 1), ("blue", 6, 2), ("blue", 7, 3)])


def test_order_by_window_alias_with_limit():
    _, rows = query(
        "SELECT player, RANK() OVER (ORDER BY score DESC) AS r "
        "FROM scores ORDER BY r, player LIMIT 3"
    )
    assert_ordered(rows, [("bob", 1), ("cat", 1), ("ann", 3)])


# ---------------------------------------------------------------- errors

def test_nested_window_function_in_argument_is_window_error():
    res = run("SELECT SUM(SUM(score) OVER ()) OVER () AS x FROM scores")
    assert res.returncode == 3, res.stderr


def test_nested_window_function_in_window_spec_is_window_error():
    res = run(
        "SELECT ROW_NUMBER() OVER (PARTITION BY RANK() OVER (ORDER BY id)) AS x FROM scores"
    )
    assert res.returncode == 3, res.stderr


@pytest.mark.parametrize(
    "frame",
    [
        "ROWS BETWEEN CURRENT ROW AND UNBOUNDED PRECEDING",
        "RANGE BETWEEN UNBOUNDED FOLLOWING AND CURRENT ROW",
    ],
)
def test_invalid_frame_is_window_error(frame):
    res = run(f"SELECT SUM(score) OVER (ORDER BY id {frame}) AS x FROM scores")
    assert res.returncode == 3, res.stderr


def test_ranking_function_without_over_is_error():
    res = run("SELECT RANK() AS r FROM scores")
    assert res.returncode != 0


def test_spec_example4_full_with_moving_avg():
    header, rows = query(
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
    assert rows == [
        ["EU", "Widget B", "1200", "1", "2", "1050"],
        ["EU", "Widget A", "900", "2", "4", "966.666666666667"],
        ["EU", "Widget A", "800", "3", "5", "850"],
        ["NA", "Widget B", "1500", "1", "1", "1350"],
        ["NA", "Widget A", "1200", "2", "2", "1233.33333333333"],
        ["NA", "Widget A", "1000", "3", "3", "1100"],
    ]
