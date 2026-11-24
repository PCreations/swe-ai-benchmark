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
        except Exception:
            self.json = None
        try:
            self.pairs = json.loads(proc.stdout, object_pairs_hook=lambda p: p)
        except Exception:
            self.pairs = None


def _run(payload, args=()):
    data = payload if isinstance(payload, str) else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM), *args],
        input=data,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Result(proc)


@pytest.fixture
def run():
    return _run


@pytest.fixture
def execute():
    def _exec(payload):
        return _run(payload, args=("--execute",))
    return _exec
