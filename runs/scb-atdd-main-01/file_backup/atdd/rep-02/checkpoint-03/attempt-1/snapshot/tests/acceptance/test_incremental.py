"""Acceptance tests for checkpoint 3: destinations and incremental backups."""
import hashlib
import json

from conftest import EXAMPLE_FILES

NOW = "2025-01-16T02:00:00Z"


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def write_tree(root, contents):
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in contents.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def job_yaml(job_id, destination="backup://", source="mount://", exclude=None,
             strategy="full", options=None, at="02:00"):
    lines = [
        f"  - id: {job_id}",
        f"    source: {source}",
        f"    destination: {destination}",
    ]
    if exclude is not None:
        lines.append(f"    exclude: {json.dumps(exclude)}")
    lines += [
        "    strategy:",
        f"      kind: {strategy}",
    ]
    if options:
        lines.append("      options:")
        for k, v in options.items():
            lines.append(f"        {k}: {v}")
    lines += [
        "    when:",
        "      kind: daily",
        f'      at: "{at}"',
    ]
    return "\n".join(lines) + "\n"


def schedule(*jobs):
    return "version: 1\ntimezone: UTC\njobs:\n" + "".join(jobs)


# Example from the specification: files A/K.html, A/L.md, O.md are selected.
DOC_EXCLUDES = ["**/*.bin", "**/*.py"]
L_MD = b"L" * 11110
K_HTML = b"<html>" + b"k" * 20000 + b"</html>"
O_MD = b"# O\n" + b"o" * 13345
DOC_SOURCE = {p: ("data of " + p).encode() for p in EXAMPLE_FILES}
DOC_SOURCE.update({"A/K.html": K_HTML, "A/L.md": L_MD, "O.md": O_MD})
DOC_TOTAL = len(K_HTML) + len(L_MD) + len(O_MD)


def completed(r, job_id):
    got = [e for e in r.raw_events if e["event"] == "JOB_COMPLETED" and e["job_id"] == job_id]
    assert len(got) == 1, r.stdout
    return got[0]


def raw(r, event, job_id=None):
    return [e for e in r.raw_events
            if e["event"] == event and (job_id is None or e.get("job_id") == job_id)]


def docs_expected_prefix(j):
    return [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily",
         "now_local": "2025-01-16T02:00:00Z"},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 2},
    ]


def exc(j, path, pattern):
    return {"event": "FILE_EXCLUDED", "job_id": j, "path": path, "pattern": pattern}


def sel(j, path):
    return {"event": "FILE_SELECTED", "job_id": j, "path": path}


def backed(j, path, data):
    return {"event": "FILE_BACKED_UP", "job_id": j, "path": path, "size": len(data),
            "checksum": sha(data)}


def skipped(j, path, data):
    return {"event": "FILE_SKIPPED_UNCHANGED", "job_id": j, "path": path, "hash": sha(data)}


def file_events(j, k_events, l_events, o_events):
    return (
        [exc(j, "A/B/C/D.py", "**/*.py"), exc(j, "A/B/E.bin", "**/*.bin"),
         exc(j, "A/F/G.bin", "**/*.bin"), exc(j, "A/F/H.py", "**/*.py"),
         exc(j, "A/I.py", "**/*.py"), exc(j, "A/J.bin", "**/*.bin"),
         sel(j, "A/K.html")] + k_events
        + [sel(j, "A/L.md")] + l_events
        + [exc(j, "M.py", "**/*.py"), exc(j, "N.py", "**/*.py"), sel(j, "O.md")] + o_events
    )


def first_run_expected(j):
    return (
        docs_expected_prefix(j)
        + [{"event": "STRATEGY_SELECTED", "job_id": j, "kind": "full"}]
        + file_events(j, [backed(j, "A/K.html", K_HTML)], [backed(j, "A/L.md", L_MD)],
                      [backed(j, "O.md", O_MD)])
        + [{"event": "JOB_COMPLETED", "job_id": j, "selected": 3, "excluded": 8,
            "total_size": DOC_TOTAL, "files_skipped_unchanged": 0, "dest_state_files": 0}]
    )


def test_first_run_without_backup_flag(run, tmp_path):
    mount = write_tree(tmp_path / "src", DOC_SOURCE)
    r = run(schedule(job_yaml("daily-docs", exclude=DOC_EXCLUDES)), NOW, duration=0,
            mount=mount)
    assert r.returncode == 0, r.stderr
    assert r.raw_events == first_run_expected("daily-docs")


def test_first_run_backup_dir_does_not_exist(run, tmp_path):
    mount = write_tree(tmp_path / "src", DOC_SOURCE)
    r = run(schedule(job_yaml("daily-docs", exclude=DOC_EXCLUDES)), NOW, duration=0,
            mount=mount, backup=tmp_path / "no" / "such" / "backup")
    assert r.returncode == 0, r.stderr
    assert r.raw_events == first_run_expected("daily-docs")


def test_first_run_empty_backup_dir(run, tmp_path):
    mount = write_tree(tmp_path / "src", DOC_SOURCE)
    backup = tmp_path / "backup"
    backup.mkdir()
    r = run(schedule(job_yaml("daily-docs", exclude=DOC_EXCLUDES)), NOW, duration=0,
            mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert r.raw_events == first_run_expected("daily-docs")


def test_subsequent_run_spec_example(run, tmp_path):
    j = "daily-docs"
    mount = write_tree(tmp_path / "src", DOC_SOURCE)
    backup = write_tree(tmp_path / "backup", {
        f"{j}/A/K.html": K_HTML,
        f"{j}/A/L.md": b"old version of L",
        f"{j}/O.md": O_MD,
    })
    r = run(schedule(job_yaml(j, exclude=DOC_EXCLUDES)), NOW, duration=0,
            mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    expected = (
        docs_expected_prefix(j)
        + [{"event": "DEST_STATE_LOADED", "job_id": j, "files_total": 3},
           {"event": "STRATEGY_SELECTED", "job_id": j, "kind": "full"}]
        + file_events(j, [skipped(j, "A/K.html", K_HTML)], [backed(j, "A/L.md", L_MD)],
                      [skipped(j, "O.md", O_MD)])
        + [{"event": "JOB_COMPLETED", "job_id": j, "selected": 3, "excluded": 8,
            "total_size": len(L_MD), "files_skipped_unchanged": 2, "dest_state_files": 3}]
    )
    assert r.raw_events == expected


def test_all_unchanged(run, tmp_path):
    j = "daily-docs"
    mount = write_tree(tmp_path / "src", DOC_SOURCE)
    backup = write_tree(tmp_path / "backup", {
        f"{j}/A/K.html": K_HTML, f"{j}/A/L.md": L_MD, f"{j}/O.md": O_MD,
    })
    r = run(schedule(job_yaml(j, exclude=DOC_EXCLUDES)), NOW, duration=0,
            mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_BACKED_UP") == []
    assert [e["path"] for e in raw(r, "FILE_SKIPPED_UNCHANGED", j)] == ["A/K.html", "A/L.md", "O.md"]
    done = completed(r, j)
    assert done["selected"] == 3
    assert done["excluded"] == 8
    assert done["total_size"] == 0
    assert done["files_skipped_unchanged"] == 3
    assert done["dest_state_files"] == 3


def test_skipped_event_directly_follows_selected(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"a": b"same", "b": b"new-b", "c/d": b"same-d"})
    backup = write_tree(tmp_path / "bk", {f"{j}/a": b"same", f"{j}/b": b"old-b",
                                          f"{j}/c/d": b"same-d"})
    r = run(schedule(job_yaml(j)), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    seq = [(e["event"], e.get("path")) for e in r.raw_events]
    assert seq == [
        ("SCHEDULE_PARSED", None), ("JOB_ELIGIBLE", None), ("JOB_STARTED", None),
        ("DEST_STATE_LOADED", None), ("STRATEGY_SELECTED", None),
        ("FILE_SELECTED", "a"), ("FILE_SKIPPED_UNCHANGED", "a"),
        ("FILE_SELECTED", "b"), ("FILE_BACKED_UP", "b"),
        ("FILE_SELECTED", "c/d"), ("FILE_SKIPPED_UNCHANGED", "c/d"),
        ("JOB_COMPLETED", None),
    ]
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j)[0]["hash"] == sha(b"same")
    assert raw(r, "FILE_BACKED_UP", j)[0] == backed(j, "b", b"new-b")


def test_destination_subpath(run, tmp_path):
    j = "daily-home"
    mount = write_tree(tmp_path / "src", {"A/I.py": b"i", "M.py": b"m", "x.tmp": b"t"})
    backup = write_tree(tmp_path / "bk", {
        f"store/{j}/A/I.py": b"i",
        f"store/{j}/M.py": b"old m",
        # Not under the configured destination: must be ignored.
        f"{j}/M.py": b"m",
        f"other/{j}/M.py": b"m",
    })
    r = run(schedule(job_yaml(j, destination="backup://store", exclude=["**/*.tmp"])),
            NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "DEST_STATE_LOADED", j) == [
        {"event": "DEST_STATE_LOADED", "job_id": j, "files_total": 2}]
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j) == [skipped(j, "A/I.py", b"i")]
    assert raw(r, "FILE_BACKED_UP", j) == [backed(j, "M.py", b"m")]
    done = completed(r, j)
    assert done["files_skipped_unchanged"] == 1
    assert done["dest_state_files"] == 2
    assert done["total_size"] == 1


def test_other_jobs_backups_not_used(run, tmp_path):
    mount = write_tree(tmp_path / "src", {"f.txt": b"hello"})
    backup = write_tree(tmp_path / "bk", {"someone-else/f.txt": b"hello"})
    r = run(schedule(job_yaml("mine")), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "DEST_STATE_LOADED") == []
    assert raw(r, "FILE_SKIPPED_UNCHANGED") == []
    assert raw(r, "FILE_BACKED_UP", "mine") == [backed("mine", "f.txt", b"hello")]
    done = completed(r, "mine")
    assert done["files_skipped_unchanged"] == 0
    assert done["dest_state_files"] == 0


def test_empty_job_dir_no_dest_state_event(run, tmp_path):
    mount = write_tree(tmp_path / "src", {"f.txt": b"hello"})
    backup = tmp_path / "bk"
    (backup / "mine" / "emptysub").mkdir(parents=True)
    r = run(schedule(job_yaml("mine")), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "DEST_STATE_LOADED") == []
    assert raw(r, "FILE_BACKED_UP", "mine") == [backed("mine", "f.txt", b"hello")]
    assert completed(r, "mine")["dest_state_files"] == 0


def test_multiple_jobs_independent_state(run, tmp_path):
    mount = write_tree(tmp_path / "src", {"f.txt": b"hello", "g.txt": b"world"})
    backup = write_tree(tmp_path / "bk", {
        "job-a/f.txt": b"hello",
        "job-a/g.txt": b"world",
        "job-b/g.txt": b"stale",
    })
    r = run(schedule(job_yaml("job-b"), job_yaml("job-a"), job_yaml("job-c")),
            NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "DEST_STATE_LOADED") == [
        {"event": "DEST_STATE_LOADED", "job_id": "job-a", "files_total": 2},
        {"event": "DEST_STATE_LOADED", "job_id": "job-b", "files_total": 1},
    ]
    assert [e["path"] for e in raw(r, "FILE_SKIPPED_UNCHANGED", "job-a")] == ["f.txt", "g.txt"]
    assert raw(r, "FILE_BACKED_UP", "job-a") == []
    assert raw(r, "FILE_SKIPPED_UNCHANGED", "job-b") == []
    assert [e["path"] for e in raw(r, "FILE_BACKED_UP", "job-b")] == ["f.txt", "g.txt"]
    assert [e["path"] for e in raw(r, "FILE_BACKED_UP", "job-c")] == ["f.txt", "g.txt"]
    a, b, c = completed(r, "job-a"), completed(r, "job-b"), completed(r, "job-c")
    assert (a["files_skipped_unchanged"], a["dest_state_files"], a["total_size"]) == (2, 2, 0)
    assert (b["files_skipped_unchanged"], b["dest_state_files"], b["total_size"]) == (0, 1, 10)
    assert (c["files_skipped_unchanged"], c["dest_state_files"], c["total_size"]) == (0, 0, 10)


def test_dest_state_counts_files_not_in_source(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"keep": b"k", "skip.bin": b"b"})
    backup = write_tree(tmp_path / "bk", {
        f"{j}/keep": b"k",
        f"{j}/deleted-long-ago": b"gone",
        f"{j}/deep/old/file": b"old",
    })
    r = run(schedule(job_yaml(j, exclude=["*.bin"])), NOW, duration=0, mount=mount,
            backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "DEST_STATE_LOADED", j) == [
        {"event": "DEST_STATE_LOADED", "job_id": j, "files_total": 3}]
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j) == [skipped(j, "keep", b"k")]
    done = completed(r, j)
    assert done["dest_state_files"] == 3
    assert done["files_skipped_unchanged"] == 1
    assert done["selected"] == 1 and done["excluded"] == 1


def test_excluded_file_with_matching_backup_stays_excluded(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"a.txt": b"a", "b.tmp": b"b"})
    backup = write_tree(tmp_path / "bk", {f"{j}/a.txt": b"a", f"{j}/b.tmp": b"b"})
    r = run(schedule(job_yaml(j, exclude=["*.tmp"])), NOW, duration=0, mount=mount,
            backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_EXCLUDED", j) == [exc(j, "b.tmp", "*.tmp")]
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j) == [skipped(j, "a.txt", b"a")]
    done = completed(r, j)
    assert done["files_skipped_unchanged"] == 1
    assert done["dest_state_files"] == 2


def test_comparison_is_by_path(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"x": b"payload", "y": b"other"})
    # Backup holds x's content under y's path and vice versa.
    backup = write_tree(tmp_path / "bk", {f"{j}/y": b"payload", f"{j}/x": b"other"})
    r = run(schedule(job_yaml(j)), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_SKIPPED_UNCHANGED") == []
    assert raw(r, "FILE_BACKED_UP", j) == [backed(j, "x", b"payload"), backed(j, "y", b"other")]


def test_content_compared_not_size(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"f": b"abcd"})
    backup = write_tree(tmp_path / "bk", {f"{j}/f": b"abce"})
    r = run(schedule(job_yaml(j)), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_SKIPPED_UNCHANGED") == []
    assert raw(r, "FILE_BACKED_UP", j) == [backed(j, "f", b"abcd")]


def test_source_subdirectory_paths_relative_to_source(run, tmp_path):
    j = "sub"
    mount = write_tree(tmp_path / "src", {"A/K.html": b"kk", "A/L.md": b"ll", "O.md": b"oo"})
    backup = write_tree(tmp_path / "bk", {f"{j}/K.html": b"kk", f"{j}/A/L.md": b"ll"})
    r = run(schedule(job_yaml(j, source="mount://A")), NOW, duration=0, mount=mount,
            backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j) == [skipped(j, "K.html", b"kk")]
    assert raw(r, "FILE_BACKED_UP", j) == [backed(j, "L.md", b"ll")]
    done = completed(r, j)
    assert done["dest_state_files"] == 2
    assert done["files_skipped_unchanged"] == 1


def test_pack_strategy_not_incremental(run, tmp_path):
    j = "packer"
    contents = {"a": b"aaa", "b": b"bbbb"}
    mount = write_tree(tmp_path / "src", contents)
    backup = write_tree(tmp_path / "bk", {f"{j}/a": b"aaa", f"{j}/b": b"bbbb"})
    r = run(schedule(job_yaml(j, strategy="pack")), NOW, duration=0, mount=mount,
            backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "FILE_SKIPPED_UNCHANGED") == []
    assert [(e["path"], e["size"], e["pack_id"]) for e in raw(r, "FILE_PACKED", j)] == [
        ("a", 3, 1), ("b", 4, 1)]
    assert len(raw(r, "PACK_CREATED", j)) == 1
    done = completed(r, j)
    assert done["selected"] == 2
    assert done["packs"] == 1
    assert done["total_size"] == 7
    assert done.get("files_skipped_unchanged", 0) == 0


def test_new_events_compact_json(run, tmp_path):
    j = "inc"
    mount = write_tree(tmp_path / "src", {"a": b"same", "b": b"new"})
    backup = write_tree(tmp_path / "bk", {f"{j}/a": b"same"})
    r = run(schedule(job_yaml(j)), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert r.stdout.endswith("\n")
    for line in r.stdout.splitlines():
        assert line == json.dumps(json.loads(line), separators=(",", ":"))
    assert raw(r, "DEST_STATE_LOADED", j)
    assert raw(r, "FILE_SKIPPED_UNCHANGED", j)
