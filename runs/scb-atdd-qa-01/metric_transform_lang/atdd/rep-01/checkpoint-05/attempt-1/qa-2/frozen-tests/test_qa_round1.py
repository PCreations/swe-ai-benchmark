"""QA round 1 regressions for checkpoint 3 (multi-file ingestion)."""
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


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# QA: "checkpoint 3 edge format auto ambiguous" -- an input file without a
# recognised extension, with the default --format auto, cannot be assigned a
# format. --format only forces a format for such files when explicitly set to
# csv/tsv/parquet; in auto mode the input is unusable -> I/O error (exit 3).
def test_format_auto_extensionless_file_is_io_error(tmp_path):
    write(tmp_path / "input",
          HEADER
          + "2025-09-14T08:05:00Z,Paris,apple,1.5,1,kg,fruit\n"
          + "2025-09-14T08:20:00Z,Lyon,banana,0.5,2,kg,fruit\n")
    r = run(tmp_path, ["--input", "input"])
    assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)
    assert r.stdout == ""


def test_format_auto_explicit_still_io_error(tmp_path):
    write(tmp_path / "input", HEADER + "2025-09-14T08:05:00Z,Paris,apple,1.5,1,kg,fruit\n")
    r = run(tmp_path, ["--input", "input", "--format", "auto"])
    assert r.returncode == 3, (r.returncode, r.stdout, r.stderr)


# QA: "hidden [04_many_files]" -- many files spread over nested directories
# selected with a `**` glob. A glob is not a directory input, so --recursive does
# not govern it; `**` matches any number of directory levels (including zero),
# so every nested file must be part of the union.
def _many_files(tmp_path):
    total = 0
    count = 0
    for i in range(36):
        sub = Path("data") / ("" if i % 3 == 0 else f"d{i % 3}") / ("" if i % 2 else "deep")
        q = i + 1
        write(tmp_path / sub / f"part-{i:03d}.csv",
              HEADER + f"2025-09-14T{8 + i % 10:02d}:{i:02d}:00Z,Paris,apple,1.0,{q},kg,fruit\n")
        total += q
        count += 1
    return count, total


def test_many_files_double_star_glob_without_recursive_flag(tmp_path):
    count, total = _many_files(tmp_path)
    r = run(tmp_path, ["--input", "data/**/*.csv"])
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"n": count, "total": float(total)}


def test_many_files_double_star_glob_matches_directory_input(tmp_path):
    count, total = _many_files(tmp_path)
    r1 = run(tmp_path, ["--input", "data/**/*.csv"])
    r2 = run(tmp_path, ["--input", "data", "--recursive"])
    assert r2.returncode == 0, r2.stderr
    assert json.loads(r2.stdout) == {"n": count, "total": float(total)}
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == r2.stdout
