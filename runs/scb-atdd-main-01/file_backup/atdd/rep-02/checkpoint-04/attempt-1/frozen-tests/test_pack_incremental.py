"""Acceptance tests for checkpoint 4: incremental pack strategy (reading existing packs)."""
import hashlib
import io
import json
import tarfile

NOW = "2025-01-15T02:00:00Z"
J = "dummy-archive"

SRC = {"A": b"a", "B": b"bb", "C": b"cc", "D": b"ddd", "E": b"e"}


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def make_tar(entries):
    """Deterministic tar for [(name, bytes), ...] (same format as PACK_CREATED tars)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def write_tree(root, contents):
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in contents.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def write_packs(job_dir, packs):
    """packs: dict name -> [(member, bytes)]; returns dict name -> tar bytes."""
    job_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, entries in packs.items():
        tar = make_tar(entries)
        (job_dir / name).write_bytes(tar)
        out[name] = tar
    return out


def schedule(job_id=J, max_pack_bytes=4, destination="backup://", exclude=None):
    lines = [
        "version: 1",
        "timezone: UTC",
        "jobs:",
        f"  - id: {job_id}",
        "    source: mount://",
        f"    destination: {destination}",
    ]
    if exclude is not None:
        lines.append(f"    exclude: {json.dumps(exclude)}")
    lines += [
        "    strategy:",
        "      kind: pack",
        "      options:",
        f"        max_pack_bytes: {max_pack_bytes}",
        "    when:",
        "      kind: daily",
        '      at: "02:00"',
    ]
    return "\n".join(lines) + "\n"


def prefix(j=J):
    return [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": j, "kind": "pack"},
    ]


def loaded(name, entries, tar, j=J):
    return {"event": "PACK_LOADED", "job_id": j, "name": name,
            "files_total": len(entries), "checksum": sha(tar)}


def skip(pid, path, data, j=J):
    return {"event": "PACK_SKIP_UNCHANGED", "job_id": j, "pack_id": pid, "path": path,
            "size": len(data), "hash": sha(data)}


def packed(pid, path, data, j=J):
    return {"event": "FILE_PACKED", "job_id": j, "pack_id": pid, "path": path,
            "size": len(data)}


def unchanged(name, tar, j=J):
    return {"event": "PACK_UNCHANGED", "job_id": j, "name": name, "checksum": sha(tar)}


def created(name, entries, j=J):
    tar = make_tar(entries)
    return {"event": "PACK_CREATED", "job_id": j, "name": name,
            "size": sum(len(d) for _, d in entries), "timestamp": NOW,
            "checksum": sha(tar), "tar_size": len(tar)}


def updated(name, entries, old_entries, old_tar, j=J):
    tar = make_tar(entries)
    return {"event": "PACK_UPDATED", "job_id": j, "name": name,
            "size": sum(len(d) for _, d in entries), "checksum": sha(tar),
            "timestamp": NOW, "tar_size": len(tar),
            "old_size": sum(len(d) for _, d in old_entries), "old_checksum": sha(old_tar)}


def raw(r, event):
    return [e for e in r.raw_events if e["event"] == event]


def check_selected_order(r, paths):
    """FILE_SELECTED events appear in order, each directly before or after nothing
    but always before the per-file pack event of the same path."""
    events = r.raw_events
    assert [e["path"] for e in raw(r, "FILE_SELECTED")] == paths
    for i, e in enumerate(events):
        if e["event"] in ("FILE_PACKED", "PACK_SKIP_UNCHANGED"):
            sel = [k for k, x in enumerate(events)
                   if x["event"] == "FILE_SELECTED" and x["path"] == e["path"]]
            assert sel and sel[0] < i, e
            # nothing but pack-finalisation events between selection and file event
            between = events[sel[0] + 1:i]
            assert all(x["event"] in ("PACK_CREATED", "PACK_UPDATED", "PACK_UNCHANGED")
                       for x in between), between


def without_selected(r):
    return [e for e in r.raw_events if e["event"] != "FILE_SELECTED"]


def standard_packs():
    return {
        "pack-1.tar": [("A", SRC["A"]), ("B", SRC["B"])],
        "pack-2.tar": [("C", SRC["C"])],
        "pack-3.tar": [("D", SRC["D"]), ("E", SRC["E"])],
    }


# --------------------------------------------------------------------------


def test_first_run_empty_destination(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    backup.mkdir()
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "PACK_LOADED") == []
    assert raw(r, "PACK_UNCHANGED") == [] and raw(r, "PACK_UPDATED") == []
    assert raw(r, "PACK_SKIP_UNCHANGED") == []
    p = standard_packs()
    assert raw(r, "PACK_CREATED") == [created(n, e) for n, e in p.items()]
    assert [(e["path"], e["pack_id"]) for e in raw(r, "FILE_PACKED")] == [
        ("A", 1), ("B", 1), ("C", 2), ("D", 3), ("E", 3)]
    done = raw(r, "JOB_COMPLETED")
    assert len(done) == 1
    assert done[0]["packs"] == 3 and done[0]["total_size"] == 9
    assert done[0].get("files_skipped_unchanged", 0) == 0


def test_all_files_unchanged(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    p = standard_packs()
    tars = write_packs(backup / J, p)
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    loads = [loaded(n, p[n], tars[n]) for n in ("pack-1.tar", "pack-2.tar", "pack-3.tar")]
    assert r.raw_events[:7] == prefix() + loads
    assert r.raw_events[7] == {"event": "FILE_SELECTED", "job_id": J, "path": "A"}
    assert without_selected(r) == prefix() + loads + [
        skip(1, "A", SRC["A"]), skip(1, "B", SRC["B"]),
        unchanged("pack-1.tar", tars["pack-1.tar"]),
        skip(2, "C", SRC["C"]),
        unchanged("pack-2.tar", tars["pack-2.tar"]),
        skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"]),
        unchanged("pack-3.tar", tars["pack-3.tar"]),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 3,
         "total_size": 9, "files_skipped_unchanged": 5, "dest_state_files": 0},
    ]
    check_selected_order(r, ["A", "B", "C", "D", "E"])
    assert raw(r, "FILE_PACKED") == [] and raw(r, "PACK_CREATED") == []


def test_some_files_changed_spec_example(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    old = {
        "pack-1.tar": [("A", b"aaa")],
        "pack-2.tar": [("C", b"cccc")],
        "pack-3.tar": [("D", SRC["D"]), ("E", SRC["E"])],
    }
    tars = write_packs(backup / J, old)
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    loads = [loaded(n, old[n], tars[n]) for n in ("pack-1.tar", "pack-2.tar", "pack-3.tar")]
    assert without_selected(r) == prefix() + loads + [
        packed(1, "A", SRC["A"]), packed(1, "B", SRC["B"]),
        updated("pack-1.tar", [("A", SRC["A"]), ("B", SRC["B"])], old["pack-1.tar"],
                tars["pack-1.tar"]),
        packed(2, "C", SRC["C"]),
        updated("pack-2.tar", [("C", SRC["C"])], old["pack-2.tar"], tars["pack-2.tar"]),
        skip(3, "D", SRC["D"]), skip(3, "E", SRC["E"]),
        unchanged("pack-3.tar", tars["pack-3.tar"]),
        {"event": "JOB_COMPLETED", "job_id": J, "selected": 5, "excluded": 0, "packs": 3,
         "total_size": 9, "files_skipped_unchanged": 2, "dest_state_files": 0},
    ]
    check_selected_order(r, ["A", "B", "C", "D", "E"])
    upd = raw(r, "PACK_UPDATED")
    assert [(e["old_size"], e["size"]) for e in upd] == [(3, 3), (4, 2)]
    assert all(e["tar_size"] == 10240 for e in upd)


def test_same_size_content_change_updates_pack(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    old = standard_packs()
    old["pack-3.tar"] = [("D", b"ddX"), ("E", SRC["E"])]
    tars = write_packs(backup / J, old)
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "PACK_UNCHANGED") == [unchanged("pack-1.tar", tars["pack-1.tar"]),
                                        unchanged("pack-2.tar", tars["pack-2.tar"])]
    assert raw(r, "PACK_UPDATED") == [
        updated("pack-3.tar", [("D", SRC["D"]), ("E", SRC["E"])], old["pack-3.tar"],
                tars["pack-3.tar"])]
    assert packed(3, "D", SRC["D"]) in raw(r, "FILE_PACKED")
    assert raw(r, "PACK_CREATED") == []
    assert [e["path"] for e in raw(r, "PACK_SKIP_UNCHANGED")][:3] == ["A", "B", "C"]
    done = raw(r, "JOB_COMPLETED")[0]
    assert done["packs"] == 3 and done["total_size"] == 9


def test_new_pack_beyond_existing_is_created(run, tmp_path):
    src = dict(SRC)
    src["F"] = b"ffff"
    mount = write_tree(tmp_path / "src", src)
    backup = tmp_path / "bk"
    tars = write_packs(backup / J, standard_packs())
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert len(raw(r, "PACK_LOADED")) == 3
    assert raw(r, "PACK_UNCHANGED") == [unchanged(n, tars[n])
                                        for n in ("pack-1.tar", "pack-2.tar", "pack-3.tar")]
    assert raw(r, "PACK_UPDATED") == []
    assert raw(r, "FILE_PACKED") == [packed(4, "F", src["F"])]
    assert raw(r, "PACK_CREATED") == [created("pack-4.tar", [("F", src["F"])])]
    done = raw(r, "JOB_COMPLETED")
    assert done == [{"event": "JOB_COMPLETED", "job_id": J, "selected": 6, "excluded": 0,
                     "packs": 4, "total_size": 13, "files_skipped_unchanged": 5,
                     "dest_state_files": 0}]
    assert r.raw_events[-2]["event"] == "PACK_CREATED"


def test_max_pack_bytes_applies_when_updating(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    # Old pack-1 holds A, B and C (5 bytes) which exceeds the current 4-byte limit.
    old = {"pack-1.tar": [("A", SRC["A"]), ("B", SRC["B"]), ("C", SRC["C"])]}
    tars = write_packs(backup / J, old)
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "PACK_LOADED") == [loaded("pack-1.tar", old["pack-1.tar"],
                                            tars["pack-1.tar"])]
    per_file = [(e["path"], e["pack_id"]) for e in r.raw_events
                if e["event"] in ("FILE_PACKED", "PACK_SKIP_UNCHANGED")]
    assert per_file == [("A", 1), ("B", 1), ("C", 2), ("D", 3), ("E", 3)]
    assert raw(r, "PACK_UPDATED") == [
        updated("pack-1.tar", [("A", SRC["A"]), ("B", SRC["B"])], old["pack-1.tar"],
                tars["pack-1.tar"])]
    assert raw(r, "PACK_UNCHANGED") == []
    assert raw(r, "PACK_CREATED") == [
        created("pack-2.tar", [("C", SRC["C"])]),
        created("pack-3.tar", [("D", SRC["D"]), ("E", SRC["E"])]),
    ]
    for e in raw(r, "PACK_UPDATED") + raw(r, "PACK_CREATED"):
        assert e["size"] <= 4
    done = raw(r, "JOB_COMPLETED")[0]
    assert done["packs"] == 3 and done["total_size"] == 9


def test_destination_subpath_and_other_jobs_ignored(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    p = standard_packs()
    tars = write_packs(backup / "store" / J, p)
    # Packs at the wrong location / for another job must be ignored.
    write_packs(backup / J, {"pack-1.tar": [("A", b"zzz")]})
    write_packs(backup / "store" / "other-job", {"pack-1.tar": [("A", b"yyy")]})
    r = run(schedule(destination="backup://store"), NOW, duration=0, mount=mount,
            backup=backup)
    assert r.returncode == 0, r.stderr
    assert raw(r, "PACK_LOADED") == [loaded(n, p[n], tars[n])
                                     for n in ("pack-1.tar", "pack-2.tar", "pack-3.tar")]
    assert len(raw(r, "PACK_UNCHANGED")) == 3
    assert raw(r, "FILE_PACKED") == []
    assert raw(r, "JOB_COMPLETED")[0]["files_skipped_unchanged"] == 5


def test_no_backup_flag_behaves_like_first_run(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    r = run(schedule(), NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    assert raw(r, "PACK_LOADED") == []
    assert raw(r, "PACK_SKIP_UNCHANGED") == []
    assert raw(r, "PACK_CREATED") == [created(n, e) for n, e in standard_packs().items()]


def test_new_events_compact_json(run, tmp_path):
    mount = write_tree(tmp_path / "src", SRC)
    backup = tmp_path / "bk"
    write_packs(backup / J, {
        "pack-1.tar": [("A", b"aaa")],
        "pack-2.tar": [("C", SRC["C"])],
        "pack-3.tar": [("D", SRC["D"]), ("E", SRC["E"])],
    })
    r = run(schedule(), NOW, duration=0, mount=mount, backup=backup)
    assert r.returncode == 0, r.stderr
    assert r.stdout.endswith("\n")
    for line in r.stdout.splitlines():
        assert line == json.dumps(json.loads(line), separators=(",", ":"))
    kinds = {e["event"] for e in r.raw_events}
    assert {"PACK_LOADED", "PACK_UPDATED", "PACK_UNCHANGED", "PACK_SKIP_UNCHANGED"} <= kinds
