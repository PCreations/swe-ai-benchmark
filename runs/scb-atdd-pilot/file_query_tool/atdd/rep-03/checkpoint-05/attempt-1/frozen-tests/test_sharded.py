"""Acceptance tests for checkpoint 3: --sharded <table>=<glob>.

Data under data/sharded/ (static files):
  data/              pampas.csv + shards/{not_a_shard,shard-0001,0002(header only),0003,0014}.csv
  order/             part-1.csv, part-10.csv, part-2.csv  (lexicographic order != numeric)
  mixed/             chunk-01.csv, chunk-02.parquet, chunk-03.jsonl, chunk-04.tsv.gz
  orders/            o-a.csv, o-b.csv
  bad/               p-1.csv, p-2.csv with different columns
"""
import csv
import subprocess
import sys
from pathlib import Path

import pytest

from test_query_files import SCRIPT, parse_md, as_set

SH = Path(__file__).resolve().parent / "data" / "sharded"
BASE = SH / "data"

ALL_USERS = [
    ("1", "Rori", "AR"), ("2", "Darin", "AR"), ("3", "Sheilah", "CH"),
    ("4", "Teodor", "NULL"), ("5", "Mirelle", "AR"), ("19", "Darryl", "FR"),
    ("31", "Othilia", "AR"), ("32", "Gaylene", "AR"), ("33", "Osmond", "AR"),
    ("43", "Willard", "DE"), ("44", "Brady", "AR"), ("45", "Cristabel", "CH"),
    ("46", "Joice", "DE"), ("47", "Wilden", "AR"), ("48", "Irita", "AR"),
    ("49", "Juanita", "AR"), ("50", "Olivia", "AR"),
]


def run(sql, sharded=(), data=BASE, out=None, cwd=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data)]
    for s in sharded:
        cmd += ["--sharded", s]
    cmd += ["--sql", sql]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, cwd=str(cwd or SH), capture_output=True, text=True, timeout=60)


def ok(sql, sharded=(), **kw):
    res = run(sql, sharded, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_md(res.stdout)


# --------------------------------------------------------------------------
# Spec example (relative paths, as in the specification)
# --------------------------------------------------------------------------

SPEC_SQL = ("SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
            "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc")


def test_spec_example_join_sharded_users():
    header, rows = ok(SPEC_SQL, ["users=data/shards/shard-*.csv"], data="data", cwd=SH)
    assert header == ["id", "spent", "first_name"]
    assert [tuple(r) for r in rows] == [
        ("4", "335.93", "Teodor"), ("33", "108.96", "Osmond"), ("3", "74.46", "Sheilah"),
        ("19", "54.97", "Darryl"), ("31", "53.47", "Othilia"), ("2", "48.97", "Darin"),
        ("5", "39.48", "Mirelle"), ("32", "6.78", "Gaylene"), ("1", "5.49", "Rori"),
    ]


def test_glob_only_matches_shards_not_other_files():
    # not_a_shard.csv duplicates every row; it must not be included.
    _, rows = ok("SELECT COUNT(*) AS n, COUNT(DISTINCT id) AS d FROM users",
                 [f"users={BASE}/shards/shard-*.csv"])
    assert rows == [["17", "17"]]


def test_sharded_all_rows_with_absolute_glob():
    header, rows = ok("SELECT id, first_name, country FROM users ORDER BY id",
                      [f"users={BASE}/shards/shard-*.csv"])
    assert header == ["id", "first_name", "country"]
    assert [tuple(r) for r in rows] == ALL_USERS


def test_sharded_columns_are_typed_numerically():
    _, rows = ok("SELECT id FROM users WHERE id < 40 ORDER BY id DESC",
                 [f"users={BASE}/shards/shard-*.csv"])
    assert [r[0] for r in rows] == ["33", "32", "31", "19", "5", "4", "3", "2", "1"]


def test_sharded_select_star_header():
    header, rows = ok("SELECT * FROM users WHERE id = 48", [f"users={BASE}/shards/shard-*.csv"])
    assert header == ["id", "first_name", "job", "country", "car", "phone"]
    assert rows == [["48", "Irita", "Senior Developer", "AR", "Mazda", "NULL"]]


# --------------------------------------------------------------------------
# Lexicographic concatenation order
# --------------------------------------------------------------------------

def test_shards_concatenated_in_lexicographic_path_order():
    header, rows = ok("SELECT n, label FROM t", [f"t={SH}/order/part-*.csv"])
    assert header == ["n", "label"]
    # part-1 < part-10 < part-2 lexicographically
    assert rows == [["1", "a"], ["2", "b"], ["10", "c"], ["11", "d"], ["20", "e"]]


def test_lexicographic_order_with_limit():
    _, rows = ok("SELECT label FROM t LIMIT 3", [f"t={SH}/order/part-*.csv"])
    assert rows == [["a"], ["b"], ["c"]]


# --------------------------------------------------------------------------
# Mixed formats within one sharded table
# --------------------------------------------------------------------------

def test_mixed_format_shards_form_one_table():
    header, rows = ok("SELECT id, first_name, country FROM users ORDER BY id",
                      [f"users={SH}/mixed/chunk-*"])
    assert header == ["id", "first_name", "country"]
    assert [tuple(r) for r in rows] == ALL_USERS


def test_mixed_format_shards_aggregate_and_nulls():
    _, rows = ok("SELECT COUNT(*) AS n, COUNT(country) AS c, MIN(id) AS lo, MAX(id) AS hi FROM users",
                 [f"users={SH}/mixed/chunk-*"])
    assert rows == [["17", "16", "1", "50"]]
    _, rows = ok("SELECT car, COUNT(*) AS n FROM users GROUP BY car ORDER BY n DESC, car",
                 [f"users={SH}/mixed/chunk-*"])
    assert rows == [["Ferarri", "5"], ["Ford", "4"], ["Chevy", "2"], ["Mazda", "2"],
                    ["Toyota", "2"], ["Dodge", "1"], ["Honda", "1"]]


def test_mixed_format_shards_preserve_lexicographic_order():
    _, rows = ok("SELECT id FROM users", [f"users={SH}/mixed/chunk-*"])
    assert [r[0] for r in rows] == [u[0] for u in ALL_USERS]


# --------------------------------------------------------------------------
# Multiple --sharded flags
# --------------------------------------------------------------------------

def test_multiple_sharded_flags_join():
    header, rows = ok(
        "SELECT u.first_name, SUM(o.amount) AS total FROM orders AS o "
        "INNER JOIN users AS u ON o.user_id = u.id GROUP BY u.first_name ORDER BY total DESC",
        [f"users={BASE}/shards/shard-*.csv", f"orders={SH}/orders/o-*.csv"],
    )
    assert header == ["first_name", "total"]
    assert rows == [["Rori", "17"], ["Darin", "5"], ["Olivia", "1"]]


def test_sharded_table_joins_data_dir_table():
    _, rows = ok(
        "SELECT COUNT(*) AS n FROM pampas AS p INNER JOIN users AS u ON p.id = u.id",
        [f"users={SH}/mixed/chunk-*"],
    )
    assert rows == [["30"]]


# --------------------------------------------------------------------------
# Glob matching nothing
# --------------------------------------------------------------------------

def test_empty_glob_does_not_affect_other_tables():
    header, rows = ok(
        "SELECT id, COUNT(*) AS n FROM pampas WHERE id = 4 GROUP BY id",
        [f"ghost={SH}/nothing-here/*.csv"],
    )
    assert header == ["id", "n"]
    assert rows == [["4", "8"]]


def test_empty_glob_alongside_real_sharded_table():
    _, rows = ok(
        "SELECT COUNT(*) AS n FROM users",
        [f"ghost={SH}/order/nomatch-*.csv", f"users={BASE}/shards/shard-*.csv"],
    )
    assert rows == [["17"]]


# --------------------------------------------------------------------------
# Schema mismatch across shards and --out
# --------------------------------------------------------------------------

def test_shards_with_mismatched_columns_is_error():
    res = run("SELECT * FROM t", [f"t={SH}/bad/p-*.csv"])
    assert res.returncode != 0
    assert res.stderr.strip() != ""
    assert "|" not in res.stdout
    # must be a schema error, not a CLI usage error for an unknown flag
    assert "unrecognized arguments" not in res.stderr


def test_sharded_out_csv(tmp_path):
    out = tmp_path / "o.csv"
    res = run("SELECT n, label FROM t", [f"t={SH}/order/part-*.csv"], out=out)
    assert res.returncode == 0, res.stderr
    with open(out, newline="") as f:
        data = list(csv.reader(f))
    assert data == [["n", "label"], ["1", "a"], ["2", "b"], ["10", "c"], ["11", "d"], ["20", "e"]]
