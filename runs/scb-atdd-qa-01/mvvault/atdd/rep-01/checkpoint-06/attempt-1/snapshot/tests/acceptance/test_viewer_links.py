"""Acceptance tests for viewer links in `digest` output and the post-sync summary."""

import json
from pathlib import Path

from conftest import make_entry, run_mvault
from test_qa1_sync_v1_new_entries import run_sync_with_stub

BASE = "http://127.0.0.1:8840/catalog"

E1 = "1600000000"
E2 = "1700000000"
K1 = "2020-01-01T00:00:00"
K2 = "2021-06-01T12:00:00"


def write_vault(workdir, data, name="vault"):
    vault = Path(workdir) / name
    vault.mkdir()
    (vault / "catalog.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return vault


def line_with(out, text):
    lines = [ln for ln in out.splitlines() if text in ln]
    assert len(lines) == 1, (text, out)
    return lines[0]


def v1_entry(id, title):
    return {
        "id": id,
        "published": "2020-01-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": title,
        "description": {E1: "d"},
        "views": {E1: 1},
        "likes": {E1: 1},
        "preview": {E1: "p"},
    }


def v2_entry(id, title, views=None):
    return {
        "id": id,
        "published": "2020-01-01T00:00:00",
        "width": 1920,
        "height": 1080,
        "title": title,
        "description": {K1: "d"},
        "views": views or {K1: 1},
        "likes": {K1: 1},
        "preview": {K1: "p"},
    }


def v3_entry(id, title, removed=None):
    e = v2_entry(id, title)
    e["removed"] = removed or {K1: False}
    e["annotations"] = []
    return e


# ---------------------------------------------------------------- digest


def test_digest_v1_links_use_entries_category(workdir):
    write_vault(workdir, {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry("v1-add", {E1: "Fresh Legacy"}),
            v1_entry("v1-upd", {E1: "Legacy Before", E2: "Legacy After"}),
        ],
    })
    r = run_mvault("digest", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert f"{BASE}/vault/entries/v1-add" in line_with(r.stdout, "Fresh Legacy")
    assert f"{BASE}/vault/entries/v1-upd" in line_with(r.stdout, "Legacy After")


def test_digest_v2_links_use_entry_category(workdir):
    write_vault(workdir, {
        "version": 2,
        "source": "https://example.org/feed.json",
        "episodes": [v2_entry("ep-new", {K1: "Episode Fresh"})],
        "streams": [v2_entry("st-upd", {K1: "Stream Before", K2: "Stream After"})],
        "clips": [v2_entry("cl-new", {K1: "Clip Fresh"})],
    }, name="myvault")
    r = run_mvault("digest", "myvault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert f"{BASE}/myvault/episodes/ep-new" in line_with(r.stdout, "Episode Fresh")
    assert f"{BASE}/myvault/streams/st-upd" in line_with(r.stdout, "Stream After")
    assert f"{BASE}/myvault/clips/cl-new" in line_with(r.stdout, "Clip Fresh")


def test_digest_v3_links_for_added_updated_removed(workdir):
    write_vault(workdir, {
        "version": 3,
        "source": "https://example.org/feed.json",
        "episodes": [
            v3_entry("ep-rem", {K1: "Gone Episode"}, removed={K1: False, K2: True}),
        ],
        "streams": [v3_entry("st-new", {K1: "Stream Fresh"})],
        "clips": [v3_entry("cl-upd", {K1: "Clip Before", K2: "Clip After"})],
    })
    r = run_mvault("digest", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert f"{BASE}/vault/episodes/ep-rem" in line_with(r.stdout, "Gone Episode")
    assert f"{BASE}/vault/streams/st-new" in line_with(r.stdout, "Stream Fresh")
    assert f"{BASE}/vault/clips/cl-upd" in line_with(r.stdout, "Clip After")


# ---------------------------------------------------------------- post-sync summary


def sync(workdir, name="vault"):
    return run_mvault("sync", name, "--skip-download", cwd=workdir)


def test_sync_summary_v3_lines_include_links(workdir, source):
    assert run_mvault("init", "vault", source.url, cwd=workdir).returncode == 0
    source.set(episodes=[make_entry("ep-keep", title="Keep Me"),
                         make_entry("ep-drop", title="Drop Me")])
    assert sync(workdir).returncode == 0
    source.set(
        episodes=[make_entry("ep-keep", title="Kept Renamed")],
        streams=[make_entry("st-new", title="Stream Arrival")],
        clips=[make_entry("cl-new", title="Clip Arrival")],
    )
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert f"{BASE}/vault/episodes/ep-keep" in line_with(out, "Kept Renamed")
    assert f"{BASE}/vault/episodes/ep-drop" in line_with(out, "Drop Me")
    assert f"{BASE}/vault/streams/st-new" in line_with(out, "Stream Arrival")
    assert f"{BASE}/vault/clips/cl-new" in line_with(out, "Clip Arrival")


def test_sync_summary_v2_lines_use_entry_category(workdir, source):
    write_vault(workdir, {
        "version": 2,
        "source": source.url,
        "episodes": [],
        "streams": [v2_entry("st-old", {K1: "Stream Original"})],
        "clips": [],
    }, name="v2vault")
    source.set(streams=[make_entry("st-old", title="Stream Renamed")],
               clips=[make_entry("cl-fresh", title="Fresh Clip")])
    r = sync(workdir, "v2vault")
    assert r.returncode == 0, r.stderr
    assert f"{BASE}/v2vault/streams/st-old" in line_with(r.stdout, "Stream Renamed")
    assert f"{BASE}/v2vault/clips/cl-fresh" in line_with(r.stdout, "Fresh Clip")


def test_sync_summary_v1_links_use_migrated_categories(workdir):
    write_vault(workdir, {
        "version": 1,
        "source_id": "chan42",
        "entries": [v1_entry("a", {E1: "Legacy Title"})],
    })
    payload = {
        "episodes": [
            make_entry("a", published="2020-01-01T00:00:00", width=1280, height=720,
                       title="Legacy Renamed", description="d", views=1, likes=1,
                       preview="p"),
            make_entry("new-ep", title="Brand Episode"),
        ],
        "streams": [],
        "clips": [make_entry("new-cl", title="Brand Clip")],
    }
    r, _ = run_sync_with_stub(workdir, payload)
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert f"{BASE}/vault/episodes/a" in line_with(out, "Legacy Renamed")
    assert f"{BASE}/vault/episodes/new-ep" in line_with(out, "Brand Episode")
    assert f"{BASE}/vault/clips/new-cl" in line_with(out, "Brand Clip")
    assert "/entries/" not in out
