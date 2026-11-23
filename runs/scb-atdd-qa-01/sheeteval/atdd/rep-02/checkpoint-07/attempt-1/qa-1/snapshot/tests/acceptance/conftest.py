import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from xlsx_builder import table, write_xlsx  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "sheeteval.py"
TIMEOUT = 50


class Result:
    def __init__(self, proc: subprocess.CompletedProcess):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr

    def __repr__(self):
        return f"<rc={self.returncode} stdout={self.stdout!r} stderr={self.stderr!r}>"


def run_cli(*args, cwd=None) -> Result:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("PYTHONWARNINGS", None)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *[str(a) for a in args]],
        cwd=str(cwd or REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    return Result(proc)


def build_key(
    path,
    graded,
    checklists,
    manifest=None,
    include_manifest=True,
):
    """Create an answer-key workbook.

    graded: list of (sheet_name, cells, comments)
    checklists: dict sheet_name -> 2-D rows (including header row); sheets
        omitted from this dict get no _Checklist sheet.
    manifest: 2-D rows (including header). Defaults to [["name"], *names].
    """
    sheets = []
    if include_manifest:
        if manifest is None:
            manifest = [["name"]] + [[name] for name, _, _ in graded]
        sheets.append(("EvalManifest", table(manifest), {}))
    for name, rows in checklists.items():
        sheets.append((f"{name}_Checklist", table(rows), {}))
    sheets.extend(graded)
    write_xlsx(path, sheets)
    return path


def build_submission(path, graded):
    """graded: list of (sheet_name, cells)."""
    write_xlsx(path, [(name, cells, {}) for name, cells in graded])
    return path


@pytest.fixture
def cli():
    return run_cli
