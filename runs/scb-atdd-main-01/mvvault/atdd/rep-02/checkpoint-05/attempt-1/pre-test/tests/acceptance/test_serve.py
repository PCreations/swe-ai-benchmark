"""Acceptance tests for the `serve` viewer and the viewer links in change reports."""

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

from conftest import MVAULT, make_entry, run_cli

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
URL = "http://example.invalid/feed.json"
START_TIMEOUT = 20
REQ_TIMEOUT = 10


# ---------------------------------------------------------------- vault fixtures


def v3_entry(ident, label, removed=False, **over):
    e = {"id": ident, "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
         "title": {T1: label}, "description": {T1: "D"}, "views": {T1: 1},
         "likes": {T1: 0}, "preview": {T1: "p0"}, "removed": {T1: removed},
         "annotations": []}
    e.update(over)
    return e


def v2_entry(ident, label, **over):
    e = {"id": ident, "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
         "title": {T1: label}, "description": {T1: "D"}, "views": {T1: 0},
         "likes": {T1: 0}, "preview": {T1: "p0"}}
    e.update(over)
    return e


def v1_entry(ident, label, **over):
    k = "1718444400"
    e = {"id": ident, "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
         "title": {k: label}, "description": {k: "D"}, "views": {k: 5},
         "likes": {k: None}, "preview": {k: "p0"}}
    e.update(over)
    return e


def V1():
    return {"version": 1, "source_id": "chan42", "entries": [
        v1_entry("vone", "Numeric Winner",
                 title={"999999999": "Lexical Loser", "1000000000": "Numeric Winner"}),
        v1_entry("vtwo", "Second Entry"),
    ]}


def V2():
    return {"version": 2, "source": URL,
            "episodes": [v2_entry("epz", "Zeta Episode"), v2_entry("epa", "Alpha Episode")],
            "streams": [v2_entry("stq", "Quiet Stream",
                                 title={T1: "Old Stream", T2: "Quiet Stream"})],
            "clips": [v2_entry("clq", "Clip Thing")]}


def V3():
    return {"version": 3, "source": URL,
            "episodes": [v3_entry("eb", "Bravo Ep"), v3_entry("ea", "Alpha Ep"),
                         v3_entry("ec", "Charlie Ep",
                                  title={T2: "Charlie Ep", T1: "Charlie Old"})],
            "streams": [v3_entry("s1", "Some Stream")],
            "clips": [v3_entry("c1", "Some Clip")]}


def write_vault(base, catalog, name="v"):
    d = Path(base) / name
    d.mkdir(exist_ok=True)
    (d / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return d


# ---------------------------------------------------------------- server helpers


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def server_env(record_file):
    env = dict(os.environ)
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy", "no_proxy"):
            env.pop(k)
    env.update({"NO_PROXY": "*", "no_proxy": "*", "LC_ALL": "C", "LANG": "C"})
    recorder = Path(__file__).resolve().parent / "browser_recorder.py"
    env["BROWSER"] = "%s %s %s %%s" % (shlex.quote(sys.executable), shlex.quote(str(recorder)),
                                       shlex.quote(str(record_file)))
    env.pop("DISPLAY", None)
    env.pop("WAYLAND_DISPLAY", None)
    return env


class Server:
    def __init__(self, cwd, extra_args=(), port=None, pass_port=True):
        self.port = port if port is not None else free_port()
        self.record = Path(cwd).parent / ("browser-%d.txt" % self.port)
        if self.record.exists():
            self.record.unlink()
        args = [sys.executable, str(MVAULT), "serve", *extra_args, "--host=127.0.0.1"]
        if pass_port:
            args.append("--port=%d" % self.port)
        self.proc = subprocess.Popen(args, cwd=str(cwd), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     env=server_env(self.record))
        deadline = time.monotonic() + START_TIMEOUT
        while True:
            if self.proc.poll() is not None:
                raise AssertionError("serve exited early with code %s" % self.proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    self.close()
                    raise AssertionError("serve did not start listening on %d" % self.port)
                time.sleep(0.1)
        self.base = "http://127.0.0.1:%d" % self.port

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def browser_urls(self, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.record.exists():
                text = self.record.read_text(encoding="utf-8").strip()
                if text:
                    return text.splitlines()
            time.sleep(0.1)
        return []


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Resp:
    def __init__(self, status, headers, body, url):
        self.status = status
        self.headers = headers
        self.body = body
        self.text = body.decode("utf-8", "replace")
        self.url = url

    @property
    def location_path(self):
        loc = self.headers.get("Location")
        assert loc, "redirect without Location header"
        return urllib.parse.unquote(urllib.parse.urlsplit(loc).path)


def request(server, path, method="GET", form=None, jar=None, follow=False):
    handlers = [urllib.request.ProxyHandler({})]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    if not follow:
        handlers.append(_NoRedirect())
    opener = urllib.request.build_opener(*handlers)
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("ascii")
    req = urllib.request.Request(server.base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with opener.open(req, timeout=REQ_TIMEOUT) as r:
            return Resp(r.status, r.headers, r.read(), r.geturl())
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp is not None else b""
        return Resp(e.code, e.headers, body, e.geturl())


def assert_redirect(resp, path):
    assert resp.status in (302, 303), (resp.status, resp.text[:300])
    assert resp.location_path == path, resp.headers.get("Location")


def hrefs(html):
    return [urllib.parse.unquote(urllib.parse.urlsplit(h).path)
            for h in re.findall(r"""href\s*=\s*["']([^"']*)["']""", html, re.I)]


def no_traceback(resp):
    assert "Traceback" not in resp.text
    assert resp.status != 500


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(*extra_args, **kw):
        s = Server(tmp_path, extra_args, **kw)
        servers.append(s)
        return s

    yield start
    for s in servers:
        s.close()


# ---------------------------------------------------------------- CLI / landing


def test_help_lists_serve(tmp_path):
    r = run_cli(["--help"], tmp_path)
    assert r.returncode == 0
    assert "serve" in r.stdout


def test_landing_page_has_vault_form(tmp_path, serve):
    s = serve()
    r = request(s, "/")
    assert r.status == 200
    assert "html" in r.headers.get("Content-Type", "").lower()
    assert re.search(r"<form", r.text, re.I)
    assert re.search(r"<input", r.text, re.I)


def test_serve_without_name_opens_landing(tmp_path, serve):
    s = serve()
    urls = s.browser_urls()
    assert urls, "no browser was opened"
    u = urllib.parse.urlsplit(urls[0])
    assert u.port == s.port
    assert u.path in ("", "/")


def test_serve_with_name_opens_default_category(tmp_path, serve):
    write_vault(tmp_path, V2())
    s = serve("v")
    urls = s.browser_urls()
    assert urls, "no browser was opened"
    u = urllib.parse.urlsplit(urls[0])
    assert u.port == s.port
    assert u.path == "/catalog/v/episodes"


def test_serve_with_name_v1_opens_entries(tmp_path, serve):
    write_vault(tmp_path, V1())
    s = serve("v")
    urls = s.browser_urls()
    assert urls, "no browser was opened"
    assert urllib.parse.urlsplit(urls[0]).path == "/catalog/v/entries"


def test_serve_default_port_8840(tmp_path, serve):
    s = serve(port=8840, pass_port=False)
    r = request(s, "/")
    assert r.status == 200


def test_post_landing_redirects_to_catalog(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    r = request(s, "/", method="POST", form={"catalog": "v"})
    assert_redirect(r, "/catalog/v")


def test_post_landing_without_catalog_field_redirects_home(tmp_path, serve):
    s = serve()
    r = request(s, "/", method="POST", form={"other": "x"})
    assert_redirect(r, "/")


# ---------------------------------------------------------------- default category


@pytest.mark.parametrize("factory,cat", [(V1, "entries"), (V2, "episodes"), (V3, "episodes")],
                         ids=["v1", "v2", "v3"])
def test_catalog_redirects_to_default_category(tmp_path, serve, factory, cat):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v")
    assert_redirect(r, "/catalog/v/" + cat)


def test_catalog_does_not_migrate_vault(tmp_path, serve):
    d = write_vault(tmp_path, V1())
    before = (d / "catalog.json").read_bytes()
    s = serve()
    assert request(s, "/catalog/v/entries").status == 200
    assert (d / "catalog.json").read_bytes() == before
    assert not (d / "catalog.bak").exists()


# ---------------------------------------------------------------- listings


def test_v3_listing_order_titles_and_links(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    r = request(s, "/catalog/v/episodes")
    assert r.status == 200, r.text[:300]
    t = r.text
    pos = [t.find(x) for x in ("Bravo Ep", "Alpha Ep", "Charlie Ep")]
    assert all(p >= 0 for p in pos), t
    assert pos == sorted(pos)
    assert "Charlie Old" not in t
    assert "Some Stream" not in t and "Some Clip" not in t
    links = hrefs(t)
    for ident in ("eb", "ea", "ec"):
        assert "/catalog/v/episodes/" + ident in links, links


@pytest.mark.parametrize("cat,title,absent", [
    ("streams", "Quiet Stream", "Old Stream"),
    ("clips", "Clip Thing", "Zeta Episode"),
    ("episodes", "Zeta Episode", "Clip Thing"),
])
def test_v2_listing_categories(tmp_path, serve, cat, title, absent):
    write_vault(tmp_path, V2())
    s = serve()
    r = request(s, "/catalog/v/" + cat)
    assert r.status == 200
    assert title in r.text
    assert absent not in r.text


def test_v2_listing_order(tmp_path, serve):
    write_vault(tmp_path, V2())
    s = serve()
    t = request(s, "/catalog/v/episodes").text
    assert 0 <= t.find("Zeta Episode") < t.find("Alpha Episode")
    assert "/catalog/v/episodes/epz" in hrefs(t)


def test_v1_listing_numeric_title_resolution(tmp_path, serve):
    write_vault(tmp_path, V1())
    s = serve()
    r = request(s, "/catalog/v/entries")
    assert r.status == 200
    assert "Numeric Winner" in r.text
    assert "Lexical Loser" not in r.text
    assert r.text.find("Numeric Winner") < r.text.find("Second Entry")
    links = hrefs(r.text)
    assert "/catalog/v/entries/vone" in links
    assert "/catalog/v/entries/vtwo" in links


@pytest.mark.parametrize("factory,cat,ident,title", [
    (V1, "entries", "vone", "Numeric Winner"),
    (V2, "streams", "stq", "Quiet Stream"),
    (V3, "episodes", "ea", "Alpha Ep"),
])
def test_entry_page(tmp_path, serve, factory, cat, ident, title):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v/%s/%s" % (cat, ident))
    assert r.status == 200
    assert "html" in r.headers.get("Content-Type", "").lower()
    assert title in r.text


@pytest.mark.parametrize("factory,cat,ident,fname", [
    (V3, "episodes", "ea", "ea.mp4"),
    (V2, "episodes", "epa", "prefix-epa-suffix.webm"),
    (V1, "entries", "vtwo", "vtwo.mkv"),
], ids=["v3", "v2", "v1"])
def test_downloaded_state_is_distinguishable(tmp_path, serve, factory, cat, ident, fname):
    d = write_vault(tmp_path, factory())
    s = serve()
    before = request(s, "/catalog/v/" + cat)
    assert before.status == 200
    (d / "media").mkdir()
    (d / "media" / fname).write_bytes(b"data")
    after = request(s, "/catalog/v/" + cat)
    assert after.status == 200
    assert before.text != after.text


def test_v3_removed_state_is_distinguishable(tmp_path, serve):
    d = write_vault(tmp_path, V3())
    s = serve()
    before = request(s, "/catalog/v/episodes")
    assert before.status == 200
    cat = V3()
    cat["episodes"][1]["removed"] = {T1: False, T2: True}
    write_vault(tmp_path, cat)
    after = request(s, "/catalog/v/episodes")
    assert after.status == 200
    assert "Alpha Ep" in after.text
    assert before.text != after.text


def test_v3_removed_uses_latest_value(tmp_path, serve):
    cat = V3()
    cat["episodes"][1]["removed"] = {T2: False, T1: True}  # latest is False: still active
    write_vault(tmp_path, cat)
    s = serve()
    reference = request(s, "/catalog/v/episodes").text
    write_vault(tmp_path, V3())
    plain = request(s, "/catalog/v/episodes").text
    assert reference == plain


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize("factory,bad,default", [
    (V1, "episodes", "entries"),
    (V2, "entries", "episodes"),
    (V3, "entries", "episodes"),
    (V3, "Episodes", "episodes"),
    (V2, "bogus", "episodes"),
])
def test_invalid_category(tmp_path, serve, factory, bad, default):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v/" + bad)
    no_traceback(r)
    if r.status in (302, 303):
        assert r.location_path == "/catalog/v/" + default
    else:
        assert r.status in (400, 404), r.status


@pytest.mark.parametrize("path", ["/catalog/nope", "/catalog/nope/episodes",
                                  "/catalog/nope/episodes/x1"])
def test_missing_vault_redirects_home_with_indication(tmp_path, serve, path):
    s = serve()
    r = request(s, path)
    no_traceback(r)
    assert_redirect(r, "/")
    jar = http.cookiejar.CookieJar()
    r = request(s, path, jar=jar, follow=True)
    assert r.status == 200
    assert urllib.parse.urlsplit(r.url).path == "/"
    low = r.text.lower()
    assert any(k in low for k in ("not found", "not exist", "no such", "unknown",
                                  "missing")), r.text


def test_invalid_catalog_json_no_500(tmp_path, serve):
    d = tmp_path / "broken"
    d.mkdir()
    (d / "catalog.json").write_text("{not json", encoding="utf-8")
    s = serve()
    for path in ("/catalog/broken", "/catalog/broken/episodes"):
        r = request(s, path)
        no_traceback(r)
        assert 200 <= r.status < 600


# ---------------------------------------------------------------- recent vaults


def test_recent_vaults_persist_and_order(tmp_path, serve):
    write_vault(tmp_path, V1(), name="old")
    write_vault(tmp_path, V3(), name="new")
    s = serve()
    jar = http.cookiejar.CookieJar()
    assert request(s, "/catalog/old", jar=jar, follow=True).status == 200
    assert request(s, "/catalog/new", jar=jar, follow=True).status == 200
    jar.clear_session_cookies()  # a later browser session
    r = request(s, "/", jar=jar)
    assert r.status == 200
    links = [h for h in hrefs(r.text) if h.startswith("/catalog/")]
    assert "/catalog/old/entries" in links, r.text
    assert "/catalog/new/episodes" in links, r.text
    assert links.index("/catalog/new/episodes") < links.index("/catalog/old/entries")

    assert request(s, "/catalog/old/entries", jar=jar).status == 200
    r = request(s, "/", jar=jar)
    links = [h for h in hrefs(r.text) if h.startswith("/catalog/")]
    assert links.index("/catalog/old/entries") < links.index("/catalog/new/episodes")


# ---------------------------------------------------------------- digest links


LINK = "http://127.0.0.1:8840/catalog/v/%s/%s"


def line_with(text, needle):
    hits = [l for l in text.splitlines() if needle in l]
    assert len(hits) == 1, (needle, text)
    return hits[0]


def test_digest_links_v3(tmp_path):
    cat = {"version": 3, "source": URL,
           "episodes": [v3_entry("e1", "Fresh Arrival"),
                        v3_entry("e2", "Renamed Now",
                                 title={T1: "Old Name", T2: "Renamed Now"}),
                        v3_entry("e3", "Gone Away", removed={T1: False, T2: True})],
           "streams": [v3_entry("s1", "Stream New")],
           "clips": [v3_entry("c1", "Clip Bump", views={T1: 1, T2: 2})]}
    write_vault(tmp_path, cat)
    r = run_cli(["digest", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    for title, c, ident in (("Fresh Arrival", "episodes", "e1"),
                            ("Renamed Now", "episodes", "e2"),
                            ("Gone Away", "episodes", "e3"),
                            ("Stream New", "streams", "s1"),
                            ("Clip Bump", "clips", "c1")):
        assert LINK % (c, ident) in line_with(r.stdout, title), r.stdout


def test_digest_links_v2(tmp_path):
    write_vault(tmp_path, V2())
    r = run_cli(["digest", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert LINK % ("streams", "stq") in line_with(r.stdout, "Quiet Stream")
    assert LINK % ("clips", "clq") in line_with(r.stdout, "Clip Thing")
    assert LINK % ("episodes", "epz") in line_with(r.stdout, "Zeta Episode")


def test_digest_links_v1(tmp_path):
    write_vault(tmp_path, V1())
    r = run_cli(["digest", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert LINK % ("entries", "vone") in line_with(r.stdout, "Numeric Winner")
    assert LINK % ("entries", "vtwo") in line_with(r.stdout, "Second Entry")


def test_digest_unchanged_entries_have_no_link(tmp_path):
    cat = {"version": 3, "source": URL,
           "episodes": [v3_entry("e5", "Quiet One", views={T1: 3, T2: 3})],
           "streams": [], "clips": []}
    write_vault(tmp_path, cat)
    r = run_cli(["digest", "v"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert "/catalog/v/episodes/e5" not in r.stdout


# ---------------------------------------------------------------- post-sync links


def test_sync_summary_links_v3(tmp_path, source):
    r = run_cli(["init", "v", source.url], tmp_path)
    assert r.returncode == 0, r.stderr
    source.set(episodes=[make_entry("ep1", title="First Ep")],
               streams=[make_entry("st1", title="First Stream")],
               clips=[make_entry("cl1", title="First Clip")])
    r = run_cli(["sync", "v", "--skip-download"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert LINK % ("episodes", "ep1") in line_with(r.stdout, "First Ep")
    assert LINK % ("streams", "st1") in line_with(r.stdout, "First Stream")
    assert LINK % ("clips", "cl1") in line_with(r.stdout, "First Clip")

    source.set(episodes=[make_entry("ep1", title="First Ep")],
               streams=[make_entry("st1", title="Renamed Stream")],
               clips=[])
    r = run_cli(["sync", "v", "--skip-download"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert LINK % ("streams", "st1") in line_with(r.stdout, "Renamed Stream")
    assert LINK % ("clips", "cl1") in line_with(r.stdout, "First Clip")
    assert "/catalog/v/episodes/ep1" not in r.stdout


def test_sync_summary_links_v2(tmp_path, source):
    cat = {"version": 2, "source": source.url,
           "episodes": [], "streams": [v2_entry("st9", "Legacy Stream")], "clips": []}
    write_vault(tmp_path, cat)
    source.set(streams=[make_entry("st9", title="Legacy Stream Renamed")],
               clips=[make_entry("cl9", title="New Clip")])
    r = run_cli(["sync", "v", "--skip-download"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert LINK % ("streams", "st9") in line_with(r.stdout, "Legacy Stream Renamed")
    assert LINK % ("clips", "cl9") in line_with(r.stdout, "New Clip")
