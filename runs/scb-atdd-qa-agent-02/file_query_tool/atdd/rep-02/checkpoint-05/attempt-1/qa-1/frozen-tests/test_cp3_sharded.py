"""Checkpoint 3: --sharded <table>=<glob> merges glob-matched files into one table."""
import subprocess
import sys

from test_query_files import DATA, HERE, ROOT, SCRIPT, TIMEOUT, ok, rows_of

SHARD_DATA = HERE / "data_sharded"
USER_SHARDS = SHARD_DATA / "shards"


def run_sharded(sql, sharded, data=DATA, cwd=ROOT):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for spec in sharded:
        cmd += ["--sharded", spec]
    cmd += ["--sql", sql]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(cwd)
    )


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)

SPEC_ROWS = rows_of(
    (4, 335.93, "Teodor"), (33, 108.96, "Osmond"), (3, 74.46, "Sheilah"),
    (19, 54.97, "Darryl"), (31, 53.47, "Othilia"), (2, 48.97, "Darin"),
    (5, 39.48, "Mirelle"), (32, 6.78, "Gaylene"), (1, 5.49, "Rori"),
)


def test_spec_example_join_with_sharded_users():
    res = run_sharded(SPEC_SQL, [f"users={USER_SHARDS}/shard-*.csv"], data=SHARD_DATA)
    header, rows = ok(res)
    assert header == ["id", "spent", "first_name"]
    assert rows == SPEC_ROWS


def test_sharded_count_excludes_non_matching_file():
    res = run_sharded(
        "SELECT COUNT(*) AS c FROM users",
        [f"users={USER_SHARDS}/shard-*.csv"], data=SHARD_DATA,
    )
    header, rows = ok(res)
    assert rows == [["17"]]


def test_sharded_header_only_shard_contributes_no_rows():
    res = run_sharded(
        "SELECT id FROM users ORDER BY id",
        [f"users={USER_SHARDS}/shard-000[12].csv"], data=SHARD_DATA,
    )
    header, rows = ok(res)
    assert header == ["id"]
    assert rows == rows_of((1,), (2,), (3,))


def test_sharded_select_star_columns_and_concat_order():
    res = run_sharded(
        "SELECT * FROM users LIMIT 5",
        [f"users={USER_SHARDS}/shard-*.csv"], data=SHARD_DATA,
    )
    header, rows = ok(res)
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert [r[0] for r in rows] == ["1", "2", "3", "4", "5"]


def test_shards_concatenated_in_lexicographic_path_order():
    res = run_sharded(
        "SELECT n, label FROM t", [f"t={HERE}/shards_order/part-*.csv"]
    )
    header, rows = ok(res)
    assert header == ["n", "label"]
    # lexicographic: part-10 < part-2 < part-9 (not numeric order)
    assert rows == rows_of((10, "ten"), (2, "two"), (9, "nine"))


def test_relative_glob_resolved_from_working_directory():
    res = run_sharded(
        "SELECT n FROM t", ["t=shards_order/part-*.csv"], cwd=HERE
    )
    header, rows = ok(res)
    assert rows == rows_of((10,), (2,), (9,))


def test_mixed_format_shards_combine():
    res = run_sharded(
        "SELECT id, name, score FROM m ORDER BY id",
        [f"m={HERE}/shards_mixed/chunk-*"],
    )
    header, rows = ok(res)
    assert header == ["id", "name", "score"]
    assert rows == rows_of(
        (1, "alpha", 10), (2, "beta", 20), (3, "gamma", 30), (4, "delta", 40),
        (5, "epsilon", 50), (6, "zeta", "NULL"), (7, "eta", 70),
    )


def test_mixed_format_shards_aggregate():
    res = run_sharded(
        "SELECT COUNT(*) AS n, SUM(score) AS total, COUNT(score) AS k FROM m",
        [f"m={HERE}/shards_mixed/chunk-*"],
    )
    header, rows = ok(res)
    assert header == ["n", "total", "k"]
    assert rows == rows_of((7, 220, 6))


def test_mixed_format_shards_unordered_follow_path_order():
    res = run_sharded("SELECT id FROM m", [f"m={HERE}/shards_mixed/chunk-*"])
    header, rows = ok(res)
    assert rows == rows_of(*[(i,) for i in range(1, 8)])


def test_jsonl_shards_with_compression():
    res = run_sharded(
        "SELECT user_id, SUM(amount) AS total FROM transactions "
        "GROUP BY user_id ORDER BY user_id",
        [f"transactions={HERE}/shards_tx/shard-*"],
    )
    header, rows = ok(res)
    assert header == ["user_id", "total"]
    assert rows == rows_of((1, 14), (2, 7), (3, 7))


def test_multiple_sharded_flags_joined():
    res = run_sharded(
        "SELECT u.first_name, SUM(t.amount) AS total FROM transactions AS t "
        "INNER JOIN people AS u ON t.user_id = u.id "
        "GROUP BY u.first_name ORDER BY u.first_name",
        [
            f"transactions={HERE}/shards_tx/shard-*",
            f"people={USER_SHARDS}/shard-*.csv",
        ],
    )
    header, rows = ok(res)
    assert header == ["first_name", "total"]
    assert rows == rows_of(("Darin", 7), ("Rori", 14), ("Sheilah", 7))


def test_sharded_table_joins_with_data_dir_table():
    res = run_sharded(
        "SELECT t.tx_id, u.first_name FROM transactions AS t "
        "INNER JOIN users AS u ON t.user_id = u.id ORDER BY t.tx_id",
        [f"transactions={HERE}/shards_tx/shard-*"],
    )
    header, rows = ok(res)
    assert rows == rows_of(
        (1, "Rori"), (2, "Darin"), (3, "Rori"), (4, "Sheilah"), (5, "Darin")
    )


def test_zero_match_glob_does_not_affect_other_tables():
    res = run_sharded(
        "SELECT COUNT(*) AS c FROM users",
        [f"ghost={HERE}/no_such_dir/shard-*.csv"],
    )
    header, rows = ok(res)
    assert rows == [["17"]]


def test_zero_match_glob_alongside_real_shard():
    res = run_sharded(
        "SELECT n FROM t",
        [f"ghost={HERE}/shards_order/nothing-*.csv", f"t={HERE}/shards_order/part-*.csv"],
    )
    header, rows = ok(res)
    assert rows == rows_of((10,), (2,), (9,))


def test_shard_schema_mismatch_is_error():
    res = run_sharded("SELECT id FROM x", [f"x={HERE}/shards_mismatch/part-*"])
    assert res.returncode != 0
    # must be a schema error, not the flag being rejected by the arg parser
    assert "unrecognized arguments" not in res.stderr
    assert "|" not in res.stdout


def test_matching_shard_schema_succeeds_where_mismatch_fails():
    res = run_sharded("SELECT id FROM x", [f"x={HERE}/shards_mismatch/part-1.csv"])
    header, rows = ok(res)
    assert rows == [["1"]]


def test_data_dir_queries_unaffected_without_sharded_flag():
    res = run_sharded("SELECT COUNT(*) AS c FROM users", [])
    header, rows = ok(res)
    assert rows == [["17"]]


def test_zero_match_glob_table_is_empty():
    res = run_sharded(
        "SELECT COUNT(*) AS c FROM ghost",
        [f"ghost={HERE}/no_such_dir/shard-*.csv"],
    )
    header, rows = ok(res)
    assert rows == [["0"]]
