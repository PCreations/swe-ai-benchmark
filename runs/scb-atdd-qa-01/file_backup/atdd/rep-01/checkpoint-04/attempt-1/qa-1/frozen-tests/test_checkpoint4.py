"""Acceptance tests for checkpoint 4 (incremental pack strategy).

Only the public CLI is used: `python backup_scheduler.py ...`.

Interpretation used here:
  * Existing packs of a job live in `<destination>/<job_id>/pack-N.tar`.
  * PACK_LOADED.checksum / PACK_UPDATED.old_checksum are the SHA-256 of the
    existing tar file bytes; files_total is its member count; old_size is the
    sum of its member sizes.
  * A pack whose contents are identical to the existing pack with the same
    number emits PACK_UNCHANGED (checksum of that pack) instead of PACK_CREATED.
  * New packs are built exactly like checkpoint 2 (deterministic GNU tar).
"""
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30
NOW = "2025-01-15T02:00:00Z"
JID = "dummy-archive"


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def tar_bytes(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_tree(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def write_packs(job_dir: Path, packs):
    """packs: list of entry lists; returns list of raw tar bytes."""
    job_dir.mkdir(parents=True, exist_ok=True)
    raws = []
    for i, entries in enumerate(packs, 1):
        raw = tar_bytes(entries)
        (job_dir / f"pack-{i}.tar").write_bytes(raw)
        raws.append(raw)
    return raws


def sched(jid=JID, max_bytes=4, destination="backup://", exclude=None):
    text = (f"version: 1\ntimezone: UTC\njobs:\n  - id: {jid}\n    source: mount://\n"
            f"    destination: {destination}\n")
    if exclude is not None:
        text += f"    exclude: {json.dumps(exclude)}\n"
    text += (f"    strategy:\n      kind: pack\n      options:\n        max_pack_bytes: {max_bytes}\n"
             f"    when:\n      kind: daily\n      at: \"02:00\"\n")
    return text


def run_raw(tmp_path, text, mount, backup):
    (tmp_path / "schedule.yaml").write_text(text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(tmp_path / "schedule.yaml"),
            "--now", NOW, "--mount", str(mount), "--duration", "1", "--backup", str(backup)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
    return proc.stdout


def run(tmp_path, text, mount, backup):
    out = run_raw(tmp_path, text, mount, backup)
    assert out.endswith("\n")
    return [json.loads(line) for line in out[:-1].split("\n")]


def of(evs, name):
    return [e for e in evs if e["event"] == name]


def idx(evs, pred):
    hits = [i for i, e in enumerate(evs) if pred(e)]
    assert len(hits) == 1, (hits, evs)
    return hits[0]


def at(evs, event, **kw):
    return idx(evs, lambda e: e["event"] == event and all(e.get(k) == v for k, v in kw.items()))


SRC = {"A": b"a", "B": b"bb", "C": b"cc", "D": b"ddd", "E": b"e"}
LAYOUT = [["A", "B"], ["C"], ["D", "E"]]


def loaded(name, raw, n):
    return {"event": "PACK_LOADED", "job_id": JID, "name": name, "files_total": n,
            "checksum": sha(raw)}


def skip(pid, p, data):
    return {"event": "PACK_SKIP_UNCHANGED", "job_id": JID, "pack_id": pid, "path": p,
            "size": len(data), "hash": sha(data)}


def packed(pid, p, data):
    return {"event": "FILE_PACKED", "job_id": JID, "pack_id": pid, "path": p, "size": len(data)}


# ---------------------------------------------------------------------------
# Spec example: all files unchanged
# ---------------------------------------------------------------------------

def test_spec_all_unchanged(tmp_path):
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    raws = write_packs(backup / JID, [[(p, SRC[p]) for p in g] for g in LAYOUT])
    evs = run(tmp_path, sched(), mount, backup)

    assert evs[:7] == [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": JID, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": JID, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": JID, "kind": "pack"},
        loaded("pack-1.tar", raws[0], 2),
        loaded("pack-2.tar", raws[1], 1),
        loaded("pack-3.tar", raws[2], 2),
    ]
    assert evs[-1] == {"event": "JOB_COMPLETED", "job_id": JID, "selected": 5, "excluded": 0,
                       "packs": 3, "total_size": 9, "files_skipped_unchanged": 5,
                       "dest_state_files": 0}
    assert of(evs, "FILE_PACKED") == []
    assert of(evs, "PACK_CREATED") == []
    assert of(evs, "PACK_UPDATED") == []
    assert of(evs, "PACK_SKIP_UNCHANGED") == [
        skip(1, "A", SRC["A"]), skip(1, "B", SRC["B"]), skip(2, "C", SRC["C"]),
        skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"])]
    assert of(evs, "PACK_UNCHANGED") == [
        {"event": "PACK_UNCHANGED", "job_id": JID, "name": f"pack-{i}.tar", "checksum": sha(r)}
        for i, r in enumerate(raws, 1)]
    # QA round 1 (no_changes): a pack is closed only when the next selected
    # file does not fit, i.e. PACK_UNCHANGED comes after that file's
    # FILE_SELECTED (same timing as PACK_UPDATED/PACK_CREATED).
    assert at(evs, "FILE_SELECTED", path="C") + 1 == at(evs, "PACK_UNCHANGED", name="pack-1.tar")
    assert at(evs, "PACK_UNCHANGED", name="pack-1.tar") + 1 == at(evs, "PACK_SKIP_UNCHANGED", path="C")
    assert at(evs, "FILE_SELECTED", path="D") + 1 == at(evs, "PACK_UNCHANGED", name="pack-2.tar")
    assert at(evs, "PACK_UNCHANGED", name="pack-2.tar") + 1 == at(evs, "PACK_SKIP_UNCHANGED", path="D")
    for p in "ABE":
        i = at(evs, "FILE_SELECTED", path=p)
        assert evs[i + 1]["event"] == "PACK_SKIP_UNCHANGED" and evs[i + 1]["path"] == p
    assert at(evs, "PACK_SKIP_UNCHANGED", path="E") < at(evs, "PACK_UNCHANGED", name="pack-3.tar") \
        < len(evs) - 1


# ---------------------------------------------------------------------------
# Spec example: some files changed
# ---------------------------------------------------------------------------

def test_spec_some_changed(tmp_path):
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    old = [[("A", b"AAA")], [("C", b"CCCC")], [("D", SRC["D"]), ("E", SRC["E"])]]
    raws = write_packs(backup / JID, old)
    evs = run(tmp_path, sched(), mount, backup)

    assert evs[4:7] == [loaded("pack-1.tar", raws[0], 1), loaded("pack-2.tar", raws[1], 1),
                        loaded("pack-3.tar", raws[2], 2)]
    assert evs[-1] == {"event": "JOB_COMPLETED", "job_id": JID, "selected": 5, "excluded": 0,
                       "packs": 3, "total_size": 9, "files_skipped_unchanged": 2,
                       "dest_state_files": 0}
    assert of(evs, "FILE_PACKED") == [packed(1, "A", SRC["A"]), packed(1, "B", SRC["B"]),
                                      packed(2, "C", SRC["C"])]
    assert of(evs, "PACK_SKIP_UNCHANGED") == [skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"])]
    new1 = tar_bytes([("A", SRC["A"]), ("B", SRC["B"])])
    new2 = tar_bytes([("C", SRC["C"])])
    assert of(evs, "PACK_UPDATED") == [
        {"event": "PACK_UPDATED", "job_id": JID, "name": "pack-1.tar", "size": 3,
         "checksum": sha(new1), "timestamp": NOW, "tar_size": len(new1),
         "old_size": 3, "old_checksum": sha(raws[0])},
        {"event": "PACK_UPDATED", "job_id": JID, "name": "pack-2.tar", "size": 2,
         "checksum": sha(new2), "timestamp": NOW, "tar_size": len(new2),
         "old_size": 4, "old_checksum": sha(raws[1])},
    ]
    assert of(evs, "PACK_UNCHANGED") == [
        {"event": "PACK_UNCHANGED", "job_id": JID, "name": "pack-3.tar", "checksum": sha(raws[2])}]
    assert of(evs, "PACK_CREATED") == []
    # Ordering consistent with the spec example.
    assert at(evs, "FILE_PACKED", path="B") < at(evs, "PACK_UPDATED", name="pack-1.tar") \
        < at(evs, "FILE_PACKED", path="C")
    assert at(evs, "FILE_PACKED", path="C") < at(evs, "PACK_UPDATED", name="pack-2.tar") \
        < at(evs, "PACK_SKIP_UNCHANGED", path="D")
    assert at(evs, "PACK_SKIP_UNCHANGED", path="E") < at(evs, "PACK_UNCHANGED", name="pack-3.tar")
    assert at(evs, "FILE_SELECTED", path="A") + 1 == at(evs, "FILE_PACKED", path="A")
    assert at(evs, "FILE_SELECTED", path="D") < at(evs, "PACK_SKIP_UNCHANGED", path="D")


# ---------------------------------------------------------------------------
# Other behaviour
# ---------------------------------------------------------------------------

def test_same_size_different_content_updates_pack(tmp_path):
    mount = make_tree(tmp_path / "files", {"f": b"AAAA"})
    backup = tmp_path / "backups"
    raws = write_packs(backup / JID, [[("f", b"BBBB")]])
    evs = run(tmp_path, sched(max_bytes=100), mount, backup)
    new = tar_bytes([("f", b"AAAA")])
    assert of(evs, "PACK_SKIP_UNCHANGED") == []
    assert of(evs, "FILE_PACKED") == [packed(1, "f", b"AAAA")]
    assert of(evs, "PACK_UPDATED") == [
        {"event": "PACK_UPDATED", "job_id": JID, "name": "pack-1.tar", "size": 4,
         "checksum": sha(new), "timestamp": NOW, "tar_size": len(new),
         "old_size": 4, "old_checksum": sha(raws[0])}]
    assert of(evs, "PACK_UNCHANGED") == [] and of(evs, "PACK_CREATED") == []
    assert evs[-1]["files_skipped_unchanged"] == 0 and evs[-1]["packs"] == 1


def test_extra_pack_beyond_existing_is_created(tmp_path):
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    raws = write_packs(backup / JID, [[("A", SRC["A"]), ("B", SRC["B"])]])
    evs = run(tmp_path, sched(), mount, backup)
    assert of(evs, "PACK_LOADED") == [loaded("pack-1.tar", raws[0], 2)]
    assert of(evs, "PACK_UNCHANGED") == [
        {"event": "PACK_UNCHANGED", "job_id": JID, "name": "pack-1.tar", "checksum": sha(raws[0])}]
    assert of(evs, "PACK_UPDATED") == []
    t2 = tar_bytes([("C", SRC["C"])])
    t3 = tar_bytes([("D", SRC["D"]), ("E", SRC["E"])])
    assert of(evs, "PACK_CREATED") == [
        {"event": "PACK_CREATED", "job_id": JID, "name": "pack-2.tar", "size": 2,
         "timestamp": NOW, "checksum": sha(t2), "tar_size": len(t2)},
        {"event": "PACK_CREATED", "job_id": JID, "name": "pack-3.tar", "size": 4,
         "timestamp": NOW, "checksum": sha(t3), "tar_size": len(t3)},
    ]
    assert of(evs, "FILE_PACKED") == [packed(2, "C", SRC["C"]), packed(3, "D", SRC["D"]),
                                      packed(3, "E", SRC["E"])]
    done = evs[-1]
    assert (done["packs"], done["total_size"], done["files_skipped_unchanged"],
            done["dest_state_files"]) == (3, 9, 2, 0)


def test_repacking_from_scratch_respects_max_pack_bytes(tmp_path):
    # A deleted from source: files shift and are repacked by current order.
    src = {k: v for k, v in SRC.items() if k != "A"}
    mount = make_tree(tmp_path / "files", src)
    backup = tmp_path / "backups"
    write_packs(backup / JID, [[(p, SRC[p]) for p in g] for g in LAYOUT])
    evs = run(tmp_path, sched(), mount, backup)
    assert len(of(evs, "PACK_LOADED")) == 3
    placed = {e["path"]: e["pack_id"] for e in evs
              if e["event"] in ("FILE_PACKED", "PACK_SKIP_UNCHANGED")}
    assert placed == {"B": 1, "C": 1, "D": 2, "E": 2}
    assert [e["name"] for e in of(evs, "PACK_UPDATED")] == ["pack-1.tar", "pack-2.tar"]
    for e in of(evs, "PACK_UPDATED"):
        assert e["size"] <= 4
    assert of(evs, "PACK_UNCHANGED") == [] and of(evs, "PACK_CREATED") == []
    assert evs[-1]["packs"] == 2 and evs[-1]["total_size"] == 8


def test_pack_destination_subdirectory(tmp_path):
    mount = make_tree(tmp_path / "files", {"x": b"xx"})
    backup = tmp_path / "backups"
    raws = write_packs(backup / "store" / JID, [[("x", b"xx")]])
    write_packs(backup / JID, [[("x", b"other")]])  # not this job's destination
    evs = run(tmp_path, sched(destination="backup://store"), mount, backup)
    assert of(evs, "PACK_LOADED") == [loaded("pack-1.tar", raws[0], 1)]
    assert of(evs, "PACK_SKIP_UNCHANGED") == [skip(1, "x", b"xx")]
    assert of(evs, "PACK_UNCHANGED") == [
        {"event": "PACK_UNCHANGED", "job_id": JID, "name": "pack-1.tar", "checksum": sha(raws[0])}]


def test_no_existing_packs_behaves_like_first_run(tmp_path):
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    (backup / JID).mkdir(parents=True)
    evs = run(tmp_path, sched(), mount, backup)
    assert of(evs, "PACK_LOADED") == []
    assert of(evs, "PACK_SKIP_UNCHANGED") == []
    assert of(evs, "PACK_UNCHANGED") == [] and of(evs, "PACK_UPDATED") == []
    assert [e["name"] for e in of(evs, "PACK_CREATED")] == ["pack-1.tar", "pack-2.tar",
                                                            "pack-3.tar"]
    assert [(e["pack_id"], e["path"]) for e in of(evs, "FILE_PACKED")] == [
        (1, "A"), (1, "B"), (2, "C"), (3, "D"), (3, "E")]


def test_excluded_files_not_skipped(tmp_path):
    files = {"a.txt": b"aa", "b.bin": b"bb"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    raws = write_packs(backup / JID, [[("a.txt", b"aa")]])
    evs = run(tmp_path, sched(max_bytes=100, exclude=["*.bin"]), mount, backup)
    assert of(evs, "PACK_SKIP_UNCHANGED") == [skip(1, "a.txt", b"aa")]
    assert of(evs, "PACK_UNCHANGED") == [
        {"event": "PACK_UNCHANGED", "job_id": JID, "name": "pack-1.tar", "checksum": sha(raws[0])}]
    done = evs[-1]
    assert (done["selected"], done["excluded"], done["files_skipped_unchanged"]) == (1, 1, 1)


def test_compact_json_new_events(tmp_path):
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    write_packs(backup / JID, [[("A", b"AAA")], [("C", SRC["C"])], [("D", SRC["D"]), ("E", SRC["E"])]])
    out = run_raw(tmp_path, sched(), mount, backup)
    assert out.endswith("\n") and not out.endswith("\n\n")
    names = set()
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        names.add(obj["event"])
    assert {"PACK_LOADED", "PACK_UPDATED", "PACK_UNCHANGED", "PACK_SKIP_UNCHANGED"} <= names
