"""QA round 1: a zero-byte shard file must be skipped (adds zero rows).

The checkpoint 3 spec example lists "shard-0002.csv (empty)" among the
matched shards and expects the full 9-row result. The checkpoint 1 rule that
a header-less file is invalid must not reject an empty (0-byte) shard.
"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
SH = HERE / "data_sharded"
TIMEOUT = 50

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
)

SPEC_STDOUT_ROWS = [
    ("4", "335.93", "Teodor"),
    ("33", "108.96", "Osmond"),
    ("3", "74.46", "Sheilah"),
    ("19", "54.97", "Darryl"),
    ("31", "53.47", "Othilia"),
    ("2", "48.97", "Darin"),
    ("5", "39.48", "Mirelle"),
    ("32", "6.78", "Gaylene"),
    ("1", "5.49", "Rori"),
]


def run(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(cwd),
        stdin=subprocess.DEVNULL,
    )


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"

    def cells(line):
        return [c.strip() for c in line.strip()[1:-1].split("|")]

    return cells(lines[0]), [tuple(cells(l)) for l in lines[2:]]


def norm(rows):
    out = []
    for r in rows:
        nr = []
        for c in r:
            try:
                nr.append(round(float(c), 6))
            except ValueError:
                nr.append(c)
        out.append(tuple(nr))
    return out


def ok(res):
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_md(res.stdout)


def make_small(tmp_path):
    data = tmp_path / "data"
    sh = data / "sh"
    sh.mkdir(parents=True)
    (data / "pampas.csv").write_text("id,price\n1,5.49\n2,8.99\n")
    (sh / "shard-0001.csv").write_text("id,first_name\n1,Rori\n")
    (sh / "shard-0002.csv").write_bytes(b"")
    (sh / "shard-0003.csv").write_text("id,first_name\n2,Darin\n")
    return data


SMALL_SQL = (
    "SELECT p.id, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id ORDER BY p.id"
)


def test_zero_byte_shard_is_skipped_basic(tmp_path):
    make_small(tmp_path)
    res = run(
        ["--data", "data", "--sharded", "users=data/sh/shard-*.csv", "--sql", SMALL_SQL],
        cwd=tmp_path,
    )
    header, rows = ok(res)
    assert header == ["id", "first_name"]
    assert norm(rows) == norm([("1", "Rori"), ("2", "Darin")])


def test_zero_byte_shard_count_rows(tmp_path):
    make_small(tmp_path)
    res = run(
        ["--data", "data", "--sharded", "users=data/sh/shard-*.csv",
         "--sql", "SELECT COUNT(*) AS n FROM users"],
        cwd=tmp_path,
    )
    header, rows = ok(res)
    assert header == ["n"]
    assert norm(rows) == norm([("2",)])


def test_zero_byte_shard_with_multiple_sharded_flags(tmp_path):
    data = make_small(tmp_path)
    od = data / "ord"
    od.mkdir()
    (od / "o-1.csv").write_text("oid,id,amount\n100,1,5\n")
    (od / "o-2.csv").write_bytes(b"")
    (od / "o-3.csv").write_text("oid,id,amount\n101,2,7\n102,1,3\n")
    res = run(
        ["--data", "data",
         "--sharded", "users=data/sh/shard-*.csv",
         "--sharded", "orders=data/ord/o-*.csv",
         "--sql",
         "SELECT u.first_name, SUM(o.amount) AS total FROM users AS u "
         "INNER JOIN orders AS o ON u.id = o.id GROUP BY u.first_name "
         "ORDER BY u.first_name"],
        cwd=tmp_path,
    )
    header, rows = ok(res)
    assert header == ["first_name", "total"]
    assert norm(rows) == norm([("Darin", "7"), ("Rori", "8")])


def test_spec_example_with_zero_byte_shard_0002(tmp_path):
    data = tmp_path / "data"
    shards = data / "shards"
    shards.mkdir(parents=True)
    shutil.copy(SH / "base" / "pampas.csv", data / "pampas.csv")
    for name in ("not_a_shard.csv", "shard-0001.csv", "shard-0003.csv", "shard-0014.csv"):
        shutil.copy(SH / "shards" / name, shards / name)
    (shards / "shard-0002.csv").write_bytes(b"")
    res = run(
        ["--data", "data", "--sharded", "users=data/shards/shard-*.csv", "--sql", SPEC_SQL],
        cwd=tmp_path,
    )
    header, rows = ok(res)
    assert header == ["id", "spent", "first_name"]
    assert norm(rows) == norm(SPEC_STDOUT_ROWS)
