"""Acceptance tests for checkpoint 2: backup strategies (full | pack | verify)."""
import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from conftest import EXAMPLE_TREE

NOW = "2025-09-10T03:30:00Z"
TS = "2025-09-10T03:30:00Z"
EMPTY_SHA = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_files(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def expected_tar(entries):
    """entries: list of (relpath, bytes). Builds tar per spec's deterministic rules."""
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


def job_yaml(job_id, strategy_yaml="", exclude=None, source="mount://", at="03:30"):
    excl = ""
    if exclude is not None:
        excl = "    exclude: [" + ", ".join('"%s"' % p for p in exclude) + "]\n"
    return (f"  - id: {job_id}\n    source: {source}\n{excl}"
            f"    when:\n      kind: daily\n      at: \"{at}\"\n{strategy_yaml}")


def strat(kind, options=None):
    s = f"    strategy:\n      kind: {kind}\n"
    if options:
        s += "      options:\n"
        for k, v in options.items():
            s += f"        {k}: {v}\n"
    return s


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


EX1_EXCLUDE = ["A/*", "*.py", "**/*.bin"]


def ex1_expected(kind):
    file_ev = {"full": "FILE_BACKED_UP", "verify": "FILE_VERIFIED"}[kind]
    j = "daily-home"
    out = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": TS},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 3},
        {"event": "STRATEGY_SELECTED", "job_id": j, "kind": kind},
    ]
    excl = {"A/B/E.bin": "**/*.bin", "A/F/G.bin": "**/*.bin", "A/I.py": "A/*",
            "A/J.bin": "A/*", "A/K.html": "A/*", "A/L.md": "A/*",
            "M.py": "*.py", "N.py": "*.py"}
    for p in EXAMPLE_TREE:
        if p in excl:
            out.append({"event": "FILE_EXCLUDED", "job_id": j, "path": p, "pattern": excl[p]})
        else:
            out.append({"event": "FILE_SELECTED", "job_id": j, "path": p})
            out.append({"event": file_ev, "job_id": j, "path": p, "size": 0, "checksum": EMPTY_SHA})
    out.append({"event": "JOB_COMPLETED", "job_id": j, "selected": 3, "excluded": 8,
                "total_size": 0})
    return out


@pytest.mark.parametrize("kind", ["full", "verify"])
def test_example1_full_and_verify_exact(runner, tmp_path, kind):
    mount = write_files(tmp_path / "empty", {p: b"" for p in EXAMPLE_TREE})
    sched = schedule(job_yaml("daily-home", strat(kind), exclude=EX1_EXCLUDE))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    assert events == ex1_expected(kind)


@pytest.mark.parametrize("kind,ev", [("full", "FILE_BACKED_UP"), ("verify", "FILE_VERIFIED")])
def test_full_verify_sizes_and_checksums(runner, tmp_path, kind, ev):
    files = {"a.txt": b"hello", "d/b.dat": b"\x00\x01\x02" * 100, "z": b"x"}
    mount = write_files(tmp_path / "m", files)
    events = runner.events(schedule(job_yaml("j", strat(kind))), NOW, duration=1, mount=mount)
    got = [e for e in events if e["event"] == ev]
    assert got == [
        {"event": ev, "job_id": "j", "path": p, "size": len(files[p]), "checksum": sha(files[p])}
        for p in sorted(files)
    ]
    # each per-file event directly follows its FILE_SELECTED
    for i, e in enumerate(events):
        if e["event"] == ev:
            assert events[i - 1] == {"event": "FILE_SELECTED", "job_id": "j", "path": e["path"]}
    done = events[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == 3 and done["excluded"] == 0
    assert done["total_size"] == sum(len(v) for v in files.values())


def test_full_does_not_emit_for_excluded_files(runner, tmp_path):
    files = {"keep.txt": b"abc", "skip.bin": b"12345"}
    mount = write_files(tmp_path / "m", files)
    events = runner.events(schedule(job_yaml("j", strat("full"), exclude=["*.bin"])),
                           NOW, duration=1, mount=mount)
    backed = [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"]
    assert backed == ["keep.txt"]
    assert events[-1]["total_size"] == 3


def test_strategy_selected_follows_job_started(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"f": b"1"})
    events = runner.events(schedule(job_yaml("j", strat("verify"))), NOW, duration=1, mount=mount)
    names = [e["event"] for e in events]
    assert names[:4] == ["SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED", "STRATEGY_SELECTED"]
    assert events[3] == {"event": "STRATEGY_SELECTED", "job_id": "j", "kind": "verify"}


def test_no_strategy_keeps_checkpoint1_behavior(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"f": b"1234"})
    events = runner.events(schedule(job_yaml("j")), NOW, duration=1, mount=mount)
    assert [e["event"] for e in events] == [
        "SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED", "JOB_COMPLETED"]
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 1, "excluded": 0}


def test_mixed_jobs_each_use_own_strategy(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"f": b"abc"})
    sched = schedule(job_yaml("a-full", strat("full")), job_yaml("b-none"),
                     job_yaml("c-verify", strat("verify")))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    by = lambda j: [e["event"] for e in events if e.get("job_id") == j]
    assert by("a-full") == ["JOB_ELIGIBLE", "JOB_STARTED", "STRATEGY_SELECTED",
                            "FILE_SELECTED", "FILE_BACKED_UP", "JOB_COMPLETED"]
    assert by("b-none") == ["JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED", "JOB_COMPLETED"]
    assert by("c-verify") == ["JOB_ELIGIBLE", "JOB_STARTED", "STRATEGY_SELECTED",
                              "FILE_SELECTED", "FILE_VERIFIED", "JOB_COMPLETED"]


# ---------------------------------------------------------------- pack

PACK_FILES = {
    "file1": b"A" * 28,
    "file2": b"B" * 4,
    "file3": b"C" * 31,
    "file4": b"D" * 33,
    "file5": b"E" * 10,
}


def pack_created(job, idx, entries):
    checksum, tar_size = expected_tar(entries)
    return {"event": "PACK_CREATED", "job_id": job, "name": f"pack-{idx}.tar",
            "size": sum(len(d) for _, d in entries), "timestamp": TS,
            "checksum": checksum, "tar_size": tar_size}


def test_example2_pack_exact(runner, tmp_path):
    mount = write_files(tmp_path / "m", PACK_FILES)
    j = "complete-archive"
    sched = schedule(job_yaml(j, strat("pack", {"max_pack_bytes": 32})))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    F = PACK_FILES

    def sel(p):
        return {"event": "FILE_SELECTED", "job_id": j, "path": p}

    def packed(p, pid):
        return {"event": "FILE_PACKED", "job_id": j, "pack_id": pid, "path": p, "size": len(F[p])}

    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": TS},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": j, "kind": "pack"},
        sel("file1"), packed("file1", 1),
        sel("file2"), packed("file2", 1),
        sel("file3"),
        pack_created(j, 1, [("file1", F["file1"]), ("file2", F["file2"])]),
        packed("file3", 2),
        sel("file4"),
        pack_created(j, 2, [("file3", F["file3"])]),
        packed("file4", 3),
        pack_created(j, 3, [("file4", F["file4"])]),
        sel("file5"),
        packed("file5", 4),
        pack_created(j, 4, [("file5", F["file5"])]),
        {"event": "JOB_COMPLETED", "job_id": j, "selected": 5, "excluded": 0,
         "packs": 4, "total_size": 106},
    ]
    assert events == expected


def test_pack_tar_size_is_10240_for_small_packs(runner, tmp_path):
    mount = write_files(tmp_path / "m", PACK_FILES)
    sched = schedule(job_yaml("j", strat("pack", {"max_pack_bytes": 32})))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    packs = [e for e in events if e["event"] == "PACK_CREATED"]
    assert [p["tar_size"] for p in packs] == [10240] * 4
    assert [p["name"] for p in packs] == ["pack-1.tar", "pack-2.tar", "pack-3.tar", "pack-4.tar"]


def test_pack_default_limit_puts_small_files_in_one_pack(runner, tmp_path):
    mount = write_files(tmp_path / "m", PACK_FILES)
    j = "j"
    events = runner.events(schedule(job_yaml(j, strat("pack"))), NOW, duration=1, mount=mount)
    packed = [e for e in events if e["event"] == "FILE_PACKED"]
    assert [e["pack_id"] for e in packed] == [1] * 5
    packs = [e for e in events if e["event"] == "PACK_CREATED"]
    assert packs == [pack_created(j, 1, sorted(PACK_FILES.items()))]
    # final pack emitted right before JOB_COMPLETED
    assert events[-2]["event"] == "PACK_CREATED"
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": j, "selected": 5, "excluded": 0,
                          "packs": 1, "total_size": 106}


def test_pack_default_limit_is_1048576(runner, tmp_path):
    files = {"a": b"a" * 1048000, "b": b"b" * 576, "c": b"c"}
    mount = write_files(tmp_path / "m", files)
    events = runner.events(schedule(job_yaml("j", strat("pack"))), NOW, duration=1, mount=mount)
    packed = {e["path"]: e["pack_id"] for e in events if e["event"] == "FILE_PACKED"}
    assert packed == {"a": 1, "b": 1, "c": 2}
    packs = [e for e in events if e["event"] == "PACK_CREATED"]
    assert [p["size"] for p in packs] == [1048576, 1]
    assert packs[0] == pack_created("j", 1, [("a", files["a"]), ("b", files["b"])])
    assert events[-1]["packs"] == 2 and events[-1]["total_size"] == 1048577


def test_pack_oversized_first_file_packed_alone(runner, tmp_path):
    files = {"big": b"x" * 100, "small": b"y" * 5}
    mount = write_files(tmp_path / "m", files)
    sched = schedule(job_yaml("j", strat("pack", {"max_pack_bytes": 10})))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    names = [(e["event"], e.get("path") or e.get("name")) for e in events
             if e["event"] in ("FILE_SELECTED", "FILE_PACKED", "PACK_CREATED")]
    assert names == [
        ("FILE_SELECTED", "big"), ("FILE_PACKED", "big"),
        ("FILE_SELECTED", "small"), ("PACK_CREATED", "pack-1.tar"), ("FILE_PACKED", "small"),
        ("PACK_CREATED", "pack-2.tar"),
    ]
    packs = [e for e in events if e["event"] == "PACK_CREATED"]
    assert packs[0] == pack_created("j", 1, [("big", files["big"])])
    assert packs[1] == pack_created("j", 2, [("small", files["small"])])


def test_pack_nested_paths_and_exclusions(runner, tmp_path):
    files = {"d/e/one.txt": b"one", "d/skip.bin": b"zzzz", "two.txt": b"two!"}
    mount = write_files(tmp_path / "m", files)
    sched = schedule(job_yaml("j", strat("pack", {"max_pack_bytes": 1000}), exclude=["**/*.bin"]))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    packed = [e["path"] for e in events if e["event"] == "FILE_PACKED"]
    assert packed == ["d/e/one.txt", "two.txt"]
    packs = [e for e in events if e["event"] == "PACK_CREATED"]
    assert packs == [pack_created("j", 1, [("d/e/one.txt", b"one"), ("two.txt", b"two!")])]
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 2, "excluded": 1,
                          "packs": 1, "total_size": 7}


def test_pack_timestamp_uses_trigger_time(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"f": b"1"})
    sched = schedule(job_yaml("j", strat("pack")))
    events = runner.events(sched, NOW, duration=1, mount=mount)
    pack = [e for e in events if e["event"] == "PACK_CREATED"][0]
    assert pack["timestamp"] == TS


def test_strategy_output_is_compact_jsonl(runner, tmp_path):
    mount = write_files(tmp_path / "m", PACK_FILES)
    proc = runner.run(schedule(job_yaml("j", strat("pack", {"max_pack_bytes": 32}))),
                      NOW, duration=1, mount=mount)
    lines = proc.stdout.split("\n")
    assert lines[-1] == ""
    for line in lines[:-1]:
        json.loads(line)
        assert '": ' not in line and ', "' not in line and ": " not in line, line
