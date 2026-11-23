"""Acceptance tests for the `serve` viewer and viewer links in reports."""

import http.client
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import MVAULT, make_entry

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
T3 = "2024-03-01T00:00:00"
SRC = "https://media.example.com/channel/viewsrc"
LINK = "http://127.0.0.1:8840/catalog"

RECORDER = """
import sys
with open(sys.argv[1], "a", encoding="utf-8") as fh:
    fh.write(sys.argv[2] + "\\n")
"""


# ---------------------------------------------------------------- fixtures / helpers


def write_vault(root, name, catalog):
    d = Path(root) / name
    d.mkdir()
    (d / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return d


def v3_entry(id_, cur_title, **fields):
    e = {
        "id": id_,
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {T1: cur_title},
        "description": {T1: f"desc {id_}"},
        "views": {T1: 100},
        "likes": {T1: 10},
        "preview": {T1: f"hash-{id_}"},
        "removed": {T1: False},
        "annotations": [],
    }
    e.update(fields)
    return e


def legacy_entry(id_, cur_title, key=T1, **fields):
    e = {
        "id": id_,
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {key: cur_title},
        "description": {key: f"desc {id_}"},
        "views": {key: 100},
        "likes": {key: 10},
        "preview": {key: f"hash-{id_}"},
    }
    e.update(fields)
    return e


def v3_catalog(episodes=(), streams=(), clips=()):
    return {
        "version": 3,
        "source": SRC,
        "episodes": list(episodes),
        "streams": list(streams),
        "clips": list(clips),
    }


def v2_catalog(episodes=(), streams=(), clips=(), source=SRC):
    return {
        "version": 2,
        "source": source,
        "episodes": list(episodes),
        "streams": list(streams),
        "clips": list(clips),
    }


def v1_catalog(entries=()):
    return {"version": 1, "source_id": "chan7", "entries": list(entries)}


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CookieJar:
    """Minimal browser-like cookie store distinguishing session/persistent cookies."""

    def __init__(self):
        self.cookies = {}

    def header(self):
        return "; ".join(f"{k}={v}" for k, (v, _) in self.cookies.items())

    def update(self, set_cookies):
        for raw in set_cookies:
            parts = [p.strip() for p in raw.split(";")]
            if "=" not in parts[0]:
                continue
            name, value = parts[0].split("=", 1)
            attrs = {}
            for p in parts[1:]:
                k, _, v = p.partition("=")
                attrs[k.strip().lower()] = v.strip()
            if "max-age" in attrs:
                try:
                    if int(attrs["max-age"]) <= 0:
                        self.cookies.pop(name, None)
                        continue
                except ValueError:
                    pass
            persistent = "max-age" in attrs or "expires" in attrs
            self.cookies[name] = (value, persistent)

    def new_session(self):
        jar = CookieJar()
        jar.cookies = {k: v for k, v in self.cookies.items() if v[1]}
        return jar


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    @property
    def location(self):
        loc = self.headers.get("Location")
        if loc is None:
            return None
        parts = urlsplit(loc)
        return parts.path + (f"?{parts.query}" if parts.query else "")

    @property
    def location_path(self):
        loc = self.headers.get("Location")
        return None if loc is None else urlsplit(loc).path


class Viewer:
    def __init__(self, cwd, *args):
        self.cwd = Path(cwd)
        self.port = free_port()
        self.browser_log = self.cwd / ".browser-log.txt"
        recorder = self.cwd / ".recorder.py"
        recorder.write_text(RECORDER, encoding="utf-8")
        env = dict(os.environ)
        env["HOME"] = str(self.cwd / ".home")
        (self.cwd / ".home").mkdir(exist_ok=True)
        env["BROWSER"] = " ".join(
            shlex.quote(p) for p in (sys.executable, str(recorder), str(self.browser_log))
        ) + " %s"
        env["PYTHONUNBUFFERED"] = "1"
        self.log = open(self.cwd / ".serve-log.txt", "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(MVAULT), "serve", *args,
             "--host=127.0.0.1", f"--port={self.port}"],
            cwd=str(self.cwd),
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            env=env,
        )
        deadline = time.monotonic() + 20
        while True:
            if self.proc.poll() is not None:
                self.close()
                out = (self.cwd / ".serve-log.txt").read_text(errors="replace")
                pytest.fail(f"serve exited early with {self.proc.returncode}:\n{out}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    self.close()
                    pytest.fail("serve did not start listening within 20s")
                time.sleep(0.1)

    def request(self, method, path, body=None, headers=None, jar=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            h = dict(headers or {})
            if jar is not None and jar.cookies:
                h["Cookie"] = jar.header()
            conn.request(method, path, body=body, headers=h)
            resp = conn.getresponse()
            data = resp.read().decode("utf-8", "replace")
            if jar is not None:
                jar.update(resp.msg.get_all("Set-Cookie") or [])
            return Response(resp.status, resp.msg, data)
        finally:
            conn.close()

    def get(self, path, jar=None):
        return self.request("GET", path, jar=jar)

    def follow(self, path, jar=None, limit=5):
        r = self.get(path, jar=jar)
        for _ in range(limit):
            if r.status not in (301, 302, 303, 307, 308):
                break
            r = self.get(r.location, jar=jar)
        return r

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        self.log.close()


@pytest.fixture
def viewer(tmp_path):
    started = []

    def _start(*args):
        v = Viewer(tmp_path, *args)
        started.append(v)
        return v

    yield _start
    for v in started:
        v.close()


def assert_redirect(r, path):
    assert r.status in (302, 303), (r.status, r.body[:500])
    assert r.location_path == path, r.headers.get("Location")


def assert_clean(r):
    assert r.status != 500, r.body[:500]
    assert "Traceback" not in r.body


# ---------------------------------------------------------------- landing page


def test_landing_page_has_vault_form(viewer):
    v = viewer()
    r = v.get("/")
    assert r.status == 200
    assert "<form" in r.body.lower()
    assert "<input" in r.body.lower()
    assert "catalog" in r.body


def test_post_landing_redirects_to_catalog(viewer, tmp_path):
    write_vault(tmp_path, "myvault", v3_catalog())
    v = viewer()
    r = v.request(
        "POST", "/", body=urlencode({"catalog": "myvault"}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_redirect(r, "/catalog/myvault")


def test_post_landing_without_catalog_field_redirects_home(viewer):
    v = viewer()
    r = v.request(
        "POST", "/", body=urlencode({"other": "x"}),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_redirect(r, "/")


def test_post_landing_empty_body_redirects_home(viewer):
    v = viewer()
    r = v.request(
        "POST", "/", body="",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_redirect(r, "/")


# ---------------------------------------------------------------- default redirects


@pytest.mark.parametrize(
    "catalog,category",
    [
        (v1_catalog([legacy_entry("a1", "One", key="1704067200")]), "entries"),
        (v2_catalog([legacy_entry("e1", "One")]), "episodes"),
        (v3_catalog([v3_entry("e1", "One")]), "episodes"),
    ],
    ids=["v1", "v2", "v3"],
)
def test_catalog_redirects_to_default_category(viewer, tmp_path, catalog, category):
    d = write_vault(tmp_path, "vlt", catalog)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = v.get("/catalog/vlt")
    assert_redirect(r, f"/catalog/vlt/{category}")
    r = v.get(f"/catalog/vlt/{category}")
    assert r.status == 200
    # viewing never migrates the vault
    assert (d / "catalog.json").read_bytes() == before


def test_nonexistent_vault_redirects_home_with_indication(viewer):
    v = viewer()
    jar = CookieJar()
    for path in ("/catalog/ghostvault", "/catalog/ghostvault/episodes",
                 "/catalog/ghostvault/episodes/e1"):
        r = v.get(path, jar=jar)
        assert_redirect(r, "/")
    r = v.get("/catalog/ghostvault", jar=jar)
    home = v.get(r.location, jar=jar)
    assert home.status == 200
    assert re.search(r"not\s+(be\s+)?found|does\s*n[o']t\s+exist|no\s+such", home.body, re.I), \
        home.body


# ---------------------------------------------------------------- invalid categories


@pytest.mark.parametrize("bad", ["episodes", "streams", "Entries", "bogus"])
def test_invalid_category_v1(viewer, tmp_path, bad):
    write_vault(tmp_path, "old", v1_catalog([legacy_entry("a1", "One", key="1704067200")]))
    v = viewer()
    r = v.get(f"/catalog/old/{bad}")
    assert_clean(r)
    if r.status in (302, 303):
        assert r.location_path == "/catalog/old/entries"
    else:
        assert r.status in (400, 404), r.status


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("bad", ["entries", "Episodes", "CLIPS", "bogus"])
def test_invalid_category_v2_v3(viewer, tmp_path, version, bad):
    cat = v2_catalog([legacy_entry("e1", "One")]) if version == 2 else \
        v3_catalog([v3_entry("e1", "One")])
    write_vault(tmp_path, "vv", cat)
    v = viewer()
    r = v.get(f"/catalog/vv/{bad}")
    assert_clean(r)
    if r.status in (302, 303):
        assert r.location_path == "/catalog/vv/episodes"
    else:
        assert r.status in (400, 404), r.status


@pytest.mark.parametrize("version", [2, 3])
def test_all_v2_v3_categories_valid(viewer, tmp_path, version):
    cat = v2_catalog() if version == 2 else v3_catalog()
    write_vault(tmp_path, "vv", cat)
    v = viewer()
    for c in ("episodes", "streams", "clips"):
        r = v.get(f"/catalog/vv/{c}")
        assert r.status == 200, (c, r.status)


def test_broken_catalog_does_not_leak_traceback(viewer, tmp_path):
    d = tmp_path / "broken"
    d.mkdir()
    (d / "catalog.json").write_text("{not json", encoding="utf-8")
    v = viewer()
    for path in ("/catalog/broken", "/catalog/broken/episodes"):
        r = v.get(path)
        assert "Traceback" not in r.body
        assert 200 <= r.status < 600


# ---------------------------------------------------------------- listings


def test_v3_listing_order_titles_and_links(viewer, tmp_path):
    cat = v3_catalog(
        episodes=[
            v3_entry("ep-zulu", "x", title={T1: "Zulu Early", T3: "Zulu Current", T2: "Zulu Mid"}),
            v3_entry("ep-alpha", "Alpha Show"),
            v3_entry("ep-mike", "Mike Show"),
        ],
        streams=[v3_entry("st-1", "Stream Only Title")],
    )
    write_vault(tmp_path, "vv", cat)
    v = viewer()
    r = v.get("/catalog/vv/episodes")
    assert r.status == 200
    body = r.body
    assert "Zulu Current" in body
    assert "Zulu Early" not in body and "Zulu Mid" not in body
    assert "Stream Only Title" not in body
    # catalog.json order, not sorted
    assert body.index("Zulu Current") < body.index("Alpha Show") < body.index("Mike Show")
    for id_ in ("ep-zulu", "ep-alpha", "ep-mike"):
        assert f"/catalog/vv/episodes/{id_}" in body
    r = v.get("/catalog/vv/streams")
    assert r.status == 200
    assert "Stream Only Title" in r.body
    assert "/catalog/vv/streams/st-1" in r.body
    assert "Alpha Show" not in r.body


def test_v2_listing_lexicographic_title(viewer, tmp_path):
    cat = v2_catalog(
        clips=[
            legacy_entry("c1", "x", title={"2024-12-01T00:00:00": "Quebec Latest",
                                           "2024-02-01T00:00:00": "Quebec Earlier"}),
            legacy_entry("c2", "Romeo Clip"),
        ]
    )
    d = write_vault(tmp_path, "old2", cat)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = v.get("/catalog/old2/clips")
    assert r.status == 200
    assert "Quebec Latest" in r.body
    assert "Quebec Earlier" not in r.body
    assert r.body.index("Quebec Latest") < r.body.index("Romeo Clip")
    assert "/catalog/old2/clips/c1" in r.body
    assert "/catalog/old2/clips/c2" in r.body
    assert (d / "catalog.json").read_bytes() == before


def test_v1_listing_numeric_title(viewer, tmp_path):
    cat = v1_catalog([
        legacy_entry("a-num", "x", key="1704067200",
                     title={"999999999": "Sierra Stale", "1000000000": "Sierra Fresh"}),
        legacy_entry("a-two", "Tango Second", key="1704067200"),
    ])
    d = write_vault(tmp_path, "old1", cat)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = v.get("/catalog/old1/entries")
    assert r.status == 200
    assert "Sierra Fresh" in r.body
    assert "Sierra Stale" not in r.body
    assert r.body.index("Sierra Fresh") < r.body.index("Tango Second")
    assert "/catalog/old1/entries/a-num" in r.body
    assert "/catalog/old1/entries/a-two" in r.body
    assert (d / "catalog.json").read_bytes() == before


def test_entry_route_returns_html(viewer, tmp_path):
    write_vault(tmp_path, "vv", v3_catalog(
        episodes=[v3_entry("e1", "Echo One"), v3_entry("e2", "Echo Two")]))
    write_vault(tmp_path, "old1", v1_catalog([legacy_entry("a1", "Alpha Legacy",
                                                           key="1704067200")]))
    v = viewer()
    r = v.get("/catalog/vv/episodes/e2")
    assert r.status == 200
    assert "Echo Two" in r.body
    assert "html" in r.headers.get("Content-Type", "").lower()
    r = v.get("/catalog/old1/entries/a1")
    assert r.status == 200
    assert "Alpha Legacy" in r.body


@pytest.mark.parametrize("version", [1, 2, 3])
def test_downloaded_state_distinguishable(viewer, tmp_path, version):
    if version == 1:
        cat = v1_catalog([legacy_entry("vid42", "Downloaded Candidate", key="1704067200")])
        category = "entries"
    elif version == 2:
        cat = v2_catalog([legacy_entry("vid42", "Downloaded Candidate")])
        category = "episodes"
    else:
        cat = v3_catalog([v3_entry("vid42", "Downloaded Candidate")])
        category = "episodes"
    d = write_vault(tmp_path, "dl", cat)
    v = viewer()
    path = f"/catalog/dl/{category}"
    before = v.get(path)
    assert before.status == 200
    (d / "media").mkdir()
    (d / "media" / "unrelated-other.mp4").write_bytes(b"x")
    unrelated = v.get(path)
    assert unrelated.body == before.body
    (d / "media" / "show-vid42.mp4").write_bytes(b"x")
    after = v.get(path)
    assert after.status == 200
    assert "Downloaded Candidate" in after.body
    assert after.body != before.body


def test_v3_removed_entries_distinguishable(viewer, tmp_path):
    d = write_vault(tmp_path, "rm", v3_catalog(episodes=[v3_entry("e1", "Removal Candidate")]))
    v = viewer()
    before = v.get("/catalog/rm/episodes")
    assert before.status == 200
    cat = v3_catalog(episodes=[
        v3_entry("e1", "Removal Candidate", removed={T1: False, T2: True})])
    (d / "catalog.json").write_text(json.dumps(cat, indent=2) + "\n", encoding="utf-8")
    after = v.get("/catalog/rm/episodes")
    assert after.status == 200
    assert "Removal Candidate" in after.body
    assert after.body != before.body
    # restored (latest False) looks like active again
    cat = v3_catalog(episodes=[
        v3_entry("e1", "Removal Candidate", removed={T1: False, T2: True, T3: False})])
    (d / "catalog.json").write_text(json.dumps(cat, indent=2) + "\n", encoding="utf-8")
    restored = v.get("/catalog/rm/episodes")
    assert restored.body == before.body


# ---------------------------------------------------------------- recent vaults


def test_recent_vaults_persist_and_order(viewer, tmp_path):
    write_vault(tmp_path, "oldone", v1_catalog([legacy_entry("a1", "A", key="1704067200")]))
    write_vault(tmp_path, "newone", v3_catalog([v3_entry("e1", "E")]))
    v = viewer()
    jar = CookieJar()
    assert v.get("/", jar=jar).status == 200  # empty state is fine
    assert v.follow("/catalog/oldone", jar=jar).status == 200
    assert v.follow("/catalog/newone", jar=jar).status == 200

    later = jar.new_session()
    home = v.get("/", jar=later)
    assert home.status == 200
    body = home.body
    assert "/catalog/oldone/entries" in body, body
    assert "/catalog/newone/episodes" in body, body
    assert body.index("/catalog/newone/episodes") < body.index("/catalog/oldone/entries")

    # revisiting moves the vault to the front
    assert v.follow("/catalog/oldone", jar=later).status == 200
    home = v.get("/", jar=later.new_session())
    assert home.body.index("/catalog/oldone/entries") < home.body.index(
        "/catalog/newone/episodes")


# ---------------------------------------------------------------- serve <name>


def _browser_urls(v):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if v.browser_log.exists():
            lines = [l for l in v.browser_log.read_text().splitlines() if l.strip()]
            if lines:
                return lines
        time.sleep(0.1)
    return []


def test_serve_with_name_opens_default_category(viewer, tmp_path):
    write_vault(tmp_path, "old1", v1_catalog([legacy_entry("a1", "A", key="1704067200")]))
    v = viewer("old1")
    urls = _browser_urls(v)
    assert urls, "browser was not opened"
    path = urlsplit(urls[0]).path
    assert path in ("/catalog/old1/entries", "/catalog/old1"), urls
    assert v.get("/catalog/old1/entries").status == 200


def test_serve_without_name_opens_landing(viewer):
    v = viewer()
    urls = _browser_urls(v)
    assert urls, "browser was not opened"
    assert urlsplit(urls[0]).path in ("", "/"), urls


# ---------------------------------------------------------------- digest links


def _line(out, text):
    matches = [l for l in out.splitlines() if text in l]
    assert len(matches) == 1, f"{text!r} expected exactly once in:\n{out}"
    return matches[0]


def test_digest_v3_viewer_links(mv, tmp_path):
    cat = v3_catalog(
        episodes=[v3_entry("e-add", "Alpha Arrival"),
                  v3_entry("e-upd", "Bravo Busy", views={T1: 1, T2: 5})],
        streams=[v3_entry("s-rem", "Charlie Gone", removed={T1: False, T2: True})],
        clips=[v3_entry("c-back", "Delta Back", removed={T1: False, T2: True, T3: False})],
    )
    write_vault(tmp_path, "vv", cat)
    r = mv("digest", "vv")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/vv/episodes/e-add" in _line(r.stdout, "Alpha Arrival")
    assert f"{LINK}/vv/episodes/e-upd" in _line(r.stdout, "Bravo Busy")
    assert f"{LINK}/vv/streams/s-rem" in _line(r.stdout, "Charlie Gone")
    assert f"{LINK}/vv/clips/c-back" in _line(r.stdout, "Delta Back")


def test_digest_v2_viewer_links(mv, tmp_path):
    cat = v2_catalog(
        streams=[legacy_entry("s1", "Echo Stream")],
        clips=[legacy_entry("c1", "Foxtrot Clip", likes={T1: 1, T2: 2})],
    )
    write_vault(tmp_path, "old2", cat)
    r = mv("digest", "old2")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/old2/streams/s1" in _line(r.stdout, "Echo Stream")
    assert f"{LINK}/old2/clips/c1" in _line(r.stdout, "Foxtrot Clip")


def test_digest_v1_viewer_links(mv, tmp_path):
    cat = v1_catalog([
        legacy_entry("a1", "Golf Legacy", key="1704067200"),
        legacy_entry("a2", "x", key="1704067200",
                     title={"999999999": "Hotel Old", "1000000000": "Hotel New"}),
    ])
    write_vault(tmp_path, "old1", cat)
    r = mv("digest", "old1")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/old1/entries/a1" in _line(r.stdout, "Golf Legacy")
    assert f"{LINK}/old1/entries/a2" in _line(r.stdout, "Hotel New")


def test_digest_unchanged_entries_have_no_link(mv, tmp_path):
    cat = v3_catalog(episodes=[v3_entry("e-same", "India Same", views={T1: 1, T2: 1}),
                               v3_entry("e-new", "Juliet New")])
    write_vault(tmp_path, "vv", cat)
    r = mv("digest", "vv")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/vv/episodes/e-new" in r.stdout
    assert "e-same" not in r.stdout


# ---------------------------------------------------------------- post-sync links


def test_post_sync_summary_links_v3(mv, source):
    assert mv("init", "vv", source.url).returncode == 0
    source.set_payload(
        episodes=[make_entry("ep1", title="Kilo Episode"),
                  make_entry("ep2", title="Lima Episode")],
        streams=[make_entry("st1", title="Mike Stream")],
        clips=[make_entry("cl1", title="November Clip")],
    )
    r = mv("sync", "vv", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/vv/episodes/ep1" in _line(r.stdout, "Kilo Episode")
    assert f"{LINK}/vv/episodes/ep2" in _line(r.stdout, "Lima Episode")
    assert f"{LINK}/vv/streams/st1" in _line(r.stdout, "Mike Stream")
    assert f"{LINK}/vv/clips/cl1" in _line(r.stdout, "November Clip")

    # second sync: update one, remove one, keep others unchanged
    source.set_payload(
        episodes=[make_entry("ep1", title="Kilo Renamed")],
        streams=[make_entry("st1", title="Mike Stream")],
        clips=[make_entry("cl1", title="November Clip")],
    )
    r = mv("sync", "vv", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/vv/episodes/ep1" in _line(r.stdout, "Kilo Renamed")
    assert f"{LINK}/vv/episodes/ep2" in _line(r.stdout, "Lima Episode")
    assert "/vv/streams/st1" not in r.stdout
    assert "/vv/clips/cl1" not in r.stdout


def test_post_sync_summary_links_v2(mv, tmp_path, source):
    cat = v2_catalog(
        source=source.url,
        streams=[legacy_entry("st9", "Oscar Stream", published="2024-01-01T10:00:00")],
    )
    write_vault(tmp_path, "old2", cat)
    source.set_payload(
        streams=[make_entry("st9", title="Oscar Renamed")],
        clips=[make_entry("cl9", title="Papa Clip")],
    )
    r = mv("sync", "old2", "--skip-download")
    assert r.returncode == 0, r.stderr
    assert f"{LINK}/old2/streams/st9" in _line(r.stdout, "Oscar Renamed")
    assert f"{LINK}/old2/clips/cl9" in _line(r.stdout, "Papa Clip")
