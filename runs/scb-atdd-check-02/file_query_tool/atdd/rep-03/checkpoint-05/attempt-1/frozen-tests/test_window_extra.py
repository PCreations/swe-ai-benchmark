"""Additional window-function tests (checkpoint 4)."""

from conftest import HERE, query_fails, query_ok

WDATA = HERE / "data_window"


def q(sql):
    return query_ok(sql, data=WDATA)


def test_window_over_grouped_result():
    header, rows = q("""SELECT grp, COUNT(*) AS n, SUM(COUNT(*)) OVER () AS tot,
    RANK() OVER (ORDER BY COUNT(*) DESC) AS r
FROM scores GROUP BY grp ORDER BY r, grp""")
    assert header == ["grp", "n", "tot", "r"]
    assert rows[0] == ["a", "3", "7", "1"]
    assert sorted(rows[1:]) == sorted([["b", "2", "7", "2"], ["NULL", "2", "7", "2"]])


def test_order_by_window_expression():
    _, rows = q("SELECT id FROM scores ORDER BY ROW_NUMBER() OVER (ORDER BY score DESC) LIMIT 2")
    assert rows == [["7"], ["6"]]


def test_rows_offset_short_form():
    _, rows = q("SELECT id, COUNT(*) OVER (ORDER BY id ROWS 2 PRECEDING) AS c FROM scores ORDER BY id")
    assert [r[1] for r in rows] == ["1", "2", "3", "3", "3", "3", "3"]


def test_range_numeric_offset():
    _, rows = q("""SELECT id, SUM(score) OVER (ORDER BY score
    RANGE BETWEEN 10 PRECEDING AND CURRENT ROW) AS s FROM scores ORDER BY id""")
    assert [r[1] for r in rows] == ["15", "50", "50", "5", "NULL", "70", "70"]


def test_ranking_without_over_is_window_error():
    res = query_fails("SELECT ROW_NUMBER() FROM scores", data=WDATA)
    assert res.returncode == 3


def test_frame_ending_unbounded_preceding_is_window_error():
    res = query_fails(
        "SELECT SUM(val) OVER (ORDER BY id ROWS BETWEEN UNBOUNDED PRECEDING "
        "AND UNBOUNDED PRECEDING) FROM scores", data=WDATA)
    assert res.returncode == 3
