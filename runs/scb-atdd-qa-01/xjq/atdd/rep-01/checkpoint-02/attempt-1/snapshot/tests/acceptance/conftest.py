import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
XJQ = ROOT / "xjq.py"


def _run(args, stdin=""):
    proc = subprocess.run(
        [sys.executable, str(XJQ), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return proc


@pytest.fixture
def run():
    return _run
