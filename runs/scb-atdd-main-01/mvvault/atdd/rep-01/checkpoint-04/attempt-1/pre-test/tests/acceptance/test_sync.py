import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from conftest import run_mvault

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
TRACKED = ("title", "description", "views", "likes", "preview", "removed")
CATEGORIES = ("episodes", "streams", "clips")


def entry(id_, published="2024-01-01T12:00:00", **kw):
    e = {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": "Title " + id_,
        "description": "Desc " + id_,
        "views": 100,
        "likes": 10,
        "preview": "hash-" + id_,
    }
    e.update(kw)
    return e


def feed(episodes=(), streams=(), clips=()):
    return {"episodes": list(episodes), "streams": list(streams), "clips": list(clips)}


def parse_ts(s):
    assert TS_RE.match(s), s
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")


def current(history):
    latest = max(history, key=parse_ts)
    return history[latest]


def sorted_keys(history):
    return sorted(history, key=parse_ts)


def load(tmp_path, name="v"):
    return json.loads((tmp_path / name / "catalog.json").read_text(encoding="utf-8"))


def find(cat, category, id_):
    for e in cat[category]:
        if e["id"] == id_:
            return e
    raise AssertionError("entry %s not in %s" % (id_, category))


def init(tmp_path, source, name="v"):
    r = run_mvault(tmp_path, "init", name, source.url)
    assert r.returncode == 0, r.stderr


def sync(tmp_path, name="v"):
    r = run_mvault(tmp_path, "sync", name)
    assert r.returncode == 0, r.stderr
    return load(tmp_path, name)


def write_catalog(tmp_path, cat, name="v"):
    vault = tmp_path / name
    vault.mkdir(exist_ok=True)
    (vault / "catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")


# ---------------------------------------------------------------- basic sync


def test_sync_issues_get_to_source(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed())
    sync(tmp_path)
    assert any(m == "GET" and p.startswith("/feed.json") for m, p in source.requests)


def test_sync_empty_source_keeps_layout(tmp_path, source):
    init(tmp_path, source)
    cat = sync(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == source.url
    assert cat["episodes"] == [] and cat["streams"] == [] and cat["clips"] == []


def test_first_observation_creates_full_entry(tmp_path, source):
    init(tmp_path, source)
    source.set_json(
        feed(
            episodes=[entry("ep1", published="2024-05-06T07:08:09", width=640, height=480,
                            title="Hello", description="World", views=42, likes=7, preview="abc")],
            streams=[entry("st1")],
            clips=[entry("cl1")],
        )
    )
    cat = sync(tmp_path)
    assert [e["id"] for e in cat["episodes"]] == ["ep1"]
    assert [e["id"] for e in cat["streams"]] == ["st1"]
    assert [e["id"] for e in cat["clips"]] == ["cl1"]
    e = find(cat, "episodes", "ep1")
    assert e["published"] == "2024-05-06T07:08:09"
    assert e["width"] == 640 and e["height"] == 480
    for field in TRACKED:
        assert isinstance(e[field], dict) and len(e[field]) == 1, field
    keys = {next(iter(e[f])) for f in TRACKED}
    assert len(keys) == 1
    (key,) = keys
    parse_ts(key)
    assert e["title"] == {key: "Hello"}
    assert e["description"] == {key: "World"}
    assert e["views"] == {key: 42}
    assert e["likes"] == {key: 7}
    assert e["preview"] == {key: "abc"}
    assert e["removed"] == {key: False}


def test_first_observation_null_likes(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(clips=[entry("c", likes=None)]))
    cat = sync(tmp_path)
    e = find(cat, "clips", "c")
    assert len(e["likes"]) == 1
    assert current(e["likes"]) is None


def test_sync_timestamp_reflects_execution_time(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a")]))
    before_local, before_utc = datetime.now(), datetime.now(timezone.utc).replace(tzinfo=None)
    cat = sync(tmp_path)
    after_local, after_utc = datetime.now(), datetime.now(timezone.utc).replace(tzinfo=None)
    ts = parse_ts(next(iter(find(cat, "episodes", "a")["title"])))
    slack = timedelta(seconds=120)
    ok_local = before_local - slack <= ts <= after_local + slack
    ok_utc = before_utc - slack <= ts <= after_utc + slack
    assert ok_local or ok_utc, ts


def test_date_only_published_normalized(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("d", published="2023-02-03")]))
    cat = sync(tmp_path)
    assert find(cat, "episodes", "d")["published"] == "2023-02-03T00:00:00"


# ---------------------------------------------------------------- ordering


def test_entries_ordered_newest_first_then_id(tmp_path, source):
    init(tmp_path, source)
    source.set_json(
        feed(
            episodes=[
                entry("b", published="2024-01-01T00:00:00"),
                entry("z", published="2022-06-01T10:00:00"),
                entry("a", published="2024-01-01T00:00:00"),
                entry("m", published="2025-03-01T00:00:00"),
                entry("c", published="2024-01-01"),
            ],
            streams=[
                entry("s2", published="2020-01-01T00:00:01"),
                entry("s1", published="2020-01-01T00:00:00"),
            ],
        )
    )
    cat = sync(tmp_path)
    assert [e["id"] for e in cat["episodes"]] == ["m", "a", "b", "c", "z"]
    assert [e["id"] for e in cat["streams"]] == ["s2", "s1"]


def test_ordering_maintained_after_new_entries(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(clips=[entry("old", published="2020-01-01"), entry("mid", published="2022-01-01")]))
    sync(tmp_path)
    source.set_json(feed(clips=[entry("new", published="2024-01-01"), entry("mid2", published="2022-01-01")]))
    cat = sync(tmp_path)
    assert [e["id"] for e in cat["clips"]] == ["new", "mid", "mid2", "old"]


# ---------------------------------------------------------------- change detection


def test_unchanged_resync_adds_no_history(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a")], streams=[entry("s", likes=None)]))
    first = sync(tmp_path)
    second = sync(tmp_path)
    assert first == second


def test_changed_field_appends_history(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a", title="Old", views=1)]))
    sync(tmp_path)
    source.set_json(feed(episodes=[entry("a", title="New", views=1)]))
    cat = sync(tmp_path)
    e = find(cat, "episodes", "a")
    assert len(e["title"]) == 2
    keys = sorted_keys(e["title"])
    assert e["title"][keys[0]] == "Old"
    assert e["title"][keys[1]] == "New"
    assert parse_ts(keys[1]) > parse_ts(keys[0])
    for f in ("description", "views", "likes", "preview", "removed"):
        assert len(e[f]) == 1, f
    assert current(e["removed"]) is False


def test_each_tracked_field_change_detected(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(streams=[entry("s")]))
    sync(tmp_path)
    source.set_json(feed(streams=[entry("s", title="T2", description="D2", views=999,
                                         likes=11, preview="p2")]))
    cat = sync(tmp_path)
    e = find(cat, "streams", "s")
    assert current(e["title"]) == "T2"
    assert current(e["description"]) == "D2"
    assert current(e["views"]) == 999
    assert current(e["likes"]) == 11
    assert current(e["preview"]) == "p2"
    for f in ("title", "description", "views", "likes", "preview"):
        assert len(e[f]) == 2, f
    assert len(e["removed"]) == 1


def test_static_fields_preserved(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a", published="2024-01-01T01:02:03", width=100, height=50)]))
    sync(tmp_path)
    source.set_json(feed(episodes=[entry("a", published="2024-01-01T01:02:03", width=100, height=50, views=5)]))
    e = find(sync(tmp_path), "episodes", "a")
    assert e["id"] == "a"
    assert e["published"] == "2024-01-01T01:02:03"
    assert e["width"] == 100 and e["height"] == 50


def test_likes_null_transitions(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(clips=[entry("c", likes=None)]))
    sync(tmp_path)
    # null -> null: no change
    e = find(sync(tmp_path), "clips", "c")
    assert len(e["likes"]) == 1
    # null -> 5
    source.set_json(feed(clips=[entry("c", likes=5)]))
    e = find(sync(tmp_path), "clips", "c")
    assert len(e["likes"]) == 2
    assert current(e["likes"]) == 5
    # 5 -> 5
    e = find(sync(tmp_path), "clips", "c")
    assert len(e["likes"]) == 2
    # 5 -> null
    source.set_json(feed(clips=[entry("c", likes=None)]))
    e = find(sync(tmp_path), "clips", "c")
    assert len(e["likes"]) == 3
    assert current(e["likes"]) is None
    vals = [e["likes"][k] for k in sorted_keys(e["likes"])]
    assert vals == [None, 5, None]


def test_likes_zero_vs_null_is_change(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(clips=[entry("c", likes=0)]))
    sync(tmp_path)
    source.set_json(feed(clips=[entry("c", likes=None)]))
    e = find(sync(tmp_path), "clips", "c")
    assert [e["likes"][k] for k in sorted_keys(e["likes"])] == [0, None]


# ---------------------------------------------------------------- removal / restore


def test_removed_and_restored(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a"), entry("b")]))
    sync(tmp_path)
    source.set_json(feed(episodes=[entry("b")]))
    cat = sync(tmp_path)
    a = find(cat, "episodes", "a")
    assert current(a["removed"]) is True
    assert len(a["removed"]) == 2
    for f in ("title", "description", "views", "likes", "preview"):
        assert len(a[f]) == 1, f
    b = find(cat, "episodes", "b")
    assert len(b["removed"]) == 1 and current(b["removed"]) is False

    # still absent: no further removed entry
    a = find(sync(tmp_path), "episodes", "a")
    assert len(a["removed"]) == 2

    source.set_json(feed(episodes=[entry("a", title="Back"), entry("b")]))
    cat = sync(tmp_path)
    a = find(cat, "episodes", "a")
    assert [a["removed"][k] for k in sorted_keys(a["removed"])] == [False, True, False]
    assert current(a["title"]) == "Back"
    assert len(a["title"]) == 2


def test_removed_entries_never_deleted(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("e")], streams=[entry("s")], clips=[entry("c")]))
    sync(tmp_path)
    source.set_json(feed())
    cat = sync(tmp_path)
    for category, id_ in (("episodes", "e"), ("streams", "s"), ("clips", "c")):
        e = find(cat, category, id_)
        assert current(e["removed"]) is True


def test_removed_entry_keeps_sort_position(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(clips=[entry("x", published="2021-01-01"), entry("y", published="2023-01-01")]))
    sync(tmp_path)
    source.set_json(feed(clips=[entry("x", published="2021-01-01"), entry("w", published="2022-01-01")]))
    cat = sync(tmp_path)
    assert [e["id"] for e in cat["clips"]] == ["y", "w", "x"]


# ---------------------------------------------------------------- timestamps


def test_rapid_syncs_strictly_increasing_timestamps(tmp_path, source):
    init(tmp_path, source)
    for i in range(4):
        source.set_json(feed(episodes=[entry("a", views=i)]))
        sync(tmp_path)
    e = find(load(tmp_path), "episodes", "a")
    assert len(e["views"]) == 4
    keys = sorted_keys(e["views"])
    stamps = [parse_ts(k) for k in keys]
    assert all(b > a for a, b in zip(stamps, stamps[1:]))
    assert [e["views"][k] for k in keys] == [0, 1, 2, 3]


def test_rapid_remove_restore_strictly_increasing(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(streams=[entry("s")]))
    sync(tmp_path)
    source.set_json(feed())
    sync(tmp_path)
    source.set_json(feed(streams=[entry("s")]))
    e = find(sync(tmp_path), "streams", "s")
    keys = sorted_keys(e["removed"])
    assert len(keys) == 3
    stamps = [parse_ts(k) for k in keys]
    assert stamps[0] < stamps[1] < stamps[2]
    assert [e["removed"][k] for k in keys] == [False, True, False]


def test_collision_with_future_history_advances(tmp_path, source):
    future = "2099-12-31T23:59:59"
    cat = {
        "version": 3,
        "source": source.url,
        "episodes": [
            {
                "id": "f",
                "published": "2024-01-01T00:00:00",
                "width": 1,
                "height": 1,
                "title": {future: "Old"},
                "description": {future: "Desc f"},
                "views": {future: 100},
                "likes": {future: 10},
                "preview": {future: "hash-f"},
                "removed": {future: False},
            }
        ],
        "streams": [],
        "clips": [],
    }
    write_catalog(tmp_path, cat)
    source.set_json(feed(episodes=[entry("f", published="2024-01-01T00:00:00", width=1, height=1, title="New")]))
    e = find(sync(tmp_path), "episodes", "f")
    assert len(e["title"]) == 2
    keys = sorted_keys(e["title"])
    assert keys[0] == future
    assert parse_ts(keys[1]) > parse_ts(future)
    assert e["title"][keys[1]] == "New"
    assert current(e["title"]) == "New"
    for f in ("description", "views", "likes", "preview", "removed"):
        assert e[f] == cat["episodes"][0][f], f


def test_current_value_uses_chronological_not_lexical_order(tmp_path, source):
    # Keys inserted out of order in JSON; latest chronological value is "B".
    cat = {
        "version": 3,
        "source": source.url,
        "episodes": [],
        "streams": [],
        "clips": [
            {
                "id": "k",
                "published": "2020-01-01T00:00:00",
                "width": 1,
                "height": 1,
                "title": {"2021-05-01T00:00:00": "B", "2020-05-01T00:00:00": "A"},
                "description": {"2020-05-01T00:00:00": "D"},
                "views": {"2020-05-01T00:00:00": 1},
                "likes": {"2020-05-01T00:00:00": None},
                "preview": {"2020-05-01T00:00:00": "p"},
                "removed": {"2020-05-01T00:00:00": False},
            }
        ],
    }
    write_catalog(tmp_path, cat)
    source.set_json(feed(clips=[entry("k", published="2020-01-01T00:00:00", width=1, height=1,
                                       title="B", description="D", views=1, likes=None, preview="p")]))
    e = find(sync(tmp_path), "clips", "k")
    # title current is "B" -> unchanged, so no new history entries at all
    assert e["title"] == cat["clips"][0]["title"]
    for f in ("description", "views", "likes", "preview", "removed"):
        assert e[f] == cat["clips"][0][f], f


# ---------------------------------------------------------------- backup


def test_backup_is_pre_write_copy(tmp_path, source):
    init(tmp_path, source)
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    source.set_json(feed(episodes=[entry("a")]))
    sync(tmp_path)
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == before

    mid = (tmp_path / "v" / "catalog.json").read_bytes()
    source.set_json(feed(episodes=[entry("a", views=1)]))
    sync(tmp_path)
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == mid


def test_backup_preserves_exact_bytes_of_hand_written_catalog(tmp_path, source):
    raw = ('{"clips": [], "streams": [],\n   "episodes": [], "version": 3, "source": %s}\n'
           % json.dumps(source.url))
    vault = tmp_path / "v"
    vault.mkdir()
    (vault / "catalog.json").write_text(raw, encoding="utf-8")
    (vault / "catalog.bak").write_text("stale backup", encoding="utf-8")
    source.set_json(feed(streams=[entry("s")]))
    sync(tmp_path)
    assert (vault / "catalog.bak").read_text(encoding="utf-8") == raw


# ---------------------------------------------------------------- source failures


def _vault_files(tmp_path):
    # Recursive file snapshot: since the download phase was added, a successful
    # sync may create media/ and previews/ subdirectories inside the vault.
    vault = tmp_path / "v"
    return {p.relative_to(vault).as_posix(): p.read_bytes()
            for p in sorted(vault.rglob("*")) if p.is_file()}


def _assert_vault_unchanged_after_failed_sync(tmp_path, snapshot):
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    after = _vault_files(tmp_path)
    assert after == snapshot


def _prepared_vault(tmp_path, source):
    init(tmp_path, source)
    source.set_json(feed(episodes=[entry("a")]))
    sync(tmp_path)
    return _vault_files(tmp_path)


BAD_ENTRIES = [
    ("missing_id", lambda e: e.pop("id")),
    ("missing_published", lambda e: e.pop("published")),
    ("missing_width", lambda e: e.pop("width")),
    ("missing_height", lambda e: e.pop("height")),
    ("missing_title", lambda e: e.pop("title")),
    ("missing_description", lambda e: e.pop("description")),
    ("missing_views", lambda e: e.pop("views")),
    ("missing_likes", lambda e: e.pop("likes")),
    ("missing_preview", lambda e: e.pop("preview")),
    ("id_int", lambda e: e.update(id=5)),
    ("published_int", lambda e: e.update(published=20240101)),
    ("width_str", lambda e: e.update(width="1920")),
    ("height_null", lambda e: e.update(height=None)),
    ("title_null", lambda e: e.update(title=None)),
    ("description_int", lambda e: e.update(description=3)),
    ("views_str", lambda e: e.update(views="100")),
    ("views_float", lambda e: e.update(views=1.5)),
    ("views_null", lambda e: e.update(views=None)),
    ("likes_str", lambda e: e.update(likes="10")),
    ("preview_null", lambda e: e.update(preview=None)),
]


@pytest.mark.parametrize("name,mutate", BAD_ENTRIES, ids=[b[0] for b in BAD_ENTRIES])
def test_malformed_source_entry_fails_and_leaves_vault(tmp_path, source, name, mutate):
    snapshot = _prepared_vault(tmp_path, source)
    bad = entry("bad", views=7)
    mutate(bad)
    source.set_json(feed(episodes=[entry("a", views=999), entry("new")], clips=[bad]))
    _assert_vault_unchanged_after_failed_sync(tmp_path, snapshot)


@pytest.mark.parametrize(
    "body",
    [
        b"this is not json",
        b"[]",
        json.dumps({"episodes": [], "streams": []}).encode(),
        json.dumps({"episodes": {}, "streams": [], "clips": []}).encode(),
        json.dumps({"episodes": ["notanobject"], "streams": [], "clips": []}).encode(),
    ],
    ids=["not_json", "array_root", "missing_clips", "episodes_not_array", "entry_not_object"],
)
def test_malformed_source_document_fails(tmp_path, source, body):
    snapshot = _prepared_vault(tmp_path, source)
    source.set_raw(body)
    _assert_vault_unchanged_after_failed_sync(tmp_path, snapshot)


def test_http_error_status_fails(tmp_path, source):
    snapshot = _prepared_vault(tmp_path, source)
    source.set_raw(b'{"error": "nope"}', status=500)
    _assert_vault_unchanged_after_failed_sync(tmp_path, snapshot)


def test_unreachable_source_fails(tmp_path):
    url = "http://127.0.0.1:1/feed.json"
    write_catalog(tmp_path, {"version": 3, "source": url, "episodes": [], "streams": [], "clips": []})
    snapshot = _vault_files(tmp_path)
    _assert_vault_unchanged_after_failed_sync(tmp_path, snapshot)
