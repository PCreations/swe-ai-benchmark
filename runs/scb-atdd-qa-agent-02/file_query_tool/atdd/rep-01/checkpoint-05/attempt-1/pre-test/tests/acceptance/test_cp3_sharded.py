"""Acceptance tests for checkpoint 3: --sharded <table>=<glob>.

All files matching the glob are concatenated (lexicographic path order) into
one table. Shards may mix any supported format. The flag can be repeated.
A glob matching zero files yields an empty, schema-less table that does not
affect queries over other tables.

Only the public CLI is exercised.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
SH = HERE / "data_sharded"
BASE = SH / "base"
TIMEOUT = 50


def run(sql, sharded=(), data=BASE, out=None, cwd=ROOT):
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


def parse_md(stdout):
    lines = [l.strip() for l in stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, f"no markdown table in output:\n{stdout}"

    def cells(line):
        s = line.strip()
        assert s.startswith("|") and s.endswith("|"), f"bad row: {line!r}"
        return [c.strip() for c in s[1:-1].split("|")]

    header = cells(lines[0])
    sep = cells(lines[1])
    assert len(sep) == len(header)
    for c in sep:
        assert c and set(c) <= set("-:"), f"bad separator row: {lines[1]!r}"
    rows = [cells(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(v):
    v = str(v).strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return round(f, 6)


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query(sql, sharded=(), **kw):
    res = run(sql, sharded=sharded, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


def assert_ordered(rows, expected):
    assert norm_rows(rows) == norm_rows(expected)


def assert_unordered(rows, expected):
    assert sorted(norm_rows(rows), key=repr) == sorted(norm_rows(expected), key=repr)


USERS = f"users={SH}/shards/shard-*.csv"

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
)

SPEC_ROWS = [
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


# ---------------------------------------------------------------- spec example

def test_spec_example_join_with_sharded_users():
    header, rows = query(SPEC_SQL, sharded=[USERS])
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_ROWS)


def test_spec_example_relative_glob_from_cwd():
    rel = "tests/acceptance/data_sharded/shards/shard-*.csv"
    header, rows = query(SPEC_SQL, sharded=[f"users={rel}"], cwd=ROOT)
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_ROWS)


# ---------------------------------------------------------------- glob semantics

def test_glob_excludes_non_matching_file_and_empty_shard_ok():
    # not_a_shard.csv duplicates all 17 rows; it must not be included.
    header, rows = query("SELECT COUNT(*) AS n FROM users", sharded=[USERS])
    assert header == ["n"]
    assert_ordered(rows, [("17",)])


def test_no_duplicate_ids_across_shards():
    header, rows = query(
        "SELECT id, COUNT(*) AS c FROM users GROUP BY id HAVING COUNT(*) > 1",
        sharded=[USERS],
    )
    assert rows == []


def test_rows_from_every_shard_present():
    header, rows = query(
        "SELECT id, first_name FROM users WHERE id IN (1, 33, 50) ORDER BY id",
        sharded=[USERS],
    )
    assert_ordered(rows, [("1", "Rori"), ("33", "Osmond"), ("50", "Olivia")])


def test_unordered_select_follows_shard_order():
    header, rows = query("SELECT id FROM users", sharded=[USERS])
    assert [r[0] for r in rows] == [
        "1", "2", "3", "4", "5", "19", "31", "32", "33", "43", "44",
        "45", "46", "47", "48", "49", "50",
    ]


def test_select_star_columns_from_shards():
    header, rows = query("SELECT * FROM users WHERE id = 1", sharded=[USERS])
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert_ordered(rows, [("1", "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat")])


def test_lexicographic_path_order_concatenation():
    # part-01 < part-10 < part-9 lexicographically
    header, rows = query("SELECT seq, tag FROM t", sharded=[f"t={SH}/order/part-*.csv"])
    assert header == ["seq", "tag"]
    assert_ordered(rows, [("1", "one"), ("10", "ten"), ("9", "nine")])


def test_lexicographic_order_with_limit():
    header, rows = query("SELECT tag FROM t LIMIT 2", sharded=[f"t={SH}/order/part-*.csv"])
    assert_ordered(rows, [("one",), ("ten",)])


# ---------------------------------------------------------------- mixed formats

def test_mixed_format_shards_combined_in_order():
    header, rows = query("SELECT k, name, score FROM mix", sharded=[f"mix={SH}/mixed/chunk-*"])
    assert header == ["k", "name", "score"]
    assert_ordered(
        rows,
        [
            ("1", "alpha", "10"),
            ("2", "beta", "20"),
            ("3", "gamma", "30"),
            ("4", "delta", "40"),
            ("5", "eps", "50"),
            ("6", "zeta", "60"),
        ],
    )


def test_mixed_format_shards_numeric_aggregate():
    header, rows = query(
        "SELECT COUNT(*) AS n, SUM(score) AS s FROM mix WHERE score > 15",
        sharded=[f"mix={SH}/mixed/chunk-*"],
    )
    assert header == ["n", "s"]
    assert_ordered(rows, [("5", "200")])


# ---------------------------------------------------------------- multiple flags

def test_multiple_sharded_flags_join():
    header, rows = query(
        "SELECT m.name, SUM(o.amount) AS total FROM mix AS m "
        "INNER JOIN orders AS o ON m.k = o.k GROUP BY m.name ORDER BY m.name",
        sharded=[f"mix={SH}/mixed/chunk-*", f"orders={SH}/orders/o-*.csv"],
    )
    assert header == ["name", "total"]
    assert_ordered(rows, [("alpha", "5"), ("gamma", "8"), ("zeta", "2")])


def test_multiple_sharded_flags_with_data_table():
    header, rows = query(
        "SELECT COUNT(*) AS n FROM orders",
        sharded=[USERS, f"orders={SH}/orders/o-*.csv"],
    )
    assert_ordered(rows, [("4",)])
    header, rows = query(SPEC_SQL, sharded=[USERS, f"orders={SH}/orders/o-*.csv"])
    assert_ordered(rows, SPEC_ROWS)


# ---------------------------------------------------------------- zero matches

def test_zero_match_glob_does_not_affect_other_tables():
    header, rows = query(
        SPEC_SQL,
        sharded=[USERS, f"ghost={SH}/nonexistent/shard-*.csv"],
    )
    assert header == ["id", "spent", "first_name"]
    assert_ordered(rows, SPEC_ROWS)


def test_zero_match_glob_only_data_tables_queried():
    header, rows = query(
        "SELECT COUNT(*) AS n FROM pampas",
        sharded=[f"ghost={SH}/shards/nomatch-*.csv"],
    )
    assert_ordered(rows, [("30",)])


# ---------------------------------------------------------------- errors / out

def test_mismatched_shard_schemas_is_error():
    # The flag itself must be accepted; the failure must come from the schemas.
    ok = run("SELECT COUNT(*) AS n FROM t", sharded=[f"t={SH}/order/part-*.csv"])
    assert ok.returncode == 0, ok.stderr
    res = run("SELECT * FROM mm", sharded=[f"mm={SH}/mismatch/m-*.csv"])
    assert res.returncode != 0
    assert "unrecognized arguments" not in res.stderr


def test_sharded_with_out_csv(tmp_path):
    out = tmp_path / "res.csv"
    res = run("SELECT seq, tag FROM t", sharded=[f"t={SH}/order/part-*.csv"], out=out)
    assert res.returncode == 0, res.stderr
    lines = out.read_text().splitlines()
    assert lines[0].split(",") == ["seq", "tag"]
    assert [l.split(",") for l in lines[1:]] == [["1", "one"], ["10", "ten"], ["9", "nine"]]


def test_zero_match_glob_table_counts_zero_rows():
    header, rows = query(
        "SELECT COUNT(*) AS n FROM ghost",
        sharded=[f"ghost={SH}/nonexistent/shard-*.csv"],
    )
    assert header == ["n"]
    assert_ordered(rows, [("0",)])


def test_malformed_sharded_value_is_error():
    res = run("SELECT COUNT(*) AS n FROM pampas", sharded=["no_equals_sign"])
    assert res.returncode != 0
    assert "Traceback" not in res.stderr
