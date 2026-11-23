import csv
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "merge_files.py"
TIMEOUT = 50


class Result:
    def __init__(self, proc, out_path):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out_path = out_path

    @property
    def text(self):
        if self.out_path is None:
            return self.stdout
        return Path(self.out_path).read_bytes().decode("utf-8")

    @property
    def rows(self):
        return list(csv.reader(io.StringIO(self.text, newline="")))


@pytest.fixture
def write_file(tmp_path):
    def _write(name, content):
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, (dict, list)):
            p.write_text(json.dumps(content), encoding="utf-8")
        else:
            p.write_bytes(content.encode("utf-8"))
        return str(p)

    return _write


@pytest.fixture
def run(tmp_path):
    def _run(args, inputs, output=None, stdout=False):
        out_path = None
        if stdout:
            out_arg = "-"
        else:
            out_path = output or str(tmp_path / "out.csv")
            out_arg = out_path
        cmd = [sys.executable, str(SCRIPT), "--output", out_arg, *args, *inputs]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT,
            cwd=str(tmp_path),
        )
        proc.stdout = proc.stdout.decode("utf-8", errors="replace")
        proc.stderr = proc.stderr.decode("utf-8", errors="replace")
        return Result(proc, out_path)

    return _run
