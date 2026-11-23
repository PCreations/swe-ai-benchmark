"""Acceptance tests for checkpoint 3: ``--sharded <table>=<glob>``.

All files matching the glob are concatenated (lexicographic order by path) into one
table. Shards may mix any supported format. A glob matching no files yields an empty
table that does not affect queries on other tables.

Only the public CLI is exercised.
"""
import json
import subprocess
import sys
from pathlib import Path

from test_formats import write_text
from test_query_files import DATA, ROOT, SCRIPT, TIMEOUT, assert_rows, parse_markdown

HEADER = "id,first_name,job,country,car,phone\n"
USERS_LINES = (DATA / "users.csv").read_text().splitlines(keepends=True)[1:]
PAMPAS = DATA / "payments" / "pampas.csv"


def run_sharded(sql, sharded, data, out=None, cwd=ROOT):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for spec in sharded:
        cmd += ["--sharded", spec]
    cmd += ["--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
    )


def sharded_ok(sql, sharded, data, **kw):
    res = run_sharded(sql, sharded, data, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def make_pampas_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "pampas.csv").write_bytes(PAMPAS.read_bytes())
    return d


def make_user_shards(tmp_path):
    """Spec-like layout: full-table decoy, header-only shard, uneven splits."""
    s = tmp_path / "shards"
    s.mkdir()
    lines = USERS_LINES
    (s / "not_a_shard.csv").write_text(HEADER + "".join(lines))
    (s / "shard-0001.csv").write_text(HEADER + "".join(lines[0:5]))   # ids 1..5
    (s / "shard-0002.csv").write_text(HEADER)                         # empty
    (s / "shard-0003.csv").write_text(HEADER + "".join(lines[5:8]))   # 19, 31, 32
    (s / "shard-0014.csv").write_text(HEADER + "".join(lines[8:]))    # 33, 43..50
    return s


# ---------------------------------------------------------------- spec example

def test_spec_example_join_with_sharded_users(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards(tmp_path)
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
        "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
    )
    header, rows = sharded_ok(sql, [f"users={shards}/shard-*.csv"], data)
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, [
        ["4", "335.93", "Teodor"], ["33", "108.96", "Osmond"], ["3", "74.46", "Sheilah"],
        ["19", "54.97", "Darryl"], ["31", "53.47", "Othilia"], ["2", "48.97", "Darin"],
        ["5", "39.48", "Mirelle"], ["32", "6.78", "Gaylene"], ["1", "5.49", "Rori"],
    ])


def test_non_matching_files_are_excluded(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards(tmp_path)
    header, rows = sharded_ok(
        "SELECT COUNT(*) AS n FROM users", [f"users={shards}/shard-*.csv"], data
    )
    assert header == ["n"]
    assert_rows(rows, [["17"]])


def test_sharded_rows_queryable_with_where(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards(tmp_path)
    header, rows = sharded_ok(
        "SELECT id, first_name FROM users WHERE country = 'DE' ORDER BY id",
        [f"users={shards}/shard-*.csv"], data,
    )
    assert header == ["id", "first_name"]
    assert_rows(rows, [["43", "Willard"], ["46", "Joice"]])


# ---------------------------------------------------------------- ordering

def test_shards_concatenated_in_lexicographic_path_order(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    # lexicographic: part-1 < part-10 < part-2
    (s / "part-2.csv").write_text("k,v\nc,3\n")
    (s / "part-10.csv").write_text("k,v\nb,2\n")
    (s / "part-1.csv").write_text("k,v\na,1\n")
    header, rows = sharded_ok("SELECT k, v FROM t", [f"t={s}/part-*.csv"], data)
    assert header == ["k", "v"]
    assert_rows(rows, [["a", "1"], ["b", "2"], ["c", "3"]])


def test_lexicographic_order_visible_with_limit(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "x-b.csv").write_text("k\nsecond\n")
    (s / "x-a.csv").write_text("k\nfirst\n")
    header, rows = sharded_ok("SELECT k FROM t LIMIT 1", [f"t={s}/x-*.csv"], data)
    assert header == ["k"]
    assert_rows(rows, [["first"]])


# ---------------------------------------------------------------- mixed formats

def test_mixed_format_shards_are_combined(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "chunk-01.csv").write_text("id,name\n1,ann\n2,bob\n")
    pq.write_table(
        pa.table({"id": pa.array([3, 4], pa.int64()), "name": ["cid", "dan"]}),
        str(s / "chunk-02.parquet"),
    )
    (s / "chunk-03.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in [{"id": 5, "name": "eve"}])
    )
    header, rows = sharded_ok(
        "SELECT id, name FROM people ORDER BY id", [f"people={s}/chunk-*"], data
    )
    assert header == ["id", "name"]
    assert_rows(rows, [["1", "ann"], ["2", "bob"], ["3", "cid"], ["4", "dan"], ["5", "eve"]])


def test_compressed_and_tsv_shards(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    write_text(s / "p-1.csv.gz", "id,name\n1,ann\n", "gz")
    write_text(s / "p-2.tsv.bz2", "id\tname\n2\tbob smith\n", "bz2")
    write_text(s / "p-3.json", json.dumps({"id": [3], "name": ["cid"]}))
    header, rows = sharded_ok(
        "SELECT id, name FROM people ORDER BY id", [f"people={s}/p-*"], data
    )
    assert header == ["id", "name"]
    assert_rows(rows, [["1", "ann"], ["2", "bob smith"], ["3", "cid"]])


def test_mismatched_shard_schemas_is_error(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "m-1.csv").write_text("id,name\n1,ann\n")
    (s / "m-2.csv").write_text("id,price\n2,9.5\n")
    res = run_sharded("SELECT * FROM t", [f"t={s}/m-*.csv"], data)
    assert res.returncode != 0


# ---------------------------------------------------------------- multiple flags / combos

def test_multiple_sharded_flags(tmp_path):
    data = make_pampas_dir(tmp_path)
    users = make_user_shards(tmp_path)
    t = tmp_path / "teams"
    t.mkdir()
    (t / "t-1.csv").write_text("team_id,lead_id\n1,1\n")
    (t / "t-2.csv").write_text("team_id,lead_id\n2,3\n3,99\n")
    header, rows = sharded_ok(
        "SELECT t.team_id, u.first_name FROM teams AS t INNER JOIN users AS u "
        "ON t.lead_id = u.id ORDER BY t.team_id",
        [f"users={users}/shard-*.csv", f"teams={t}/t-*.csv"], data,
    )
    assert header == ["team_id", "first_name"]
    assert_rows(rows, [["1", "Rori"], ["2", "Sheilah"]])


def test_sharded_table_with_out_file(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "a-1.csv").write_text("k,v\na,1\n")
    (s / "a-2.csv").write_text("k,v\nb,2\n")
    out = tmp_path / "out.csv"
    res = run_sharded("SELECT k, v FROM t ORDER BY k", [f"t={s}/a-*.csv"], data, out=out)
    assert res.returncode == 0, res.stderr
    lines = [l for l in out.read_text().splitlines() if l.strip()]
    assert lines == ["k,v", "a,1", "b,2"]


def test_relative_glob_resolved_from_working_directory(tmp_path):
    data = make_pampas_dir(tmp_path)
    s = tmp_path / "rel" / "parts"
    s.mkdir(parents=True)
    (s / "r-1.csv").write_text("k\none\n")
    (s / "r-2.csv").write_text("k\ntwo\n")
    header, rows = sharded_ok(
        "SELECT COUNT(*) AS n FROM t", ["t=rel/parts/r-*.csv"], data, cwd=tmp_path
    )
    assert_rows(rows, [["2"]])


# ---------------------------------------------------------------- empty glob

def test_glob_matching_nothing_does_not_affect_other_tables(tmp_path):
    data = make_pampas_dir(tmp_path)
    header, rows = sharded_ok(
        "SELECT COUNT(*) AS n FROM pampas",
        [f"ghost={tmp_path}/nothing-here/*.csv"], data,
    )
    assert header == ["n"]
    assert_rows(rows, [["30"]])


def test_empty_glob_alongside_real_sharded_table(tmp_path):
    data = make_pampas_dir(tmp_path)
    shards = make_user_shards(tmp_path)
    header, rows = sharded_ok(
        "SELECT first_name FROM users WHERE id = 33",
        [f"ghost={tmp_path}/none-*.csv", f"users={shards}/shard-*.csv"], data,
    )
    assert header == ["first_name"]
    assert_rows(rows, [["Osmond"]])


def test_without_sharded_flag_behavior_unchanged():
    header, rows = sharded_ok("SELECT COUNT(*) AS n FROM users", [], DATA)
    assert_rows(rows, [["17"]])
