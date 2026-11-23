"""Checkpoint 4, QA round 1 regressions.

QA observations (actual != expected):
  * no_changes: at index 11 the program emitted PACK_UNCHANGED for pack-1.tar
    (right after the PACK_SKIP_UNCHANGED of B), but QA expected a different
    event there.  Index 11 is exactly the slot of `FILE_SELECTED C` when a pack
    is finalized the same way as in checkpoint 2 and in the spec's "some files
    changed" example: a pack is closed (PACK_UNCHANGED / PACK_UPDATED /
    PACK_CREATED alike) only when the next selected file does not fit, i.e.
    after that file's FILE_SELECTED and before its own pack event.
  * exclusions_with_packs / repack_after_exclusion: at index 4 (right after
    STRATEGY_SELECTED) QA expected the FILE_EXCLUDED event of an excluded
    file (C / B) while the program emitted FILE_SELECTED A.  With a backup
    destination the pack strategy therefore reports every exclusion first,
    right after STRATEGY_SELECTED, and only then (PACK_LOADED and) the
    selected files.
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
        (root / rel).write_bytes(data)
    return root


def write_packs(job_dir: Path, packs):
    job_dir.mkdir(parents=True, exist_ok=True)
    raws = []
    for i, entries in enumerate(packs, 1):
        raw = tar_bytes(entries)
        (job_dir / f"pack-{i}.tar").write_bytes(raw)
        raws.append(raw)
    return raws


def sched(jid, max_bytes=4, exclude=None):
    text = (f"version: 1\ntimezone: UTC\njobs:\n  - id: {jid}\n    source: mount://\n"
            f"    destination: backup://\n")
    if exclude is not None:
        text += f"    exclude: {json.dumps(exclude)}\n"
    text += (f"    strategy:\n      kind: pack\n      options:\n        max_pack_bytes: {max_bytes}\n"
             f"    when:\n      kind: daily\n      at: \"02:00\"\n")
    return text


def run(tmp_path, text, mount, backup):
    (tmp_path / "schedule.yaml").write_text(text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(tmp_path / "schedule.yaml"),
            "--now", NOW, "--mount", str(mount), "--duration", "1", "--backup", str(backup)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


def head(jid, n_excl):
    return [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": n_excl},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "pack"},
    ]


def sel(jid, p):
    return {"event": "FILE_SELECTED", "job_id": jid, "path": p}


def exc(jid, p, pat):
    return {"event": "FILE_EXCLUDED", "job_id": jid, "path": p, "pattern": pat}


def loaded(jid, i, raw, n):
    return {"event": "PACK_LOADED", "job_id": jid, "name": f"pack-{i}.tar",
            "files_total": n, "checksum": sha(raw)}


def skip(jid, pid, p, data):
    return {"event": "PACK_SKIP_UNCHANGED", "job_id": jid, "pack_id": pid, "path": p,
            "size": len(data), "hash": sha(data)}


def packed(jid, pid, p, data):
    return {"event": "FILE_PACKED", "job_id": jid, "pack_id": pid, "path": p,
            "size": len(data)}


def unchanged(jid, i, raw):
    return {"event": "PACK_UNCHANGED", "job_id": jid, "name": f"pack-{i}.tar",
            "checksum": sha(raw)}


def updated(jid, i, entries, old_raw, old_size):
    raw = tar_bytes(entries)
    return {"event": "PACK_UPDATED", "job_id": jid, "name": f"pack-{i}.tar",
            "size": sum(len(d) for _, d in entries), "checksum": sha(raw),
            "timestamp": NOW, "tar_size": len(raw), "old_size": old_size,
            "old_checksum": sha(old_raw)}


def created(jid, i, entries):
    raw = tar_bytes(entries)
    return {"event": "PACK_CREATED", "job_id": jid, "name": f"pack-{i}.tar",
            "size": sum(len(d) for _, d in entries), "timestamp": NOW,
            "checksum": sha(raw), "tar_size": len(raw)}


SRC = {"A": b"a", "B": b"bb", "C": b"cc", "D": b"ddd", "E": b"e"}


# ---------------------------------------------------------------------------
# no_changes: PACK_UNCHANGED is emitted when the next file does not fit
# ---------------------------------------------------------------------------

def test_no_changes_full_sequence(tmp_path):
    jid = "dummy-archive"
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    raws = write_packs(backup / jid, [[("A", SRC["A"]), ("B", SRC["B"])],
                                      [("C", SRC["C"])],
                                      [("D", SRC["D"]), ("E", SRC["E"])]])
    evs = run(tmp_path, sched(jid), mount, backup)
    assert evs == head(jid, 0) + [
        loaded(jid, 1, raws[0], 2), loaded(jid, 2, raws[1], 1), loaded(jid, 3, raws[2], 2),
        sel(jid, "A"), skip(jid, 1, "A", SRC["A"]),
        sel(jid, "B"), skip(jid, 1, "B", SRC["B"]),
        sel(jid, "C"), unchanged(jid, 1, raws[0]), skip(jid, 2, "C", SRC["C"]),
        sel(jid, "D"), unchanged(jid, 2, raws[1]), skip(jid, 3, "D", SRC["D"]),
        sel(jid, "E"), skip(jid, 3, "E", SRC["E"]),
        unchanged(jid, 3, raws[2]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 5, "excluded": 0,
         "packs": 3, "total_size": 9, "files_skipped_unchanged": 5, "dest_state_files": 0},
    ]


def test_no_changes_mixed_with_updated_pack_same_timing(tmp_path):
    # pack-1 unchanged, pack-2 updated: both are closed by the next FILE_SELECTED.
    jid = "dummy-archive"
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    raws = write_packs(backup / jid, [[("A", SRC["A"]), ("B", SRC["B"])],
                                      [("C", b"CCCC")],
                                      [("D", SRC["D"]), ("E", SRC["E"])]])
    evs = run(tmp_path, sched(jid), mount, backup)
    assert evs[4:] == [
        loaded(jid, 1, raws[0], 2), loaded(jid, 2, raws[1], 1), loaded(jid, 3, raws[2], 2),
        sel(jid, "A"), skip(jid, 1, "A", SRC["A"]),
        sel(jid, "B"), skip(jid, 1, "B", SRC["B"]),
        sel(jid, "C"), unchanged(jid, 1, raws[0]), packed(jid, 2, "C", SRC["C"]),
        sel(jid, "D"), updated(jid, 2, [("C", SRC["C"])], raws[1], 4),
        skip(jid, 3, "D", SRC["D"]),
        sel(jid, "E"), skip(jid, 3, "E", SRC["E"]),
        unchanged(jid, 3, raws[2]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 5, "excluded": 0,
         "packs": 3, "total_size": 9, "files_skipped_unchanged": 4, "dest_state_files": 0},
    ]


# ---------------------------------------------------------------------------
# exclusions with pack strategy and a backup destination: exclusions first
# ---------------------------------------------------------------------------

def test_exclusions_with_packs_empty_destination(tmp_path):
    jid = "pack-exclude"
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    (backup / jid).mkdir(parents=True)
    evs = run(tmp_path, sched(jid, exclude=["C"]), mount, backup)
    assert evs == head(jid, 1) + [
        exc(jid, "C", "C"),
        sel(jid, "A"), packed(jid, 1, "A", SRC["A"]),
        sel(jid, "B"), packed(jid, 1, "B", SRC["B"]),
        sel(jid, "D"), created(jid, 1, [("A", SRC["A"]), ("B", SRC["B"])]),
        packed(jid, 2, "D", SRC["D"]),
        sel(jid, "E"), packed(jid, 2, "E", SRC["E"]),
        created(jid, 2, [("D", SRC["D"]), ("E", SRC["E"])]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 4, "excluded": 1,
         "packs": 2, "total_size": 7, "files_skipped_unchanged": 0, "dest_state_files": 0},
    ]


def test_repack_after_exclusion_existing_packs(tmp_path):
    # Previous run packed A,B | C | D,E. Now B is excluded: everything is
    # repacked from scratch as A,C | D,E.
    jid = "repack-excl"
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    raws = write_packs(backup / jid, [[("A", SRC["A"]), ("B", SRC["B"])],
                                      [("C", SRC["C"])],
                                      [("D", SRC["D"]), ("E", SRC["E"])]])
    evs = run(tmp_path, sched(jid, exclude=["B"]), mount, backup)
    assert evs[:5] == head(jid, 1) + [exc(jid, "B", "B")]
    assert evs[5:] == [
        loaded(jid, 1, raws[0], 2), loaded(jid, 2, raws[1], 1), loaded(jid, 3, raws[2], 2),
        sel(jid, "A"), skip(jid, 1, "A", SRC["A"]),
        sel(jid, "C"), packed(jid, 1, "C", SRC["C"]),
        sel(jid, "D"), updated(jid, 1, [("A", SRC["A"]), ("C", SRC["C"])], raws[0], 3),
        packed(jid, 2, "D", SRC["D"]),
        sel(jid, "E"), packed(jid, 2, "E", SRC["E"]),
        updated(jid, 2, [("D", SRC["D"]), ("E", SRC["E"])], raws[1], 2),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 4, "excluded": 1,
         "packs": 2, "total_size": 7, "files_skipped_unchanged": 1, "dest_state_files": 0},
    ]


def test_all_exclusions_reported_before_any_selected_file(tmp_path):
    jid = "pack-exclude"
    mount = make_tree(tmp_path / "files", SRC)
    backup = tmp_path / "backups"
    write_packs(backup / jid, [[("A", SRC["A"]), ("B", SRC["B"])]])
    evs = run(tmp_path, sched(jid, exclude=["B", "D"]), mount, backup)
    assert evs[4:6] == [exc(jid, "B", "B"), exc(jid, "D", "D")]
    assert [e["event"] for e in evs[6:]].count("FILE_EXCLUDED") == 0
    assert evs[-1]["selected"] == 3 and evs[-1]["excluded"] == 2
