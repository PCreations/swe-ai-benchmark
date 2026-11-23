"""Acceptance tests for the sync download phase, sync options and post-sync summary."""

import json
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import MVAULT, load_catalog, make_entry

LONG_TIMEOUT = 50


def run(tmp_path, *args, timeout=LONG_TIMEOUT):
    return subprocess.run(
        [sys.executable, str(MVAULT), *args],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )


class MediaServer:
    """Serves metadata at /chan, media at /chan/media/<id>, previews at /chan/preview/<id>."""

    def __init__(self):
        self.meta_status = 200
        self.meta_body = b'{"episodes": [], "streams": [], "clips": []}'
        # path -> dict(status=..., ctype=..., body=..., fail_times=int, fail_status=int, truncate=bool)
        self.routes = {}
        self.requests = []
        self.lock = threading.Lock()
        ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def _serve(self, with_body):
                path = self.path.split("?", 1)[0]
                with ref.lock:
                    ref.requests.append((self.command, path))
                if path == "/chan":
                    body, status, ctype = ref.meta_body, ref.meta_status, "application/json"
                    truncate = False
                else:
                    with ref.lock:
                        route = ref.routes.get(path)
                        if route is None:
                            status, ctype, body, truncate = 404, "text/plain", b"not found", False
                        elif route.get("fail_times", 0) > 0 or route.get("always_fail"):
                            if self.command == "GET" and not route.get("always_fail"):
                                route["fail_times"] -= 1
                            status, ctype, body = route.get("fail_status", 503), "text/plain", b"err"
                            truncate = False
                        else:
                            status = route.get("status", 200)
                            ctype = route.get("ctype", "application/octet-stream")
                            body = route.get("body", b"data")
                            truncate = route.get("truncate", False)
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                if truncate:
                    self.send_header("Content-Length", str(len(body) * 10))
                else:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if with_body:
                    try:
                        self.wfile.write(body)
                        self.wfile.flush()
                    except OSError:
                        pass
                if truncate:
                    self.close_connection = True

            def do_GET(self):  # noqa: N802
                self._serve(True)

            def do_HEAD(self):  # noqa: N802
                self._serve(False)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/chan"

    def set_payload(self, episodes=(), streams=(), clips=()):
        self.meta_status = 200
        self.meta_body = json.dumps(
            {"episodes": list(episodes), "streams": list(streams), "clips": list(clips)}
        ).encode("utf-8")

    def add_media(self, id_, body=None, ctype="video/mp4", fmt=None, **kw):
        path = f"/chan/media/{id_}" + (f".{fmt}" if fmt else "")
        self.routes[path] = dict(ctype=ctype, body=body or f"MEDIA-{id_}".encode(), **kw)

    def add_preview(self, id_, body=None, ctype="image/jpeg", **kw):
        self.routes[f"/chan/preview/{id_}"] = dict(
            ctype=ctype, body=body or f"PREVIEW-{id_}".encode(), **kw
        )

    def add_all(self, *ids, **kw):
        for id_ in ids:
            self.add_media(id_, **kw)
            self.add_preview(id_)

    def get_paths(self, prefix):
        with self.lock:
            return [p for m, p in self.requests if m == "GET" and p.startswith(prefix)]

    def meta_requests(self):
        with self.lock:
            return [p for m, p in self.requests if p == "/chan"]

    def clear(self):
        with self.lock:
            self.requests.clear()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def srv():
    s = MediaServer()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def vault(tmp_path, srv):
    r = run(tmp_path, "init", "v", srv.url)
    assert r.returncode == 0, r.stderr
    return tmp_path / "v"


def media_files(vault, id_):
    d = vault / "media"
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and id_ in p.name)


def preview_files(vault, id_):
    d = vault / "previews"
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir() if p.is_file() and id_ in p.name)


def media_requested(srv, id_):
    return [p for p in srv.get_paths("/chan/media/") if p.split("/")[-1].split(".")[0] == id_]


def assert_downloaded(vault, id_, ext="mp4", body=None):
    files = [p for p in media_files(vault, id_) if p.suffix == f".{ext}"]
    assert len(files) == 1, f"expected one .{ext} media file for {id_}: {media_files(vault, id_)}"
    assert files[0].read_bytes() == (body or f"MEDIA-{id_}".encode())


# Distinct ids that are not substrings of each other.
EP = ["epaaa", "epbbb", "epccc"]
ST = ["stqqq", "strrr"]
CL = ["clxxx", "clyyy"]


def standard_payload(srv):
    # Catalog order is newest published first: epaaa, epbbb, epccc.
    srv.set_payload(
        episodes=[
            make_entry("epccc", published="2024-01-01T10:00:00"),
            make_entry("epaaa", published="2024-03-01T10:00:00"),
            make_entry("epbbb", published="2024-02-01T10:00:00"),
        ],
        streams=[
            make_entry("strrr", published="2024-01-01T10:00:00"),
            make_entry("stqqq", published="2024-02-01T10:00:00"),
        ],
        clips=[
            make_entry("clyyy", published="2024-01-01T10:00:00"),
            make_entry("clxxx", published="2024-02-01T10:00:00"),
        ],
    )
    srv.add_all(*EP, *ST, *CL)


# ---------------------------------------------------------------- basic download


def test_sync_downloads_media_and_previews(tmp_path, vault, srv):
    standard_payload(srv)
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    for id_ in EP + ST + CL:
        assert_downloaded(vault, id_)
        prev = preview_files(vault, id_)
        assert len(prev) == 1, f"preview for {id_}: {prev}"
        assert prev[0].read_bytes() == f"PREVIEW-{id_}".encode()
    cat = load_catalog(vault / "catalog.json")
    assert sorted(e["id"] for e in cat["episodes"]) == sorted(EP)


def test_media_extension_derived_from_content_type(tmp_path, vault, srv):
    srv.set_payload(episodes=[make_entry("epwebm"), make_entry("epmp4", published="2023-01-01")])
    srv.add_media("epwebm", ctype="video/webm")
    srv.add_preview("epwebm")
    srv.add_media("epmp4", ctype="video/mp4")
    srv.add_preview("epmp4")
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert_downloaded(vault, "epwebm", ext="webm")
    assert_downloaded(vault, "epmp4", ext="mp4")


def test_format_override_requests_suffixed_path_and_uses_extension(tmp_path, vault, srv):
    srv.set_payload(episodes=[make_entry("epfmt")])
    srv.add_media("epfmt", fmt="mkv", ctype="video/mp4", body=b"MKVDATA")
    srv.add_preview("epfmt")
    r = run(tmp_path, "sync", "v", "--format=mkv")
    assert r.returncode == 0, r.stderr
    assert "/chan/media/epfmt.mkv" in srv.get_paths("/chan/media/")
    assert_downloaded(vault, "epfmt", ext="mkv", body=b"MKVDATA")
    assert not [p for p in media_files(vault, "epfmt") if p.suffix == ".mp4"]


def test_existing_media_not_redownloaded(tmp_path, vault, srv):
    standard_payload(srv)
    media = vault / "media"
    media.mkdir()
    (media / "epbbb.mp4").write_bytes(b"EXISTING")
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert media_requested(srv, "epbbb") == []
    assert (media / "epbbb.mp4").read_bytes() == b"EXISTING"
    assert_downloaded(vault, "epaaa")
    assert_downloaded(vault, "epccc")


def test_second_sync_downloads_nothing_new(tmp_path, vault, srv):
    standard_payload(srv)
    assert run(tmp_path, "sync", "v").returncode == 0
    srv.clear()
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert srv.get_paths("/chan/media/") == []


# ---------------------------------------------------------------- limits


def test_category_limits_select_first_candidates_in_catalog_order(tmp_path, vault, srv):
    standard_payload(srv)
    r = run(tmp_path, "sync", "v", "--episodes=2", "--streams=1", "--clips=0")
    assert r.returncode == 0, r.stderr
    assert_downloaded(vault, "epaaa")
    assert_downloaded(vault, "epbbb")
    assert media_files(vault, "epccc") == []
    assert media_requested(srv, "epccc") == []
    assert_downloaded(vault, "stqqq")
    assert media_files(vault, "strrr") == []
    for id_ in CL:
        assert media_files(vault, id_) == []
        assert media_requested(srv, id_) == []


def test_limit_applies_to_candidates_only(tmp_path, vault, srv):
    standard_payload(srv)
    media = vault / "media"
    media.mkdir()
    (media / "epaaa.mp4").write_bytes(b"EXISTING")
    r = run(tmp_path, "sync", "v", "--episodes=1", "--streams=0", "--clips=0")
    assert r.returncode == 0, r.stderr
    assert (media / "epaaa.mp4").read_bytes() == b"EXISTING"
    assert_downloaded(vault, "epbbb")
    assert media_files(vault, "epccc") == []


def test_omitted_limit_means_unlimited(tmp_path, vault, srv):
    standard_payload(srv)
    r = run(tmp_path, "sync", "v", "--streams=0")
    assert r.returncode == 0, r.stderr
    for id_ in EP + CL:
        assert_downloaded(vault, id_)
    for id_ in ST:
        assert media_files(vault, id_) == []


@pytest.mark.parametrize(
    "opt", ["--episodes=abc", "--streams=-1", "--clips=1.5", "--episodes="]
)
def test_malformed_limit_aborts_before_work(tmp_path, vault, srv, opt):
    standard_payload(srv)
    before = (vault / "catalog.json").read_bytes()
    r = run(tmp_path, "sync", "v", opt)
    assert r.returncode != 0
    assert r.stderr.strip()
    assert srv.meta_requests() == []
    assert srv.get_paths("/chan/media/") == []
    assert (vault / "catalog.json").read_bytes() == before


def test_unknown_option_aborts_before_work(tmp_path, vault, srv):
    standard_payload(srv)
    before = (vault / "catalog.json").read_bytes()
    r = run(tmp_path, "sync", "v", "--bogus-option")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert srv.meta_requests() == []
    assert (vault / "catalog.json").read_bytes() == before


# ---------------------------------------------------------------- skip flags


def test_skip_download_persists_metadata_only(tmp_path, vault, srv):
    standard_payload(srv)
    r = run(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    cat = load_catalog(vault / "catalog.json")
    assert sorted(e["id"] for e in cat["episodes"]) == sorted(EP)
    assert srv.get_paths("/chan/media/") == []
    assert srv.get_paths("/chan/preview/") == []
    for id_ in EP + ST + CL:
        assert media_files(vault, id_) == []


def test_skip_metadata_downloads_from_existing_state(tmp_path, vault, srv):
    standard_payload(srv)
    assert run(tmp_path, "sync", "v", "--skip-download").returncode == 0
    before = (vault / "catalog.json").read_bytes()
    srv.clear()
    # Source now changed; must not be fetched or applied.
    srv.set_payload(episodes=[make_entry("epnew")])
    srv.add_all("epnew")
    r = run(tmp_path, "sync", "v", "--skip-metadata")
    assert r.returncode == 0, r.stderr
    assert srv.meta_requests() == []
    assert (vault / "catalog.json").read_bytes() == before
    for id_ in EP + ST + CL:
        assert_downloaded(vault, id_)
    assert media_files(vault, "epnew") == []


def test_skip_metadata_works_with_unreachable_metadata(tmp_path, vault, srv):
    standard_payload(srv)
    assert run(tmp_path, "sync", "v", "--skip-download").returncode == 0
    srv.meta_status = 500
    srv.meta_body = b"boom"
    r = run(tmp_path, "sync", "v", "--skip-metadata", "--streams=0", "--clips=0")
    assert r.returncode == 0, r.stderr
    for id_ in EP:
        assert_downloaded(vault, id_)


def test_metadata_fetch_failure_aborts_with_skip_download(tmp_path, vault, srv):
    srv.meta_status = 500
    srv.meta_body = b"boom"
    before = (vault / "catalog.json").read_bytes()
    r = run(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert (vault / "catalog.json").read_bytes() == before


def test_metadata_fetch_failure_aborts_without_downloads(tmp_path, vault, srv):
    standard_payload(srv)
    assert run(tmp_path, "sync", "v", "--skip-download").returncode == 0
    srv.clear()
    srv.meta_status = 500
    srv.meta_body = b"boom"
    r = run(tmp_path, "sync", "v")
    assert r.returncode != 0
    assert r.stderr.strip()
    assert srv.get_paths("/chan/media/") == []


# ---------------------------------------------------------------- failures


def test_permanent_failure_warns_and_continues(tmp_path, vault, srv):
    standard_payload(srv)
    del srv.routes["/chan/media/epbbb"]  # 404
    r = run(tmp_path, "sync", "v", "--streams=0", "--clips=0")
    assert r.returncode == 0, r.stderr
    assert "epbbb" in r.stderr
    assert_downloaded(vault, "epaaa")
    assert_downloaded(vault, "epccc")
    assert media_files(vault, "epbbb") == []
    cat = load_catalog(vault / "catalog.json")
    assert sorted(e["id"] for e in cat["episodes"]) == sorted(EP)


def test_all_downloads_fail_metadata_still_saved(tmp_path, vault, srv):
    srv.set_payload(episodes=[make_entry("epgone1"), make_entry("epgone2", published="2023-01-01")])
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert "epgone1" in r.stderr
    assert "epgone2" in r.stderr
    cat = load_catalog(vault / "catalog.json")
    assert sorted(e["id"] for e in cat["episodes"]) == ["epgone1", "epgone2"]


def test_transient_failure_is_retried(tmp_path, vault, srv):
    srv.set_payload(episodes=[make_entry("epflaky")])
    srv.add_media("epflaky", fail_times=1, fail_status=503)
    srv.add_preview("epflaky")
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert len(media_requested(srv, "epflaky")) >= 2
    assert_downloaded(vault, "epflaky")


def test_transient_failure_exhausted_warns_and_continues(tmp_path, vault, srv):
    srv.set_payload(
        episodes=[
            make_entry("epdown", published="2024-03-01T10:00:00"),
            make_entry("epfine", published="2024-01-01T10:00:00"),
        ]
    )
    srv.add_media("epdown", always_fail=True, fail_status=503)
    srv.add_preview("epdown")
    srv.add_all("epfine")
    r = run(tmp_path, "sync", "v")
    assert r.returncode == 0, r.stderr
    assert "epdown" in r.stderr
    assert len(media_requested(srv, "epdown")) >= 2
    assert media_files(vault, "epdown") == []
    assert_downloaded(vault, "epfine")
    cat = load_catalog(vault / "catalog.json")
    assert sorted(e["id"] for e in cat["episodes"]) == ["epdown", "epfine"]


def test_partial_download_does_not_block_later_download(tmp_path, vault, srv):
    body = b"X" * 5000
    srv.set_payload(episodes=[make_entry("eptrunc")])
    srv.add_media("eptrunc", body=body, truncate=True)
    srv.add_preview("eptrunc")
    r1 = run(tmp_path, "sync", "v")
    assert r1.returncode == 0, r1.stderr
    assert "eptrunc" in r1.stderr
    # No complete-looking media file must have been left behind.
    for p in media_files(vault, "eptrunc"):
        assert p.read_bytes() != body
    srv.add_media("eptrunc", body=body)
    r2 = run(tmp_path, "sync", "v")
    assert r2.returncode == 0, r2.stderr
    assert_downloaded(vault, "eptrunc", body=body)


# ---------------------------------------------------------------- legacy vault


def test_sync_v2_vault_downloads_from_migrated_source(tmp_path, srv):
    d = tmp_path / "old"
    d.mkdir()
    entry = {
        "id": "eplegacy",
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {"2024-01-01T00:00:00": "Title eplegacy"},
        "description": {"2024-01-01T00:00:00": "Description eplegacy"},
        "views": {"2024-01-01T00:00:00": 100},
        "likes": {"2024-01-01T00:00:00": 10},
        "preview": {"2024-01-01T00:00:00": "hash-eplegacy"},
    }
    cat = {"version": 2, "source": srv.url, "episodes": [entry], "streams": [], "clips": []}
    (d / "catalog.json").write_text(json.dumps(cat), encoding="utf-8")
    srv.set_payload(episodes=[make_entry("eplegacy")])
    srv.add_all("eplegacy")
    r = run(tmp_path, "sync", "old")
    assert r.returncode == 0, r.stderr
    assert load_catalog(d / "catalog.json")["version"] == 3
    assert_downloaded(d, "eplegacy")


# ---------------------------------------------------------------- post-summary


def _numbers(text):
    return [int(n) for n in re.findall(r"\b\d+\b", text)]


def test_post_summary_reports_counts(tmp_path, vault, srv):
    srv.set_payload(episodes=[make_entry(f"ep{i}") for i in "abcde"])
    r = run(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert 5 in _numbers(r.stdout)

    # Second sync: added 7, removed 3 (epc, epd, epe), updated 1 (epa).
    srv.set_payload(
        episodes=[make_entry("epa", title="Changed"), make_entry("epb")]
        + [make_entry(f"new{i}") for i in range(7)]
    )
    r = run(tmp_path, "sync", "v", "--skip-download")
    assert r.returncode == 0, r.stderr
    nums = _numbers(r.stdout)
    assert 7 in nums and 3 in nums and 1 in nums, r.stdout


def test_post_summary_counts_deterministic(tmp_path, srv):
    outs = []
    for name in ("v1x", "v2x"):
        assert run(tmp_path, "init", name, srv.url).returncode == 0
        srv.set_payload(episodes=[make_entry("epa"), make_entry("epb")], clips=[make_entry("clq")])
        r = run(tmp_path, "sync", name, "--skip-download")
        assert r.returncode == 0, r.stderr
        outs.append(_numbers(r.stdout.replace(name, "")))
    assert outs[0] == outs[1]
    assert 3 in outs[0]
