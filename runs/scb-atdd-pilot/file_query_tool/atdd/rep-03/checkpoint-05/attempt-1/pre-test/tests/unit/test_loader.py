"""Extra tests for multi-format loading (beyond the acceptance suite)."""
import gzip
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "query_files.py"


def run(sql, data):
    return subprocess.run([sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql],
                          capture_output=True, text=True, timeout=60)


def test_same_columns_different_order_are_aligned(tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n1,x\n")
    (tmp_path / "t.jsonl").write_text('{"b": "y", "a": 2}\n')
    res = run("SELECT a, b FROM t ORDER BY a", tmp_path)
    assert res.returncode == 0, res.stderr
    assert "| 1   | x   |" in res.stdout and "| 2   | y   |" in res.stdout


def test_jsonl_missing_keys_are_null_and_json_record_list(tmp_path):
    (tmp_path / "r.jsonl").write_text('{"a": 1, "b": 2.5}\n\n{"a": 2}\n')
    (tmp_path / "s.json").write_text('[{"a": 1}, {"a": null}]')
    res = run("SELECT a, b FROM r ORDER BY a", tmp_path)
    assert res.returncode == 0, res.stderr
    assert "| 2   | NULL |" in res.stdout and "| 1   | 2.5  |" in res.stdout
    res = run("SELECT COUNT(a) AS c FROM s", tmp_path)
    assert "| 1 " in res.stdout


def test_compressed_dotted_name_and_mismatch(tmp_path):
    with gzip.open(tmp_path / "x.y.tsv.gz", "wt") as f:
        f.write("k\tv\n1\ta,b\n")
    res = run("SELECT v FROM x_y", tmp_path)
    assert res.returncode == 0, res.stderr
    assert "a,b" in res.stdout
    (tmp_path / "x.y.csv").write_text("k,w\n1,2\n")
    res = run("SELECT * FROM x_y", tmp_path)
    assert res.returncode != 0 and "different columns" in res.stderr
