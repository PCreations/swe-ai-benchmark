import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
XJQ = ROOT / "xjq.py"


def _run(args, stdin_text, timeout=30):
    return subprocess.run(
        [sys.executable, str(XJQ), *args],
        input=stdin_text.encode("utf-8") if isinstance(stdin_text, str) else stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(ROOT),
        timeout=timeout,
    )


@pytest.fixture
def run():
    return _run
