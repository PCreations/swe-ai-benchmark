import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"
TIMEOUT = 30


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


def run_sith(args, cwd):
    proc = subprocess.run(
        [sys.executable, str(SITH), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    return Result(proc)


@pytest.fixture
def complete(tmp_path):
    """Write `source` to main.py and complete at (line, col).

    If line/col are omitted, the cursor is placed at the end of the last line.
    """

    def _complete(source, line=None, col=None, fuzzy=False, filename="main.py"):
        path = tmp_path / filename
        path.write_text(source, encoding="utf-8")
        lines = source.split("\n")
        if line is None:
            line = len(lines)
        if col is None:
            col = len(lines[line - 1])
        args = ["complete", str(path), str(line), str(col)]
        if fuzzy:
            args.append("--fuzzy")
        res = run_sith(args, tmp_path)
        assert res.returncode == 0, f"exit {res.returncode}, stderr: {res.stderr}"
        return res

    return _complete
