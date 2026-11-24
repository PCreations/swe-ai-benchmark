import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def _run(payload, raw=False):
    data = payload if raw else json.dumps(payload)
    proc = subprocess.run(
        [sys.executable, str(PROGRAM)],
        input=data,
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=30,
    )
    try:
        out = json.loads(proc.stdout, object_pairs_hook=lambda p: dict(p))
    except json.JSONDecodeError:
        out = None
    return proc.returncode, out, proc


@pytest.fixture
def run():
    return _run
