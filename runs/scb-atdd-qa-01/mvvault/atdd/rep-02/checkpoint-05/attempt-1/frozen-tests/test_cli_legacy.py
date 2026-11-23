"""Acceptance tests for legacy (v1 / v2) catalog loading and the `migrate` command."""

import json
import re
from datetime import datetime

import pytest

from conftest import load_catalog, make_entry

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")
CATEGORIES = ("episodes", "streams", "clips")


def parse_ts(s):
    assert TS_RE.match(s), f"bad timestamp format: {s!r}"
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")


def current(history):
    return history[max(history, key=parse_ts)]


def find(catalog, category, id_):
    matches = [e for e in catalog[category] if e["id"] == id_]
    assert len(matches) == 1, f"{id_} not found exactly once in {category}"
    return matches[0]


# ---------------------------------------------------------------- fixtures data


def v1_entry(id_, **overrides):
    e = {
        "id": id_,
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {"999999999": f"Old {id_}", "1000000000": f"Title {id_}"},
        "description": {"1704067200": f"Description {id_}"},
        "views": {"1704067200": 5, "1718444400": 100},
        "likes": {"1704067200": None},
        "preview": {"1718444400": f"hash-{id_}"},
    }
    e.update(overrides)
    return e


def v1_catalog(entries=None):
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [v1_entry("a1"), v1_entry("a2")] if entries is None else entries,
    }


def v2_entry(id_, **overrides):
    e = {
        "id": id_,
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {"2024-01-01T00:00:00": f"Old {id_}", "2024-02-01T00:00:00": f"Title {id_}"},
        "description": {"2024-01-01T00:00:00": f"Description {id_}"},
        "views": {"2024-01-01T00:00:00": 100},
        "likes": {"2024-01-01T00:00:00": 10},
        "preview": {"2024-01-01T00:00:00": f"hash-{id_}"},
    }
    e.update(overrides)
    return e


def v2_catalog(source_url="https://media.example.com/channel/xyz", episodes=None, streams=None, clips=None):
    return {
        "version": 2,
        "source": source_url,
        "episodes": [v2_entry("e1")] if episodes is None else episodes,
        "streams": [v2_entry("s1")] if streams is None else streams,
        "clips": [v2_entry("c1")] if clips is None else clips,
    }


def write_vault(tmp_path, name, catalog):
    d = tmp_path / name
    d.mkdir()
    raw = (json.dumps(catalog, indent=2) + "\n").encode("utf-8") if not isinstance(catalog, bytes) else catalog
    (d / "catalog.json").write_bytes(raw)
    return d


def assert_migration_fields(entry):
    assert entry["annotations"] == []
    removed = entry["removed"]
    assert isinstance(removed, dict) and len(removed) == 1
    (key, value), = removed.items()
    parse_ts(key)
    assert value is False


# ---------------------------------------------------------------- migrate v1


def test_migrate_v1_converts_to_v3(mv, tmp_path):
    original = v1_catalog()
    d = write_vault(tmp_path, "old", original)
    r = mv("migrate", "old")
    assert r.returncode == 0, r.stderr

    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert "source_id" not in cat
    assert "entries" not in cat
    assert cat["streams"] == []
    assert cat["clips"] == []
    assert sorted(e["id"] for e in cat["episodes"]) == ["a1", "a2"]

    for id_ in ("a1", "a2"):
        e = find(cat, "episodes", id_)
        assert e["published"] == "2024-01-01T10:00:00"
        assert e["width"] == 1920
        assert e["height"] == 1080
        assert e["title"] == {
            "2001-09-09T01:46:39": f"Old {id_}",
            "2001-09-09T01:46:40": f"Title {id_}",
        }
        assert e["description"] == {"2024-01-01T00:00:00": f"Description {id_}"}
        assert e["views"] == {"2024-01-01T00:00:00": 5, "2024-06-15T09:40:00": 100}
        assert e["likes"] == {"2024-01-01T00:00:00": None}
        assert e["preview"] == {"2024-06-15T09:40:00": f"hash-{id_}"}
        assert current(e["title"]) == f"Title {id_}"
        assert_migration_fields(e)


def test_migrate_v1_writes_backup_of_original(mv, tmp_path):
    original = v1_catalog()
    d = write_vault(tmp_path, "old", original)
    r = mv("migrate", "old")
    assert r.returncode == 0, r.stderr
    assert (d / "catalog.bak").exists()
    assert json.loads((d / "catalog.bak").read_text(encoding="utf-8")) == original


def test_migrate_v1_empty_entries(mv, tmp_path):
    d = write_vault(tmp_path, "old", v1_catalog(entries=[]))
    r = mv("migrate", "old")
    assert r.returncode == 0, r.stderr
    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert cat["episodes"] == [] and cat["streams"] == [] and cat["clips"] == []


# ---------------------------------------------------------------- migrate v2


def test_migrate_v2_converts_to_v3(mv, tmp_path):
    original = v2_catalog(source_url="https://media.example.com/channel/keepme")
    d = write_vault(tmp_path, "old", original)
    r = mv("migrate", "old")
    assert r.returncode == 0, r.stderr

    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/keepme"
    for category, id_ in (("episodes", "e1"), ("streams", "s1"), ("clips", "c1")):
        assert [e["id"] for e in cat[category]] == [id_]
        e = find(cat, category, id_)
        orig = v2_entry(id_)
        for field in ("published", "width", "height") + SOURCE_TRACKED:
            assert e[field] == orig[field], field
        assert_migration_fields(e)

    assert json.loads((d / "catalog.bak").read_text(encoding="utf-8")) == original


# ---------------------------------------------------------------- migrate v3 / idempotence


def test_migrate_v3_is_noop(mv, tmp_path):
    entry = v2_entry("e1")
    entry["removed"] = {"2024-01-01T00:00:00": False}
    entry["annotations"] = []
    v3 = dict(v2_catalog(episodes=[entry], streams=[], clips=[]), version=3)
    d = write_vault(tmp_path, "v", v3)
    before = (d / "catalog.json").read_bytes()

    r = mv("migrate", "v")
    assert r.returncode == 0, r.stderr
    assert (d / "catalog.json").read_bytes() == before
    assert not (d / "catalog.bak").exists()


def test_migrate_twice_second_is_noop(mv, tmp_path):
    original = v2_catalog()
    d = write_vault(tmp_path, "old", original)
    assert mv("migrate", "old").returncode == 0
    after_first = (d / "catalog.json").read_bytes()
    bak_first = (d / "catalog.bak").read_bytes()

    r = mv("migrate", "old")
    assert r.returncode == 0, r.stderr
    assert (d / "catalog.json").read_bytes() == after_first
    assert (d / "catalog.bak").read_bytes() == bak_first


def test_migrate_missing_vault(mv):
    r = mv("migrate", "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr


# ---------------------------------------------------------------- version errors


def _assert_untouched(r, d, before):
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (d / "catalog.json").read_bytes() == before
    assert not (d / "catalog.bak").exists()


def _without_version():
    c = v2_catalog()
    del c["version"]
    return c


BAD_VERSIONS = {
    "missing-version": _without_version(),
    "string-version": dict(v2_catalog(), version="2"),
    "float-version": dict(v2_catalog(), version=2.5),
    "null-version": dict(v2_catalog(), version=None),
    "version-4": dict(v2_catalog(), version=4),
    "version-99": dict(v2_catalog(), version=99),
}


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("catalog", list(BAD_VERSIONS.values()), ids=list(BAD_VERSIONS.keys()))
def test_bad_version_rejected_without_modification(mv, tmp_path, catalog, command):
    d = write_vault(tmp_path, "old", catalog)
    before = (d / "catalog.json").read_bytes()
    r = mv(command, "old")
    _assert_untouched(r, d, before)


@pytest.mark.parametrize("catalog", [dict(v2_catalog(), version="2"), dict(v2_catalog(), version=4)],
                         ids=["string-version", "version-4"])
def test_bad_version_error_mentions_version(mv, tmp_path, catalog):
    d = write_vault(tmp_path, "old", catalog)
    r = mv("migrate", "old")
    assert r.returncode != 0
    assert "version" in r.stderr.lower()


def test_migrate_invalid_json(mv, tmp_path):
    d = write_vault(tmp_path, "old", b'{"version": 1, "entries": [')
    before = (d / "catalog.json").read_bytes()
    r = mv("migrate", "old")
    _assert_untouched(r, d, before)


def test_migrate_backup_write_failure_aborts(mv, tmp_path):
    d = write_vault(tmp_path, "old", v1_catalog())
    before = (d / "catalog.json").read_bytes()
    # A directory in place of catalog.bak makes writing the backup fail.
    (d / "catalog.bak").mkdir()
    (d / "catalog.bak" / "keep").write_text("x")
    r = mv("migrate", "old")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (d / "catalog.json").read_bytes() == before


def _v1_bad_key():
    return v1_catalog(entries=[v1_entry("a1", title={"not-an-epoch": "x"})])


def _v1_missing_title():
    e = v1_entry("a1")
    del e["title"]
    return v1_catalog(entries=[e])


def _v2_bad_key():
    return v2_catalog(episodes=[v2_entry("e1", views={"yesterday": 3})])


def _v2_missing_views():
    e = v2_entry("e1")
    del e["views"]
    return v2_catalog(episodes=[e])


MALFORMED_LEGACY = {
    "v1-non-numeric-key": _v1_bad_key(),
    "v1-missing-title": _v1_missing_title(),
    "v1-entries-not-list": dict(v1_catalog(), entries={"a1": v1_entry("a1")}),
    "v1-entry-not-object": v1_catalog(entries=["a1"]),
    "v2-non-iso-key": _v2_bad_key(),
    "v2-missing-views": _v2_missing_views(),
    "v2-missing-clips": {k: v for k, v in v2_catalog().items() if k != "clips"},
}


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("catalog", list(MALFORMED_LEGACY.values()), ids=list(MALFORMED_LEGACY.keys()))
def test_malformed_legacy_catalog_rejected(mv, tmp_path, catalog, command):
    d = write_vault(tmp_path, "old", catalog)
    before = (d / "catalog.json").read_bytes()
    r = mv(command, "old")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (d / "catalog.json").read_bytes() == before


# ---------------------------------------------------------------- sync on legacy vaults


def test_sync_v2_vault_migrates_and_applies_updates(mv, tmp_path, source):
    original = v2_catalog(
        source_url=source.url,
        episodes=[v2_entry("e1"), v2_entry("gone")],
        streams=[v2_entry("s1")],
        clips=[],
    )
    d = write_vault(tmp_path, "old", original)
    source.set_payload(
        episodes=[
            make_entry("e1", title="New Title e1", description="Description e1",
                       views=100, likes=10, preview="hash-e1"),
        ],
        streams=[
            make_entry("s1", title="Title s1", description="Description s1",
                       views=100, likes=10, preview="hash-s1"),
        ],
        clips=[make_entry("c9")],
    )
    r = mv("sync", "old")
    assert r.returncode == 0, r.stderr
    # Metadata is fetched exactly once; the download phase (added in a later
    # checkpoint) may issue further media/preview requests below the source URL.
    meta_path = "/" + source.url.split("/", 3)[3]
    assert [req for req in source.requests if req[1] == meta_path] == [("GET", meta_path)]

    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == source.url

    e1 = find(cat, "episodes", "e1")
    assert current(e1["title"]) == "New Title e1"
    assert len(e1["title"]) == 3
    assert e1["views"] == {"2024-01-01T00:00:00": 100}
    assert e1["annotations"] == []
    assert current(e1["removed"]) is False
    assert len(e1["removed"]) == 1

    s1 = find(cat, "streams", "s1")
    assert s1["title"] == v2_entry("s1")["title"]
    assert s1["annotations"] == []
    assert len(s1["removed"]) == 1 and current(s1["removed"]) is False

    gone = find(cat, "episodes", "gone")
    assert current(gone["removed"]) is True
    assert gone["annotations"] == []

    c9 = find(cat, "clips", "c9")
    assert current(c9["title"]) == "Title c9"
    assert current(c9["removed"]) is False

    # Backup holds the original, pre-migration catalog.
    assert json.loads((d / "catalog.bak").read_text(encoding="utf-8")) == original


def test_sync_after_migrate_behaves_like_v3(mv, tmp_path, source):
    original = v2_catalog(source_url=source.url, episodes=[v2_entry("e1")], streams=[], clips=[])
    d = write_vault(tmp_path, "old", original)
    assert mv("migrate", "old").returncode == 0
    migrated = load_catalog(d / "catalog.json")

    source.set_payload(
        episodes=[make_entry("e1", title="Title e1", description="Description e1",
                             views=100, likes=10, preview="hash-e1")]
    )
    r = mv("sync", "old")
    assert r.returncode == 0, r.stderr
    cat = load_catalog(d / "catalog.json")
    assert cat == migrated  # nothing changed in the source -> no new history

    source.set_payload(
        episodes=[make_entry("e1", title="Title e1", description="Description e1",
                             views=250, likes=10, preview="hash-e1")]
    )
    r = mv("sync", "old")
    assert r.returncode == 0, r.stderr
    cat = load_catalog(d / "catalog.json")
    e1 = find(cat, "episodes", "e1")
    assert current(e1["views"]) == 250
    assert len(e1["views"]) == 2
    assert e1["annotations"] == []

