"""Checkpoint 3: --sharded <table>=<glob> merges matching files into one table.

Fixtures live in ``data_shards/`` (regenerate with ``make_shard_fixtures.py``).
"""
import subprocess
import sys
from pathlib import Path

import pytest

from test_query_files import JOIN_SPENT_DESC, SCRIPT, parse_md

HERE = Path(__file__).resolve().parent
SH = HERE / "data_shards"
DATA = SH / "data"


def run_sharded(sql, sharded, data=DATA, cwd=SH):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=50,
        cwd=str(cwd), stdin=subprocess.DEVNULL,
    )


def q(sql, sharded, **kw):
    res = run_sharded(sql, sharded, **kw)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)


# ---------------------------------------------------------------- spec example

def test_spec_example_relative_glob():
    header, rows = q(SPEC_SQL, ["users=data/shards/shard-*.csv"], data="data")
    assert header == ["id", "spent", "first_name"]
    assert rows == JOIN_SPENT_DESC


def test_spec_example_absolute_glob():
    header, rows = q(SPEC_SQL, [f"users={DATA}/shards/shard-*.csv"], cwd=HERE)
    assert header == ["id", "spent", "first_name"]
    assert rows == JOIN_SPENT_DESC


def test_non_matching_file_is_excluded_and_empty_shard_ok():
    # not_a_shard.csv holds 18 rows; the shards together hold 9.
    _, rows = q("SELECT COUNT(*) AS n FROM users", ["users=data/shards/shard-*.csv"])
    assert rows == [["9"]]


def test_header_comes_from_shards():
    header, rows = q("SELECT * FROM users WHERE id = 19",
                     ["users=data/shards/shard-*.csv"])
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert rows == [["19", "Darryl", "Physical Therapy Assistant", "FR", "Dodge", "ZTE"]]


# ---------------------------------------------------------------- ordering

def test_shards_concatenated_in_lexicographic_path_order():
    _, rows = q("SELECT label FROM nums", ["nums=order/shard-*.csv"])
    assert rows == [["one"], ["ten"], ["eleven"], ["two"]]


def test_lexicographic_order_across_directories():
    _, rows = q("SELECT label FROM nums", ["nums=order/*/shard-*.csv"])
    assert rows == [["nine-in-a"], ["zero-in-b"]]


def test_limit_takes_first_rows_in_shard_order():
    _, rows = q("SELECT n FROM nums LIMIT 2", ["nums=order/shard-*.csv"])
    assert rows == [["1"], ["10"]]


# ---------------------------------------------------------------- mixed formats

def test_mixed_format_shards_combined_in_order():
    header, rows = q("SELECT sku, qty FROM items", ["items=parts/chunk-*"])
    assert header == ["sku", "qty"]
    assert rows == [["a", "1"], ["b", "2"], ["c", "4"], ["d", "8"],
                    ["e", "16"], ["f", "32"], ["g", "64"], ["h", "128"]]


def test_mixed_format_shards_aggregate_numerically():
    _, rows = q("SELECT SUM(qty) AS total, COUNT(*) AS n FROM items",
                ["items=parts/chunk-*"])
    assert rows == [["255", "8"]]


def test_glob_can_select_subset_of_formats():
    _, rows = q("SELECT sku FROM items ORDER BY sku", ["items=parts/chunk-0[23].*"])
    assert rows == [["c"], ["d"]]


# ---------------------------------------------------------------- multiple flags

def test_multiple_sharded_flags_join():
    sql = (
        "SELECT u.first_name, SUM(o.amount) AS total FROM orders AS o "
        "INNER JOIN users AS u ON o.user_id = u.id "
        "GROUP BY u.first_name ORDER BY total DESC"
    )
    header, rows = q(sql, ["users=data/shards/shard-*.csv", "orders=orders/o-*"])
    assert header == ["first_name", "total"]
    assert rows == [["Osmond", "25"], ["Rori", "15"], ["Darin", "3"]]


def test_sharded_table_joins_with_data_dir_table():
    sql = (
        "SELECT o.order_id, p.product FROM orders AS o "
        "INNER JOIN pampas AS p ON o.user_id = p.id "
        "WHERE o.order_id = 4 ORDER BY p.product"
    )
    _, rows = q(sql, ["orders=orders/o-*"])
    assert rows == [["4", "GPU"], ["4", "HDMI"], ["4", "HDMI"]]


def test_data_dir_tables_still_available():
    _, rows = q("SELECT COUNT(*) AS n FROM pampas", ["users=data/shards/shard-*.csv"])
    assert rows == [["30"]]


# ---------------------------------------------------------------- empty globs

def test_glob_matching_nothing_does_not_affect_other_tables():
    _, rows = q("SELECT COUNT(*) AS n FROM nums",
                ["ghosts=nowhere/shard-*.csv", "nums=order/shard-*.csv"])
    assert rows == [["4"]]


def test_glob_matching_nothing_with_data_dir_query():
    header, rows = q(SPEC_SQL, ["ghosts=does/not/exist-*.jsonl",
                                "users=data/shards/shard-*.csv"])
    assert rows == JOIN_SPENT_DESC


# ---------------------------------------------------------------- errors

def test_shards_with_different_columns_is_error():
    res = run_sharded("SELECT * FROM people", ["people=mismatch/part-*"])
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"


@pytest.mark.parametrize("bad", ["users", "=data/shards/shard-*.csv"])
def test_malformed_sharded_value_is_error(bad):
    res = run_sharded("SELECT * FROM pampas", [bad])
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
