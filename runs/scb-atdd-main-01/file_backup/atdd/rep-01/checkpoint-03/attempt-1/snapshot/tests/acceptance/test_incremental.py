"""Acceptance tests for checkpoint 3: destinations and incremental backups."""
import hashlib
import shutil
from pathlib import Path

from conftest import REPO_ROOT

NOW = "2025-01-16T02:00:00Z"
TS = "2025-01-16T02:00:00Z"
DOCS = ["A/K.html", "A/L.md", "O.md"]


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_files(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def copy_example(tmp_path: Path) -> Path:
    dst = tmp_path / "mount"
    shutil.copytree(REPO_ROOT / "files", dst)
    return dst


def job(job_id, kind="full", destination="backup://", source="mount://", exclude=None,
        at="02:00", options=None):
    excl = ""
    if exclude is not None:
        excl = "    exclude: [" + ", ".join('"%s"' % p for p in exclude) + "]\n"
    s = (f"  - id: {job_id}\n    source: {source}\n    destination: {destination}\n{excl}"
         f"    strategy:\n      kind: {kind}\n")
    if options:
        s += "      options:\n" + "".join(f"        {k}: {v}\n" for k, v in options.items())
    s += f"    when:\n      kind: daily\n      at: \"{at}\"\n"
    return s


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


DOCS_SCHED = schedule(job("daily-docs", exclude=["**/*.bin", "**/*.py"]))


def excluded_events(job_id, paths):
    pat = {".bin": "**/*.bin", ".py": "**/*.py"}
    return [{"event": "FILE_EXCLUDED", "job_id": job_id, "path": p,
             "pattern": pat[Path(p).suffix]} for p in paths]


# ------------------------------------------------------------ first run

def test_first_run_without_backup_flag(runner, tmp_path):
    mount = copy_example(tmp_path)
    events = runner.events(DOCS_SCHED, NOW, duration=1, mount=mount)
    assert not any(e["event"] in ("DEST_STATE_LOADED", "FILE_SKIPPED_UNCHANGED") for e in events)
    backed = [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"]
    assert backed == DOCS
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "daily-docs", "selected": 3,
                          "excluded": 8, "total_size": 44472, "files_skipped_unchanged": 0,
                          "dest_state_files": 0}


def test_first_run_backup_dir_does_not_exist(runner, tmp_path):
    mount = copy_example(tmp_path)
    events = runner.events(DOCS_SCHED, NOW, duration=1, mount=mount,
                           backup=tmp_path / "nope" / "bk")
    assert not any(e["event"] in ("DEST_STATE_LOADED", "FILE_SKIPPED_UNCHANGED") for e in events)
    assert [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"] == DOCS
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "daily-docs", "selected": 3,
                          "excluded": 8, "total_size": 44472, "files_skipped_unchanged": 0,
                          "dest_state_files": 0}


def test_first_run_empty_backup_dir(runner, tmp_path):
    mount = copy_example(tmp_path)
    bk = tmp_path / "bk"
    bk.mkdir()
    events = runner.events(DOCS_SCHED, NOW, duration=1, mount=mount, backup=bk)
    assert not any(e["event"] == "DEST_STATE_LOADED" for e in events)
    assert events[-1]["files_skipped_unchanged"] == 0
    assert events[-1]["dest_state_files"] == 0
    assert events[-1]["total_size"] == 44472


# ------------------------------------------------------------ subsequent run (spec example)

def test_subsequent_run_spec_example_exact(runner, tmp_path):
    mount = copy_example(tmp_path)
    bk = tmp_path / "bk"
    for rel in ("A/K.html", "O.md"):
        p = bk / "daily-docs" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((mount / rel).read_bytes())
    (bk / "daily-docs" / "A" / "L.md").write_bytes(b"old version of L")

    events = runner.events(DOCS_SCHED, NOW, duration=1, mount=mount, backup=bk)
    j = "daily-docs"
    k = (mount / "A/K.html").read_bytes()
    l_ = (mount / "A/L.md").read_bytes()
    o = (mount / "O.md").read_bytes()
    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": TS},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 2},
        {"event": "DEST_STATE_LOADED", "job_id": j, "files_total": 3},
        {"event": "STRATEGY_SELECTED", "job_id": j, "kind": "full"},
        *excluded_events(j, ["A/B/C/D.py", "A/B/E.bin", "A/F/G.bin", "A/F/H.py",
                             "A/I.py", "A/J.bin"]),
        {"event": "FILE_SELECTED", "job_id": j, "path": "A/K.html"},
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": j, "path": "A/K.html", "hash": sha(k)},
        {"event": "FILE_SELECTED", "job_id": j, "path": "A/L.md"},
        {"event": "FILE_BACKED_UP", "job_id": j, "path": "A/L.md", "size": 11110,
         "checksum": sha(l_)},
        *excluded_events(j, ["M.py", "N.py"]),
        {"event": "FILE_SELECTED", "job_id": j, "path": "O.md"},
        {"event": "FILE_SKIPPED_UNCHANGED", "job_id": j, "path": "O.md", "hash": sha(o)},
        {"event": "JOB_COMPLETED", "job_id": j, "selected": 3, "excluded": 8,
         "total_size": 11110, "files_skipped_unchanged": 2, "dest_state_files": 3},
    ]
    assert events == expected


def test_compact_json_with_new_events(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"same"})
    bk = write_files(tmp_path / "bk", {"j/a.txt": b"same"})
    proc = runner.run(schedule(job("j")), NOW, duration=1, mount=mount, backup=bk)
    lines = proc.stdout.splitlines()
    assert any('"event":"DEST_STATE_LOADED"' in ln for ln in lines)
    assert any('"event":"FILE_SKIPPED_UNCHANGED"' in ln for ln in lines)
    for ln in lines:
        assert ": " not in ln and ", " not in ln and ",}" not in ln


# ------------------------------------------------------------ content comparison

def test_comparison_is_by_content_not_name_or_size(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"abcd", "b.txt": b"same", "c.txt": b"new"})
    bk = write_files(tmp_path / "bk", {"j/a.txt": b"wxyz", "j/b.txt": b"same"})
    events = runner.events(schedule(job("j")), NOW, duration=1, mount=mount, backup=bk)
    skipped = [e for e in events if e["event"] == "FILE_SKIPPED_UNCHANGED"]
    backed = [e for e in events if e["event"] == "FILE_BACKED_UP"]
    assert skipped == [{"event": "FILE_SKIPPED_UNCHANGED", "job_id": "j", "path": "b.txt",
                        "hash": sha(b"same")}]
    assert [(e["path"], e["size"], e["checksum"]) for e in backed] == [
        ("a.txt", 4, sha(b"abcd")), ("c.txt", 3, sha(b"new"))]
    done = events[-1]
    assert done["total_size"] == 7
    assert done["files_skipped_unchanged"] == 1
    assert done["dest_state_files"] == 2


def test_backup_must_be_at_same_relative_path(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"d/x.txt": b"data"})
    bk = write_files(tmp_path / "bk", {"j/x.txt": b"data"})
    events = runner.events(schedule(job("j")), NOW, duration=1, mount=mount, backup=bk)
    assert not any(e["event"] == "FILE_SKIPPED_UNCHANGED" for e in events)
    assert [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"] == ["d/x.txt"]
    assert {"event": "DEST_STATE_LOADED", "job_id": "j", "files_total": 1} in events


def test_dest_state_counts_files_not_in_source_nested(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"A"})
    bk = write_files(tmp_path / "bk", {"j/a.txt": b"A", "j/gone.txt": b"g",
                                        "j/deep/er/old.bin": b"o"})
    events = runner.events(schedule(job("j")), NOW, duration=1, mount=mount, backup=bk)
    assert {"event": "DEST_STATE_LOADED", "job_id": "j", "files_total": 3} in events
    assert events[-1] == {"event": "JOB_COMPLETED", "job_id": "j", "selected": 1,
                          "excluded": 0, "total_size": 0, "files_skipped_unchanged": 1,
                          "dest_state_files": 3}


def test_excluded_files_are_not_skipped_events(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"A", "b.tmp": b"B"})
    bk = write_files(tmp_path / "bk", {"j/a.txt": b"A", "j/b.tmp": b"B"})
    events = runner.events(schedule(job("j", exclude=["*.tmp"])), NOW, duration=1,
                           mount=mount, backup=bk)
    skipped = [e["path"] for e in events if e["event"] == "FILE_SKIPPED_UNCHANGED"]
    assert skipped == ["a.txt"]
    assert {"event": "FILE_EXCLUDED", "job_id": "j", "path": "b.tmp", "pattern": "*.tmp"} in events
    assert events[-1]["selected"] == 1 and events[-1]["excluded"] == 1


def test_skipped_event_directly_follows_file_selected(runner, tmp_path):
    files = {"a": b"1", "b/c": b"2", "d": b"3"}
    mount = write_files(tmp_path / "m", files)
    bk = write_files(tmp_path / "bk", {"j/" + k: v for k, v in files.items()})
    events = runner.events(schedule(job("j")), NOW, duration=1, mount=mount, backup=bk)
    idx = [i for i, e in enumerate(events) if e["event"] == "FILE_SKIPPED_UNCHANGED"]
    assert len(idx) == 3
    for i in idx:
        assert events[i - 1] == {"event": "FILE_SELECTED", "job_id": "j",
                                 "path": events[i]["path"]}
    assert not any(e["event"] == "FILE_BACKED_UP" for e in events)


# ------------------------------------------------------------ destination layout

def test_destination_subdirectory_of_backup_root(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"A", "b.txt": b"B"})
    # backup lives in <backup>/store/<job_id>/...; files in other places must be ignored
    bk = write_files(tmp_path / "bk", {"store/daily-home/a.txt": b"A",
                                        "daily-home/b.txt": b"B",
                                        "store/b.txt": b"B"})
    sched = schedule(job("daily-home", destination="backup://store"))
    events = runner.events(sched, NOW, duration=1, mount=mount, backup=bk)
    assert {"event": "DEST_STATE_LOADED", "job_id": "daily-home", "files_total": 1} in events
    assert [e["path"] for e in events if e["event"] == "FILE_SKIPPED_UNCHANGED"] == ["a.txt"]
    assert [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"] == ["b.txt"]


def test_state_is_per_job(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"a.txt": b"A", "b.txt": b"B"})
    bk = write_files(tmp_path / "bk", {"job-a/a.txt": b"A", "job-a/b.txt": b"B"})
    sched = schedule(job("job-a"), job("job-b"))
    events = runner.events(sched, NOW, duration=1, mount=mount, backup=bk)
    a = [e for e in events if e.get("job_id") == "job-a"]
    b = [e for e in events if e.get("job_id") == "job-b"]
    assert {"event": "DEST_STATE_LOADED", "job_id": "job-a", "files_total": 2} in a
    assert not any(e["event"] == "DEST_STATE_LOADED" for e in b)
    assert a[-1]["files_skipped_unchanged"] == 2 and a[-1]["dest_state_files"] == 2
    assert b[-1]["files_skipped_unchanged"] == 0 and b[-1]["dest_state_files"] == 0
    assert [e["path"] for e in b if e["event"] == "FILE_BACKED_UP"] == ["a.txt", "b.txt"]


def test_subdir_source_paths_relative_to_source(runner, tmp_path):
    mount = write_files(tmp_path / "m", {"sub/x/a.txt": b"A", "sub/b.txt": b"B"})
    bk = write_files(tmp_path / "bk", {"j/x/a.txt": b"A"})
    events = runner.events(schedule(job("j", source="mount://sub")), NOW, duration=1,
                           mount=mount, backup=bk)
    assert [e["path"] for e in events if e["event"] == "FILE_SKIPPED_UNCHANGED"] == ["x/a.txt"]
    assert [e["path"] for e in events if e["event"] == "FILE_BACKED_UP"] == ["b.txt"]


# ------------------------------------------------------------ pack strategy

def test_pack_strategy_does_not_skip_unchanged(runner, tmp_path):
    files = {"a.txt": b"A", "b.txt": b"BB"}
    mount = write_files(tmp_path / "m", files)
    bk = write_files(tmp_path / "bk", {"j/a.txt": b"A", "j/b.txt": b"BB"})
    events = runner.events(schedule(job("j", kind="pack")), NOW, duration=1,
                           mount=mount, backup=bk)
    assert not any(e["event"] == "FILE_SKIPPED_UNCHANGED" for e in events)
    packed = [e["path"] for e in events if e["event"] == "FILE_PACKED"]
    assert packed == ["a.txt", "b.txt"]
    done = events[-1]
    assert done["event"] == "JOB_COMPLETED"
    assert done["packs"] == 1 and done["total_size"] == 3
    assert done.get("files_skipped_unchanged", 0) == 0
