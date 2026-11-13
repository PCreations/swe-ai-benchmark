import csv
import io
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"


def run_merge(args, cwd=None, timeout=55):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
    )


def parse_csv(text):
    return list(csv.reader(io.StringIO(text)))


@pytest.fixture
def write(tmp_path):
    def _write(name, content):
        p = tmp_path / name
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(content)
        return p
    return _write


@pytest.fixture
def merge():
    return run_merge
