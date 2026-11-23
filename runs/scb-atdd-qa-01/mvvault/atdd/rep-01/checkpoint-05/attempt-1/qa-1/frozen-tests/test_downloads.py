"""Acceptance tests for the sync download phase, sync options and post-sync summary."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import load_catalog, make_entry, run_mvault


class MediaServer:
    """Serves source metadata at /feed plus media and preview files below it.

    The vault source URL is ``<base>/feed`` so media lives at
    ``<base>/feed/media/<id>[.<fmt>]`` and previews at ``<base>/feed/preview/<id>``.
    """

    def __init__(self):
        self.payload = {"episodes": [], "streams": [], "clips": []}
        self.feed_status = 200
        self.missing = set()       # ids answered with 404 (permanent)
        self.unavailable = set()   # ids always answered with 503 (transient)
        self.flaky = {}            # id -> number of 503 answers before success
        self.truncate = set()      # ids whose media body is cut short
        self.requests = []
        self.lock = threading.Lock()
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                with srv.lock:
                    srv.requests.append(self.path)
                path = self.path.split("?", 1)[0]
                if path == "/feed":
                    body = json.dumps(srv.payload).encode("utf-8")
                    return self._send(srv.feed_status, "application/json", body)
                for kind in ("media", "preview"):
                    prefix = f"/feed/{kind}/"
                    if path.startswith(prefix):
                        return self._asset(kind, path[len(prefix):])
                self._send(404, "text/plain", b"not found")

            def _asset(self, kind, rest):
                if kind == "media" and "." in rest:
                    eid, fmt = rest.rsplit(".", 1)
                    ctype = f"video/{fmt}"
                elif kind == "media":
                    eid, fmt, ctype = rest, None, "video/mp4"
                else:
                    eid, fmt, ctype = rest, None, "image/jpeg"
                if eid in srv.missing:
                    return self._send(404, "text/plain", b"gone")
                if eid in srv.unavailable:
                    return self._send(503, "text/plain", b"busy")
                with srv.lock:
                    left = srv.flaky.get(eid, 0)
                    if left > 0:
                        srv.flaky[eid] = left - 1
                if left > 0:
                    return self._send(503, "text/plain", b"busy")
                body = srv.body(kind, eid, fmt)
                if kind == "media" and eid in srv.truncate:
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body) + 1000))
                    self.end_headers()
                    self.wfile.write(body[:5])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self._send(200, ctype, body)

            def _send(self, status, ctype, body):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a, **k):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/feed"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @staticmethod
    def body(kind, eid, fmt=None):
        return f"{kind.upper()}-CONTENT-{eid}-{fmt or 'default'}".encode("utf-8") * 20

    def set(self, episodes=(), streams=(), clips=()):
        self.payload = {"episodes": list(episodes), "streams": list(streams), "clips": list(clips)}

    def feed_requests(self):
        return [p for p in self.requests if p.split("?", 1)[0] == "/feed"]

    def media_requests(self):
        return [p for p in self.requests if p.startswith("/feed/media/")]

    def media_ids_requested(self):
        out = []
        for p in self.media_requests():
            rest = p[len("/feed/media/"):]
            eid = rest.rsplit(".", 1)[0] if "." in rest else rest
            if eid not in out:
                out.append(eid)
        return out

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def media():
    srv = MediaServer()
    try:
        yield srv
    finally:
        srv.close()


def init_vault(workdir, srv, name="vault"):
    r = run_mvault("init", name, srv.url, cwd=workdir)
    assert r.returncode == 0, r.stderr


def sync(workdir, *opts, name="vault"):
    return run_mvault("sync", name, *opts, cwd=workdir)


def files_for(directory, eid):
    d = Path(directory)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and eid in p.name)


def media_file(workdir, eid, name="vault"):
    found = files_for(Path(workdir) / name / "media", eid)
    assert len(found) == 1, (eid, found)
    return found[0]


def episodes(*ids):
    # Distinct published dates, newest first, so catalog order == argument order.
    return [make_entry(eid, published=f"2024-0{9 - i}-01T00:00:00") for i, eid in enumerate(ids)]


# ---------------------------------------------------------------- basic download


def test_sync_downloads_media_and_previews(workdir, media):
    init_vault(workdir, media)
    media.set(
        episodes=episodes("ep-a"),
        streams=[make_entry("st-a")],
        clips=[make_entry("cl-a")],
    )
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    for eid in ("ep-a", "st-a", "cl-a"):
        f = media_file(workdir, eid)
        assert f.read_bytes() == MediaServer.body("media", eid)
        assert f.suffix == ".mp4", f.name
        prev = files_for(Path(workdir) / "vault" / "previews", eid)
        assert len(prev) == 1, prev
        assert prev[0].read_bytes() == MediaServer.body("preview", eid)


def test_media_requested_at_source_media_path(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert "/feed/media/ep-a" in media.requests
    assert "/feed/preview/ep-a" in media.requests


def test_format_override_changes_path_and_extension(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    r = sync(workdir, "--format=webm")
    assert r.returncode == 0, r.stderr
    assert "/feed/media/ep-a.webm" in media.requests
    assert "/feed/media/ep-b.webm" in media.requests
    for eid in ("ep-a", "ep-b"):
        f = media_file(workdir, eid)
        assert f.suffix == ".webm", f.name
        assert f.read_bytes() == MediaServer.body("media", eid, "webm")


def test_existing_media_file_is_not_downloaded_again(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    mdir = Path(workdir) / "vault" / "media"
    mdir.mkdir()
    (mdir / "ep-a.mp4").write_bytes(b"local copy")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media.media_ids_requested() == ["ep-b"]
    assert (mdir / "ep-a.mp4").read_bytes() == b"local copy"
    assert media_file(workdir, "ep-b").read_bytes() == MediaServer.body("media", "ep-b")


def test_second_sync_downloads_nothing_new(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    assert sync(workdir).returncode == 0
    media.requests.clear()
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media.media_requests() == []


# ---------------------------------------------------------------- limits


def test_category_limits_take_first_candidates_in_catalog_order(workdir, media):
    init_vault(workdir, media)
    media.set(
        episodes=episodes("ep-a", "ep-b", "ep-c", "ep-d"),
        streams=[make_entry("st-a", published="2024-05-01T00:00:00"),
                 make_entry("st-b", published="2024-04-01T00:00:00")],
        clips=[make_entry("cl-a", published="2024-05-01T00:00:00"),
               make_entry("cl-b", published="2024-04-01T00:00:00")],
    )
    r = sync(workdir, "--episodes=2", "--streams=0", "--clips=1")
    assert r.returncode == 0, r.stderr
    assert sorted(media.media_ids_requested()) == ["cl-a", "ep-a", "ep-b"]
    mdir = Path(workdir) / "vault" / "media"
    for eid in ("ep-c", "ep-d", "st-a", "st-b", "cl-b"):
        assert files_for(mdir, eid) == [], eid
    # All metadata is still recorded.
    cat = load_catalog(workdir)
    assert len(cat["episodes"]) == 4 and len(cat["streams"]) == 2 and len(cat["clips"]) == 2


def test_limit_skips_already_downloaded_entries(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b", "ep-c", "ep-d"))
    mdir = Path(workdir) / "vault" / "media"
    mdir.mkdir()
    (mdir / "ep-a.mp4").write_bytes(b"x")
    (mdir / "ep-c.mp4").write_bytes(b"x")
    r = sync(workdir, "--episodes=1")
    assert r.returncode == 0, r.stderr
    assert media.media_ids_requested() == ["ep-b"]


def test_omitted_limit_means_unlimited(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b", "ep-c"), clips=[make_entry("cl-a")])
    r = sync(workdir, "--clips=0")
    assert r.returncode == 0, r.stderr
    assert sorted(media.media_ids_requested()) == ["ep-a", "ep-b", "ep-c"]


@pytest.mark.parametrize("opt", ["--episodes=abc", "--streams=-1", "--clips=1.5", "--episodes="])
def test_malformed_limit_aborts_before_any_work(workdir, media, opt):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    before = (Path(workdir) / "vault" / "catalog.json").read_bytes()
    r = sync(workdir, opt)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert media.requests == []
    assert (Path(workdir) / "vault" / "catalog.json").read_bytes() == before


def test_unknown_option_aborts_before_any_work(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    before = (Path(workdir) / "vault" / "catalog.json").read_bytes()
    r = sync(workdir, "--bogus-option")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert media.requests == []
    assert (Path(workdir) / "vault" / "catalog.json").read_bytes() == before


# ---------------------------------------------------------------- phases


def test_skip_download_only_updates_metadata(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    r = sync(workdir, "--skip-download")
    assert r.returncode == 0, r.stderr
    assert media.feed_requests()
    assert media.media_requests() == []
    assert not any(p.startswith("/feed/preview/") for p in media.requests)
    assert [e["id"] for e in load_catalog(workdir)["episodes"]] == ["ep-a", "ep-b"]
    assert files_for(Path(workdir) / "vault" / "media", "ep-a") == []


def test_skip_metadata_downloads_from_existing_vault_state(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    assert sync(workdir, "--skip-download").returncode == 0
    before = (Path(workdir) / "vault" / "catalog.json").read_bytes()
    # The source now lists something else; it must not be consulted.
    media.set(episodes=episodes("ep-z"))
    media.requests.clear()
    r = sync(workdir, "--skip-metadata")
    assert r.returncode == 0, r.stderr
    assert media.feed_requests() == []
    assert sorted(media.media_ids_requested()) == ["ep-a", "ep-b"]
    assert media_file(workdir, "ep-a").read_bytes() == MediaServer.body("media", "ep-a")
    assert (Path(workdir) / "vault" / "catalog.json").read_bytes() == before


def test_skip_metadata_respects_limits(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b", "ep-c"))
    assert sync(workdir, "--skip-download").returncode == 0
    media.requests.clear()
    r = sync(workdir, "--skip-metadata", "--episodes=2")
    assert r.returncode == 0, r.stderr
    assert sorted(media.media_ids_requested()) == ["ep-a", "ep-b"]


def test_metadata_fetch_failure_aborts_without_downloads(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    media.feed_status = 500
    r = sync(workdir)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert media.media_requests() == []


# ---------------------------------------------------------------- failures


def test_permanent_download_failure_warns_and_continues(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b", "ep-c"))
    media.missing.add("ep-b")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert "ep-b" in r.stderr
    assert media_file(workdir, "ep-a")
    assert media_file(workdir, "ep-c")
    assert files_for(Path(workdir) / "vault" / "media", "ep-b") == []
    # Metadata still saved.
    assert [e["id"] for e in load_catalog(workdir)["episodes"]] == ["ep-a", "ep-b", "ep-c"]


def test_transient_failure_exhausting_retries_warns_and_continues(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b"))
    media.unavailable.add("ep-a")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert "ep-a" in r.stderr
    attempts = [p for p in media.media_requests() if p.startswith("/feed/media/ep-a")]
    assert len(attempts) >= 2, attempts  # retried
    assert media_file(workdir, "ep-b").read_bytes() == MediaServer.body("media", "ep-b")
    assert files_for(Path(workdir) / "vault" / "media", "ep-a") == []
    assert [e["id"] for e in load_catalog(workdir)["episodes"]] == ["ep-a", "ep-b"]


def test_transient_failure_is_retried_until_success(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    media.flaky["ep-a"] = 1
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media_file(workdir, "ep-a").read_bytes() == MediaServer.body("media", "ep-a")


def test_failed_download_is_retried_on_later_sync(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    media.missing.add("ep-a")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    media.missing.clear()
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert media_file(workdir, "ep-a").read_bytes() == MediaServer.body("media", "ep-a")


def test_partial_download_does_not_block_later_download(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a"))
    media.truncate.add("ep-a")
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert "ep-a" in r.stderr
    media.truncate.clear()
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    mdir = Path(workdir) / "vault" / "media"
    complete = [p for p in files_for(mdir, "ep-a") if p.read_bytes() == MediaServer.body("media", "ep-a")]
    assert len(complete) == 1, files_for(mdir, "ep-a")
    assert complete[0].suffix == ".mp4"


# ---------------------------------------------------------------- legacy vaults


def test_sync_on_v2_vault_downloads_from_migrated_source(workdir, media):
    vault = Path(workdir) / "vault"
    vault.mkdir()
    k = "2020-01-01T00:00:00"
    entry = {
        "id": "ep-old", "published": "2020-01-01T00:00:00", "width": 1, "height": 1,
        "title": {k: "Old"}, "description": {k: "d"}, "views": {k: 1},
        "likes": {k: 1}, "preview": {k: "h"},
    }
    (vault / "catalog.json").write_text(json.dumps(
        {"version": 2, "source": media.url, "episodes": [entry], "streams": [], "clips": []}))
    media.set(episodes=[make_entry("ep-old", published="2020-01-01T00:00:00"),
                        make_entry("ep-new", published="2024-01-01T00:00:00")])
    r = sync(workdir)
    assert r.returncode == 0, r.stderr
    assert load_catalog(workdir)["version"] == 3
    assert sorted(media.media_ids_requested()) == ["ep-new", "ep-old"]
    assert media_file(workdir, "ep-old").read_bytes() == MediaServer.body("media", "ep-old")


# ---------------------------------------------------------------- post-summary


def test_sync_prints_change_counts(workdir, media):
    init_vault(workdir, media)
    media.set(episodes=episodes("ep-a", "ep-b", "ep-c", "ep-d"))
    assert sync(workdir, "--skip-download").returncode == 0
    # 3 added, 1 removed (ep-d), 2 updated (ep-a, ep-b)
    media.set(episodes=[
        make_entry("ep-a", published="2024-09-01T00:00:00", title="Changed a"),
        make_entry("ep-b", published="2024-08-01T00:00:00", views=999),
        make_entry("ep-c", published="2024-07-01T00:00:00"),
        make_entry("nw-x", published="2023-01-01T00:00:00"),
        make_entry("nw-y", published="2023-02-01T00:00:00"),
    ], clips=[make_entry("nw-z")])
    r = sync(workdir, "--skip-download")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    assert "3" in out and "1" in out and "2" in out, out


def test_sync_summary_is_deterministic(workdir, media):
    for name in ("v1", "v2"):
        init_vault(workdir, media, name=name)
    media.set(episodes=episodes("ep-a", "ep-b"))
    r1 = sync(workdir, "--skip-download", name="v1")
    r2 = sync(workdir, "--skip-download", name="v2")
    assert r1.returncode == 0 and r2.returncode == 0
    assert r1.stdout.strip()
    assert r1.stdout.replace("v1", "") == r2.stdout.replace("v2", "")
    assert "2" in r1.stdout
