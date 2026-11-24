"""QA round 1: a 0-byte file matched by a --sharded glob is an empty shard
(no rows, no schema) and must be skipped, as in the spec's checkpoint 3
example where "shard-0002.csv (empty)" is among the matched shards.

The fixture tree is copied into tmp_path and shard-0002.csv is truncated to
0 bytes there, so the committed fixtures stay unchanged.
"""
import shutil

import pytest

from test_cp3_sharded import HERE, SHARD_DATA, SPEC_ROWS, SPEC_SQL, run_sharded
from test_query_files import ok, rows_of


@pytest.fixture
def empty_shard_data(tmp_path):
    data = tmp_path / "data"
    shutil.copytree(SHARD_DATA, data)
    empty = data / "shards" / "shard-0002.csv"
    empty.write_bytes(b"")
    assert empty.stat().st_size == 0
    return data


def test_spec_example_with_zero_byte_shard(empty_shard_data):
    shards = empty_shard_data / "shards"
    res = run_sharded(
        SPEC_SQL, [f"users={shards}/shard-*.csv"], data=empty_shard_data
    )
    header, rows = ok(res)
    assert header == ["id", "spent", "first_name"]
    assert rows == SPEC_ROWS


def test_zero_byte_shard_contributes_no_rows(empty_shard_data):
    shards = empty_shard_data / "shards"
    res = run_sharded(
        "SELECT COUNT(*) AS c FROM users",
        [f"users={shards}/shard-*.csv"], data=empty_shard_data,
    )
    header, rows = ok(res)
    assert rows == [["17"]]


def test_multiple_sharded_flags_with_zero_byte_shard(empty_shard_data):
    shards = empty_shard_data / "shards"
    res = run_sharded(
        "SELECT u.first_name, SUM(t.amount) AS total FROM transactions AS t "
        "INNER JOIN people AS u ON t.user_id = u.id "
        "GROUP BY u.first_name ORDER BY u.first_name",
        [
            f"transactions={HERE}/shards_tx/shard-*",
            f"people={shards}/shard-*.csv",
        ],
    )
    header, rows = ok(res)
    assert header == ["first_name", "total"]
    assert rows == rows_of(("Darin", 7), ("Rori", 14), ("Sheilah", 7))
