"""QA round 1, checkpoint 3: a completely empty (zero-byte) shard file.

QA's scenarios ([basic], [multiple_sharded]) use the spec layout where
``shard-0002.csv`` is "empty". The delivered program rejected it with
"Table 'users' is invalid (shard-0002.csv): missing header". An empty shard
contributes no rows and must not break the sharded table.
"""
from test_query_files import assert_rows
from test_sharded import HEADER, USERS_LINES, make_pampas_dir, run_sharded, sharded_ok


def make_user_shards_zero_byte(tmp_path):
    s = tmp_path / "shards"
    s.mkdir()
    lines = USERS_LINES
    (s / "not_a_shard.csv").write_text(HEADER + "".join(lines))
    (s / "shard-0001.csv").write_text(HEADER + "".join(lines[0:5]))
    (s / "shard-0002.csv").write_bytes(b"")  # truly empty file
    (s / "shard-0003.csv").write_text(HEADER + "".join(lines[5:8]))
    (s / "shard-0014.csv").write_text(HEADER + "".join(lines[8:]))
    return s


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
)
SPEC_ROWS = [
    ["4", "335.93", "Teodor"], ["33", "108.96", "Osmond"], ["3", "74.46", "Sheilah"],
    ["19", "54.97", "Darryl"], ["31", "53.47", "Othilia"], ["2", "48.97", "Darin"],
    ["5", "39.48", "Mirelle"], ["32", "6.78", "Gaylene"], ["1", "5.49", "Rori"],
]


def test_spec_example_with_zero_byte_shard(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards_zero_byte(tmp_path)
    header, rows = sharded_ok(SPEC_SQL, [f"users={shards}/shard-*.csv"], data)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPEC_ROWS)


def test_zero_byte_shard_contributes_no_rows(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards_zero_byte(tmp_path)
    header, rows = sharded_ok(
        "SELECT COUNT(*) AS n FROM users", [f"users={shards}/shard-*.csv"], data
    )
    assert header == ["n"]
    assert_rows(rows, [["17"]])


def test_multiple_sharded_with_zero_byte_shard(tmp_path):
    data = make_pampas_dir(tmp_path)
    users = make_user_shards_zero_byte(tmp_path)
    t = tmp_path / "teams"
    t.mkdir()
    (t / "t-1.csv").write_text("team_id,lead_id\n1,1\n")
    (t / "t-2.csv").write_bytes(b"")
    (t / "t-3.csv").write_text("team_id,lead_id\n2,3\n3,99\n")
    header, rows = sharded_ok(
        "SELECT t.team_id, u.first_name FROM teams AS t INNER JOIN users AS u "
        "ON t.lead_id = u.id ORDER BY t.team_id",
        [f"users={users}/shard-*.csv", f"teams={t}/t-*.csv"], data,
    )
    assert header == ["team_id", "first_name"]
    assert_rows(rows, [["1", "Rori"], ["2", "Sheilah"]])


def test_first_shard_zero_byte(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "p-0.csv").write_bytes(b"")
    (s / "p-1.csv").write_text("k,v\na,1\n")
    (s / "p-2.csv").write_text("k,v\nb,2\n")
    header, rows = sharded_ok("SELECT k, v FROM t", [f"t={s}/p-*.csv"], data)
    assert header == ["k", "v"]
    assert_rows(rows, [["a", "1"], ["b", "2"]])


def test_zero_byte_shard_does_not_print_error(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards_zero_byte(tmp_path)
    res = run_sharded(SPEC_SQL, [f"users={shards}/shard-*.csv"], data)
    assert res.returncode == 0, res.stderr
    assert "Error" not in res.stdout and "Error" not in res.stderr
