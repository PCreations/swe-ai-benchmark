import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
import os
PROGRAM = Path(os.environ.get("BS_PROGRAM", REPO_ROOT / "backup_scheduler.py"))

EXAMPLE_TREE = [
    "A/B/C/D.py",
    "A/B/E.bin",
    "A/F/G.bin",
    "A/F/H.py",
    "A/I.py",
    "A/J.bin",
    "A/K.html",
    "A/L.md",
    "M.py",
    "N.py",
    "O.md",
]


def make_tree(root: Path, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content of " + rel)
    return root


class Runner:
    def __init__(self, tmp_path: Path):
        self.tmp_path = tmp_path
        self.mount = make_tree(tmp_path / "files", EXAMPLE_TREE)

    def run(self, schedule_text, now, duration=None, mount=None, cwd=None, backup=None):
        sched = self.tmp_path / "schedule.yaml"
        sched.write_text(schedule_text)
        args = [sys.executable, str(PROGRAM), "--schedule", str(sched), "--now", now]
        if duration is not None:
            args += ["--duration", str(duration)]
        args += ["--mount", str(mount if mount is not None else self.mount)]
        if backup is not None:
            args += ["--backup", str(backup)]
        proc = subprocess.run(
            args,
            cwd=str(cwd or self.tmp_path),
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        return proc

    def events(self, *a, **kw):
        proc = self.run(*a, **kw)
        assert proc.stdout.endswith("\n"), repr(proc.stdout)
        lines = proc.stdout.splitlines()
        return [json.loads(line) for line in lines]


@pytest.fixture
def runner(tmp_path):
    return Runner(tmp_path)
