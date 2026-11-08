import csv
import io
import subprocess
import sys
from pathlib import Path

import pytest

ACCEPTANCE_DIR = Path(__file__).resolve().parent
ROOT = ACCEPTANCE_DIR.parents[1]
SCRIPT = ROOT / "query_files.py"
DATA_DIR = ACCEPTANCE_DIR / "data"


def run_cli(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
        timeout=60,
    )


def run_query(sql, data=DATA_DIR, out=None):
    args = ["--data", data, "--sql", sql]
    if out is not None:
        args += ["--out", out]
    return run_cli(*args)


def parse_markdown(text):
    """Parse a markdown table from stdout -> (header, rows)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("|")]
    assert lines, f"no markdown table found in output:\n{text!r}"

    def cells(line):
        line = line.strip()
        assert line.startswith("|") and line.endswith("|"), line
        return [c.strip() for c in line[1:-1].split("|")]

    header = cells(lines[0])
    assert len(lines) >= 2, "missing separator row"
    sep = cells(lines[1])
    assert len(sep) == len(header)
    for s in sep:
        assert s and set(s) <= set("-:"), f"bad separator cell {s!r}"
    rows = [cells(ln) for ln in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r}"
    return header, rows


def norm(value):
    """Normalise numerics so 5.49 == 5.490 and float noise is ignored."""
    v = value.strip()
    try:
        f = float(v)
    except ValueError:
        return v
    return ("num", round(f, 6))


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


def query_ok(sql, **kw):
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def read_csv(path):
    with open(path, newline="") as fh:
        return list(csv.reader(io.StringIO(fh.read())))


@pytest.fixture
def data_dir():
    return DATA_DIR
