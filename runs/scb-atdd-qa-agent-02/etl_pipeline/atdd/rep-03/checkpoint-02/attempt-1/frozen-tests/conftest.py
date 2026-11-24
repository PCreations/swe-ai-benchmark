import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        try:
            self.json = json.loads(proc.stdout)
        except ValueError:
            self.json = None
        try:
            self.ordered = json.loads(proc.stdout, object_pairs_hook=lambda p: p)
        except ValueError:
            self.ordered = None


def _run(payload, args=()):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=data,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=30,
    )
    return Result(proc)


@pytest.fixture
def run():
    return _run


@pytest.fixture
def run_exec():
    """Run the program with the --execute flag."""
    return lambda payload: _run(payload, ("--execute",))
