"""Acceptance tests for checkpoint 2: backup strategies (full | pack | verify)."""
import hashlib
import io
import json
import tarfile

import pytest

from conftest import EXAMPLE_FILES

NOW = "2025-09-10T03:30:00Z"
EMPTY_SHA = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def write_tree(root, contents):
    """contents: dict rel_path -> bytes"""
    root.mkdir(parents=True, exist_ok=True)
    for rel, data in contents.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def expected_tar(entries):
    """Deterministic reference tar for [(name, bytes), ...]."""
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


def strategy_schedule(kind, job_id="daily-home", exclude=None, options=None, tz="UTC",
                      source="mount://"):
    lines = [
        "version: 1",
        f"timezone: {tz}",
        "jobs:",
        f"  - id: {job_id}",
        f"    source: {source}",
    ]
    if exclude is not None:
        lines.append(f"    exclude: {json.dumps(exclude)}")
    lines += [
        "    when:",
        "      kind: daily",
        '      at: "03:30"',
        "    strategy:",
        f"      kind: {kind}",
    ]
    if options is not None:
        lines.append("      options:")
        for k, v in options.items():
            lines.append(f"        {k}: {v}")
    lines.append("    destination: \"ignored://sink\"")
    return "\n".join(lines) + "\n"


EXCLUDES = ["A/*", "*.py", "**/*.bin"]


def example1_expected(kind):
    file_event = "FILE_BACKED_UP" if kind == "full" else "FILE_VERIFIED"
    j = "daily-home"

    def sel(path):
        return [
            {"event": "FILE_SELECTED", "job_id": j, "path": path},
            {"event": file_event, "job_id": j, "path": path, "size": 0, "checksum": EMPTY_SHA},
        ]

    def exc(path, pat):
        return [{"event": "FILE_EXCLUDED", "job_id": j, "path": path, "pattern": pat}]

    return (
        [
            {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
            {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": NOW},
            {"event": "JOB_STARTED", "job_id": j, "exclude_count": 3},
            {"event": "STRATEGY_SELECTED", "job_id": j, "kind": kind},
        ]
        + sel("A/B/C/D.py")
        + exc("A/B/E.bin", "**/*.bin")
        + exc("A/F/G.bin", "**/*.bin")
        + sel("A/F/H.py")
        + exc("A/I.py", "A/*")
        + exc("A/J.bin", "A/*")
        + exc("A/K.html", "A/*")
        + exc("A/L.md", "A/*")
        + exc("M.py", "*.py")
        + exc("N.py", "*.py")
        + sel("O.md")
        + [{"event": "JOB_COMPLETED", "job_id": j, "selected": 3, "excluded": 8,
            "total_size": 0}]
    )


@pytest.mark.parametrize("kind", ["full", "verify"])
def test_example1_full_and_verify_empty_files(run, tmp_path, kind):
    mount = write_tree(tmp_path / "m", {p: b"" for p in EXAMPLE_FILES})
    r = run(strategy_schedule(kind, exclude=EXCLUDES), NOW, duration=1, mount=mount)
    assert r.returncode == 0, r.stderr
    assert r.events == example1_expected(kind)


@pytest.mark.parametrize("kind", ["full", "verify"])
def test_full_verify_sizes_and_checksums(run, tmp_path, kind):
    contents = {
        "a.txt": b"hello world\n",
        "dir/b.dat": bytes(range(256)) * 4,
        "dir/sub/c.txt": b"x",
        "skip.bin": b"ignored content",
    }
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule(kind, job_id="j1", exclude=["*.bin"]), NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    ev = "FILE_BACKED_UP" if kind == "full" else "FILE_VERIFIED"
    other = "FILE_VERIFIED" if kind == "full" else "FILE_BACKED_UP"
    got = r.of(ev, "j1")
    assert [e["path"] for e in got] == ["a.txt", "dir/b.dat", "dir/sub/c.txt"]
    for e in got:
        data = contents[e["path"]]
        assert e["size"] == len(data)
        assert e["checksum"] == sha(data)
    assert r.of(other) == []
    assert r.of("FILE_PACKED") == []
    assert r.of("PACK_CREATED") == []
    done = r.of("JOB_COMPLETED", "j1")[0]
    assert done["selected"] == 3
    assert done["excluded"] == 1
    assert done["total_size"] == 12 + 1024 + 1


@pytest.mark.parametrize("kind", ["full", "verify"])
def test_file_event_follows_its_selected_event(run, tmp_path, kind):
    contents = {"x/1": b"one", "x/2": b"two!", "y": b"three"}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule(kind, job_id="j"), NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    ev = "FILE_BACKED_UP" if kind == "full" else "FILE_VERIFIED"
    seq = [(e["event"], e.get("path")) for e in r.events]
    assert seq[:4] == [("SCHEDULE_PARSED", None), ("JOB_ELIGIBLE", None),
                       ("JOB_STARTED", None), ("STRATEGY_SELECTED", None)]
    assert seq[4:-1] == [
        ("FILE_SELECTED", "x/1"), (ev, "x/1"),
        ("FILE_SELECTED", "x/2"), (ev, "x/2"),
        ("FILE_SELECTED", "y"), (ev, "y"),
    ]
    assert seq[-1] == ("JOB_COMPLETED", None)


def test_no_strategy_no_strategy_events(run, tmp_path):
    mount = write_tree(tmp_path / "m", {"a": b"abc", "b": b"defg"})
    text = (
        "version: 1\ntimezone: UTC\njobs:\n"
        "  - id: plain\n    destination: ignored://sink\n    source: mount://\n    when:\n      kind: daily\n      at: \"03:30\"\n"
    )
    r = run(text, NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    names = {e["event"] for e in r.events}
    assert names == {"SCHEDULE_PARSED", "JOB_ELIGIBLE", "JOB_STARTED", "FILE_SELECTED",
                     "JOB_COMPLETED"}
    assert r.of("JOB_COMPLETED")[0] == {"event": "JOB_COMPLETED", "job_id": "plain",
                                       "selected": 2, "excluded": 0}


PACK_FILES = {
    "file1": b"A" * 28,
    "file2": b"B" * 4,
    "file3": b"C" * 31,
    "file4": b"D" * 33,
    "file5": b"E" * 10,
}


def pack_created(job, idx, entries, ts=NOW):
    tar = expected_tar(entries)
    return {
        "event": "PACK_CREATED", "job_id": job, "name": f"pack-{idx}.tar",
        "size": sum(len(d) for _, d in entries), "timestamp": ts,
        "checksum": sha(tar), "tar_size": len(tar),
    }


def test_example2_pack_strategy(run, tmp_path):
    mount = write_tree(tmp_path / "m", PACK_FILES)
    j = "complete-archive"
    r = run(strategy_schedule("pack", job_id=j, options={"max_pack_bytes": 32}),
            NOW, duration=1, mount=mount)
    assert r.returncode == 0, r.stderr
    f = PACK_FILES

    def sel(p):
        return {"event": "FILE_SELECTED", "job_id": j, "path": p}

    def packed(p, pid):
        return {"event": "FILE_PACKED", "job_id": j, "pack_id": pid, "path": p,
                "size": len(f[p])}

    expected = [
        {"event": "SCHEDULE_PARSED", "timezone": "UTC", "jobs_total": 1},
        {"event": "JOB_ELIGIBLE", "job_id": j, "kind": "daily", "now_local": NOW},
        {"event": "JOB_STARTED", "job_id": j, "exclude_count": 0},
        {"event": "STRATEGY_SELECTED", "job_id": j, "kind": "pack"},
        sel("file1"), packed("file1", 1),
        sel("file2"), packed("file2", 1),
        sel("file3"),
        pack_created(j, 1, [("file1", f["file1"]), ("file2", f["file2"])]),
        packed("file3", 2),
        sel("file4"),
        pack_created(j, 2, [("file3", f["file3"])]),
        packed("file4", 3),
        pack_created(j, 3, [("file4", f["file4"])]),
        sel("file5"),
        packed("file5", 4),
        pack_created(j, 4, [("file5", f["file5"])]),
        {"event": "JOB_COMPLETED", "job_id": j, "selected": 5, "excluded": 0,
         "packs": 4, "total_size": 106},
    ]
    assert r.events == expected
    for e in r.of("PACK_CREATED"):
        assert e["tar_size"] == 10240


def test_pack_default_limit_single_pack(run, tmp_path):
    contents = {"a": b"a" * 1000, "b/c": b"c" * 5000, "d.bin": b"zzz"}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule("pack", job_id="p", exclude=["*.bin"]), NOW, duration=0,
            mount=mount)
    assert r.returncode == 0, r.stderr
    packed = r.of("FILE_PACKED", "p")
    assert [(e["path"], e["pack_id"], e["size"]) for e in packed] == [
        ("a", 1, 1000), ("b/c", 1, 5000)]
    created = r.of("PACK_CREATED", "p")
    assert created == [pack_created("p", 1, [("a", contents["a"]), ("b/c", contents["b/c"])])]
    done = r.of("JOB_COMPLETED", "p")[0]
    assert done["packs"] == 1
    assert done["total_size"] == 6000
    assert done["selected"] == 2 and done["excluded"] == 1
    assert r.events[-2]["event"] == "PACK_CREATED"


def test_pack_default_limit_is_1mib(run, tmp_path):
    half = 524288
    contents = {"a": b"1" * half, "b": b"2" * half, "c": b"3"}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule("pack", job_id="p"), NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    assert [(e["path"], e["pack_id"]) for e in r.of("FILE_PACKED")] == [
        ("a", 1), ("b", 1), ("c", 2)]
    created = r.of("PACK_CREATED")
    assert [(e["name"], e["size"]) for e in created] == [
        ("pack-1.tar", 2 * half), ("pack-2.tar", 1)]
    assert created[0] == pack_created("p", 1, [("a", contents["a"]), ("b", contents["b"])])
    assert created[1] == pack_created("p", 2, [("c", contents["c"])])
    done = r.of("JOB_COMPLETED")[0]
    assert done["packs"] == 2 and done["total_size"] == 2 * half + 1


def test_pack_oversized_first_file(run, tmp_path):
    contents = {"big": b"x" * 100, "small": b"y" * 5}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule("pack", job_id="p", options={"max_pack_bytes": 10}),
            NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    seq = [(e["event"], e.get("path"), e.get("pack_id"), e.get("name")) for e in r.events[4:]]
    assert seq == [
        ("FILE_SELECTED", "big", None, None),
        ("FILE_PACKED", "big", 1, None),
        ("FILE_SELECTED", "small", None, None),
        ("PACK_CREATED", None, None, "pack-1.tar"),
        ("FILE_PACKED", "small", 2, None),
        ("PACK_CREATED", None, None, "pack-2.tar"),
        ("JOB_COMPLETED", None, None, None),
    ]
    created = r.of("PACK_CREATED")
    assert created[0] == pack_created("p", 1, [("big", contents["big"])])
    assert created[1] == pack_created("p", 2, [("small", contents["small"])])


def test_pack_nested_paths_in_archive(run, tmp_path):
    contents = {"A/B/C/D.py": b"print(1)\n", "A/x.md": b"# hi\n", "z": b"zz"}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule("pack", job_id="p", options={"max_pack_bytes": 1000}),
            NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    order = ["A/B/C/D.py", "A/x.md", "z"]
    assert [e["path"] for e in r.of("FILE_PACKED")] == order
    assert r.of("PACK_CREATED") == [pack_created("p", 1, [(p, contents[p]) for p in order])]


def test_pack_subdir_source_paths_relative(run, tmp_path):
    contents = {"A/B/one": b"11", "A/B/two/three": b"333", "other": b"o"}
    mount = write_tree(tmp_path / "m", contents)
    r = run(strategy_schedule("pack", job_id="p", source="mount://A/B"),
            NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    assert [e["path"] for e in r.of("FILE_PACKED")] == ["one", "two/three"]
    assert r.of("PACK_CREATED") == [pack_created(
        "p", 1, [("one", b"11"), ("two/three", b"333")])]


def test_pack_no_selected_files(run, tmp_path):
    mount = write_tree(tmp_path / "m", {"a.bin": b"123"})
    r = run(strategy_schedule("pack", job_id="p", exclude=["*.bin"]), NOW, duration=0,
            mount=mount)
    assert r.returncode == 0, r.stderr
    assert r.of("PACK_CREATED") == []
    assert r.of("FILE_PACKED") == []
    assert r.of("STRATEGY_SELECTED") == [{"event": "STRATEGY_SELECTED", "job_id": "p",
                                          "kind": "pack"}]
    done = r.of("JOB_COMPLETED")[0]
    assert done["selected"] == 0 and done["excluded"] == 1
    assert done.get("packs", 0) == 0
    assert done.get("total_size", 0) == 0


def test_pack_timestamp_uses_schedule_timezone(run, tmp_path):
    mount = write_tree(tmp_path / "m", {"a": b"abc"})
    r = run(strategy_schedule("pack", job_id="p", tz="Europe/Paris"),
            "2025-09-10T01:30:00Z", duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    elig = r.of("JOB_ELIGIBLE")[0]
    assert elig["now_local"] == "2025-09-10T03:30:00+02:00"
    created = r.of("PACK_CREATED")
    assert created == [pack_created("p", 1, [("a", b"abc")], ts="2025-09-10T03:30:00+02:00")]


def test_strategy_selected_right_after_job_started_multiple_jobs(run, tmp_path):
    mount = write_tree(tmp_path / "m", {"f": b"data"})
    text = (
        "version: 1\ntimezone: UTC\njobs:\n"
        "  - id: b-verify\n    destination: ignored://sink\n    when: {kind: daily, at: \"03:30\"}\n"
        "    strategy: {kind: verify}\n"
        "  - id: a-full\n    destination: ignored://sink\n    when: {kind: daily, at: \"03:30\"}\n"
        "    strategy:\n      kind: full\n      options: {}\n"
        "  - id: c-none\n    destination: ignored://sink\n    when: {kind: daily, at: \"03:30\"}\n"
    )
    r = run(text, NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    seq = [(e["event"], e.get("job_id")) for e in r.events]
    assert seq == [
        ("SCHEDULE_PARSED", None),
        ("JOB_ELIGIBLE", "a-full"), ("JOB_STARTED", "a-full"),
        ("STRATEGY_SELECTED", "a-full"), ("FILE_SELECTED", "a-full"),
        ("FILE_BACKED_UP", "a-full"), ("JOB_COMPLETED", "a-full"),
        ("JOB_ELIGIBLE", "b-verify"), ("JOB_STARTED", "b-verify"),
        ("STRATEGY_SELECTED", "b-verify"), ("FILE_SELECTED", "b-verify"),
        ("FILE_VERIFIED", "b-verify"), ("JOB_COMPLETED", "b-verify"),
        ("JOB_ELIGIBLE", "c-none"), ("JOB_STARTED", "c-none"),
        ("FILE_SELECTED", "c-none"), ("JOB_COMPLETED", "c-none"),
    ]
    assert r.of("STRATEGY_SELECTED", "a-full")[0]["kind"] == "full"
    assert r.of("STRATEGY_SELECTED", "b-verify")[0]["kind"] == "verify"
    assert r.of("JOB_COMPLETED", "c-none")[0] == {
        "event": "JOB_COMPLETED", "job_id": "c-none", "selected": 1, "excluded": 0}


@pytest.mark.parametrize("kind,opts", [("full", None), ("verify", None),
                                       ("pack", {"max_pack_bytes": 5})])
def test_strategy_output_is_compact_json(run, tmp_path, kind, opts):
    mount = write_tree(tmp_path / "m", {"a": b"abc", "b": b"defgh"})
    r = run(strategy_schedule(kind, job_id="j", options=opts), NOW, duration=0, mount=mount)
    assert r.returncode == 0, r.stderr
    assert r.stdout.endswith("\n")
    for line in r.stdout.splitlines():
        obj = json.loads(line)
        assert line == json.dumps(obj, separators=(",", ":"))

