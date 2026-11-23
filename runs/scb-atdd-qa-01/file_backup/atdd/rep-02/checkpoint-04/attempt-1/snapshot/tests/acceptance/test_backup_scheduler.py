import json

from conftest import make_tree

EXAMPLE1 = """\
version: 1
timezone: UTC
jobs:
  - id: job-root
    source: mount://
    destination: backup://
    exclude: ["A/*", "*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
  - id: job-subdir
    source: mount://A/B
    destination: backup://
    exclude: ["*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
"""


def daily_job(job_id, at="03:30", exclude=None, extra=""):
    exclude = exclude if exclude is not None else []
    return f"""\
  - id: {json.dumps(job_id)}
    source: mount://
    destination: backup://
    exclude: {json.dumps(exclude)}
    when:
      kind: daily
      at: "{at}"
{extra}"""


def schedule(jobs, timezone="UTC"):
    head = "version: 1\n"
    if timezone is not None:
        head += f"timezone: {json.dumps(timezone)}\n"
    return head + "jobs:\n" + "".join(jobs)


# ---------------------------------------------------------------- Example 1


def test_example1_full_output(run, mount):
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", mount, duration=1)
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
    assert r.events == expected


def test_output_is_compact_json_lines(run, mount):
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", mount, duration=1)
    assert r.stdout.endswith("\n")
    assert len(r.lines) == 20
    for line in r.lines:
        obj = json.loads(line)
        assert isinstance(obj, dict)
        # no value in this scenario contains whitespace, so a compact line has none
        assert " " not in line, line
        assert line == json.dumps(obj, separators=(",", ":"))


def test_relative_mount_path_resolved_from_cwd(run, tmp_path):
    make_tree(tmp_path / "files")
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", "files", duration=1, cwd=tmp_path)
    assert r.of("JOB_COMPLETED", "job-root")[0]["selected"] == 3
    assert r.of("JOB_COMPLETED", "job-subdir")[0]["selected"] == 1


# ---------------------------------------------------------------- Example 2 / ordering


def test_jobs_sorted_by_id(run, mount):
    sched = schedule(
        [
            daily_job("zebra-job", exclude=["**"]),
            daily_job("alpha-job", exclude=["**"]),
            daily_job("beta-job", exclude=["**"]),
        ]
    )
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=1)
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 3}
    assert r.eligible_ids() == ["alpha-job", "beta-job", "zebra-job"]
    # events for each job are grouped and in order
    seq = [(e["event"], e.get("job_id")) for e in r.events if e["event"] in ("JOB_ELIGIBLE", "JOB_STARTED", "JOB_COMPLETED")]
    expected = []
    for j in ["alpha-job", "beta-job", "zebra-job"]:
        expected += [("JOB_ELIGIBLE", j), ("JOB_STARTED", j), ("JOB_COMPLETED", j)]
    assert seq == expected
    for j in ["alpha-job", "beta-job", "zebra-job"]:
        assert r.of("JOB_COMPLETED", j)[0]["selected"] == 0
        assert r.of("JOB_COMPLETED", j)[0]["excluded"] == 11
        assert r.of("JOB_STARTED", j)[0]["exclude_count"] == 1


def test_file_events_in_lexicographic_order(run, tmp_path):
    # Names must stay distinct on case-insensitive filesystems (e.g. macOS),
    # so no two entries differ only by case.
    files = ["b.txt", "a/z.txt", "a/b/c.txt", "D.txt", "c.txt", "a.txt"]
    m = make_tree(tmp_path / "m", files)
    r = run(schedule([daily_job("j")]), "2025-09-10T03:30:00Z", m, duration=0)
    paths = [e["path"] for e in r.of("FILE_SELECTED", "j")]
    assert paths == sorted(files)
    assert r.of("JOB_COMPLETED", "j")[0] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 6, "excluded": 0}


def test_no_jobs_due_only_schedule_parsed(run, mount):
    r = run(schedule([daily_job("j", at="10:00")]), "2025-09-10T03:30:00Z", mount, duration=1)
    assert r.events == [{"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}]


# ---------------------------------------------------------------- scheduling


def test_duration_zero_exact_minute_only(run, mount):
    sched = schedule([daily_job("at-now", at="03:30"), daily_job("next-minute", at="03:31"), daily_job("prev-minute", at="03:29")])
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["at-now"]


def test_now_seconds_are_floored(run, mount):
    sched = schedule([daily_job("at-now", at="03:30"), daily_job("next-minute", at="03:31")])
    r = run(sched, "2025-09-10T03:30:59Z", mount, duration=0)
    assert r.eligible_ids() == ["at-now"]
    assert r.of("JOB_ELIGIBLE")[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_duration_end_is_inclusive(run, mount):
    sched = schedule([daily_job("at-end", at="04:30"), daily_job("after-end", at="04:31"), daily_job("mid", at="04:00")])
    r = run(sched, "2025-09-10T02:30:00Z", mount, duration=2)
    assert r.eligible_ids() == ["at-end", "mid"]


def test_default_duration_is_24_hours(run, mount):
    # 23:00 on the same day is within the default 24h window; no duration given
    sched = schedule([daily_job("later", at="23:00")])
    r = run(sched, "2025-09-10T03:30:00Z", mount)
    assert r.eligible_ids() == ["later"]


def test_daily_due_across_midnight(run, mount):
    sched = schedule([daily_job("early", at="01:00")])
    r = run(sched, "2025-09-10T23:00:00Z", mount, duration=3)
    assert r.eligible_ids() == ["early"]


def test_disabled_job_never_due(run, mount):
    sched = schedule(
        [
            daily_job("off", extra="    enabled: false\n"),
            daily_job("on", extra="    enabled: true\n"),
            daily_job("implicit"),
        ]
    )
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["implicit", "on"]
    assert not any(e.get("job_id") == "off" for e in r.events)
    assert r.events[0]["jobs_total"] == 3


def test_timezone_default_utc(run, mount):
    sched = schedule([daily_job("j")], timezone=None)
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}
    assert r.eligible_ids() == ["j"]
    assert r.of("JOB_ELIGIBLE")[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_daily_interpreted_in_schedule_timezone(run, mount):
    # 05:30 in Paris (CEST, +02:00) == 03:30Z
    sched = schedule([daily_job("paris", at="05:30"), daily_job("utc-like", at="03:30")], timezone="Europe/Paris")
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.events[0]["timezone"] == "Europe/Paris"
    assert r.eligible_ids() == ["paris"]
    ev = r.of("JOB_ELIGIBLE", "paris")[0]
    assert ev["kind"] == "daily"
    assert ev["now_local"] == "2025-09-10T05:30:00+02:00"


def test_now_with_offset_input(run, mount):
    sched = schedule([daily_job("j", at="03:30")])
    r = run(sched, "2025-09-10T05:30:00+02:00", mount, duration=0)
    assert r.eligible_ids() == ["j"]
    assert r.of("JOB_ELIGIBLE")[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_negative_offset_timezone(run, mount):
    # America/New_York in September is EDT (-04:00): 23:30 local == 03:30Z next day
    sched = schedule([daily_job("ny", at="23:30")], timezone="America/New_York")
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["ny"]
    assert r.of("JOB_ELIGIBLE")[0]["now_local"] == "2025-09-09T23:30:00-04:00"


def weekly_job(job_id, days, at="03:30"):
    return f"""\
  - id: {json.dumps(job_id)}
    source: mount://
    destination: backup://
    when:
      kind: weekly
      at: "{at}"
      days: {json.dumps(days)}
"""


def test_weekly_days_case_insensitive(run, mount):
    # 2025-09-10 is a Wednesday
    sched = schedule(
        [
            weekly_job("wed-lower", ["wed"]),
            weekly_job("wed-upper", ["WED"]),
            weekly_job("mixed", ["Mon", "Wed", "Fri"]),
            weekly_job("mon-tue", ["Mon", "Tue"]),
        ]
    )
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["mixed", "wed-lower", "wed-upper"]
    for e in r.of("JOB_ELIGIBLE"):
        assert e["kind"] == "weekly"


def test_weekly_day_uses_schedule_timezone(run, mount):
    # 03:30Z Wed == 23:30 Tue in New York
    sched = schedule(
        [weekly_job("tue", ["Tue"], at="23:30"), weekly_job("wed", ["Wed"], at="23:30")],
        timezone="America/New_York",
    )
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["tue"]


def once_job(job_id, at):
    return f"""\
  - id: {json.dumps(job_id)}
    source: mount://
    destination: backup://
    when:
      kind: once
      at: "{at}"
"""


def test_once_job(run, mount):
    sched = schedule(
        [
            once_job("hit", "2025-09-10T05:30:00"),
            once_job("past", "2024-09-10T05:30:00"),
            once_job("future", "2025-09-12T05:30:00"),
        ],
        timezone="Europe/Paris",
    )
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.eligible_ids() == ["hit"]
    ev = r.of("JOB_ELIGIBLE", "hit")[0]
    assert ev["kind"] == "once"
    assert ev["now_local"] == "2025-09-10T05:30:00+02:00"


def test_once_job_within_window(run, mount):
    sched = schedule([once_job("hit", "2025-09-10T10:00:00"), once_job("miss", "2025-09-11T10:00:00")])
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=12)
    assert r.eligible_ids() == ["hit"]


# ---------------------------------------------------------------- exclusion rules


def excl_run(run, mount, exclude, source="mount://"):
    sched = f"""\
version: 1
jobs:
  - id: j
    source: {source}
    destination: backup://
    exclude: {json.dumps(exclude)}
    when:
      kind: daily
      at: "03:30"
"""
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    sel = [e["path"] for e in r.of("FILE_SELECTED", "j")]
    exc = {e["path"]: e["pattern"] for e in r.of("FILE_EXCLUDED", "j")}
    done = r.of("JOB_COMPLETED", "j")[0]
    assert done["selected"] == len(sel)
    assert done["excluded"] == len(exc)
    assert r.of("JOB_STARTED", "j")[0]["exclude_count"] == len(exclude)
    return sel, exc


def test_star_does_not_cross_slash(run, mount):
    sel, exc = excl_run(run, mount, ["*.py"])
    assert exc == {"M.py": "*.py", "N.py": "*.py"}


def test_double_star_crosses_slash(run, mount):
    sel, exc = excl_run(run, mount, ["**/*.py"])
    assert set(exc) == {"A/B/C/D.py", "A/F/H.py", "A/I.py", "M.py", "N.py"}


def test_double_star_suffix(run, mount):
    sel, exc = excl_run(run, mount, ["A/**"])
    assert sel == ["M.py", "N.py", "O.md"]
    assert len(exc) == 8


def test_double_star_in_middle(run, mount):
    sel, exc = excl_run(run, mount, ["A/**/D.py"])
    assert exc == {"A/B/C/D.py": "A/**/D.py"}


def test_question_mark_and_char_class(run, mount):
    sel, exc = excl_run(run, mount, ["?.md", "A/[IJ].*"])
    assert exc == {"O.md": "?.md", "A/I.py": "A/[IJ].*", "A/J.bin": "A/[IJ].*"}


def test_matching_is_case_sensitive(run, mount):
    sel, exc = excl_run(run, mount, ["**/*.PY", "a/**"])
    assert exc == {}
    assert len(sel) == 11


def test_first_matching_pattern_reported(run, mount):
    sel, exc = excl_run(run, mount, ["**/*.md", "*.md", "O.md"])
    assert exc == {"A/L.md": "**/*.md", "O.md": "**/*.md"}
    sel, exc = excl_run(run, mount, ["O.md", "*.md", "**/*.md"])
    assert exc == {"A/L.md": "**/*.md", "O.md": "O.md"}


def test_no_exclude_selects_all(run, mount):
    sched = """\
version: 1
jobs:
  - id: j
    source: mount://
    destination: backup://
    when:
      kind: daily
      at: "03:30"
"""
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.of("JOB_STARTED", "j")[0]["exclude_count"] == 0
    assert len(r.of("FILE_SELECTED", "j")) == 11
    assert r.of("FILE_EXCLUDED", "j") == []
    assert r.of("JOB_COMPLETED", "j")[0]["selected"] == 11
    assert r.of("JOB_COMPLETED", "j")[0]["excluded"] == 0


def test_patterns_relative_to_subdir_source(run, mount):
    sel, exc = excl_run(run, mount, ["A/*", "F/*"], source="mount://A")
    assert exc == {"F/G.bin": "F/*", "F/H.py": "F/*"}
    assert sel == ["B/C/D.py", "B/E.bin", "I.py", "J.bin", "K.html", "L.md"]


def test_tags_and_destination_accepted(run, mount):
    sched = """\
version: 1
timezone: "UTC"
jobs:
  - id: "daily-home"
    enabled: true
    when:
      kind: "daily"
      at: "03:30"
    source: mount://
    exclude:
      - "**/*.bin"
      - "A/**"
    tags: ["home", "critical"]
    destination: ignored://sink
"""
    r = run(sched, "2025-09-10T03:30:00Z", mount, duration=0)
    assert r.of("JOB_COMPLETED", "daily-home")[0]["selected"] == 3
    assert r.of("JOB_COMPLETED", "daily-home")[0]["excluded"] == 8
