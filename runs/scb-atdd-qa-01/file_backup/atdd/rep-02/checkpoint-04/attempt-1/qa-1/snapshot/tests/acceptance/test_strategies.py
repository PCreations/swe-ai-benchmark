"""Acceptance tests for checkpoint 2: backup strategies (full / pack / verify)."""
import hashlib
import io
import json
import tarfile

import pytest

NOW = "2025-09-10T03:30:00Z"
EMPTY_SHA = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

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
    """files: dict rel_path -> bytes"""
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return base


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def strategy_schedule(job_id, kind=None, options=None, exclude=None, source="mount://"):
    lines = [
        "version: 1",
        "timezone: UTC",
        "jobs:",
        f"  - id: {json.dumps(job_id)}",
        f"    source: {json.dumps(source)}",
        '    destination: "ignored://sink"',
    ]
    if exclude is not None:
        lines.append(f"    exclude: {json.dumps(exclude)}")
    lines += ["    when:", "      kind: daily", '      at: "03:30"']
    if kind is not None:
        lines += ["    strategy:", f"      kind: {kind}"]
        if options is not None:
            lines.append("      options:")
            if options:
                for k, v in options.items():
                    lines.append(f"        {k}: {json.dumps(v)}")
            else:
                lines[-1] = "      options: {}"
    return "\n".join(lines) + "\n"


def expected_tar(entries):
    """entries: list of (name, bytes). Builds the deterministic archive per spec."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            ti.mtime = 0
            ti.mode = 0o644
            ti.uid = 0
            ti.gid = 0
            ti.uname = ""
            ti.gname = ""
            tf.addfile(ti, io.BytesIO(data))
    raw = buf.getvalue()
    return sha(raw), len(raw)


@pytest.fixture
def empty_tree(tmp_path):
    return write_files(tmp_path / "files", {p: b"" for p in TREE})


# ---------------------------------------------------------------- Example 1: full


def _example1_expected(kind, file_event):
    J = "daily-home"
    sel = lambda p: [
        {"event": "FILE_SELECTED", "job_id": J, "path": p},
        {"event": file_event, "job_id": J, "path": p, "size": 0, "checksum": EMPTY_SHA},
    ]
    exc = lambda p, pat: [{"event": "FILE_EXCLUDED", "job_id": J, "path": p, "pattern": pat}]
    return (
        [
            {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
            {"event": "JOB_ELIGIBLE", "job_id": J, "kind": "daily", "now_local": NOW},
            {"event": "JOB_STARTED", "job_id": J, "exclude_count": 3},
            {"event": "STRATEGY_SELECTED", "job_id": J, "kind": kind},
        ]
        + sel("A/B/C/D.py")
        + exc("A/B/E.bin", "**/*.bin")
        + exc("A/F/G.bin", "**/*.bin")
        + sel("A/F/H.py")
        + exc("A/I.py", "A/*")
        + exc("A/J.bin", "A/*")
        + exc("A/K.html", "A/*")
        + exc("A/L.md", "A/*")
        + exc("M.py", "*.py")
        + exc("N.py", "*.py")
        + sel("O.md")
        + [_completed(kind, J, 3, 8, 0)]
    )


def _completed(kind, job_id, selected, excluded, total):
    # QA round 1 (checkpoint 2): verify jobs only check files, they back
    # nothing up, so their JOB_COMPLETED carries no total_size field.
    ev = {"event": "JOB_COMPLETED", "job_id": job_id, "selected": selected, "excluded": excluded}
    if kind != "verify":
        ev["total_size"] = total
    if kind in ("full", "verify"):
        # Checkpoint 3: full jobs report incremental counters; with no
        # --backup destination there is no prior state (spec "First Run").
        # QA round 1 (checkpoint 3): verify jobs with a destination are
        # incremental too and report the same counters.
        ev["files_skipped_unchanged"] = 0
        ev["dest_state_files"] = 0
    return ev


@pytest.mark.parametrize("kind,file_event", [("full", "FILE_BACKED_UP"), ("verify", "FILE_VERIFIED")])
def test_example1_full_and_verify(run, empty_tree, kind, file_event):
    sched = strategy_schedule("daily-home", kind, exclude=["A/*", "*.py", "**/*.bin"])
    r = run(sched, NOW, empty_tree, duration=1)
    assert r.events == _example1_expected(kind, file_event)
    for line in r.lines:
        assert line == json.dumps(json.loads(line), separators=(",", ":"))


@pytest.mark.parametrize("kind,file_event", [("full", "FILE_BACKED_UP"), ("verify", "FILE_VERIFIED")])
def test_full_verify_sizes_checksums_and_total(run, tmp_path, kind, file_event):
    files = {
        "a.txt": b"hello world\n",
        "dir/b.dat": bytes(range(256)) * 3,
        "dir/sub/c.md": b"# title\n",
        "skip.bin": b"ignored content",
    }
    m = write_files(tmp_path / "m", files)
    r = run(strategy_schedule("j", kind, exclude=["*.bin"]), NOW, m, duration=0)
    seq = [e for e in r.events if e["event"] not in ("SCHEDULE_PARSED", "JOB_ELIGIBLE")]
    expected = [
        {"event": "JOB_STARTED", "job_id": "j", "exclude_count": 1},
        {"event": "STRATEGY_SELECTED", "job_id": "j", "kind": kind},
    ]
    for p in ["a.txt", "dir/b.dat", "dir/sub/c.md"]:
        expected.append({"event": "FILE_SELECTED", "job_id": "j", "path": p})
        expected.append(
            {"event": file_event, "job_id": "j", "path": p, "size": len(files[p]), "checksum": sha(files[p])}
        )
    expected.append({"event": "FILE_EXCLUDED", "job_id": "j", "path": "skip.bin", "pattern": "*.bin"})
    total = sum(len(files[p]) for p in ["a.txt", "dir/b.dat", "dir/sub/c.md"])
    expected.append(_completed(kind, "j", 3, 1, total))
    assert seq == expected


def test_full_strategy_with_empty_options(run, tmp_path):
    m = write_files(tmp_path / "m", {"x": b"abc"})
    r = run(strategy_schedule("j", "full", options={}), NOW, m, duration=0)
    assert r.of("STRATEGY_SELECTED") == [{"event": "STRATEGY_SELECTED", "job_id": "j", "kind": "full"}]
    assert r.of("FILE_BACKED_UP") == [
        {"event": "FILE_BACKED_UP", "job_id": "j", "path": "x", "size": 3, "checksum": sha(b"abc")}
    ]


def test_verify_does_not_emit_backup_or_pack_events(run, tmp_path):
    m = write_files(tmp_path / "m", {"x": b"abc", "y": b"defg"})
    r = run(strategy_schedule("j", "verify"), NOW, m, duration=0)
    assert r.of("FILE_BACKED_UP") == []
    assert r.of("FILE_PACKED") == []
    assert r.of("PACK_CREATED") == []
    assert len(r.of("FILE_VERIFIED", "j")) == 2


def test_no_strategy_matches_checkpoint1(run, tmp_path):
    m = write_files(tmp_path / "m", {"x": b"abc", "y.bin": b"z"})
    r = run(strategy_schedule("j", None, exclude=["*.bin"]), NOW, m, duration=0)
    assert r.events == [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": "j", "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": "j", "exclude_count": 1},
        {"event": "FILE_SELECTED", "job_id": "j", "path": "x"},
        {"event": "FILE_EXCLUDED", "job_id": "j", "path": "y.bin", "pattern": "*.bin"},
        {"event": "JOB_COMPLETED", "job_id": "j", "selected": 1, "excluded": 1},
    ]


def test_strategy_per_job_independent(run, tmp_path):
    m = write_files(tmp_path / "m", {"x": b"abc"})
    sched = """\
version: 1
timezone: UTC
jobs:
  - id: b-verify
    source: mount://
    destination: backup://
    when: { kind: daily, at: "03:30" }
    strategy: { kind: verify }
  - id: a-full
    source: mount://
    destination: backup://
    when: { kind: daily, at: "03:30" }
    strategy: { kind: full }
  - id: c-none
    source: mount://
    destination: backup://
    when: { kind: daily, at: "03:30" }
"""
    r = run(sched, NOW, m, duration=0)
    assert [(e["event"], e["job_id"], e.get("kind")) for e in r.of("STRATEGY_SELECTED")] == [
        ("STRATEGY_SELECTED", "a-full", "full"),
        ("STRATEGY_SELECTED", "b-verify", "verify"),
    ]
    assert len(r.of("FILE_BACKED_UP", "a-full")) == 1
    assert len(r.of("FILE_VERIFIED", "b-verify")) == 1
    assert r.of("FILE_BACKED_UP", "c-none") == [] and r.of("FILE_VERIFIED", "c-none") == []
    assert r.of("JOB_COMPLETED", "c-none")[0] == {
        "event": "JOB_COMPLETED", "job_id": "c-none", "selected": 1, "excluded": 0
    }


# ---------------------------------------------------------------- Example 2: pack

PACK_FILES = {
    "file1": b"a" * 28,
    "file2": b"b" * 4,
    "file3": b"c" * 31,
    "file4": b"d" * 33,
    "file5": b"e" * 10,
}


def test_example2_pack_sequence(run, tmp_path):
    m = write_files(tmp_path / "m", PACK_FILES)
    J = "complete-archive"
    r = run(strategy_schedule(J, "pack", options={"max_pack_bytes": 32}), NOW, m, duration=1)

    def packed(pid, name):
        return {"event": "FILE_PACKED", "job_id": J, "pack_id": pid, "path": name, "size": len(PACK_FILES[name])}

    def created(idx, names):
        checksum, tsize = expected_tar([(n, PACK_FILES[n]) for n in names])
        return {
            "event": "PACK_CREATED", "job_id": J, "name": f"pack-{idx}.tar",
            "size": sum(len(PACK_FILES[n]) for n in names), "timestamp": NOW,
            "checksum": checksum, "tar_size": tsize,
        }

    sel = lambda n: {"event": "FILE_SELECTED", "job_id": J, "path": n}
    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": J, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": J, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": J, "kind": "pack"},
        sel("file1"), packed(1, "file1"),
        sel("file2"), packed(1, "file2"),
        sel("file3"), created(1, ["file1", "file2"]), packed(2, "file3"),
        sel("file4"), created(2, ["file3"]), packed(3, "file4"),
        sel("file5"), created(3, ["file4"]), packed(4, "file5"),
        created(4, ["file5"]),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 4, "total_size": 106},
    ]
    # Checkpoint 3: JOB_COMPLETED may carry zero-valued incremental counters.
    got = [dict(e) for e in r.events]
    assert got[-1].pop("files_skipped_unchanged", 0) == 0
    assert got[-1].pop("dest_state_files", 0) == 0
    assert got == expected
    for e in r.of("PACK_CREATED"):
        assert e["tar_size"] == 10240
    for line in r.lines:
        assert line == json.dumps(json.loads(line), separators=(",", ":"))


def test_pack_default_limit_single_pack(run, tmp_path):
    files = {"a": b"1" * 1000, "b/c": b"2" * 5000, "d": b""}
    m = write_files(tmp_path / "m", files)
    r = run(strategy_schedule("j", "pack"), NOW, m, duration=0)
    assert [e["pack_id"] for e in r.of("FILE_PACKED")] == [1, 1, 1]
    order = ["a", "b/c", "d"]
    checksum, tsize = expected_tar([(n, files[n]) for n in order])
    assert r.of("PACK_CREATED") == [{
        "event": "PACK_CREATED", "job_id": "j", "name": "pack-1.tar", "size": 6000,
        "timestamp": NOW, "checksum": checksum, "tar_size": tsize,
    }]
    done = r.of("JOB_COMPLETED")[0]
    assert done["packs"] == 1 and done["total_size"] == 6000
    assert done["selected"] == 3 and done["excluded"] == 0


def test_pack_default_limit_is_one_mebibyte(run, tmp_path):
    # 600000 + 448576 == 1048576 fits exactly; the next byte overflows.
    files = {"a": b"a" * 600000, "b": b"b" * 448576, "c": b"c"}
    m = write_files(tmp_path / "m", files)
    r = run(strategy_schedule("j", "pack"), NOW, m, duration=0)
    assert [(e["path"], e["pack_id"]) for e in r.of("FILE_PACKED")] == [("a", 1), ("b", 1), ("c", 2)]
    packs = r.of("PACK_CREATED")
    assert [(p["name"], p["size"]) for p in packs] == [("pack-1.tar", 1048576), ("pack-2.tar", 1)]
    assert packs[0]["checksum"] == expected_tar([("a", files["a"]), ("b", files["b"])])[0]
    assert r.of("JOB_COMPLETED")[0]["packs"] == 2


def test_pack_oversized_first_file_and_exclusions(run, tmp_path):
    files = {
        "big": b"B" * 50,
        "junk.bin": b"zzz",
        "small1": b"s" * 5,
        "small2": b"t" * 5,
        "z.bin": b"q",
    }
    m = write_files(tmp_path / "m", files)
    r = run(strategy_schedule("j", "pack", options={"max_pack_bytes": 10}, exclude=["*.bin"]), NOW, m, duration=0)
    kinds = [(e["event"], e.get("path") or e.get("name")) for e in r.events[3:]]
    assert kinds == [
        ("STRATEGY_SELECTED", None),
        ("FILE_SELECTED", "big"),
        ("FILE_PACKED", "big"),
        ("FILE_EXCLUDED", "junk.bin"),
        ("FILE_SELECTED", "small1"),
        ("PACK_CREATED", "pack-1.tar"),
        ("FILE_PACKED", "small1"),
        ("FILE_SELECTED", "small2"),
        ("FILE_PACKED", "small2"),
        ("FILE_EXCLUDED", "z.bin"),
        ("PACK_CREATED", "pack-2.tar"),
        ("JOB_COMPLETED", None),
    ]
    p1, p2 = r.of("PACK_CREATED")
    assert p1["size"] == 50 and p1["checksum"] == expected_tar([("big", files["big"])])[0]
    assert p2["size"] == 10
    assert p2["checksum"] == expected_tar([("small1", files["small1"]), ("small2", files["small2"])])[0]
    assert [e["pack_id"] for e in r.of("FILE_PACKED")] == [1, 2, 2]
    done = dict(r.of("JOB_COMPLETED")[0])
    # Checkpoint 3: JOB_COMPLETED may carry zero-valued incremental counters.
    assert done.pop("files_skipped_unchanged", 0) == 0
    assert done.pop("dest_state_files", 0) == 0
    assert done == {
        "event": "JOB_COMPLETED", "job_id": "j", "selected": 3, "excluded": 2, "packs": 2, "total_size": 60,
    }


def test_pack_entries_use_paths_relative_to_source(run, tmp_path):
    files = {"sub/x/one.txt": b"one", "sub/two.txt": b"two!", "other.txt": b"no"}
    m = write_files(tmp_path / "m", files)
    r = run(strategy_schedule("j", "pack", source="mount://sub"), NOW, m, duration=0)
    assert [e["path"] for e in r.of("FILE_PACKED")] == ["two.txt", "x/one.txt"]
    pack = r.of("PACK_CREATED")[0]
    assert pack["checksum"] == expected_tar([("two.txt", b"two!"), ("x/one.txt", b"one")])[0]
    assert pack["size"] == 7


def test_pack_runs_are_deterministic(run, tmp_path):
    m = write_files(tmp_path / "m", PACK_FILES)
    sched = strategy_schedule("j", "pack", options={"max_pack_bytes": 32})
    a = run(sched, NOW, m, duration=0)
    # touch mtimes; archive checksums must not depend on them
    import os
    for name in PACK_FILES:
        os.utime(m / name, (1_000_000_000, 1_000_000_000))
    b = run(sched, NOW, m, duration=0)
    assert a.stdout == b.stdout
