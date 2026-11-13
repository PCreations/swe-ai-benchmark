import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"
TIMEOUT = 30

HEADER = "timestamp,location,item,price,quantity,unit,category"

# Base dataset used by most tests (all timestamps in UTC with Z).
BASE_ROWS = [
    "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
    "2025-09-14T08:30:00Z,Paris,banana,0.5,6,kg,fruit",
    "2025-09-14T08:45:00Z,Lyon,carrot,2.0,1,kg,vegetable",
    "2025-09-14T09:10:00Z,Lyon,apple,1.0,4,kg,fruit",
    "2025-09-14T09:50:00Z,Paris,milk,3.0,3,l,dairy",
]
BASE_CSV = HEADER + "\n" + "\n".join(BASE_ROWS) + "\n"


VERSION_HEADER = "mtl_version 1.5\n"


def versioned(dsl):
    """Prepend the mandatory (Part 5) version header unless one is present."""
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
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def json(self):
        return json.loads(self.stdout)


@pytest.fixture
def run_mtl(tmp_path):
    def _run(dsl, csv=BASE_CSV, args=None, stdin_dsl=False, raw_csv_path=None,
             raw_dsl_path=None):
        csv_path = raw_csv_path
        if csv_path is None:
            csv_path = tmp_path / "events.csv"
            csv_path.write_text(csv, encoding="utf-8")
        cmd = [sys.executable, str(MTL), "--input", str(csv_path)]
        stdin = None
        if stdin_dsl:
            cmd += ["--dsl", "-"]
            stdin = versioned(dsl)
        elif raw_dsl_path is not None:
            cmd += ["--dsl", str(raw_dsl_path)]
        else:
            dsl_path = tmp_path / "pipeline.mtl"
            dsl_path.write_text(versioned(dsl), encoding="utf-8")
            cmd += ["--dsl", str(dsl_path)]
        if args:
            cmd += list(args)
        proc = subprocess.run(
            cmd,
            input=stdin if stdin is not None else "",
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            cwd=str(tmp_path),
        )
        return Result(proc)

    return _run


def assert_error(res, code, type_name):
    assert res.returncode == code, (res.returncode, res.stdout, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, res.stderr
    parts = lines[0].split(":", 2)
    assert len(parts) == 3, lines[0]
    assert parts[0] == "ERROR"
    assert parts[1].lower() == type_name
