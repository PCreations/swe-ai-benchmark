"""QA round 3 regressions for checkpoint 3 hidden scenario [04_many_files].

Spec: "`--input` (required): one or more paths. Each can be a file, directory,
or a glob". When many files are selected with a shell glob (e.g.
`--input data/*.csv.gz` without quoting), the shell expands it into several
paths following a single `--input` flag. All of them must be part of the
input union, exactly as if each were given with its own `--input`.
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


def make_files(tmp_path, n=30):
    """n single-row files in data/, mixing .csv and .csv.gz. Returns (paths, total)."""
    d = tmp_path / "data"
    d.mkdir(parents=True, exist_ok=True)
    paths, total = [], 0
    for i in range(n):
        q = i + 1
        body = HEADER + f"2025-09-14T{8 + i % 10:02d}:{i:02d}:00Z,Paris,apple,1.0,{q},kg,fruit\n"
        if i % 3 == 0:
            p = d / f"f-{i:03d}.csv.gz"
            with gzip.open(p, "wt", encoding="utf-8", newline="") as f:
                f.write(body)
        else:
            p = d / f"f-{i:03d}.csv"
            p.write_text(body, encoding="utf-8")
        paths.append(f"data/{p.name}")
        total += q
    return paths, total


def test_single_input_flag_with_many_paths(tmp_path):
    paths, total = make_files(tmp_path)
    r = run(tmp_path, ["--input"] + sorted(paths))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": len(paths), "total": float(total)}


def test_single_input_flag_many_paths_matches_repeated_flags(tmp_path):
    paths, _ = make_files(tmp_path)
    repeated = []
    for p in paths:
        repeated += ["--input", p]
    r1 = run(tmp_path, repeated)
    r2 = run(tmp_path, ["--input"] + list(reversed(paths)))
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, (r2.returncode, r2.stderr)
    assert r1.stdout == r2.stdout


def test_multiple_input_flags_each_with_several_paths(tmp_path):
    paths, total = make_files(tmp_path)
    half = len(paths) // 2
    r = run(tmp_path, ["--input"] + paths[:half] + ["--input"] + paths[half:])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": len(paths), "total": float(total)}


def test_single_input_flag_with_paths_and_globs_mixed(tmp_path):
    paths, total = make_files(tmp_path)
    gz = [p for p in paths if p.endswith(".gz")]
    # explicit .gz paths plus a quoted glob for the plain CSVs, after one flag;
    # an overlapping path is counted once.
    r = run(tmp_path, ["--input"] + gz + ["data/*.csv", paths[1]])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert json.loads(r.stdout) == {"n": len(paths), "total": float(total)}
