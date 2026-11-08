import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SCRIPT = ROOT / "query_files.py"
DATA = HERE / "data"
DATA_JOIN = HERE / "data_join"

_SEP_RE = re.compile(r"^\|?(:?-+:?\|)*:?-+:?\|?$")


def run_query(sql, data=DATA, out=None):
    args = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", sql]
    if out is not None:
        args += ["--out", str(out)]
    return subprocess.run(args, capture_output=True, text=True, timeout=60, cwd=str(ROOT))


def _split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def parse_markdown(stdout):
    """Return (header, rows) from the markdown table printed on stdout."""
    lines = [l for l in stdout.splitlines() if l.strip().startswith("|")]
    assert lines, f"no markdown table found in stdout:\n{stdout!r}"
    header = _split_row(lines[0])
    assert len(lines) >= 2 and _SEP_RE.match(lines[1].replace(" ", "")), (
        f"missing separator row:\n{stdout}"
    )
    rows = [_split_row(l) for l in lines[2:]]
    for r in rows:
        assert len(r) == len(header), f"row width mismatch: {r} vs {header}"
    return header, rows


def query_ok(sql, data=DATA, out=None):
    res = run_query(sql, data=data, out=out)
    assert res.returncode == 0, (
        f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    )
    return parse_markdown(res.stdout)


def query_fails(sql, data=DATA):
    assert SCRIPT.exists(), f"{SCRIPT} does not exist"
    res = run_query(sql, data=data)
    assert "Traceback" not in res.stderr, f"crashed instead of clean error:\n{res.stderr}"
    assert res.returncode != 0, f"expected failure, got stdout:\n{res.stdout}"
    return res
