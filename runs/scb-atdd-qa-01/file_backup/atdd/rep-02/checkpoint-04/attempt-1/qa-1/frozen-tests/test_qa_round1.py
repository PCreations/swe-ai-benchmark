"""Acceptance tests reproducing QA round 1 failures.

1. daily_multi_trigger / weekly_multi_trigger: when a job's trigger time occurs
   several times inside the [now, now+duration] window, the job must run once
   per occurrence (JOB_ELIGIBLE, JOB_STARTED, file events, JOB_COMPLETED each
   time), not only for the first occurrence.

2. glob_* cases: QA observed jobs that were due but emitted *no* file events at
   all (4 events: SCHEDULE_PARSED, JOB_ELIGIBLE, JOB_STARTED, JOB_COMPLETED)
   on custom file trees.  The only way the program yields zero files for an
   existing source is that the directory walk misses them; the walk currently
   does not descend into symlinked sub-directories.  "For every file in the
   source directory tree" includes files reachable through such directories.
   Plain-tree variants are kept as regression guards for the glob features.
"""
import json
import os

import pytest

from conftest import TREE, make_tree


def single_job(when, exclude=None, source="mount://", job_id="j"):
    return (
        "version: 1\n"
        "timezone: UTC\n"
        "jobs:\n"
        f"  - id: {job_id}\n"
        f"    source: {source}\n"
        "    destination: backup://\n"
        f"    exclude: {json.dumps(exclude or [])}\n"
        "    when:\n" + "".join(f"      {k}: {v}\n" for k, v in when.items())
    )


def runs(r, job_id="j"):
    """Split events of job_id into per-run blocks starting at JOB_ELIGIBLE."""
    blocks = []
    for e in r.events[1:]:
        if e.get("job_id") != job_id:
            continue
        if e["event"] == "JOB_ELIGIBLE":
            blocks.append([])
        blocks[-1].append(e)
    return blocks


def check_full_run(block, job_id, kind, now_local, n_files):
    assert block[0] == {"event": "JOB_ELIGIBLE", "job_id": job_id, "kind": kind, "now_local": now_local}
    assert block[1]["event"] == "JOB_STARTED"
    files = block[2:-1]
    assert [e["event"] for e in files] == ["FILE_SELECTED"] * n_files
    assert [e["path"] for e in files] == sorted(TREE)
    assert block[-1] == {"event": "JOB_COMPLETED", "job_id": job_id, "selected": n_files, "excluded": 0}


# ------------------------------------------------------------ multi trigger


def test_daily_multi_trigger_runs_once_per_occurrence(run, mount):
    sched = single_job({"kind": "daily", "at": '"03:30"'}, job_id="daily-backup")
    # 03:30 on 10th, 11th and 12th (end bound inclusive)
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=48)
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}
    assert len(r.events) == 1 + 3 * (3 + len(TREE))
    blocks = runs(r, "daily-backup")
    assert [b[0]["now_local"] for b in blocks] == [
        "2025-09-10T03:30:00Z",
        "2025-09-11T03:30:00Z",
        "2025-09-12T03:30:00Z",
    ]
    for b in blocks:
        check_full_run(b, "daily-backup", "daily", b[0]["now_local"], len(TREE))


def test_daily_multi_trigger_not_starting_at_now(run, mount):
    sched = single_job({"kind": "daily", "at": '"12:00"'})
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=30)
    assert [e["now_local"] for e in r.of("JOB_ELIGIBLE")] == ["2025-09-10T12:00:00Z"]
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=36)
    assert [e["now_local"] for e in r.of("JOB_ELIGIBLE")] == [
        "2025-09-10T12:00:00Z",
        "2025-09-11T12:00:00Z",
    ]
    assert len(r.of("JOB_STARTED")) == 2
    assert len(r.of("JOB_COMPLETED")) == 2
    assert len(r.of("FILE_SELECTED")) == 2 * len(TREE)


def test_weekly_multi_trigger_runs_once_per_occurrence(run, mount):
    # 2025-09-10 is a Wednesday; next Monday is 2025-09-15
    sched = single_job({"kind": "weekly", "at": '"03:30"', "days": '["Mon", "Wed"]'}, job_id="weekly-backup")
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=120)
    assert len(r.events) == 1 + 2 * (3 + len(TREE))
    blocks = runs(r, "weekly-backup")
    assert [b[0]["now_local"] for b in blocks] == ["2025-09-10T03:30:00Z", "2025-09-15T03:30:00Z"]
    for b in blocks:
        check_full_run(b, "weekly-backup", "weekly", b[0]["now_local"], len(TREE))


def test_weekly_multi_trigger_two_weeks_inclusive_end(run, mount):
    sched = single_job({"kind": "weekly", "at": '"03:30"', "days": '["wed"]'})
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=168)
    assert [e["now_local"] for e in r.of("JOB_ELIGIBLE")] == [
        "2025-09-10T03:30:00Z",
        "2025-09-17T03:30:00Z",
    ]
    assert len(r.of("JOB_COMPLETED")) == 2


# ------------------------------------------------------------ glob cases


GLOB_CASES = {
    # name: (files, exclude, expected {path: pattern} for excluded)
    "case_sensitive": (
        ["data/Report.TXT", "data/notes.txt"],
        ["**/*.txt"],
        {"data/notes.txt": "**/*.txt"},
    ),
    "character_class": (
        ["logs/a1.log", "logs/b2.log", "logs/c3.log", "logs/d4.log"],
        ["**/[abc]?.log"],
        {"logs/a1.log": "**/[abc]?.log", "logs/b2.log": "**/[abc]?.log", "logs/c3.log": "**/[abc]?.log"},
    ),
    "doublestar_crosses_dirs": (
        ["src/a/b/c/deep.tmp", "src/a/keep.py", "src/top.tmp", "src/x/y.tmp"],
        ["src/**/*.tmp"],
        {"src/a/b/c/deep.tmp": "src/**/*.tmp", "src/top.tmp": "src/**/*.tmp", "src/x/y.tmp": "src/**/*.tmp"},
    ),
    "question_mark": (
        ["docs/f1.md", "docs/f22.md", "docs/g.md"],
        ["docs/f?.md"],
        {"docs/f1.md": "docs/f?.md"},
    ),
}


def build(tmp_path, files, symlinked):
    """Create mount with files.  If symlinked, each top-level directory of the
    mount is a symlink to a real directory stored outside the mount."""
    mount = tmp_path / "mnt"
    mount.mkdir()
    if not symlinked:
        make_tree(mount, files)
        return mount
    real = tmp_path / "real"
    make_tree(real, files)
    for top in sorted({f.split("/")[0] for f in files}):
        os.symlink(os.path.join("..", "real", top), mount / top, target_is_directory=True)
    return mount


@pytest.mark.parametrize("symlinked", [False, True], ids=["plain", "symlinked_dirs"])
@pytest.mark.parametrize("case", sorted(GLOB_CASES))
def test_glob_cases_list_every_file(run, tmp_path, case, symlinked):
    files, exclude, expected_exc = GLOB_CASES[case]
    mount = build(tmp_path, files, symlinked)
    sched = single_job({"kind": "daily", "at": '"03:30"'}, exclude=exclude, job_id="glob-test")
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert len(r.events) == 4 + len(files), r.stdout
    file_events = [e for e in r.events if e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED")]
    assert [e["path"] for e in file_events] == sorted(files)
    exc = {e["path"]: e["pattern"] for e in r.of("FILE_EXCLUDED")}
    assert exc == expected_exc
    done = r.of("JOB_COMPLETED")[0]
    assert done["selected"] == len(files) - len(expected_exc)
    assert done["excluded"] == len(expected_exc)
