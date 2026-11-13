"""Acceptance tests for the `serve` command (local browser viewer)."""

import http.client
import http.cookiejar
import json
import os
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import MVAULT

T1 = "2024-06-01T10:00:00"
T2 = "2024-06-02T10:00:00"
T3 = "2024-06-03T10:00:00"
SRC = "https://src.example.org/feed/xyz"
START_TIMEOUT = 20
REQ_TIMEOUT = 10


# ---------------------------------------------------------------- catalog helpers


def v3_entry(id_, title=None, removed=None, **fields):
    e = {
        "id": id_,
        "published": "2024-05-01T00:00:00",
        "width": 1920,
        "height": 1080,
        "title": title if title is not None else {T1: "Title " + id_},
        "description": {T1: "Desc " + id_},
        "views": {T1: 100},
        "likes": {T1: 10},
        "preview": {T1: "hash-" + id_},
        "removed": removed if removed is not None else {T1: False},
        "annotations": [],
    }
    e.update(fields)
    return e


def v2_entry(id_, title=None, **fields):
    e = v3_entry(id_, title, **fields)
    del e["removed"]
    del e["annotations"]
    return e


def v1_entry(id_, title=None):
    ts = "1700000000"
    return {
        "id": id_,
        "published": "2024-05-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": title if title is not None else {ts: "Title " + id_},
        "description": {ts: "Desc " + id_},
        "views": {ts: 100},
        "likes": {ts: 10},
        "preview": {ts: "hash-" + id_},
    }


def v3(episodes=(), streams=(), clips=()):
    return {"version": 3, "source": SRC, "episodes": list(episodes),
            "streams": list(streams), "clips": list(clips)}


def v2(episodes=(), streams=(), clips=()):
    return {"version": 2, "source": SRC, "episodes": list(episodes),
            "streams": list(streams), "clips": list(clips)}


def v1(entries=()):
    return {"version": 1, "source_id": "chan", "entries": list(entries)}


def write(root, cat, name="v"):
    vault = root / name
    vault.mkdir(exist_ok=True)
    (vault / "catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
    return vault


def snapshot(vault):
    return {str(p.relative_to(vault)): p.read_bytes() for p in vault.rglob("*") if p.is_file()}


# ---------------------------------------------------------------- server harness


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, cwd, tmp_path, *args, with_port=True):
        self.port = free_port()
        self.record = tmp_path / "browser-opened.txt"
        recorder = tmp_path / "browser_recorder.py"
        recorder.write_text(
            "#!%s\nimport sys\nwith open(%r, 'a', encoding='utf-8') as fh:\n"
            "    fh.write(' '.join(sys.argv[1:]) + '\\n')\n" % (sys.executable, str(self.record)),
            encoding="utf-8")
        recorder.chmod(recorder.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        env = dict(os.environ)
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy",
                  "ALL_PROXY", "all_proxy"):
            env.pop(k, None)
        env["NO_PROXY"] = env["no_proxy"] = "*"
        env["BROWSER"] = str(recorder)
        env.pop("DISPLAY", None)
        env.pop("WAYLAND_DISPLAY", None)
        cmd = [sys.executable, str(MVAULT), "serve", *args]
        if with_port:
            cmd.append("--port=%d" % self.port)
        self.proc = subprocess.Popen(cmd, cwd=str(cwd), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     env=env)
        self.base = "http://127.0.0.1:%d" % self.port
        self._wait_ready()

    def _wait_ready(self):
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError("serve exited early with code %s" % self.proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise AssertionError("serve did not start listening within %ss" % START_TIMEOUT)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def raw(self, method, path, body=None, headers=None):
        """Single request without following redirects. Returns (status, headers, text)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=REQ_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, resp, data.decode("utf-8", "replace")
        finally:
            conn.close()

    def get(self, path):
        return self.raw("GET", path)

    def browser(self):
        return Browser(self)

    def opened_urls(self, wait=START_TIMEOUT):
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.record.exists():
                text = self.record.read_text(encoding="utf-8").strip()
                if text:
                    return text.splitlines()
            time.sleep(0.1)
        return []


class Browser:
    """Cookie-keeping client that follows redirects."""

    def __init__(self, server):
        self.server = server
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar))

    def open(self, path, data=None):
        url = self.server.base + path
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            with self.opener.open(url, data=body, timeout=REQ_TIMEOUT) as resp:
                return resp.status, resp.geturl(), resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            return exc.code, exc.geturl(), text

    def new_session(self):
        # Simulate closing and reopening the browser: session cookies are dropped,
        # persistent cookies survive.
        self.jar.clear_session_cookies()


@pytest.fixture
def serve(tmp_path):
    servers = []
    work = tmp_path / "work"
    work.mkdir()

    def start(*args, with_port=True):
        s = Server(work, tmp_path, *args, with_port=with_port)
        servers.append(s)
        return s

    start.root = work
    try:
        yield start
    finally:
        for s in servers:
            s.stop()


def location_path(resp):
    loc = resp.getheader("Location")
    assert loc, "redirect without Location header"
    return urllib.parse.urlparse(loc).path


def assert_redirect(status, resp, path):
    assert status in (302, 303), status
    assert location_path(resp) == path, resp.getheader("Location")


def assert_html(resp, status=200, got=None):
    if got is not None:
        assert got == status
    ctype = resp.getheader("Content-Type") or ""
    assert "text/html" in ctype.lower(), ctype


def no_traceback(text):
    assert "Traceback" not in text
    assert 'File "' not in text


# ---------------------------------------------------------------- startup


def test_serve_without_name_opens_landing(serve):
    s = serve()
    urls = s.opened_urls()
    assert urls, "serve did not open a browser"
    parsed = urllib.parse.urlparse(urls[0])
    assert parsed.scheme == "http"
    assert parsed.port == s.port
    assert parsed.path in ("", "/")


def test_serve_with_name_opens_default_category_v3(serve):
    write(serve.root, v3(episodes=[v3_entry("e1")]), name="show")
    s = serve("show")
    urls = s.opened_urls()
    assert urls, "serve did not open a browser"
    assert urllib.parse.urlparse(urls[0]).path == "/catalog/show/episodes"


def test_serve_with_name_opens_default_category_v1(serve):
    write(serve.root, v1([v1_entry("e1")]), name="oldshow")
    s = serve("oldshow")
    urls = s.opened_urls()
    assert urls, "serve did not open a browser"
    assert urllib.parse.urlparse(urls[0]).path == "/catalog/oldshow/entries"


def test_serve_host_option(serve):
    s = serve("--host=127.0.0.1")
    status, resp, text = s.get("/")
    assert status == 200


def test_serve_does_not_modify_legacy_vaults(serve):
    v1dir = write(serve.root, v1([v1_entry("a1")]), name="one")
    v2dir = write(serve.root, v2(episodes=[v2_entry("b1")]), name="two")
    before1, before2 = snapshot(v1dir), snapshot(v2dir)
    s = serve()
    for path in ("/catalog/one", "/catalog/one/entries", "/catalog/one/entries/a1",
                 "/catalog/two", "/catalog/two/episodes", "/catalog/two/episodes/b1"):
        s.get(path)
    assert snapshot(v1dir) == before1
    assert snapshot(v2dir) == before2


# ---------------------------------------------------------------- landing page


def test_landing_page_has_vault_form(serve):
    s = serve()
    status, resp, text = s.get("/")
    assert_html(resp, 200, status)
    low = text.lower()
    assert "<form" in low
    assert "<input" in low
    assert "catalog" in low


def test_post_landing_redirects_to_catalog(serve):
    s = serve()
    status, resp, _ = s.raw("POST", "/", body="catalog=myvault",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_redirect(status, resp, "/catalog/myvault")


def test_post_landing_without_catalog_redirects_home(serve):
    s = serve()
    status, resp, _ = s.raw("POST", "/", body="other=1",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_redirect(status, resp, "/")
    status, resp, _ = s.raw("POST", "/", body="",
                            headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_redirect(status, resp, "/")


def test_form_submission_reaches_listing(serve):
    write(serve.root, v3(episodes=[v3_entry("e1", title={T1: "Form Reached"})]), name="fv")
    s = serve()
    b = s.browser()
    status, url, text = b.open("/", data={"catalog": "fv"})
    assert status == 200
    assert urllib.parse.urlparse(url).path == "/catalog/fv/episodes"
    assert "Form Reached" in text


# ---------------------------------------------------------------- recent vaults


def test_recent_vaults_order_and_links(serve):
    write(serve.root, v3(episodes=[v3_entry("e1")]), name="alpha")
    write(serve.root, v1([v1_entry("x1")]), name="bravo")
    write(serve.root, v2(episodes=[v2_entry("y1")]), name="charlie")
    s = serve()
    b = s.browser()
    for name in ("alpha", "bravo", "charlie"):
        status, _, _ = b.open("/catalog/" + name)
        assert status == 200
    status, _, home = b.open("/")
    assert status == 200
    ia = home.find("/catalog/alpha/episodes")
    ib = home.find("/catalog/bravo/entries")
    ic = home.find("/catalog/charlie/episodes")
    assert ia >= 0 and ib >= 0 and ic >= 0, home
    assert ic < ib < ia


def test_recent_vaults_revisit_moves_to_front(serve):
    write(serve.root, v3(), name="alpha")
    write(serve.root, v3(), name="bravo")
    s = serve()
    b = s.browser()
    b.open("/catalog/alpha")
    b.open("/catalog/bravo")
    b.open("/catalog/alpha/episodes")
    _, _, home = b.open("/")
    ia = home.find("/catalog/alpha/episodes")
    ib = home.find("/catalog/bravo/episodes")
    assert ia >= 0 and ib >= 0, home
    assert ia < ib


def test_recent_vaults_persist_across_browser_sessions(serve):
    write(serve.root, v3(), name="persisted")
    s = serve()
    b = s.browser()
    status, _, _ = b.open("/catalog/persisted")
    assert status == 200
    b.new_session()
    _, _, home = b.open("/")
    assert "/catalog/persisted/episodes" in home


# ---------------------------------------------------------------- catalog redirects


@pytest.mark.parametrize("cat,expected", [
    (v1([v1_entry("a")]), "entries"),
    (v2(episodes=[v2_entry("a")]), "episodes"),
    (v3(episodes=[v3_entry("a")]), "episodes"),
])
def test_catalog_redirects_to_default_category(serve, cat, expected):
    write(serve.root, cat, name="dv")
    s = serve()
    status, resp, _ = s.get("/catalog/dv")
    assert_redirect(status, resp, "/catalog/dv/" + expected)


@pytest.mark.parametrize("cat,bad,default", [
    (v1([v1_entry("a")]), "episodes", "entries"),
    (v1([v1_entry("a")]), "Entries", "entries"),
    (v2(episodes=[v2_entry("a")]), "entries", "episodes"),
    (v3(episodes=[v3_entry("a")]), "entries", "episodes"),
    (v3(episodes=[v3_entry("a")]), "Episodes", "episodes"),
    (v3(episodes=[v3_entry("a")]), "bogus", "episodes"),
])
def test_invalid_category(serve, cat, bad, default):
    write(serve.root, cat, name="iv")
    s = serve()
    status, resp, text = s.get("/catalog/iv/" + bad)
    no_traceback(text)
    if status in (302, 303):
        assert location_path(resp) == "/catalog/iv/" + default
    else:
        assert status in (400, 404), status


@pytest.mark.parametrize("path", [
    "/catalog/nosuchvault",
    "/catalog/nosuchvault/episodes",
    "/catalog/nosuchvault/episodes/e1",
])
def test_missing_vault_redirects_home_with_indication(serve, path):
    s = serve()
    status, resp, text = s.get(path)
    no_traceback(text)
    assert_redirect(status, resp, "/")
    b = s.browser()
    status, url, home = b.open(path)
    assert status == 200
    assert urllib.parse.urlparse(url).path == "/"
    assert "not found" in home.lower() or "not exist" in home.lower() or \
        "no such" in home.lower(), home


def test_broken_vault_no_traceback(serve):
    vault = serve.root / "broken"
    vault.mkdir()
    (vault / "catalog.json").write_text("{not json", encoding="utf-8")
    s = serve()
    for path in ("/catalog/broken", "/catalog/broken/episodes"):
        status, resp, text = s.get(path)
        assert 200 <= status < 600
        no_traceback(text)


def test_unknown_path_well_formed(serve):
    s = serve()
    status, resp, text = s.get("/definitely/not/a/route")
    assert status != 500 and 200 <= status < 600
    no_traceback(text)


# ---------------------------------------------------------------- listings


def test_listing_v3_order_titles_and_links(serve):
    write(serve.root, v3(episodes=[
        v3_entry("zz9", title={T1: "Zulu Show"}),
        v3_entry("aa1", title={T3: "Alpha Newest", T1: "Alpha Oldest", T2: "Alpha Middle"}),
        v3_entry("mm5", title={T1: "Mike Show"}),
    ], streams=[v3_entry("st1", title={T1: "Stream Only"})]), name="lv")
    s = serve()
    status, resp, text = s.get("/catalog/lv/episodes")
    assert_html(resp, 200, status)
    iz, ia, im = text.find("Zulu Show"), text.find("Alpha Newest"), text.find("Mike Show")
    assert iz >= 0 and ia >= 0 and im >= 0, text
    assert iz < ia < im
    assert "Alpha Oldest" not in text and "Alpha Middle" not in text
    assert "Stream Only" not in text
    for id_ in ("zz9", "aa1", "mm5"):
        assert "/catalog/lv/episodes/" + id_ in text


def test_listing_v2_categories(serve):
    write(serve.root, v2(
        episodes=[v2_entry("e1", title={T1: "Ep Two"})],
        streams=[v2_entry("s1", title={T1: "Old Stream", T2: "Live Two"})],
        clips=[v2_entry("c1", title={T1: "Clip Two"})]), name="lv2")
    s = serve()
    status, resp, text = s.get("/catalog/lv2/streams")
    assert_html(resp, 200, status)
    assert "Live Two" in text and "Old Stream" not in text
    assert "Ep Two" not in text and "Clip Two" not in text
    assert "/catalog/lv2/streams/s1" in text
    status, resp, text = s.get("/catalog/lv2/clips")
    assert status == 200 and "Clip Two" in text
    assert "/catalog/lv2/clips/c1" in text


def test_listing_v1_entries_numeric_title(serve):
    write(serve.root, v1([
        v1_entry("n2", title={"1700000000": "Second Entry"}),
        v1_entry("n1", title={"999999999": "Older Epoch", "1000000000": "Newer Epoch"}),
    ]), name="lv1")
    s = serve()
    status, resp, text = s.get("/catalog/lv1/entries")
    assert_html(resp, 200, status)
    assert "Newer Epoch" in text and "Older Epoch" not in text
    assert text.find("Second Entry") < text.find("Newer Epoch")
    assert "/catalog/lv1/entries/n1" in text
    assert "/catalog/lv1/entries/n2" in text


def test_listing_empty_category(serve):
    write(serve.root, v3(), name="empty")
    s = serve()
    status, resp, text = s.get("/catalog/empty/clips")
    assert_html(resp, 200, status)
    no_traceback(text)


@pytest.mark.parametrize("cat,category", [
    (v3(episodes=[v3_entry("ent-x", title={T1: "Entry Page Title"})]), "episodes"),
    (v2(clips=[v2_entry("ent-x", title={T1: "Entry Page Title"})]), "clips"),
    (v1([v1_entry("ent-x", title={"1700000000": "Entry Page Title"})]), "entries"),
])
def test_entry_page(serve, cat, category):
    write(serve.root, cat, name="ev")
    s = serve()
    status, resp, text = s.get("/catalog/ev/%s/ent-x" % category)
    assert_html(resp, 200, status)
    assert "Entry Page Title" in text


def _listing(s, path):
    status, resp, text = s.get(path)
    assert status == 200
    return text


def _norm(text, name):
    return text.replace(name, "VAULTNAME")


@pytest.mark.parametrize("version", [1, 3])
def test_listing_downloaded_state_distinguishable(serve, version):
    if version == 1:
        cat = v1([v1_entry("ep-alpha", title={"1700000000": "Same Title"}),
                  v1_entry("ep-bravo", title={"1700000000": "Same Title"})])
        category = "entries"
    else:
        cat = v3(episodes=[v3_entry("ep-alpha", title={T1: "Same Title"}),
                           v3_entry("ep-bravo", title={T1: "Same Title"})])
        category = "episodes"
    files = {"dlnone": None, "dlalfa": "x-ep-alpha-hd.mp4", "dlbrav": "ep-bravo.webm"}
    for name, fname in files.items():
        vault = write(serve.root, cat, name=name)
        (vault / "media").mkdir()
        if fname:
            # the media filename only needs to contain the entry id
            (vault / "media" / fname).write_bytes(b"data")
    s = serve()
    pages = {n: _norm(_listing(s, "/catalog/%s/%s" % (n, category)), n) for n in files}
    assert pages["dlnone"] != pages["dlalfa"]
    assert pages["dlnone"] != pages["dlbrav"]
    assert pages["dlalfa"] != pages["dlbrav"]


def test_listing_v2_downloaded_state_distinguishable(serve):
    cat = v2(clips=[v2_entry("cl-one", title={T1: "Same"}),
                    v2_entry("cl-two", title={T1: "Same"})])
    write(serve.root, cat, name="dlaaa")
    vault = write(serve.root, cat, name="dlbbb")
    (vault / "media").mkdir()
    (vault / "media" / "cl-two.mp4").write_bytes(b"data")
    s = serve()
    before = _norm(_listing(s, "/catalog/dlaaa/clips"), "dlaaa")
    after = _norm(_listing(s, "/catalog/dlbbb/clips"), "dlbbb")
    assert before != after


def test_listing_v3_removed_distinguishable(serve):
    write(serve.root, v3(episodes=[
        v3_entry("rm-alpha", title={T1: "Same Title"}, removed={T1: False, T2: True}),
        v3_entry("rm-bravo", title={T1: "Same Title"}, removed={T1: True, T2: False}),
    ]), name="rmaaa")
    # same keys with latest values swapped (dict key order also reversed)
    write(serve.root, v3(episodes=[
        v3_entry("rm-alpha", title={T1: "Same Title"}, removed={T2: False, T1: True}),
        v3_entry("rm-bravo", title={T1: "Same Title"}, removed={T2: True, T1: False}),
    ]), name="rmbbb")
    s = serve()
    first = _norm(_listing(s, "/catalog/rmaaa/episodes"), "rmaaa")
    second = _norm(_listing(s, "/catalog/rmbbb/episodes"), "rmbbb")
    assert first != second
