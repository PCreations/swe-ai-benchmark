import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "data"
MTL = ROOT / "mtl.py"


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


def run_mtl(dsl, csv="sales.csv", extra=None, tmp_path=None, stdin_dsl=False):
    """Run mtl.py with the given DSL text and CSV (name in data dir or Path)."""
    csv_path = csv if isinstance(csv, Path) else DATA / csv
    args = [sys.executable, str(MTL), "--input", str(csv_path)]
    stdin = None
    if stdin_dsl:
        args += ["--dsl", "-"]
        stdin = dsl
    else:
        assert tmp_path is not None
        dsl_path = tmp_path / "prog.mtl"
        dsl_path.write_text(dsl, encoding="utf-8")
        args += ["--dsl", str(dsl_path)]
    if extra:
        args += list(extra)
    proc = subprocess.run(
        args,
        input=stdin if stdin is not None else "",
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(ROOT),
    )
    return Result(proc)


@pytest.fixture
def mtl(tmp_path):
    def _run(dsl, csv="sales.csv", extra=None, stdin_dsl=False):
        return run_mtl(dsl, csv=csv, extra=extra, tmp_path=tmp_path, stdin_dsl=stdin_dsl)

    return _run
