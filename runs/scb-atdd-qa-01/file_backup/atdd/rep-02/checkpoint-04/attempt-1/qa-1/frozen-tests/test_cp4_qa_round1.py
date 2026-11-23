"""QA round 1 for checkpoint 4 (incremental pack strategy).

* no_changes: an unchanged pack is reported (PACK_UNCHANGED) at the same
  point a created/updated pack would be, i.e. after the FILE_SELECTED of the
  first file that no longer fits -- not eagerly before it.
* exclusions_with_packs / repack_after_exclusion: with a pack job writing to
  a destination, QA's expected streams have FILE_EXCLUDED events right after
  STRATEGY_SELECTED (index 4), ahead of the FILE_SELECTED of files that come
  earlier in sorted order. Exclusions are therefore reported before any file
  is selected/packed.
"""
from test_pack_incremental import (
    HEAD, JOB, SRC, initial_packs, invoke, loaded, schedule, sel, setup, sha,
    skip, write_packs,
)


def excl_schedule(job_id, exclude, limit=4):
    text = schedule(limit=limit, job_id=job_id)
    return text.replace("    strategy:\n",
                        f"    exclude: {exclude!r}\n    strategy:\n".replace("'", '"'), 1)


def test_no_changes_pack_unchanged_after_next_file_selected(tmp_path):
    mount, backup = setup(tmp_path)
    raws = write_packs(backup / JOB, initial_packs())
    r = invoke(tmp_path, schedule(), mount, backup=backup)

    def unchanged(name):
        return {"event": "PACK_UNCHANGED", "job_id": JOB, "name": name,
                "checksum": sha(raws[name])}

    expected = HEAD + [
        loaded("pack-1.tar", raws["pack-1.tar"], 2),
        loaded("pack-2.tar", raws["pack-2.tar"], 1),
        loaded("pack-3.tar", raws["pack-3.tar"], 2),
        sel("A"), skip(1, "A", SRC["A"]),
        sel("B"), skip(1, "B", SRC["B"]),
        sel("C"), unchanged("pack-1.tar"), skip(2, "C", SRC["C"]),
        sel("D"), unchanged("pack-2.tar"), skip(3, "D", SRC["D"]),
        sel("E"), skip(3, "E", SRC["E"]),
        unchanged("pack-3.tar"),
        {"event": "JOB_COMPLETED", "job_id": JOB, "selected": 5, "excluded": 0,
         "packs": 3, "total_size": 9, "files_skipped_unchanged": 5,
         "dest_state_files": 0},
    ]
    assert r.events[11] == sel("C")
    assert r.events == expected


def _assert_exclusions_first(r, job_id, excluded):
    names = [e["event"] for e in r.events]
    assert names[:4] == ["SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED",
                         "STRATEGY_SELECTED"]
    exc = [i for i, e in enumerate(r.events) if e["event"] == "FILE_EXCLUDED"]
    first_sel = names.index("FILE_SELECTED")
    assert [r.events[i]["path"] for i in exc] == excluded
    assert all(i < first_sel for i in exc), names
    for p in excluded:
        assert {"event": "FILE_EXCLUDED", "job_id": job_id, "path": p,
                "pattern": p} in r.events


def test_exclusions_with_packs_first_run_excluded_reported_first(tmp_path):
    job = "pack-exclude"
    mount, backup = setup(tmp_path)
    backup.mkdir()
    r = invoke(tmp_path, excl_schedule(job, ["C"]), mount, backup=backup)
    assert r.events[4] == {"event": "FILE_EXCLUDED", "job_id": job,
                           "path": "C", "pattern": "C"}
    _assert_exclusions_first(r, job, ["C"])
    assert [(e["pack_id"], e["path"]) for e in r.of("FILE_PACKED")] == [
        (1, "A"), (1, "B"), (2, "D"), (2, "E")]
    done = r.of("JOB_COMPLETED")[0]
    assert done["selected"] == 4 and done["excluded"] == 1
    assert done["packs"] == 2 and done["total_size"] == 7


def test_exclusions_with_existing_packs_excluded_reported_first(tmp_path):
    job = "pack-exclude"
    mount, backup = setup(tmp_path)
    write_packs(backup / job, {"pack-1.tar": [("A", SRC["A"]), ("B", SRC["B"])],
                               "pack-2.tar": [("D", SRC["D"]), ("E", SRC["E"])]})
    r = invoke(tmp_path, excl_schedule(job, ["C"]), mount, backup=backup)
    _assert_exclusions_first(r, job, ["C"])
    assert len(r.of("PACK_LOADED")) == 2
    assert [e["name"] for e in r.of("PACK_UNCHANGED")] == ["pack-1.tar", "pack-2.tar"]
    assert r.of("FILE_PACKED") == []


def test_repack_after_exclusion_excluded_reported_first(tmp_path):
    job = "repack-excl"
    mount, backup = setup(tmp_path)
    # Packs from a previous run without exclusions: A,B | C | D,E.
    write_packs(backup / job, initial_packs())
    r = invoke(tmp_path, excl_schedule(job, ["B"]), mount, backup=backup)
    _assert_exclusions_first(r, job, ["B"])
    # Repacking from scratch without B: A,C | D,E
    pack_of = {e["path"]: e["pack_id"] for e in
               r.of("FILE_PACKED") + r.of("PACK_SKIP_UNCHANGED")}
    assert pack_of == {"A": 1, "C": 1, "D": 2, "E": 2}
    done = r.of("JOB_COMPLETED")[0]
    assert done["selected"] == 4 and done["excluded"] == 1


def test_repack_after_exclusion_first_run_excluded_at_index_4(tmp_path):
    job = "repack-excl"
    mount, backup = setup(tmp_path)
    backup.mkdir()
    r = invoke(tmp_path, excl_schedule(job, ["B"]), mount, backup=backup)
    assert r.events[4] == {"event": "FILE_EXCLUDED", "job_id": job,
                           "path": "B", "pattern": "B"}
    _assert_exclusions_first(r, job, ["B"])
