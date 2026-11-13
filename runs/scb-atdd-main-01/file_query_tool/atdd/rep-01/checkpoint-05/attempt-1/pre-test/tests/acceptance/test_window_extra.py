"""Additional window-function tests (checkpoint 4)."""
from test_window_functions import WDATA, wcol, werror, wquery
from test_query_files import run


def test_sliding_rows_frame_with_order():
    got = wcol(
        "SELECT id, SUM(score) OVER (ORDER BY id ROWS BETWEEN 1 PRECEDING AND "
        "CURRENT ROW) AS w FROM scores"
    )
    assert got == {1: "10", 2: "30", 3: "40", 4: "20", 5: "5", 6: "20", 7: "22", 8: "10"}


def test_frame_to_unbounded_following():
    got = wcol(
        "SELECT id, MAX(score) OVER (PARTITION BY team ORDER BY id ROWS BETWEEN "
        "CURRENT ROW AND UNBOUNDED FOLLOWING) AS w FROM scores"
    )
    assert got == {1: "20", 2: "20", 3: "20", 4: "NULL", 5: "15", 6: "15", 7: "7", 8: "3"}


def test_window_over_grouped_result():
    header, rows = wquery(
        "SELECT team, COUNT(*) AS c, RANK() OVER (ORDER BY COUNT(*) DESC) AS r "
        "FROM scores GROUP BY team ORDER BY r, team"
    )
    assert rows[0] == ["A", "4", "1"]
    assert sorted(r[2] for r in rows[1:]) == ["2", "2"]


def test_window_function_in_order_by():
    _, rows = wquery(
        "SELECT id FROM scores ORDER BY ROW_NUMBER() OVER (ORDER BY id DESC) LIMIT 2"
    )
    assert rows == [["8"], ["7"]]


def test_window_errors_exit_3():
    assert werror("SELECT id FROM scores WHERE ROW_NUMBER() OVER () = 1").returncode == 3
    assert werror("SELECT id, ROW_NUMBER() AS w FROM scores").returncode == 3
    assert werror(
        "SELECT id, SUM(score) OVER (ROWS BETWEEN 2 FOLLOWING AND 1 FOLLOWING) "
        "AS w FROM scores"
    ).returncode == 3


def test_syntax_and_column_errors_keep_exit_1():
    assert werror("SELECT id, COUNT(*) OVER (ORDER BY id AS w FROM scores").returncode == 1
    assert werror("SELECT id, COUNT(*) OVER (PARTITION BY nope) AS w FROM scores").returncode == 1


def test_large_running_total_is_fast(tmp_path):
    lines = ["g,v"] + [f"{i % 3},{i}" for i in range(30000)]
    (tmp_path / "big.csv").write_text("\n".join(lines) + "\n")
    res = run(
        "SELECT g, SUM(v) OVER (PARTITION BY g ORDER BY v ROWS UNBOUNDED PRECEDING) AS s "
        "FROM big ORDER BY s DESC LIMIT 1",
        data=tmp_path,
    )
    assert res.returncode == 0, res.stderr
    assert "| 2   | 150005000 |" in res.stdout  # 2 + 5 + ... + 29999
