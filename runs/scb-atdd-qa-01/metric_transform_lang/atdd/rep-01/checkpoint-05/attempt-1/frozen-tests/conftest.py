import json
import os
import subprocess
import sys

from _mtl_version import versioned
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

BASE_CSV = """timestamp,location,item,price,quantity,unit,category
2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit
2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit
2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable
2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit
2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy
"""


class Result:
    def __init__(self, proc):
        self.code = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run(tmp_path):
    def _run(dsl, csv=BASE_CSV, args=(), dsl_stdin=False, csv_path=None, dsl_path=None):
        if csv_path is None:
            csv_path = tmp_path / "events.csv"
            csv_path.write_text(csv, encoding="utf-8")
        cmd = [sys.executable, str(MTL), "--input", str(csv_path)]
        stdin = None
        if dsl_stdin:
            cmd += ["--dsl", "-"]
            stdin = versioned(dsl)
        else:
            if dsl_path is None:
                dsl_path = tmp_path / "prog.mtl"
                dsl_path.write_text(versioned(dsl), encoding="utf-8")
            cmd += ["--dsl", str(dsl_path)]
        cmd += list(args)
        proc = subprocess.run(
            cmd,
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(tmp_path),
        )
        return Result(proc)

    return _run
