"""QA round 2 regression tests (public CLI only).

QA failures: glob_case_sensitive, glob_character_class,
glob_doublestar_crosses_dirs, glob_question_mark. In each, QA observed only
4 events (SCHEDULE_PARSED, JOB_ELIGIBLE, JOB_STARTED, JOB_COMPLETED), i.e. no
file in the source tree was visited at all, while 2/4/4/3 file events were
expected.

Round 1 already covered `mount://<dir>` and plain relative sources (both
pass), so the cause is elsewhere. Reproduction: when the source tree contains
directories that are symbolic links (a common way to assemble a fixture
mount), the current directory walk does not descend into them and reports
zero files. The specification says that *every file in the source directory
tree* is processed, so files reachable through a symlinked directory must be
emitted, with their paths relative to the job's `source` as seen through
the link.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30

# name: (job_id, files (relative to the linked tree), patterns,
#        expected {path relative to source: first-matching pattern or None})
CASES = {
    "glob_case_sensitive": (
        "case-test",
        ["report.TXT", "notes.txt"],
        ["src/*.txt"],
        {"src/notes.txt": "src/*.txt", "src/report.TXT": None},
    ),
    "glob_character_class": (
        "charclass-test",
        ["file1.log", "file2.log", "fileA.log", "fileb.log"],
        ["src/file[0-9].log", "src/file[!a-z0-9].log"],
        {"src/file1.log": "src/file[0-9].log",
         "src/file2.log": "src/file[0-9].log",
         "src/fileA.log": "src/file[!a-z0-9].log",
         "src/fileb.log": None},
    ),
    "glob_doublestar_crosses_dirs": (
        "glob-test",
        ["a.tmp", "x/b.tmp", "x/y/c.tmp", "x/y/keep.txt"],
        ["**/*.tmp"],
        {"src/a.tmp": "**/*.tmp", "src/x/b.tmp": "**/*.tmp",
         "src/x/y/c.tmp": "**/*.tmp", "src/x/y/keep.txt": None},
    ),
    "glob_question_mark": (
        "question-test",
        ["a1.txt", "a12.txt", "sub/a3.txt"],
        ["src/a?.txt"],
        {"src/a1.txt": "src/a?.txt", "src/a12.txt": None,
         "src/sub/a3.txt": None},
    ),
}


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

def run(tmp_path, job_id, source, patterns, mount):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(with_destination(
        "version: 1\ntimezone: UTC\njobs:\n"
        f"  - id: {job_id}\n    source: {json.dumps(source)}\n"
        f"    exclude: {json.dumps(patterns)}\n"
        "    when:\n      kind: daily\n      at: \"03:30\"\n"))
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched),
            "--now", "2025-09-10T03:30:00Z", "--duration", "0",
            "--mount", str(mount)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


def check(evs, job_id, expected):
    assert len(evs) == 4 + len(expected), f"Event count mismatch: {evs}"
    assert evs[0]["event"] == "SCHEDULE_PARSED"
    assert evs[1]["event"] == "JOB_ELIGIBLE" and evs[1]["job_id"] == job_id
    assert evs[2]["event"] == "JOB_STARTED"
    files = evs[3:-1]
    assert [e["path"] for e in files] == sorted(expected)
    for e in files:
        assert e["job_id"] == job_id
        pat = expected[e["path"]]
        if pat is None:
            assert e["event"] == "FILE_SELECTED", e
        else:
            assert e["event"] == "FILE_EXCLUDED" and e["pattern"] == pat, e
    done = evs[-1]
    n_exc = sum(p is not None for p in expected.values())
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == len(expected) - n_exc
    assert done["excluded"] == n_exc


@pytest.mark.parametrize("name", sorted(CASES))
def test_glob_through_symlinked_directory(tmp_path, name):
    job_id, files, patterns, expected = CASES[name]
    real = make_tree(tmp_path / "real", files)
    mount = tmp_path / "mnt"
    mount.mkdir()
    os.symlink(str(real), str(mount / "src"), target_is_directory=True)
    evs = run(tmp_path, job_id, "mount://", patterns, mount)
    check(evs, job_id, expected)


@pytest.mark.parametrize("name", sorted(CASES))
def test_glob_through_symlinked_mount_and_source(tmp_path, name):
    # The mount itself and the source directory are symlinks; the walk must
    # still see the files (paths relative to source, not to link targets).
    job_id, files, patterns, expected = CASES[name]
    real = make_tree(tmp_path / "real", files)
    real_mount = tmp_path / "real_mnt" / "jobs"
    real_mount.mkdir(parents=True)
    os.symlink(str(real), str(real_mount / "src"), target_is_directory=True)
    link_mount = tmp_path / "mnt_link"
    os.symlink(str(tmp_path / "real_mnt"), str(link_mount), target_is_directory=True)
    evs = run(tmp_path, job_id, "mount://jobs", patterns, link_mount)
    check(evs, job_id, expected)
