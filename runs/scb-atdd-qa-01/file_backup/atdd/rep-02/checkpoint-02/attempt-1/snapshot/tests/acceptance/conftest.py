import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "backup_scheduler.py"

TREE = [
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


def make_tree(base: Path, files=TREE) -> Path:
    for rel in files:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    return base


class Result:
    def __init__(self, proc):
        self.proc = proc
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.lines = [l for l in proc.stdout.split("\n") if l != ""]
        self.events = [json.loads(l) for l in self.lines]

    def of(self, event, job_id=None):
        return [
            e
            for e in self.events
            if e.get("event") == event and (job_id is None or e.get("job_id") == job_id)
        ]

    def eligible_ids(self):
        return [e["job_id"] for e in self.of("JOB_ELIGIBLE")]


@pytest.fixture
def mount(tmp_path):
    return make_tree(tmp_path / "files")


@pytest.fixture
def run(tmp_path):
    def _run(schedule_text, now, mount_path, duration=None, cwd=None):
        sched = tmp_path / "schedule.yaml"
        sched.write_text(schedule_text)
        args = [
            sys.executable,
            str(SCRIPT),
            "--schedule",
            str(sched),
            "--now",
            now,
            "--mount",
            str(mount_path),
        ]
        if duration is not None:
            args += ["--duration", str(duration)]
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(cwd or tmp_path),
            stdin=subprocess.DEVNULL,
        )
        assert proc.returncode == 0, proc.stderr
        return Result(proc)

    return _run
