import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"


def run_l2m(args, cwd):
    return subprocess.run(
        [sys.executable, str(L2M), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def convert(tmp_path):
    """Convert LaTeX source text and return (raw_output_text, completed_process)."""

    def _convert(source: str):
        src = tmp_path / "input.tex"
        src.write_text(source, encoding="utf-8")
        out = tmp_path / "out" / "result.md"
        proc = run_l2m([str(src), "-o", str(out)], tmp_path)
        assert proc.returncode == 0, proc.stderr
        return out.read_text(encoding="utf-8")

    return _convert
