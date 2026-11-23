"""Acceptance tests for checkpoint 3: --sharded <table>=<glob> (repeatable).

All files matching the glob are concatenated (lexicographic path order) into
one table. Shards may mix any supported format. A glob matching zero files
yields an empty table; queries over other tables are unaffected.
"""
import gzip
import json
import subprocess
import sys
from pathlib import Path

from test_query_files import (
    SCRIPT, DATA, TIMEOUT, parse_markdown, assert_ordered, assert_unordered,
)

USERS_CSV = (DATA / "users.csv").read_text()
PAMPAS_CSV = (DATA / "payments" / "pampas.csv").read_text()
USERS_HEADER = USERS_CSV.splitlines()[0]
USERS_ROWS = USERS_CSV.splitlines()[1:]


def run_sharded(sql, data, sharded=(), cwd=None, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    for s in sharded:
        cmd += ["--sharded", s]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=TIMEOUT,
        cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL,
    )


def ok_sharded(sql, data, sharded=(), cwd=None):
    res = run_sharded(sql, data, sharded, cwd=cwd)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def _csv(header, rows):
    return "\n".join([header] + list(rows)) + "\n"


def _pampas_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "pampas.csv").write_text(PAMPAS_CSV)
    return d


def _spec_shards(tmp_path):
    s = tmp_path / "shards"
    s.mkdir()
    (s / "not_a_shard.csv").write_text(USERS_CSV)
    (s / "shard-0001.csv").write_text(_csv(USERS_HEADER, USERS_ROWS[0:4]))
    (s / "shard-0002.csv").write_text(USERS_HEADER + "\n")
    (s / "shard-0003.csv").write_text(_csv(USERS_HEADER, USERS_ROWS[4:9]))
    (s / "shard-0014.csv").write_text(_csv(USERS_HEADER, USERS_ROWS[9:]))
    return s


SPEC_SQL = ("SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
            "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
            "ORDER BY spent desc")

SPEC_EXPECTED = [
    (4, 335.93, "Teodor"), (33, 108.96, "Osmond"), (3, 74.46, "Sheilah"),
    (19, 54.97, "Darryl"), (31, 53.47, "Othilia"), (2, 48.97, "Darin"),
    (5, 39.48, "Mirelle"), (32, 6.78, "Gaylene"), (1, 5.49, "Rori"),
]


# --------------------------------------------------------------------------
# Spec example
# --------------------------------------------------------------------------

def test_spec_example_join_with_sharded_users(tmp_path):
    d = _pampas_dir(tmp_path)
    s = _spec_shards(tmp_path)
    header, rows = ok_sharded(SPEC_SQL, d, [f"users={s}/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_EXPECTED)
    assert [r[1] for r in rows] == ["335.93", "108.96", "74.46", "54.97", "53.47",
                                    "48.97", "39.48", "6.78", "5.49"]


def test_non_matching_file_is_excluded_and_all_shards_included(tmp_path):
    d = _pampas_dir(tmp_path)
    s = _spec_shards(tmp_path)
    header, rows = ok_sharded("SELECT COUNT(*) AS n FROM users", d,
                              [f"users={s}/shard-*.csv"])
    assert header == ["n"]
    assert_ordered(rows, [(len(USERS_ROWS),)])


def test_relative_glob_resolved_from_cwd(tmp_path):
    d = _pampas_dir(tmp_path)
    _spec_shards(tmp_path)
    header, rows = ok_sharded(SPEC_SQL, "data", ["users=shards/shard-*.csv"], cwd=tmp_path)
    assert_ordered(rows, SPEC_EXPECTED)


# --------------------------------------------------------------------------
# Ordering
# --------------------------------------------------------------------------

def test_shards_concatenated_in_lexicographic_path_order(tmp_path):
    d = _pampas_dir(tmp_path)
    s = tmp_path / "s"
    s.mkdir()
    # Lexicographic: part-1 < part-10 < part-2 (not numeric order).
    (s / "part-2.csv").write_text("v\nc\n")
    (s / "part-10.csv").write_text("v\nb1\nb2\n")
    (s / "part-1.csv").write_text("v\na\n")
    header, rows = ok_sharded("SELECT v FROM t", d, [f"t={s}/part-*.csv"])
    assert header == ["v"]
    assert_ordered(rows, [("a",), ("b1",), ("b2",), ("c",)])


def test_lexicographic_order_across_directories(tmp_path):
    d = _pampas_dir(tmp_path)
    for sub, val in [("b", "2"), ("a", "1"), ("c", "3")]:
        p = tmp_path / "s" / sub
        p.mkdir(parents=True)
        (p / "x.csv").write_text(f"v\n{val}\n")
    _, rows = ok_sharded("SELECT v FROM t", d, [f"t={tmp_path}/s/*/x.csv"])
    assert_ordered(rows, [(1,), (2,), (3,)])


# --------------------------------------------------------------------------
# Mixed formats / compression
# --------------------------------------------------------------------------

def test_mixed_format_shards_csv_parquet_jsonl(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    d = _pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "chunk-01.csv").write_text("id,name\n1,alpha\n2,beta\n")
    pq.write_table(pa.table({"id": pa.array([3, 4], pa.int64()),
                             "name": ["gamma", "delta"]}),
                   str(s / "chunk-02.parquet"))
    (s / "chunk-03.jsonl").write_text(
        json.dumps({"id": 5, "name": "eps"}) + "\n" + json.dumps({"id": 6, "name": "zeta"}) + "\n")
    header, rows = ok_sharded("SELECT id, name FROM items", d, [f"items={s}/chunk-*"])
    assert header == ["id", "name"]
    assert_ordered(rows, [(1, "alpha"), (2, "beta"), (3, "gamma"),
                          (4, "delta"), (5, "eps"), (6, "zeta")])


def test_mixed_format_shards_numeric_aggregation(tmp_path):
    d = _pampas_dir(tmp_path)
    s = tmp_path / "parts"
    s.mkdir()
    (s / "a.csv").write_text("id,amt\n1,10\n2,20\n")
    (s / "b.json").write_text(json.dumps([{"id": 3, "amt": 30}]))
    (s / "c.tsv").write_text("id\tamt\n4\t40\n")
    _, rows = ok_sharded("SELECT SUM(amt) AS total, MAX(id) AS m FROM t", d,
                         [f"t={s}/*"])
    assert_ordered(rows, [(100, 4)])


def test_compressed_shards(tmp_path):
    d = _pampas_dir(tmp_path)
    s = tmp_path / "gz"
    s.mkdir()
    (s / "shard-1.csv.gz").write_bytes(gzip.compress(b"id,v\n1,x\n", mtime=0))
    (s / "shard-2.csv").write_text("id,v\n2,y\n")
    _, rows = ok_sharded("SELECT id, v FROM t", d, [f"t={s}/shard-*"])
    assert_ordered(rows, [(1, "x"), (2, "y")])


# --------------------------------------------------------------------------
# Multiple --sharded flags
# --------------------------------------------------------------------------

def test_multiple_sharded_flags(tmp_path):
    d = tmp_path / "empty_data"
    d.mkdir()
    pay = tmp_path / "pay"
    pay.mkdir()
    lines = PAMPAS_CSV.splitlines()
    (pay / "p-1.csv").write_text(_csv(lines[0], lines[1:15]))
    (pay / "p-2.csv").write_text(_csv(lines[0], lines[15:]))
    s = _spec_shards(tmp_path)
    sql = SPEC_SQL.replace("FROM pampas", "FROM payments")
    header, rows = ok_sharded(sql, d, [f"payments={pay}/p-*.csv",
                                       f"users={s}/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_EXPECTED)


def test_sharded_table_joined_with_data_dir_nested_table(tmp_path):
    d = tmp_path / "data"
    (d / "payments").mkdir(parents=True)
    (d / "payments" / "pampas.csv").write_text(PAMPAS_CSV)
    s = _spec_shards(tmp_path)
    sql = SPEC_SQL.replace("FROM pampas", "FROM payments.pampas")
    _, rows = ok_sharded(sql, d, [f"users={s}/shard-*.csv"])
    assert_ordered(rows, SPEC_EXPECTED)


# --------------------------------------------------------------------------
# Zero-match globs
# --------------------------------------------------------------------------

def test_zero_match_glob_does_not_affect_other_tables(tmp_path):
    d = _pampas_dir(tmp_path)
    s = _spec_shards(tmp_path)
    header, rows = ok_sharded(SPEC_SQL, d, [f"users={s}/shard-*.csv",
                                            f"ghost={tmp_path}/nope/none-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_EXPECTED)


def test_zero_match_glob_only_with_data_dir_query(tmp_path):
    d = _pampas_dir(tmp_path)
    header, rows = ok_sharded("SELECT COUNT(*) AS n FROM pampas", d,
                              [f"ghost={tmp_path}/missing-*.parquet"])
    assert header == ["n"]
    assert_ordered(rows, [(30,)])


# --------------------------------------------------------------------------
# Output options still work
# --------------------------------------------------------------------------

def test_sharded_with_out_csv(tmp_path):
    import csv
    d = _pampas_dir(tmp_path)
    s = _spec_shards(tmp_path)
    out = tmp_path / "out.csv"
    res = run_sharded(SPEC_SQL, d, [f"users={s}/shard-*.csv"], out=out)
    assert res.returncode == 0, res.stderr
    with out.open(newline="") as f:
        data = list(csv.reader(f))
    assert data[0] == ["id", "spent", "first_name"]
    assert_ordered(data[1:], SPEC_EXPECTED)


def test_shard_schema_mismatch_is_error(tmp_path):
    d = _pampas_dir(tmp_path)
    s = tmp_path / "bad"
    s.mkdir()
    (s / "a.csv").write_text("id,v\n1,x\n")
    (s / "b.csv").write_text("id,w,z\n2,y,q\n")
    assert run_sharded("SELECT id FROM t", d, [f"t={s}/*.csv"]).returncode != 0


def test_zero_byte_shard_is_treated_as_empty(tmp_path):
    d = _pampas_dir(tmp_path)
    s = _spec_shards(tmp_path)
    (s / "shard-0002.csv").write_bytes(b"")
    _, rows = ok_sharded(SPEC_SQL, d, [f"users={s}/shard-*.csv"])
    assert_ordered(rows, SPEC_EXPECTED)


def test_count_over_zero_match_table_is_zero(tmp_path):
    d = _pampas_dir(tmp_path)
    header, rows = ok_sharded("SELECT COUNT(*) AS n FROM ghost", d,
                              [f"ghost={tmp_path}/none-*.csv"])
    assert header == ["n"]
    assert_ordered(rows, [(0,)])
