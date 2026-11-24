"""QA round 1 (checkpoint 3): empty `branches` array must be MALFORMED_STEP."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "etl_pipeline.py"


def _check(payload, path, execute=True):
    args = ["--execute"] if execute else []
    proc = subprocess.run([sys.executable, str(PROGRAM), *args],
                          input=json.dumps(payload), capture_output=True,
                          text=True, cwd=str(ROOT), timeout=30)
    code = proc.returncode
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        out = None
    assert out is not None, f"stdout not JSON: {proc.stdout!r} stderr={proc.stderr!r}"
    assert out.get("status") == "error", out
    assert code != 0, out
    assert out["error_code"] == "MALFORMED_STEP", out
    assert out["message"].startswith("ETL_ERROR:"), out
    assert out["path"] == path, out


@pytest.mark.parametrize("execute", [True, False])
def test_empty_branches_top_level(execute):
    payload = {
        "pipeline": {"steps": [
            {"op": "branch", "branches": [], "merge": {"strategy": "concat"}},
        ]},
        "dataset": [{"id": 1, "price": 10}],
    }
    _check(payload, "pipeline.steps[0].branches", execute=execute)


def test_empty_branches_without_merge():
    payload = {
        "pipeline": {"steps": [{"op": "branch", "branches": []}]},
        "dataset": [{"id": 1}],
    }
    _check(payload, "pipeline.steps[0].branches")


def test_empty_branches_nested():
    payload = {
        "pipeline": {"steps": [
            {"op": "limit", "n": 5},
            {"op": "branch", "branches": [
                {"id": "a", "when": "otherwise",
                 "steps": [{"op": "branch", "branches": []}]},
            ]},
        ]},
        "dataset": [{"id": 1}],
    }
    _check(payload, "pipeline.steps[1].branches[0].steps[0].branches")
