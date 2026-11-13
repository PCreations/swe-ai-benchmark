"""Acceptance tests for legacy (v1/v2) catalog loading and the `migrate` command."""

import json
import os
import re
import socket
import subprocess
import sys
import threading
from datetime import datetime

import pytest

from conftest import MVAULT, TIMEOUT, run_mvault

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
SOURCE_FIELDS = ("title", "description", "views", "likes", "preview")
CATEGORIES = ("episodes", "streams", "clips")


# ---------------------------------------------------------------- helpers


def parse_ts(s):
    assert TS_RE.match(s), s
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S")


def current(history):
    return history[max(history, key=parse_ts)]


def v1_entry(id_, ts="1718444400", **kw):
    e = {
        "id": id_,
        "published": "2024-06-01T10:00:00",
        "width": 1280,
        "height": 720,
        "title": {ts: "Title " + id_},
        "description": {ts: "Desc " + id_},
        "views": {ts: 100},
        "likes": {ts: 10},
        "preview": {ts: "hash-" + id_},
    }
    e.update(kw)
    return e


def v2_entry(id_, ts="2024-06-15T09:40:00", published="2024-06-01T10:00:00", **kw):
    e = {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": {ts: "Title " + id_},
        "description": {ts: "Desc " + id_},
        "views": {ts: 100},
        "likes": {ts: 10},
        "preview": {ts: "hash-" + id_},
    }
    e.update(kw)
    return e


def src_entry(id_, published="2024-06-01T10:00:00", **kw):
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


def v1_catalog(entries, source_id="abc123"):
    return {"version": 1, "source_id": source_id, "entries": entries}


def v2_catalog(source, episodes=(), streams=(), clips=()):
    return {"version": 2, "source": source, "episodes": list(episodes),
            "streams": list(streams), "clips": list(clips)}


def write_raw(tmp_path, text, name="v"):
    vault = tmp_path / name
    vault.mkdir(exist_ok=True)
    (vault / "catalog.json").write_text(text, encoding="utf-8")
    return vault


def write_catalog(tmp_path, cat, name="v"):
    return write_raw(tmp_path, json.dumps(cat, indent=2), name)


def load(tmp_path, name="v"):
    return json.loads((tmp_path / name / "catalog.json").read_text(encoding="utf-8"))


def load_bak(tmp_path, name="v"):
    return json.loads((tmp_path / name / "catalog.bak").read_text(encoding="utf-8"))


def snapshot(vault):
    return {p.name: p.read_bytes() for p in vault.iterdir() if p.is_file()}


def find(cat, category, id_):
    for e in cat[category]:
        if e["id"] == id_:
            return e
    raise AssertionError("entry %s not in %s" % (id_, category))


def migrate_ok(tmp_path, name="v"):
    r = run_mvault(tmp_path, "migrate", name)
    assert r.returncode == 0, r.stderr
    return load(tmp_path, name)


def assert_migration_fields(e):
    assert isinstance(e["removed"], dict) and len(e["removed"]) == 1
    (k,) = e["removed"]
    parse_ts(k)
    assert e["removed"][k] is False
    assert e["annotations"] == []


# ---------------------------------------------------------------- help


def test_help_lists_migrate(tmp_path):
    r = run_mvault(tmp_path, "--help")
    assert r.returncode == 0
    assert "migrate" in r.stdout


# ---------------------------------------------------------------- migrate v1


def test_migrate_v1_layout_and_source(tmp_path):
    original = v1_catalog([v1_entry("a"), v1_entry("b")], source_id="chan42")
    write_catalog(tmp_path, original)
    cat = migrate_ok(tmp_path)
    assert cat["version"] == 3
    assert isinstance(cat["version"], int) and not isinstance(cat["version"], bool)
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert "source_id" not in cat
    assert "entries" not in cat
    assert sorted(e["id"] for e in cat["episodes"]) == ["a", "b"]
    assert cat["streams"] == []
    assert cat["clips"] == []


def test_migrate_v1_converts_epoch_keys_to_utc_iso(tmp_path):
    e = v1_entry(
        "a",
        title={"999999999": "Old", "1000000000": "New"},
        description={"0": "D"},
        views={"1718444400": 5, "1700000000": 3},
        likes={"1718444400": None},
        preview={"1700000000": "p"},
    )
    write_catalog(tmp_path, v1_catalog([e]))
    m = find(migrate_ok(tmp_path), "episodes", "a")
    assert m["title"] == {"2001-09-09T01:46:39": "Old", "2001-09-09T01:46:40": "New"}
    assert current(m["title"]) == "New"
    assert m["description"] == {"1970-01-01T00:00:00": "D"}
    assert m["views"] == {"2024-06-15T09:40:00": 5, "2023-11-14T22:13:20": 3}
    assert m["likes"] == {"2024-06-15T09:40:00": None}
    assert m["preview"] == {"2023-11-14T22:13:20": "p"}


def test_migrate_v1_preserves_static_and_adds_removed_annotations(tmp_path):
    e = v1_entry("a", published="2024-03-04T05:06:07", width=640, height=480)
    write_catalog(tmp_path, v1_catalog([e]))
    m = find(migrate_ok(tmp_path), "episodes", "a")
    assert m["id"] == "a"
    assert m["published"] == "2024-03-04T05:06:07"
    assert m["width"] == 640 and m["height"] == 480
    assert_migration_fields(m)


def test_migrate_v1_empty_entries(tmp_path):
    write_catalog(tmp_path, v1_catalog([], source_id="empty"))
    cat = migrate_ok(tmp_path)
    assert cat == {"version": 3, "source": "https://media.example.com/channel/empty",
                   "episodes": [], "streams": [], "clips": []}


def test_migrate_v1_writes_backup_of_original(tmp_path):
    original = v1_catalog([v1_entry("a")])
    vault = write_catalog(tmp_path, original)
    raw = (vault / "catalog.json").read_text(encoding="utf-8")
    migrate_ok(tmp_path)
    assert json.loads((vault / "catalog.bak").read_text(encoding="utf-8")) == json.loads(raw)
    assert load_bak(tmp_path) == original


# ---------------------------------------------------------------- migrate v2


def test_migrate_v2_preserves_categories_and_history(tmp_path):
    original = v2_catalog(
        "http://example.invalid/feed.json",
        episodes=[v2_entry("e1", title={"2023-01-01T00:00:00": "A", "2024-01-01T00:00:00": "B"})],
        streams=[v2_entry("s1", likes={"2024-06-15T09:40:00": None})],
        clips=[v2_entry("c1"), v2_entry("c2")],
    )
    write_catalog(tmp_path, original)
    cat = migrate_ok(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == "http://example.invalid/feed.json"
    for c in CATEGORIES:
        assert sorted(e["id"] for e in cat[c]) == sorted(e["id"] for e in original[c]), c
        for orig in original[c]:
            m = find(cat, c, orig["id"])
            for f in ("id", "published", "width", "height") + SOURCE_FIELDS:
                assert m[f] == orig[f], (c, orig["id"], f)
            assert_migration_fields(m)


def test_migrate_v2_writes_backup_of_original(tmp_path):
    original = v2_catalog("http://example.invalid/x", clips=[v2_entry("c")])
    write_catalog(tmp_path, original)
    migrate_ok(tmp_path)
    assert load_bak(tmp_path) == original


def test_migrate_v2_overwrites_stale_backup(tmp_path):
    original = v2_catalog("http://example.invalid/x", episodes=[v2_entry("e")])
    vault = write_catalog(tmp_path, original)
    (vault / "catalog.bak").write_text("stale", encoding="utf-8")
    migrate_ok(tmp_path)
    assert load_bak(tmp_path) == original


# ---------------------------------------------------------------- migrate v3 / idempotence


def test_migrate_v3_is_noop_without_backup(tmp_path):
    cat = {"version": 3, "source": "http://example.invalid/x", "episodes": [],
           "streams": [], "clips": [{
               "id": "c", "published": "2024-01-01T00:00:00", "width": 1, "height": 1,
               "title": {"2024-01-01T00:00:00": "t"}, "description": {"2024-01-01T00:00:00": "d"},
               "views": {"2024-01-01T00:00:00": 1}, "likes": {"2024-01-01T00:00:00": None},
               "preview": {"2024-01-01T00:00:00": "p"}, "removed": {"2024-01-01T00:00:00": False},
               "annotations": []}]}
    vault = write_catalog(tmp_path, cat)
    before = snapshot(vault)
    r = run_mvault(tmp_path, "migrate", "v")
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == before
    assert not (vault / "catalog.bak").exists()


def test_migrate_v3_keeps_existing_backup_untouched(tmp_path):
    vault = write_catalog(tmp_path, {"version": 3, "source": "http://example.invalid/x",
                                     "episodes": [], "streams": [], "clips": []})
    (vault / "catalog.bak").write_text("previous backup", encoding="utf-8")
    before = snapshot(vault)
    r = run_mvault(tmp_path, "migrate", "v")
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == before


@pytest.mark.parametrize("version", [1, 2])
def test_migrate_twice_second_is_noop(tmp_path, version):
    if version == 1:
        original = v1_catalog([v1_entry("a")])
    else:
        original = v2_catalog("http://example.invalid/x", streams=[v2_entry("s")])
    vault = write_catalog(tmp_path, original)
    migrate_ok(tmp_path)
    after_first = snapshot(vault)
    r = run_mvault(tmp_path, "migrate", "v")
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == after_first
    assert load_bak(tmp_path) == original


def test_migrate_missing_vault(tmp_path):
    r = run_mvault(tmp_path, "migrate", "ghostvault")
    assert r.returncode != 0
    assert "ghostvault" in r.stderr
    assert not (tmp_path / "ghostvault").exists()


# ---------------------------------------------------------------- version errors


BAD_VERSIONS = [
    ("missing", None),
    ("string", "2"),
    ("float", 2.5),
    ("null", "NULL"),
    ("too_new", 4),
    ("far_future", 99),
]


def _bad_version_catalog(value):
    cat = {"source": "http://example.invalid/x", "episodes": [], "streams": [], "clips": []}
    if value == "NULL":
        cat["version"] = None
    elif value is not None:
        cat["version"] = value
    return cat


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("label,value", BAD_VERSIONS, ids=[b[0] for b in BAD_VERSIONS])
def test_bad_version_fails_without_modification(tmp_path, command, label, value):
    vault = write_catalog(tmp_path, _bad_version_catalog(value))
    before = snapshot(vault)
    r = run_mvault(tmp_path, command, "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    if label != "missing":
        assert "version" in r.stderr.lower()
    assert snapshot(vault) == before


@pytest.mark.parametrize("command", ["migrate", "sync"])
def test_invalid_json_fails_without_modification(tmp_path, command):
    vault = write_raw(tmp_path, '{"version": 1, "source_id": "x", "entries": [')
    before = snapshot(vault)
    r = run_mvault(tmp_path, command, "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before


# ---------------------------------------------------------------- malformed legacy data


MALFORMED = [
    ("v1_entries_not_list", {"version": 1, "source_id": "x", "entries": {}}),
    ("v1_missing_source_id", {"version": 1, "entries": []}),
    ("v1_entry_not_object", v1_catalog(["nope"])),
    ("v1_entry_missing_id", v1_catalog([{k: v for k, v in v1_entry("a").items() if k != "id"}])),
    ("v1_history_not_object", v1_catalog([v1_entry("a", title="plain")])),
    ("v1_non_numeric_epoch_key", v1_catalog([v1_entry("a", views={"yesterday": 1})])),
    ("v2_missing_clips", {"version": 2, "source": "http://example.invalid/x",
                          "episodes": [], "streams": []}),
    ("v2_category_not_list", v2_catalog("http://example.invalid/x") | {"streams": {}}),
    ("v2_entry_not_object", v2_catalog("http://example.invalid/x", clips=[42])),
    ("v2_history_not_object", v2_catalog("http://example.invalid/x",
                                         episodes=[v2_entry("e", likes=[1, 2])])),
]


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("label,cat", MALFORMED, ids=[m[0] for m in MALFORMED])
def test_malformed_legacy_catalog_fails_without_modification(tmp_path, command, label, cat):
    vault = write_catalog(tmp_path, cat)
    before = snapshot(vault)
    r = run_mvault(tmp_path, command, "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert (vault / "catalog.json").read_bytes() == before["catalog.json"]


# ---------------------------------------------------------------- backup failure


@pytest.mark.parametrize("version", [1, 2])
def test_backup_write_failure_aborts_migration(tmp_path, version):
    if version == 1:
        original = v1_catalog([v1_entry("a")])
    else:
        original = v2_catalog("http://example.invalid/x", episodes=[v2_entry("e")])
    vault = write_catalog(tmp_path, original)
    blocker = vault / "catalog.bak"
    blocker.mkdir()
    (blocker / "keep.txt").write_text("x", encoding="utf-8")
    before = (vault / "catalog.json").read_bytes()
    r = run_mvault(tmp_path, "migrate", "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert (vault / "catalog.json").read_bytes() == before
    assert blocker.is_dir()


# ---------------------------------------------------------------- sync on legacy vaults


def test_sync_v2_migrates_and_applies_updates(tmp_path, source):
    original = v2_catalog(
        source.url,
        episodes=[v2_entry("keep"), v2_entry("change")],
        clips=[v2_entry("gone")],
    )
    vault = write_catalog(tmp_path, original)
    source.set_json({
        "episodes": [src_entry("keep"), src_entry("change", title="Changed")],
        "streams": [src_entry("fresh")],
        "clips": [],
    })
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert any(m == "GET" and p.startswith("/feed.json") for m, p in source.requests)
    cat = load(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == source.url

    keep = find(cat, "episodes", "keep")
    for f in SOURCE_FIELDS:
        assert keep[f] == original["episodes"][0][f], f
    assert_migration_fields(keep)

    change = find(cat, "episodes", "change")
    assert len(change["title"]) == 2
    assert current(change["title"]) == "Changed"
    assert change["annotations"] == []
    assert current(change["removed"]) is False

    gone = find(cat, "clips", "gone")
    assert current(gone["removed"]) is True
    assert sorted(gone["removed"].values()) == [False, True]
    assert gone["annotations"] == []

    fresh = find(cat, "streams", "fresh")
    assert current(fresh["title"]) == "Title fresh"
    assert current(fresh["removed"]) is False

    assert load_bak(tmp_path) == original
    assert (vault / "catalog.bak").exists()


def test_sync_v2_then_migrate_is_noop(tmp_path, source):
    write_catalog(tmp_path, v2_catalog(source.url, episodes=[v2_entry("a")]))
    source.set_json({"episodes": [src_entry("a")], "streams": [], "clips": []})
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    vault = tmp_path / "v"
    after_sync = snapshot(vault)
    r = run_mvault(tmp_path, "migrate", "v")
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == after_sync


def test_sync_after_migrate_behaves_as_v3(tmp_path, source):
    write_catalog(tmp_path, v2_catalog(source.url, streams=[v2_entry("s")]))
    migrate_ok(tmp_path)
    migrated = (tmp_path / "v" / "catalog.json").read_bytes()
    source.set_json({"episodes": [], "streams": [src_entry("s", views=555)], "clips": []})
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    cat = load(tmp_path)
    s = find(cat, "streams", "s")
    assert current(s["views"]) == 555
    assert len(s["views"]) == 2
    assert len(s["removed"]) == 1 and current(s["removed"]) is False
    assert s["annotations"] == []
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == migrated


def test_sync_v2_source_failure_leaves_vault_unchanged(tmp_path, source):
    vault = write_catalog(tmp_path, v2_catalog(source.url, episodes=[v2_entry("a")]))
    before = snapshot(vault)
    source.set_raw(b"oops", status=500)
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before


def test_sync_v2_history_keys_are_iso_after_migration(tmp_path, source):
    # Every new history key written by sync must be ISO 8601 and the newest
    # value must be the synced one.
    write_catalog(tmp_path, v2_catalog(source.url, clips=[v2_entry("c", views={"2020-01-01T00:00:00": 1})]))
    source.set_json({"episodes": [], "streams": [], "clips": [src_entry("c", views=2)]})
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    c = find(load(tmp_path), "clips", "c")
    for f in SOURCE_FIELDS + ("removed",):
        for k in c[f]:
            parse_ts(k)
    assert current(c["views"]) == 2


# ---------------------------------------------------------------- sync on v1 (source derivation)


class ConnectRecorder:
    """Minimal HTTP proxy that records request lines and refuses them."""

    def __init__(self):
        self.lines = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (socket.timeout, OSError):
                continue
            try:
                conn.settimeout(5)
                data = b""
                while b"\r\n\r\n" not in data and len(data) < 65536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                line = data.split(b"\r\n", 1)[0].decode("latin-1")
                self.lines.append(line)
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n"
                             b"Connection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self._stop.set()
        self.thread.join(timeout=5)
        self.sock.close()


def run_with_proxy(cwd, proxy_port, *args):
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY",
              "all_proxy", "NO_PROXY", "no_proxy"):
        env.pop(k, None)
    proxy = "http://127.0.0.1:%d" % proxy_port
    env["HTTPS_PROXY"] = env["https_proxy"] = proxy
    env["HTTP_PROXY"] = env["http_proxy"] = proxy
    return subprocess.run([sys.executable, str(MVAULT), *args], cwd=str(cwd),
                          capture_output=True, text=True, timeout=TIMEOUT,
                          stdin=subprocess.DEVNULL, env=env)


def test_sync_v1_uses_derived_source_url(tmp_path):
    original = v1_catalog([v1_entry("a")], source_id="chanXYZ")
    vault = write_catalog(tmp_path, original)
    before = snapshot(vault)
    proxy = ConnectRecorder()
    try:
        r = run_with_proxy(tmp_path, proxy.port, "sync", "v")
    finally:
        proxy.close()
    # The proxy refuses the request, so sync must fail and leave the vault alone.
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before
    assert proxy.lines, "sync on a v1 vault did not contact the derived source"
    assert any("media.example.com" in line for line in proxy.lines), proxy.lines
