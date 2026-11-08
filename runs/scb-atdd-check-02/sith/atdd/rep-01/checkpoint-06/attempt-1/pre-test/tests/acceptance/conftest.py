import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITH = ROOT / "sith.py"


def run_sith(*args):
    return subprocess.run(
        [sys.executable, str(SITH), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
        timeout=120,
    )


class Completer:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path

    def write(self, source, name="mod.py"):
        p = self.tmp_path / name
        p.write_text(source, encoding="utf-8")
        return p

    def complete_at_end(self, source, fuzzy=False, name="main.py"):
        """Place the cursor at the end of `source`."""
        p = self.write(source, name)
        lines = source.split("\n")
        line = len(lines)
        col = len(lines[-1])
        return self.complete(p, line, col, fuzzy=fuzzy)

    def complete(self, path, line, col, fuzzy=False):
        args = ["complete", path, line, col]
        if fuzzy:
            args.append("--fuzzy")
        r = run_sith(*args)
        assert r.returncode == 0, f"exit {r.returncode}; stderr={r.stderr}"
        assert r.stdout.endswith("\n")
        data = json.loads(r.stdout)
        return data["completions"]


@pytest.fixture
def comp(tmp_path):
    return Completer(tmp_path)


def by_name(completions):
    return {c["name"]: c for c in completions}


def names(completions):
    return [c["name"] for c in completions]
