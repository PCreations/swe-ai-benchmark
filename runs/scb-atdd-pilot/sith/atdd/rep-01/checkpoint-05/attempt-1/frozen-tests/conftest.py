import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SITH = os.path.join(ROOT, "sith.py")
MARK = "<|>"


def run_sith(*args):
    return subprocess.run(
        [sys.executable, SITH, *[str(a) for a in args]],
        capture_output=True,
        cwd=ROOT,
        timeout=120,
    )


class Completer:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, name, content):
        p = self.tmp_path / name
        p.write_text(content, encoding="utf-8")
        return p

    def __call__(self, source, fuzzy=False, filename="main.py"):
        """Source contains a single <|> cursor marker."""
        assert source.count(MARK) == 1
        idx = source.index(MARK)
        before = source[:idx]
        line = before.count("\n") + 1
        col = len(before) - (before.rfind("\n") + 1)
        path = self.write(filename, source.replace(MARK, ""))
        args = ["complete", path, line, col]
        if fuzzy:
            args.append("--fuzzy")
        proc = run_sith(*args)
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        out = proc.stdout.decode("utf-8")
        data = json.loads(out)
        assert isinstance(data, dict) and isinstance(data["completions"], list)
        return data["completions"]


@pytest.fixture
def complete(tmp_path):
    return Completer(tmp_path)


def names(comps):
    return [c["name"] for c in comps]


def by_name(comps, name):
    matches = [c for c in comps if c["name"] == name]
    assert matches, "%s not in %s" % (name, names(comps))
    return matches[0]
