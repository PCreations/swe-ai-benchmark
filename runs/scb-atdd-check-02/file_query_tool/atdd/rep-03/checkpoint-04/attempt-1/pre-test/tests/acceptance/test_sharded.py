"""Acceptance tests for checkpoint 3: --sharded <table>=<glob> option.

Fixtures live in tests/acceptance/data_sharded/.
"""

import subprocess
import sys

from conftest import HERE, ROOT, SCRIPT, parse_markdown

SH = HERE / "data_sharded"
MAIN = SH / "main"  # contains only pampas.csv


def run(sql, sharded=(), data=MAIN, cwd=ROOT):
    args = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        args += ["--sharded", s]
    args += ["--sql", sql]
    return subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=str(cwd))


def ok(sql, sharded=(), **kw):
    res = run(sql, sharded, **kw)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_markdown(res.stdout)


USERS_SHARDS = f"users={SH / 'shards' / 'shard-*.csv'}"

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)


def test_spec_example_join_sharded_with_data_table():
    header, rows = ok(SPEC_SQL, [USERS_SHARDS])
    assert header == ["id", "spent", "first_name"]
    assert rows == [
        ["4", "335.93", "Teodor"],
        ["33", "108.96", "Osmond"],
        ["3", "74.46", "Sheilah"],
        ["19", "54.97", "Darryl"],
        ["31", "53.47", "Othilia"],
        ["2", "48.97", "Darin"],
        ["5", "39.48", "Mirelle"],
        ["32", "6.78", "Gaylene"],
        ["1", "5.49", "Rori"],
    ]


def test_spec_example_with_relative_glob_path():
    rel = (SH / "shards" / "shard-*.csv").relative_to(ROOT)
    header, rows = ok(SPEC_SQL, [f"users={rel}"])
    assert len(rows) == 9
    assert rows[0] == ["4", "335.93", "Teodor"]


def test_non_matching_file_excluded_and_all_shards_included():
    # not_a_shard.csv duplicates the full table and must not be read.
    header, rows = ok("SELECT COUNT(*) AS n FROM users", [USERS_SHARDS])
    assert rows == [["17"]]


def test_sharded_table_has_all_rows_from_every_shard():
    header, rows = ok("SELECT id, first_name FROM users ORDER BY id", [USERS_SHARDS])
    assert header == ["id", "first_name"]
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32", "33",
        "43", "44", "45", "46", "47", "48", "49", "50",
    ]
    assert rows[-1] == ["50", "Olivia"]


def test_sharded_columns_keep_schema_order():
    header, rows = ok("SELECT * FROM users WHERE id = 1", [USERS_SHARDS])
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert rows == [["1", "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"]]


def test_shards_concatenated_in_lexicographic_path_order():
    # part-1.csv, part-10.csv, part-2.csv  (lexicographic, not numeric)
    header, rows = ok("SELECT k, v FROM t", [f"t={SH / 'order' / 'part-*.csv'}"])
    assert rows == [["1", "one"], ["10", "ten"], ["2", "two"]]


def test_shards_of_mixed_formats_combine():
    header, rows = ok(
        "SELECT id, name FROM chunks ORDER BY id",
        [f"chunks={SH / 'mixed' / 'chunk-*'}"],
    )
    assert header == ["id", "name"]
    assert rows == [
        ["1", "ann"], ["2", "bob"], ["3", "cat"], ["4", "dan"],
        ["5", "eve"], ["6", "fay"], ["7", "gus"],
    ]


def test_mixed_format_shards_keep_lexicographic_order():
    header, rows = ok("SELECT name FROM chunks", [f"chunks={SH / 'mixed' / 'chunk-*'}"])
    assert [r[0] for r in rows] == ["ann", "bob", "cat", "dan", "eve", "fay", "gus"]


def test_mixed_format_shards_numeric_where():
    header, rows = ok(
        "SELECT name FROM chunks WHERE id > 3 ORDER BY id",
        [f"chunks={SH / 'mixed' / 'chunk-*'}"],
    )
    assert rows == [["dan"], ["eve"], ["fay"], ["gus"]]


def test_multiple_sharded_flags_join():
    sql = (
        "SELECT u.first_name, SUM(o.amount) AS total FROM orders AS o "
        "INNER JOIN users AS u ON o.user_id = u.id "
        "GROUP BY u.first_name ORDER BY total DESC"
    )
    header, rows = ok(sql, [USERS_SHARDS, f"orders={SH / 'orders' / 'o-*'}"])
    assert header == ["first_name", "total"]
    assert rows == [["Teodor", "12"], ["Rori", "10"]]


def test_multiple_sharded_flags_independent_tables():
    header, rows = ok(
        "SELECT COUNT(*) AS n FROM orders",
        [f"orders={SH / 'orders' / 'o-*'}", USERS_SHARDS],
    )
    assert rows == [["3"]]


def test_data_dir_tables_still_available_with_sharded():
    header, rows = ok("SELECT COUNT(*) AS n FROM pampas", [USERS_SHARDS])
    assert rows == [["30"]]


def test_glob_matching_nothing_does_not_affect_other_tables():
    header, rows = ok(
        "SELECT COUNT(*) AS n FROM pampas",
        [f"ghost={SH / 'nope' / 'shard-*.csv'}"],
    )
    assert rows == [["30"]]


def test_glob_matching_nothing_alongside_real_sharded_table():
    header, rows = ok(
        SPEC_SQL,
        [f"ghost={SH / 'shards' / 'zzz-*.csv'}", USERS_SHARDS],
    )
    assert rows[0] == ["4", "335.93", "Teodor"]
    assert len(rows) == 9


def test_shard_schema_mismatch_fails_cleanly():
    res = run("SELECT id FROM m", [f"m={SH / 'mismatch' / 'm-*.csv'}"])
    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode != 0, res.stdout


def test_sharded_without_flag_is_unknown_table():
    res = run("SELECT * FROM users")
    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode != 0, res.stdout
