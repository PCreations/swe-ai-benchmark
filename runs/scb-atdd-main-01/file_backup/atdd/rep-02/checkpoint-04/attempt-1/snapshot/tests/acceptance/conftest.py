import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PROGRAM = REPO_ROOT / "backup_scheduler.py"

EXAMPLE_FILES = [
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


OPTIONAL_COMPLETED_FIELDS = ("files_skipped_unchanged", "dest_state_files")


def make_tree(root: Path, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content of " + rel + "\n")
    return root


class Result:
    def __init__(self, proc):
        self.proc = proc
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.lines = [l for l in proc.stdout.split("\n")]
        assert self.stdout == "" or self.stdout.endswith("\n"), "output must be newline-terminated"
        self.raw_events = [json.loads(l) for l in self.stdout.splitlines() if l.strip()]
        # Checkpoint 3 allows JOB_COMPLETED to carry incremental-backup counters;
        # earlier-checkpoint tests compare events without them.
        self.events = []
        for e in self.raw_events:
            if e.get("event") == "JOB_COMPLETED":
                e = {k: v for k, v in e.items() if k not in OPTIONAL_COMPLETED_FIELDS}
            self.events.append(e)

    def of(self, event, job_id=None):
        return [
            e for e in self.events
            if e.get("event") == event and (job_id is None or e.get("job_id") == job_id)
        ]


@pytest.fixture
def run(tmp_path):
    def _run(schedule_text, now, duration=None, mount=None, files=None, cwd=None,
             backup=None):
        sched = tmp_path / "schedule.yaml"
        sched.write_text(schedule_text)
        if mount is None:
            mount = make_tree(tmp_path / "files", EXAMPLE_FILES if files is None else files)
        args = [sys.executable, str(PROGRAM), "--schedule", str(sched), "--now", now,
                "--mount", str(mount)]
        if duration is not None:
            args += ["--duration", str(duration)]
        if backup is not None:
            args += ["--backup", str(backup)]
        proc = subprocess.run(
            args, capture_output=True, text=True, timeout=30,
            cwd=str(cwd or tmp_path), stdin=subprocess.DEVNULL,
        )
        return Result(proc)
    return _run
