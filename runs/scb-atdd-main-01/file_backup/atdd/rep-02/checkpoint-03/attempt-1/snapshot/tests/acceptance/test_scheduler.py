import json
import subprocess
import sys

from conftest import EXAMPLE_FILES, PROGRAM, make_tree


def daily_job(job_id, at="03:30", source="mount://", exclude=None, extra=""):
    exclude = exclude or []
    ex = json.dumps(exclude)
    return (
        f"  - id: {job_id}\n"
        f"    destination: ignored://sink\n"
        f"    source: {source}\n"
        f"    exclude: {ex}\n"
        f"    when:\n"
        f"      kind: daily\n"
        f'      at: "{at}"\n'
        f"{extra}"
    )


def schedule(*jobs, tz="UTC"):
    head = "version: 1\n"
    if tz is not None:
        head += f"timezone: {tz}\n"
    return head + "jobs:\n" + "".join(jobs)


EXAMPLE1 = """version: 1
timezone: UTC
jobs:
  - id: job-root
    destination: ignored://sink
    source: mount://
    exclude: ["A/*", "*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
  - id: job-subdir
    destination: ignored://sink
    source: mount://A/B
    exclude: ["*.py", "**/*.bin"]
    when:
      kind: daily
      at: "03:30"
"""


def test_example1_full_output(run):
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", duration=1)
    assert r.returncode == 0, r.stderr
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


def test_output_is_compact_json_lines(run):
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", duration=1)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines
    for line in lines:
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"))


def test_relative_mount_path(run, tmp_path):
    make_tree(tmp_path / "files", EXAMPLE_FILES)
    r = run(EXAMPLE1, "2025-09-10T03:30:00Z", duration=0, mount="files", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert [e["path"] for e in r.of("FILE_SELECTED", "job-subdir")] == ["C/D.py"]
    assert r.of("JOB_COMPLETED", "job-root")[0]["selected"] == 3


def test_jobs_sorted_by_id(run):
    text = schedule(
        daily_job("zebra-job", exclude=["**"]),
        daily_job("alpha-job", exclude=["**"]),
        daily_job("beta-job", exclude=["**"]),
    )
    r = run(text, "2025-09-10T03:30:00Z", duration=1)
    assert r.returncode == 0, r.stderr
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 3}
    order = [e["job_id"] for e in r.of("JOB_ELIGIBLE")]
    assert order == ["alpha-job", "beta-job", "zebra-job"]
    # events of each job are contiguous: ELIGIBLE, STARTED, files..., COMPLETED
    seq = [(e["event"], e.get("job_id")) for e in r.events[1:]]
    pos = 0
    for jid in order:
        assert seq[pos] == ("JOB_ELIGIBLE", jid)
        assert seq[pos + 1] == ("JOB_STARTED", jid)
        pos += 2
        while seq[pos][0] in ("FILE_SELECTED", "FILE_EXCLUDED"):
            assert seq[pos][1] == jid
            pos += 1
        assert seq[pos] == ("JOB_COMPLETED", jid)
        pos += 1
    assert pos == len(seq)
    for jid in order:
        assert r.of("JOB_COMPLETED", jid)[0]["selected"] == 0
        assert r.of("JOB_COMPLETED", jid)[0]["excluded"] == 11
        assert r.of("JOB_STARTED", jid)[0]["exclude_count"] == 1


def test_not_due_only_schedule_parsed(run):
    text = schedule(daily_job("later", at="05:00"))
    r = run(text, "2025-09-10T03:30:00Z", duration=1)
    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}]


def test_duration_end_is_inclusive(run):
    text = schedule(daily_job("edge", at="04:30"), daily_job("past-edge", at="04:31"))
    r = run(text, "2025-09-10T03:30:00Z", duration=1)
    assert r.returncode == 0, r.stderr
    assert [e["job_id"] for e in r.of("JOB_ELIGIBLE")] == ["edge"]
    assert r.of("JOB_ELIGIBLE")[0]["kind"] == "daily"
    assert r.of("JOB_COMPLETED", "edge")[0] == {
        "event": "JOB_COMPLETED", "job_id": "edge", "selected": 11, "excluded": 0}
    assert r.of("JOB_STARTED", "edge")[0]["exclude_count"] == 0


def test_duration_zero_exact_minute_with_seconds_floored(run):
    text = schedule(
        daily_job("exact", at="03:30"),
        daily_job("next-minute", at="03:31"),
        daily_job("prev-minute", at="03:29"),
    )
    r = run(text, "2025-09-10T03:30:45Z", duration=0)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["exact"]
    assert elig[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_default_duration_is_24_hours(run):
    text = schedule(daily_job("evening", at="20:00"), daily_job("morning", at="02:00"))
    # now 03:30 -> 20:00 same day within 24h; 02:00 next day is within 24h too
    r = run(text, "2025-09-10T03:30:00Z")
    assert r.returncode == 0, r.stderr
    assert sorted(e["job_id"] for e in r.of("JOB_ELIGIBLE")) == ["evening", "morning"]


def test_default_duration_excludes_beyond_24_hours(run):
    # once job 24h + 1 minute later should not be due by default
    text = """version: 1
timezone: UTC
jobs:
  - id: once-late
    destination: ignored://sink
    source: mount://
    when:
      kind: once
      at: "2025-09-11T03:31:00"
  - id: once-edge
    destination: ignored://sink
    source: mount://
    when:
      kind: once
      at: "2025-09-11T03:30:00"
"""
    r = run(text, "2025-09-10T03:30:00Z")
    assert r.returncode == 0, r.stderr
    assert [e["job_id"] for e in r.of("JOB_ELIGIBLE")] == ["once-edge"]
    assert r.of("JOB_ELIGIBLE")[0]["kind"] == "once"


def test_disabled_job_emits_nothing(run):
    text = schedule(
        daily_job("off", extra="    enabled: false\n"),
        daily_job("on", extra="    enabled: true\n"),
    )
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    assert r.events[0]["event"] == "SCHEDULE_PARSED"
    assert r.events[0]["jobs_total"] == 2
    assert all(e.get("job_id") != "off" for e in r.events)
    assert [e["job_id"] for e in r.of("JOB_ELIGIBLE")] == ["on"]


def test_weekly_days_case_insensitive(run):
    # 2025-09-10 is a Wednesday
    text = """version: 1
timezone: UTC
jobs:
  - id: weekly-wed
    destination: ignored://sink
    source: mount://
    when:
      kind: weekly
      at: "03:30"
      days: ["mon", "WED"]
  - id: weekly-other
    destination: ignored://sink
    source: mount://
    when:
      kind: weekly
      at: "03:30"
      days: ["Mon", "Tue", "Thu"]
"""
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["weekly-wed"]
    assert elig[0]["kind"] == "weekly"
    assert elig[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_once_job(run):
    text = """version: 1
timezone: UTC
jobs:
  - id: once-now
    destination: ignored://sink
    source: mount://
    when:
      kind: once
      at: "2025-09-10T03:30:00"
  - id: once-other-day
    destination: ignored://sink
    source: mount://
    when:
      kind: once
      at: "2025-09-11T03:30:00"
"""
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["once-now"]
    assert elig[0]["kind"] == "once"
    assert elig[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_timezone_affects_schedule(run):
    # 07:30Z == 03:30 in New York (EDT, -04:00)
    text = schedule(daily_job("ny-0330", at="03:30"), daily_job("ny-0730", at="07:30"),
                    tz="America/New_York")
    r = run(text, "2025-09-10T07:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "America/New_York", "jobs_total": 2}
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["ny-0330"]
    assert elig[0]["now_local"] == "2025-09-10T03:30:00-04:00"


def test_timezone_once_interpreted_in_schedule_tz(run):
    text = """version: 1
timezone: Asia/Kolkata
jobs:
  - id: once-ist
    destination: ignored://sink
    source: mount://
    when:
      kind: once
      at: "2025-09-10T09:00:00"
"""
    # 09:00 IST (+05:30) == 03:30Z
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["once-ist"]
    assert elig[0]["now_local"] == "2025-09-10T09:00:00+05:30"


def test_now_with_offset(run):
    text = schedule(daily_job("j", at="03:30"))
    r = run(text, "2025-09-10T05:30:00+02:00", duration=0)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")
    assert [e["job_id"] for e in elig] == ["j"]
    assert elig[0]["now_local"] == "2025-09-10T03:30:00Z"


def test_timezone_defaults_to_utc(run):
    text = schedule(daily_job("j", at="03:30"), tz=None)
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    assert r.events[0] == {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1}
    assert [e["job_id"] for e in r.of("JOB_ELIGIBLE")] == ["j"]


def test_optional_fields_omitted(run):
    text = """version: 1
timezone: UTC
jobs:
  - id: minimal
    destination: ignored://sink
    source: mount://
    when:
      kind: daily
      at: "03:30"
"""
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    assert r.of("JOB_STARTED", "minimal")[0]["exclude_count"] == 0
    assert [e["path"] for e in r.of("FILE_SELECTED", "minimal")] == sorted(EXAMPLE_FILES)
    assert r.of("JOB_COMPLETED", "minimal")[0]["selected"] == 11


def test_tags_and_destination_accepted(run):
    text = """version: 1
timezone: UTC
jobs:
  - id: tagged
    enabled: true
    source: mount://A/F
    exclude: ["*.bin"]
    tags: ["home", "critical"]
    destination: ignored://sink
    when:
      kind: daily
      at: "03:30"
"""
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    assert r.events[1:] == [
        {"event": "JOB_ELIGIBLE", "job_id": "tagged", "kind": "daily", "now_local": "2025-09-10T03:30:00Z"},
        {"event": "JOB_STARTED", "job_id": "tagged", "exclude_count": 1},
        {"event": "FILE_EXCLUDED", "job_id": "tagged", "path": "G.bin", "pattern": "*.bin"},
        {"event": "FILE_SELECTED", "job_id": "tagged", "path": "H.py"},
        {"event": "JOB_COMPLETED", "job_id": "tagged", "selected": 1, "excluded": 1},
    ]


def _files_result(run, exclude):
    text = schedule(daily_job("g", exclude=exclude))
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    excluded = {e["path"]: e["pattern"] for e in r.of("FILE_EXCLUDED", "g")}
    selected = [e["path"] for e in r.of("FILE_SELECTED", "g")]
    return r, selected, excluded


def test_glob_question_mark_and_single_star_no_slash(run):
    _, selected, excluded = _files_result(run, ["?.py"])
    assert excluded == {"M.py": "?.py", "N.py": "?.py"}
    assert "A/I.py" in selected


def test_glob_character_class(run):
    _, selected, excluded = _files_result(run, ["[MO].*"])
    assert excluded == {"M.py": "[MO].*", "O.md": "[MO].*"}
    assert "N.py" in selected


def test_glob_double_star_crosses_dirs(run):
    _, selected, excluded = _files_result(run, ["A/**"])
    assert set(excluded) == {f for f in EXAMPLE_FILES if f.startswith("A/")}
    assert selected == ["M.py", "N.py", "O.md"]


def test_glob_double_star_prefix_matches_top_level(run):
    _, selected, excluded = _files_result(run, ["**/*.py"])
    assert set(excluded) == {f for f in EXAMPLE_FILES if f.endswith(".py")}
    assert selected == ["A/B/E.bin", "A/F/G.bin", "A/J.bin", "A/K.html", "A/L.md", "O.md"]


def test_glob_case_sensitive(run):
    _, selected, excluded = _files_result(run, ["*.PY", "**/*.MD"])
    assert excluded == {}
    assert selected == sorted(EXAMPLE_FILES)


def test_first_matching_pattern_reported(run):
    r, selected, excluded = _files_result(run, ["**/*.md", "*.md", "O.*"])
    assert excluded == {"A/L.md": "**/*.md", "O.md": "**/*.md"}
    assert r.of("JOB_STARTED", "g")[0]["exclude_count"] == 3
    done = r.of("JOB_COMPLETED", "g")[0]
    assert done["selected"] == 9 and done["excluded"] == 2


def test_lexicographic_order_by_full_path(run):
    files = ["a/x.txt", "a-b/x.txt", "B.txt", "a.txt", "a/b/c.txt", "Z/y.txt"]
    text = schedule(daily_job("order"))
    r = run(text, "2025-09-10T03:30:00Z", duration=0, files=files)
    assert r.returncode == 0, r.stderr
    paths = [e["path"] for e in r.of("FILE_SELECTED", "order")]
    assert paths == sorted(files)


def test_counts_match_events(run):
    text = schedule(daily_job("c", exclude=["**/*.bin", "A/F/*"]))
    r = run(text, "2025-09-10T03:30:00Z", duration=0)
    assert r.returncode == 0, r.stderr
    excluded = r.of("FILE_EXCLUDED", "c")
    assert {e["path"]: e["pattern"] for e in excluded} == {
        "A/B/E.bin": "**/*.bin", "A/F/G.bin": "**/*.bin", "A/J.bin": "**/*.bin", "A/F/H.py": "A/F/*"}
    done = r.of("JOB_COMPLETED", "c")[0]
    assert done["selected"] == len(r.of("FILE_SELECTED", "c")) == 7
    assert done["excluded"] == 4


def test_deterministic_repeat(run):
    a = run(EXAMPLE1, "2025-09-10T03:30:00Z", duration=1)
    b = run(EXAMPLE1, "2025-09-10T03:30:00Z", duration=1)
    assert a.returncode == 0
    assert a.stdout == b.stdout
