"""QA round 2 regressions for checkpoint 3 hidden scenario [04_many_files].

The effective input set is the *union* of the files matched by all --input
arguments. Large multi-file datasets typically contain several partitions and
formats selected by several patterns (one of which may select nothing), and
non-data marker files (e.g. Spark/Hadoop `_SUCCESS`) next to the data files.
"""
import gzip
import json
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

HEADER = "timestamp,location,item,price,quantity,unit,category\n"

DSL = """schema S {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}

pipeline P using S {
  aggregate count(*) as n, sum(quantity) as total
}
"""


def run(cwd, args):
    (cwd / "pipeline.mtl").write_text(versioned(DSL), encoding="utf-8")
    cmd = [sys.executable, str(MTL)] + [str(a) for a in args] + ["--dsl", "pipeline.mtl"]
    return subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                          input="", timeout=50)


def make_many(tmp_path, n=40):
    """n single-row CSV / CSV.GZ files spread over data/ and data/part=*/."""
    total = 0
    for i in range(n):
        d = tmp_path / "data" / (f"part={i % 4}" if i % 2 else "")
        d.mkdir(parents=True, exist_ok=True)
        q = i + 1
        body = HEADER + f"2025-09-14T{8 + i % 10:02d}:{i:02d}:00Z,Paris,apple,1.0,{q},kg,fruit\n"
        if i % 3 == 0:
            with gzip.open(d / f"f-{i:03d}.csv.gz", "wt", encoding="utf-8", newline="") as f:
                f.write(body)
        else:
            (d / f"f-{i:03d}.csv").write_text(body, encoding="utf-8")
        total += q
    return n, total


# A glob that matches nothing contributes nothing to the union; it is not an
# error as long as the overall input set is non-empty.
def test_unmatched_glob_among_matching_inputs_contributes_nothing(tmp_path):
    n, total = make_many(tmp_path)
    r = run(tmp_path, ["--input", "data/**/*.csv", "--input", "data/**/*.csv.gz",
                       "--input", "data/**/*.tsv", "--input", "data/**/*.parquet",
                       "--recursive"])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": n, "total": float(total)}


def test_unmatched_glob_order_independent(tmp_path):
    make_many(tmp_path)
    r1 = run(tmp_path, ["--input", "data/*.tsv.gz", "--input", "data", "--recursive"])
    r2 = run(tmp_path, ["--input", "data", "--input", "data/*.tsv.gz", "--recursive"])
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    assert r1.stdout == r2.stdout


# Directory traversal in auto mode only picks files with a supported extension;
# extensionless marker files such as `_SUCCESS` (possibly empty) are not data.
# (An extensionless file passed *explicitly* stays an I/O error -- round 1.)
def test_marker_files_in_directory_are_ignored(tmp_path):
    n, total = make_many(tmp_path)
    (tmp_path / "data" / "_SUCCESS").write_text("", encoding="utf-8")
    for sub in sorted((tmp_path / "data").glob("part=*")):
        (sub / "_SUCCESS").write_text("", encoding="utf-8")
    r = run(tmp_path, ["--input", "data", "--recursive"])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": n, "total": float(total)}


def test_marker_files_matched_by_glob_are_ignored(tmp_path):
    n, total = make_many(tmp_path)
    (tmp_path / "data" / "_SUCCESS").write_text("", encoding="utf-8")
    r = run(tmp_path, ["--input", "data/*", "--recursive"])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": n, "total": float(total)}
