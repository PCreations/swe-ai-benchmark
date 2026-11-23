"""Acceptance tests for checkpoint 3: destinations and incremental backups.

Assumptions:
* ``destination: backup://<rel>`` resolves to ``<--backup>/<rel>`` and the
  job's previous backups live in ``<that dir>/<job_id>/<relative path>``.
* Tests pre-populate the destination themselves; whether a run writes files
  into the destination is not asserted.
"""
import hashlib
import json
import subprocess
import sys

from conftest import SCRIPT, Result

NOW = "2025-01-16T02:00:00Z"
JOB = "daily-docs"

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

# Selected with exclude ["**/*.bin", "**/*.py"]: A/K.html, A/L.md, O.md
SELECTED = ["A/K.html", "A/L.md", "O.md"]


def content(rel):
    return (rel * 37).encode()


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_files(base, files):
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return base


def source_tree(tmp_path):
    files = {rel: content(rel) for rel in TREE}
    return write_files(tmp_path / "files", files), files


def schedule(job_id=JOB, destination="backup://", kind="full",
             exclude=("**/*.bin", "**/*.py"), extra_jobs=""):
    return (
        "version: 1\n"
        "timezone: UTC\n"
        "jobs:\n"
        f"  - id: {job_id}\n"
        "    source: mount://\n"
        f"    destination: {json.dumps(destination)}\n"
        f"    exclude: {json.dumps(list(exclude))}\n"
        "    strategy:\n"
        f"      kind: {kind}\n"
        "    when:\n"
        "      kind: daily\n"
        '      at: "02:00"\n'
        + extra_jobs
    )


def invoke(tmp_path, sched_text, mount, backup=None):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(sched_text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", NOW,
            "--duration", "0", "--mount", str(mount)]
    if backup is not None:
        args += ["--backup", str(backup)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=30,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)
    assert proc.returncode == 0, proc.stderr
    return Result(proc)


def check_compact(r):
    for line in r.lines:
        assert line == json.dumps(json.loads(line), separators=(",", ":"))
    assert r.stdout.endswith("\n")


# ---------------------------------------------------------------- first run


def test_first_run_without_backup_flag_backs_up_everything(tmp_path):
    mount, files = source_tree(tmp_path)
    r = invoke(tmp_path, schedule(), mount)
    check_compact(r)
    assert r.of("DEST_STATE_LOADED") == []
    assert r.of("FILE_SKIPPED_UNCHANGED") == []
    assert [e["path"] for e in r.of("FILE_BACKED_UP")] == SELECTED
    assert r.of("JOB_COMPLETED")[0] == {
        "event": "JOB_COMPLETED", "job_id": JOB, "selected": 3, "excluded": 8,
        "total_size": sum(len(files[p]) for p in SELECTED),
        "files_skipped_unchanged": 0, "dest_state_files": 0,
    }


def test_first_run_with_nonexistent_backup_dir(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "does" / "not" / "exist"
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)
    assert r.of("DEST_STATE_LOADED") == []
    assert r.of("FILE_SKIPPED_UNCHANGED") == []
    assert [(e["path"], e["size"], e["checksum"]) for e in r.of("FILE_BACKED_UP")] == [
        (p, len(files[p]), sha(files[p])) for p in SELECTED
    ]
    assert r.of("JOB_COMPLETED")[0] == {
        "event": "JOB_COMPLETED", "job_id": JOB, "selected": 3, "excluded": 8,
        "total_size": sum(len(files[p]) for p in SELECTED),
        "files_skipped_unchanged": 0, "dest_state_files": 0,
    }


def test_empty_backup_dir_and_other_jobs_backups_not_loaded(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    # Backups of a *different* job must not count as this job's state.
    write_files(backup / "other-job", {p: files[p] for p in SELECTED})
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    assert r.of("DEST_STATE_LOADED") == []
    assert r.of("FILE_SKIPPED_UNCHANGED") == []
    assert len(r.of("FILE_BACKED_UP")) == 3
    done = r.of("JOB_COMPLETED")[0]
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


# ---------------------------------------------------------------- subsequent run


def test_subsequent_run_spec_example_full_sequence(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    old = dict((p, files[p]) for p in SELECTED)
    old["A/L.md"] = b"stale content of L"
    write_files(backup / JOB, old)

    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)

    def sel(p):
        return {"event": "FILE_SELECTED", "job_id": JOB, "path": p}

    def exc(p, pat):
        return {"event": "FILE_EXCLUDED", "job_id": JOB, "path": p, "pattern": pat}

    def skip(p):
        return {"event": "FILE_SKIPPED_UNCHANGED", "job_id": JOB, "path": p, "hash": sha(files[p])}

    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": JOB, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": JOB, "exclude_count": 2},
        {"event": "DEST_STATE_LOADED", "job_id": JOB, "files_total": 3},
        {"event": "STRATEGY_SELECTED", "job_id": JOB, "kind": "full"},
        exc("A/B/C/D.py", "**/*.py"),
        exc("A/B/E.bin", "**/*.bin"),
        exc("A/F/G.bin", "**/*.bin"),
        exc("A/F/H.py", "**/*.py"),
        exc("A/I.py", "**/*.py"),
        exc("A/J.bin", "**/*.bin"),
        sel("A/K.html"), skip("A/K.html"),
        sel("A/L.md"),
        {"event": "FILE_BACKED_UP", "job_id": JOB, "path": "A/L.md",
         "size": len(files["A/L.md"]), "checksum": sha(files["A/L.md"])},
        exc("M.py", "**/*.py"),
        exc("N.py", "**/*.py"),
        sel("O.md"), skip("O.md"),
        {"event": "JOB_COMPLETED", "job_id": JOB, "selected": 3, "excluded": 8,
         "total_size": len(files["A/L.md"]), "files_skipped_unchanged": 2,
         "dest_state_files": 3},
    ]
    assert r.events == expected


def test_destination_subdirectory_is_used(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / "store" / JOB, {p: files[p] for p in SELECTED})
    r = invoke(tmp_path, schedule(destination="backup://store"), mount, backup=backup)
    assert r.of("DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": JOB, "files_total": 3}
    ]
    assert [(e["path"], e["hash"]) for e in r.of("FILE_SKIPPED_UNCHANGED")] == [
        (p, sha(files[p])) for p in SELECTED
    ]
    assert r.of("FILE_BACKED_UP") == []
    done = r.of("JOB_COMPLETED")[0]
    assert done["total_size"] == 0
    assert done["files_skipped_unchanged"] == 3
    assert done["dest_state_files"] == 3


def test_new_file_not_in_backup_is_backed_up(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / JOB, {"A/K.html": files["A/K.html"], "O.md": files["O.md"]})
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    assert r.of("DEST_STATE_LOADED")[0]["files_total"] == 2
    assert [e["path"] for e in r.of("FILE_SKIPPED_UNCHANGED")] == ["A/K.html", "O.md"]
    assert [e["path"] for e in r.of("FILE_BACKED_UP")] == ["A/L.md"]
    done = r.of("JOB_COMPLETED")[0]
    assert done["total_size"] == len(files["A/L.md"])
    assert done["files_skipped_unchanged"] == 2
    assert done["dest_state_files"] == 2


def test_same_path_in_different_directory_does_not_match(tmp_path):
    """Comparison is by relative path: identical content elsewhere doesn't count."""
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    # K.html backed up at the wrong location (root instead of A/)
    write_files(backup / JOB, {"K.html": files["A/K.html"], "O.md": files["O.md"]})
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    assert [e["path"] for e in r.of("FILE_SKIPPED_UNCHANGED")] == ["O.md"]
    assert [e["path"] for e in r.of("FILE_BACKED_UP")] == ["A/K.html", "A/L.md"]


def test_skip_event_immediately_follows_file_selected(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / JOB, {"A/K.html": files["A/K.html"]})
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    names = [(e["event"], e.get("path")) for e in r.events]
    i = names.index(("FILE_SELECTED", "A/K.html"))
    assert names[i + 1] == ("FILE_SKIPPED_UNCHANGED", "A/K.html")
    # STRATEGY_SELECTED comes after DEST_STATE_LOADED which comes after JOB_STARTED
    kinds = [e["event"] for e in r.events]
    assert kinds.index("JOB_STARTED") < kinds.index("DEST_STATE_LOADED") < kinds.index("STRATEGY_SELECTED")


def test_multiple_jobs_have_separate_state(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / "job-a", {p: files[p] for p in SELECTED})
    extra = (
        "  - id: job-b\n"
        "    source: mount://\n"
        '    destination: "backup://"\n'
        '    exclude: ["**/*.bin", "**/*.py"]\n'
        "    strategy:\n"
        "      kind: full\n"
        "    when:\n"
        "      kind: daily\n"
        '      at: "02:00"\n'
    )
    r = invoke(tmp_path, schedule(job_id="job-a", extra_jobs=extra), mount, backup=backup)
    assert [e["job_id"] for e in r.of("DEST_STATE_LOADED")] == ["job-a"]
    assert len(r.of("FILE_SKIPPED_UNCHANGED", "job-a")) == 3
    assert r.of("FILE_BACKED_UP", "job-a") == []
    assert r.of("FILE_SKIPPED_UNCHANGED", "job-b") == []
    assert len(r.of("FILE_BACKED_UP", "job-b")) == 3
    assert r.of("JOB_COMPLETED", "job-a")[0]["dest_state_files"] == 3
    assert r.of("JOB_COMPLETED", "job-b")[0]["dest_state_files"] == 0
    assert r.of("JOB_COMPLETED", "job-b")[0]["files_skipped_unchanged"] == 0


# ---------------------------------------------------------------- pack


def test_pack_strategy_does_not_skip_unchanged_files(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / JOB, {p: files[p] for p in SELECTED})
    r = invoke(tmp_path, schedule(kind="pack"), mount, backup=backup)
    check_compact(r)
    assert r.of("FILE_SKIPPED_UNCHANGED") == []
    assert [e["path"] for e in r.of("FILE_PACKED")] == SELECTED
    done = r.of("JOB_COMPLETED")[0]
    assert done["selected"] == 3 and done["excluded"] == 8
    assert done["packs"] == 1
    assert done["total_size"] == sum(len(files[p]) for p in SELECTED)
    assert done.get("files_skipped_unchanged", 0) == 0
