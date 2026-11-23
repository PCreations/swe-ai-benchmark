"""Acceptance tests reproducing QA round 1 failures for checkpoint 3.

QA observations and what they imply:

* ``full_desto`` (extended core): the first divergence was a ``FILE_VERIFIED``
  event for a selected file right after ``DEST_STATE_LOADED`` /
  ``STRATEGY_SELECTED`` matched.  So a ``verify`` job is incremental too: a
  selected file whose SHA-256 equals its backup copy yields
  ``FILE_SKIPPED_UNCHANGED`` instead of ``FILE_VERIFIED``.
* ``verify_all_new``, ``verify_partial_unchanged``, ``all_excluded_with_dest``
  and ``multi_jobs_different_dest``: every preceding event matched, only
  ``JOB_COMPLETED`` differed, and ours carried just ``selected``/``excluded``
  while QA expected more fields.  Full jobs already pass, so these are verify
  jobs: with a ``destination`` they must report ``files_skipped_unchanged``
  and ``dest_state_files``.  (``total_size`` is deliberately not asserted.)
* ``missing destination is rejected``: a job without the now-required
  ``destination`` field must make the program exit with a non-zero status.
"""
import hashlib
import json
import subprocess
import sys

from conftest import SCRIPT, Result

NOW = "2025-01-16T02:00:00Z"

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


def content(rel):
    return (rel * 41).encode()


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


def job_yaml(job_id, kind, exclude, destination="backup://", source="mount://"):
    text = (
        f"  - id: {job_id}\n"
        f"    source: {source}\n"
    )
    if destination is not None:
        text += f"    destination: {json.dumps(destination)}\n"
    text += f"    exclude: {json.dumps(list(exclude))}\n"
    if kind is not None:
        text += f"    strategy:\n      kind: {kind}\n"
    text += '    when:\n      kind: daily\n      at: "02:00"\n'
    return text


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


def run_raw(tmp_path, sched_text, mount, backup=None):
    sched = tmp_path / "schedule.yaml"
    sched.write_text(sched_text)
    args = [sys.executable, str(SCRIPT), "--schedule", str(sched), "--now", NOW,
            "--duration", "0", "--mount", str(mount)]
    if backup is not None:
        args += ["--backup", str(backup)]
    return subprocess.run(args, capture_output=True, text=True, timeout=30,
                          cwd=str(tmp_path), stdin=subprocess.DEVNULL)


def invoke(tmp_path, sched_text, mount, backup=None):
    proc = run_raw(tmp_path, sched_text, mount, backup)
    assert proc.returncode == 0, proc.stderr
    return Result(proc)


def completed(r, job_id):
    done = r.of("JOB_COMPLETED", job_id)
    assert len(done) == 1
    return done[0]


# ------------------------------------------------------------ full_desto


def test_verify_skips_unchanged_files_full_desto(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    # Source is a subtree; all of its files are already backed up unchanged.
    sub = {"C/D.py": files["A/B/C/D.py"], "E.bin": files["A/B/E.bin"]}
    write_files(backup / "store" / "verify-all", sub)
    r = invoke(tmp_path, schedule(job_yaml("verify-all", "verify", [],
                                           destination="backup://store",
                                           source="mount://A/B")), mount, backup)
    kinds = [e["event"] for e in r.events]
    assert kinds == [
        "SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED", "DEST_STATE_LOADED",
        "STRATEGY_SELECTED",
        "FILE_SELECTED", "FILE_SKIPPED_UNCHANGED",
        "FILE_SELECTED", "FILE_SKIPPED_UNCHANGED",
        "JOB_COMPLETED",
    ]
    assert r.events[6] == {"event": "FILE_SKIPPED_UNCHANGED", "job_id": "verify-all",
                           "path": "C/D.py", "hash": sha(sub["C/D.py"])}
    assert r.of("FILE_VERIFIED") == []
    done = completed(r, "verify-all")
    assert done["files_skipped_unchanged"] == 2
    assert done["dest_state_files"] == 2


# ------------------------------------------------------------ verify_partial_unchanged


def test_verify_partial_unchanged(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    exclude = ["**/*.bin"]  # selected: 8 files
    selected = [p for p in TREE if not p.endswith(".bin")]
    unchanged = ["A/I.py", "A/K.html", "O.md"]
    state = {p: files[p] for p in unchanged}
    state["A/L.md"] = b"old content"  # changed since last backup
    write_files(backup / "verify-partial", state)
    r = invoke(tmp_path, schedule(job_yaml("verify-partial", "verify", exclude)),
               mount, backup)
    assert r.of("DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "verify-partial", "files_total": 4}]
    assert [(e["path"], e["hash"]) for e in r.of("FILE_SKIPPED_UNCHANGED")] == [
        (p, sha(files[p])) for p in unchanged]
    assert [e["path"] for e in r.of("FILE_VERIFIED")] == [
        p for p in selected if p not in unchanged]
    done = completed(r, "verify-partial")
    assert (done["selected"], done["excluded"]) == (8, 3)
    assert done["files_skipped_unchanged"] == 3
    assert done["dest_state_files"] == 4


# ------------------------------------------------------------ verify_all_new


def test_verify_all_new_with_unrelated_backup(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    write_files(backup / "verify-new-job", {"old/gone.txt": b"stale"})
    r = invoke(tmp_path, schedule(job_yaml("verify-new-job", "verify",
                                           ["**/*.bin", "**/*.py"])), mount, backup)
    assert r.of("FILE_SKIPPED_UNCHANGED") == []
    assert len(r.of("FILE_VERIFIED")) == 3
    done = completed(r, "verify-new-job")
    assert (done["selected"], done["excluded"]) == (3, 8)
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 1


def test_verify_all_new_empty_destination(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "not-yet-created"
    r = invoke(tmp_path, schedule(job_yaml("verify-new-job", "verify",
                                           ["**/*.bin", "**/*.py"])), mount, backup)
    assert r.of("DEST_STATE_LOADED") == []
    assert len(r.of("FILE_VERIFIED")) == 3
    done = completed(r, "verify-new-job")
    assert (done["selected"], done["excluded"]) == (3, 8)
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


# ------------------------------------------------------------ all_excluded_with_dest


def test_all_excluded_verify_with_dest(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    r = invoke(tmp_path, schedule(job_yaml("all-excluded", "verify", ["**"])),
               mount, backup)
    assert len(r.events) == 16
    assert len(r.of("FILE_EXCLUDED")) == 11
    done = r.events[15]
    assert done["event"] == "JOB_COMPLETED"
    assert (done["selected"], done["excluded"]) == (0, 11)
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


# ------------------------------------------------------------ multi_jobs_different_dest


def test_multi_jobs_different_dest(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    # alpha's backups live in "a", beta's in "b"; each only sees its own.
    write_files(backup / "a" / "alpha-job", {"O.md": files["O.md"]})
    write_files(backup / "b" / "beta-job",
                {"M.py": files["M.py"], "N.py": b"changed", "A/I.py": files["A/I.py"]})
    sched = schedule(
        job_yaml("alpha-job", "full", ["**/*.bin", "**/*.py"], destination="backup://a"),
        job_yaml("beta-job", "verify", ["A/B/**"], destination="backup://b"),
    )
    r = invoke(tmp_path, sched, mount, backup)
    a = completed(r, "alpha-job")
    assert a["files_skipped_unchanged"] == 1 and a["dest_state_files"] == 1
    assert [e["path"] for e in r.of("FILE_SKIPPED_UNCHANGED", "beta-job")] == ["A/I.py", "M.py"]
    b = completed(r, "beta-job")
    assert (b["selected"], b["excluded"]) == (9, 2)
    assert b["files_skipped_unchanged"] == 2
    assert b["dest_state_files"] == 3


# ------------------------------------------------------------ missing destination


def test_missing_destination_is_rejected(tmp_path):
    mount, files = source_tree(tmp_path)
    backup = tmp_path / "bk"
    proc = run_raw(tmp_path, schedule(job_yaml("no-dest", "full", [], destination=None)),
                   mount, backup)
    assert proc.returncode != 0
