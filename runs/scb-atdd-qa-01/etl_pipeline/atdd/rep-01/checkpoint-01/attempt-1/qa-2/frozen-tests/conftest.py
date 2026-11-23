import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


class Result:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.data = None
        self.pairs = None
        try:
            self.data = json.loads(stdout)
            self.pairs = json.loads(stdout, object_pairs_hook=lambda p: p)
        except Exception:
            pass


def _run(payload):
    if isinstance(payload, (dict, list)):
        text = json.dumps(payload)
    else:
        text = payload
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=text,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Result(proc.returncode, proc.stdout, proc.stderr)


@pytest.fixture
def run():
    return _run
