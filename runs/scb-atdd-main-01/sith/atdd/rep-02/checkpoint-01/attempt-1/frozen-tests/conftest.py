import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"
TIMEOUT = 50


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
        [sys.executable, str(SITH), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )
    return Result(proc)


@pytest.fixture
def complete(tmp_path):
    """Write source to a file and complete at (line, col).

    If line/col are omitted, the cursor is placed at the end of the source.
    """

    def _complete(source, line=None, col=None, fuzzy=False, name="main.py", extra=None):
        for fname, content in (extra or {}).items():
            (tmp_path / fname).write_text(content, encoding="utf-8")
        path = tmp_path / name
        path.write_text(source, encoding="utf-8")
        if line is None:
            lines = source.split("\n")
            line = len(lines)
            col = len(lines[-1])
        args = ["complete", path, line, col]
        if fuzzy:
            args.append("--fuzzy")
        return run_sith(args, tmp_path)

    return _complete
