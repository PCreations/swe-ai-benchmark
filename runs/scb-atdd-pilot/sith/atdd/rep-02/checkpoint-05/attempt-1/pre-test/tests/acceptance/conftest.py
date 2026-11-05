import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SITH = os.path.join(ROOT, "sith.py")
MARK = "<|>"


def run_sith(*args, cwd=None):
    return subprocess.run(
        [sys.executable, SITH, *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=cwd,
        timeout=60,
    )


class Sith:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, name, content):
        p = self.tmp_path / name
        p.write_text(content, encoding="utf-8")
        return p

    def raw(self, source, *flags, name="main.py"):
        """Source contains exactly one cursor marker <|>. Returns the process result."""
        assert source.count(MARK) == 1
        before = source.split(MARK)[0]
        lines = before.split("\n")
        line = len(lines)
        col = len(lines[-1])
        path = self.write(name, source.replace(MARK, ""))
        return run_sith("complete", path, line, col, *flags, cwd=str(self.tmp_path))

    def complete(self, source, *flags, name="main.py"):
        res = self.raw(source, *flags, name=name)
        assert res.returncode == 0, res.stderr
        data = json.loads(res.stdout)
        assert isinstance(data, dict) and "completions" in data
        return data["completions"]


@pytest.fixture
def sith(tmp_path):
    return Sith(tmp_path)


def names(completions):
    return [c["name"] for c in completions]


def by_name(completions, name):
    matches = [c for c in completions if c["name"] == name]
    assert matches, f"{name!r} not in {names(completions)}"
    return matches[0]


def _cursor(source):
    assert source.count(MARK) == 1
    before = source.split(MARK)[0]
    lines = before.split("\n")
    return len(lines), len(lines[-1]), source.replace(MARK, "")


def nav_raw(sith, cmd, source, name="main.py"):
    """Run `infer`/`goto` with the cursor at <|>. Returns the process result."""
    line, col, text = _cursor(source)
    path = sith.write(name, text)
    return run_sith(cmd, path, line, col, cwd=str(sith.tmp_path))


def nav(sith, cmd, source, name="main.py"):
    res = nav_raw(sith, cmd, source, name=name)
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert isinstance(data, dict) and list(data.keys()) == ["definitions"]
    return data["definitions"]


def infer(sith, source, name="main.py"):
    return nav(sith, "infer", source, name=name)


def goto(sith, source, name="main.py"):
    return nav(sith, "goto", source, name=name)
