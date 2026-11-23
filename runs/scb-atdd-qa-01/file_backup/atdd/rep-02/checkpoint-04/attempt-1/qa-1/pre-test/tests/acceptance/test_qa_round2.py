"""Acceptance tests reproducing QA round 2 failures (glob_* hidden cases).

QA again observed, for the four glob cases (case_sensitive, character_class,
doublestar_crosses_dirs, question_mark), jobs that were due but produced *no*
file events at all: 4 events (SCHEDULE_PARSED, JOB_ELIGIBLE, JOB_STARTED,
JOB_COMPLETED) instead of 4 + <number of files>.  Glob matching cannot cause
this (excluded files still emit FILE_EXCLUDED), and round 1 ruled out symlinked
directories, so the program must be looking for the source tree in the wrong
place.  These cases use their own, custom file trees (not the shared example
tree), which points to how the source directory is located:

1. A relative ``--mount`` that does not exist relative to the process working
   directory but does exist next to the schedule file (the layout of the
   spec's Example 1: ``schedule.yaml`` and ``files/`` side by side).  The tree
   must still be found.
2. ``--mount`` omitted: the mount root must then be found next to the schedule
   file even when the working directory is elsewhere.
3. A ``source`` that is a plain absolute filesystem path (no ``mount://``
   scheme) must be used as-is rather than being re-rooted under the mount.

Every scenario uses the exact file trees / patterns of the four QA cases and
checks the full event count, as QA's assertions do.
"""
import json
import subprocess
import sys

import pytest

from conftest import SCRIPT, Result, make_tree

GLOB_CASES = {
    # name: (job id, files, exclude, expected {path: pattern} for excluded)
    "glob_case_sensitive": (
        "case-test",
        ["data/Report.TXT", "data/notes.txt"],
        ["**/*.txt"],
        {"data/notes.txt": "**/*.txt"},
    ),
    "glob_character_class": (
        "charclass-test",
        ["logs/a1.log", "logs/b2.log", "logs/c3.log", "logs/d4.log"],
        ["**/[abc]?.log"],
        {"logs/a1.log": "**/[abc]?.log", "logs/b2.log": "**/[abc]?.log", "logs/c3.log": "**/[abc]?.log"},
    ),
    "glob_doublestar_crosses_dirs": (
        "glob-test",
        ["src/a/b/c/deep.tmp", "src/a/keep.py", "src/top.tmp", "src/x/y.tmp"],
        ["src/**/*.tmp"],
        {"src/a/b/c/deep.tmp": "src/**/*.tmp", "src/top.tmp": "src/**/*.tmp", "src/x/y.tmp": "src/**/*.tmp"},
    ),
    "glob_question_mark": (
        "question-test",
        ["docs/f1.md", "docs/f22.md", "docs/g.md"],
        ["docs/f?.md"],
        {"docs/f1.md": "docs/f?.md"},
    ),
}


def schedule(job_id, exclude, source="mount://"):
    return (
        "version: 1\n"
        "timezone: UTC\n"
        "jobs:\n"
        f"  - id: {job_id}\n"
        f"    source: {json.dumps(source)}\n"
        "    destination: backup://\n"
        f"    exclude: {json.dumps(exclude)}\n"
        "    when:\n"
        "      kind: daily\n"
        '      at: "03:30"\n'
    )


def invoke(sched_path, cwd, mount=None):
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched_path),
            "--now", "2025-09-10T03:30:00Z", "--duration", "1"]
    if mount is not None:
        args += ["--mount", str(mount)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=30,
                          cwd=str(cwd), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return Result(proc)


def check(r, job_id, files, expected_exc):
    assert len(r.events) == 4 + len(files), r.stdout
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}
    file_events = [e for e in r.events if e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED")]
    assert [e["path"] for e in file_events] == sorted(files)
    assert all(e["job_id"] == job_id for e in file_events)
    assert {e["path"]: e["pattern"] for e in r.of("FILE_EXCLUDED")} == expected_exc
    assert r.of("JOB_COMPLETED")[0] == {
        "event": "JOB_COMPLETED", "job_id": job_id,
        "selected": len(files) - len(expected_exc), "excluded": len(expected_exc),
    }


def layout(tmp_path):
    """case/ holds schedule.yaml and files/; elsewhere/ is an unrelated cwd."""
    case = tmp_path / "case"
    case.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    return case, elsewhere


@pytest.mark.parametrize("case", sorted(GLOB_CASES))
def test_relative_mount_next_to_schedule(tmp_path, case):
    job_id, files, exclude, expected = GLOB_CASES[case]
    case_dir, elsewhere = layout(tmp_path)
    make_tree(case_dir / "files", files)
    sched = case_dir / "schedule.yaml"
    sched.write_text(schedule(job_id, exclude))
    r = invoke(sched, cwd=elsewhere, mount="files")
    check(r, job_id, files, expected)


@pytest.mark.parametrize("case", sorted(GLOB_CASES))
def test_mount_omitted_uses_schedule_directory(tmp_path, case):
    job_id, files, exclude, expected = GLOB_CASES[case]
    case_dir, elsewhere = layout(tmp_path)
    make_tree(case_dir / "files", files)
    sched = case_dir / "schedule.yaml"
    sched.write_text(schedule(job_id, exclude, source="mount://files"))
    r = invoke(sched, cwd=elsewhere)
    check(r, job_id, files, expected)


@pytest.mark.parametrize("case", sorted(GLOB_CASES))
def test_absolute_plain_source_used_as_is(tmp_path, case):
    job_id, files, exclude, expected = GLOB_CASES[case]
    case_dir, elsewhere = layout(tmp_path)
    tree = make_tree(tmp_path / "tree", files)
    mount = make_tree(tmp_path / "mnt", ["unrelated.txt"])
    sched = case_dir / "schedule.yaml"
    sched.write_text(schedule(job_id, exclude, source=str(tree)))
    r = invoke(sched, cwd=elsewhere, mount=mount)
    check(r, job_id, files, expected)
