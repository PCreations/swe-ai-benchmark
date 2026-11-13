"""Acceptance tests for the sync download phase, sync options and post-sync summary."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import run_mvault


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


class Site:
    """Fake media site: feed JSON at /feed.json, media and previews below it."""

    def __init__(self):
        self.feed = feed()
        self.feed_status = 200
        self.requests = []
        self.lock = threading.Lock()
        # path -> list of responses consumed in order; last one repeats.
        # response = (status, content_type, body) or ("truncate", content_type, body)
        self.routes = {}

    def set_feed(self, obj):
        self.feed = obj

    def route(self, path, *responses):
        self.routes[path] = list(responses)

    def media_path(self, id_, fmt=None):
        return "/feed.json/media/" + id_ + ("." + fmt if fmt else "")

    def preview_path(self, id_):
        return "/feed.json/preview/" + id_

    def paths(self):
        with self.lock:
            return [p for _, p in self.requests]

    def media_requests(self):
        return [p for p in self.paths() if p.startswith("/feed.json/media/")]

    def feed_requests(self):
        return [p for p in self.paths() if p.split("?")[0] == "/feed.json"]

    def respond(self, path):
        if path.split("?")[0] == "/feed.json":
            return (self.feed_status, "application/json", json.dumps(self.feed).encode())
        with self.lock:
            lst = self.routes.get(path)
            if lst:
                return lst.pop(0) if len(lst) > 1 else lst[0]
        if path.startswith("/feed.json/media/"):
            return (200, "video/mp4", b"MEDIA:" + path.encode())
        if path.startswith("/feed.json/preview/"):
            return (200, "image/jpeg", b"PREVIEW:" + path.encode())
        return (404, "text/plain", b"not found")


@pytest.fixture
def site():
    s = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            with s.lock:
                s.requests.append(("GET", self.path))
            status, ctype, body = s.respond(self.path)
            if status == "truncate":
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body) + 100000))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True
                return
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    s.url = "http://127.0.0.1:%d/feed.json" % server.server_address[1]
    try:
        yield s
    finally:
        server.shutdown()
        server.server_close()


def init(tmp_path, site, name="v"):
    r = run_mvault(tmp_path, "init", name, site.url)
    assert r.returncode == 0, r.stderr


def load(tmp_path, name="v"):
    return json.loads((tmp_path / name / "catalog.json").read_text(encoding="utf-8"))


def media_files(tmp_path, id_, name="v"):
    d = tmp_path / name / "media"
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and id_ in p.name)


def preview_files(tmp_path, id_, name="v"):
    d = tmp_path / name / "previews"
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and id_ in p.name)


def media_file_with_ext(tmp_path, id_, ext, name="v"):
    return [p for p in media_files(tmp_path, id_, name) if p.name.endswith("." + ext)]


def ids_requested(site):
    return {p.rsplit("/", 1)[1].split(".")[0] for p in site.media_requests()}


# ---------------------------------------------------------------- basic downloads


def test_sync_downloads_media_and_previews(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epa")], streams=[entry("sta")], clips=[entry("cla")]))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    for id_ in ("epa", "sta", "cla"):
        assert site.media_path(id_) in site.paths()
        assert site.preview_path(id_) in site.paths()
        files = media_file_with_ext(tmp_path, id_, "mp4")
        assert len(files) == 1, media_files(tmp_path, id_)
        assert files[0].read_bytes() == b"MEDIA:" + site.media_path(id_).encode()
        previews = preview_files(tmp_path, id_)
        assert previews, id_
        assert any(p.read_bytes() == b"PREVIEW:" + site.preview_path(id_).encode()
                   for p in previews)


def test_media_extension_derived_from_content_type(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epwebm")]))
    site.route(site.media_path("epwebm"), (200, "video/webm", b"webm-bytes"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    files = media_file_with_ext(tmp_path, "epwebm", "webm")
    assert len(files) == 1, media_files(tmp_path, "epwebm")
    assert files[0].read_bytes() == b"webm-bytes"


def test_format_override_changes_url_and_extension(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epfmt")]))
    site.route(site.media_path("epfmt", "mkv"), (200, "video/mp4", b"mkv-bytes"))
    r = run_mvault(tmp_path, "sync", "v", "--format=mkv")
    assert r.returncode == 0, r.stderr
    assert site.media_path("epfmt", "mkv") in site.paths()
    assert site.media_path("epfmt") not in site.paths()
    files = media_file_with_ext(tmp_path, "epfmt", "mkv")
    assert len(files) == 1, media_files(tmp_path, "epfmt")
    assert files[0].read_bytes() == b"mkv-bytes"


def test_existing_media_file_is_not_downloaded_again(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("ephave", published="2024-02-01T00:00:00"),
                                 entry("epneed", published="2024-01-01T00:00:00")]))
    media = tmp_path / "v" / "media"
    media.mkdir()
    (media / "ephave.mp4").write_bytes(b"already here")
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert site.media_path("ephave") not in site.paths()
    assert site.media_path("epneed") in site.paths()
    assert (media / "ephave.mp4").read_bytes() == b"already here"


def test_second_sync_does_not_redownload(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("eponce")]))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert site.media_requests().count(site.media_path("eponce")) == 1
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert site.media_requests().count(site.media_path("eponce")) == 1


# ---------------------------------------------------------------- limits


def _three_episodes():
    # catalog order: newest first -> epnew, epmid, epold
    return [entry("epold", published="2024-01-01T00:00:00"),
            entry("epnew", published="2024-03-01T00:00:00"),
            entry("epmid", published="2024-02-01T00:00:00")]


def test_episode_limit_takes_first_candidates_in_catalog_order(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=_three_episodes()))
    r = run_mvault(tmp_path, "sync", "v", "--episodes=2")
    assert r.returncode == 0, r.stderr
    assert ids_requested(site) == {"epnew", "epmid"}
    assert media_file_with_ext(tmp_path, "epnew", "mp4")
    assert media_file_with_ext(tmp_path, "epmid", "mp4")
    assert not media_file_with_ext(tmp_path, "epold", "mp4")


def test_limit_skips_already_downloaded_when_choosing_candidates(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=_three_episodes()))
    media = tmp_path / "v" / "media"
    media.mkdir()
    (media / "epnew.mp4").write_bytes(b"x")
    r = run_mvault(tmp_path, "sync", "v", "--episodes=1")
    assert r.returncode == 0, r.stderr
    assert ids_requested(site) == {"epmid"}


def test_zero_limit_downloads_no_media_for_category(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=_three_episodes(), streams=[entry("stx")], clips=[entry("clx")]))
    r = run_mvault(tmp_path, "sync", "v", "--episodes=0")
    assert r.returncode == 0, r.stderr
    assert ids_requested(site) == {"stx", "clx"}


def test_limits_are_per_category(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(
        episodes=_three_episodes(),
        streams=[entry("stold", published="2024-01-01T00:00:00"),
                 entry("stnew", published="2024-05-01T00:00:00")],
        clips=[entry("clold", published="2024-01-01T00:00:00"),
               entry("clnew", published="2024-05-01T00:00:00")],
    ))
    r = run_mvault(tmp_path, "sync", "v", "--episodes=1", "--streams=1", "--clips=0")
    assert r.returncode == 0, r.stderr
    assert ids_requested(site) == {"epnew", "stnew"}


@pytest.mark.parametrize("opt", ["--episodes=abc", "--streams=-1", "--clips=1.5", "--episodes="])
def test_malformed_limit_aborts_before_work(tmp_path, site, opt):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epbad")]))
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    r = run_mvault(tmp_path, "sync", "v", opt)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert site.paths() == []
    assert (tmp_path / "v" / "catalog.json").read_bytes() == before
    assert not (tmp_path / "v" / "media").exists() or not any((tmp_path / "v" / "media").iterdir())


def test_unknown_option_aborts_before_work(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epbad")]))
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    r = run_mvault(tmp_path, "sync", "v", "--bogus-option")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert site.paths() == []
    assert (tmp_path / "v" / "catalog.json").read_bytes() == before


# ---------------------------------------------------------------- skip phases


def test_skip_download_persists_metadata_without_downloads(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epskip")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert site.feed_requests()
    assert site.media_requests() == []
    assert not any(p.startswith("/feed.json/preview/") for p in site.paths())
    cat = load(tmp_path)
    assert [e["id"] for e in cat["episodes"]] == ["epskip"]
    assert media_files(tmp_path, "epskip") == []


def test_skip_metadata_downloads_against_existing_state(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epmeta")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    before = (tmp_path / "v" / "catalog.json").read_bytes()
    n_feed = len(site.feed_requests())
    # source now advertises something else; must be ignored
    site.set_feed(feed(episodes=[entry("epother")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-metadata")
    assert r.returncode == 0, r.stderr
    assert len(site.feed_requests()) == n_feed
    assert (tmp_path / "v" / "catalog.json").read_bytes() == before
    assert site.media_path("epmeta") in site.paths()
    assert site.media_path("epother") not in site.paths()
    assert media_file_with_ext(tmp_path, "epmeta", "mp4")


def test_skip_metadata_does_not_need_reachable_feed(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epnf")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    site.feed_status = 500
    r = run_mvault(tmp_path, "sync", "v", "--skip-metadata")
    assert r.returncode == 0, r.stderr
    assert media_file_with_ext(tmp_path, "epnf", "mp4")


def test_source_fetch_failure_aborts_sync(tmp_path, site):
    init(tmp_path, site)
    site.feed_status = 500
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert site.media_requests() == []


# ---------------------------------------------------------------- failures


def test_permanent_failure_warns_and_continues(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epgone", published="2024-03-01T00:00:00"),
                                 entry("epfine", published="2024-01-01T00:00:00")]))
    site.route(site.media_path("epgone"), (404, "text/plain", b"nope"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert "epgone" in r.stderr
    assert media_file_with_ext(tmp_path, "epfine", "mp4")
    assert not media_file_with_ext(tmp_path, "epgone", "mp4")
    cat = load(tmp_path)
    assert {e["id"] for e in cat["episodes"]} == {"epgone", "epfine"}


def test_metadata_saved_even_when_all_downloads_fail(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epf1")], clips=[entry("clf1")]))
    site.route(site.media_path("epf1"), (404, "text/plain", b"nope"))
    site.route(site.media_path("clf1"), (410, "text/plain", b"gone"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    cat = load(tmp_path)
    assert [e["id"] for e in cat["episodes"]] == ["epf1"]
    assert [e["id"] for e in cat["clips"]] == ["clf1"]


def test_transient_failure_is_retried(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epretry")]))
    site.route(site.media_path("epretry"),
               (503, "text/plain", b"busy"), (200, "video/mp4", b"finally"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert site.media_requests().count(site.media_path("epretry")) >= 2
    files = media_file_with_ext(tmp_path, "epretry", "mp4")
    assert len(files) == 1
    assert files[0].read_bytes() == b"finally"


def test_transient_failure_exhausted_warns_and_continues(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("epbusy", published="2024-03-01T00:00:00"),
                                 entry("epok", published="2024-01-01T00:00:00")]))
    site.route(site.media_path("epbusy"), (503, "text/plain", b"busy"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert "epbusy" in r.stderr
    assert site.media_requests().count(site.media_path("epbusy")) >= 2
    assert not media_file_with_ext(tmp_path, "epbusy", "mp4")
    assert media_file_with_ext(tmp_path, "epok", "mp4")
    assert [e["id"] for e in load(tmp_path)["episodes"]] == ["epbusy", "epok"]


def test_partial_download_does_not_block_later_success(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("eppart")]))
    site.route(site.media_path("eppart"), ("truncate", "video/mp4", b"half"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert "eppart" in r.stderr
    assert not any(p.read_bytes() == b"half" for p in media_file_with_ext(tmp_path, "eppart", "mp4"))
    site.route(site.media_path("eppart"), (200, "video/mp4", b"the whole file"))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    files = media_file_with_ext(tmp_path, "eppart", "mp4")
    assert len(files) == 1
    assert files[0].read_bytes() == b"the whole file"


# ---------------------------------------------------------------- legacy download


def test_v2_vault_downloads_from_migrated_source(tmp_path, site):
    vault = tmp_path / "v"
    vault.mkdir()
    ts = "2024-06-15T09:40:00"
    cat = {"version": 2, "source": site.url, "streams": [], "clips": [],
           "episodes": [{"id": "eplegacy", "published": "2024-06-01T10:00:00",
                         "width": 1, "height": 1, "title": {ts: "T"},
                         "description": {ts: "D"}, "views": {ts: 1}, "likes": {ts: 1},
                         "preview": {ts: "p"}}]}
    (vault / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")
    site.set_feed(feed(episodes=[entry("eplegacy", published="2024-06-01T10:00:00")]))
    r = run_mvault(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert load(tmp_path)["version"] == 3
    assert site.media_path("eplegacy") in site.paths()
    assert media_file_with_ext(tmp_path, "eplegacy", "mp4")


# ---------------------------------------------------------------- post-sync summary


def _ints(text):
    return {int(x) for x in re.findall(r"\d+", text)}


def test_post_sync_summary_reports_counts(tmp_path, site):
    init(tmp_path, site)
    site.set_feed(feed(episodes=[entry("sa"), entry("sb"), entry("sc"), entry("sd")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    # second sync: 1 removed (sa), 2 updated (sb, sc), 3 added (se, sf, sg), sd unchanged
    site.set_feed(feed(episodes=[entry("sb", title="New b"), entry("sc", views=999),
                                 entry("sd"), entry("se"), entry("sf"), entry("sg")]))
    r = run_mvault(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    out = r.stdout.lower()
    assert "added" in out or "add" in out
    assert "removed" in out or "remov" in out
    assert "updated" in out or "updat" in out
    assert {1, 2, 3} <= _ints(r.stdout), r.stdout


def test_post_sync_summary_is_deterministic(tmp_path, site):
    dirs = [tmp_path / "a", tmp_path / "b"]
    for d in dirs:
        d.mkdir()
        r = run_mvault(d, "init", "v", site.url)
        assert r.returncode == 0
    site.set_feed(feed(episodes=[entry("da"), entry("db")]))
    outs = []
    for d in dirs:
        r = run_mvault(d, "sync", "v", "--skip-download")
        assert r.returncode == 0, r.stderr
        outs.append(r.stdout)
    assert outs[0] == outs[1]
    assert outs[0].strip()
