"""Acceptance tests for checkpoint 3: --sharded <table>=<glob>.

All files matching the glob are concatenated (lexicographic order by path)
into a single table. Shards may mix supported formats as long as their
schemas align. A glob matching zero files yields an empty table with no
schema; queries not referencing it are unaffected.

Only the public CLI is used.
"""
import gzip
import json
import subprocess
import sys
from pathlib import Path

import pytest

from test_query_files import DATA, ROOT, SCRIPT, norm_rows, parse_markdown

HERE = Path(__file__).resolve().parent
USERS_CSV = DATA / "users.csv"
HEADER = "id,first_name,job,country,car,phone"


def run_sharded(sql, sharded, data=DATA, cwd=ROOT, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=60)


def q(sql, sharded, **kw):
    res = run_sharded(sql, sharded, **kw)
    assert res.returncode == 0, f"stderr:\n{res.stderr}\nstdout:\n{res.stdout}"
    return parse_markdown(res.stdout)


def users_lines():
    lines = USERS_CSV.read_text().splitlines()
    assert lines[0] == HEADER
    return lines[1:]


@pytest.fixture
def spec_shards(tmp_path):
    """Recreate the spec layout: shards split from users.csv plus a decoy."""
    d = tmp_path / "shards"
    d.mkdir()
    body = users_lines()
    # 4 shards, shard-0002 is empty (header only).
    n = len(body)
    a, b = body[: n // 3], body[n // 3 : 2 * n // 3]
    c = body[2 * n // 3 :]
    (d / "not_a_shard.csv").write_text(USERS_CSV.read_text())
    (d / "shard-0001.csv").write_text("\n".join([HEADER] + a) + "\n")
    (d / "shard-0002.csv").write_text(HEADER + "\n")
    (d / "shard-0003.csv").write_text("\n".join([HEADER] + b) + "\n")
    (d / "shard-0014.csv").write_text("\n".join([HEADER] + c) + "\n")
    return d


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)

SPEC_EXPECTED = [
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


@pytest.fixture
def pampas_dir(tmp_path):
    """--data dir containing only pampas.csv (no users table)."""
    d = tmp_path / "data"
    d.mkdir()
    (d / "pampas.csv").write_text((DATA / "payments" / "pampas.csv").read_text())
    return d


# ---------------------------------------------------------------- spec example


def test_spec_example(spec_shards, pampas_dir):
    header, rows = q(SPEC_SQL, [f"users={spec_shards}/shard-*.csv"], data=pampas_dir)
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == SPEC_EXPECTED


def test_sharded_row_count_excludes_non_matching_files(spec_shards, pampas_dir):
    header, rows = q(
        "SELECT COUNT(*) AS n FROM users", [f"users={spec_shards}/shard-*.csv"], data=pampas_dir
    )
    assert norm_rows(rows) == [(len(users_lines()),)]


def test_sharded_full_content_equals_original(spec_shards, pampas_dir):
    header, rows = q(
        "SELECT id, first_name FROM users ORDER BY id",
        [f"users={spec_shards}/shard-*.csv"],
        data=pampas_dir,
    )
    expected = sorted(
        (int(l.split(",")[0]), l.split(",")[1]) for l in users_lines()
    )
    assert norm_rows(rows) == [(round(float(i), 6), n) for i, n in expected]


# ---------------------------------------------------------------- ordering


def test_shards_concatenated_in_lexicographic_path_order(tmp_path, pampas_dir):
    d = tmp_path / "s"
    d.mkdir()
    # lexicographic: part-1 < part-10 < part-2
    (d / "part-2.csv").write_text("k,v\nc,3\n")
    (d / "part-10.csv").write_text("k,v\nb,2\n")
    (d / "part-1.csv").write_text("k,v\na,1\n")
    header, rows = q("SELECT k, v FROM t", [f"t={d}/part-*.csv"], data=pampas_dir)
    assert header == ["k", "v"]
    assert norm_rows(rows) == [("a", 1), ("b", 2), ("c", 3)]


def test_ordering_is_by_full_path(tmp_path, pampas_dir):
    d = tmp_path / "s"
    (d / "b").mkdir(parents=True)
    (d / "a").mkdir(parents=True)
    (d / "b" / "x.csv").write_text("k\nfrom_b\n")
    (d / "a" / "y.csv").write_text("k\nfrom_a\n")
    header, rows = q("SELECT k FROM t", [f"t={d}/*/*.csv"], data=pampas_dir)
    assert rows == [["from_a"], ["from_b"]]


# ---------------------------------------------------------------- mixed formats


def test_mixed_format_shards(tmp_path, pampas_dir):
    import pyarrow as pa
    import pyarrow.parquet as pq

    d = tmp_path / "parts"
    d.mkdir()
    (d / "chunk-01.csv").write_text("id,name\n1,Ann\n")
    pq.write_table(pa.table({"id": [2], "name": ["Bob"]}), d / "chunk-02.parquet")
    (d / "chunk-03.jsonl").write_text('{"id": 3, "name": "Cid"}\n')
    (d / "chunk-04.json").write_text(json.dumps({"id": [4], "name": ["Dan"]}))
    (d / "chunk-05.tsv").write_text("id\tname\n5\tEve\n")
    with open(d / "chunk-06.csv.gz", "wb") as f:
        f.write(gzip.compress(b"id,name\n6,Fay\n"))
    header, rows = q("SELECT id, name FROM people", [f"people={d}/chunk-*"], data=pampas_dir)
    assert header == ["id", "name"]
    assert norm_rows(rows) == [
        (1, "Ann"), (2, "Bob"), (3, "Cid"), (4, "Dan"), (5, "Eve"), (6, "Fay")
    ]


def test_mismatched_shard_schemas_is_error(tmp_path, pampas_dir):
    d = tmp_path / "parts"
    d.mkdir()
    (d / "chunk-01.csv").write_text("id,name\n1,Ann\n")
    (d / "chunk-02.csv").write_text("id,other\n2,Bob\n")
    res = run_sharded("SELECT * FROM people", [f"people={d}/chunk-*.csv"], data=pampas_dir)
    assert res.returncode != 0
    assert "unrecognized arguments" not in res.stderr


# ---------------------------------------------------------------- multiple / empty


def test_multiple_sharded_flags(tmp_path, pampas_dir):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "s1.csv").write_text("id,x\n1,p\n")
    (a / "s2.csv").write_text("id,x\n2,q\n")
    (b / "s1.jsonl").write_text('{"id": 1, "y": "r"}\n')
    (b / "s2.jsonl").write_text('{"id": 2, "y": "s"}\n')
    header, rows = q(
        "SELECT ta.id, ta.x, tb.y FROM ta INNER JOIN tb ON ta.id = tb.id ORDER BY ta.id",
        [f"ta={a}/s*.csv", f"tb={b}/s*.jsonl"],
        data=pampas_dir,
    )
    assert header == ["id", "x", "y"]
    assert norm_rows(rows) == [(1, "p", "r"), (2, "q", "s")]


def test_zero_match_glob_does_not_affect_other_tables(tmp_path, pampas_dir):
    header, rows = q(
        "SELECT COUNT(*) AS n FROM pampas",
        [f"ghost={tmp_path}/nothing-*.csv"],
        data=pampas_dir,
    )
    n = len((DATA / "payments" / "pampas.csv").read_text().strip().splitlines()) - 1
    assert norm_rows(rows) == [(n,)]


def test_zero_byte_shard_is_skipped(tmp_path, pampas_dir):
    d = tmp_path / "s"
    d.mkdir()
    (d / "shard-1.csv").write_text("k\na\n")
    (d / "shard-2.csv").write_text("")
    (d / "shard-3.csv").write_text("k\nb\n")
    header, rows = q("SELECT k FROM t", [f"t={d}/shard-*.csv"], data=pampas_dir)
    assert rows == [["a"], ["b"]]


def test_header_only_shard_contributes_no_rows(tmp_path, pampas_dir):
    d = tmp_path / "s"
    d.mkdir()
    (d / "shard-1.csv").write_text("k\na\n")
    (d / "shard-2.csv").write_text("k\n")
    header, rows = q("SELECT COUNT(*) AS n FROM t", [f"t={d}/shard-*.csv"], data=pampas_dir)
    assert norm_rows(rows) == [(1,)]


# ---------------------------------------------------------------- paths / misc


def test_relative_glob_resolved_from_cwd(tmp_path, pampas_dir):
    d = tmp_path / "rel" / "shards"
    d.mkdir(parents=True)
    (d / "shard-1.csv").write_text("k\na\n")
    (d / "shard-2.csv").write_text("k\nb\n")
    header, rows = q(
        "SELECT k FROM t", ["t=shards/shard-*.csv"], data=pampas_dir, cwd=tmp_path / "rel"
    )
    assert rows == [["a"], ["b"]]


def test_sharded_with_out_csv(tmp_path, pampas_dir):
    d = tmp_path / "s"
    d.mkdir()
    (d / "p1.csv").write_text("k,v\na,1\n")
    (d / "p2.csv").write_text("k,v\nb,2\n")
    out = tmp_path / "out.csv"
    res = run_sharded("SELECT k, v FROM t ORDER BY k", [f"t={d}/p*.csv"], data=pampas_dir, out=out)
    assert res.returncode == 0, res.stderr
    lines = out.read_text().strip().splitlines()
    assert lines[0] == "k,v"
    assert lines[1:] == ["a,1", "b,2"]


def test_without_sharded_flag_still_works():
    res = run_sharded("SELECT COUNT(*) AS n FROM users", [])
    assert res.returncode == 0, res.stderr
