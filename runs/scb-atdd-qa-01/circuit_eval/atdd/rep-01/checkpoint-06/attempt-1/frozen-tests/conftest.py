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
        text = self.out.strip()
        assert text, f"empty stdout; stderr={self.err!r}"
        return json.loads(text)


@pytest.fixture
def run(tmp_path):
    def _run(*args, cwd=None):
        proc = subprocess.run(
            [sys.executable, str(PROG), *args],
            cwd=str(cwd or tmp_path),
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return Result(proc)

    return _run


@pytest.fixture
def circ(tmp_path):
    def _write(text, name="t.circ"):
        p = tmp_path / name
        p.write_text(text)
        return name

    return _write
