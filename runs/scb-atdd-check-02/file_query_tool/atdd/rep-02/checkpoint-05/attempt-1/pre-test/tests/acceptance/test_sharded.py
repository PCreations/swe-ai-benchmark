"""Acceptance tests for checkpoint 3: --sharded <table>=<glob>.

All files matching the glob are concatenated (lexicographic order by path)
into a single table. Shards may mix any supported format. A glob matching no
files yields an empty table without schema that does not affect queries that
do not reference it.
"""
import gzip
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from test_query_files import SCRIPT, SPENT_DESC, assert_rows, parse_markdown

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
USERS_CSV = (DATA / "users.csv").read_text()
PAMPAS_CSV = (DATA / "payments" / "pampas.csv").read_text()
USER_HEADER = USERS_CSV.splitlines()[0]
USER_LINES = USERS_CSV.splitlines()[1:]


def run_sharded(sql, data, sharded=(), cwd=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    for s in sharded:
        cmd += ["--sharded", s]
    return subprocess.run(
        cmd, cwd=str(cwd or HERE.parent.parent), capture_output=True, text=True,
        timeout=60, env={**os.environ, "PYTHONHASHSEED": "0"},
    )


def q(sql, data, sharded=(), cwd=None):
    res = run_sharded(sql, data, sharded, cwd)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )
    return parse_markdown(res.stdout)


def csv_text(lines):
    return USER_HEADER + "\n" + "".join(l + "\n" for l in lines)


def make_spec_layout(root):
    """data/pampas.csv + data/shards/{not_a_shard,shard-000N}.csv"""
    data = root / "data"
    shards = data / "shards"
    shards.mkdir(parents=True)
    (data / "pampas.csv").write_text(PAMPAS_CSV)
    (shards / "not_a_shard.csv").write_text(USERS_CSV)
    (shards / "shard-0001.csv").write_text(csv_text(USER_LINES[:4]))
    (shards / "shard-0002.csv").write_text(USER_HEADER + "\n")
    (shards / "shard-0003.csv").write_text(csv_text(USER_LINES[4:10]))
    (shards / "shard-0014.csv").write_text(csv_text(USER_LINES[10:]))
    return data, shards


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)


# --------------------------------------------------------------------------- spec example
def test_spec_example_relative_glob(tmp_path):
    make_spec_layout(tmp_path)
    header, rows = q(
        SPEC_SQL, "data", ["users=data/shards/shard-*.csv"], cwd=tmp_path
    )
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT_DESC)


def test_spec_example_absolute_glob(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    header, rows = q(SPEC_SQL, data, [f"users={shards}/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT_DESC)


def test_non_matching_file_excluded_and_all_shards_counted(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    header, rows = q(
        "SELECT COUNT(*) AS n FROM users", data, [f"users={shards}/shard-*.csv"]
    )
    assert_rows(rows, [[len(USER_LINES)]])


# --------------------------------------------------------------------------- ordering
def test_shards_concatenated_in_lexicographic_path_order(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    sd = tmp_path / "s"
    sd.mkdir()
    # lexicographic: shard-1 < shard-10 < shard-2
    (sd / "shard-2.csv").write_text("k,v\nc,3\n")
    (sd / "shard-10.csv").write_text("k,v\nb,2\n")
    (sd / "shard-1.csv").write_text("k,v\na,1\nz,9\n")
    header, rows = q("SELECT k, v FROM t", data, [f"t={sd}/shard-*.csv"])
    assert header == ["k", "v"]
    assert_rows(rows, [["a", 1], ["z", 9], ["b", 2], ["c", 3]])


# --------------------------------------------------------------------------- formats
def test_mixed_format_shards_combined(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "chunk-01.csv").write_text("id,name\n1,a\n2,b\n")
    (parts / "chunk-02.jsonl").write_text(
        json.dumps({"id": 3, "name": "c"}) + "\n" + json.dumps({"id": 4, "name": "d"}) + "\n"
    )
    (parts / "chunk-03.tsv").write_text("id\tname\n5\te\n")
    (parts / "chunk-04.json").write_text(json.dumps({"id": [6], "name": ["f"]}))
    (parts / "chunk-05.csv.gz").write_bytes(gzip.compress(b"id,name\n7,g\n", mtime=0))
    header, rows = q("SELECT id, name FROM t", data, [f"t={parts}/chunk-*"])
    assert header == ["id", "name"]
    assert_rows(
        rows,
        [[1, "a"], [2, "b"], [3, "c"], [4, "d"], [5, "e"], [6, "f"], [7, "g"]],
    )


def test_parquet_shards(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    parts = tmp_path / "parts"
    parts.mkdir()
    src = HERE / "formats" / "sales" / "items.parquet"
    shutil.copy(src, parts / "p-1.parquet")
    shutil.copy(src, parts / "p-2.parquet")
    header, rows = q(
        "SELECT COUNT(*) AS n, SUM(price) AS p FROM items", data,
        [f"items={parts}/p-*.parquet"],
    )
    assert_rows(rows, [[6, 27.5]])


def test_mismatched_shard_schemas_is_error(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    parts = tmp_path / "parts"
    parts.mkdir()
    (parts / "a-1.csv").write_text("id,name\n1,a\n")
    (parts / "a-2.csv").write_text("id,other\n2,b\n")
    # sanity: the flag itself is accepted when shards agree
    (parts / "ok-1.csv").write_text("id,name\n1,a\n")
    q("SELECT * FROM ok", data, [f"ok={parts}/ok-*.csv"])
    res = run_sharded("SELECT * FROM t", data, [f"t={parts}/a-*.csv"])
    assert res.returncode != 0
    assert "Traceback" not in res.stderr
    assert "unrecognized arguments" not in res.stderr


# --------------------------------------------------------------------------- multiple flags
def test_multiple_sharded_flags(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    us = tmp_path / "u"
    us.mkdir()
    ps = tmp_path / "p"
    ps.mkdir()
    (us / "u-1.csv").write_text(csv_text(USER_LINES[:9]))
    (us / "u-2.csv").write_text(csv_text(USER_LINES[9:]))
    pl = PAMPAS_CSV.splitlines()
    (ps / "p-1.csv").write_text("\n".join(pl[:15]) + "\n")
    (ps / "p-2.csv").write_text(pl[0] + "\n" + "\n".join(pl[15:]) + "\n")
    header, rows = q(
        SPEC_SQL, data, [f"users={us}/u-*.csv", f"pampas={ps}/p-*.csv"]
    )
    assert header == ["id", "spent", "first_name"]
    assert_rows(rows, SPENT_DESC)


def test_sharded_table_joins_with_data_dir_subdirectory_table(tmp_path):
    data = tmp_path / "data"
    (data / "payments").mkdir(parents=True)
    (data / "payments" / "pampas.csv").write_text(PAMPAS_CSV)
    sd = tmp_path / "s"
    sd.mkdir()
    (sd / "shard-a.csv").write_text(csv_text(USER_LINES[:5]))
    (sd / "shard-b.csv").write_text(csv_text(USER_LINES[5:]))
    header, rows = q(
        "SELECT p.id, sum(p.price) as spent, u.first_name FROM payments.pampas as p "
        "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
        "ORDER BY spent desc",
        data, [f"users={sd}/shard-*.csv"],
    )
    assert_rows(rows, SPENT_DESC)


# --------------------------------------------------------------------------- empty glob
def test_glob_matching_nothing_does_not_affect_other_tables(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "pampas.csv").write_text(PAMPAS_CSV)
    header, rows = q(
        "SELECT COUNT(*) AS n FROM pampas", data,
        [f"ghost={tmp_path}/nothing/here-*.csv"],
    )
    assert header == ["n"]
    assert_rows(rows, [[30]])


def test_without_sharded_flag_previous_behaviour_unchanged():
    header, rows = q("SELECT COUNT(*) AS n FROM users", DATA)
    assert_rows(rows, [[len(USER_LINES)]])
