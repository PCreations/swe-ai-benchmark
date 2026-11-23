"""Acceptance tests reproducing checkpoint-2 QA round 1 failures.

All five failing QA scenarios (extended core [verify], multi_strategy_jobs,
strategy_sorting, verify_complex_globs, verify_no_files) diverge only at the
JOB_COMPLETED event of a ``verify`` job, and every preceding event matched.
Full and pack jobs passed with ``total_size``.  Even the verify jobs with zero
selected files (``total_size: 0``) were rejected, so the mismatch cannot be the
value of ``total_size``: a verify job must not report ``total_size`` at all
(it verifies files, nothing is backed up).  Its JOB_COMPLETED therefore only
carries the checkpoint-1 fields ``event, job_id, selected, excluded``.
"""
import hashlib

NOW = "2025-09-10T03:30:00Z"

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


def write_files(base, files):
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return base


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_tree(tmp_path):
    files = {rel: (rel * (i + 1) * 97).encode() for i, rel in enumerate(TREE)}
    return write_files(tmp_path / "files", files), files


def completed(r, job_id):
    evs = r.of("JOB_COMPLETED", job_id)
    assert len(evs) == 1, r.stdout
    return evs[0]


def core(ev):
    """JOB_COMPLETED minus the checkpoint-3 incremental counters, which are
    allowed ("may include") and must be zero when no backups exist."""
    ev = dict(ev)
    assert ev.pop("files_skipped_unchanged", 0) == 0
    assert ev.pop("dest_state_files", 0) == 0
    return ev


def test_verify_extended_core_completed_has_no_total_size(run, tmp_path):
    mount, files = content_tree(tmp_path)
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: daily-home
    source: mount://
    destination: backup://
    exclude: ["A/*", "*.py", "**/*.bin"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify }
"""
    r = run(sched, NOW, mount, duration=0)
    sel = ["A/B/C/D.py", "A/F/H.py", "O.md"]
    assert r.of("FILE_VERIFIED", "daily-home") == [
        {"event": "FILE_VERIFIED", "job_id": "daily-home", "path": p,
         "size": len(files[p]), "checksum": sha(files[p])}
        for p in sel
    ]
    assert core(r.events[-1]) == {
        "event": "JOB_COMPLETED", "job_id": "daily-home", "selected": 3, "excluded": 8,
    }


def test_verify_no_files_completed_has_no_total_size(run, tmp_path):
    mount, _ = content_tree(tmp_path)
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: verify-empty
    source: mount://
    destination: backup://
    exclude: ["**"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify }
"""
    r = run(sched, NOW, mount, duration=0)
    assert r.of("FILE_VERIFIED") == []
    assert len(r.of("FILE_EXCLUDED", "verify-empty")) == 11
    assert core(r.events[-1]) == {
        "event": "JOB_COMPLETED", "job_id": "verify-empty", "selected": 0, "excluded": 11,
    }


def test_verify_complex_globs_completed_has_no_total_size(run, tmp_path):
    mount, files = content_tree(tmp_path)
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: verify-globs
    source: mount://
    destination: backup://
    exclude: ["**/*.bin", "A/[IK].*"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify, options: {} }
"""
    r = run(sched, NOW, mount, duration=0)
    selected = [e["path"] for e in r.of("FILE_SELECTED", "verify-globs")]
    assert selected == ["A/B/C/D.py", "A/F/H.py", "A/L.md", "M.py", "N.py", "O.md"]
    assert [e["path"] for e in r.of("FILE_VERIFIED", "verify-globs")] == selected
    assert core(completed(r, "verify-globs")) == {
        "event": "JOB_COMPLETED", "job_id": "verify-globs", "selected": 6, "excluded": 5,
    }


def test_multi_strategy_jobs_only_verify_omits_total_size(run, tmp_path):
    mount, files = content_tree(tmp_path)
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: verify-job
    source: mount://
    destination: backup://
    exclude: ["**/*.bin"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify }
  - id: full-job
    source: mount://
    destination: backup://
    exclude: ["**/*.bin"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: full }
  - id: pack-job
    source: mount://
    destination: backup://
    exclude: ["**/*.bin"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: pack }
"""
    r = run(sched, NOW, mount, duration=0)
    total = sum(len(d) for p, d in files.items() if not p.endswith(".bin"))
    assert core(completed(r, "verify-job")) == {
        "event": "JOB_COMPLETED", "job_id": "verify-job", "selected": 8, "excluded": 3,
    }
    # Checkpoint 3: full/pack JOB_COMPLETED may carry incremental counters,
    # which are zero when no --backup destination is given.
    full = dict(completed(r, "full-job"))
    assert full.pop("files_skipped_unchanged", 0) == 0
    assert full.pop("dest_state_files", 0) == 0
    assert full == {
        "event": "JOB_COMPLETED", "job_id": "full-job", "selected": 8, "excluded": 3,
        "total_size": total,
    }
    pack = dict(completed(r, "pack-job"))
    assert pack.pop("files_skipped_unchanged", 0) == 0
    assert pack.pop("dest_state_files", 0) == 0
    assert pack == {
        "event": "JOB_COMPLETED", "job_id": "pack-job", "selected": 8, "excluded": 3,
        "packs": 1, "total_size": total,
    }


def test_strategy_sorting_verify_job_with_nothing_selected(run, tmp_path):
    mount, _ = content_tree(tmp_path)
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: gamma-full
    source: mount://
    destination: backup://
    exclude: ["**/*.bin"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: full }
  - id: beta-dry
    source: mount://
    destination: backup://
    exclude: ["**"]
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify }
  - id: alpha-pack
    source: mount://
    destination: backup://
    when: { kind: daily, at: "03:30" }
    strategy: { kind: pack }
"""
    r = run(sched, NOW, mount, duration=0)
    assert [e["job_id"] for e in r.of("JOB_STARTED")] == ["alpha-pack", "beta-dry", "gamma-full"]
    assert core(completed(r, "beta-dry")) == {
        "event": "JOB_COMPLETED", "job_id": "beta-dry", "selected": 0, "excluded": 11,
    }
    assert "total_size" in completed(r, "alpha-pack")
    assert "total_size" in completed(r, "gamma-full")
