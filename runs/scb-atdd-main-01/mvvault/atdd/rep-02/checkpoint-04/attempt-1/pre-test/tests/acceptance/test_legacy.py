"""Acceptance tests for legacy (v1/v2) catalog loading, migrate, and sync on legacy vaults."""

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import MVAULT, TIMEOUT, current, find, load_catalog, make_entry, run_cli, snapshot

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
SOURCE_TRACKED = ("title", "description", "views", "likes", "preview")


def epoch_iso(seconds):
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def is_iso(text):
    s = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(s)
    except ValueError:
        return False
    return True


def v1_entry(id, published="2024-01-01T00:00:00", **hist):
    e = {
        "id": id,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": {"1718444400": "T"},
        "description": {"1718444400": "D"},
        "views": {"1718444400": 5},
        "likes": {"1718444400": None},
        "preview": {"1718444400": "p0"},
    }
    e.update(hist)
    return e


def v2_entry(id, published="2024-01-01T00:00:00", **hist):
    ts = "2024-06-15T09:40:00"
    e = {
        "id": id,
        "published": published,
        "width": 1280,
        "height": 720,
        "title": {ts: "T"},
        "description": {ts: "D"},
        "views": {ts: 0},
        "likes": {ts: 0},
        "preview": {ts: "p0"},
    }
    e.update(hist)
    return e


def write_vault(base, name, catalog_obj=None, raw=None):
    d = base / name
    d.mkdir()
    data = raw if raw is not None else (json.dumps(catalog_obj, indent=2) + "\n").encode("utf-8")
    (d / "catalog.json").write_bytes(data)
    return d


def migrate(base, name="v"):
    return run_cli(["migrate", name], base)


def V1():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry(
                "a",
                published="2024-03-01T12:00:00",
                title={"999999999": "Old", "1000000000": "New"},
                views={"1718444400": 10, "1718448000": 20},
            ),
            v1_entry("b", published="2023-01-01T00:00:00"),
        ],
    }


def V2(url="http://example.invalid/feed.json"):
    return {
        "version": 2,
        "source": url,
        "episodes": [v2_entry("ep1", published="2024-02-02T00:00:00")],
        "streams": [v2_entry("st1"), v2_entry("st2", published="2023-05-05T00:00:00")],
        "clips": [],
    }


def check_migrated_entry(e, original, key_map=lambda k: k):
    for f in ("id", "published", "width", "height"):
        assert e[f] == original[f], f
    for f in SOURCE_TRACKED:
        assert e[f] == {key_map(k): v for k, v in original[f].items()}, f
    assert isinstance(e["removed"], dict)
    assert len(e["removed"]) == 1
    (ts, val) = next(iter(e["removed"].items()))
    assert val is False
    assert is_iso(ts), ts
    assert e["annotations"] == []


# ---------------------------------------------------------------- migrate v1


def test_migrate_v1_to_v3(tmp_path):
    orig = V1()
    write_vault(tmp_path, "v", orig)
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    cat = load_catalog(tmp_path)
    assert cat["version"] == 3
    assert type(cat["version"]) is int
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert "source_id" not in cat
    assert "entries" not in cat
    assert cat["streams"] == []
    assert cat["clips"] == []
    assert sorted(e["id"] for e in cat["episodes"]) == ["a", "b"]
    by_id = {e["id"]: e for e in cat["episodes"]}
    for o in orig["entries"]:
        check_migrated_entry(by_id[o["id"]], o, epoch_iso)


def test_migrate_v1_epoch_keys_converted_to_utc_iso(tmp_path):
    write_vault(tmp_path, "v", V1())
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    _, a = find(load_catalog(tmp_path), "a")
    assert a["title"] == {"2001-09-09T01:46:39": "Old", "2001-09-09T01:46:40": "New"}
    assert current(a["title"]) == "New"
    assert a["views"] == {"2024-06-15T09:40:00": 10, "2024-06-15T10:40:00": 20}
    assert a["likes"] == {"2024-06-15T09:40:00": None}
    for f in SOURCE_TRACKED:
        for k in a[f]:
            assert TS_RE.match(k), k


def test_migrate_v1_writes_backup_of_original(tmp_path):
    orig = V1()
    d = write_vault(tmp_path, "v", orig)
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    bak = json.loads((d / "catalog.bak").read_text(encoding="utf-8"))
    assert bak == orig


# ---------------------------------------------------------------- migrate v2


def test_migrate_v2_to_v3(tmp_path):
    orig = V2()
    d = write_vault(tmp_path, "v", orig)
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    cat = load_catalog(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == orig["source"]
    for c in ("episodes", "streams", "clips"):
        assert sorted(e["id"] for e in cat[c]) == sorted(e["id"] for e in orig[c]), c
        by_id = {e["id"]: e for e in cat[c]}
        for o in orig[c]:
            check_migrated_entry(by_id[o["id"]], o)
    assert json.loads((d / "catalog.bak").read_text(encoding="utf-8")) == orig


def test_migrate_v3_is_noop(tmp_path):
    r = run_cli(["init", "v", "http://example.invalid/feed.json"], tmp_path)
    assert r.returncode == 0, r.stderr
    before = snapshot(tmp_path / "v")
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    assert snapshot(tmp_path / "v") == before
    assert not (tmp_path / "v" / "catalog.bak").exists()


def test_migrate_v3_with_entries_is_noop(tmp_path, source):
    r = run_cli(["init", "v", source.url], tmp_path)
    assert r.returncode == 0, r.stderr
    source.set(episodes=[make_entry("a")])
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    (tmp_path / "v" / "catalog.bak").unlink()
    before = snapshot(tmp_path / "v")
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    assert snapshot(tmp_path / "v") == before


@pytest.mark.parametrize("factory", [V1, V2], ids=["v1", "v2"])
def test_migrate_twice_is_idempotent(tmp_path, factory):
    d = write_vault(tmp_path, "v", factory())
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    (d / "catalog.bak").unlink()
    before = snapshot(d)
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    assert snapshot(d) == before
    assert not (d / "catalog.bak").exists()


def test_migrate_missing_vault(tmp_path):
    r = migrate(tmp_path, "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr
    assert not (tmp_path / "nosuchvault").exists()


def test_help_lists_migrate(tmp_path):
    r = run_cli(["--help"], tmp_path)
    assert r.returncode == 0
    assert "migrate" in r.stdout


# ---------------------------------------------------------------- version errors


def _no_version():
    c = V2()
    del c["version"]
    return c


def _with_version(v):
    c = V2()
    c["version"] = v
    return c


BAD_VERSION_CASES = {
    "missing": _no_version,
    "string": lambda: _with_version("2"),
    "float": lambda: _with_version(2.0),
    "null": lambda: _with_version(None),
    "four": lambda: _with_version(4),
    "huge": lambda: _with_version(99),
}


@pytest.mark.parametrize("cmd", ["migrate", "sync"])
@pytest.mark.parametrize("case", sorted(BAD_VERSION_CASES))
def test_bad_version_fails_without_modification(tmp_path, cmd, case):
    d = write_vault(tmp_path, "v", BAD_VERSION_CASES[case]())
    before = snapshot(d)
    r = run_cli([cmd, "v"], tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    if case != "missing":
        assert "version" in r.stderr.lower()
    assert snapshot(d) == before


@pytest.mark.parametrize("cmd", ["migrate", "sync"])
def test_invalid_json_fails_without_modification(tmp_path, cmd):
    d = write_vault(tmp_path, "v", raw=b'{"version": 1, "entries": [')
    before = snapshot(d)
    r = run_cli([cmd, "v"], tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(d) == before


def _mut_v1(fn):
    def make():
        c = V1()
        fn(c)
        return c
    return make


def _mut_v2(fn):
    def make():
        c = V2()
        fn(c)
        return c
    return make


MALFORMED_CASES = {
    "v1_entries_not_list": _mut_v1(lambda c: c.__setitem__("entries", {"a": 1})),
    "v1_entries_missing": _mut_v1(lambda c: c.pop("entries")),
    "v1_source_id_missing": _mut_v1(lambda c: c.pop("source_id")),
    "v1_entry_not_object": _mut_v1(lambda c: c["entries"].append("oops")),
    "v1_title_not_object": _mut_v1(lambda c: c["entries"][0].__setitem__("title", "x")),
    "v1_bad_epoch_key": _mut_v1(lambda c: c["entries"][0].__setitem__(
        "views", {"not-a-number": 3})),
    "v1_entry_missing_id": _mut_v1(lambda c: c["entries"][1].pop("id")),
    "v2_category_missing": _mut_v2(lambda c: c.pop("clips")),
    "v2_category_not_list": _mut_v2(lambda c: c.__setitem__("streams", "nope")),
    "v2_views_not_object": _mut_v2(lambda c: c["episodes"][0].__setitem__("views", 5)),
    "v2_source_missing": _mut_v2(lambda c: c.pop("source")),
}


@pytest.mark.parametrize("cmd", ["migrate", "sync"])
@pytest.mark.parametrize("case", sorted(MALFORMED_CASES))
def test_malformed_legacy_catalog_fails_without_modification(tmp_path, cmd, case):
    d = write_vault(tmp_path, "v", MALFORMED_CASES[case]())
    before = snapshot(d)
    r = run_cli([cmd, "v"], tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(d) == before


@pytest.mark.skipif(sys.platform == "win32", reason="directory-as-file semantics")
@pytest.mark.parametrize("factory", [V1, V2], ids=["v1", "v2"])
def test_backup_write_failure_aborts_migration(tmp_path, factory):
    d = write_vault(tmp_path, "v", factory())
    original = (d / "catalog.json").read_bytes()
    (d / "catalog.bak").mkdir()
    (d / "catalog.bak" / "keep").write_bytes(b"x")
    r = migrate(tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (d / "catalog.json").read_bytes() == original


# ---------------------------------------------------------------- sync on v2


def test_sync_v2_vault_migrates_and_applies_updates(tmp_path, source):
    orig = V2(source.url)
    d = write_vault(tmp_path, "v", orig)
    original_bytes = (d / "catalog.json").read_bytes()
    source.set(
        episodes=[make_entry("ep1", published="2024-02-02T00:00:00", width=1280, height=720,
                             title="T2", description="D", views=0, likes=0, preview="p0")],
        streams=[make_entry("st1", width=1280, height=720, title="T", description="D",
                            views=0, likes=0, preview="p0")],
        clips=[make_entry("cl1", published="2024-04-04T00:00:00")],
    )
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    # exactly one metadata fetch (media/preview downloads may follow)
    assert [rq for rq in source.requests if rq[1] == "/feed.json"] == [("GET", "/feed.json")]

    cat = load_catalog(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == source.url

    # backup is the original pre-migration catalog
    assert json.loads((d / "catalog.bak").read_bytes().decode("utf-8")) == \
        json.loads(original_bytes.decode("utf-8"))

    c, ep1 = find(cat, "ep1")
    assert c == "episodes"
    assert len(ep1["title"]) == 2
    assert ep1["title"]["2024-06-15T09:40:00"] == "T"
    assert current(ep1["title"]) == "T2"
    assert ep1["views"] == {"2024-06-15T09:40:00": 0}
    assert current(ep1["removed"]) is False
    assert ep1["annotations"] == []

    c, st1 = find(cat, "st1")
    assert c == "streams"
    for f in SOURCE_TRACKED:
        assert st1[f] == orig["streams"][0][f], f
    assert current(st1["removed"]) is False
    assert all(v is False for v in st1["removed"].values())

    c, st2 = find(cat, "st2")
    assert c == "streams"
    assert current(st2["removed"]) is True
    assert st2["annotations"] == []

    c, cl1 = find(cat, "cl1")
    assert c == "clips"
    assert current(cl1["title"]) == "T"
    assert current(cl1["removed"]) is False


def test_sync_v2_then_resync_behaves_as_v3(tmp_path, source):
    write_vault(tmp_path, "v", V2(source.url))
    source.set(episodes=[make_entry("ep1", published="2024-02-02T00:00:00")])
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    first = load_catalog(tmp_path)
    first_bytes = (tmp_path / "v" / "catalog.json").read_bytes()
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert load_catalog(tmp_path) == first
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "v" / "catalog.json").read_bytes() == first_bytes


def test_migrated_v2_vault_syncs_normally(tmp_path, source):
    write_vault(tmp_path, "v", V2(source.url))
    r = migrate(tmp_path)
    assert r.returncode == 0, r.stderr
    migrated = (tmp_path / "v" / "catalog.json").read_bytes()
    source.set(episodes=[make_entry("ep1", published="2024-02-02T00:00:00",
                                    width=1280, height=720, views=7)])
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == migrated
    cat = load_catalog(tmp_path)
    assert cat["version"] == 3
    _, ep1 = find(cat, "ep1")
    assert current(ep1["views"]) == 7
    assert len(ep1["views"]) == 2
    assert current(find(cat, "st1")[1]["removed"]) is True


def test_sync_v2_fetch_failure_leaves_catalog_unchanged(tmp_path, source):
    d = write_vault(tmp_path, "v", V2(source.url))
    before = snapshot(d)
    source.set_raw(b"boom", status=500)
    r = run_cli(["sync", "v"], tmp_path)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(d) == before


# ---------------------------------------------------------------- sync on v1


class ConnectProxy:
    """HTTP proxy that records requested targets and refuses every request."""

    def __init__(self):
        self.targets = []
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def _refuse(self):
                proxy.targets.append((self.command, self.path, self.headers.get("Host", "")))
                body = b"refused"
                self.send_response(502)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "CONNECT":
                    self.wfile.write(body)

            do_CONNECT = _refuse
            do_GET = _refuse

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def run_with_proxy(args, cwd, proxy_url):
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "ftp_proxy"):
            env.pop(k)
    env.update({"HTTP_PROXY": proxy_url, "HTTPS_PROXY": proxy_url,
                "http_proxy": proxy_url, "https_proxy": proxy_url,
                "LC_ALL": "C", "LANG": "C"})
    return subprocess.run(
        [sys.executable, str(MVAULT), *args], cwd=str(cwd), capture_output=True,
        text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL, env=env)


def test_sync_v1_uses_derived_source_url_and_failure_leaves_vault(tmp_path):
    d = write_vault(tmp_path, "v", V1())
    before = snapshot(d)
    proxy = ConnectProxy()
    try:
        r = run_with_proxy(["sync", "v"], tmp_path, proxy.url)
    finally:
        proxy.close()
    assert r.returncode != 0
    assert r.stderr.strip()
    assert snapshot(d) == before
    assert proxy.targets, "no request reached the source"
    joined = " ".join(" ".join(t) for t in proxy.targets)
    assert "media.example.com" in joined
    assert "chan42" not in joined or "/channel/chan42" in joined
