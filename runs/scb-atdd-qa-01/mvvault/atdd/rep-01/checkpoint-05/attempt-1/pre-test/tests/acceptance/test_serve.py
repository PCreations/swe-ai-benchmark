"""Acceptance tests for the `serve` command (local browser viewer)."""

import http.cookiejar
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from conftest import MVAULT

STARTUP_TIMEOUT = 20
REQUEST_TIMEOUT = 10

# v1 history keys (epoch strings); numeric order differs from lexicographic.
EA = "999999999"
EB = "1000000000"
# v2/v3 history keys
K1 = "2020-01-01T00:00:00"
K2 = "2021-06-01T12:00:00"


# ---------------------------------------------------------------- vault data


def v1_entry(id, old, new):
    return {
        "id": id,
        "published": "2020-01-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": {EB: new, EA: old},
        "description": {EA: "d"},
        "views": {EA: 1},
        "likes": {EA: 1},
        "preview": {EA: "p"},
    }


def v1_catalog():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry("zz-first", "Old Zulu", "Zulu Current"),
            v1_entry("aa-second", "Old Alpha", "Alpha Current"),
        ],
    }


def v2_entry(id, old, new):
    return {
        "id": id,
        "published": "2020-01-01T00:00:00",
        "width": 1920,
        "height": 1080,
        "title": {K2: new, K1: old},
        "description": {K1: "d"},
        "views": {K1: 1},
        "likes": {K1: 1},
        "preview": {K1: "p"},
    }


def v2_catalog():
    return {
        "version": 2,
        "source": "https://example.org/feed.json",
        "episodes": [v2_entry("ep-two", "Ep Old", "Ep Current")],
        "streams": [v2_entry("st-two", "Stream Old", "Stream Current")],
        "clips": [v2_entry("cl-two", "Clip Old", "Clip Current")],
    }


def v3_entry(id, old, new, removed=False):
    e = v2_entry(id, old, new)
    e["removed"] = {K1: False, K2: removed} if removed else {K1: False}
    e["annotations"] = []
    return e


def v3_catalog(removed_mid=False):
    return {
        "version": 3,
        "source": "https://example.org/feed.json",
        "episodes": [
            v3_entry("ep-c", "Charlie Old", "Charlie Now"),
            v3_entry("ep-a", "Able Old", "Able Now", removed=removed_mid),
            v3_entry("ep-b", "Baker Old", "Baker Now"),
        ],
        "streams": [v3_entry("st-x", "Xray Old", "Xray Now")],
        "clips": [v3_entry("cl-y", "Yankee Old", "Yankee Now")],
    }


def write_vault(workdir, name, data):
    vault = Path(workdir) / name
    vault.mkdir()
    (vault / "catalog.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return vault


def add_media(vault, filename):
    media = Path(vault) / "media"
    media.mkdir(exist_ok=True)
    (media / filename).write_bytes(b"media-bytes")


# ---------------------------------------------------------------- server control


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


RECORDER = (
    "import sys\n"
    "with open(sys.argv[1], 'a', encoding='utf-8') as fh:\n"
    "    fh.write(sys.argv[2] + '\\n')\n"
)


class Server:
    def __init__(self, workdir, name=None):
        self.workdir = Path(workdir)
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        tools = self.workdir / "_tools"
        tools.mkdir(exist_ok=True)
        home = self.workdir / "_home"
        home.mkdir(exist_ok=True)
        rec = tools / "recorder.py"
        rec.write_text(RECORDER, encoding="utf-8")
        self.opened_log = tools / "opened.log"
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_PROXY"] = "127.0.0.1,localhost"
        env["no_proxy"] = "127.0.0.1,localhost"
        env["HOME"] = str(home)
        env["BROWSER"] = " ".join(
            shlex.quote(p) for p in (sys.executable, str(rec), str(self.opened_log))
        ) + " %s"
        args = [sys.executable, str(MVAULT), "serve"]
        if name is not None:
            args.append(name)
        args += ["--host=127.0.0.1", f"--port={self.port}"]
        self.proc = subprocess.Popen(
            args,
            cwd=str(self.workdir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
        self._wait_ready()

    def _wait_ready(self):
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"serve exited early with code {self.proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise AssertionError("serve did not start listening in time")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def opened_urls(self, wait=10):
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.opened_log.exists():
                lines = [l for l in self.opened_log.read_text(encoding="utf-8").splitlines() if l]
                if lines:
                    return lines
            time.sleep(0.1)
        return []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Client:
    """Minimal browser: cookie jar, optional redirect following."""

    def __init__(self, jar=None):
        self.jar = jar if jar is not None else http.cookiejar.CookieJar()
        proxy = urllib.request.ProxyHandler({})
        cookies = urllib.request.HTTPCookieProcessor(self.jar)
        self.raw = urllib.request.build_opener(proxy, cookies, NoRedirect())

    def request(self, url, data=None, follow=False, max_hops=5):
        status, headers, body = self._once(url, data)
        hops = 0
        while follow and status in (301, 302, 303, 307, 308) and hops < max_hops:
            url = urllib.parse.urljoin(url, headers.get("Location", ""))
            status, headers, body = self._once(url, None)
            hops += 1
        return status, headers, body, url

    def _once(self, url, data):
        req = urllib.request.Request(url, data=data)
        if data is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with self.raw.open(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace") if exc.fp else ""
            return exc.code, exc.headers, body


@pytest.fixture
def serve(workdir):
    servers = []

    def start(name=None):
        srv = Server(workdir, name)
        servers.append(srv)
        return srv

    yield start
    for srv in servers:
        srv.stop()


def get(srv, path, client=None, follow=False):
    client = client or Client()
    return client.request(srv.base + path, follow=follow)


def location_path(headers):
    loc = headers.get("Location")
    assert loc, "redirect without Location header"
    return urllib.parse.urlparse(loc).path


def assert_redirect(status, headers, path):
    assert status in (302, 303), status
    assert location_path(headers) == path, headers.get("Location")


def assert_no_traceback(body):
    assert "Traceback" not in body
    assert 'File "' not in body


# ---------------------------------------------------------------- landing page


def test_landing_page_has_vault_name_form(workdir, serve):
    srv = serve()
    status, headers, body, _ = get(srv, "/")
    assert status == 200
    assert "html" in headers.get("Content-Type", "").lower()
    low = body.lower()
    assert "<form" in low and "<input" in low
    assert re.search(r"""name\s*=\s*["']?catalog\b""", body), body


def test_post_landing_redirects_to_catalog(workdir, serve):
    write_vault(workdir, "bravo", v3_catalog())
    srv = serve()
    status, headers, _, _ = Client().request(srv.base + "/", data=b"catalog=bravo")
    assert_redirect(status, headers, "/catalog/bravo")


def test_post_landing_without_catalog_field_redirects_home(workdir, serve):
    srv = serve()
    status, headers, _, _ = Client().request(srv.base + "/", data=b"other=x")
    assert_redirect(status, headers, "/")


def test_serve_without_name_opens_landing_page(workdir, serve):
    srv = serve()
    urls = srv.opened_urls()
    assert urls, "browser was not opened"
    assert urllib.parse.urlparse(urls[0]).path in ("", "/"), urls
    assert str(srv.port) in urls[0]


def test_serve_with_name_opens_default_category(workdir, serve):
    write_vault(workdir, "alpha", v1_catalog())
    srv = serve("alpha")
    urls = srv.opened_urls()
    assert urls, "browser was not opened"
    assert urllib.parse.urlparse(urls[0]).path == "/catalog/alpha/entries", urls


# ---------------------------------------------------------------- default redirects


@pytest.mark.parametrize(
    "data,category",
    [(v1_catalog(), "entries"), (v2_catalog(), "episodes"), (v3_catalog(), "episodes")],
    ids=["v1", "v2", "v3"],
)
def test_catalog_redirects_to_default_category(workdir, serve, data, category):
    write_vault(workdir, "vlt", data)
    srv = serve()
    status, headers, _, _ = get(srv, "/catalog/vlt")
    assert_redirect(status, headers, f"/catalog/vlt/{category}")


@pytest.mark.parametrize(
    "data,bad,default",
    [
        (v1_catalog(), "episodes", "entries"),
        (v1_catalog(), "Entries", "entries"),
        (v2_catalog(), "entries", "episodes"),
        (v3_catalog(), "entries", "episodes"),
        (v3_catalog(), "Episodes", "episodes"),
        (v3_catalog(), "bogus", "episodes"),
    ],
    ids=["v1-episodes", "v1-case", "v2-entries", "v3-entries", "v3-case", "v3-bogus"],
)
def test_invalid_category_rejected(workdir, serve, data, bad, default):
    write_vault(workdir, "vlt", data)
    srv = serve()
    status, headers, body, _ = get(srv, f"/catalog/vlt/{bad}")
    assert status in (302, 303, 400, 404), status
    if status in (302, 303):
        assert location_path(headers) == f"/catalog/vlt/{default}"
    assert_no_traceback(body)


@pytest.mark.parametrize("path", ["/catalog/nope", "/catalog/nope/episodes",
                                  "/catalog/nope/entries", "/catalog/nope/episodes/x1"])
def test_missing_vault_redirects_home_with_indication(workdir, serve, path):
    srv = serve()
    client = Client()
    status, headers, body, _ = client.request(srv.base + path)
    assert status in (302, 303), status
    assert location_path(headers) == "/"
    status, _, body, url = client.request(srv.base + path, follow=True)
    assert status == 200
    assert urllib.parse.urlparse(url).path == "/"
    low = body.lower()
    assert "not found" in low or "not exist" in low or "no such" in low, body
    assert_no_traceback(body)


# ---------------------------------------------------------------- listings


def ordered(body, needles):
    idx = [body.find(n) for n in needles]
    assert all(i >= 0 for i in idx), list(zip(needles, idx))
    return idx == sorted(idx)


def test_v3_listing_order_titles_and_links(workdir, serve):
    write_vault(workdir, "bravo", v3_catalog())
    srv = serve()
    status, headers, body, _ = get(srv, "/catalog/bravo/episodes")
    assert status == 200
    assert "html" in headers.get("Content-Type", "").lower()
    assert ordered(body, ["Charlie Now", "Able Now", "Baker Now"])
    for old in ("Charlie Old", "Able Old", "Baker Old"):
        assert old not in body
    for eid in ("ep-c", "ep-a", "ep-b"):
        assert f"/catalog/bravo/episodes/{eid}" in body
    assert "Xray Now" not in body and "Yankee Now" not in body


@pytest.mark.parametrize("category,title,eid", [("streams", "Xray Now", "st-x"),
                                                ("clips", "Yankee Now", "cl-y")])
def test_v3_other_categories_listed(workdir, serve, category, title, eid):
    write_vault(workdir, "bravo", v3_catalog())
    srv = serve()
    status, _, body, _ = get(srv, f"/catalog/bravo/{category}")
    assert status == 200
    assert title in body
    assert f"/catalog/bravo/{category}/{eid}" in body
    assert "Charlie Now" not in body


def test_v1_listing_uses_numeric_epoch_order_without_migration(workdir, serve):
    data = v1_catalog()
    vault = write_vault(workdir, "alpha", data)
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/alpha/entries")
    assert status == 200
    assert ordered(body, ["Zulu Current", "Alpha Current"])
    assert "Old Zulu" not in body and "Old Alpha" not in body
    assert "/catalog/alpha/entries/zz-first" in body
    assert "/catalog/alpha/entries/aa-second" in body


def test_v2_listing_categories(workdir, serve):
    write_vault(workdir, "charlie", v2_catalog())
    srv = serve()
    for category, title, old, eid in [("episodes", "Ep Current", "Ep Old", "ep-two"),
                                      ("streams", "Stream Current", "Stream Old", "st-two"),
                                      ("clips", "Clip Current", "Clip Old", "cl-two")]:
        status, _, body, _ = get(srv, f"/catalog/charlie/{category}")
        assert status == 200, category
        assert title in body and old not in body
        assert f"/catalog/charlie/{category}/{eid}" in body


@pytest.mark.parametrize(
    "data,path,eid,title",
    [
        (v1_catalog(), "/catalog/vlt/entries/aa-second", "aa-second", "Alpha Current"),
        (v2_catalog(), "/catalog/vlt/streams/st-two", "st-two", "Stream Current"),
        (v3_catalog(), "/catalog/vlt/episodes/ep-a", "ep-a", "Able Now"),
    ],
    ids=["v1", "v2", "v3"],
)
def test_entry_route_returns_html(workdir, serve, data, path, eid, title):
    write_vault(workdir, "vlt", data)
    srv = serve()
    status, headers, body, _ = get(srv, path, follow=True)
    assert status == 200
    assert "html" in headers.get("Content-Type", "").lower()
    assert title in body


@pytest.mark.parametrize(
    "data,category,eid",
    [(v1_catalog(), "entries", "aa-second"),
     (v2_catalog(), "clips", "cl-two"),
     (v3_catalog(), "episodes", "ep-a")],
    ids=["v1", "v2", "v3"],
)
def test_downloaded_state_is_visible(workdir, serve, data, category, eid):
    vault = write_vault(workdir, "vlt", data)
    srv = serve()
    status, _, before, _ = get(srv, f"/catalog/vlt/{category}")
    assert status == 200
    # filename merely *contains* the entry id
    add_media(vault, f"2024-{eid}-best.mp4")
    status, _, after, _ = get(srv, f"/catalog/vlt/{category}")
    assert status == 200
    assert before != after, "downloaded state not reflected in listing"


def test_unrelated_media_does_not_mark_downloaded(workdir, serve):
    vault = write_vault(workdir, "vlt", v3_catalog())
    srv = serve()
    _, _, before, _ = get(srv, "/catalog/vlt/episodes")
    add_media(vault, "something-else.mp4")
    _, _, after, _ = get(srv, "/catalog/vlt/episodes")
    assert before == after


def test_v3_removed_entries_visually_distinct(workdir, serve):
    write_vault(workdir, "qqvaultaqq", v3_catalog(removed_mid=False))
    write_vault(workdir, "qqvaultbqq", v3_catalog(removed_mid=True))
    srv = serve()
    _, _, active, _ = get(srv, "/catalog/qqvaultaqq/episodes")
    _, _, gone, _ = get(srv, "/catalog/qqvaultbqq/episodes")
    assert "Able Now" in gone
    assert active.replace("qqvaultaqq", "VAULT") != gone.replace("qqvaultbqq", "VAULT")


# ---------------------------------------------------------------- recent vaults


def test_recent_vaults_persist_and_are_ordered(workdir, serve):
    write_vault(workdir, "alpha", v1_catalog())
    write_vault(workdir, "bravo", v3_catalog())
    write_vault(workdir, "charlie", v2_catalog())
    jar = http.cookiejar.CookieJar()
    srv = serve()
    client = Client(jar)
    for path in ("/catalog/alpha", "/catalog/bravo", "/catalog/charlie"):
        status, _, _, _ = client.request(srv.base + path, follow=True)
        assert status == 200, path
    srv.stop()

    # A later browser session from the same browser: session cookies are gone
    # and the server process has been restarted.
    jar.clear_session_cookies()
    srv2 = serve()
    client2 = Client(jar)
    status, _, body, _ = client2.request(srv2.base + "/")
    assert status == 200
    links = ["/catalog/charlie/episodes", "/catalog/bravo/episodes", "/catalog/alpha/entries"]
    assert ordered(body, links), body

    # Revisiting alpha moves it to the front.
    status, _, _, _ = client2.request(srv2.base + "/catalog/alpha/entries")
    assert status == 200
    _, _, body, _ = client2.request(srv2.base + "/")
    assert ordered(body, ["/catalog/alpha/entries", "/catalog/charlie/episodes",
                          "/catalog/bravo/episodes"]), body
