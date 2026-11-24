"""QA round 1: ascending ORDER BY must put NULL sort keys last.

Team decision (QA report): in an ascending ORDER BY, rows whose sort key is
NULL come after all non-NULL values. Only ascending order is asserted; the
decision says nothing about DESC.
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
TIMEOUT = 50

RECORDS = [
    {"name": "A", "country": "AR"},
    {"name": "B", "country": None},
    {"name": None, "country": "AR"},
]
EXPECTED = [("A", "AR"), ("B", "NULL"), ("NULL", "AR")]


def run_sql_file(tmp_path, data_dir, sql):
    sql_file = tmp_path / "query.sql"
    sql_file.write_text(sql)
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--sql", str(sql_file), "--data", str(data_dir)],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    lines = [l.strip() for l in res.stdout.splitlines() if l.strip().startswith("|")]
    assert len(lines) >= 2, res.stdout
    cells = lambda l: [c.strip() for c in l[1:-1].split("|")]
    return cells(lines[0]), [tuple(cells(l)) for l in lines[2:]]


def make_json(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "data.json").write_text(json.dumps(RECORDS))
    return d


def make_jsonl(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "data.jsonl").write_text("\n".join(json.dumps(r) for r in RECORDS) + "\n")
    return d


def test_json_order_by_nulls_last(tmp_path):
    header, rows = run_sql_file(
        tmp_path, make_json(tmp_path), "SELECT name, country FROM data ORDER BY name"
    )
    assert header == ["name", "country"]
    assert rows == EXPECTED


def test_json_order_by_asc_explicit_nulls_last(tmp_path):
    _, rows = run_sql_file(
        tmp_path, make_json(tmp_path), "SELECT name, country FROM data ORDER BY name ASC"
    )
    assert rows == EXPECTED


def test_jsonl_order_by_nulls_last(tmp_path):
    header, rows = run_sql_file(
        tmp_path, make_jsonl(tmp_path), "SELECT name, country FROM data ORDER BY name"
    )
    assert header == ["name", "country"]
    assert rows == EXPECTED


def test_order_by_country_nulls_last_secondary_key(tmp_path):
    _, rows = run_sql_file(
        tmp_path,
        make_json(tmp_path),
        "SELECT name, country FROM data ORDER BY country, name",
    )
    assert rows == [("A", "AR"), ("NULL", "AR"), ("B", "NULL")]
