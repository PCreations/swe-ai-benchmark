"""Acceptance tests: --sharded <table>=<glob> merges matching files into one table."""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
SH = HERE / "data_sharded"
BASE = SH / "base"
TIMEOUT = 50


def run(sql, sharded=(), data=BASE, cwd=HERE, out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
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


def _cells(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_md(stdout):
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"
    header = _cells(lines[0])
    sep = _cells(lines[1])
    assert all(c and set(c) <= set("-:") for c in sep), f"bad separator:\n{stdout}"
    rows = [_cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"ragged row {r} vs {header}"
    return header, rows


def query(sql, **kw):
    res = run(sql, **kw)
    assert res.returncode == 0, (
        f"rc={res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


USERS_REL = "users=data_sharded/base/shards/shard-*.csv"
CHUNKS_REL = "chunks=data_sharded/chunks/chunk-*"

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)
SPEC_ROWS = [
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


def test_spec_example_sharded_join():
    header, rows = query(SPEC_SQL, sharded=[USERS_REL])
    assert header == ["id", "spent", "first_name"]
    assert rows == SPEC_ROWS


def test_absolute_glob_path():
    spec = f"users={BASE / 'shards'}/shard-*.csv"
    header, rows = query(SPEC_SQL, sharded=[spec], cwd=ROOT)
    assert header == ["id", "spent", "first_name"]
    assert rows == SPEC_ROWS


def test_glob_excludes_non_matching_files():
    # not_a_shard.csv (a full duplicate) must not be included -> 17 rows, unique ids
    header, rows = query(
        "SELECT COUNT(*) AS n, COUNT(DISTINCT id) AS d FROM users", sharded=[USERS_REL]
    )
    assert rows == [["17", "17"]]


def test_all_shard_rows_present_including_empty_shard():
    header, rows = query("SELECT id FROM users ORDER BY id", sharded=[USERS_REL])
    assert header == ["id"]
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32", "33",
        "43", "44", "45", "46", "47", "48", "49", "50",
    ]


def test_sharded_where_filter():
    header, rows = query(
        "SELECT first_name FROM users WHERE country = 'DE' ORDER BY first_name",
        sharded=[USERS_REL],
    )
    assert rows == [["Joice"], ["Willard"]]


def test_shards_concatenated_in_lexicographic_path_order():
    # part-10.csv < part-2.csv < part-9.csv lexicographically
    header, rows = query(
        "SELECT id, tag FROM t", sharded=["t=data_sharded/order/part-*.csv"]
    )
    assert header == ["id", "tag"]
    assert rows == [["3", "c"], ["4", "d"], ["1", "a"], ["2", "b"], ["5", "e"]]


def test_mixed_format_shards():
    header, rows = query(
        "SELECT id, name, score FROM chunks ORDER BY id", sharded=[CHUNKS_REL]
    )
    assert header == ["id", "name", "score"]
    assert rows == [
        ["1", "ann", "10"],
        ["2", "bob", "20"],
        ["3", "cat", "30"],
        ["4", "dan", "40"],
        ["5", "eve", "50"],
        ["6", "fay", "60"],
        ["7", "gus", "70"],
    ]


def test_mixed_format_shards_aggregate():
    header, rows = query(
        "SELECT COUNT(*) AS n, SUM(score) AS total FROM chunks", sharded=[CHUNKS_REL]
    )
    assert rows == [["7", "280"]]


def test_multiple_sharded_flags_join():
    header, rows = query(
        "SELECT c.id, c.name, u.first_name FROM chunks AS c "
        "INNER JOIN users AS u ON c.id = u.id ORDER BY c.id",
        sharded=[USERS_REL, CHUNKS_REL],
    )
    assert header == ["id", "name", "first_name"]
    assert rows == [
        ["1", "ann", "Rori"],
        ["2", "bob", "Darin"],
        ["3", "cat", "Sheilah"],
        ["4", "dan", "Teodor"],
        ["5", "eve", "Mirelle"],
    ]


def test_empty_glob_does_not_affect_other_tables():
    header, rows = query(
        "SELECT COUNT(*) AS n FROM pampas",
        sharded=["ghost=data_sharded/nothing/none-*.csv"],
    )
    assert rows == [["30"]]


def test_empty_glob_alongside_real_shards():
    header, rows = query(
        SPEC_SQL, sharded=["ghost=data_sharded/nothing-*.csv", USERS_REL]
    )
    assert rows == SPEC_ROWS


def test_mismatched_shard_schemas_is_error():
    res = run("SELECT a FROM t", sharded=["t=data_sharded/bad/p-*.csv"])
    assert res.returncode != 0


def test_without_sharded_flag_still_works():
    header, rows = query("SELECT COUNT(*) AS n FROM pampas")
    assert rows == [["30"]]


def test_sharded_with_out_csv(tmp_path):
    out = tmp_path / "res.csv"
    header, rows = query(SPEC_SQL, sharded=[USERS_REL], out=out)
    assert rows == SPEC_ROWS
    lines = out.read_text().splitlines()
    assert lines[0] == "id,spent,first_name"
    assert lines[1] == "4,335.93,Teodor"
    assert len(lines) == 10
