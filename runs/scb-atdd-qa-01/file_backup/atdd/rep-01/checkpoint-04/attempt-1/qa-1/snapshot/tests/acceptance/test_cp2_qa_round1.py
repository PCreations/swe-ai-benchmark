"""Checkpoint 2, QA round 1 regression tests.

QA findings reproduced here:
  * verify jobs: JOB_COMPLETED must not carry `total_size` (verify copies
    nothing); it is exactly {event, job_id, selected, excluded}.
    (QA: extended core [verify], multi_strategy_jobs, strategy_sorting,
    verify_complex_globs, verify_no_files)
  * pack jobs: a pack that exceeds max_pack_bytes on its own is NOT finalized
    eagerly; like every pack it is finalized when the next selected file
    arrives (after that file's FILE_SELECTED) or at job end, after any
    remaining FILE_EXCLUDED events.
    (QA: extended core [pack], pack_tiny_max, pack_single_large_file)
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
NOW = "2025-09-10T03:30:00Z"
EXAMPLE_FILES = [
    "A/B/C/D.py", "A/B/E.bin", "A/F/G.bin", "A/F/H.py", "A/I.py", "A/J.bin",
    "A/K.html", "A/L.md", "M.py", "N.py", "O.md",
]


def make_tree(root, files):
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

def run(tmp_path, text, mount):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(with_destination(text))
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", NOW,
         "--mount", str(mount), "--duration", "1"],
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path),
        stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    evs = [json.loads(line) for line in proc.stdout.splitlines()]
    # Checkpoint 3: JOB_COMPLETED may include the optional incremental-backup
    # counters files_skipped_unchanged / dest_state_files; ignore them here.
    return [{k: v for k, v in e.items()
             if not (e["event"] == "JOB_COMPLETED"
                     and k in ("files_skipped_unchanged", "dest_state_files"))}
            for e in evs]


def job(job_id, kind, exclude=None, max_bytes=None):
    t = f"  - id: {job_id}\n    source: mount://\n"
    if exclude is not None:
        t += f"    exclude: {json.dumps(exclude)}\n"
    t += f"    strategy:\n      kind: {kind}\n"
    if max_bytes is not None:
        t += f"      options:\n        max_pack_bytes: {max_bytes}\n"
    t += "    when:\n      kind: daily\n      at: \"03:30\"\n"
    return t


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


def tar_sha(entries):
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
    raw = buf.getvalue()
    return "sha256:" + hashlib.sha256(raw).hexdigest(), len(raw)


def completed(evs, jid):
    return [e for e in evs if e["event"] == "JOB_COMPLETED" and e["job_id"] == jid]


# ---------------------------------------------------------------------------
# verify: JOB_COMPLETED has no total_size
# ---------------------------------------------------------------------------

def test_verify_example_job_completed_has_no_total_size(tmp_path):
    files = {f: (f.encode() * 7) for f in EXAMPLE_FILES}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, schedule(job("daily-home", "verify", ["A/*", "*.py", "**/*.bin"])), mount)
    assert evs[-1] == {"event": "JOB_COMPLETED", "job_id": "daily-home",
                       "selected": 3, "excluded": 8}


def test_verify_no_files_job_completed(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE_FILES)
    evs = run(tmp_path, schedule(job("verify-empty", "verify", ["**"])), mount)
    assert evs[-1] == {"event": "JOB_COMPLETED", "job_id": "verify-empty",
                       "selected": 0, "excluded": 11}


def test_multi_strategy_jobs_completed_fields(tmp_path):
    files = {f: (b"x" * (i + 1)) for i, f in enumerate(EXAMPLE_FILES)}
    mount = make_tree(tmp_path / "files", files)
    sched = schedule(job("full-job", "full", ["**/*.bin"]),
                     job("pack-job", "pack", ["**/*.bin"]),
                     job("verify-job", "verify", ["**/*.bin"]))
    evs = run(tmp_path, sched, mount)
    sel_sizes = sum(len(files[f]) for f in EXAMPLE_FILES if not f.endswith(".bin"))
    assert completed(evs, "full-job") == [{"event": "JOB_COMPLETED", "job_id": "full-job",
                                           "selected": 8, "excluded": 3, "total_size": sel_sizes}]
    assert completed(evs, "pack-job") == [{"event": "JOB_COMPLETED", "job_id": "pack-job",
                                           "selected": 8, "excluded": 3, "packs": 1,
                                           "total_size": sel_sizes}]
    assert completed(evs, "verify-job") == [{"event": "JOB_COMPLETED", "job_id": "verify-job",
                                             "selected": 8, "excluded": 3}]


# ---------------------------------------------------------------------------
# pack: oversized packs are finalized lazily
# ---------------------------------------------------------------------------

PACK_FILES = {"file1": b"a" * 28, "file2": b"b" * 4, "file3": b"c" * 31,
              "file4": b"d" * 33, "file5": b"e" * 10}
T = NOW


def pc(jid, n, entries):
    checksum, tar_size = tar_sha(entries)
    return {"event": "PACK_CREATED", "job_id": jid, "name": f"pack-{n}.tar",
            "size": sum(len(d) for _, d in entries), "timestamp": T,
            "checksum": checksum, "tar_size": tar_size}


def fp(jid, n, p, size):
    return {"event": "FILE_PACKED", "job_id": jid, "pack_id": n, "path": p, "size": size}


def fs(jid, p):
    return {"event": "FILE_SELECTED", "job_id": jid, "path": p}


def head(jid, exclude_count=0):
    return [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": T},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": exclude_count},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "pack"},
    ]


def test_pack_example2_full_event_stream(tmp_path):
    jid = "complete-archive"
    mount = make_tree(tmp_path / "files", PACK_FILES)
    evs = run(tmp_path, schedule(job(jid, "pack", max_bytes=32)), mount)
    F = PACK_FILES
    assert evs == head(jid) + [
        fs(jid, "file1"), fp(jid, 1, "file1", 28),
        fs(jid, "file2"), fp(jid, 1, "file2", 4),
        fs(jid, "file3"), pc(jid, 1, [("file1", F["file1"]), ("file2", F["file2"])]),
        fp(jid, 2, "file3", 31),
        fs(jid, "file4"), pc(jid, 2, [("file3", F["file3"])]), fp(jid, 3, "file4", 33),
        fs(jid, "file5"), pc(jid, 3, [("file4", F["file4"])]), fp(jid, 4, "file5", 10),
        pc(jid, 4, [("file5", F["file5"])]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 5, "excluded": 0,
         "packs": 4, "total_size": 106},
    ]


def test_pack_tiny_max_every_file_oversized(tmp_path):
    jid = "pack-tiny"
    files = {"file1": b"a" * 28, "file2": b"b" * 4, "file3": b"c" * 31}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, schedule(job(jid, "pack", max_bytes=1)), mount)
    assert evs == head(jid) + [
        fs(jid, "file1"), fp(jid, 1, "file1", 28),
        fs(jid, "file2"), pc(jid, 1, [("file1", files["file1"])]), fp(jid, 2, "file2", 4),
        fs(jid, "file3"), pc(jid, 2, [("file2", files["file2"])]), fp(jid, 3, "file3", 31),
        pc(jid, 3, [("file3", files["file3"])]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 3, "excluded": 0,
         "packs": 3, "total_size": 63},
    ]


def test_pack_single_large_file_finalized_after_trailing_exclusions(tmp_path):
    jid = "large-file-pack"
    big = bytes(range(256)) * 80  # 20480 bytes
    files = {"a.big": big, "b.skip": b"1", "c.skip": b"22"}
    mount = make_tree(tmp_path / "files", files)
    evs = run(tmp_path, schedule(job(jid, "pack", ["*.skip"], max_bytes=1024)), mount)
    assert evs == head(jid, 1) + [
        fs(jid, "a.big"), fp(jid, 1, "a.big", len(big)),
        {"event": "FILE_EXCLUDED", "job_id": jid, "path": "b.skip", "pattern": "*.skip"},
        {"event": "FILE_EXCLUDED", "job_id": jid, "path": "c.skip", "pattern": "*.skip"},
        pc(jid, 1, [("a.big", big)]),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 1, "excluded": 2,
         "packs": 1, "total_size": len(big)},
    ]
