import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"


def run_sith(*args, cwd=None):
    return subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
        timeout=120,
    )


class Sith:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, name, source):
        path = self.tmp_path / name
        path.write_text(source, encoding="utf-8")
        return path

    def complete_raw(self, source, line, col, fuzzy=False, filename="main.py"):
        path = self.write(filename, source)
        args = ["complete", path, line, col]
        if fuzzy:
            args.append("--fuzzy")
        return run_sith(*args)

    def complete(self, source, line, col, fuzzy=False, filename="main.py"):
        proc = self.complete_raw(source, line, col, fuzzy=fuzzy, filename=filename)
        assert proc.returncode == 0, proc.stderr
        data = json.loads(proc.stdout)
        assert isinstance(data, dict) and isinstance(data["completions"], list)
        return data["completions"]

    def complete_at_end(self, source, fuzzy=False, filename="main.py"):
        """Complete with the cursor at the very end of the source."""
        lines = source.split("\n")
        return self.complete(
            source, len(lines), len(lines[-1]), fuzzy=fuzzy, filename=filename
        )


@pytest.fixture
def sith(tmp_path):
    return Sith(tmp_path)


def names(completions):
    return [c["name"] for c in completions]


def by_name(completions, name):
    matches = [c for c in completions if c["name"] == name]
    assert matches, f"{name!r} not found in {names(completions)}"
    return matches[0]


# ---------------------------------------------------------------- infer / goto


def locate(source, needle, occurrence=-1, offset=0):
    """Return (line, col) of ``needle`` in ``source`` (1-based line, 0-based col).

    ``occurrence`` selects which match (default: last); ``offset`` is added
    to the column of the match start.
    """
    idxs = []
    start = 0
    while True:
        i = source.find(needle, start)
        if i < 0:
            break
        idxs.append(i)
        start = i + 1
    assert idxs, f"{needle!r} not in source"
    i = idxs[occurrence] + offset
    before = source[:i]
    line = before.count("\n") + 1
    col = i - (before.rfind("\n") + 1)
    return line, col


def nav_raw(command, path, line, col):
    return run_sith(command, path, line, col)


def nav(command, path, line, col):
    proc = run_sith(command, path, line, col)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert isinstance(data, dict) and isinstance(data["definitions"], list)
    return data["definitions"]
