"""Acceptance tests for checkpoint 4: incremental pack backups (reading existing packs)."""
import hashlib
import io
import tarfile
from pathlib import Path

NOW = "2025-01-15T02:00:00Z"
TS = "2025-01-15T02:00:00Z"
J = "dummy-archive"

SRC = {"A": b"a", "B": b"bb", "C": b"cc", "D": b"ddd", "E": b"e"}

SCHED = """version: 1
timezone: UTC
jobs:
  - id: dummy-archive
    source: mount://
    destination: backup://
    strategy:
      kind: pack
      options:
        max_pack_bytes: 4
    when:
      kind: daily
      at: "02:00"
"""


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_files(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def tar_bytes(entries):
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
    return buf.getvalue()


def make_dest(bk: Path, packs):
    """packs: list of entry lists; writes <bk>/<job>/pack-N.tar. Returns raw tars."""
    d = bk / J
    d.mkdir(parents=True, exist_ok=True)
    raws = []
    for i, entries in enumerate(packs, start=1):
        raw = tar_bytes(entries)
        (d / f"pack-{i}.tar").write_bytes(raw)
        raws.append(raw)
    return raws


def head():
    return [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": J, "kind": "daily", "now_local": TS},
        {"event": "JOB_STARTED", "job_id": J, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": J, "kind": "pack"},
    ]


def loaded(i, entries, raw):
    return {"event": "PACK_LOADED", "job_id": J, "name": f"pack-{i}.tar",
            "files_total": len(entries), "checksum": sha(raw)}


def skip(pid, path, data):
    return {"event": "PACK_SKIP_UNCHANGED", "job_id": J, "pack_id": pid, "path": path,
            "size": len(data), "hash": sha(data)}


def packed(pid, path, data):
    return {"event": "FILE_PACKED", "job_id": J, "pack_id": pid, "path": path,
            "size": len(data)}


def unchanged(i, raw):
    return {"event": "PACK_UNCHANGED", "job_id": J, "name": f"pack-{i}.tar",
            "checksum": sha(raw)}


def created(i, entries):
    raw = tar_bytes(entries)
    return {"event": "PACK_CREATED", "job_id": J, "name": f"pack-{i}.tar",
            "size": sum(len(d) for _, d in entries), "timestamp": TS,
            "checksum": sha(raw), "tar_size": len(raw)}


def updated(i, entries, old_entries):
    raw = tar_bytes(entries)
    old = tar_bytes(old_entries)
    return {"event": "PACK_UPDATED", "job_id": J, "name": f"pack-{i}.tar",
            "size": sum(len(d) for _, d in entries), "checksum": sha(raw),
            "timestamp": TS, "tar_size": len(raw),
            "old_size": sum(len(d) for _, d in old_entries), "old_checksum": sha(old)}


def check_file_selected(events, paths):
    """FILE_SELECTED events appear in order, each before that file's pack event."""
    sel = [e["path"] for e in events if e["event"] == "FILE_SELECTED"]
    assert sel == paths
    for p in paths:
        i_sel = next(i for i, e in enumerate(events)
                     if e["event"] == "FILE_SELECTED" and e["path"] == p)
        i_file = next(i for i, e in enumerate(events)
                      if e["event"] in ("FILE_PACKED", "PACK_SKIP_UNCHANGED")
                      and e.get("path") == p)
        assert i_sel < i_file


def without_selected(events):
    return [e for e in events if e["event"] != "FILE_SELECTED"]


def run(runner, tmp_path, src, bk, sched=SCHED):
    mount = write_files(tmp_path / "m", src)
    proc = runner.run(sched, NOW, duration=1, mount=mount, backup=bk)
    # compact JSON
    for line in proc.stdout.splitlines():
        assert ": " not in line and ", " not in line, line
    return runner.events(sched, NOW, duration=1, mount=mount, backup=bk)


# ------------------------------------------------------------------ first run

def test_first_run_empty_destination_creates_packs(runner, tmp_path):
    bk = tmp_path / "bk"
    bk.mkdir()
    events = run(runner, tmp_path, SRC, bk)
    assert not any(e["event"] in ("PACK_LOADED", "PACK_UNCHANGED", "PACK_UPDATED",
                                  "PACK_SKIP_UNCHANGED") for e in events)
    p1 = [("A", SRC["A"]), ("B", SRC["B"])]
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    assert without_selected(events)[:-1] == head() + [
        packed(1, "A", SRC["A"]), packed(1, "B", SRC["B"]), created(1, p1),
        packed(2, "C", SRC["C"]), created(2, p2),
        packed(3, "D", SRC["D"]), packed(3, "E", SRC["E"]), created(3, p3),
    ]
    check_file_selected(events, list(SRC))
    done = events[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == 5 and done["excluded"] == 0
    assert done["packs"] == 3 and done["total_size"] == 9
    assert done.get("files_skipped_unchanged", 0) == 0


def test_first_run_missing_backup_dir(runner, tmp_path):
    events = run(runner, tmp_path, SRC, tmp_path / "does-not-exist")
    assert not any(e["event"] == "PACK_LOADED" for e in events)
    assert [e["name"] for e in events if e["event"] == "PACK_CREATED"] == [
        "pack-1.tar", "pack-2.tar", "pack-3.tar"]


# ------------------------------------------------------------------ all unchanged

def test_subsequent_run_all_unchanged_exact(runner, tmp_path):
    p1 = [("A", SRC["A"]), ("B", SRC["B"])]
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    bk = tmp_path / "bk"
    r1, r2, r3 = make_dest(bk, [p1, p2, p3])
    events = run(runner, tmp_path, SRC, bk)
    assert without_selected(events) == head() + [
        loaded(1, p1, r1), loaded(2, p2, r2), loaded(3, p3, r3),
        skip(1, "A", SRC["A"]), skip(1, "B", SRC["B"]), unchanged(1, r1),
        skip(2, "C", SRC["C"]), unchanged(2, r2),
        skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"]), unchanged(3, r3),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 3,
         "total_size": 9, "files_skipped_unchanged": 5, "dest_state_files": 0},
    ]
    check_file_selected(events, list(SRC))
    assert not any(e["event"] in ("FILE_PACKED", "PACK_CREATED", "PACK_UPDATED")
                   for e in events)


def test_pack_loaded_directly_after_strategy_selected(runner, tmp_path):
    p1 = [("A", SRC["A"]), ("B", SRC["B"])]
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    bk = tmp_path / "bk"
    make_dest(bk, [p1, p2, p3])
    events = run(runner, tmp_path, SRC, bk)
    kinds = [e["event"] for e in events]
    i = kinds.index("STRATEGY_SELECTED")
    assert kinds[i + 1:i + 4] == ["PACK_LOADED"] * 3
    assert kinds.count("PACK_LOADED") == 3
    assert [e["name"] for e in events if e["event"] == "PACK_LOADED"] == [
        "pack-1.tar", "pack-2.tar", "pack-3.tar"]


# ------------------------------------------------------------------ some changed

def test_subsequent_run_some_changed_spec_example(runner, tmp_path):
    old1 = [("A", b"AAA")]
    old2 = [("C", b"CCCC")]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    bk = tmp_path / "bk"
    r1, r2, r3 = make_dest(bk, [old1, old2, p3])
    events = run(runner, tmp_path, SRC, bk)
    new1 = [("A", SRC["A"]), ("B", SRC["B"])]
    new2 = [("C", SRC["C"])]
    assert without_selected(events) == head() + [
        loaded(1, old1, r1), loaded(2, old2, r2), loaded(3, p3, r3),
        packed(1, "A", SRC["A"]), packed(1, "B", SRC["B"]), updated(1, new1, old1),
        packed(2, "C", SRC["C"]), updated(2, new2, old2),
        skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"]), unchanged(3, r3),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 3,
         "total_size": 9, "files_skipped_unchanged": 2, "dest_state_files": 0},
    ]
    check_file_selected(events, list(SRC))
    ups = [e for e in events if e["event"] == "PACK_UPDATED"]
    assert [u["tar_size"] for u in ups] == [10240, 10240]
    assert [u["old_size"] for u in ups] == [3, 4]
    assert not any(e["event"] == "PACK_CREATED" for e in events)


def test_changed_content_same_size_is_updated(runner, tmp_path):
    old1 = [("A", b"z"), ("B", SRC["B"])]
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    bk = tmp_path / "bk"
    r1, r2, r3 = make_dest(bk, [old1, p2, p3])
    events = run(runner, tmp_path, SRC, bk)
    new1 = [("A", SRC["A"]), ("B", SRC["B"])]
    ups = [e for e in events if e["event"] == "PACK_UPDATED"]
    assert ups == [updated(1, new1, old1)]
    assert ups[0]["old_size"] == ups[0]["size"] == 3
    assert ups[0]["old_checksum"] == sha(r1) != ups[0]["checksum"]
    assert [e for e in events if e["event"] == "PACK_UNCHANGED"] == [
        unchanged(2, r2), unchanged(3, r3)]
    assert [e["path"] for e in events if e["event"] == "PACK_SKIP_UNCHANGED"
            and e["pack_id"] in (2, 3)] == ["C", "D", "E"]
    assert events[-1]["packs"] == 3 and events[-1]["total_size"] == 9


# ------------------------------------------------------------------ more packs than before

def test_new_packs_beyond_existing_are_created(runner, tmp_path):
    p1 = [("A", SRC["A"]), ("B", SRC["B"])]
    bk = tmp_path / "bk"
    (r1,) = make_dest(bk, [p1])
    events = run(runner, tmp_path, SRC, bk)
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    assert without_selected(events) == head() + [
        loaded(1, p1, r1),
        skip(1, "A", SRC["A"]), skip(1, "B", SRC["B"]), unchanged(1, r1),
        packed(2, "C", SRC["C"]), created(2, p2),
        packed(3, "D", SRC["D"]), packed(3, "E", SRC["E"]), created(3, p3),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 3,
         "total_size": 9, "files_skipped_unchanged": 2, "dest_state_files": 0},
    ]


# ------------------------------------------------------------------ repacking from scratch

def test_repack_respects_max_pack_bytes(runner, tmp_path):
    # Old layout from the original sources; now A grows to 4 bytes, forcing a repack:
    # pack-1: A(4) ; pack-2: B(2)+C(2) ; pack-3: D(3)+E(1)
    p1 = [("A", SRC["A"]), ("B", SRC["B"])]
    p2 = [("C", SRC["C"])]
    p3 = [("D", SRC["D"]), ("E", SRC["E"])]
    bk = tmp_path / "bk"
    r1, r2, r3 = make_dest(bk, [p1, p2, p3])
    src = dict(SRC, A=b"aaaa")
    events = run(runner, tmp_path, src, bk)
    file_evs = [e for e in events if e["event"] in ("FILE_PACKED", "PACK_SKIP_UNCHANGED")]
    assert [(e["path"], e["pack_id"]) for e in file_evs] == [
        ("A", 1), ("B", 2), ("C", 2), ("D", 3), ("E", 3)]
    new1 = [("A", src["A"])]
    new2 = [("B", src["B"]), ("C", src["C"])]
    ups = [e for e in events if e["event"] == "PACK_UPDATED"]
    assert ups == [updated(1, new1, p1), updated(2, new2, p2)]
    assert all(u["size"] <= 4 for u in ups)
    assert [e for e in events if e["event"] == "PACK_UNCHANGED"] == [unchanged(3, r3)]
    assert [e for e in events if e["event"] == "PACK_SKIP_UNCHANGED" and e["pack_id"] == 3] == [
        skip(3, "D", src["D"]), skip(3, "E", src["E"])]
    done = events[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["packs"] == 3 and done["total_size"] == 12 and done["selected"] == 5


def test_destination_unaffected_without_backup_flag(runner, tmp_path):
    mount = write_files(tmp_path / "m", SRC)
    events = runner.events(SCHED, NOW, duration=1, mount=mount)
    assert not any(e["event"] in ("PACK_LOADED", "PACK_UNCHANGED", "PACK_UPDATED",
                                  "PACK_SKIP_UNCHANGED") for e in events)
    assert [e["name"] for e in events if e["event"] == "PACK_CREATED"] == [
        "pack-1.tar", "pack-2.tar", "pack-3.tar"]
