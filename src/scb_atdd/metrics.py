"""Structural quality metrics on PRODUCTION code only, identically for both arms.

Upstream computes erosion/verbosity with ``uvx scb-check==0.1.3 check --report
--include-all <snapshot>`` (slop-code-bench metrics/checkpoint/driver.py), which
also scores test files. Arm B always has ``tests/acceptance/``, and arm A may
write tests spontaneously. To avoid scoring tests, we run the same tool and
version on a COPY of each snapshot from which test files are removed by one
rule applied to both arms:

* any path with a ``tests`` or ``test`` directory component;
* any file named ``test_*.py``, ``*_test.py`` or ``conftest.py``.

scb-check is static analysis (no agent code is executed). Results are cached
next to the snapshot as ``quality.json`` (idempotent; recomputed only if absent).
"""

from __future__ import annotations

import fnmatch
import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

from scb_atdd.telemetry import atomic_write_text

SCB_CHECK_VERSION = "0.1.3"  # upstream SCB_CHECK_VERSION
TEST_DIR_NAMES = frozenset({"tests", "test"})
TEST_FILE_GLOBS = ("test_*.py", "*_test.py", "conftest.py")
QUALITY_FIELDS = ("erosion", "verbosity", "cog_erosion", "total_loc", "clone_loc", "verbosity_flagged_loc",
                  "trivial_wrappers", "total_functions", "high_cc_functions", "high_cog_functions", "files_scanned")


def is_test_path(rel: str) -> bool:
    parts = Path(rel).parts
    if any(p in TEST_DIR_NAMES for p in parts[:-1]):
        return True
    return any(fnmatch.fnmatch(parts[-1], g) for g in TEST_FILE_GLOBS)


def production_copy(snapshot: Path, dest: Path) -> list[str]:
    """Copy the snapshot without test files and without virtualenvs/installed packages (any venv
    name: directories holding pyvenv.cfg, and any site-packages). Returns the removed test paths."""
    from scb_atdd.acceptance import _venv_dirs
    venvs = _venv_dirs(snapshot)
    removed = []
    for p in sorted(snapshot.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(snapshot).as_posix()
        if any(rel.startswith(v + "/") for v in venvs) or "site-packages" in Path(rel).parts:
            continue
        if is_test_path(rel):
            removed.append(rel)
            continue
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest / rel)
    dest.mkdir(parents=True, exist_ok=True)
    return removed


def run_scb_check(target: Path, *, parent_env: Mapping[str, str] | None = None, timeout: float = 600,
                  command: list[str] | None = None) -> tuple[dict | None, str | None]:
    from scb_atdd.official_eval import evaluator_env  # credential-free environment
    env = evaluator_env(dict(os.environ if parent_env is None else parent_env), Path("."))
    env.pop("SCBENCH_PROBLEMS_PATH", None)
    argv = (command or ["uvx", f"scb-check=={SCB_CHECK_VERSION}", "check", "--report", "--include-all"]) + [str(target)]
    try:
        proc = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"scb-check failed to run: {type(exc).__name__}"
    if proc.returncode != 0:
        return None, f"scb-check exit {proc.returncode}: {proc.stderr[-300:]}"
    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError:
        return None, "scb-check output is not JSON"


def compute_quality(snapshot: Path, out_path: Path, *, force: bool = False, **kw) -> dict:
    """Production-only scb-check metrics for one submitted snapshot (cached)."""
    if out_path.exists() and not force:
        return json.loads(out_path.read_text())
    with tempfile.TemporaryDirectory(prefix="scb-quality-") as tmp:
        prod = Path(tmp) / "production"
        removed = production_copy(snapshot, prod)
        report, err = run_scb_check(prod, **kw)
    result = {"status": "ok" if report is not None else "error", "error": err,
              "scb_check_version": SCB_CHECK_VERSION, "removed_test_files": removed,
              "metrics": {k: (report or {}).get(k) for k in QUALITY_FIELDS}}
    if report is not None:  # never cache an error: a later pass may succeed
        atomic_write_text(out_path, json.dumps(result, indent=2, sort_keys=True))
    return result
