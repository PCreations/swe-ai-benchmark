"""Checkpoint 3: --sharded <table>=<glob> merges matching files into one table."""
import subprocess
import sys

from conftest import HERE, ROOT, SCRIPT, norm_rows, parse_markdown, read_csv

DATA = HERE / "data_sharded"
SHARDS = DATA / "shards"
MIXED = HERE / "shards_mixed"
ORDER = HERE / "shards_order"
BAD = HERE / "shards_bad"


def run(sql, sharded=(), data=DATA, out=None, cwd=ROOT, timeout=30):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(cwd))


def ok(sql, sharded=(), **kw):
    res = run(sql, sharded, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


USERS = f"users={SHARDS}/shard-*.csv"

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
)


def test_spec_example():
    header, rows = ok(SPEC_SQL, [USERS])
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == [
        (4, 335.93, "Teodor"),
        (33, 108.96, "Osmond"),
        (3, 74.46, "Sheilah"),
        (19, 54.97, "Darryl"),
        (31, 53.47, "Othilia"),
        (2, 48.97, "Darin"),
        (5, 39.48, "Mirelle"),
        (32, 6.78, "Gaylene"),
        (1, 5.49, "Rori"),
    ]


def test_spec_example_relative_glob():
    # glob relative to the working directory
    header, rows = ok(SPEC_SQL, ["users=data_sharded/shards/shard-*.csv"],
                      data="data_sharded", cwd=HERE)
    assert header == ["id", "spent", "first_name"]
    assert len(rows) == 9
    assert rows[0][2] == "Teodor"


def test_shards_concatenated_without_non_matching_file():
    # not_a_shard.csv (duplicate of full table) must not be included
    _, rows = ok("SELECT COUNT(*) AS n, SUM(id) AS s FROM users", [USERS])
    assert norm_rows(rows) == [(17, 502)]


def test_shard_rows_in_lexicographic_path_order():
    _, rows = ok("SELECT id FROM users", [USERS])
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32", "33",
        "43", "44", "45", "46", "47", "48", "49", "50",
    ]


def test_lexicographic_not_numeric_order():
    _, rows = ok("SELECT label FROM parts", [f"parts={ORDER}/part-*.csv"])
    # part-10 < part-2 < part-9 lexicographically
    assert rows == [["ten"], ["two"], ["nine"]]


def test_lexicographic_order_limit_one():
    _, rows = ok("SELECT label FROM parts LIMIT 1", [f"parts={ORDER}/part-*.csv"])
    assert rows == [["ten"]]


def test_mixed_formats_in_one_sharded_table():
    header, rows = ok("SELECT id, name, score FROM t ORDER BY id", [f"t={MIXED}/chunk-*"])
    assert header == ["id", "name", "score"]
    assert norm_rows(rows) == [
        (1, "alpha", 10), (2, "beta", 20), (3, "gamma", 30),
        (4, "delta", 40), (5, "eps", 50), (6, "zeta", 60),
    ]


def test_mixed_formats_numeric_aggregate():
    _, rows = ok("SELECT SUM(score) AS s, MAX(id) AS m FROM t WHERE score > 15",
                 [f"t={MIXED}/chunk-*"])
    assert norm_rows(rows) == [(200, 6)]


def test_mixed_formats_natural_order():
    _, rows = ok("SELECT name FROM t", [f"t={MIXED}/chunk-*"])
    assert [r[0] for r in rows] == ["alpha", "beta", "gamma", "delta", "eps", "zeta"]


def test_multiple_sharded_flags():
    _, rows = ok(
        "SELECT u.first_name, t.name FROM users AS u INNER JOIN t ON u.id = t.id ORDER BY u.id",
        [USERS, f"t={MIXED}/chunk-*"],
    )
    assert rows == [
        ["Rori", "alpha"], ["Darin", "beta"], ["Sheilah", "gamma"],
        ["Teodor", "delta"], ["Mirelle", "eps"],
    ]


def test_multiple_sharded_flags_separately_queried():
    _, rows = ok("SELECT label FROM parts ORDER BY label",
                 [f"parts={ORDER}/part-*.csv", f"t={MIXED}/chunk-*"])
    assert rows == [["nine"], ["ten"], ["two"]]
    _, rows = ok("SELECT COUNT(*) AS n FROM t",
                 [f"parts={ORDER}/part-*.csv", f"t={MIXED}/chunk-*"])
    assert norm_rows(rows) == [(6,)]


def test_zero_match_glob_does_not_affect_other_tables():
    _, rows = ok("SELECT COUNT(*) AS n FROM pampas", [f"ghost={SHARDS}/nothing-*.csv"])
    assert norm_rows(rows) == [(30,)]


def test_zero_match_glob_alongside_real_shards():
    _, rows = ok("SELECT COUNT(*) AS n FROM users",
                 [f"ghost={SHARDS}/nothing-*.csv", USERS])
    assert norm_rows(rows) == [(17,)]


def test_sharded_schema_mismatch_is_error():
    # a matching-schema shard set over the same flag is accepted ...
    ok("SELECT a FROM good", [f"good={BAD}/s-1.csv"])
    # ... but shards with differing columns are rejected
    res = run("SELECT * FROM bad", [f"bad={BAD}/s-*.csv"])
    assert res.returncode != 0
    assert "| a" not in res.stdout


def test_sharded_with_out_file(tmp_path):
    out = tmp_path / "res.csv"
    ok("SELECT id, name FROM t WHERE id >= 5 ORDER BY id", [f"t={MIXED}/chunk-*"], out=out)
    h, r = read_csv(out)
    assert h == ["id", "name"]
    assert r == [["5", "eps"], ["6", "zeta"]]


def test_data_tables_still_work_with_sharded_flag():
    # directory-discovered tables are still available
    _, rows = ok("SELECT COUNT(*) AS n FROM shards.not_a_shard", [USERS])
    assert norm_rows(rows) == [(17,)]
