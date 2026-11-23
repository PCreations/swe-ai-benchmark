import json
import re
from datetime import datetime, timedelta

import pytest

from conftest import load_catalog, make_entry

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TRACKED = ("title", "description", "views", "likes", "preview", "removed")
CATEGORIES = ("episodes", "streams", "clips")


def parse_ts(s):
    assert TS_RE.match(s), f"bad timestamp format: {s!r}"
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")


def latest_key(history):
    return max(history, key=parse_ts)


def current(history):
    return history[latest_key(history)]


def find(catalog, category, id_):
    matches = [e for e in catalog[category] if e["id"] == id_]
    assert len(matches) == 1, f"{id_} not found exactly once in {category}"
    return matches[0]


def all_keys(catalog):
    keys = set()
    for cat in CATEGORIES:
        for e in catalog[cat]:
            for f in TRACKED:
                keys.update(e[f].keys())
    return keys


@pytest.fixture
def vault(mv, tmp_path, source):
    r = mv("init", "v", source.url)
    assert r.returncode == 0, r.stderr
    return tmp_path / "v"


def sync_ok(mv):
    r = mv("sync", "v")
    assert r.returncode == 0, r.stderr
    return r


# ---------------------------------------------------------------- errors


def test_sync_nonexistent_vault(mv):
    r = mv("sync", "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr


def test_sync_directory_without_catalog_is_invalid(mv, tmp_path):
    (tmp_path / "brokenvault").mkdir()
    r = mv("sync", "brokenvault")
    assert r.returncode != 0
    assert "brokenvault" in r.stderr


def test_sync_vault_with_garbage_catalog_is_invalid(mv, tmp_path):
    d = tmp_path / "garbagevault"
    d.mkdir()
    (d / "catalog.json").write_bytes(b"this is not json {")
    r = mv("sync", "garbagevault")
    assert r.returncode != 0
    assert "garbagevault" in r.stderr
    assert (d / "catalog.json").read_bytes() == b"this is not json {"


def test_sync_unreachable_source_fails_and_leaves_vault(mv, tmp_path):
    assert mv("init", "v", "http://127.0.0.1:1/meta.json").returncode == 0
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    r = mv("sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (tmp_path / "v" / "catalog.json").read_bytes() == before
    assert not (tmp_path / "v" / "catalog.bak").exists()


@pytest.mark.parametrize(
    "body,status",
    [
        (b"not json at all", 200),
        (b'{"episodes": [], "streams": []}', 200),
        (b'{"episodes": [], "streams": [], "clips": []}', 500),
        (b"[]", 200),
    ],
    ids=["non-json", "missing-category", "http-500", "not-object"],
)
def test_sync_bad_source_response_fails_and_leaves_vault(mv, vault, source, body, status):
    source.set_payload(episodes=[make_entry("e1")])
    sync_ok(mv)
    before = (vault / "catalog.json").read_bytes()
    bak_before = (vault / "catalog.bak").read_bytes() if (vault / "catalog.bak").exists() else None

    source.set_raw(body, status)
    r = mv("sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (vault / "catalog.json").read_bytes() == before
    bak_after = (vault / "catalog.bak").read_bytes() if (vault / "catalog.bak").exists() else None
    assert bak_after == bak_before


def _drop(field):
    e = make_entry("bad")
    del e[field]
    return e


MALFORMED = {
    "missing-id": _drop("id"),
    "missing-published": _drop("published"),
    "missing-width": _drop("width"),
    "missing-height": _drop("height"),
    "missing-title": _drop("title"),
    "missing-description": _drop("description"),
    "missing-views": _drop("views"),
    "missing-likes": _drop("likes"),
    "missing-preview": _drop("preview"),
    "id-int": make_entry("bad", id=5),
    "width-str": make_entry("bad", width="1920"),
    "height-null": make_entry("bad", height=None),
    "title-int": make_entry("bad", title=3),
    "description-null": make_entry("bad", description=None),
    "views-str": make_entry("bad", views="100"),
    "views-null": make_entry("bad", views=None),
    "likes-str": make_entry("bad", likes="10"),
    "preview-null": make_entry("bad", preview=None),
    "published-int": make_entry("bad", published=20240101),
}


@pytest.mark.parametrize("bad", list(MALFORMED.values()), ids=list(MALFORMED.keys()))
def test_sync_malformed_source_entry_fails_and_leaves_vault(mv, vault, source, bad):
    before_init = (vault / "catalog.json").read_bytes()
    source.set_payload(episodes=[make_entry("good")], clips=[bad])
    r = mv("sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (vault / "catalog.json").read_bytes() == before_init
    assert not (vault / "catalog.bak").exists()


def test_sync_malformed_entry_after_prior_sync_leaves_vault(mv, vault, source):
    source.set_payload(episodes=[make_entry("e1")])
    sync_ok(mv)
    before = (vault / "catalog.json").read_bytes()
    bak_before = (vault / "catalog.bak").read_bytes()

    source.set_payload(episodes=[make_entry("e1", title="Changed"), _drop("views")])
    r = mv("sync", "v")
    assert r.returncode != 0
    assert (vault / "catalog.json").read_bytes() == before
    assert (vault / "catalog.bak").read_bytes() == bak_before


# ---------------------------------------------------------------- first sync


def test_first_sync_creates_entries_with_full_history(mv, vault, source):
    source.set_payload(
        episodes=[make_entry("ep1", published="2024-03-04T05:06:07", likes=None)],
        streams=[make_entry("st1", published="2023-12-31", width=640, height=480)],
        clips=[make_entry("cl1", views=0, title="Ünïcødé ✓")],
    )
    sync_ok(mv)
    assert source.requests and source.requests[0][0] == "GET"
    cat = load_catalog(vault / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == source.url
    assert [e["id"] for e in cat["episodes"]] == ["ep1"]
    assert [e["id"] for e in cat["streams"]] == ["st1"]
    assert [e["id"] for e in cat["clips"]] == ["cl1"]

    ep = find(cat, "episodes", "ep1")
    assert ep["published"] == "2024-03-04T05:06:07"
    assert ep["width"] == 1920 and ep["height"] == 1080
    for f in TRACKED:
        assert isinstance(ep[f], dict)
        assert len(ep[f]) == 1, f
        for k in ep[f]:
            parse_ts(k)
    assert current(ep["title"]) == "Title ep1"
    assert current(ep["description"]) == "Description ep1"
    assert current(ep["views"]) == 100
    assert current(ep["likes"]) is None
    assert current(ep["preview"]) == "hash-ep1"
    assert current(ep["removed"]) is False

    st = find(cat, "streams", "st1")
    assert st["published"] == "2023-12-31T00:00:00"
    assert st["width"] == 640 and st["height"] == 480

    cl = find(cat, "clips", "cl1")
    assert current(cl["title"]) == "Ünïcødé ✓"
    assert current(cl["views"]) == 0
    assert current(cl["removed"]) is False


def test_sync_timestamp_reflects_execution_time(mv, vault, source):
    source.set_payload(episodes=[make_entry("e1")])
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    ts = parse_ts(latest_key(find(cat, "episodes", "e1")["removed"]))
    now = datetime.utcnow()
    # Local time or UTC are both acceptable; it must be "now", not a fixed value.
    assert abs(ts - now) < timedelta(hours=27)


def test_entries_sorted_by_published_desc_then_id(mv, vault, source):
    source.set_payload(
        episodes=[
            make_entry("b", published="2024-01-01T00:00:00"),
            make_entry("old", published="2020-05-05T12:00:00"),
            make_entry("a", published="2024-01-01"),
            make_entry("new", published="2025-02-02T01:02:03"),
            make_entry("c", published="2024-01-01T00:00:01"),
        ],
        clips=[
            make_entry("z", published="2022-01-01"),
            make_entry("y", published="2022-01-02"),
        ],
    )
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    assert [e["id"] for e in cat["episodes"]] == ["new", "c", "a", "b", "old"]
    assert [e["id"] for e in cat["clips"]] == ["y", "z"]
    assert cat["streams"] == []


def test_new_entries_added_in_order_on_later_sync(mv, vault, source):
    source.set_payload(episodes=[make_entry("m", published="2024-06-01")])
    sync_ok(mv)
    source.set_payload(
        episodes=[
            make_entry("m", published="2024-06-01"),
            make_entry("first", published="2024-07-01"),
            make_entry("last", published="2024-05-01"),
        ]
    )
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    assert [e["id"] for e in cat["episodes"]] == ["first", "m", "last"]
    m = find(cat, "episodes", "m")
    first = find(cat, "episodes", "first")
    assert parse_ts(latest_key(first["title"])) > parse_ts(latest_key(m["title"]))


# ---------------------------------------------------------------- updates


def test_unchanged_sync_adds_no_history(mv, vault, source):
    source.set_payload(episodes=[make_entry("e1")], streams=[make_entry("s1", likes=None)])
    sync_ok(mv)
    first = load_catalog(vault / "catalog.json")
    sync_ok(mv)
    second = load_catalog(vault / "catalog.json")
    assert second == first


def test_changed_fields_get_new_history_entries(mv, vault, source):
    source.set_payload(episodes=[make_entry("e1"), make_entry("e2", published="2023-01-01")])
    sync_ok(mv)
    source.set_payload(
        episodes=[
            make_entry("e1", title="New title", views=150, preview="hash-new"),
            make_entry("e2", published="2023-01-01"),
        ]
    )
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    e1 = find(cat, "episodes", "e1")
    assert len(e1["title"]) == 2
    assert len(e1["views"]) == 2
    assert len(e1["preview"]) == 2
    assert len(e1["description"]) == 1
    assert len(e1["likes"]) == 1
    assert len(e1["removed"]) == 1
    assert current(e1["title"]) == "New title"
    assert current(e1["views"]) == 150
    assert current(e1["preview"]) == "hash-new"
    old_t, new_t = sorted(e1["title"], key=parse_ts)
    assert parse_ts(new_t) > parse_ts(old_t)
    assert e1["title"][old_t] == "Title e1"
    assert e1["views"][sorted(e1["views"], key=parse_ts)[0]] == 100
    # the new title entry is newer than every previous key in the catalog
    assert parse_ts(new_t) > parse_ts(latest_key(e1["removed"]))
    e2 = find(cat, "episodes", "e2")
    for f in TRACKED:
        assert len(e2[f]) == 1


def test_rapid_successive_changes_have_strictly_increasing_timestamps(mv, vault, source):
    titles = ["t0", "t1", "t2", "t3"]
    for t in titles:
        source.set_payload(clips=[make_entry("c1", title=t)])
        sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    hist = find(cat, "clips", "c1")["title"]
    assert len(hist) == 4
    keys = sorted(hist, key=parse_ts)
    assert [hist[k] for k in keys] == titles
    parsed = [parse_ts(k) for k in keys]
    assert all(a < b for a, b in zip(parsed, parsed[1:]))


def test_likes_null_transitions(mv, vault, source):
    sequence = [None, 5, 5, None, None, 0]
    expected_counts = [1, 2, 2, 3, 3, 4]
    for likes, count in zip(sequence, expected_counts):
        source.set_payload(streams=[make_entry("s1", likes=likes)])
        sync_ok(mv)
        cat = load_catalog(vault / "catalog.json")
        hist = find(cat, "streams", "s1")["likes"]
        assert len(hist) == count, (likes, hist)
        assert current(hist) == likes
    values = [hist[k] for k in sorted(hist, key=parse_ts)]
    assert values == [None, 5, None, 0]


def test_removed_and_restored_entries(mv, vault, source):
    source.set_payload(episodes=[make_entry("keep"), make_entry("gone", published="2023-01-01")])
    sync_ok(mv)

    source.set_payload(episodes=[make_entry("keep")])
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    gone = find(cat, "episodes", "gone")
    assert len(gone["removed"]) == 2
    assert current(gone["removed"]) is True
    assert current(gone["title"]) == "Title gone"
    assert len(gone["title"]) == 1
    keep = find(cat, "episodes", "keep")
    assert len(keep["removed"]) == 1
    assert current(keep["removed"]) is False
    assert [e["id"] for e in cat["episodes"]] == ["keep", "gone"]

    source.set_payload(episodes=[make_entry("keep"), make_entry("gone", published="2023-01-01")])
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    gone = find(cat, "episodes", "gone")
    keys = sorted(gone["removed"], key=parse_ts)
    assert [gone["removed"][k] for k in keys] == [False, True, False]
    parsed = [parse_ts(k) for k in keys]
    assert parsed[0] < parsed[1] < parsed[2]


def test_all_entries_removed_when_source_empty(mv, vault, source):
    source.set_payload(
        episodes=[make_entry("e")], streams=[make_entry("s")], clips=[make_entry("c")]
    )
    sync_ok(mv)
    source.set_payload()
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    for cat_name, id_ in (("episodes", "e"), ("streams", "s"), ("clips", "c")):
        e = find(cat, cat_name, id_)
        assert current(e["removed"]) is True


# ---------------------------------------------------------------- backup


def test_backup_is_copy_of_previous_catalog(mv, vault, source):
    init_bytes = (vault / "catalog.json").read_bytes()
    source.set_payload(episodes=[make_entry("e1")])
    sync_ok(mv)
    assert (vault / "catalog.bak").read_bytes() == init_bytes

    after_first = (vault / "catalog.json").read_bytes()
    source.set_payload(episodes=[make_entry("e1", views=999)])
    sync_ok(mv)
    assert (vault / "catalog.bak").read_bytes() == after_first
    assert (vault / "catalog.json").read_bytes() != after_first


def test_backup_overwrites_existing_bak(mv, vault, source):
    (vault / "catalog.bak").write_bytes(b"stale backup")
    pre = (vault / "catalog.json").read_bytes()
    source.set_payload(clips=[make_entry("c1")])
    sync_ok(mv)
    assert (vault / "catalog.bak").read_bytes() == pre


# ---------------------------------------------------------------- seeded catalogs


def _seeded_entry(id_, title_hist, views_hist, published="2024-01-01T00:00:00"):
    base = "2024-02-01T00:00:00"
    return {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": title_hist,
        "description": {base: f"Description {id_}"},
        "views": views_hist,
        "likes": {base: 10},
        "preview": {base: f"hash-{id_}"},
        "removed": {base: False},
    }


def _write_seeded(vault, source, episodes):
    cat = {
        "version": 3,
        "source": source.url,
        "episodes": episodes,
        "streams": [],
        "clips": [],
    }
    data = json.dumps(cat, indent=2).encode("utf-8")
    (vault / "catalog.json").write_bytes(data)
    return data


def test_current_value_is_chronologically_latest_key(mv, vault, source):
    # Insertion order deliberately puts the newest key first.
    title_hist = {"2024-05-01T00:00:00": "Newest", "2024-01-15T00:00:00": "Oldest"}
    _write_seeded(vault, source, [_seeded_entry("e1", title_hist, {"2024-02-01T00:00:00": 100})])
    source.set_payload(episodes=[make_entry("e1", published="2024-01-01T00:00:00", title="Newest")])
    sync_ok(mv)
    cat = load_catalog(vault / "catalog.json")
    e1 = find(cat, "episodes", "e1")
    assert len(e1["title"]) == 2
    assert current(e1["title"]) == "Newest"
    for f in ("description", "views", "likes", "preview", "removed"):
        assert len(e1[f]) == 1, f


def test_new_history_key_advances_past_non_newer_existing_key(mv, vault, source):
    future = "2099-01-01T00:00:00"
    seeded = _write_seeded(
        vault, source, [_seeded_entry("e1", {"2024-02-01T00:00:00": "Title e1"}, {future: 100})]
    )
    source.set_payload(episodes=[make_entry("e1", published="2024-01-01T00:00:00", views=200)])
    sync_ok(mv)
    assert (vault / "catalog.bak").read_bytes() == seeded
    cat = load_catalog(vault / "catalog.json")
    views = find(cat, "episodes", "e1")["views"]
    assert len(views) == 2
    assert future in views and views[future] == 100
    new_key = latest_key(views)
    assert new_key != future
    assert parse_ts(new_key) > parse_ts(future)
    assert views[new_key] == 200
