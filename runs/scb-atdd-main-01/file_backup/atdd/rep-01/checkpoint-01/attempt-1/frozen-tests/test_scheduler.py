"""Acceptance tests for backup_scheduler.py checkpoint 1 (CLI, scheduling, exclusions, JSONL)."""
from conftest import make_tree

NOW = "2025-09-10T03:30:00Z"  # a Wednesday


def daily_job(job_id, at="03:30", source="mount://", exclude=None, extra=""):
    exclude = exclude if exclude is not None else []
    excl = "[" + ", ".join('"%s"' % p for p in exclude) + "]"
    return f"""  - id: {job_id}
    source: {source}
    exclude: {excl}
    when:
      kind: daily
      at: "{at}"
{extra}"""


def schedule(*jobs, timezone="UTC"):
    head = "version: 1\n"
    if timezone is not None:
        head += f"timezone: {timezone}\n"
    return head + "jobs:\n" + "".join(jobs)


def job_events(events, job_id):
    return [e for e in events if e.get("job_id") == job_id]


def eligible_ids(events):
    return [e["job_id"] for e in events if e["event"] == "JOB_ELIGIBLE"]


# ---------------------------------------------------------------- Example 1

EXPECTED_ROOT = [
    ("FILE_SELECTED", "A/B/C/D.py", None),
    ("FILE_EXCLUDED", "A/B/E.bin", "**/*.bin"),
    ("FILE_EXCLUDED", "A/F/G.bin", "**/*.bin"),
    ("FILE_SELECTED", "A/F/H.py", None),
    ("FILE_EXCLUDED", "A/I.py", "A/*"),
    ("FILE_EXCLUDED", "A/J.bin", "A/*"),
    ("FILE_EXCLUDED", "A/K.html", "A/*"),
    ("FILE_EXCLUDED", "A/L.md", "A/*"),
    ("FILE_EXCLUDED", "M.py", "*.py"),
    ("FILE_EXCLUDED", "N.py", "*.py"),
    ("FILE_SELECTED", "O.md", None),
]


def file_events_as_tuples(evs):
    out = []
    for e in evs:
        if e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED"):
            out.append((e["event"], e["path"], e.get("pattern") if e["event"] == "FILE_EXCLUDED" else None))
    return out


EXAMPLE1 = """version: 1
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


def test_example1_full_output(runner):
    events = runner.events(EXAMPLE1, NOW, duration=1)
    assert events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 2}
    root = job_events(events, "job-root")
    assert root[0] == {"event": "JOB_ELIGIBLE", "job_id": "job-root", "kind": "daily",
                       "now_local": "2025-09-10T03:30:00Z"}
    assert root[1] == {"event": "JOB_STARTED", "job_id": "job-root", "exclude_count": 3}
    assert file_events_as_tuples(root) == EXPECTED_ROOT
    assert root[-1] == {"event": "JOB_COMPLETED", "job_id": "job-root", "selected": 3, "excluded": 8}
    assert len(root) == 3 + len(EXPECTED_ROOT)

    sub = job_events(events, "job-subdir")
    assert [e["event"] for e in sub] == ["JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED",
                                         "FILE_EXCLUDED", "JOB_COMPLETED"]
    assert sub[1]["exclude_count"] == 2
    assert file_events_as_tuples(sub) == [
        ("FILE_SELECTED", "C/D.py", None),
        ("FILE_EXCLUDED", "E.bin", "**/*.bin"),
    ]
    assert sub[-1] == {"event": "JOB_COMPLETED", "job_id": "job-subdir", "selected": 1, "excluded": 1}
    # job-root block entirely before job-subdir block, nothing else emitted
    assert events[1:] == root + sub


def test_example1_relative_mount_path(runner):
    events = runner.events(EXAMPLE1, NOW, duration=1, mount="files", cwd=runner.tmp_path)
    root = job_events(events, "job-root")
    assert file_events_as_tuples(root) == EXPECTED_ROOT


def test_output_is_compact_jsonl(runner):
    proc = runner.run(EXAMPLE1, NOW, duration=1)
    lines = proc.stdout.split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        assert line.startswith("{") and line.endswith("}")
        assert '": ' not in line and ', "' not in line, line
        assert not line.endswith(",}")


# ---------------------------------------------------------------- Ordering

def test_jobs_sorted_by_id(runner):
    sched = schedule(
        daily_job("zebra-job", exclude=["**"]),
        daily_job("alpha-job", exclude=["**"]),
        daily_job("beta-job", exclude=["**"]),
    )
    events = runner.events(sched, NOW, duration=1)
    assert events[0]["jobs_total"] == 3
    assert eligible_ids(events) == ["alpha-job", "beta-job", "zebra-job"]
    # each job block is contiguous in order
    ids = [e["job_id"] for e in events[1:]]
    assert ids == sorted(ids)
    for jid in ["alpha-job", "beta-job", "zebra-job"]:
        comp = [e for e in job_events(events, jid) if e["event"] == "JOB_COMPLETED"]
        assert comp == [{"event": "JOB_COMPLETED", "job_id": jid, "selected": 0, "excluded": 11}]
        for e in job_events(events, jid):
            if e["event"] == "FILE_EXCLUDED":
                assert e["pattern"] == "**"


def test_files_in_lexicographic_full_path_order(runner, tmp_path):
    mount = make_tree(tmp_path / "lex", ["a/b", "a-b/x", "a.c", "B/z", "a0", "ab"])
    events = runner.events(schedule(daily_job("j")), NOW, duration=0, mount=mount)
    paths = [e["path"] for e in events if e["event"] == "FILE_SELECTED"]
    assert paths == sorted(["a/b", "a-b/x", "a.c", "B/z", "a0", "ab"])
    assert paths == ["B/z", "a-b/x", "a.c", "a/b", "a0", "ab"]


def test_directories_are_not_emitted(runner, tmp_path):
    mount = make_tree(tmp_path / "d", ["x/y/z.txt"])
    (mount / "emptydir").mkdir()
    events = runner.events(schedule(daily_job("j")), NOW, duration=0, mount=mount)
    files = [e for e in events if e["event"] in ("FILE_SELECTED", "FILE_EXCLUDED")]
    assert [e["path"] for e in files] == ["x/y/z.txt"]
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 1, "excluded": 0}


# ---------------------------------------------------------------- Exclusion rules

def run_patterns(runner, patterns, source="mount://"):
    events = runner.events(schedule(daily_job("j", exclude=patterns, source=source)), NOW, duration=0)
    return file_events_as_tuples(events), events


def test_no_patterns_selects_everything(runner):
    files, events = run_patterns(runner, [])
    assert files == [("FILE_SELECTED", p, None) for p in sorted(
        ["A/B/C/D.py", "A/B/E.bin", "A/F/G.bin", "A/F/H.py", "A/I.py", "A/J.bin",
         "A/K.html", "A/L.md", "M.py", "N.py", "O.md"])]
    started = [e for e in events if e["event"] == "JOB_STARTED"][0]
    assert started["exclude_count"] == 0
    assert events[-1]["selected"] == 11 and events[-1]["excluded"] == 0


def test_star_does_not_cross_slash(runner):
    files, _ = run_patterns(runner, ["*.md"])
    excluded = [p for ev, p, _ in files if ev == "FILE_EXCLUDED"]
    assert excluded == ["O.md"]


def test_double_star_crosses_slash_and_matches_zero_dirs(runner):
    files, _ = run_patterns(runner, ["**/*.md"])
    excluded = [p for ev, p, _ in files if ev == "FILE_EXCLUDED"]
    assert excluded == ["A/L.md", "O.md"]


def test_double_star_suffix_directory(runner):
    files, _ = run_patterns(runner, ["A/B/**"])
    excluded = [p for ev, p, _ in files if ev == "FILE_EXCLUDED"]
    assert excluded == ["A/B/C/D.py", "A/B/E.bin"]


def test_question_mark_matches_single_char(runner):
    files, _ = run_patterns(runner, ["?.py"])
    excluded = [p for ev, p, _ in files if ev == "FILE_EXCLUDED"]
    assert excluded == ["M.py", "N.py"]


def test_character_class(runner):
    files, _ = run_patterns(runner, ["[MO].*"])
    excluded = [(p, pat) for ev, p, pat in files if ev == "FILE_EXCLUDED"]
    assert excluded == [("M.py", "[MO].*"), ("O.md", "[MO].*")]


def test_matching_is_case_sensitive(runner):
    files, events = run_patterns(runner, ["*.PY", "**/*.MD", "a/*"])
    assert all(ev == "FILE_SELECTED" for ev, _, _ in files)
    assert events[-1]["selected"] == 11 and events[-1]["excluded"] == 0


def test_first_matching_pattern_reported(runner):
    files, _ = run_patterns(runner, ["**/*.py", "M.py", "**"])
    d = {p: pat for ev, p, pat in files}
    assert d["M.py"] == "**/*.py"
    assert d["A/B/C/D.py"] == "**/*.py"
    assert d["O.md"] == "**"
    assert d["A/K.html"] == "**"


def test_patterns_relative_to_subdir_source(runner):
    files, events = run_patterns(runner, ["A/*", "*.bin", "?.py"], source="mount://A/F")
    assert files == [
        ("FILE_EXCLUDED", "G.bin", "*.bin"),
        ("FILE_EXCLUDED", "H.py", "?.py"),
    ]
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 0, "excluded": 2}


# ---------------------------------------------------------------- Scheduling

def test_default_timezone_is_utc(runner):
    events = runner.events(schedule(daily_job("j"), timezone=None), NOW, duration=0)
    assert events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}
    assert eligible_ids(events) == ["j"]
    assert events[1]["now_local"] == "2025-09-10T03:30:00Z"


def test_job_not_due_emits_only_schedule_parsed(runner):
    events = runner.events(schedule(daily_job("j", at="05:00")), NOW, duration=1)
    assert events == [{"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}]


def test_trigger_before_now_not_due(runner):
    events = runner.events(schedule(daily_job("j", at="03:29")), NOW, duration=0)
    assert eligible_ids(events) == []


def test_duration_upper_bound_inclusive(runner):
    sched = schedule(daily_job("edge", at="04:30"), daily_job("past", at="04:31"))
    events = runner.events(sched, NOW, duration=1)
    assert eligible_ids(events) == ["edge"]


def test_duration_zero_only_exact_minute(runner):
    sched = schedule(daily_job("exact", at="03:30"), daily_job("next", at="03:31"))
    events = runner.events(sched, NOW, duration=0)
    assert eligible_ids(events) == ["exact"]


def test_seconds_are_floored(runner):
    events = runner.events(schedule(daily_job("j")), "2025-09-10T03:30:45Z", duration=0)
    assert eligible_ids(events) == ["j"]
    assert events[1]["now_local"] == "2025-09-10T03:30:00Z"


def test_default_duration_is_24_hours(runner):
    # Window [09-10 03:30, 09-11 03:30]: 03:29 occurs only on 09-11, 03:31 only on 09-10.
    sched = schedule(daily_job("late", at="03:29"), daily_job("early", at="03:31"))
    events = runner.events(sched, NOW)
    assert sorted(eligible_ids(events)) == ["early", "late"]
    events = runner.events(sched, "2025-09-10T03:30:00Z", duration=12)
    assert eligible_ids(events) == ["early"]


def test_disabled_job_emits_nothing(runner):
    sched = schedule(
        daily_job("job-off", extra="    enabled: false\n"),
        daily_job("job-on", extra="    enabled: true\n"),
    )
    events = runner.events(sched, NOW, duration=1)
    assert events[0]["event"] == "SCHEDULE_PARSED"
    assert job_events(events, "job-off") == []
    assert eligible_ids(events) == ["job-on"]


def test_timezone_affects_daily_and_now_local_offset(runner):
    # 01:30Z == 21:30 previous day in New York (EDT, -04:00)
    sched = schedule(daily_job("ny", at="21:30"), daily_job("utc-time", at="01:30"),
                     timezone="America/New_York")
    events = runner.events(sched, "2025-09-10T01:30:00Z", duration=0)
    assert events[0] == {"event": "SCHEDULE_PARSED", "timezone": "America/New_York", "jobs_total": 2}
    assert eligible_ids(events) == ["ny"]
    assert events[1] == {"event": "JOB_ELIGIBLE", "job_id": "ny", "kind": "daily",
                         "now_local": "2025-09-09T21:30:00-04:00"}


def test_now_with_offset_input(runner):
    sched = schedule(daily_job("j", at="03:30"))
    events = runner.events(sched, "2025-09-10T05:30:00+02:00", duration=0)
    assert eligible_ids(events) == ["j"]
    assert events[1]["now_local"] == "2025-09-10T03:30:00Z"


def weekly_job(job_id, days, at="03:30"):
    d = "[" + ", ".join('"%s"' % x for x in days) + "]"
    return f"""  - id: {job_id}
    source: mount://
    exclude: []
    when:
      kind: weekly
      at: "{at}"
      days: {d}
"""


def test_weekly_days(runner):
    sched = schedule(
        weekly_job("wed", ["Wed"]),
        weekly_job("wed-lower", ["mon", "wed"]),
        weekly_job("wed-upper", ["WED"]),
        weekly_job("montue", ["Mon", "Tue"]),
    )
    events = runner.events(sched, NOW, duration=1)
    assert eligible_ids(events) == ["wed", "wed-lower", "wed-upper"]
    el = [e for e in events if e["event"] == "JOB_ELIGIBLE"][0]
    assert el["kind"] == "weekly"
    assert el["now_local"] == "2025-09-10T03:30:00Z"


def test_weekly_uses_local_day(runner):
    # 2025-09-10T01:30Z is Tuesday 21:30 in New York
    sched = schedule(weekly_job("tue", ["Tue"], at="21:30"), weekly_job("wed", ["Wed"], at="21:30"),
                     timezone="America/New_York")
    events = runner.events(sched, "2025-09-10T01:30:00Z", duration=0)
    assert eligible_ids(events) == ["tue"]


def once_job(job_id, at):
    return f"""  - id: {job_id}
    source: mount://
    exclude: []
    when:
      kind: once
      at: "{at}"
"""


def test_once_jobs(runner):
    sched = schedule(
        once_job("now", "2025-09-10T03:30:00"),
        once_job("in-window", "2025-09-10T04:15:00"),
        once_job("tomorrow", "2025-09-11T03:30:00"),
        once_job("past", "2025-09-09T03:30:00"),
    )
    events = runner.events(sched, NOW, duration=1)
    assert eligible_ids(events) == ["in-window", "now"]
    el = [e for e in events if e["event"] == "JOB_ELIGIBLE" and e["job_id"] == "now"][0]
    assert el["kind"] == "once"
    assert el["now_local"] == "2025-09-10T03:30:00Z"


def test_once_interpreted_in_schedule_timezone(runner):
    sched = schedule(once_job("paris", "2025-09-10T05:30:00"),
                     once_job("utc-literal", "2025-09-10T03:30:00"),
                     timezone="Europe/Paris")
    events = runner.events(sched, NOW, duration=0)
    assert eligible_ids(events) == ["paris"]
    assert events[1]["now_local"] == "2025-09-10T05:30:00+02:00"


def test_mixed_job_execution_sequence(runner):
    sched = schedule(
        weekly_job("b-weekly", ["Wed"]),
        once_job("a-once", "2025-09-10T03:30:00"),
        daily_job("c-off", extra="    enabled: false\n"),
    )
    events = runner.events(sched, NOW, duration=0)
    assert events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 3}
    seq = [(e["event"], e.get("job_id")) for e in events
           if e["event"] not in ("FILE_SELECTED", "FILE_EXCLUDED")]
    assert seq == [
        ("SCHEDULE_PARSED", None),
        ("JOB_ELIGIBLE", "a-once"), ("JOB_STARTED", "a-once"), ("JOB_COMPLETED", "a-once"),
        ("JOB_ELIGIBLE", "b-weekly"), ("JOB_STARTED", "b-weekly"), ("JOB_COMPLETED", "b-weekly"),
    ]
