import csv
import io
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"

_SEP_CELL = re.compile(r"^:?-+:?$")


def run_query(sql, data=DATA, out=None, extra=None, timeout=30):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    if out is not None:
        cmd += ["--out", str(out)]
    if extra:
        cmd += list(extra)
    return subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def parse_markdown(stdout):
    """Parse a markdown table from stdout -> (header, rows)."""
    lines = [l for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table found in stdout:\n{stdout!r}"
    header = _split_row(lines[0])
    assert len(lines) >= 2, f"markdown table lacks separator row:\n{stdout}"
    sep = _split_row(lines[1])
    assert len(sep) == len(header) and all(_SEP_CELL.match(c) for c in sep), (
        f"invalid separator row: {lines[1]!r}"
    )
    rows = [_split_row(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r} vs {header}"
    return header, rows


def parse_csv_file(path):
    text = Path(path).read_text(encoding="utf-8")
    rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if r != []]
    assert rows, "CSV output is empty"
    return rows[0], rows[1:]


def _norm(cell):
    try:
        f = float(cell)
    except (TypeError, ValueError):
        return ("s", cell)
    return ("n", round(f, 6))


def norm_rows(rows):
    return [tuple(_norm(c) for c in r) for r in rows]


def assert_rows(actual, expected, ordered):
    a = norm_rows(actual)
    e = norm_rows(expected)
    if not ordered:
        a = sorted(a, key=repr)
        e = sorted(e, key=repr)
    assert a == e, f"rows differ\nactual:   {actual}\nexpected: {expected}"


def check(result, expected_header, expected_rows, ordered=False):
    assert result.returncode == 0, (
        f"exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
    header, rows = parse_markdown(result.stdout)
    assert header == list(expected_header), header
    assert_rows(rows, expected_rows, ordered)
    return header, rows


@pytest.fixture
def data_dir():
    return DATA
