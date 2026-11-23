import json
import re

import pytest

from conftest import current, find, load_catalog, make_entry, run_mvault

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TRACKED = ["title", "description", "views", "likes", "preview", "removed"]


def init_vault(workdir, source, name="vault"):
    r = run_mvault("init", name, source.url, cwd=workdir)
    assert r.returncode == 0, r.stderr


def sync_ok(workdir, name="vault"):
    r = run_mvault("sync", name, cwd=workdir)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    return load_catalog(workdir, name)


def snapshot(path):
    return {p.name: p.read_bytes() for p in sorted(path.iterdir()) if p.is_file()}


# ---------------------------------------------------------------- first sync


def test_first_sync_adds_entries_to_matching_categories(workdir, source):
    init_vault(workdir, source)
    source.set(
        episodes=[make_entry("ep1")],
        streams=[make_entry("st1", width=1280, height=720)],
        clips=[make_entry("cl1", likes=None)],
    )
    cat = sync_ok(workdir)
    assert cat["version"] == 3
    assert cat["source"] == source.url
    assert [e["id"] for e in cat["episodes"]] == ["ep1"]
    assert [e["id"] for e in cat["streams"]] == ["st1"]
    assert [e["id"] for e in cat["clips"]] == ["cl1"]
    assert source.requests and source.requests[0] == ("GET", "/feed.json")


def test_first_sync_stores_static_and_tracked_fields(workdir, source):
    init_vault(workdir, source)
    src = make_entry(
        "ep1",
        published="2023-05-06T07:08:09",
        width=640,
        height=480,
        title="Hello",
        description="World",
        views=42,
        likes=7,
        preview="abc123",
    )
    source.set(episodes=[src])
    cat = sync_ok(workdir)
    e = find(cat, "episodes", "ep1")
    assert e["id"] == "ep1"
    assert e["published"] == "2023-05-06T07:08:09"
    assert e["width"] == 640 and type(e["width"]) is int
    assert e["height"] == 480 and type(e["height"]) is int

    keys = set()
    for field in TRACKED:
        hist = e[field]
        assert isinstance(hist, dict), field
        assert len(hist) == 1, (field, hist)
        (k,) = hist.keys()
        assert TS_RE.match(k), k
        keys.add(k)
    # All initial history entries are written at the same sync timestamp.
    assert len(keys) == 1

    assert current(e["title"]) == "Hello"
    assert current(e["description"]) == "World"
    assert current(e["views"]) == 42
    assert current(e["likes"]) == 7
    assert current(e["preview"]) == "abc123"
    assert current(e["removed"]) is False


def test_first_sync_stores_null_likes(workdir, source):
    init_vault(workdir, source)
    source.set(clips=[make_entry("c", likes=None)])
    cat = sync_ok(workdir)
    e = find(cat, "clips", "c")
    assert len(e["likes"]) == 1
    assert current(e["likes"]) is None


def test_date_only_published_is_normalized_to_midnight(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("d", published="2022-12-31")])
    cat = sync_ok(workdir)
    assert find(cat, "episodes", "d")["published"] == "2022-12-31T00:00:00"


# ---------------------------------------------------------------- ordering


def test_entries_sorted_newest_published_first_ties_by_id(workdir, source):
    init_vault(workdir, source)
    source.set(
        episodes=[
            make_entry("b", published="2024-01-01T10:00:00"),
            make_entry("old", published="2020-01-01T00:00:00"),
            make_entry("c", published="2024-01-01T10:00:00"),
            make_entry("dateonly", published="2024-03-01"),
            make_entry("a", published="2024-01-01T10:00:00"),
            make_entry("late", published="2024-02-29T23:59:59"),
        ],
        streams=[
            make_entry("s2", published="2021-06-01"),
            make_entry("s1", published="2021-06-01T00:00:00"),
            make_entry("s3", published="2021-06-02T00:00:00"),
        ],
    )
    cat = sync_ok(workdir)
    assert [e["id"] for e in cat["episodes"]] == ["dateonly", "late", "a", "b", "c", "old"]
    assert [e["id"] for e in cat["streams"]] == ["s3", "s1", "s2"]


def test_ordering_maintained_when_new_entries_added_later(workdir, source):
    init_vault(workdir, source)
    source.set(clips=[make_entry("m", published="2024-05-01"), make_entry("k", published="2024-01-01")])
    sync_ok(workdir)
    source.set(
        clips=[
            make_entry("m", published="2024-05-01"),
            make_entry("k", published="2024-01-01"),
            make_entry("newest", published="2025-01-01"),
            make_entry("j", published="2024-05-01"),
        ]
    )
    cat = sync_ok(workdir)
    assert [e["id"] for e in cat["clips"]] == ["newest", "j", "m", "k"]


# ---------------------------------------------------------------- updates


def test_unchanged_resync_adds_no_history(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("e1"), make_entry("e2", likes=None)], clips=[make_entry("c1")])
    first = sync_ok(workdir)
    second = sync_ok(workdir)
    assert second == first


def test_changed_tracked_field_appends_history(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("e1", title="Old", views=1)])
    first = sync_ok(workdir)
    e1 = find(first, "episodes", "e1")
    (t0,) = e1["title"].keys()

    source.set(episodes=[make_entry("e1", title="New", views=5)])
    second = sync_ok(workdir)
    e2 = find(second, "episodes", "e1")

    assert len(e2["title"]) == 2
    assert len(e2["views"]) == 2
    assert e2["title"][t0] == "Old"
    assert e2["views"][t0] == 1
    t1 = max(e2["title"])
    assert TS_RE.match(t1)
    assert t1 > t0
    assert max(e2["views"]) == t1
    assert current(e2["title"]) == "New"
    assert current(e2["views"]) == 5
    for field in ["description", "likes", "preview", "removed"]:
        assert e2[field] == e1[field], field
    for field in ["id", "published", "width", "height"]:
        assert e2[field] == e1[field], field


def test_each_tracked_field_change_detected(workdir, source):
    init_vault(workdir, source)
    source.set(streams=[make_entry("s")])
    sync_ok(workdir)
    source.set(
        streams=[make_entry("s", description="changed", likes=11, preview="hash-new")]
    )
    cat = sync_ok(workdir)
    e = find(cat, "streams", "s")
    assert len(e["title"]) == 1
    assert len(e["views"]) == 1
    assert len(e["description"]) == 2 and current(e["description"]) == "changed"
    assert len(e["likes"]) == 2 and current(e["likes"]) == 11
    assert len(e["preview"]) == 2 and current(e["preview"]) == "hash-new"
    assert len(e["removed"]) == 1 and current(e["removed"]) is False


def test_likes_null_transitions_are_changes(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("e", likes=None)])
    sync_ok(workdir)

    source.set(episodes=[make_entry("e", likes=None)])
    e = find(sync_ok(workdir), "episodes", "e")
    assert len(e["likes"]) == 1

    source.set(episodes=[make_entry("e", likes=0)])
    e = find(sync_ok(workdir), "episodes", "e")
    assert len(e["likes"]) == 2
    assert current(e["likes"]) == 0

    source.set(episodes=[make_entry("e", likes=None)])
    e = find(sync_ok(workdir), "episodes", "e")
    assert len(e["likes"]) == 3
    assert current(e["likes"]) is None
    keys = sorted(e["likes"])
    assert [e["likes"][k] for k in keys] == [None, 0, None]


def test_history_timestamps_strictly_increase_across_rapid_syncs(workdir, source):
    init_vault(workdir, source)
    values = ["v0", "v1", "v2", "v3"]
    for v in values:
        source.set(episodes=[make_entry("e", title=v)])
        cat = sync_ok(workdir)
    e = find(cat, "episodes", "e")
    hist = e["title"]
    assert len(hist) == len(values)
    keys = sorted(hist)
    for k in keys:
        assert TS_RE.match(k), k
    assert len(set(keys)) == len(keys)
    assert [hist[k] for k in keys] == values
    assert current(hist) == "v3"


# ---------------------------------------------------------------- removal


def test_absent_entry_marked_removed_not_deleted(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("keep"), make_entry("gone")])
    first = sync_ok(workdir)
    gone_before = find(first, "episodes", "gone")

    source.set(episodes=[make_entry("keep")])
    cat = sync_ok(workdir)
    assert sorted(e["id"] for e in cat["episodes"]) == ["gone", "keep"]
    gone = find(cat, "episodes", "gone")
    assert len(gone["removed"]) == 2
    assert current(gone["removed"]) is True
    assert max(gone["removed"]) > min(gone["removed"])
    for field in ["title", "description", "views", "likes", "preview"]:
        assert gone[field] == gone_before[field], field
    keep = find(cat, "episodes", "keep")
    assert len(keep["removed"]) == 1 and current(keep["removed"]) is False


def test_removed_entry_restored_when_it_reappears(workdir, source):
    init_vault(workdir, source)
    source.set(clips=[make_entry("c", title="first")])
    sync_ok(workdir)
    source.set(clips=[])
    sync_ok(workdir)
    source.set(clips=[make_entry("c", title="back")])
    cat = sync_ok(workdir)
    c = find(cat, "clips", "c")
    keys = sorted(c["removed"])
    assert [c["removed"][k] for k in keys] == [False, True, False]
    assert current(c["removed"]) is False
    assert current(c["title"]) == "back"
    assert len(c["title"]) == 2


def test_removal_from_all_categories_keeps_entries(workdir, source):
    init_vault(workdir, source)
    source.set(
        episodes=[make_entry("e")], streams=[make_entry("s")], clips=[make_entry("c")]
    )
    sync_ok(workdir)
    source.set()
    cat = sync_ok(workdir)
    for category, id in [("episodes", "e"), ("streams", "s"), ("clips", "c")]:
        assert current(find(cat, category, id)["removed"]) is True


# ---------------------------------------------------------------- backup


def test_sync_backs_up_previous_catalog(workdir, source):
    init_vault(workdir, source)
    vault = workdir / "vault"
    initial = (vault / "catalog.json").read_bytes()
    source.set(episodes=[make_entry("e1")])
    sync_ok(workdir)
    assert (vault / "catalog.bak").read_bytes() == initial

    after_first = (vault / "catalog.json").read_bytes()
    source.set(episodes=[make_entry("e1", title="changed")])
    sync_ok(workdir)
    assert (vault / "catalog.bak").read_bytes() == after_first
    assert (vault / "catalog.json").read_bytes() != after_first


def test_backup_is_byte_copy_of_custom_formatted_catalog(workdir, source):
    vault = workdir / "vault"
    vault.mkdir()
    raw = (
        '{"version":3,   "source": ' + json.dumps(source.url)
        + ',\n"episodes":[],"streams":[],\n\n"clips":[]}\n'
    ).encode("utf-8")
    (vault / "catalog.json").write_bytes(raw)
    (vault / "catalog.bak").write_bytes(b"stale backup")
    source.set(streams=[make_entry("s1")])
    cat = sync_ok(workdir)
    assert (vault / "catalog.bak").read_bytes() == raw
    assert [e["id"] for e in cat["streams"]] == ["s1"]


# ---------------------------------------------------------------- vault errors


def test_sync_missing_vault_fails(workdir):
    r = run_mvault("sync", "nosuchvault", cwd=workdir)
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr
    assert not (workdir / "nosuchvault").exists()


def test_sync_directory_without_catalog_fails(workdir):
    (workdir / "hollow").mkdir()
    r = run_mvault("sync", "hollow", cwd=workdir)
    assert r.returncode != 0
    assert "hollow" in r.stderr


def test_sync_corrupt_catalog_fails_unchanged(workdir):
    vault = workdir / "broken"
    vault.mkdir()
    (vault / "catalog.json").write_bytes(b"{not json")
    r = run_mvault("sync", "broken", cwd=workdir)
    assert r.returncode != 0
    assert "broken" in r.stderr
    assert snapshot(vault) == {"catalog.json": b"{not json"}


# ---------------------------------------------------------------- source errors

FIELDS = ["id", "published", "width", "height", "title", "description", "views", "likes", "preview"]

BAD_TYPES = [
    ("id", 123),
    ("id", None),
    ("published", 20240101),
    ("published", None),
    ("width", "1920"),
    ("width", 1.5),
    ("width", None),
    ("height", "1080"),
    ("height", None),
    ("title", 5),
    ("title", None),
    ("description", ["x"]),
    ("description", None),
    ("views", "100"),
    ("views", 2.5),
    ("views", None),
    ("likes", "10"),
    ("likes", 1.5),
    ("preview", 0),
    ("preview", None),
]


def _prepared_vault(workdir, source):
    init_vault(workdir, source)
    source.set(episodes=[make_entry("e1")], clips=[make_entry("c1")])
    sync_ok(workdir)
    return workdir / "vault"


def _assert_fetch_failure(workdir, vault, before):
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before


@pytest.mark.parametrize("field", FIELDS)
def test_source_entry_missing_field_fails(workdir, source, field):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    bad = make_entry("new")
    del bad[field]
    source.set(episodes=[make_entry("e1", title="would change"), bad], clips=[])
    _assert_fetch_failure(workdir, vault, before)


@pytest.mark.parametrize("field,value", BAD_TYPES)
def test_source_entry_wrong_type_fails(workdir, source, field, value):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    bad = make_entry("new")
    bad[field] = value
    source.set(streams=[bad], episodes=[make_entry("e1", views=999)], clips=[])
    _assert_fetch_failure(workdir, vault, before)


def test_source_http_error_fails(workdir, source):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    source.set()
    source.status = 500
    _assert_fetch_failure(workdir, vault, before)


def test_source_non_json_fails(workdir, source):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    source.raw_body = b"<html>not json</html>"
    _assert_fetch_failure(workdir, vault, before)


@pytest.mark.parametrize("missing", ["episodes", "streams", "clips"])
def test_source_missing_category_fails(workdir, source, missing):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    payload = {"episodes": [], "streams": [], "clips": []}
    del payload[missing]
    source.raw_body = json.dumps(payload).encode("utf-8")
    _assert_fetch_failure(workdir, vault, before)


def test_source_not_an_object_fails(workdir, source):
    vault = _prepared_vault(workdir, source)
    before = snapshot(vault)
    source.raw_body = b"[]"
    _assert_fetch_failure(workdir, vault, before)


def test_source_unreachable_fails(workdir, source):
    # Point the vault at a server that has been shut down.
    init_vault(workdir, source)
    vault = workdir / "vault"
    source.close()
    before = snapshot(vault)
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before
