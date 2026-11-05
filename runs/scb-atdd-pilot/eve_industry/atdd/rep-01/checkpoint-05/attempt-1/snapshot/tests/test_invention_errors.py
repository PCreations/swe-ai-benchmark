"""Extra tests for invention CLI error handling."""
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SDE = os.path.join(ROOT, "tests", "acceptance", "sde")


def run(*args):
    return subprocess.run(
        [sys.executable, os.path.join(ROOT, "industry.py"), *args],
        capture_output=True, text=True, timeout=300,
    )


def test_tech1_item_is_rejected():
    r = run("invention", "Nuclear L", "--sde", SDE)
    assert r.returncode != 0
    assert "cannot be invented" in r.stderr


def test_skill_out_of_range_is_rejected():
    r = run("invention", "Barrage L", "--sde", SDE, "--skill", "6")
    assert r.returncode != 0
