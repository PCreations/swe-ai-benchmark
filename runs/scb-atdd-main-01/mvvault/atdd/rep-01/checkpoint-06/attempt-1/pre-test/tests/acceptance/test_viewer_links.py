"""Acceptance tests for viewer links in `digest` output and the post-sync summary."""

import json

from conftest import run_mvault

T1 = "2024-06-01T10:00:00"
T2 = "2024-06-02T10:00:00"
SRC = "https://src.example.org/feed/xyz"
BASE = "http://127.0.0.1:8840/catalog/"


def v3_entry(id_, title, removed=None, **fields):
    e = {
        "id": id_,
        "published": "2024-05-01T00:00:00",
        "width": 1920,
        "height": 1080,
        "title": title,
        "description": {T1: "Desc " + id_},
        "views": {T1: 100},
        "likes": {T1: 10},
        "preview": {T1: "hash-" + id_},
        "removed": removed if removed is not None else {T1: False},
        "annotations": [],
    }
    e.update(fields)
    return e


def v2_entry(id_, title, **fields):
    e = v3_entry(id_, title, **fields)
    del e["removed"]
    del e["annotations"]
    return e


def v1_entry(id_, title):
    ts = "1700000000"
    return {
        "id": id_,
        "published": "2024-05-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": title,
        "description": {ts: "Desc " + id_},
        "views": {ts: 100},
        "likes": {ts: 10},
        "preview": {ts: "hash-" + id_},
    }


def write(tmp_path, cat, name="v"):
    vault = tmp_path / name
    vault.mkdir(exist_ok=True)
    (vault / "catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
    return vault


def line_with(out, text):
    found = [ln for ln in out.splitlines() if text in ln]
    assert len(found) == 1, (text, out)
    return found[0]


def digest(tmp_path, name="v"):
    r = run_mvault(tmp_path, "digest", name)
    assert r.returncode == 0, r.stderr
    return r.stdout


def feed_entry(id_, published="2024-01-01T12:00:00", **kw):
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


# ---------------------------------------------------------------- digest


def test_digest_v3_links_per_category(tmp_path):
    write(tmp_path, {"version": 3, "source": SRC,
                     "episodes": [v3_entry("ep1", {T1: "Old Ep", T2: "Episode Updated"})],
                     "streams": [v3_entry("st1", {T2: "Stream Added"})],
                     "clips": [v3_entry("cl1", {T1: "Clip Gone"},
                                        removed={T1: False, T2: True})]})
    out = digest(tmp_path)
    ln = line_with(out, "Episode Updated")
    assert BASE + "v/episodes/ep1" in ln
    ln = line_with(out, "Stream Added")
    assert BASE + "v/streams/st1" in ln
    ln = line_with(out, "Clip Gone")
    assert BASE + "v/clips/cl1" in ln


def test_digest_link_uses_vault_name(tmp_path):
    write(tmp_path, {"version": 3, "source": SRC,
                     "episodes": [v3_entry("abc", {T1: "Named Vault Item"})],
                     "streams": [], "clips": []}, name="myshow")
    out = digest(tmp_path, "myshow")
    ln = line_with(out, "Named Vault Item")
    assert BASE + "myshow/episodes/abc" in ln


def test_digest_unchanged_entries_have_no_link(tmp_path):
    write(tmp_path, {"version": 3, "source": SRC,
                     "episodes": [v3_entry("quiet1", {T1: "Quiet", T2: "Quiet"},
                                           views={T1: 1, T2: 1}),
                                  v3_entry("loud1", {T2: "Loud"})],
                     "streams": [], "clips": []})
    out = digest(tmp_path)
    assert "quiet1" not in out
    assert BASE + "v/episodes/loud1" in line_with(out, "Loud")


def test_digest_v2_links_per_category(tmp_path):
    vault = write(tmp_path, {"version": 2, "source": SRC,
                             "episodes": [v2_entry("e2a", {T1: "V2 Episode"})],
                             "streams": [],
                             "clips": [v2_entry("c2a", {T1: "x", T2: "V2 Clip"})]})
    out = digest(tmp_path)
    assert BASE + "v/episodes/e2a" in line_with(out, "V2 Episode")
    assert BASE + "v/clips/c2a" in line_with(out, "V2 Clip")
    assert json.loads((vault / "catalog.json").read_text())["version"] == 2


def test_digest_v1_links_use_entries_category(tmp_path):
    vault = write(tmp_path, {"version": 1, "source_id": "chan", "entries": [
        v1_entry("old1", {"999999999": "Older", "1000000000": "Newer V1"}),
        v1_entry("new1", {"1700000000": "Fresh V1"}),
    ]})
    out = digest(tmp_path)
    assert BASE + "v/entries/old1" in line_with(out, "Newer V1")
    assert BASE + "v/entries/new1" in line_with(out, "Fresh V1")
    assert "/episodes/" not in out
    assert json.loads((vault / "catalog.json").read_text())["version"] == 1


# ---------------------------------------------------------------- post-sync summary


def test_post_sync_lines_have_links_per_category(tmp_path, source):
    r = run_mvault(tmp_path, "init", "v", source.url)
    assert r.returncode == 0, r.stderr
    source.set_json(feed(episodes=[feed_entry("pe1", title="Synced Episode")],
                         streams=[feed_entry("ps1", title="Synced Stream")],
                         clips=[feed_entry("pc1", title="Synced Clip")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert BASE + "v/episodes/pe1" in line_with(out, "Synced Episode")
    assert BASE + "v/streams/ps1" in line_with(out, "Synced Stream")
    assert BASE + "v/clips/pc1" in line_with(out, "Synced Clip")


def test_post_sync_update_and_removal_lines_have_links(tmp_path, source):
    r = run_mvault(tmp_path, "init", "v", source.url)
    assert r.returncode == 0, r.stderr
    source.set_json(feed(episodes=[feed_entry("ka", title="Keep Same"),
                                   feed_entry("kb", title="Before Rename"),
                                   feed_entry("kc", title="Will Vanish")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    source.set_json(feed(episodes=[feed_entry("ka", title="Keep Same"),
                                   feed_entry("kb", title="After Rename")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert BASE + "v/episodes/kb" in line_with(out, "After Rename")
    assert BASE + "v/episodes/kc" in line_with(out, "Will Vanish")
    assert "Keep Same" not in out
    assert "/ka" not in out


def test_post_sync_v2_vault_links_use_category(tmp_path, source):
    write(tmp_path, {"version": 2, "source": source.url,
                     "episodes": [], "streams": [v2_entry("s2", {T1: "Old Stream Name"})],
                     "clips": []})
    source.set_json(feed(streams=[feed_entry("s2", title="New Stream Name")],
                         clips=[feed_entry("c2", title="Fresh Clip")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert BASE + "v/streams/s2" in line_with(out, "New Stream Name")
    assert BASE + "v/clips/c2" in line_with(out, "Fresh Clip")


def test_post_sync_without_changes_has_no_links(tmp_path, source):
    r = run_mvault(tmp_path, "init", "v", source.url)
    assert r.returncode == 0, r.stderr
    source.set_json(feed(episodes=[feed_entry("st", title="Steady")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert "/catalog/" not in r.stdout
    assert "Steady" not in r.stdout
