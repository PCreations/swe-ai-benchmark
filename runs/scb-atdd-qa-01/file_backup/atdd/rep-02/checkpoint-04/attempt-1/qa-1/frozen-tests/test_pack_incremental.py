"""Acceptance tests for checkpoint 4: incremental pack strategy.

Assumptions:
* Existing packs live in ``<--backup>/<rel>/<job_id>/pack-N.tar`` for
  ``destination: backup://<rel>``.
* Tests pre-populate packs themselves using the deterministic tar format
  from checkpoint 2 (GNU format, mtime/uid/gid 0, mode 0644, empty names).
* A file is "unchanged" when the existing pack with the same pack id holds
  the same path with identical content.
* ``PACK_LOADED.checksum`` / ``PACK_UPDATED.old_checksum`` are SHA-256 of the
  existing tar file bytes; ``old_size`` is the sum of member sizes.
"""
import hashlib
import io
import json
import subprocess
import sys
import tarfile

from conftest import SCRIPT, Result

NOW = "2025-01-15T02:00:00Z"
JOB = "dummy-archive"

SRC = {"A": b"a", "B": b"bb", "C": b"cc", "D": b"ddd", "E": b"e"}


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def tar_bytes(entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as tf:
        for name, data in entries:
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            ti.mtime = 0
            ti.mode = 0o644
            ti.uid = ti.gid = 0
            ti.uname = ti.gname = ""
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def write_files(base, files):
    for rel, data in files.items():
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return base


def write_packs(job_dir, packs):
    """packs: dict name -> list[(member, bytes)]; returns name -> tar bytes."""
    job_dir.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, entries in packs.items():
        raw = tar_bytes(entries)
        (job_dir / name).write_bytes(raw)
        out[name] = raw
    return out


def schedule(limit=4, job_id=JOB, destination="backup://"):
    return (
        "version: 1\n"
        "timezone: UTC\n"
        "jobs:\n"
        f"  - id: {job_id}\n"
        "    source: mount://\n"
        f"    destination: {json.dumps(destination)}\n"
        "    strategy:\n"
        "      kind: pack\n"
        "      options:\n"
        f"        max_pack_bytes: {limit}\n"
        "    when:\n"
        "      kind: daily\n"
        '      at: "02:00"\n'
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


def setup(tmp_path, src=SRC):
    mount = write_files(tmp_path / "files", src)
    backup = tmp_path / "bk"
    return mount, backup


def initial_packs(src=SRC):
    return {
        "pack-1.tar": [("A", src["A"]), ("B", src["B"])],
        "pack-2.tar": [("C", src["C"])],
        "pack-3.tar": [("D", src["D"]), ("E", src["E"])],
    }


def sel(p):
    return {"event": "FILE_SELECTED", "job_id": JOB, "path": p}


def skip(pid, p, data):
    return {"event": "PACK_SKIP_UNCHANGED", "job_id": JOB, "pack_id": pid,
            "path": p, "size": len(data), "hash": sha(data)}


def packed(pid, p, data):
    return {"event": "FILE_PACKED", "job_id": JOB, "pack_id": pid, "path": p,
            "size": len(data)}


def loaded(name, raw, n):
    return {"event": "PACK_LOADED", "job_id": JOB, "name": name,
            "files_total": n, "checksum": sha(raw)}


HEAD = [
    {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
    {"event": "JOB_ELIGIBLE", "job_id": JOB, "kind": "daily", "now_local": NOW},
    {"event": "JOB_STARTED", "job_id": JOB, "exclude_count": 0},
    {"event": "STRATEGY_SELECTED", "job_id": JOB, "kind": "pack"},
]


# ---------------------------------------------------------------- first run


def test_first_run_empty_destination_same_as_checkpoint2(tmp_path):
    mount, backup = setup(tmp_path)
    backup.mkdir()
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)
    assert r.of("PACK_LOADED") == []
    assert r.of("PACK_SKIP_UNCHANGED") == []
    assert r.of("PACK_UNCHANGED") == []
    assert r.of("PACK_UPDATED") == []
    assert [(e["pack_id"], e["path"]) for e in r.of("FILE_PACKED")] == [
        (1, "A"), (1, "B"), (2, "C"), (3, "D"), (3, "E")]
    created = r.of("PACK_CREATED")
    for name, entries in initial_packs().items():
        raw = tar_bytes(entries)
        ev = next(e for e in created if e["name"] == name)
        assert ev["checksum"] == sha(raw)
        assert ev["tar_size"] == len(raw)
        assert ev["size"] == sum(len(d) for _, d in entries)
        assert ev["timestamp"] == NOW
    assert [e["name"] for e in created] == ["pack-1.tar", "pack-2.tar", "pack-3.tar"]
    done = r.of("JOB_COMPLETED")[0]
    assert done["packs"] == 3 and done["total_size"] == 9
    assert done["selected"] == 5 and done["excluded"] == 0


# ---------------------------------------------------------------- unchanged


def test_all_unchanged_spec_example_full_sequence(tmp_path):
    mount, backup = setup(tmp_path)
    raws = write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)

    def unchanged(name):
        return {"event": "PACK_UNCHANGED", "job_id": JOB, "name": name,
                "checksum": sha(raws[name])}

    expected = HEAD + [
        loaded("pack-1.tar", raws["pack-1.tar"], 2),
        loaded("pack-2.tar", raws["pack-2.tar"], 1),
        loaded("pack-3.tar", raws["pack-3.tar"], 2),
        sel("A"), skip(1, "A", SRC["A"]),
        sel("B"), skip(1, "B", SRC["B"]),
        # QA round 1 (checkpoint 4, scenario no_changes): an unchanged pack is
        # closed lazily, exactly like PACK_CREATED/PACK_UPDATED (see the spec's
        # "Some Files Changed" example), i.e. only once the next selected file
        # does not fit -- after its FILE_SELECTED -- not eagerly before it.
        sel("C"),
        unchanged("pack-1.tar"),
        skip(2, "C", SRC["C"]),
        sel("D"),
        unchanged("pack-2.tar"),
        skip(3, "D", SRC["D"]),
        sel("E"), skip(3, "E", SRC["E"]),
        unchanged("pack-3.tar"),
        {"event": "JOB_COMPLETED", "job_id": JOB, "selected": 5, "excluded": 0,
         "packs": 3, "total_size": 9, "files_skipped_unchanged": 5,
         "dest_state_files": 0},
    ]
    assert r.events == expected


def test_all_unchanged_emits_no_created_or_packed_events(tmp_path):
    mount, backup = setup(tmp_path)
    write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    assert r.of("PACK_CREATED") == []
    assert r.of("PACK_UPDATED") == []
    assert r.of("FILE_PACKED") == []
    assert r.of("DEST_STATE_LOADED") == []


# ---------------------------------------------------------------- changed


def test_some_changed_spec_example_full_sequence(tmp_path):
    mount, backup = setup(tmp_path)
    old_a, old_c = b"AAA", b"CCCC"
    raws = write_packs(backup / JOB, {
        "pack-1.tar": [("A", old_a)],
        "pack-2.tar": [("C", old_c)],
        "pack-3.tar": [("D", SRC["D"]), ("E", SRC["E"])],
    })
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)

    new1 = tar_bytes([("A", SRC["A"]), ("B", SRC["B"])])
    new2 = tar_bytes([("C", SRC["C"])])

    def updated(name, size, new_raw, old_size):
        return {"event": "PACK_UPDATED", "job_id": JOB, "name": name, "size": size,
                "checksum": sha(new_raw), "timestamp": NOW, "tar_size": len(new_raw),
                "old_size": old_size, "old_checksum": sha(raws[name])}

    expected = HEAD + [
        loaded("pack-1.tar", raws["pack-1.tar"], 1),
        loaded("pack-2.tar", raws["pack-2.tar"], 1),
        loaded("pack-3.tar", raws["pack-3.tar"], 2),
        sel("A"), packed(1, "A", SRC["A"]),
        sel("B"), packed(1, "B", SRC["B"]),
        sel("C"),
        updated("pack-1.tar", 3, new1, 3),
        packed(2, "C", SRC["C"]),
        sel("D"),
        updated("pack-2.tar", 2, new2, 4),
        skip(3, "D", SRC["D"]),
        sel("E"), skip(3, "E", SRC["E"]),
        {"event": "PACK_UNCHANGED", "job_id": JOB, "name": "pack-3.tar",
         "checksum": sha(raws["pack-3.tar"])},
        {"event": "JOB_COMPLETED", "job_id": JOB, "selected": 5, "excluded": 0,
         "packs": 3, "total_size": 9, "files_skipped_unchanged": 2,
         "dest_state_files": 0},
    ]
    assert r.events == expected


def test_updated_pack_fields_match_tar_contents(tmp_path):
    src = dict(SRC, B=b"XY")  # B changed content, same size
    mount, backup = setup(tmp_path, src)
    raws = write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)
    ups = r.of("PACK_UPDATED")
    assert len(ups) == 1
    new_raw = tar_bytes([("A", src["A"]), ("B", src["B"])])
    assert ups[0] == {
        "event": "PACK_UPDATED", "job_id": JOB, "name": "pack-1.tar", "size": 3,
        "checksum": sha(new_raw), "timestamp": NOW, "tar_size": len(new_raw),
        "old_size": 3, "old_checksum": sha(raws["pack-1.tar"]),
    }
    assert [e["path"] for e in r.of("FILE_PACKED")] == ["B"]
    assert [e["name"] for e in r.of("PACK_UNCHANGED")] == ["pack-2.tar", "pack-3.tar"]
    assert r.of("PACK_CREATED") == []
    done = r.of("JOB_COMPLETED")[0]
    assert done["files_skipped_unchanged"] == 4
    assert done["packs"] == 3 and done["total_size"] == 9


def test_pack_with_removed_member_is_updated(tmp_path):
    mount, backup = setup(tmp_path)
    packs = initial_packs()
    packs["pack-3.tar"] = [("D", SRC["D"]), ("E", SRC["E"]), ("Z", b"")]
    raws = write_packs(backup / JOB, packs)
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    ups = r.of("PACK_UPDATED")
    assert [e["name"] for e in ups] == ["pack-3.tar"]
    new_raw = tar_bytes([("D", SRC["D"]), ("E", SRC["E"])])
    assert ups[0]["checksum"] == sha(new_raw)
    assert ups[0]["old_checksum"] == sha(raws["pack-3.tar"])
    assert ups[0]["size"] == 4 and ups[0]["old_size"] == 4
    assert [e["name"] for e in r.of("PACK_UNCHANGED")] == ["pack-1.tar", "pack-2.tar"]
    assert next(e for e in r.of("PACK_LOADED") if e["name"] == "pack-3.tar")["files_total"] == 3


def test_new_file_creates_new_pack(tmp_path):
    src = dict(SRC, F=b"f")
    mount, backup = setup(tmp_path, src)
    write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    check_compact(r)
    assert [e["name"] for e in r.of("PACK_UNCHANGED")] == [
        "pack-1.tar", "pack-2.tar", "pack-3.tar"]
    assert r.of("PACK_UPDATED") == []
    assert r.of("FILE_PACKED") == [packed(4, "F", b"f")]
    raw = tar_bytes([("F", b"f")])
    assert r.of("PACK_CREATED") == [{
        "event": "PACK_CREATED", "job_id": JOB, "name": "pack-4.tar", "size": 1,
        "timestamp": NOW, "checksum": sha(raw), "tar_size": len(raw)}]
    done = r.of("JOB_COMPLETED")[0]
    assert done["packs"] == 4 and done["total_size"] == 10
    assert done["files_skipped_unchanged"] == 5


# ---------------------------------------------------------------- limits


def test_max_pack_bytes_still_applies_when_updating(tmp_path):
    mount, backup = setup(tmp_path)
    write_packs(backup / JOB, initial_packs())
    # Smaller limit: A(1) | B(2) | C(2) | D(3) | E(1) -> D+E=4 > 3
    r = invoke(tmp_path, schedule(limit=3), mount, backup=backup)
    check_compact(r)
    per_file = {e["path"]: e["pack_id"]
                for e in r.of("FILE_PACKED") + r.of("PACK_SKIP_UNCHANGED")}
    assert per_file == {"A": 1, "B": 1, "C": 2, "D": 3, "E": 4}
    # A+B = 3 fits; pack-1 and pack-2 keep their contents.
    assert {e["name"] for e in r.of("PACK_UNCHANGED")} >= {"pack-1.tar", "pack-2.tar"}
    up = r.of("PACK_UPDATED")
    assert [e["name"] for e in up] == ["pack-3.tar"]
    assert up[0]["size"] == 3 and up[0]["old_size"] == 4
    assert up[0]["checksum"] == sha(tar_bytes([("D", SRC["D"])]))
    assert [e["name"] for e in r.of("PACK_CREATED")] == ["pack-4.tar"]
    done = r.of("JOB_COMPLETED")[0]
    assert done["packs"] == 4 and done["total_size"] == 9


def test_shrinking_limit_splits_existing_pack(tmp_path):
    mount, backup = setup(tmp_path)
    raws = write_packs(backup / JOB, initial_packs())
    # limit 2: A | B | C | D (oversized alone) | E
    r = invoke(tmp_path, schedule(limit=2), mount, backup=backup)
    per_file = {e["path"]: e["pack_id"]
                for e in r.of("FILE_PACKED") + r.of("PACK_SKIP_UNCHANGED")}
    assert per_file == {"A": 1, "B": 2, "C": 3, "D": 4, "E": 5}
    p1 = next(e for e in r.of("PACK_UPDATED") if e["name"] == "pack-1.tar")
    assert p1["size"] == 1 and p1["old_size"] == 3
    assert p1["old_checksum"] == sha(raws["pack-1.tar"])
    assert p1["checksum"] == sha(tar_bytes([("A", SRC["A"])]))
    assert r.of("JOB_COMPLETED")[0]["packs"] == 5
    assert r.of("JOB_COMPLETED")[0]["total_size"] == 9


# ---------------------------------------------------------------- loading


def test_pack_loaded_after_strategy_selected_with_tar_file_checksum(tmp_path):
    mount, backup = setup(tmp_path)
    raws = write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)
    kinds = [e["event"] for e in r.events]
    first_loaded = kinds.index("PACK_LOADED")
    assert kinds.index("STRATEGY_SELECTED") < first_loaded
    assert kinds[first_loaded:first_loaded + 3] == ["PACK_LOADED"] * 3
    assert kinds.index("FILE_SELECTED") > first_loaded + 2
    assert sorted((e["name"], e["files_total"], e["checksum"])
                  for e in r.of("PACK_LOADED")) == [
        ("pack-1.tar", 2, sha(raws["pack-1.tar"])),
        ("pack-2.tar", 1, sha(raws["pack-2.tar"])),
        ("pack-3.tar", 2, sha(raws["pack-3.tar"])),
    ]


def test_packs_loaded_from_destination_subdirectory_only_for_own_job(tmp_path):
    mount, backup = setup(tmp_path)
    write_packs(backup / "store" / "other-job", initial_packs())
    r = invoke(tmp_path, schedule(destination="backup://store"), mount, backup=backup)
    assert r.of("PACK_LOADED") == []
    assert len(r.of("PACK_CREATED")) == 3

    write_packs(backup / "store" / JOB, initial_packs())
    r = invoke(tmp_path, schedule(destination="backup://store"), mount, backup=backup)
    assert len(r.of("PACK_LOADED")) == 3
    assert len(r.of("PACK_UNCHANGED")) == 3
    assert r.of("JOB_COMPLETED")[0]["files_skipped_unchanged"] == 5


def test_no_backup_flag_means_no_packs_loaded(tmp_path):
    mount, _ = setup(tmp_path)
    write_packs(tmp_path / JOB, initial_packs())  # not reachable without --backup
    r = invoke(tmp_path, schedule(), mount)
    assert r.of("PACK_LOADED") == []
    assert len(r.of("PACK_CREATED")) == 3


def test_incremental_pack_run_is_deterministic(tmp_path):
    src = dict(SRC, C=b"zz")
    mount, _ = setup(tmp_path, src)
    # separate, identical destinations: a run may rewrite packs in place
    write_packs(tmp_path / "bk1" / JOB, initial_packs())
    write_packs(tmp_path / "bk2" / JOB, initial_packs())
    r1 = invoke(tmp_path, schedule(), mount, backup=tmp_path / "bk1")
    r2 = invoke(tmp_path, schedule(), mount, backup=tmp_path / "bk2")
    assert r1.stdout == r2.stdout
    assert [e["name"] for e in r1.of("PACK_UPDATED")] == ["pack-2.tar"]
