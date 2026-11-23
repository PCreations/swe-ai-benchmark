"""Acceptance tests for checkpoint 3 (destinations + incremental backups).

Only the public CLI is used: `python backup_scheduler.py ...`.

Interpretation used here:
  * `--backup DIR` is the backup root; `destination: backup://` maps to DIR and
    `destination: backup://store` maps to DIR/store.
  * Existing backups of a job live in `<destination>/<job_id>/<relpath>`.
  * A selected file whose SHA-256 matches its backup copy is reported with
    FILE_SKIPPED_UNCHANGED instead of FILE_BACKED_UP (full strategy).
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "backup_scheduler.py"
TIMEOUT = 30
NOW = "2025-01-16T02:00:00Z"
T = "2025-01-16T02:00:00Z"


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_tree(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def run_raw(tmp_path, schedule_text, mount, backup=None, now=NOW, duration=1):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(schedule_text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", now,
            "--mount", str(mount), "--duration", str(duration)]
    if backup is not None:
        args += ["--backup", str(backup)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, f"exit {proc.returncode}\nstdout:{proc.stdout}\nstderr:{proc.stderr}"
    return proc.stdout


def run(tmp_path, schedule_text, mount, backup=None, **kw):
    out = run_raw(tmp_path, schedule_text, mount, backup, **kw)
    assert out.endswith("\n")
    return [json.loads(line) for line in out[:-1].split("\n")]


def job_yaml(job_id, strategy="full", exclude=None, source="mount://",
             destination="backup://", at="02:00"):
    text = f"  - id: {job_id}\n    source: {source}\n    destination: {destination}\n"
    if exclude is not None:
        text += f"    exclude: {json.dumps(exclude)}\n"
    if strategy is not None:
        text += f"    strategy:\n      kind: {strategy}\n"
    text += f"    when:\n      kind: daily\n      at: \"{at}\"\n"
    return text


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


def of(evs, name, jid=None):
    return [e for e in evs if e["event"] == name and (jid is None or e["job_id"] == jid)]


# Example tree (same layout as checkpoint 1) with distinct contents.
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
DOCS_JOB = job_yaml("daily-docs", exclude=["**/*.bin", "**/*.py"])


# ---------------------------------------------------------------------------
# First run: no existing backups
# ---------------------------------------------------------------------------

def _expected_first_run(jid, files):
    evs = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": T},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": 2},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "full"},
    ]
    total = 0
    for rel in sorted(files):
        if rel.endswith((".bin", ".py")):
            pat = "**/*.bin" if rel.endswith(".bin") else "**/*.py"
            evs.append({"event": "FILE_EXCLUDED", "job_id": jid, "path": rel, "pattern": pat})
        else:
            data = files[rel]
            total += len(data)
            evs.append({"event": "FILE_SELECTED", "job_id": jid, "path": rel})
            evs.append({"event": "FILE_BACKED_UP", "job_id": jid, "path": rel,
                        "size": len(data), "checksum": sha(data)})
    evs.append({"event": "JOB_COMPLETED", "job_id": jid, "selected": 3, "excluded": 8,
                "total_size": total, "files_skipped_unchanged": 0, "dest_state_files": 0})
    return evs


def test_first_run_without_backup_flag(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    evs = run(tmp_path, schedule(DOCS_JOB), mount)
    assert evs == _expected_first_run("daily-docs", EXAMPLE)


def test_first_run_backup_dir_does_not_exist(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    evs = run(tmp_path, schedule(DOCS_JOB), mount, backup=tmp_path / "nope" / "backups")
    assert evs == _expected_first_run("daily-docs", EXAMPLE)


def test_first_run_backup_dir_empty(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backups"
    backup.mkdir()
    evs = run(tmp_path, schedule(DOCS_JOB), mount, backup=backup)
    assert evs == _expected_first_run("daily-docs", EXAMPLE)


def test_empty_job_directory_is_no_dest_state(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backups"
    (backup / "daily-docs" / "A").mkdir(parents=True)  # dirs only, no files
    evs = run(tmp_path, schedule(DOCS_JOB), mount, backup=backup)
    assert evs == _expected_first_run("daily-docs", EXAMPLE)


# ---------------------------------------------------------------------------
# Spec example: subsequent run
# ---------------------------------------------------------------------------

def test_spec_example_subsequent_run(tmp_path):
    mount = make_tree(tmp_path / "files", EXAMPLE)
    backup = tmp_path / "backups"
    make_tree(backup / "daily-docs", {
        "A/K.html": EXAMPLE["A/K.html"],
        "A/L.md": b"# old L\n",
        "O.md": EXAMPLE["O.md"],
    })
    evs = run(tmp_path, schedule(DOCS_JOB), mount, backup=backup)
    jid = "daily-docs"

    def exc(p, pat):
        return {"event": "FILE_EXCLUDED", "job_id": jid, "path": p, "pattern": pat}

    def sel(p):
        return {"event": "FILE_SELECTED", "job_id": jid, "path": p}

    def skip(p):
        return {"event": "FILE_SKIPPED_UNCHANGED", "job_id": jid, "path": p,
                "hash": sha(EXAMPLE[p])}

    L = EXAMPLE["A/L.md"]
    assert evs == [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": jid, "kind": "daily", "now_local": T},
        {"event": "JOB_STARTED", "job_id": jid, "exclude_count": 2},
        {"event": "DEST_STATE_LOADED", "job_id": jid, "files_total": 3},
        {"event": "STRATEGY_SELECTED", "job_id": jid, "kind": "full"},
        exc("A/B/C/D.py", "**/*.py"),
        exc("A/B/E.bin", "**/*.bin"),
        exc("A/F/G.bin", "**/*.bin"),
        exc("A/F/H.py", "**/*.py"),
        exc("A/I.py", "**/*.py"),
        exc("A/J.bin", "**/*.bin"),
        sel("A/K.html"), skip("A/K.html"),
        sel("A/L.md"),
        {"event": "FILE_BACKED_UP", "job_id": jid, "path": "A/L.md",
         "size": len(L), "checksum": sha(L)},
        exc("M.py", "**/*.py"),
        exc("N.py", "**/*.py"),
        sel("O.md"), skip("O.md"),
        {"event": "JOB_COMPLETED", "job_id": jid, "selected": 3, "excluded": 8,
         "total_size": len(L), "files_skipped_unchanged": 2, "dest_state_files": 3},
    ]


def test_all_unchanged(tmp_path):
    files = {"a.txt": b"alpha", "d/b.txt": b"beta!", "d/e/c.txt": b"gamma"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "j", files)
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "FILE_BACKED_UP") == []
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == [
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "j", "path": p, "hash": sha(files[p])}
        for p in sorted(files)]
    assert of(evs, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "j", "files_total": 3}]
    done = evs[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["selected"] == 3 and done["excluded"] == 0
    assert done["total_size"] == 0
    assert done["files_skipped_unchanged"] == 3
    assert done["dest_state_files"] == 3


def test_skip_event_immediately_follows_file_selected(tmp_path):
    files = {"a.txt": b"same", "b.txt": b"new content", "c.txt": b"also same"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"a.txt": b"same", "b.txt": b"old", "c.txt": b"also same"})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    seq = [(e["event"], e.get("path")) for e in evs[5:-1]]
    assert seq == [
        ("FILE_SELECTED", "a.txt"), ("FILE_SKIPPED_UNCHANGED", "a.txt"),
        ("FILE_SELECTED", "b.txt"), ("FILE_BACKED_UP", "b.txt"),
        ("FILE_SELECTED", "c.txt"), ("FILE_SKIPPED_UNCHANGED", "c.txt"),
    ]


def test_dest_state_loaded_between_job_started_and_strategy_selected(tmp_path):
    mount = make_tree(tmp_path / "files", {"x": b"1"})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"x": b"1"})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    names = [e["event"] for e in evs]
    assert names[:5] == ["SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED",
                         "DEST_STATE_LOADED", "STRATEGY_SELECTED"]


# ---------------------------------------------------------------------------
# Comparison is by content hash
# ---------------------------------------------------------------------------

def test_same_size_different_content_is_backed_up(tmp_path):
    mount = make_tree(tmp_path / "files", {"f.txt": b"AAAA"})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"f.txt": b"BBBB"})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == []
    assert of(evs, "FILE_BACKED_UP") == [
        {"event": "FILE_BACKED_UP", "job_id": "j", "path": "f.txt", "size": 4,
         "checksum": sha(b"AAAA")}]
    assert evs[-1]["files_skipped_unchanged"] == 0
    assert evs[-1]["dest_state_files"] == 1
    assert evs[-1]["total_size"] == 4


def test_unchanged_despite_different_mtime(tmp_path):
    mount = make_tree(tmp_path / "files", {"f.txt": b"content"})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"f.txt": b"content"})
    os.utime(mount / "f.txt", (2000000000, 2000000000))
    os.utime(backup / "j" / "f.txt", (1000000000, 1000000000))
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == [
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "j", "path": "f.txt",
         "hash": sha(b"content")}]
    assert of(evs, "FILE_BACKED_UP") == []


def test_empty_file_unchanged(tmp_path):
    mount = make_tree(tmp_path / "files", {"empty": b""})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"empty": b""})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == [
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "j", "path": "empty",
         "hash": "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}]


def test_backup_at_different_relative_path_does_not_match(tmp_path):
    mount = make_tree(tmp_path / "files", {"sub/f.txt": b"data"})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"f.txt": b"data", "other/f.txt": b"data"})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == []
    assert [e["path"] for e in of(evs, "FILE_BACKED_UP")] == ["sub/f.txt"]
    assert of(evs, "DEST_STATE_LOADED")[0]["files_total"] == 2
    assert evs[-1]["dest_state_files"] == 2


# ---------------------------------------------------------------------------
# Destination layout
# ---------------------------------------------------------------------------

def test_destination_subdirectory(tmp_path):
    files = {"a.txt": b"aaa", "b.txt": b"bbb"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "store" / "daily-home", {"a.txt": b"aaa"})
    # A copy directly under the backup root is NOT this job's state.
    make_tree(backup / "daily-home", {"b.txt": b"bbb"})
    sched = schedule(job_yaml("daily-home", destination="backup://store"))
    evs = run(tmp_path, sched, mount, backup=backup)
    assert of(evs, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "daily-home", "files_total": 1}]
    assert [e["path"] for e in of(evs, "FILE_SKIPPED_UNCHANGED")] == ["a.txt"]
    assert [e["path"] for e in of(evs, "FILE_BACKED_UP")] == ["b.txt"]
    done = evs[-1]
    assert done["files_skipped_unchanged"] == 1 and done["dest_state_files"] == 1
    assert done["total_size"] == 3


def test_destination_spec_yaml_shape(tmp_path):
    mount = make_tree(tmp_path / "files", {"A/I.py": b"i", "x.tmp": b"t", "M.py": b"m"})
    backup = tmp_path / "backups"
    make_tree(backup / "store" / "daily-home", {"A/I.py": b"i"})
    sched = """version: 1
timezone: "UTC"
jobs:
  - id: "daily-home"
    enabled: true
    when: { kind: "daily", at: "03:30" }
    strategy:
      kind: "full"
    source: mount://
    destination: backup://store
    exclude:
      - "**/*.tmp"
"""
    evs = run(tmp_path, sched, mount, backup=backup, now="2025-01-16T03:30:00Z")
    assert of(evs, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "daily-home", "files_total": 1}]
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == [
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "daily-home", "path": "A/I.py",
         "hash": sha(b"i")}]
    assert [e["path"] for e in of(evs, "FILE_BACKED_UP")] == ["M.py"]
    assert [e["path"] for e in of(evs, "FILE_EXCLUDED")] == ["x.tmp"]


def test_other_jobs_backups_are_ignored(tmp_path):
    mount = make_tree(tmp_path / "files", {"a.txt": b"aaa"})
    backup = tmp_path / "backups"
    make_tree(backup / "other-job", {"a.txt": b"aaa", "z.txt": b"z"})
    evs = run(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert of(evs, "DEST_STATE_LOADED") == []
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == []
    assert [e["path"] for e in of(evs, "FILE_BACKED_UP")] == ["a.txt"]
    assert evs[-1]["files_skipped_unchanged"] == 0
    assert evs[-1]["dest_state_files"] == 0


def test_source_subdirectory_relative_paths(tmp_path):
    files = {"A/I.py": b"i-content", "A/K.html": b"k-content", "O.md": b"o"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    # Backup paths are relative to the job's source (mount://A).
    make_tree(backup / "sub-job", {"I.py": b"i-content", "K.html": b"old"})
    sched = schedule(job_yaml("sub-job", source="mount://A"))
    evs = run(tmp_path, sched, mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == [
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "sub-job", "path": "I.py",
         "hash": sha(b"i-content")}]
    assert of(evs, "FILE_BACKED_UP") == [
        {"event": "FILE_BACKED_UP", "job_id": "sub-job", "path": "K.html",
         "size": 9, "checksum": sha(b"k-content")}]
    assert evs[-1]["dest_state_files"] == 2


def test_dest_state_counts_files_not_in_source_and_excluded(tmp_path):
    files = {"keep.txt": b"keep", "skip.bin": b"bin"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"keep.txt": b"keep", "skip.bin": b"bin",
                             "gone/old.txt": b"deleted from source"})
    evs = run(tmp_path, schedule(job_yaml("j", exclude=["*.bin"])), mount, backup=backup)
    assert of(evs, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "j", "files_total": 3}]
    # Excluded files are never reported as skipped-unchanged.
    assert [e["path"] for e in of(evs, "FILE_SKIPPED_UNCHANGED")] == ["keep.txt"]
    assert of(evs, "FILE_EXCLUDED") == [
        {"event": "FILE_EXCLUDED", "job_id": "j", "path": "skip.bin", "pattern": "*.bin"}]
    done = evs[-1]
    assert done["selected"] == 1 and done["excluded"] == 1
    assert done["files_skipped_unchanged"] == 1 and done["dest_state_files"] == 3


def test_multiple_jobs_independent_state(tmp_path):
    files = {"a.txt": b"aaa", "b.txt": b"bbb"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "job-1", {"a.txt": b"aaa"})
    make_tree(backup / "job-2", {"a.txt": b"aaa", "b.txt": b"bbb"})
    sched = schedule(job_yaml("job-1"), job_yaml("job-2"), job_yaml("job-3"))
    evs = run(tmp_path, sched, mount, backup=backup)
    assert of(evs, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "job-1", "files_total": 1},
        {"event": "DEST_STATE_LOADED", "job_id": "job-2", "files_total": 2},
    ]
    assert [e["path"] for e in of(evs, "FILE_SKIPPED_UNCHANGED", "job-1")] == ["a.txt"]
    assert [e["path"] for e in of(evs, "FILE_SKIPPED_UNCHANGED", "job-2")] == ["a.txt", "b.txt"]
    assert of(evs, "FILE_SKIPPED_UNCHANGED", "job-3") == []
    done = {e["job_id"]: e for e in of(evs, "JOB_COMPLETED")}
    assert (done["job-1"]["files_skipped_unchanged"], done["job-1"]["dest_state_files"],
            done["job-1"]["total_size"]) == (1, 1, 3)
    assert (done["job-2"]["files_skipped_unchanged"], done["job-2"]["dest_state_files"],
            done["job-2"]["total_size"]) == (2, 2, 0)
    assert (done["job-3"]["files_skipped_unchanged"], done["job-3"]["dest_state_files"],
            done["job-3"]["total_size"]) == (0, 0, 6)


# ---------------------------------------------------------------------------
# Pack strategy: no incremental behaviour
# ---------------------------------------------------------------------------

def test_pack_ignores_existing_backups(tmp_path):
    files = {"a.txt": b"aaa", "b.txt": b"bbbb"}
    mount = make_tree(tmp_path / "files", files)
    backup = tmp_path / "backups"
    make_tree(backup / "p", files)
    evs = run(tmp_path, schedule(job_yaml("p", strategy="pack")), mount, backup=backup)
    assert of(evs, "FILE_SKIPPED_UNCHANGED") == []
    assert [(e["path"], e["size"]) for e in of(evs, "FILE_PACKED")] == [("a.txt", 3), ("b.txt", 4)]
    assert len(of(evs, "PACK_CREATED")) == 1
    done = evs[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["packs"] == 1 and done["total_size"] == 7
    assert done.get("files_skipped_unchanged", 0) == 0


# ---------------------------------------------------------------------------
# Output format
# ---------------------------------------------------------------------------

def test_compact_json_with_new_events(tmp_path):
    mount = make_tree(tmp_path / "files", {"a b.txt": b"hi", "c": b"new"})
    backup = tmp_path / "backups"
    make_tree(backup / "j", {"a b.txt": b"hi", "c": b"old"})
    out = run_raw(tmp_path, schedule(job_yaml("j")), mount, backup=backup)
    assert out.endswith("\n") and not out.endswith("\n\n")
    names = []
    for line in out[:-1].split("\n"):
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
        names.append(obj["event"])
    assert "DEST_STATE_LOADED" in names and "FILE_SKIPPED_UNCHANGED" in names
