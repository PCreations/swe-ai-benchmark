import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"
TIMEOUT = 30


def run_l2m(args, cwd):
    return subprocess.run(
        [sys.executable, str(L2M), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


@pytest.fixture
def convert(tmp_path):
    """Convert LaTeX source text and return the produced Markdown text."""

    def _convert(source, name="doc.tex"):
        src = tmp_path / name
        src.write_text(source, encoding="utf-8")
        out = tmp_path / "out" / "result.md"
        proc = run_l2m([src, "-o", out], cwd=tmp_path)
        assert proc.returncode == 0, proc.stderr
        return out.read_text(encoding="utf-8")

    return _convert


def content_lines(text):
    """Non-empty lines with surrounding whitespace removed."""
    return [ln.strip() for ln in text.splitlines() if ln.strip()]
