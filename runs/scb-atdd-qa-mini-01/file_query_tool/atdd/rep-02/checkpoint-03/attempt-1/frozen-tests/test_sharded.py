"""Checkpoint 3: --sharded <table>=<glob> merges all files matching the glob
(in lexicographic path order) into a single table. The flag may be repeated,
shards may mix any supported format, and a glob matching nothing yields an
empty table that does not affect queries over other tables.
"""
import gzip
import json
import shutil
import subprocess
import sys
from pathlib import Path

from conftest import DATA, ROOT, SCRIPT, norm_rows, parse_markdown, read_csv

FMT = Path(__file__).resolve().parent / "data_formats"
SPLIT = FMT / "split"  # users.csv (ids 1..32) + users.parquet (ids 33..50)

USERS_CSV = DATA / "users.csv"
PAMPAS_CSV = DATA / "payments" / "pampas.csv"


def run_cli(data, sql, sharded=(), out=None, cwd=ROOT, timeout=30):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout
    )


def ok(data, sql, sharded=(), **kw):
    res = run_cli(data, sql, sharded, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def users_lines():
    lines = USERS_CSV.read_text(encoding="utf-8").splitlines()
    return lines[0], lines[1:]


def write_users_shards(shard_dir):
    """Split data/users.csv into shards like the spec example."""
    header, body = users_lines()
    shard_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(USERS_CSV, shard_dir / "not_a_shard.csv")
    (shard_dir / "shard-0001.csv").write_text("\n".join([header] + body[:4]) + "\n")
    (shard_dir / "shard-0002.csv").write_text(header + "\n")
    (shard_dir / "shard-0003.csv").write_text("\n".join([header] + body[4:8]) + "\n")
    (shard_dir / "shard-0014.csv").write_text("\n".join([header] + body[8:]) + "\n")


def empty_data(tmp_path):
    d = tmp_path / "emptydata"
    d.mkdir()
    return d


SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)
SPEC_EXPECTED = [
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


# ------------------------------------------------------------ spec example

def test_spec_example_relative_glob(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(PAMPAS_CSV, data / "pampas.csv")
    write_users_shards(data / "shards")
    header, rows = ok(
        "data", SPEC_SQL, ["users=data/shards/shard-*.csv"], cwd=tmp_path
    )
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(SPEC_EXPECTED)


def test_spec_example_absolute_glob(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(PAMPAS_CSV, data / "pampas.csv")
    write_users_shards(tmp_path / "shards")
    header, rows = ok(data, SPEC_SQL, [f"users={tmp_path}/shards/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(SPEC_EXPECTED)


def test_non_matching_file_excluded_and_rows_not_duplicated(tmp_path):
    write_users_shards(tmp_path / "shards")
    header, rows = ok(
        empty_data(tmp_path),
        "SELECT COUNT(*) AS n FROM users",
        [f"users={tmp_path}/shards/shard-*.csv"],
    )
    assert header == ["n"]
    assert rows == [["17"]]


def test_sharded_rows_equal_original_table(tmp_path):
    write_users_shards(tmp_path / "shards")
    header, rows = ok(
        empty_data(tmp_path),
        "SELECT * FROM users ORDER BY id",
        [f"users={tmp_path}/shards/shard-*.csv"],
    )
    exp_header, exp_rows = read_csv(USERS_CSV)
    assert header == exp_header
    exp = [[c if c != "" else "NULL" for c in r] for r in exp_rows]
    got = [[c if c != "" else "NULL" for c in r] for r in rows]
    assert norm_rows(got) == norm_rows(exp)


# ------------------------------------------------------------ ordering

def test_shards_concatenated_in_lexicographic_order(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    # lexicographic: part-1 < part-10 < part-2 (not numeric order)
    (d / "part-2.csv").write_text("k,v\nc,3\n")
    (d / "part-10.csv").write_text("k,v\nb,2\nb2,22\n")
    (d / "part-1.csv").write_text("k,v\na,1\n")
    header, rows = ok(
        empty_data(tmp_path), "SELECT k, v FROM t", [f"t={d}/part-*.csv"]
    )
    assert header == ["k", "v"]
    assert [r[0] for r in rows] == ["a", "b", "b2", "c"]


def test_ordering_by_full_path_across_directories(tmp_path):
    for sub, val in [("b", "2"), ("a", "1"), ("c", "3")]:
        p = tmp_path / "shards" / sub
        p.mkdir(parents=True)
        (p / "x.csv").write_text(f"v\n{val}\n")
    header, rows = ok(
        empty_data(tmp_path), "SELECT v FROM t", [f"t={tmp_path}/shards/*/x.csv"]
    )
    assert [r[0] for r in rows] == ["1", "2", "3"]


# ------------------------------------------------------------ mixed formats

def test_mixed_format_shards(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    (d / "chunk-01.csv").write_text("id,name\n1,Ana\n2,Ben\n")
    (d / "chunk-02.jsonl").write_text(
        json.dumps({"id": 3, "name": "Caro"}) + "\n"
        + json.dumps({"id": 4, "name": "Dan"}) + "\n"
    )
    (d / "chunk-03.tsv").write_text("id\tname\n5\tEve\n")
    header, rows = ok(
        empty_data(tmp_path), "SELECT id, name FROM people", [f"people={d}/chunk-*"]
    )
    assert header == ["id", "name"]
    assert norm_rows(rows) == norm_rows(
        [["1", "Ana"], ["2", "Ben"], ["3", "Caro"], ["4", "Dan"], ["5", "Eve"]]
    )


def test_csv_and_parquet_shards(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    shutil.copy(SPLIT / "users.csv", d / "chunk-01.csv")
    shutil.copy(SPLIT / "users.parquet", d / "chunk-02.parquet")
    header, rows = ok(
        empty_data(tmp_path), "SELECT id FROM users ORDER BY id", [f"users={d}/chunk-*"]
    )
    assert header == ["id"]
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32",
        "33", "43", "44", "45", "46", "47", "48", "49", "50",
    ]


def test_compressed_shards(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    (d / "s-1.csv.gz").write_bytes(gzip.compress(b"a,b\n1,x\n", mtime=0))
    (d / "s-2.csv").write_text("a,b\n2,y\n")
    header, rows = ok(
        empty_data(tmp_path), "SELECT a, b FROM t ORDER BY a", [f"t={d}/s-*"]
    )
    assert norm_rows(rows) == norm_rows([["1", "x"], ["2", "y"]])


def test_mismatched_shard_schemas_rejected(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    (d / "s-1.csv").write_text("a,b\n1,x\n")
    (d / "s-2.csv").write_text("a,c\n2,y\n")
    data = empty_data(tmp_path)
    # control: each shard on its own is a valid table
    good = ok(data, "SELECT a FROM t", [f"t={d}/s-1.csv"])
    assert good[1] == [["1"]]
    res = run_cli(data, "SELECT a FROM t", [f"t={d}/s-*.csv"])
    assert res.returncode != 0, f"expected failure, got:\n{res.stdout}"


# ------------------------------------------------------------ multiple flags

def test_multiple_sharded_flags_join(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "1.csv").write_text("id,name\n1,Ana\n")
    (a / "2.csv").write_text("id,name\n2,Ben\n")
    (b / "1.jsonl").write_text('{"pid": 1, "amt": 10}\n{"pid": 2, "amt": 5}\n')
    (b / "2.jsonl").write_text('{"pid": 1, "amt": 7}\n')
    header, rows = ok(
        empty_data(tmp_path),
        "SELECT p.name, SUM(o.amt) AS total FROM people AS p "
        "INNER JOIN orders AS o ON p.id = o.pid GROUP BY p.name ORDER BY p.name",
        [f"people={a}/*.csv", f"orders={b}/*.jsonl"],
    )
    assert header == ["name", "total"]
    assert norm_rows(rows) == norm_rows([["Ana", "17"], ["Ben", "5"]])


def test_sharded_table_joins_with_data_dir_table(tmp_path):
    write_users_shards(tmp_path / "shards")
    header, rows = ok(
        DATA,
        "SELECT p.id, sum(p.price) as spent, u.first_name FROM payments.pampas as p "
        "INNER JOIN shusers as u on p.id = u.id GROUP BY p.id, u.first_name "
        "ORDER BY spent desc",
        [f"shusers={tmp_path}/shards/shard-*.csv"],
    )
    assert norm_rows(rows) == norm_rows(SPEC_EXPECTED)


def test_data_dir_tables_still_available(tmp_path):
    write_users_shards(tmp_path / "shards")
    header, rows = ok(
        DATA,
        "SELECT COUNT(*) AS n FROM payments.pampas",
        [f"shusers={tmp_path}/shards/shard-*.csv"],
    )
    assert rows == [["30"]]


# ------------------------------------------------------------ empty glob

def test_empty_glob_does_not_affect_other_tables(tmp_path):
    header, rows = ok(
        DATA,
        "SELECT id, first_name FROM users WHERE id < 3 ORDER BY id",
        [f"ghost={tmp_path}/nothing/shard-*.csv"],
    )
    assert header == ["id", "first_name"]
    assert rows == [["1", "Rori"], ["2", "Darin"]]


def test_empty_glob_alongside_nonempty_sharded(tmp_path):
    d = tmp_path / "parts"
    d.mkdir()
    (d / "s-1.csv").write_text("a\n1\n")
    (d / "s-2.csv").write_text("a\n2\n")
    header, rows = ok(
        empty_data(tmp_path),
        "SELECT a FROM t ORDER BY a",
        [f"ghost={tmp_path}/none-*.csv", f"t={d}/s-*.csv"],
    )
    assert rows == [["1"], ["2"]]


# ------------------------------------------------------------ out

def test_sharded_with_out_csv(tmp_path):
    write_users_shards(tmp_path / "shards")
    out = tmp_path / "out" / "res.csv"
    ok(
        empty_data(tmp_path),
        "SELECT id, first_name FROM users WHERE id >= 46 ORDER BY id",
        [f"users={tmp_path}/shards/shard-*.csv"],
        out=out,
    )
    header, rows = read_csv(out)
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == norm_rows(
        [["46", "Joice"], ["47", "Wilden"], ["48", "Irita"], ["49", "Juanita"], ["50", "Olivia"]]
    )
