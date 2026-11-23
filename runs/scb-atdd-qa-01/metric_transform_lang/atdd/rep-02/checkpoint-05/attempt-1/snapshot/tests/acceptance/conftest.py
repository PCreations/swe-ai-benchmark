import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MTL = ROOT / "mtl.py"
SALES = HERE / "sales.csv"


VERSION_HEADER = "mtl_version 1.5\n"


def with_header(dsl):
    """Part 5: every DSL must start with an mtl_version header."""
    for line in dsl.splitlines():
        t = line.strip()
        if not t or t.startswith("#"):
            continue
        if t.startswith("mtl_version"):
            return dsl
        break
    return VERSION_HEADER + dsl


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run(tmp_path):
    def _run(dsl, csv=None, csv_text=None, args=(), stdin_dsl=False, dsl_path=None):
        if csv_text is not None:
            p = tmp_path / "in.csv"
            p.write_text(csv_text, encoding="utf-8")
            csv = str(p)
        elif csv is None:
            csv = str(SALES)
        cmd = [sys.executable, str(MTL), "--input", str(csv)]
        inp = None
        dsl = with_header(dsl)
        if stdin_dsl:
            cmd += ["--dsl", "-"]
            inp = dsl
        elif dsl_path is not None:
            cmd += ["--dsl", str(dsl_path)]
        else:
            d = tmp_path / "prog.mtl"
            d.write_text(dsl, encoding="utf-8")
            cmd += ["--dsl", str(d)]
        cmd += list(args)
        proc = subprocess.run(
            cmd, input=inp if inp is not None else "", capture_output=True,
            text=True, timeout=30, cwd=str(tmp_path),
        )
        return Result(proc)
    return _run


DATA = HERE / "data"


@pytest.fixture
def mtl(tmp_path):
    """Run mtl.py with arbitrary --input values and extra args."""
    def _run(dsl, inputs, args=(), cwd=None):
        d = tmp_path / "prog_multi.mtl"
        d.write_text(with_header(dsl), encoding="utf-8")
        cmd = [sys.executable, str(MTL)]
        for i in inputs:
            cmd += ["--input", str(i)]
        cmd += ["--dsl", str(d)] + [str(a) for a in args]
        proc = subprocess.run(
            cmd, input="", capture_output=True, text=True, timeout=30,
            cwd=str(cwd or tmp_path),
        )
        return Result(proc)
    return _run
