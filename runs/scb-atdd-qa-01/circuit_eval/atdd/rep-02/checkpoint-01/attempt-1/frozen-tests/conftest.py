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
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run(tmp_path):
    def _run(*args, files=None):
        for name, content in (files or {}).items():
            (tmp_path / name).write_text(content)
        proc = subprocess.run(
            [sys.executable, str(PROG), *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run
