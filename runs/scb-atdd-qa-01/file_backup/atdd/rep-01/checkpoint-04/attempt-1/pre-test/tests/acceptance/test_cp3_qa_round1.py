"""Checkpoint 3, QA round 1 regression tests (public CLI only).

QA failures and the behaviour they imply:
  * full_desto / verify_partial_unchanged: a `verify` job whose destination
    already holds an identical copy of a selected file must report
    FILE_SKIPPED_UNCHANGED (not FILE_VERIFIED) for it. Incremental skipping
    is only disabled for `pack` (the spec's single exception).
  * verify_all_new / all_excluded_with_dest / multi_jobs_different_dest:
    JOB_COMPLETED of a `verify` job must carry the incremental counters
    `files_skipped_unchanged` and `dest_state_files` (QA observed them
    missing; expected dicts had more keys).
  * missing destination is rejected: `destination` is now required, so a
    schedule containing a job without it must exit with a non-zero status.
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30
NOW = "2025-01-16T02:00:00Z"

EXAMPLE = {
    "A/B/C/D.py": b"print('d')\n",
    "A/B/E.bin": b"\x00\x01E",
    "A/F/G.bin": b"\x00\x02G" * 3,
    "A/F/H.py": b"print('h')\n" * 2,
    "A/I.py": b"import os\n",
    "A/J.bin": b"\xff" * 9,
    "A/K.html": b"<html>K</html>\n" * 40,
    "A/L.md": b"# L\n" * 100,
    "M.py": b"m = 1\n",
    "N.py": b"n = 2\n",
    "O.md": b"# O document\n" * 25,
}


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_tree(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def invoke(tmp_path, text, mount, backup=None):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", NOW,
            "--mount", str(mount), "--duration", "1"]
    if backup is not None:
        args += ["--backup", str(backup)]
    return subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)


def run(tmp_path, text, mount, backup=None):
    proc = invoke(tmp_path, text, mount, backup)
    assert proc.returncode == 0, proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


def job(jid, kind, exclude, source="mount://", destination="backup://"):
    text = f"  - id: {jid}\n    source: {source}\n"
    if destination is not None:
        text += f"    destination: {destination}\n"
    text += f"    exclude: {json.dumps(exclude)}\n"
    if kind is not None:
        text += f"    strategy:\n      kind: {kind}\n"
    return text + "    when:\n      kind: daily\n      at: \"02:00\"\n"


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


def completed(evs, jid):
    done = [e for e in evs if e["event"] == "JOB_COMPLETED" and e["job_id"] == jid]
    assert len(done) == 1, evs
    return done[0]


# ---------------------------------------------------------------------------
# verify uses destination state (full_desto, verify_partial_unchanged)
# ---------------------------------------------------------------------------

def test_verify_skips_unchanged_files_from_subdir_source(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backup"
    # Previous backup of source mount://A/B: C/D.py identical, E.bin changed.
    make_tree(backup / "verify-all", {"C/D.py": EXAMPLE["A/B/C/D.py"],
                                      "E.bin": b"old"})
    evs = run(tmp_path, schedule(job("verify-all", "verify", [], source="mount://A/B")),
              mount, backup)
    jid = "verify-all"
    assert evs == [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": 0},
        {"event": "DEST_STATE_LOADED", "job_id": jid, "files_total": 2},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "verify"},
        {"event": "FILE_SELECTED", "job_id": jid, "path": "C/D.py"},
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": jid, "path": "C/D.py",
         "hash": sha(EXAMPLE["A/B/C/D.py"])},
        {"event": "FILE_SELECTED", "job_id": jid, "path": "E.bin"},
        {"event": "FILE_VERIFIED", "job_id": jid, "path": "E.bin",
         "size": len(EXAMPLE["A/B/E.bin"]), "checksum": sha(EXAMPLE["A/B/E.bin"])},
        evs[-1],
    ]
    done = evs[-1]
    assert done["event"] == "JOB_COMPLETED" and done["job_id"] == jid
    assert done["selected"] == 2 and done["excluded"] == 0
    assert done["files_skipped_unchanged"] == 1
    assert done["dest_state_files"] == 2


def test_verify_partial_unchanged_counts(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backup"
    jid = "verify-partial"
    # selected: A/K.html, A/L.md, M.py, N.py, O.md (5); excluded: 3 .bin
    make_tree(backup / jid, {"A/K.html": EXAMPLE["A/K.html"], "M.py": EXAMPLE["M.py"],
                             "O.md": b"changed"})
    evs = run(tmp_path, schedule(job(jid, "verify", ["**/*.bin", "A/*.py", "A/**/*.py"])),
              mount, backup)
    skipped = [e["path"] for e in evs if e["event"] == "FILE_SKIPPED_UNCHANGED"]
    verified = [e["path"] for e in evs if e["event"] == "FILE_VERIFIED"]
    assert skipped == ["A/K.html", "M.py"]
    assert verified == ["A/L.md", "N.py", "O.md"]
    done = completed(evs, jid)
    assert done["selected"] == 5 and done["excluded"] == 6  # 3 .bin + 3 .py under A/
    assert done["files_skipped_unchanged"] == 2
    assert done["dest_state_files"] == 3


# ---------------------------------------------------------------------------
# verify JOB_COMPLETED carries the incremental counters
# ---------------------------------------------------------------------------

def test_verify_all_new_job_completed_has_counters(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    jid = "verify-new-job"
    evs = run(tmp_path, schedule(job(jid, "verify", ["**/*.bin", "**/*.py"])),
              mount, tmp_path / "missing-backup")
    assert [e["event"] for e in evs].count("FILE_VERIFIED") == 3
    assert not any(e["event"] == "DEST_STATE_LOADED" for e in evs)
    done = completed(evs, jid)
    assert done["selected"] == 3 and done["excluded"] == 8
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


def test_verify_all_excluded_job_completed_has_counters(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    jid = "all-excluded"
    evs = run(tmp_path, schedule(job(jid, "verify", ["**"], destination="backup://store")),
              mount, tmp_path / "backup")
    done = completed(evs, jid)
    assert done["selected"] == 0 and done["excluded"] == 11
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


def test_multi_jobs_different_destinations_verify_counters(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backup"
    make_tree(backup / "store-b" / "beta-job", {"M.py": EXAMPLE["M.py"],
                                               "N.py": EXAMPLE["N.py"]})
    evs = run(tmp_path, schedule(
        job("alpha-job", "full", ["**/*.py"], destination="backup://store-a"),
        job("beta-job", "verify", ["**/*.md"], destination="backup://store-b"),
    ), mount, backup)
    alpha = completed(evs, "alpha-job")
    assert alpha["files_skipped_unchanged"] == 0 and alpha["dest_state_files"] == 0
    beta = completed(evs, "beta-job")
    assert beta["selected"] == 9 and beta["excluded"] == 2
    assert beta["files_skipped_unchanged"] == 2
    assert beta["dest_state_files"] == 2


# ---------------------------------------------------------------------------
# destination is required
# ---------------------------------------------------------------------------

def test_missing_destination_is_rejected(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    proc = invoke(tmp_path, schedule(job("no-dest", "full", [], destination=None)), mount)
    assert proc.returncode != 0, proc.stdout


def test_missing_destination_is_rejected_with_backup_flag(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    proc = invoke(tmp_path, schedule(job("has-dest", "full", []),
                                     job("no-dest", None, [], destination=None)),
                  mount, tmp_path / "backup")
    assert proc.returncode != 0, proc.stdout
