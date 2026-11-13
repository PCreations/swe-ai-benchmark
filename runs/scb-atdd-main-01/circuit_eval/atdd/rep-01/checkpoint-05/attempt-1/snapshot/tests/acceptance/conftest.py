import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROG = ROOT / "circopt.py"


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.out = proc.stdout
        self.err = proc.stderr

    def json(self):
        return json.loads(self.out)


def _run(args, cwd=None):
    proc = subprocess.run(
        [sys.executable, str(PROG), *args],
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else str(ROOT),
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    return Result(proc)


@pytest.fixture
def run():
    return _run


@pytest.fixture
def circ(tmp_path):
    """Write a .circ file into tmp_path and return its name (relative) and dir."""

    def make(text, name="t.circ"):
        p = tmp_path / name
        p.write_text(text)
        return p

    return make
