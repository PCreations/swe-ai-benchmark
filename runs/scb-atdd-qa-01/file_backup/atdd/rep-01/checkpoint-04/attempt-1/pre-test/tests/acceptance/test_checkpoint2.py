"""Acceptance tests for checkpoint 2 (backup strategies) of backup_scheduler.py.

Tests only use the public CLI: `python backup_scheduler.py ...`.
"""
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30
NOW = "2025-09-10T03:30:00Z"
EMPTY_SHA = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

EXAMPLE_FILES = [
    "A/B/C/D.py", "A/B/E.bin", "A/F/G.bin", "A/F/H.py", "A/I.py", "A/J.bin",
    "A/K.html", "A/L.md", "M.py", "N.py", "O.md",
]

FILE_EVENT = {"full": "FILE_BACKED_UP", "verify": "FILE_VERIFIED"}


def make_tree(root: Path, files):
    """files: dict rel -> bytes, or list of rel (empty content)."""
    root.mkdir(parents=True, exist_ok=True)
    items = files.items() if isinstance(files, dict) else ((f, b"") for f in files)
    for rel, data in items:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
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

def run_raw(tmp_path, schedule_text, mount, now=NOW, duration=1):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(with_destination(schedule_text))
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", now,
            "--mount", str(mount), "--duration", str(duration)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
    return proc.stdout


def run(tmp_path, schedule_text, mount, **kw):
    out = run_raw(tmp_path, schedule_text, mount, **kw)
    assert out.endswith("\n")
    return [json.loads(line) for line in out[:-1].split("\n")]


def job_yaml(job_id="job", strategy=None, exclude=None, source="mount://", at="03:30"):
    text = f"  - id: {job_id}\n    source: {source}\n"
    if exclude is not None:
        text += f"    exclude: {json.dumps(exclude)}\n"
    text += f"    when:\n      kind: daily\n      at: \"{at}\"\n"
    if strategy is not None:
        text += f"    strategy:\n      kind: {strategy}\n"
    return text


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def expected_tar(entries):
    """entries: list of (arcname, bytes). Build deterministic GNU tar."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    return sha(raw), len(raw)


def strip(ev, *keys):
    return {k: v for k, v in ev.items() if k not in keys}


# ---------------------------------------------------------------------------
# Example 1: full / verify
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["full", "verify"])
def test_example1_full_and_verify(tmp_path, kind):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    sched = schedule(job_yaml("daily-home", kind, ["A/*", "*.py", "**/*.bin"]))
    evs = run(tmp_path, sched, mount)
    fe = FILE_EVENT[kind]
    jid = "daily-home"

    def sel(p):
        return [{"event": "FILE_SELECTED", "job_id": jid, "path": p},
                {"event": fe, "job_id": jid, "path": p, "size": 0, "checksum": EMPTY_SHA}]

    def exc(p, pat):
        return [{"event": "FILE_EXCLUDED", "job_id": jid, "path": p, "pattern": pat}]

    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": "2025-09-10T03:30:00Z"},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": 3},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": kind},
        *sel("A/B/C/D.py"),
        *exc("A/B/E.bin", "**/*.bin"),
        *exc("A/F/G.bin", "**/*.bin"),
        *sel("A/F/H.py"),
        *exc("A/I.py", "A/*"),
        *exc("A/J.bin", "A/*"),
        *exc("A/K.html", "A/*"),
        *exc("A/L.md", "A/*"),
        *exc("M.py", "*.py"),
        *exc("N.py", "*.py"),
        *sel("O.md"),
    ]
    assert evs[:-1] == expected
    # Checkpoint 3: JOB_COMPLETED may carry files_skipped_unchanged / dest_state_files.
    last = strip(evs[-1], "files_skipped_unchanged", "dest_state_files")
    assert last["event"] == "JOB_COMPLETED"
    # QA round 1 (checkpoint 2): verify does not copy anything, so its
    # JOB_COMPLETED carries no total_size; full reports total_size.
    expected_done = {"event": "JOB_COMPLETED", "job_id": jid, "selected": 3, "excluded": 8}
    if kind == "full":
        expected_done["total_size"] = 0
    assert last == expected_done


@pytest.mark.parametrize("kind", ["full", "verify"])
def test_full_verify_sizes_and_checksums(tmp_path, kind):
    files = {"a.txt": b"hello world\n", "b/c.dat": bytes(range(256)) * 3, "d.skip": b"zzz"}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, schedule(job_yaml("j", kind, ["*.skip"])), mount)
    fe = FILE_EVENT[kind]
    got = [e for e in evs if e["event"] == fe]
    assert got == [
        {"event": fe, "job_id": "j", "path": "a.txt", "size": 12, "checksum": sha(files["a.txt"])},
        {"event": fe, "job_id": "j", "path": "b/c.dat", "size": 768, "checksum": sha(files["b/c.dat"])},
    ]
    other = {"full": "FILE_VERIFIED", "verify": "FILE_BACKED_UP"}[kind]
    assert not [e for e in evs if e["event"] in (other, "FILE_PACKED", "PACK_CREATED")]
    done = evs[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == 2 and done["excluded"] == 1
    if kind == "full":
        assert done["total_size"] == 780
    else:  # QA round 1: verify JOB_COMPLETED has no total_size
        assert "total_size" not in done


def test_full_does_not_modify_source(tmp_path):
    files = {"x.txt": b"abc", "y/z.txt": b"defg"}
    mount = make_tree(tmp_path / "files", files)
    run(tmp_path, schedule(job_yaml("j", "full")), mount)
    run(tmp_path, schedule(job_yaml("j", "verify")), mount)
    for rel, data in files.items():
        assert (mount / rel).read_bytes() == data


# ---------------------------------------------------------------------------
# No strategy: checkpoint 1 behaviour
# ---------------------------------------------------------------------------

def test_no_strategy_emits_no_strategy_events(tmp_path):
    mount = make_tree(tmp_path / "files", {"a": b"123", "b": b"4567"})
    evs = run(tmp_path, schedule(job_yaml("plain")), mount)
    assert [e["event"] for e in evs] == [
        "SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED",
        "FILE_SELECTED", "FILE_SELECTED", "JOB_COMPLETED"]
    done = evs[-1]
    assert {k: done[k] for k in ("job_id", "selected", "excluded")} == {
        "job_id": "plain", "selected": 2, "excluded": 0}


def test_mixed_jobs_strategy_per_job(tmp_path):
    mount = make_tree(tmp_path / "files", {"f": b"data"})
    sched = schedule(job_yaml("a-full", "full"), job_yaml("b-none"), job_yaml("c-verify", "verify"))
    evs = run(tmp_path, sched, mount)
    strat = [(e["job_id"], e["kind"]) for e in evs if e["event"] == "STRATEGY_SELECTED"]
    assert strat == [("a-full", "full"), ("c-verify", "verify")]
    assert [e["event"] for e in evs if e.get("job_id") == "b-none"] == [
        "JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED", "JOB_COMPLETED"]
    assert [e["job_id"] for e in evs if e["event"] == "FILE_BACKED_UP"] == ["a-full"]
    assert [e["job_id"] for e in evs if e["event"] == "FILE_VERIFIED"] == ["c-verify"]


def test_strategy_selected_follows_job_started(tmp_path):
    mount = make_tree(tmp_path / "files", {"f": b"x"})
    evs = run(tmp_path, schedule(job_yaml("j", "pack")), mount)
    names = [e["event"] for e in evs]
    i = names.index("JOB_STARTED")
    assert names[i + 1] == "STRATEGY_SELECTED"
    assert evs[i + 1] == {"event": "STRATEGY_SELECTED", "job_id": "j", "kind": "pack"}


def test_inline_flow_strategy_and_empty_options(tmp_path):
    mount = make_tree(tmp_path / "files", {"f": b"xy"})
    sched = """version: 1
timezone: "UTC"
jobs:
  - id: "daily-home"
    enabled: true
    when: { kind: "daily", at: "03:30" }
    strategy:
      kind: "full" # one of: full | pack | verify
      options: {} # strategy-specific settings (optional)
    destination: "ignored://sink"
    exclude:
      - "**/*.bin"
"""
    evs = run(tmp_path, sched, mount)
    assert {"event": "STRATEGY_SELECTED", "job_id": "daily-home", "kind": "full"} in evs
    assert {"event": "FILE_BACKED_UP", "job_id": "daily-home", "path": "f",
            "size": 2, "checksum": sha(b"xy")} in evs


# ---------------------------------------------------------------------------
# Example 2: pack
# ---------------------------------------------------------------------------

PACK_FILES = {
    "file1": b"a" * 28,
    "file2": b"b" * 4,
    "file3": b"c" * 31,
    "file4": b"d" * 33,
    "file5": b"e" * 10,
}


def pack_schedule(max_bytes=None, exclude=None, job_id="complete-archive"):
    text = f"  - id: {job_id}\n    source: mount://\n"
    if exclude is not None:
        text += f"    exclude: {json.dumps(exclude)}\n"
    text += "    strategy:\n      kind: pack\n"
    if max_bytes is not None:
        text += f"      options:\n        max_pack_bytes: {max_bytes}\n"
    text += "    when:\n      kind: daily\n      at: \"03:30\"\n"
    return schedule(text)


def test_example2_pack_event_sequence(tmp_path):
    mount = make_tree(tmp_path / "files", PACK_FILES)
    evs = run(tmp_path, pack_schedule(32), mount)
    jid = "complete-archive"
    simplified = []
    for e in evs:
        if e["event"] == "PACK_CREATED":
            simplified.append(strip(e, "checksum", "tar_size"))
        elif e["event"] == "JOB_COMPLETED":
            # Checkpoint 3: optional incremental-backup counters are tolerated.
            simplified.append(strip(e, "files_skipped_unchanged", "dest_state_files"))
        else:
            simplified.append(e)
    T = "2025-09-10T03:30:00Z"

    def pc(n, size):
        return {"event": "PACK_CREATED", "job_id": jid, "name": f"pack-{n}.tar", "size": size, "timestamp": T}

    def fp(n, p, size):
        return {"event": "FILE_PACKED", "job_id": jid, "pack_id": n, "path": p, "size": size}

    def fs(p):
        return {"event": "FILE_SELECTED", "job_id": jid, "path": p}

    assert simplified == [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": T},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "pack"},
        fs("file1"), fp(1, "file1", 28),
        fs("file2"), fp(1, "file2", 4),
        fs("file3"), pc(1, 32), fp(2, "file3", 31),
        # QA round 1: an oversized pack is finalized lazily, only when the
        # next file arrives (or at job end), like any other pack.
        fs("file4"), pc(2, 31), fp(3, "file4", 33),
        fs("file5"), pc(3, 33), fp(4, "file5", 10), pc(4, 10),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 5, "excluded": 0,
         "packs": 4, "total_size": 106},
    ]


def test_example2_pack_tar_size(tmp_path):
    mount = make_tree(tmp_path / "files", PACK_FILES)
    evs = run(tmp_path, pack_schedule(32), mount)
    packs = [e for e in evs if e["event"] == "PACK_CREATED"]
    assert [p["tar_size"] for p in packs] == [10240] * 4
    for p in packs:
        assert p["checksum"].startswith("sha256:")
        assert len(p["checksum"]) == len("sha256:") + 64
        int(p["checksum"][7:], 16)


def test_pack_checksum_deterministic_gnu_tar(tmp_path):
    mount = make_tree(tmp_path / "files", PACK_FILES)
    evs = run(tmp_path, pack_schedule(32), mount)
    packs = [e for e in evs if e["event"] == "PACK_CREATED"]
    groups = [["file1", "file2"], ["file3"], ["file4"], ["file5"]]
    assert len(packs) == len(groups)
    for p, names in zip(packs, groups):
        checksum, size = expected_tar([(n, PACK_FILES[n]) for n in names])
        assert p["tar_size"] == size
        assert p["checksum"] == checksum, p["name"]


def test_pack_checksum_independent_of_mtime_and_mode(tmp_path):
    import os
    m1 = make_tree(tmp_path / "m1", PACK_FILES)
    m2 = make_tree(tmp_path / "m2", PACK_FILES)
    for i, rel in enumerate(PACK_FILES):
        os.utime(m1 / rel, (1000000 + i, 1000000 + i))
        os.utime(m2 / rel, (2000000000 - i, 2000000000 - i))
        os.chmod(m2 / rel, 0o600)
    (tmp_path / "r1").mkdir()
    (tmp_path / "r2").mkdir()
    e1 = run(tmp_path / "r1", pack_schedule(32), m1)
    e2 = run(tmp_path / "r2", pack_schedule(32), m2)
    c1 = [e["checksum"] for e in e1 if e["event"] == "PACK_CREATED"]
    c2 = [e["checksum"] for e in e2 if e["event"] == "PACK_CREATED"]
    assert len(c1) == 4 and c1 == c2


def test_pack_default_limit_single_pack(tmp_path):
    files = {"a": b"1" * 1000, "b/c": b"2" * 2000, "d": b"3" * 500}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, pack_schedule(None), mount)
    packed = [(e["pack_id"], e["path"], e["size"]) for e in evs if e["event"] == "FILE_PACKED"]
    assert packed == [(1, "a", 1000), (1, "b/c", 2000), (1, "d", 500)]
    packs = [e for e in evs if e["event"] == "PACK_CREATED"]
    assert len(packs) == 1
    assert packs[0]["name"] == "pack-1.tar" and packs[0]["size"] == 3500
    assert evs[-1]["event"] == "JOB_COMPLETED"
    assert evs[-1]["packs"] == 1 and evs[-1]["total_size"] == 3500
    assert evs[-2]["event"] == "PACK_CREATED"


def test_pack_default_limit_is_one_mebibyte(tmp_path):
    files = {"a": b"x" * 1048000, "b": b"y" * 576, "c": b"z"}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, pack_schedule(None), mount)
    packed = [(e["pack_id"], e["path"]) for e in evs if e["event"] == "FILE_PACKED"]
    # a + b == 1048576 exactly fits; c overflows into pack 2
    assert packed == [(1, "a"), (1, "b"), (2, "c")]
    sizes = [e["size"] for e in evs if e["event"] == "PACK_CREATED"]
    assert sizes == [1048576, 1]


def test_pack_exact_fit_does_not_split(tmp_path):
    files = {"a": b"1" * 10, "b": b"2" * 10, "c": b"3" * 1}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, pack_schedule(20), mount)
    packed = [(e["pack_id"], e["path"]) for e in evs if e["event"] == "FILE_PACKED"]
    assert packed == [(1, "a"), (1, "b"), (2, "c")]


def test_pack_with_exclusions_and_subdirs(tmp_path):
    files = {"keep/one.txt": b"1" * 5, "skip.bin": b"x" * 100, "keep/two.txt": b"2" * 6,
             "three.txt": b"3" * 7}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, pack_schedule(11, exclude=["**/*.bin"]), mount)
    seq = [(e["event"], e.get("path") or e.get("name")) for e in evs[4:]]
    assert seq == [
        ("FILE_SELECTED", "keep/one.txt"), ("FILE_PACKED", "keep/one.txt"),
        ("FILE_SELECTED", "keep/two.txt"), ("FILE_PACKED", "keep/two.txt"),
        ("FILE_EXCLUDED", "skip.bin"),
        ("FILE_SELECTED", "three.txt"), ("PACK_CREATED", "pack-1.tar"),
        ("FILE_PACKED", "three.txt"), ("PACK_CREATED", "pack-2.tar"),
        ("JOB_COMPLETED", None),
    ]
    packs = [e for e in evs if e["event"] == "PACK_CREATED"]
    assert packs[0]["checksum"] == expected_tar(
        [("keep/one.txt", files["keep/one.txt"]), ("keep/two.txt", files["keep/two.txt"])])[0]
    assert packs[1]["checksum"] == expected_tar([("three.txt", files["three.txt"])])[0]
    done = evs[-1]
    assert done["selected"] == 3 and done["excluded"] == 1
    assert done["packs"] == 2 and done["total_size"] == 18


def test_pack_timestamp_is_trigger_time_in_job_timezone(tmp_path):
    mount = make_tree(tmp_path / "files", {"f": b"abc"})
    sched = pack_schedule(None).replace("timezone: UTC", "timezone: Europe/Paris")
    evs = run(tmp_path, sched, mount, now="2025-09-10T00:00:00Z", duration=24)
    elig = [e for e in evs if e["event"] == "JOB_ELIGIBLE"]
    packs = [e for e in evs if e["event"] == "PACK_CREATED"]
    assert len(elig) == 1 and len(packs) == 1
    assert elig[0]["now_local"] == "2025-09-10T03:30:00+02:00"
    assert packs[0]["timestamp"] == elig[0]["now_local"]


def test_pack_numbering_restarts_per_job(tmp_path):
    mount = make_tree(tmp_path / "files", {"a": b"1" * 5, "b": b"2" * 5})
    text = pack_schedule(5, job_id="j1") + pack_schedule(5, job_id="j2").split("jobs:\n", 1)[1]
    evs = run(tmp_path, text, mount)
    for jid in ("j1", "j2"):
        names = [e["name"] for e in evs if e["event"] == "PACK_CREATED" and e["job_id"] == jid]
        assert names == ["pack-1.tar", "pack-2.tar"]


def test_pack_no_selected_files(tmp_path):
    mount = make_tree(tmp_path / "files", {"a.bin": b"123"})
    evs = run(tmp_path, pack_schedule(None, exclude=["*.bin"]), mount)
    assert not [e for e in evs if e["event"] in ("PACK_CREATED", "FILE_PACKED")]
    done = evs[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == 0 and done["excluded"] == 1
    assert done.get("packs", 0) == 0
    assert done.get("total_size", 0) == 0


# ---------------------------------------------------------------------------
# Output format
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["full", "verify", "pack"])
def test_compact_json_format(tmp_path, kind):
    mount = make_tree(tmp_path / "files", {"a b.txt": b"hi", "c": b""})
    out = run_raw(tmp_path, schedule(job_yaml("j", kind)), mount)
    assert out.endswith("\n") and not out.endswith("\n\n")
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
