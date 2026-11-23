"""Acceptance tests for legacy catalog loading (v1/v2) and the `migrate` command."""

import json
import os
import re
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import MVAULT, TIMEOUT, current, find, load_catalog, make_entry, run_mvault

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
SOURCE_TRACKED = ["title", "description", "views", "likes", "preview"]
V1_BASE = "https://media.example.com/channel/"


def snapshot(path):
    return {p.name: p.read_bytes() for p in sorted(Path(path).iterdir()) if p.is_file()}


def epoch_iso(epoch):
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- fixtures data

E1 = "1600000000"  # 2020-09-13T12:26:40
E2 = "1700000000"  # 2023-11-14T22:13:20
E3 = "1718444400"  # 2024-06-15T09:40:00


def v1_entry(id, published="2020-01-01T00:00:00", likes_null=False):
    return {
        "id": id,
        "published": published,
        "width": 1280,
        "height": 720,
        "title": {E1: f"Old {id}", E2: f"Title {id}"},
        "description": {E1: f"Description {id}"},
        "views": {E1: 5, E3: 50},
        "likes": {E1: None} if likes_null else {E1: 1, E2: 2},
        "preview": {E2: f"hash-{id}"},
    }


def v1_catalog():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry("a", published="2021-03-04T05:06:07"),
            v1_entry("b", published="2019-01-01T00:00:00", likes_null=True),
        ],
    }


K1 = "2020-01-01T00:00:00"
K2 = "2021-06-01T12:00:00"


def v2_entry(id, published="2020-01-01T00:00:00", title="T"):
    return {
        "id": id,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": {K1: f"Old {id}", K2: title},
        "description": {K1: f"Description {id}"},
        "views": {K1: 100},
        "likes": {K1: 10},
        "preview": {K1: f"hash-{id}"},
    }


def v2_catalog(source_url="https://example.org/feed.json"):
    return {
        "version": 2,
        "source": source_url,
        "episodes": [v2_entry("ep1", title=f"Title ep1")],
        "streams": [v2_entry("st1", title=f"Title st1")],
        "clips": [v2_entry("cl1", title=f"Title cl1")],
    }


def write_vault(workdir, data, name="vault", raw=None):
    vault = Path(workdir) / name
    vault.mkdir()
    payload = raw if raw is not None else json.dumps(data, indent=1).encode("utf-8")
    (vault / "catalog.json").write_bytes(payload)
    return vault


def migrate_ok(workdir, name="vault"):
    r = run_mvault("migrate", name, cwd=workdir)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    return load_catalog(workdir, name)


def assert_migration_fields(entry):
    assert isinstance(entry["removed"], dict)
    assert len(entry["removed"]) == 1, entry["removed"]
    (k,) = entry["removed"].keys()
    assert TS_RE.match(k), k
    assert entry["removed"][k] is False
    assert entry["annotations"] == []


# ---------------------------------------------------------------- migrate v1


def test_migrate_v1_converts_catalog_shape(workdir):
    write_vault(workdir, v1_catalog())
    cat = migrate_ok(workdir)
    assert cat["version"] == 3
    assert cat["source"] == V1_BASE + "chan42"
    assert "source_id" not in cat
    assert "entries" not in cat
    assert sorted(e["id"] for e in cat["episodes"]) == ["a", "b"]
    assert cat["streams"] == []
    assert cat["clips"] == []


def test_migrate_v1_converts_epoch_keys_and_preserves_values(workdir):
    original = v1_catalog()
    write_vault(workdir, original)
    cat = migrate_ok(workdir)
    for src in original["entries"]:
        e = find(cat, "episodes", src["id"])
        for field in ["id", "published", "width", "height"]:
            assert e[field] == src[field], field
        for field in SOURCE_TRACKED:
            expected = {epoch_iso(k): v for k, v in src[field].items()}
            assert e[field] == expected, (field, e[field])
    a = find(cat, "episodes", "a")
    assert a["views"] == {"2020-09-13T12:26:40": 5, "2024-06-15T09:40:00": 50}
    assert current(a["title"]) == "Title a"
    b = find(cat, "episodes", "b")
    assert b["likes"] == {"2020-09-13T12:26:40": None}


def test_migrate_v1_adds_removed_and_annotations(workdir):
    write_vault(workdir, v1_catalog())
    cat = migrate_ok(workdir)
    for e in cat["episodes"]:
        assert_migration_fields(e)


def test_migrate_v1_chronology_uses_numeric_epoch_order(workdir):
    # "999999999" < "1000000000" numerically but not lexicographically.
    cat_in = {
        "version": 1,
        "source_id": "x",
        "entries": [
            {
                "id": "n",
                "published": "2000-01-01T00:00:00",
                "width": 1,
                "height": 1,
                "title": {"999999999": "older", "1000000000": "newer"},
                "description": {"999999999": "d"},
                "views": {"999999999": 1},
                "likes": {"999999999": 1},
                "preview": {"999999999": "p"},
            }
        ],
    }
    write_vault(workdir, cat_in)
    cat = migrate_ok(workdir)
    e = find(cat, "episodes", "n")
    assert e["title"] == {"2001-09-09T01:46:39": "older", "2001-09-09T01:46:40": "newer"}
    assert current(e["title"]) == "newer"


def test_migrate_v1_writes_backup_of_original(workdir):
    original = v1_catalog()
    raw = json.dumps(original, indent=1).encode("utf-8")
    vault = write_vault(workdir, original, raw=raw)
    migrate_ok(workdir)
    assert (vault / "catalog.bak").exists()
    assert json.loads((vault / "catalog.bak").read_text(encoding="utf-8")) == original


# ---------------------------------------------------------------- migrate v2


def test_migrate_v2_preserves_source_categories_and_history(workdir):
    original = v2_catalog()
    write_vault(workdir, original)
    cat = migrate_ok(workdir)
    assert cat["version"] == 3
    assert cat["source"] == original["source"]
    for category in ["episodes", "streams", "clips"]:
        assert [e["id"] for e in cat[category]] == [e["id"] for e in original[category]]
        for src in original[category]:
            e = find(cat, category, src["id"])
            for field in ["id", "published", "width", "height"] + SOURCE_TRACKED:
                assert e[field] == src[field], (category, field)
            assert_migration_fields(e)


def test_migrate_v2_writes_backup_of_original(workdir):
    original = v2_catalog()
    vault = write_vault(workdir, original)
    migrate_ok(workdir)
    assert json.loads((vault / "catalog.bak").read_text(encoding="utf-8")) == original


def test_migrate_v2_empty_categories(workdir):
    write_vault(workdir, {"version": 2, "source": "https://e.org/f", "episodes": [], "streams": [], "clips": []})
    cat = migrate_ok(workdir)
    assert cat["version"] == 3
    assert cat["source"] == "https://e.org/f"
    assert cat["episodes"] == [] and cat["streams"] == [] and cat["clips"] == []


# ---------------------------------------------------------------- migrate v3 / idempotence


def test_migrate_v3_is_noop_without_backup(workdir):
    raw = (
        b'{"version": 3, "source": "https://e.org/f",\n "episodes": [], "streams": [], "clips": []}\n'
    )
    vault = write_vault(workdir, None, raw=raw)
    r = run_mvault("migrate", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == {"catalog.json": raw}


def test_migrate_twice_second_is_noop(workdir):
    vault = write_vault(workdir, v1_catalog())
    migrate_ok(workdir)
    after_first = snapshot(vault)
    r = run_mvault("migrate", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    assert snapshot(vault) == after_first


def test_migrate_missing_vault_fails(workdir):
    r = run_mvault("migrate", "ghostvault", cwd=workdir)
    assert r.returncode != 0
    assert "ghostvault" in r.stderr
    assert not (workdir / "ghostvault").exists()


# ---------------------------------------------------------------- version errors

BAD_VERSION_CATALOGS = {
    "missing": {"source": "https://e.org/f", "episodes": [], "streams": [], "clips": []},
    "string": {"version": "2", "source": "https://e.org/f", "episodes": [], "streams": [], "clips": []},
    "float": {"version": 2.5, "source": "https://e.org/f", "episodes": [], "streams": [], "clips": []},
    "future": {"version": 4, "source": "https://e.org/f", "episodes": [], "streams": [], "clips": []},
}


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("case", sorted(BAD_VERSION_CATALOGS))
def test_bad_version_fails_without_modification(workdir, command, case):
    vault = write_vault(workdir, BAD_VERSION_CATALOGS[case])
    before = snapshot(vault)
    r = run_mvault(command, "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    if case != "missing":
        assert "version" in r.stderr.lower(), r.stderr
    assert snapshot(vault) == before


def test_migrate_invalid_json_fails_without_modification(workdir):
    vault = write_vault(workdir, None, raw=b'{"version": 1, "source_id": ')
    before = snapshot(vault)
    r = run_mvault("migrate", "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert snapshot(vault) == before


def _malformed_v1():
    out = []
    c = v1_catalog(); c["entries"][0]["title"] = "not a history"; out.append(c)
    c = v1_catalog(); c["entries"][0]["views"] = {"not-an-epoch": 5}; out.append(c)
    c = v1_catalog(); c["entries"] = {"a": 1}; out.append(c)
    c = v1_catalog(); c["entries"][1] = "nope"; out.append(c)
    c = v1_catalog(); del c["source_id"]; out.append(c)
    return out


def _malformed_v2():
    out = []
    c = v2_catalog(); c["streams"][0]["title"] = ["x"]; out.append(c)
    c = v2_catalog(); c["clips"] = "nope"; out.append(c)
    c = v2_catalog(); del c["episodes"]; out.append(c)
    c = v2_catalog(); c["episodes"][0]["description"] = {"yesterday": "x"}; out.append(c)
    return out


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("idx", range(len(_malformed_v1())))
def test_malformed_v1_fails_unchanged(workdir, command, idx):
    vault = write_vault(workdir, _malformed_v1()[idx])
    before = snapshot(vault)
    r = run_mvault(command, "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert (vault / "catalog.json").read_bytes() == before["catalog.json"]


@pytest.mark.parametrize("command", ["migrate", "sync"])
@pytest.mark.parametrize("idx", range(len(_malformed_v2())))
def test_malformed_v2_fails_unchanged(workdir, command, idx):
    vault = write_vault(workdir, _malformed_v2()[idx])
    before = snapshot(vault)
    r = run_mvault(command, "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert (vault / "catalog.json").read_bytes() == before["catalog.json"]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs POSIX non-root semantics")
@pytest.mark.parametrize("version", [1, 2])
def test_backup_write_failure_aborts_migration(workdir, version):
    data = v1_catalog() if version == 1 else v2_catalog()
    vault = write_vault(workdir, data)
    original = (vault / "catalog.json").read_bytes()
    # A directory in place of catalog.bak makes writing the backup fail.
    (vault / "catalog.bak").mkdir()
    r = run_mvault("migrate", "vault", cwd=workdir)
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert (vault / "catalog.json").read_bytes() == original
    assert (vault / "catalog.bak").is_dir()


# ---------------------------------------------------------------- sync on v2


def test_sync_v2_migrates_and_applies_updates(workdir, source):
    original = v2_catalog(source.url)
    raw = json.dumps(original, indent=1).encode("utf-8")
    vault = write_vault(workdir, original, raw=raw)
    source.set(
        episodes=[make_entry("ep1", published="2020-01-01T00:00:00", width=1920, height=1080,
                             title="Title ep1", description="Description ep1", views=100,
                             likes=10, preview="hash-ep1")],
        streams=[make_entry("st1", published="2020-01-01T00:00:00", width=1920, height=1080,
                            title="Changed st1", description="Description st1", views=100,
                            likes=10, preview="hash-st1")],
        clips=[make_entry("new1", published="2025-01-01T00:00:00")],
    )
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    assert source.requests and source.requests[0] == ("GET", "/feed.json")

    cat = load_catalog(workdir)
    assert cat["version"] == 3
    assert cat["source"] == source.url
    assert json.loads((vault / "catalog.bak").read_bytes().decode("utf-8")) == original

    # Unchanged entry: history preserved, migration-added removed=false only.
    ep1 = find(cat, "episodes", "ep1")
    for field in SOURCE_TRACKED:
        assert ep1[field] == original["episodes"][0][field], field
    assert len(ep1["removed"]) == 1 and current(ep1["removed"]) is False
    assert ep1["annotations"] == []

    # Changed entry: new title history appended after legacy keys.
    st1 = find(cat, "streams", "st1")
    assert len(st1["title"]) == 3
    assert st1["title"][K1] == "Old st1" and st1["title"][K2] == "Title st1"
    assert current(st1["title"]) == "Changed st1"
    assert max(st1["title"]) > K2
    assert current(st1["removed"]) is False

    # Absent entry: marked removed after migration-added false.
    cl1 = find(cat, "clips", "cl1")
    keys = sorted(cl1["removed"])
    assert [cl1["removed"][k] for k in keys] == [False, True]
    for k in keys:
        assert TS_RE.match(k), k
    assert cl1["annotations"] == []

    new1 = find(cat, "clips", "new1")
    assert current(new1["title"]) == "Title new1"


def test_sync_after_v2_migrate_behaves_as_v3(workdir, source):
    original = v2_catalog(source.url)
    write_vault(workdir, original)
    migrated = migrate_ok(workdir)
    vault = workdir / "vault"
    after_migrate = (vault / "catalog.json").read_bytes()
    source.set(
        episodes=[make_entry("ep1", published="2020-01-01T00:00:00", width=1920, height=1080,
                             title="Title ep1", description="Description ep1", views=100,
                             likes=10, preview="hash-ep1")],
        streams=[make_entry("st1", published="2020-01-01T00:00:00", width=1920, height=1080,
                            title="Title st1", description="Description st1", views=100,
                            likes=10, preview="hash-st1")],
        clips=[make_entry("cl1", published="2020-01-01T00:00:00", width=1920, height=1080,
                          title="Title cl1", description="Description cl1", views=100,
                          likes=10, preview="hash-cl1")],
    )
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    cat = load_catalog(workdir)
    # Nothing changed in the source: no new history anywhere.
    for category in ["episodes", "streams", "clips"]:
        for e in cat[category]:
            m = find(migrated, category, e["id"])
            for field in SOURCE_TRACKED + ["removed"]:
                assert e[field] == m[field], (category, e["id"], field)
    assert (vault / "catalog.bak").read_bytes() == after_migrate


# ---------------------------------------------------------------- sync on v1 (source derivation)


class ConnectRecorder:
    """Minimal HTTP proxy stand-in: records the request line then refuses."""

    def __init__(self):
        self.lines = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while not self.stop:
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
                self.lines.append(data.split(b"\r\n", 1)[0].decode("latin-1"))
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            finally:
                conn.close()

    def close(self):
        self.stop = True
        self.thread.join(timeout=5)
        self.sock.close()


def test_sync_v1_fetches_from_derived_source_url(workdir):
    write_vault(workdir, v1_catalog())
    proxy = ConnectRecorder()
    try:
        env = dict(os.environ)
        proxy_url = f"http://127.0.0.1:{proxy.port}"
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            env[key] = proxy_url
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        r = subprocess.run(
            [sys.executable, str(MVAULT), "sync", "vault"],
            cwd=str(workdir), capture_output=True, text=True,
            timeout=TIMEOUT, stdin=subprocess.DEVNULL, env=env,
        )
    finally:
        proxy.close()
    # The fetch fails (the proxy refuses), but it must target the derived host.
    assert r.returncode != 0
    assert r.stderr.strip() != ""
    assert proxy.lines, "no request reached the proxy"
    assert any("media.example.com" in line for line in proxy.lines), proxy.lines
