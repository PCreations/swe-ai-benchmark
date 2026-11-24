"""QA round 1 (checkpoint 3): a zero-byte shard file must be treated as an
empty shard (no rows, no schema) instead of aborting with "has no header".

The spec example lists ``shard-0002.csv (empty)``; QA's fixture uses a truly
empty (0-byte) file, which the current code rejects.
"""
import subprocess
import sys

from conftest import HERE, ROOT, SCRIPT, norm_rows, parse_markdown

DATA = HERE / "data_sharded_empty"          # shards live inside the data dir
SHARDS = DATA / "shards"                    # shard-0002.csv is 0 bytes
PAMPAS_SHARDS = DATA / "pampas_shards"      # p-02.csv is 0 bytes
ONLY_PAMPAS = HERE / "data_only_pampas"     # data dir without any shard files

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
)
SPEC_ROWS = [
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


def run(sql, sharded, data):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30, cwd=str(ROOT))


def ok(sql, sharded, data=DATA):
    res = run(sql, sharded, data)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def test_basic_spec_example_with_zero_byte_shard():
    header, rows = ok(SPEC_SQL, [f"users={SHARDS}/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == SPEC_ROWS


def test_zero_byte_shard_with_shards_outside_data_dir():
    header, rows = ok(SPEC_SQL, [f"users={SHARDS}/shard-*.csv"], data=ONLY_PAMPAS)
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == SPEC_ROWS


def test_zero_byte_shard_contributes_no_rows():
    _, rows = ok("SELECT COUNT(*) AS n, SUM(id) AS s FROM users",
                 [f"users={SHARDS}/shard-*.csv"], data=ONLY_PAMPAS)
    assert norm_rows(rows) == [(17, 502)]


def test_multiple_sharded_with_zero_byte_shards():
    header, rows = ok(SPEC_SQL, [
        f"users={SHARDS}/shard-*.csv",
        f"pampas={PAMPAS_SHARDS}/p-*.csv",
    ], data=ONLY_PAMPAS)
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == SPEC_ROWS


def test_multiple_sharded_with_zero_byte_shards_inside_data_dir():
    _, rows = ok("SELECT COUNT(*) AS n FROM pampas", [
        f"users={SHARDS}/shard-*.csv",
        f"pampas={PAMPAS_SHARDS}/p-*.csv",
    ])
    assert norm_rows(rows) == [(30,)]
