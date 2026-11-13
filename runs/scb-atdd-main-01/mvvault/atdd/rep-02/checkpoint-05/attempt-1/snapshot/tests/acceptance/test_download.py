"""Acceptance tests for the sync download phase, sync options and post-sync summary."""

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import MVAULT, current, find, load_catalog, make_entry, snapshot

LONG_TIMEOUT = 55


def run(args, cwd, timeout=LONG_TIMEOUT):
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "no_proxy"):
            env.pop(k)
    env.update({"NO_PROXY": "*", "no_proxy": "*", "LC_ALL": "C", "LANG": "C"})
    return subprocess.run(
        [sys.executable, str(MVAULT), *args], cwd=str(cwd), capture_output=True,
        text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=env)


class MediaSource:
    """Local HTTP server serving a feed at /feed.json plus media and preview files.

    Media is served at /feed.json/media/<id>[.<ext>], previews at
    /feed.json/preview/<id>.  ``behavior[id]`` is a list of actions consumed one per
    media request (the last one repeats): an int HTTP status, or "truncate" to
    announce more bytes than are sent and drop the connection.
    """

    def __init__(self):
        self.feed_status = 200
        self.feed = {"episodes": [], "streams": [], "clips": []}
        self.requests = []
        self.behavior = {}
        self.media_type = "video/mp4"
        self.lock = threading.Lock()
        src = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _send(self, status, body, ctype):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                with src.lock:
                    src.requests.append(path)
                if path == "/feed.json":
                    body = json.dumps(src.feed).encode("utf-8")
                    return self._send(src.feed_status, body, "application/json")
                m = re.match(r"^/feed\.json/(media|preview)/([^/]+)$", path)
                if not m:
                    return self._send(404, b"not found", "text/plain")
                kind, name = m.groups()
                if kind == "preview":
                    return self._send(200, src.preview_bytes(name), "image/jpeg")
                ident = name if name in src.ids() else name.split(".", 1)[0]
                if ident not in src.ids():
                    return self._send(404, b"not found", "text/plain")
                with src.lock:
                    actions = src.behavior.get(ident)
                    action = 200
                    if actions:
                        action = actions[0]
                        if len(actions) > 1:
                            actions.pop(0)
                if action == "truncate":
                    body = src.media_bytes(ident)
                    self.send_response(200)
                    self.send_header("Content-Type", src.media_type)
                    self.send_header("Content-Length", str(len(body) + 5000))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(body[: len(body) // 2])
                    self.wfile.flush()
                    self.close_connection = True
                    return
                if action != 200:
                    return self._send(action, b"error", "text/plain")
                return self._send(200, src.media_bytes(ident), src.media_type)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/feed.json" % self.server.server_address[1]

    def ids(self):
        return {e["id"] for cat in self.feed.values() for e in cat}

    @staticmethod
    def media_bytes(ident):
        return ("MEDIA-CONTENT-OF-%s-" % ident).encode("ascii") * 200

    @staticmethod
    def preview_bytes(ident):
        return ("PREVIEW-OF-%s" % ident).encode("ascii")

    def set(self, episodes=(), streams=(), clips=()):
        self.feed_status = 200
        self.feed = {"episodes": list(episodes), "streams": list(streams),
                     "clips": list(clips)}

    def media_requests(self):
        return [p for p in self.requests if "/media/" in p]

    def preview_requests(self):
        return [p for p in self.requests if "/preview/" in p]

    def feed_requests(self):
        return [p for p in self.requests if p == "/feed.json"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def msrc():
    s = MediaSource()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def mvault(tmp_path, msrc):
    r = run(["init", "v", msrc.url], tmp_path)
    assert r.returncode == 0, r.stderr
    return tmp_path, msrc


def files_for(base, sub, ident):
    d = Path(base) / "v" / sub
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and ident in p.name)


def media_ids(base, candidates):
    return sorted(i for i in candidates if files_for(base, "media", i))


# Ids chosen so that none is a substring of another.
EPS = [make_entry("epalpha", published="2024-05-01"),
       make_entry("epbravo", published="2024-04-01"),
       make_entry("epcharlie", published="2024-03-01")]
STS = [make_entry("stdelta", published="2024-02-02"),
       make_entry("stecho", published="2024-02-01")]
CLS = [make_entry("clfoxtrot", published="2024-01-02"),
       make_entry("clgolf", published="2024-01-01")]
ALL_IDS = [e["id"] for e in EPS + STS + CLS]


def set_all(src):
    src.set(episodes=EPS, streams=STS, clips=CLS)


# ---------------------------------------------------------------- basic download


def test_sync_downloads_media_and_previews(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    for ident in ALL_IDS:
        media = files_for(base, "media", ident)
        assert len(media) == 1, (ident, media)
        assert media[0].read_bytes() == MediaSource.media_bytes(ident)
        assert media[0].name.endswith(".mp4"), media[0].name
        prev = files_for(base, "previews", ident)
        assert len(prev) == 1, (ident, prev)
        assert prev[0].read_bytes() == MediaSource.preview_bytes(ident)
    assert sorted(src.media_requests()) == sorted("/feed.json/media/%s" % i for i in ALL_IDS)
    cat = load_catalog(base)
    assert sorted(e["id"] for c in ("episodes", "streams", "clips") for e in cat[c]) == \
        sorted(ALL_IDS)


def test_media_extension_derived_from_content_type(mvault):
    base, src = mvault
    src.media_type = "video/webm"
    src.set(episodes=[EPS[0]])
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    media = files_for(base, "media", "epalpha")
    assert len(media) == 1
    assert media[0].suffix == ".webm"


def test_format_override_changes_url_and_extension(mvault):
    base, src = mvault
    src.set(episodes=[EPS[0]], clips=[CLS[0]])
    r = run(["sync", "v", "--format=mkv"], base)
    assert r.returncode == 0, r.stderr
    assert sorted(src.media_requests()) == ["/feed.json/media/clfoxtrot.mkv",
                                            "/feed.json/media/epalpha.mkv"]
    for ident in ("epalpha", "clfoxtrot"):
        media = files_for(base, "media", ident)
        assert len(media) == 1
        assert media[0].suffix == ".mkv"
        assert media[0].read_bytes() == MediaSource.media_bytes(ident)


def test_existing_media_not_downloaded_again(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    first_count = len(src.media_requests())
    assert first_count == len(ALL_IDS)
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert len(src.media_requests()) == first_count


# ---------------------------------------------------------------- limits


def test_category_limits_select_first_candidates_in_catalog_order(mvault):
    base, src = mvault
    # feed order differs from catalog order (newest published first)
    src.set(episodes=[EPS[2], EPS[0], EPS[1]], streams=STS, clips=list(reversed(CLS)))
    r = run(["sync", "v", "--episodes=2", "--streams=0"], base)
    assert r.returncode == 0, r.stderr
    assert media_ids(base, ALL_IDS) == sorted(["epalpha", "epbravo", "clfoxtrot", "clgolf"])


def test_limit_applies_to_candidates_without_media(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--episodes=1", "--streams=1", "--clips=0"], base)
    assert r.returncode == 0, r.stderr
    assert media_ids(base, ALL_IDS) == ["epalpha", "stdelta"]
    r = run(["sync", "v", "--episodes=1", "--streams=0", "--clips=1"], base)
    assert r.returncode == 0, r.stderr
    assert media_ids(base, ALL_IDS) == sorted(["epalpha", "epbravo", "stdelta", "clfoxtrot"])
    assert src.media_requests().count("/feed.json/media/epalpha") == 1


def test_zero_limits_download_no_media(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--episodes=0", "--streams=0", "--clips=0"], base)
    assert r.returncode == 0, r.stderr
    assert src.media_requests() == []
    assert media_ids(base, ALL_IDS) == []


@pytest.mark.parametrize("opt", ["--episodes=abc", "--streams=-1", "--clips=1.5",
                                 "--episodes="])
def test_malformed_limit_aborts_before_work(mvault, opt):
    base, src = mvault
    set_all(src)
    before = snapshot(base / "v")
    r = run(["sync", "v", opt], base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert src.requests == []
    assert snapshot(base / "v") == before


def test_unknown_option_aborts_before_work(mvault):
    base, src = mvault
    set_all(src)
    before = snapshot(base / "v")
    r = run(["sync", "v", "--bogus-option"], base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert src.requests == []
    assert snapshot(base / "v") == before


# ---------------------------------------------------------------- phases


def test_skip_download_fetches_metadata_only(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    assert src.feed_requests() == ["/feed.json"]
    assert src.media_requests() == []
    assert src.preview_requests() == []
    assert media_ids(base, ALL_IDS) == []
    cat = load_catalog(base)
    assert [e["id"] for e in cat["episodes"]] == ["epalpha", "epbravo", "epcharlie"]


def test_skip_metadata_downloads_against_existing_state(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    catalog_bytes = (base / "v" / "catalog.json").read_bytes()
    # source metadata now broken and different: must not be fetched
    src.feed_status = 500
    src.requests.clear()
    r = run(["sync", "v", "--skip-metadata", "--episodes=1"], base)
    assert r.returncode == 0, r.stderr
    assert src.feed_requests() == []
    assert media_ids(base, ALL_IDS) == sorted(["epalpha", "stdelta", "stecho",
                                               "clfoxtrot", "clgolf"])
    assert (base / "v" / "catalog.json").read_bytes() == catalog_bytes


def test_metadata_fetch_failure_aborts_without_downloads(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    before = snapshot(base / "v")
    src.feed_status = 500
    src.requests.clear()
    r = run(["sync", "v"], base)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert src.media_requests() == []
    assert snapshot(base / "v") == before


# ---------------------------------------------------------------- failures


def test_permanent_failure_warns_and_continues(mvault):
    base, src = mvault
    set_all(src)
    src.behavior["epbravo"] = [404]
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert "epbravo" in r.stderr
    assert media_ids(base, ALL_IDS) == sorted(set(ALL_IDS) - {"epbravo"})
    # metadata still saved
    cat = load_catalog(base)
    assert find(cat, "epbravo")[0] == "episodes"
    assert len(cat["clips"]) == 2


def test_transient_failure_is_retried(mvault):
    base, src = mvault
    src.set(episodes=[EPS[0]], streams=[STS[0]])
    src.behavior["epalpha"] = [503, 200]
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert src.media_requests().count("/feed.json/media/epalpha") >= 2
    media = files_for(base, "media", "epalpha")
    assert len(media) == 1
    assert media[0].read_bytes() == MediaSource.media_bytes("epalpha")
    assert media_ids(base, ["epalpha", "stdelta"]) == ["epalpha", "stdelta"]


def test_transient_failure_exhausted_warns_and_continues(mvault):
    base, src = mvault
    src.set(episodes=[EPS[0], EPS[1]])
    src.behavior["epalpha"] = [503]
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert "epalpha" in r.stderr
    assert src.media_requests().count("/feed.json/media/epalpha") >= 2
    assert media_ids(base, ["epalpha", "epbravo"]) == ["epbravo"]
    cat = load_catalog(base)
    assert [e["id"] for e in cat["episodes"]] == ["epalpha", "epbravo"]


def test_partial_download_does_not_block_later_download(mvault):
    base, src = mvault
    src.set(episodes=[EPS[0]], clips=[CLS[0]])
    src.behavior["epalpha"] = ["truncate"]
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert "epalpha" in r.stderr
    src.behavior.clear()
    src.requests.clear()
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    assert "/feed.json/media/epalpha" in src.media_requests()
    complete = [p for p in files_for(base, "media", "epalpha")
                if p.read_bytes() == MediaSource.media_bytes("epalpha")]
    assert len(complete) == 1
    assert complete[0].suffix == ".mp4"


def test_metadata_saved_even_when_all_downloads_fail(mvault):
    base, src = mvault
    src.set(episodes=[EPS[0]])
    src.behavior["epalpha"] = [404]
    r = run(["sync", "v"], base)
    assert r.returncode == 0, r.stderr
    cat = load_catalog(base)
    _, e = find(cat, "epalpha")
    assert current(e["removed"]) is False


# ---------------------------------------------------------------- legacy


def test_sync_v2_vault_downloads_from_migrated_source(tmp_path, msrc):
    ts = "2024-06-15T09:40:00"

    def v2e(ident, published):
        return {"id": ident, "published": published, "width": 1920, "height": 1080,
                "title": {ts: "T"}, "description": {ts: "D"}, "views": {ts: 0},
                "likes": {ts: 0}, "preview": {ts: "p0"}}

    d = tmp_path / "v"
    d.mkdir()
    (d / "catalog.json").write_text(json.dumps({
        "version": 2, "source": msrc.url,
        "episodes": [v2e("epalpha", "2024-05-01T00:00:00")],
        "streams": [], "clips": []}), encoding="utf-8")
    msrc.set(episodes=[EPS[0]], clips=[CLS[0]])
    r = run(["sync", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert load_catalog(tmp_path)["version"] == 3
    assert media_ids(tmp_path, ["epalpha", "clfoxtrot"]) == ["clfoxtrot", "epalpha"]
    assert files_for(tmp_path, "previews", "epalpha")


# ---------------------------------------------------------------- summary


def numbers(text):
    return [int(n) for n in re.findall(r"\d+", text)]


def test_sync_summary_reports_counts(mvault):
    base, src = mvault
    src.set(episodes=EPS, streams=STS, clips=CLS)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    assert 7 in numbers(r.stdout)

    # added: 5 new; removed: epbravo, epcharlie (2); updated: 3 entries changed
    new = [make_entry("new%s" % c, published="2025-01-0%d" % (i + 1))
           for i, c in enumerate("vwxyz")]
    eps = [make_entry("epalpha", published="2024-05-01", views=11)] + new
    sts = [make_entry("stdelta", published="2024-02-02", title="Changed"),
           STS[1]]
    cls = [make_entry("clfoxtrot", published="2024-01-02", likes=None), CLS[1]]
    src.set(episodes=eps, streams=sts, clips=cls)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    nums = numbers(r.stdout)
    assert 5 in nums and 2 in nums and 3 in nums, r.stdout


def test_sync_summary_unchanged_resync_reports_zero(mvault):
    base, src = mvault
    set_all(src)
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    r = run(["sync", "v", "--skip-download"], base)
    assert r.returncode == 0, r.stderr
    nums = numbers(r.stdout)
    assert nums.count(0) >= 3, r.stdout
