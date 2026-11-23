import csv
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"


class Runner:
    def __init__(self, tmp_path):
        self.tmp = tmp_path

    def write(self, name, text):
        p = self.tmp / name
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return str(p)

    def run(self, *args, timeout=55):
        r = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
            cwd=str(self.tmp),
        )
        r.stdout = r.stdout.decode("utf-8", errors="replace")
        r.stderr = r.stderr.decode("utf-8", errors="replace")
        return r

    def run_ok(self, *args, timeout=55):
        r = self.run(*args, timeout=timeout)
        assert r.returncode == 0, f"exit {r.returncode}\nstdout:{r.stdout}\nstderr:{r.stderr}"
        return r


def parse(text):
    return list(csv.reader(io.StringIO(text, newline="")))


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
