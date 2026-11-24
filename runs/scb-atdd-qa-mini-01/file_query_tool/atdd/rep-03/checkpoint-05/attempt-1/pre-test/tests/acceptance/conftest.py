import csv
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
DATA_MISC = HERE / "data_misc"


def run_query(sql, data=DATA, out=None, timeout=30):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=str(ROOT)
    )


def _split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def _is_separator(cells):
    return all(c and set(c) <= set(":-") and "-" in c for c in cells)


def parse_markdown(stdout):
    """Return (header, rows) parsed from the markdown table on stdout."""
    lines = [l for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table in stdout:\n{stdout}"
    header = _split_row(lines[0])
    rows = []
    for l in lines[1:]:
        cells = _split_row(l)
        if _is_separator(cells):
            continue
        rows.append(cells)
    return header, rows


def query_ok(sql, data=DATA, out=None):
    res = run_query(sql, data=data, out=out)
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def read_csv(path):
    with open(path, newline="") as f:
        rows = list(csv.reader(f))
    return rows[0], rows[1:]


def norm(v):
    """Normalise a cell for comparison: numbers compared numerically."""
    try:
        return round(float(v), 6)
    except (TypeError, ValueError):
        return v


def norm_rows(rows):
    return [tuple(norm(c) for c in r) for r in rows]


@pytest.fixture
def tmp_out(tmp_path):
    return tmp_path / "out.csv"
