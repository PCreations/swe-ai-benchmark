import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"


class Result:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    @property
    def data(self):
        return json.loads(self.stdout)

    @property
    def completions(self):
        return self.data["completions"]

    @property
    def names(self):
        return [c["name"] for c in self.completions]

    def get(self, name):
        for c in self.completions:
            if c["name"] == name:
                return c
        raise AssertionError(f"{name!r} not in completions: {self.names}")


def run_sith(*args, cwd=None):
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    proc = subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        timeout=60,
    )
    return Result(proc)


@pytest.fixture
def complete(tmp_path):
    """Write source to a file and run completion at (line, col).

    If col is None, it defaults to the length of the given line (end of line).
    """

    def _complete(source, line, col=None, *extra, filename="mod.py"):
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        if col is None:
            col = len(source.split("\n")[line - 1])
        return run_sith("complete", path, line, col, *extra, cwd=tmp_path)

    return _complete


def ok(result):
    assert result.returncode == 0, result.stderr
    return result
