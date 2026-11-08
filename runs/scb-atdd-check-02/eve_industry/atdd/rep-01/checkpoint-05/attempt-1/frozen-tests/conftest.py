import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
SDE_DIR = HERE / "sde"
ENTRY = ROOT / "industry.py"


def run_cli(*args, timeout=300):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONHASHSEED"] = "0"
    return subprocess.run(
        [sys.executable, str(ENTRY), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        env=env,
    )


def run_recipe(name):
    return run_cli("recipe", name, "--sde", str(SDE_DIR))


SEP_RE = re.compile(r"^\|(\s*:?-+:?\s*\|)+$")


def _cells(line):
    s = line.strip()
    assert s.startswith("|") and s.endswith("|"), f"not a table row: {line!r}"
    return [c.strip() for c in s[1:-1].split("|")]


def parse_block(stdout):
    """Parse the canonical block that must terminate stdout."""
    lines = stdout.rstrip("\n").split("\n")
    lines = [l.rstrip() for l in lines]
    idx = None
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].startswith("ITEM: "):
            idx = i
            break
    assert idx is not None, f"no ITEM line in output:\n{stdout}"
    block = lines[idx:]
    assert len(block) >= 12, f"block too short:\n" + "\n".join(block)

    m = re.fullmatch(r"ITEM: (.+) \((\d+)\)", block[0])
    assert m, block[0]
    res = {"name": m.group(1), "type_id": int(m.group(2))}

    def field(line, label):
        prefix = label + ": "
        assert line.startswith(prefix), f"expected {label!r} line, got {line!r}"
        return line[len(prefix):]

    res["group"] = field(block[1], "Group")
    res["market_group"] = field(block[2], "Market Group")
    res["tech_level"] = field(block[3], "Tech Level")
    res["volume"] = field(block[4], "Volume")
    assert block[5].strip() == "", f"expected blank line, got {block[5]!r}"
    assert block[6] == "Recipe:", block[6]
    res["activity"] = field(block[7], "Activity")
    res["output_quantity"] = field(block[8], "Output Quantity")
    res["run_time"] = field(block[9], "Run Time")
    assert _cells(block[10]) == ["Item", "Quantity", "Buildable"], block[10]
    assert SEP_RE.match(block[11].strip()), f"bad separator row: {block[11]!r}"
    rows = []
    for line in block[12:]:
        cells = _cells(line)
        assert len(cells) == 3, line
        rows.append(tuple(cells))
    res["materials"] = rows
    return res


@pytest.fixture
def recipe():
    def _go(name):
        proc = run_recipe(name)
        assert proc.returncode == 0, (
            f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
        return parse_block(proc.stdout)

    return _go
