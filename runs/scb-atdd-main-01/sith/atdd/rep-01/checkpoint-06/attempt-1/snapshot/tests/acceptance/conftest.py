import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"
MARK = "<|>"


def run_sith(*args, cwd=None, timeout=30):
    return subprocess.run(
        [sys.executable, str(SITH), *map(str, args)],
        capture_output=True,
        timeout=timeout,
        cwd=cwd or ROOT,
    )


class Sith:
    def __init__(self, tmp_path):
        self.tmp = tmp_path

    def write(self, name, text):
        p = self.tmp / name
        p.write_text(text, encoding="utf-8")
        return p

    def complete_raw(self, src, *extra, name="main.py"):
        """src contains a single '<|>' cursor marker."""
        assert src.count(MARK) == 1
        idx = src.index(MARK)
        before = src[:idx]
        line = before.count("\n") + 1
        col = len(before.split("\n")[-1])
        path = self.write(name, src.replace(MARK, ""))
        return run_sith("complete", path, line, col, *extra, cwd=self.tmp)

    def complete(self, src, *extra, name="main.py"):
        r = self.complete_raw(src, *extra, name=name)
        assert r.returncode == 0, r.stderr.decode(errors="replace")
        out = r.stdout.decode("utf-8")
        assert out.endswith("\n")
        data = json.loads(out)
        assert isinstance(data, dict) and isinstance(data["completions"], list)
        return data["completions"]


@pytest.fixture
def sith(tmp_path):
    return Sith(tmp_path)


def names(comps):
    return [c["name"] for c in comps]


def by_name(comps, name):
    for c in comps:
        if c["name"] == name:
            return c
    raise AssertionError(f"{name!r} not in completions: {names(comps)[:50]}")


def _locate(src):
    assert src.count(MARK) == 1
    idx = src.index(MARK)
    before = src[:idx]
    return before.count("\n") + 1, len(before.split("\n")[-1]), src.replace(MARK, "")


def nav_raw(sith, cmd, src, name="main.py"):
    line, col, text = _locate(src)
    path = sith.write(name, text)
    return run_sith(cmd, path, line, col, cwd=sith.tmp)


def nav(sith, cmd, src, name="main.py"):
    r = nav_raw(sith, cmd, src, name=name)
    assert r.returncode == 0, r.stderr.decode(errors="replace")
    out = r.stdout.decode("utf-8")
    assert out.endswith("\n")
    data = json.loads(out)
    assert isinstance(data, dict) and isinstance(data["definitions"], list)
    keys = {"name", "type", "full_name", "module_path", "line", "column", "description", "docstring"}
    for d in data["definitions"]:
        assert keys <= set(d), d
        assert d["type"] in {"module", "class", "function", "instance", "statement", "param"}
        assert isinstance(d["line"], int) and isinstance(d["column"], int)
    return data["definitions"]


def infer(sith, src, name="main.py"):
    return nav(sith, "infer", src, name=name)


def goto(sith, src, name="main.py"):
    return nav(sith, "goto", src, name=name)
