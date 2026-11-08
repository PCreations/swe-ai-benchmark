import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE_DIR = HERE / "sde"


def run_cli(*args):
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    return subprocess.run(
        [sys.executable, str(ROOT / "industry.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        env=env,
    )


def parse_block(stdout):
    """Return the canonical block parsed from the end of the output.

    The block starts at the last line beginning with 'ITEM:' and must
    extend to the end of the output (trailing blank lines ignored).
    """
    lines = [l.rstrip() for l in stdout.rstrip().splitlines()]
    starts = [i for i, l in enumerate(lines) if l.startswith("ITEM:")]
    assert starts, f"no ITEM: line in output:\n{stdout}"
    block = lines[starts[-1]:]

    header = {}
    table_lines = []
    in_table = False
    for line in block:
        s = line.strip()
        if s.startswith("|"):
            in_table = True
            table_lines.append(s)
            continue
        assert not in_table, f"non-table line after table: {line!r}\n{stdout}"
        if not s:
            continue
        if ":" in s:
            key, _, value = s.partition(":")
            header[key.strip()] = value.strip()
        else:
            header[s] = None

    assert len(table_lines) >= 2, f"missing materials table:\n{stdout}"

    def cells(row):
        parts = row.split("|")
        assert parts[0] == "" and parts[-1] == "", f"bad table row {row!r}"
        return [c.strip() for c in parts[1:-1]]

    head = cells(table_lines[0])
    sep = cells(table_lines[1])
    rows = [cells(r) for r in table_lines[2:]]
    return {"lines": block, "header": header, "table_head": head,
            "table_sep": sep, "rows": rows}


@pytest.fixture
def recipe():
    def _recipe(name):
        proc = run_cli("recipe", name, "--sde", str(SDE_DIR))
        assert proc.returncode == 0, (
            f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        return parse_block(proc.stdout)
    return _recipe
