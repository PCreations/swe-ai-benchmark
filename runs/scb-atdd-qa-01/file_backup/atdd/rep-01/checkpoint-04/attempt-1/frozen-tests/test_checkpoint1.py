"""Acceptance tests for checkpoint 1 of backup_scheduler.py.

Tests only use the public CLI: `python backup_scheduler.py ...`.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30

# File tree from Example 1 of the specification.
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


def make_tree(root: Path, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel in files:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("content of " + rel)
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

def run(tmp_path, schedule_text, now, mount, duration=None, cwd=None):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(with_destination(schedule_text))
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", now,
            "--mount", str(mount)]
    if duration is not None:
        args += ["--duration", str(duration)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(cwd or tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
    return proc.stdout


def parse_lines(stdout):
    assert stdout.endswith("\n"), "output must be newline-terminated"
    lines = stdout[:-1].split("\n")
    return [json.loads(line) for line in lines]


def events(stdout):
    return parse_lines(stdout)


def eligible_ids(evs):
    return [e["job_id"] for e in evs if e["event"] == "JOB_ELIGIBLE"]


def job_events(evs, job_id):
    return [e for e in evs if e.get("job_id") == job_id]


def file_events(evs, job_id):
    return [e for e in evs
            if e.get("job_id") == job_id and e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED")]


def daily_job(job_id, at="03:30", source="mount://", exclude=None, extra=""):
    exc = "" if exclude is None else f"    exclude: {json.dumps(exclude)}\n"
    return (
        f"  - id: {job_id}\n"
        f"    source: {source}\n"
        f"{exc}"
        f"    when:\n"
        f"      kind: daily\n"
        f"      at: \"{at}\"\n"
        f"{extra}"
    )


def schedule(jobs_text, timezone="UTC"):
    tz = "" if timezone is None else f"timezone: {timezone}\n"
    return f"version: 1\n{tz}jobs:\n{jobs_text}"


EXAMPLE1_SCHEDULE = """version: 1
timezone: UTC
jobs:
  - id: job-root
    source: mount://
    exclude: ["A/*", "*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
  - id: job-subdir
    source: mount://A/B
    exclude: ["*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
"""


# ---------------------------------------------------------------------------
# Example 1 (full expected output)
# ---------------------------------------------------------------------------

def test_example1_full_output(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    out = run(tmp_path, EXAMPLE1_SCHEDULE, "2025-09-10T03:30:00Z", mount, duration=1)
    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 2},
        {"event": "JOB_ELIGIBLE", "job_id": "job-root", "kind": "daily", "now_local": "2025-09-10T03:30:00Z"},
        {"event": "JOB_STARTED", "job_id": "job-root", "exclude_count": 3},
        {"event": "FILE_SELECTED", "job_id": "job-root", "path": "A/B/C/D.py"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/B/E.bin", "pattern": "**/*.bin"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/F/G.bin", "pattern": "**/*.bin"},
        {"event": "FILE_SELECTED", "job_id": "job-root", "path": "A/F/H.py"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/I.py", "pattern": "A/*"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/J.bin", "pattern": "A/*"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/K.html", "pattern": "A/*"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "A/L.md", "pattern": "A/*"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "M.py", "pattern": "*.py"},
        {"event": "FILE_EXCLUDED", "job_id": "job-root", "path": "N.py", "pattern": "*.py"},
        {"event": "FILE_SELECTED", "job_id": "job-root", "path": "O.md"},
        {"event": "JOB_COMPLETED", "job_id": "job-root", "selected": 3, "excluded": 8},
        {"event": "JOB_ELIGIBLE", "job_id": "job-subdir", "kind": "daily", "now_local": "2025-09-10T03:30:00Z"},
        {"event": "JOB_STARTED", "job_id": "job-subdir", "exclude_count": 2},
        {"event": "FILE_SELECTED", "job_id": "job-subdir", "path": "C/D.py"},
        {"event": "FILE_EXCLUDED", "job_id": "job-subdir", "path": "E.bin", "pattern": "**/*.bin"},
        {"event": "JOB_COMPLETED", "job_id": "job-subdir", "selected": 1, "excluded": 1},
    ]
    evs = events(out)
    # Compare required fields only (extra fields are tolerated).
    assert len(evs) == len(expected), out
    for got, exp in zip(evs, expected):
        for k, v in exp.items():
            assert got.get(k) == v, f"expected {exp}, got {got}"


def test_output_is_compact_json_lines(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    out = run(tmp_path, EXAMPLE1_SCHEDULE, "2025-09-10T03:30:00Z", mount, duration=1)
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"), ensure_ascii=False), line
        assert ": " not in line and ", " not in line


def test_relative_mount_path(tmp_path):
    make_tree(tmp_path / "files", EXAMPLE_FILES)
    out = run(tmp_path, EXAMPLE1_SCHEDULE, "2025-09-10T03:30:00Z", "files",
              duration=1, cwd=tmp_path)
    evs = events(out)
    sub = file_events(evs, "job-subdir")
    assert [e["path"] for e in sub] == ["C/D.py", "E.bin"]


# ---------------------------------------------------------------------------
# Example 2: sort due jobs by id
# ---------------------------------------------------------------------------

def test_jobs_sorted_by_id(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    jobs = (daily_job("zebra-job", exclude=["**"])
            + daily_job("alpha-job", exclude=["**"])
            + daily_job("beta-job", exclude=["**"]))
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=1)
    evs = events(out)
    assert evs[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 3} or (
        evs[0]["event"] == "SCHEDULE_PARSED" and evs[0]["jobs_total"] == 3)
    assert eligible_ids(evs) == ["alpha-job", "beta-job", "zebra-job"]
    # Events of different jobs must not interleave.
    seq = [e["job_id"] for e in evs[1:]]
    assert seq == sorted(seq)
    for jid in ["alpha-job", "beta-job", "zebra-job"]:
        jev = job_events(evs, jid)
        assert [e["event"] for e in jev[:2]] == ["JOB_ELIGIBLE", "JOB_STARTED"]
        assert jev[1]["exclude_count"] == 1
        assert jev[-1]["event"] == "JOB_COMPLETED"
        assert jev[-1]["selected"] == 0 and jev[-1]["excluded"] == 11
        assert all(e["event"] == "FILE_EXCLUDED" and e["pattern"] == "**" for e in jev[2:-1])


# ---------------------------------------------------------------------------
# SCHEDULE_PARSED
# ---------------------------------------------------------------------------

def test_schedule_parsed_only_when_nothing_due(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    out = run(tmp_path, schedule(daily_job("j1", at="10:00")), "2025-09-10T03:30:00Z",
              mount, duration=1)
    evs = events(out)
    assert len(evs) == 1
    assert evs[0]["event"] == "SCHEDULE_PARSED"
    assert evs[0]["timezone"] == "UTC"
    assert evs[0]["jobs_total"] == 1


def test_timezone_defaults_to_utc(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    out = run(tmp_path, schedule(daily_job("j1"), timezone=None), "2025-09-10T03:30:00Z",
              mount, duration=0)
    evs = events(out)
    assert evs[0]["event"] == "SCHEDULE_PARSED"
    assert evs[0]["timezone"] == "UTC"
    assert eligible_ids(evs) == ["j1"]
    assert evs[1]["now_local"] == "2025-09-10T03:30:00Z"


def test_schedule_parsed_emitted_exactly_once(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    out = run(tmp_path, EXAMPLE1_SCHEDULE, "2025-09-10T03:30:00Z", mount, duration=1)
    evs = events(out)
    assert evs[0]["event"] == "SCHEDULE_PARSED"
    assert sum(1 for e in evs if e["event"] == "SCHEDULE_PARSED") == 1


# ---------------------------------------------------------------------------
# Scheduling window
# ---------------------------------------------------------------------------

def test_duration_zero_exact_minute_only(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = (daily_job("exact", at="03:30")
            + daily_job("next-minute", at="03:31")
            + daily_job("prev-minute", at="03:29"))
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=0)
    assert eligible_ids(events(out)) == ["exact"]


def test_window_end_is_inclusive(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = (daily_job("at-end", at="05:30")
            + daily_job("after-end", at="05:31")
            + daily_job("inside", at="04:00")
            + daily_job("before-start", at="03:29"))
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=2)
    assert eligible_ids(events(out)) == ["at-end", "inside"]


def test_default_duration_is_24_hours(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    # now = 12:00; within the next 24h a daily job at 08:00 fires (next day),
    # a once job 23h later fires, one 25h later does not.
    jobs = (daily_job("daily-later", at="08:00")
            + "  - id: once-in\n    source: mount://\n    when:\n      kind: once\n"
              "      at: \"2025-09-11T11:00:00\"\n"
            + "  - id: once-out\n    source: mount://\n    when:\n      kind: once\n"
              "      at: \"2025-09-11T13:00:00\"\n")
    out = run(tmp_path, schedule(jobs), "2025-09-10T12:00:00Z", mount)
    assert eligible_ids(events(out)) == ["daily-later", "once-in"]


def test_seconds_are_floored(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    out = run(tmp_path, schedule(daily_job("j1", at="03:30")), "2025-09-10T03:30:59Z",
              mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["j1"]
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"][0]
    assert elig["kind"] == "daily"
    assert elig["now_local"] == "2025-09-10T03:30:00Z"


def test_disabled_job_never_due(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = (daily_job("disabled-job", extra="    enabled: false\n")
            + daily_job("enabled-job", extra="    enabled: true\n")
            + daily_job("default-on"))
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["default-on", "enabled-job"]
    assert job_events(evs, "disabled-job") == []


def test_weekly_job_day_matching_case_insensitive(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    # 2025-09-10 is a Wednesday.
    def weekly(jid, days):
        return (f"  - id: {jid}\n    source: mount://\n    when:\n      kind: weekly\n"
                f"      at: \"03:30\"\n      days: {json.dumps(days)}\n")
    jobs = (weekly("wk-wed", ["Mon", "Wed"])
            + weekly("wk-lower", ["wed"])
            + weekly("wk-upper", ["WED"])
            + weekly("wk-other", ["Mon", "Tue", "Thu"]))
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["wk-lower", "wk-upper", "wk-wed"]
    for e in evs:
        if e["event"] == "JOB_ELIGIBLE":
            assert e["kind"] == "weekly"
            assert e["now_local"] == "2025-09-10T03:30:00Z"


def test_weekly_job_fires_next_day_within_window(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = ("  - id: thu\n    source: mount://\n    when:\n      kind: weekly\n"
            "      at: \"01:00\"\n      days: [\"Thu\"]\n"
            "  - id: fri\n    source: mount://\n    when:\n      kind: weekly\n"
            "      at: \"01:00\"\n      days: [\"Fri\"]\n")
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=24)
    assert eligible_ids(events(out)) == ["thu"]


def test_once_job(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = ("  - id: once-now\n    source: mount://\n    when:\n      kind: once\n"
            "      at: \"2025-09-10T03:30:00\"\n"
            "  - id: once-past\n    source: mount://\n    when:\n      kind: once\n"
            "      at: \"2025-09-09T03:30:00\"\n"
            "  - id: once-other-year\n    source: mount://\n    when:\n      kind: once\n"
            "      at: \"2026-09-10T03:30:00\"\n")
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["once-now"]
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"][0]
    assert elig["kind"] == "once"
    assert elig["now_local"] == "2025-09-10T03:30:00Z"


def test_timezone_affects_daily_schedule(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    # 03:30 in New York (EDT, UTC-4) == 07:30Z on 2025-09-10.
    jobs = daily_job("ny", at="03:30")
    out = run(tmp_path, schedule(jobs, timezone="America/New_York"),
              "2025-09-10T07:30:00Z", mount, duration=0)
    evs = events(out)
    assert evs[0]["event"] == "SCHEDULE_PARSED"
    assert evs[0]["timezone"] == "America/New_York"
    assert eligible_ids(evs) == ["ny"]
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"][0]
    assert elig["now_local"] == "2025-09-10T03:30:00-04:00"

    # At 03:30Z it is 23:30 in New York, so the job is not due.
    out2 = run(tmp_path, schedule(jobs, timezone="America/New_York"),
               "2025-09-10T03:30:00Z", mount, duration=0)
    assert eligible_ids(events(out2)) == []


def test_timezone_positive_offset_and_once(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    # Asia/Kolkata is UTC+05:30 (no DST).
    jobs = ("  - id: once-ist\n    source: mount://\n    when:\n      kind: once\n"
            "      at: \"2025-09-10T09:00:00\"\n")
    out = run(tmp_path, schedule(jobs, timezone="Asia/Kolkata"),
              "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["once-ist"]
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"][0]
    assert elig["now_local"] == "2025-09-10T09:00:00+05:30"


def test_now_with_offset_input(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    out = run(tmp_path, schedule(daily_job("j1", at="03:30")),
              "2025-09-10T05:30:00+02:00", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["j1"]
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"][0]
    assert elig["now_local"] == "2025-09-10T03:30:00Z"


# ---------------------------------------------------------------------------
# Exclusion rules and file processing
# ---------------------------------------------------------------------------

def run_single(tmp_path, files, exclude, source="mount://"):
    mount = make_tree(tmp_path / "files", files)
    out = run(tmp_path, schedule(daily_job("j", source=source, exclude=exclude)),
              "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    return {e["path"]: e.get("pattern") if e["event"] == "FILE_EXCLUDED" else None
            for e in file_events(evs, "j")}, evs


def test_star_does_not_cross_slash(tmp_path):
    res, _ = run_single(tmp_path, ["a.py", "d/b.py", "d/e/c.py"], ["*.py"])
    assert res == {"a.py": "*.py", "d/b.py": None, "d/e/c.py": None}


def test_double_star_crosses_slash_and_matches_zero_dirs(tmp_path):
    res, _ = run_single(tmp_path, ["a.bin", "d/b.bin", "d/e/c.bin", "d/x.txt"], ["**/*.bin"])
    assert res == {"a.bin": "**/*.bin", "d/b.bin": "**/*.bin",
                   "d/e/c.bin": "**/*.bin", "d/x.txt": None}


def test_trailing_double_star(tmp_path):
    res, _ = run_single(tmp_path, ["tmp/a", "tmp/x/y/z.txt", "keep.txt", "other/tmp/b"],
                        ["tmp/**"])
    assert res == {"tmp/a": "tmp/**", "tmp/x/y/z.txt": "tmp/**",
                   "keep.txt": None, "other/tmp/b": None}


def test_question_mark_and_character_class(tmp_path):
    res, _ = run_single(tmp_path,
                        ["a1.log", "a22.log", "b1.log", "c1.log", "d/a1.log"],
                        ["a?.log", "[bc]1.log"])
    assert res == {"a1.log": "a?.log", "a22.log": None, "b1.log": "[bc]1.log",
                   "c1.log": "[bc]1.log", "d/a1.log": None}


def test_question_mark_does_not_match_slash(tmp_path):
    res, _ = run_single(tmp_path, ["ab", "a/b"], ["a?b"])
    assert res == {"ab": None, "a/b": None}


def test_matching_is_case_sensitive(tmp_path):
    res, _ = run_single(tmp_path, ["lower.py", "upper.txt"], ["*.PY", "UPPER.txt"])
    assert res == {"lower.py": None, "upper.txt": None}


def test_first_matching_pattern_reported(tmp_path):
    res, evs = run_single(tmp_path, ["x/a.bin", "b.bin"], ["x/**", "**/*.bin", "*.bin"])
    assert res == {"x/a.bin": "x/**", "b.bin": "**/*.bin"}
    started = [e for e in evs if e["event"] == "JOB_STARTED"][0]
    assert started["exclude_count"] == 3


def test_no_exclude_selects_everything(tmp_path):
    files = ["b.txt", "a/z.txt", "a/b/c.txt"]
    res, evs = run_single(tmp_path, files, None)
    assert res == {f: None for f in files}
    started = [e for e in evs if e["event"] == "JOB_STARTED"][0]
    assert started["exclude_count"] == 0
    done = [e for e in evs if e["event"] == "JOB_COMPLETED"][0]
    assert done["selected"] == 3 and done["excluded"] == 0


def test_empty_exclude_list(tmp_path):
    res, evs = run_single(tmp_path, ["a.txt"], [])
    assert res == {"a.txt": None}
    started = [e for e in evs if e["event"] == "JOB_STARTED"][0]
    assert started["exclude_count"] == 0


def test_files_in_lexicographic_order_of_relative_path(tmp_path):
    files = ["z.txt", "b/a.txt", "a.txt", "b/c/d.txt", "B.txt", "aa/x.txt", "b/b.txt"]
    _, evs = run_single(tmp_path, files, ["*.none"])
    paths = [e["path"] for e in file_events(evs, "j")]
    assert paths == sorted(files)
    assert paths == ["B.txt", "a.txt", "aa/x.txt", "b/a.txt", "b/b.txt", "b/c/d.txt", "z.txt"]


def test_directories_are_not_emitted_as_files(tmp_path):
    mount = make_tree(tmp_path / "files", ["d/e/f.txt"])
    (mount / "empty").mkdir()
    out = run(tmp_path, schedule(daily_job("j")), "2025-09-10T03:30:00Z", mount, duration=0)
    paths = [e["path"] for e in file_events(events(out), "j")]
    assert paths == ["d/e/f.txt"]


def test_source_subdirectory_paths_relative_to_source(tmp_path):
    res, evs = run_single(tmp_path, ["top.txt", "sub/dir/a.txt", "sub/dir/inner/b.log",
                                     "sub/other.txt"],
                          ["inner/**", "sub/**"], source="mount://sub/dir")
    assert res == {"a.txt": None, "inner/b.log": "inner/**"}
    done = [e for e in evs if e["event"] == "JOB_COMPLETED"][0]
    assert done["selected"] == 1 and done["excluded"] == 1


def test_job_event_sequence_and_counts(tmp_path):
    res, evs = run_single(tmp_path, ["a.py", "b.txt", "c.py", "d/e.txt"], ["*.py"])
    jev = job_events(evs, "j")
    kinds = [e["event"] for e in jev]
    assert kinds[0] == "JOB_ELIGIBLE"
    assert kinds[1] == "JOB_STARTED"
    assert kinds[-1] == "JOB_COMPLETED"
    assert set(kinds[2:-1]) <= {"FILE_SELECTED", "FILE_EXCLUDED"}
    assert len(kinds) == 7
    assert jev[-1]["selected"] == 2 and jev[-1]["excluded"] == 2


def test_tags_and_destination_are_accepted(tmp_path):
    mount = make_tree(tmp_path / "files", ["a.txt"])
    jobs = daily_job("tagged", extra="    tags: [\"home\", \"critical\"]\n"
                                     "    destination: ignored://sink\n")
    out = run(tmp_path, schedule(jobs), "2025-09-10T03:30:00Z", mount, duration=0)
    evs = events(out)
    assert eligible_ids(evs) == ["tagged"]
    assert [e["path"] for e in file_events(evs, "tagged")] == ["a.txt"]
