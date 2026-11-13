import re
import socket
from datetime import datetime, timedelta

import pytest

from conftest import current, find, load_catalog, make_entry, run_cli, snapshot

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TRACKED = ("title", "description", "views", "likes", "preview", "removed")


def sync(base, name="v"):
    return run_cli(["sync", name], base)


def ok_sync(base, name="v"):
    r = sync(base, name)
    assert r.returncode == 0, r.stderr
    return load_catalog(base, name)


def all_keys(catalog):
    keys = set()
    for cat in ("episodes", "streams", "clips"):
        for e in catalog[cat]:
            for f in TRACKED:
                keys.update(e[f].keys())
    return keys


# ---------------------------------------------------------------- errors


def test_sync_nonexistent_vault(tmp_path):
    r = sync(tmp_path, "ghostvault")
    assert r.returncode != 0
    assert "ghostvault" in r.stderr
    assert not (tmp_path / "ghostvault").exists()


def test_sync_directory_without_catalog_is_invalid(tmp_path):
    (tmp_path / "emptyvault").mkdir()
    r = sync(tmp_path, "emptyvault")
    assert r.returncode != 0
    assert "emptyvault" in r.stderr


def test_sync_corrupt_catalog_is_invalid(tmp_path):
    d = tmp_path / "badvault"
    d.mkdir()
    (d / "catalog.json").write_bytes(b"{not json")
    r = sync(tmp_path, "badvault")
    assert r.returncode != 0
    assert "badvault" in r.stderr
    assert (d / "catalog.json").read_bytes() == b"{not json"


def test_sync_http_error_leaves_vault_unchanged(vault):
    base, source = vault
    before = snapshot(base / "v")
    source.set_raw(b"oops", status=500)
    r = sync(base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(base / "v") == before


def test_sync_invalid_json_leaves_vault_unchanged(vault):
    base, source = vault
    before = snapshot(base / "v")
    source.set_raw(b"this is not json")
    r = sync(base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(base / "v") == before


def test_sync_unreachable_source_fails(tmp_path):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    r = run_cli(["init", "v", "http://127.0.0.1:%d/feed.json" % port], tmp_path)
    assert r.returncode == 0, r.stderr
    before = snapshot(tmp_path / "v")
    r = sync(tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(tmp_path / "v") == before


def test_sync_missing_category_array_fails(vault):
    base, source = vault
    before = snapshot(base / "v")
    source.set_raw(b'{"episodes": [], "streams": []}')
    r = sync(base)
    assert r.returncode != 0
    assert snapshot(base / "v") == before


@pytest.mark.parametrize("field", [
    "id", "published", "width", "height", "title", "description",
    "views", "likes", "preview",
])
def test_sync_entry_missing_field_fails(vault, field):
    base, source = vault
    source.set(episodes=[make_entry("good")])
    first = ok_sync(base)
    before = snapshot(base / "v")
    bad = make_entry("bad")
    del bad[field]
    source.set(episodes=[make_entry("good", title="changed")], clips=[bad])
    r = sync(base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(base / "v") == before
    assert load_catalog(base) == first


@pytest.mark.parametrize("field,value", [
    ("id", 123),
    ("published", 20240101),
    ("width", "1920"),
    ("height", 10.5),
    ("title", None),
    ("description", 5),
    ("views", "100"),
    ("views", None),
    ("likes", "7"),
    ("preview", None),
])
def test_sync_entry_wrong_type_fails(vault, field, value):
    base, source = vault
    before = snapshot(base / "v")
    bad = make_entry("bad")
    bad[field] = value
    source.set(streams=[make_entry("good"), bad])
    r = sync(base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(base / "v") == before


# ---------------------------------------------------------------- first sync


def test_first_sync_adds_entries_with_initial_history(vault):
    base, source = vault
    ep = make_entry("ep1", published="2024-03-01T12:30:45", width=1280, height=720,
                    title="Episode", description="Desc", views=10, likes=3, preview="h1")
    st = make_entry("st1", published="2024-02-01T00:00:00", likes=None)
    cl = make_entry("cl1", published="2024-01-01T08:00:00", views=0, likes=0)
    source.set(episodes=[ep], streams=[st], clips=[cl])

    before_dt = datetime.now() - timedelta(days=1)
    cat = ok_sync(base)
    after_dt = datetime.now() + timedelta(days=1)

    assert cat["version"] == 3
    assert cat["source"] == source.url
    assert [e["id"] for e in cat["episodes"]] == ["ep1"]
    assert [e["id"] for e in cat["streams"]] == ["st1"]
    assert [e["id"] for e in cat["clips"]] == ["cl1"]

    e = cat["episodes"][0]
    assert e["published"] == "2024-03-01T12:30:45"
    assert e["width"] == 1280 and e["height"] == 720
    keys = set()
    for f in TRACKED:
        assert isinstance(e[f], dict)
        assert len(e[f]) == 1, f
        keys.update(e[f].keys())
    assert len(keys) == 1
    (ts,) = keys
    assert TS_RE.match(ts), ts
    assert before_dt <= datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S") <= after_dt
    assert e["title"] == {ts: "Episode"}
    assert e["description"] == {ts: "Desc"}
    assert e["views"] == {ts: 10}
    assert e["likes"] == {ts: 3}
    assert e["preview"] == {ts: "h1"}
    assert e["removed"] == {ts: False}

    s = cat["streams"][0]
    assert current(s["likes"]) is None
    assert len(s["likes"]) == 1
    assert current(s["removed"]) is False


def test_first_sync_all_entries_share_sync_timestamp(vault):
    base, source = vault
    source.set(episodes=[make_entry("a"), make_entry("b")], clips=[make_entry("c")])
    cat = ok_sync(base)
    keys = all_keys(cat)
    assert len(keys) == 1
    assert TS_RE.match(next(iter(keys)))


def test_date_only_published_normalized(vault):
    base, source = vault
    source.set(episodes=[make_entry("d1", published="2023-07-04")])
    cat = ok_sync(base)
    assert cat["episodes"][0]["published"] == "2023-07-04T00:00:00"


def test_entries_ordered_newest_published_first_then_id(vault):
    base, source = vault
    source.set(episodes=[
        make_entry("m", published="2024-01-01T00:00:00"),
        make_entry("z", published="2024-05-05T05:05:05"),
        make_entry("b", published="2024-03-03"),
        make_entry("a", published="2024-03-03T00:00:00"),
        make_entry("c", published="2024-03-03T00:00:01"),
        make_entry("y", published="2022-12-31T23:59:59"),
    ])
    cat = ok_sync(base)
    assert [e["id"] for e in cat["episodes"]] == ["z", "c", "a", "b", "m", "y"]


def test_ordering_kept_with_removed_and_new_entries(vault):
    base, source = vault
    source.set(clips=[make_entry("old", published="2020-01-01"),
                      make_entry("mid", published="2021-01-01")])
    ok_sync(base)
    source.set(clips=[make_entry("new", published="2025-01-01"),
                      make_entry("old", published="2020-01-01"),
                      make_entry("aaa", published="2021-01-01")])
    cat = ok_sync(base)
    assert [e["id"] for e in cat["clips"]] == ["new", "aaa", "mid", "old"]


# ---------------------------------------------------------------- updates


def test_unchanged_resync_adds_no_history(vault):
    base, source = vault
    source.set(episodes=[make_entry("a", likes=None)], streams=[make_entry("b")])
    first = ok_sync(base)
    second = ok_sync(base)
    assert second == first


def test_changed_field_appends_history_only_for_that_field(vault):
    base, source = vault
    source.set(episodes=[make_entry("a", title="Old", views=5)])
    first = ok_sync(base)
    (t0,) = all_keys(first)
    source.set(episodes=[make_entry("a", title="New", views=5)])
    cat = ok_sync(base)
    _, e = find(cat, "a")
    assert len(e["title"]) == 2
    assert e["title"][t0] == "Old"
    (t1,) = set(e["title"]) - {t0}
    assert TS_RE.match(t1)
    assert t1 > t0
    assert current(e["title"]) == "New"
    for f in ("description", "views", "likes", "preview", "removed"):
        assert e[f] == find(first, "a")[1][f], f


def test_multiple_changes_share_sync_timestamp(vault):
    base, source = vault
    source.set(streams=[make_entry("a", description="d", views=1, preview="x")])
    ok_sync(base)
    source.set(streams=[make_entry("a", description="d2", views=2, preview="y")])
    cat = ok_sync(base)
    _, e = find(cat, "a")
    new_keys = {max(e[f]) for f in ("description", "views", "preview")}
    assert len(new_keys) == 1
    assert current(e["description"]) == "d2"
    assert current(e["views"]) == 2
    assert current(e["preview"]) == "y"
    assert len(e["title"]) == 1


def test_static_fields_kept(vault):
    base, source = vault
    source.set(episodes=[make_entry("a", width=640, height=480, published="2024-01-02")])
    cat = ok_sync(base)
    _, e = find(cat, "a")
    assert e["id"] == "a"
    assert e["published"] == "2024-01-02T00:00:00"
    assert e["width"] == 640 and e["height"] == 480


def test_likes_null_transitions(vault):
    base, source = vault
    source.set(episodes=[make_entry("a", likes=None)])
    ok_sync(base)
    source.set(episodes=[make_entry("a", likes=None)])
    cat = ok_sync(base)
    assert len(find(cat, "a")[1]["likes"]) == 1

    source.set(episodes=[make_entry("a", likes=0)])
    cat = ok_sync(base)
    likes = find(cat, "a")[1]["likes"]
    assert len(likes) == 2
    assert current(likes) == 0

    source.set(episodes=[make_entry("a", likes=None)])
    cat = ok_sync(base)
    likes = find(cat, "a")[1]["likes"]
    assert len(likes) == 3
    assert current(likes) is None
    assert [likes[k] for k in sorted(likes)] == [None, 0, None]


def test_removed_and_restored(vault):
    base, source = vault
    source.set(episodes=[make_entry("keep"), make_entry("gone")])
    ok_sync(base)

    source.set(episodes=[make_entry("keep")])
    cat = ok_sync(base)
    _, gone = find(cat, "gone")
    assert len(gone["removed"]) == 2
    assert current(gone["removed"]) is True
    for f in ("title", "description", "views", "likes", "preview"):
        assert len(gone[f]) == 1
    _, keep = find(cat, "keep")
    assert len(keep["removed"]) == 1 and current(keep["removed"]) is False

    # still absent: no new history
    cat2 = ok_sync(base)
    assert find(cat2, "gone")[1]["removed"] == gone["removed"]

    source.set(episodes=[make_entry("keep"), make_entry("gone", views=99)])
    cat3 = ok_sync(base)
    _, back = find(cat3, "gone")
    vals = [back["removed"][k] for k in sorted(back["removed"])]
    assert vals == [False, True, False]
    assert current(back["views"]) == 99
    assert max(back["views"]) == max(back["removed"])


def test_all_entries_removed_when_source_empty(vault):
    base, source = vault
    source.set(episodes=[make_entry("a")], streams=[make_entry("b")], clips=[make_entry("c")])
    ok_sync(base)
    source.set()
    cat = ok_sync(base)
    assert [e["id"] for e in cat["episodes"]] == ["a"]
    assert [e["id"] for e in cat["streams"]] == ["b"]
    assert [e["id"] for e in cat["clips"]] == ["c"]
    for cat_name in ("episodes", "streams", "clips"):
        assert current(cat[cat_name][0]["removed"]) is True


def test_rapid_syncs_have_strictly_increasing_timestamps(vault):
    base, source = vault
    source.set(episodes=[make_entry("a", views=0)])
    ok_sync(base)
    for i in range(1, 5):
        source.set(episodes=[make_entry("a", views=i)])
        ok_sync(base)
    cat = load_catalog(base)
    _, e = find(cat, "a")
    keys = sorted(e["views"])
    assert len(keys) == 5
    assert len(set(keys)) == 5
    for k in keys:
        assert TS_RE.match(k)
    parsed = [datetime.strptime(k, "%Y-%m-%dT%H:%M:%S") for k in keys]
    assert parsed == sorted(parsed)
    assert all(b > a for a, b in zip(parsed, parsed[1:]))
    assert [e["views"][k] for k in keys] == [0, 1, 2, 3, 4]


def test_new_entry_after_rapid_sync_is_after_previous(vault):
    base, source = vault
    source.set(episodes=[make_entry("a")])
    first = ok_sync(base)
    (t0,) = all_keys(first)
    source.set(episodes=[make_entry("a"), make_entry("b")])
    cat = ok_sync(base)
    _, b = find(cat, "b")
    (tb,) = set(b["title"])
    assert tb > t0


# ---------------------------------------------------------------- backup


def test_backup_is_copy_of_previous_catalog(vault):
    base, source = vault
    init_bytes = (base / "v" / "catalog.json").read_bytes()
    source.set(episodes=[make_entry("a")])
    ok_sync(base)
    assert (base / "v" / "catalog.bak").read_bytes() == init_bytes

    prev = (base / "v" / "catalog.json").read_bytes()
    source.set(episodes=[make_entry("a", title="x")])
    ok_sync(base)
    assert (base / "v" / "catalog.bak").read_bytes() == prev
    assert (base / "v" / "catalog.json").read_bytes() != prev


def test_backup_overwrites_existing_bak(vault):
    base, source = vault
    (base / "v" / "catalog.bak").write_bytes(b"stale backup")
    prev = (base / "v" / "catalog.json").read_bytes()
    source.set(clips=[make_entry("a")])
    ok_sync(base)
    assert (base / "v" / "catalog.bak").read_bytes() == prev
