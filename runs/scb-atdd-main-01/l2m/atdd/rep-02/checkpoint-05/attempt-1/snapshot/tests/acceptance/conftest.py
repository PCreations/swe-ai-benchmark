import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
L2M = ROOT / "l2m.py"


def run_l2m(args, cwd, timeout=30):
    return subprocess.run(
        [sys.executable, str(L2M), *[str(a) for a in args]],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@pytest.fixture
def convert(tmp_path):
    """Write LaTeX source, convert with -o, return output text."""

    def _convert(source, name="input.tex"):
        src = tmp_path / name
        src.write_text(source, encoding="utf-8")
        out = tmp_path / "out" / "result.md"
        res = run_l2m([src, "-o", out], cwd=tmp_path)
        assert res.returncode == 0, res.stderr
        return out.read_text(encoding="utf-8")

    return _convert
