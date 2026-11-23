"""QA round 1 regression tests (public CLI only).

QA failures reproduced here:
- daily_multi_trigger / weekly_multi_trigger: a job whose trigger falls
  several times inside [now, now+duration] must run once per trigger
  (QA expected 43 = 1 + 3*14 events for a daily job over ~48h on the 11-file
  example tree, and 29 = 1 + 2*14 for a weekly job). The program ran it once.
- glob_* cases: QA observed zero file events (only SCHEDULE_PARSED,
  JOB_ELIGIBLE, JOB_STARTED, JOB_COMPLETED), i.e. the source directory tree
  was not walked at all. The glob tests below exercise the four glob
  features on dedicated trees, with the source given both as `mount://...`
  and as a plain path relative to the mount root.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30

EXAMPLE_FILES = [
    "A/B/C/D.py", "A/B/E.bin", "A/F/G.bin", "A/F/H.py", "A/I.py", "A/J.bin",
    "A/K.html", "A/L.md", "M.py", "N.py", "O.md",
]


def make_tree(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    return root



def with_destination(text):
    """Checkpoint 3 makes `destination` required for every job; add
    `destination: backup://` to jobs of this older test that lack one."""
    lines = text.split("\n")
    out = []
    for i, line in enumerate(lines):
        out.append(line)
        if line.startswith("  - id:"):
            block = []
            for nxt in lines[i + 1:]:
                if nxt.startswith("  - ") or (nxt.strip() and not nxt.startswith("    ")):
                    break
                block.append(nxt)
            if not any(b.strip().startswith("destination:") for b in block):
                out.append("    destination: backup://")
    return "\n".join(out)

def run(tmp_path, schedule_text, now, mount, duration):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(with_destination(schedule_text))
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", now,
            "--mount", str(mount), "--duration", str(duration)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


# ---------------------------------------------------------------------------
# Multiple triggers within the window
# ---------------------------------------------------------------------------

def per_run_block(job_id, now_local):
    return [{"event": "JOB_ELIGIBLE", "job_id": job_id, "now_local": now_local},
            {"event": "JOB_STARTED", "job_id": job_id}]


def test_daily_multi_trigger_runs_once_per_trigger(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    sched = ("version: 1\ntimezone: UTC\njobs:\n"
             "  - id: daily-backup\n    source: mount://\n"
             "    when:\n      kind: daily\n      at: \"03:30\"\n")
    # Window 2025-09-10T03:30Z .. 2025-09-12T03:30Z inclusive -> 3 triggers.
    evs = run(tmp_path, sched, "2025-09-10T03:30:00Z", mount, 48)
    assert len(evs) == 1 + 3 * (3 + len(EXAMPLE_FILES))
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"]
    assert [e["now_local"] for e in elig] == [
        "2025-09-10T03:30:00Z", "2025-09-11T03:30:00Z", "2025-09-12T03:30:00Z"]
    assert all(e["job_id"] == "daily-backup" and e["kind"] == "daily" for e in elig)
    assert sum(e["event"] == "JOB_COMPLETED" for e in evs) == 3
    for c in (e for e in evs if e["event"] == "JOB_COMPLETED"):
        assert c["selected"] == len(EXAMPLE_FILES) and c["excluded"] == 0
    # each run block is ELIGIBLE, STARTED, files..., COMPLETED
    kinds = [e["event"] for e in evs[1:]]
    block = (["JOB_ELIGIBLE", "JOB_STARTED"] + ["FILE_SELECTED"] * len(EXAMPLE_FILES)
             + ["JOB_COMPLETED"])
    assert kinds == block * 3


def test_weekly_multi_trigger_runs_once_per_trigger(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    # 2025-09-10 is a Wednesday. Mon/Wed at 03:30 within 7 days:
    # Wed 09-10 03:30 and Mon 09-15 03:30 (Wed 09-17 03:30 is past the window).
    sched = ("version: 1\ntimezone: UTC\njobs:\n"
             "  - id: weekly-backup\n    source: mount://\n"
             "    when:\n      kind: weekly\n      at: \"03:30\"\n"
             "      days: [\"Mon\", \"Wed\"]\n")
    evs = run(tmp_path, sched, "2025-09-10T03:30:00Z", mount, 24 * 6)
    assert len(evs) == 1 + 2 * (3 + len(EXAMPLE_FILES))
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"]
    assert [e["now_local"] for e in elig] == [
        "2025-09-10T03:30:00Z", "2025-09-15T03:30:00Z"]
    assert all(e["kind"] == "weekly" for e in elig)


def test_multi_trigger_in_non_utc_timezone(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    sched = ("version: 1\ntimezone: America/New_York\njobs:\n"
             "  - id: ny\n    source: mount://\n"
             "    when:\n      kind: daily\n      at: \"23:00\"\n")
    # 23:00 EDT == 03:00Z next day. Window 2025-09-10T00:00Z .. +72h, i.e.
    # 2025-09-09T20:00-04:00 .. 2025-09-12T20:00-04:00.
    evs = run(tmp_path, sched, "2025-09-10T00:00:00Z", mount, 72)
    elig = [e["now_local"] for e in evs if e["event"] == "JOB_ELIGIBLE"]
    assert elig == ["2025-09-09T23:00:00-04:00", "2025-09-10T23:00:00-04:00",
                    "2025-09-11T23:00:00-04:00"]


# ---------------------------------------------------------------------------
# Glob features on dedicated trees
# ---------------------------------------------------------------------------

GLOB_CASES = {
    # name: (files, patterns, expected {path: pattern-or-None})
    "case_sensitive": (
        ["data/report.TXT", "data/notes.txt"],
        ["*.txt"],
        {"notes.txt": "*.txt", "report.TXT": None},
    ),
    "character_class": (
        ["data/file1.log", "data/file2.log", "data/fileA.log", "data/fileb.log"],
        ["file[0-9].log", "file[!a-z0-9].log"],
        {"file1.log": "file[0-9].log", "file2.log": "file[0-9].log",
         "fileA.log": "file[!a-z0-9].log", "fileb.log": None},
    ),
    "doublestar_crosses_dirs": (
        ["data/a.tmp", "data/x/b.tmp", "data/x/y/c.tmp", "data/x/y/keep.txt"],
        ["**/*.tmp"],
        {"a.tmp": "**/*.tmp", "x/b.tmp": "**/*.tmp", "x/y/c.tmp": "**/*.tmp",
         "x/y/keep.txt": None},
    ),
    "question_mark": (
        ["data/a1.txt", "data/a12.txt", "data/sub/a3.txt"],
        ["a?.txt"],
        {"a1.txt": "a?.txt", "a12.txt": None, "sub/a3.txt": None},
    ),
}


def glob_schedule(source, patterns):
    return ("version: 1\ntimezone: UTC\njobs:\n"
            f"  - id: glob-test\n    source: {json.dumps(source)}\n"
            f"    exclude: {json.dumps(patterns)}\n"
            "    when:\n      kind: daily\n      at: \"03:30\"\n")


def check_glob(evs, expected):
    files = [e for e in evs if e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED")]
    assert len(evs) == 4 + len(expected)
    assert [e["path"] for e in files] == sorted(expected)
    for e in files:
        pat = expected[e["path"]]
        if pat is None:
            assert e["event"] == "FILE_SELECTED", e
        else:
            assert e["event"] == "FILE_EXCLUDED" and e["pattern"] == pat, e


@pytest.mark.parametrize("name", sorted(GLOB_CASES))
def test_glob_with_mount_scheme_source(tmp_path, name):
    files, patterns, expected = GLOB_CASES[name]
    mount = make_tree(tmp_path / "mnt", files)
    evs = run(tmp_path, glob_schedule("mount://data", patterns),
              "2025-09-10T03:30:00Z", mount, 0)
    check_glob(evs, expected)


@pytest.mark.parametrize("name", sorted(GLOB_CASES))
def test_glob_with_plain_relative_source(tmp_path, name):
    # Hypothesis for QA's zero-file output: a source given as a plain path
    # (no `mount://` prefix) must still be resolved under the --mount root,
    # not against the process working directory.
    files, patterns, expected = GLOB_CASES[name]
    mount = make_tree(tmp_path / "mnt", files)
    evs = run(tmp_path, glob_schedule("data", patterns),
              "2025-09-10T03:30:00Z", mount, 0)
    check_glob(evs, expected)
