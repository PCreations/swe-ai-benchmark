import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITH = os.path.join(ROOT, "sith.py")
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
CURSOR = "<|>"


def run_sith(*args):
    return subprocess.run(
        [sys.executable, SITH, *[str(a) for a in args]],
        capture_output=True,
        cwd=ROOT,
        timeout=60,
    )


class Completer:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, source, name="mod.py"):
        """Write source (containing a single CURSOR marker) and return (path, line, col)."""
        assert source.count(CURSOR) == 1
        idx = source.index(CURSOR)
        before = source[:idx]
        line = before.count("\n") + 1
        col = len(before.split("\n")[-1])
        path = self.tmp_path / name
        path.write_text(source.replace(CURSOR, ""), encoding="utf-8")
        return path, line, col

    def raw(self, source, *extra, name="mod.py"):
        path, line, col = self.write(source, name=name)
        return run_sith("complete", path, line, col, *extra)

    def __call__(self, source, *extra, name="mod.py"):
        proc = self.raw(source, *extra, name=name)
        assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
        data = json.loads(proc.stdout.decode("utf-8"))
        assert isinstance(data["completions"], list)
        return data["completions"]


@pytest.fixture
def complete(tmp_path):
    return Completer(tmp_path)


def names(completions):
    return [c["name"] for c in completions]


def by_name(completions, name):
    matches = [c for c in completions if c["name"] == name]
    assert matches, "%r not in %r" % (name, names(completions))
    return matches[0]


class Navigator:
    """Runs `infer` / `goto` with the cursor at the CURSOR marker."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self._writer = Completer(tmp_path)

    def raw(self, command, source, name="mod.py"):
        path, line, col = self._writer.write(source, name=name)
        return run_sith(command, path, line, col)

    def run(self, command, source, name="mod.py"):
        proc = self.raw(command, source, name=name)
        assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
        data = json.loads(proc.stdout.decode("utf-8"))
        assert isinstance(data["definitions"], list)
        return data["definitions"]

    def infer(self, source, name="mod.py"):
        return self.run("infer", source, name=name)

    def goto(self, source, name="mod.py"):
        return self.run("goto", source, name=name)


@pytest.fixture
def nav(tmp_path):
    return Navigator(tmp_path)
