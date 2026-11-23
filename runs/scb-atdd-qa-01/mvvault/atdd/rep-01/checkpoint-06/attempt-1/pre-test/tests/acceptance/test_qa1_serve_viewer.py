"""QA round 1 regressions for the `serve` viewer.

Covers:
- `serve --host=0.0.0.0 --port=N` must open the browser at
  `http://0.0.0.0:N/` (the host given on the command line, not a substitute).
- Category listings present each entry as a list item (`<li>`) containing the
  entry's viewer link; downloaded / removed states are visible on that item.
- A missing vault redirects to exactly `/` (no query string); the
  vault-not-found indication still shows on the landing page.
"""

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

import pytest

from conftest import MVAULT
from test_serve import (
    Client,
    K1,
    K2,
    EA,
    EB,
    RECORDER,
    add_media,
    assert_no_traceback,
    free_port,
    v2_entry,
    write_vault,
)

STARTUP_TIMEOUT = 20


class HostServer:
    """Runs `serve` with an arbitrary --host value; connects via 127.0.0.1."""

    def __init__(self, workdir, host, name=None):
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
        env["NO_PROXY"] = "127.0.0.1,localhost,0.0.0.0"
        env["no_proxy"] = "127.0.0.1,localhost,0.0.0.0"
        env["HOME"] = str(home)
        env["BROWSER"] = " ".join(
            shlex.quote(p) for p in (sys.executable, str(rec), str(self.opened_log))
        ) + " %s"
        args = [sys.executable, str(MVAULT), "serve"]
        if name is not None:
            args.append(name)
        args += [f"--host={host}", f"--port={self.port}"]
        self.proc = subprocess.Popen(
            args,
            cwd=str(self.workdir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
        )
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


@pytest.fixture
def hserve(workdir):
    servers = []

    def start(host="127.0.0.1", name=None):
        srv = HostServer(workdir, host, name)
        servers.append(srv)
        return srv

    yield start
    for srv in servers:
        srv.stop()


# ---------------------------------------------------------------- custom addr


def test_serve_custom_host_opens_browser_with_that_host(workdir, hserve):
    srv = hserve(host="0.0.0.0")
    urls = srv.opened_urls()
    assert urls, "browser was not opened"
    expected = f"http://0.0.0.0:{srv.port}/"
    assert urls[0] == expected, f"Expected {expected!r}, observed {urls!r}"


# ---------------------------------------------------------------- list items


class LiCollector(HTMLParser):
    """Collects every <li> element as serialized markup (tags + text)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []  # list of buffers for open <li> elements
        self.items = []

    def _emit(self, s):
        for buf in self.stack:
            buf.append(s)

    def handle_starttag(self, tag, attrs):
        rendered = "<" + tag + "".join(f' {k}="{v or ""}"' for k, v in attrs) + ">"
        if tag == "li":
            self.stack.append([rendered])
        else:
            self._emit(rendered)

    def handle_startendtag(self, tag, attrs):
        self._emit("<" + tag + "".join(f' {k}="{v or ""}"' for k, v in attrs) + "/>")

    def handle_endtag(self, tag):
        if tag == "li" and self.stack:
            buf = self.stack.pop()
            buf.append("</li>")
            text = "".join(buf)
            self._emit(text)
            self.items.append(text)
        else:
            self._emit(f"</{tag}>")

    def handle_data(self, data):
        self._emit(data)

    def close(self):
        super().close()
        while self.stack:  # unclosed <li> (implicit end) still counts
            self.items.append("".join(self.stack.pop()))


def list_item(body, href):
    parser = LiCollector()
    parser.feed(body)
    parser.close()
    pat = re.compile(r'href="' + re.escape(href) + r'"')
    matches = [li for li in parser.items if pat.search(li)]
    # innermost item containing the link
    return min(matches, key=len) if matches else None


def normalized(li, eid, title):
    return li.replace(eid, "ID").replace(title, "TITLE")


def v1_entry(id, title):
    return {
        "id": id,
        "published": "2020-01-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": {EA: "Older " + title, EB: title},
        "description": {EA: "d"},
        "views": {EA: 1},
        "likes": {EA: 1},
        "preview": {EA: "p"},
    }


def v3_entry(id, title, removed=False):
    e = v2_entry(id, "Older " + title, title)
    e["removed"] = {K1: False, K2: True} if removed else {K1: False, K2: False}
    e["annotations"] = []
    return e


def test_v1_listing_downloaded_mark_on_list_item(workdir, hserve):
    vault = write_vault(workdir, "v1vault", {
        "version": 1,
        "source_id": "chan42",
        "entries": [v1_entry("v1-down", "Down Title"), v1_entry("v1-nope", "Nope Title")],
    })
    add_media(vault, "x-v1-down-720p.mp4")
    srv = hserve()
    status, _, body, _ = Client().request(srv.base + "/catalog/v1vault/entries")
    assert status == 200
    down = list_item(body, "/catalog/v1vault/entries/v1-down")
    nope = list_item(body, "/catalog/v1vault/entries/v1-nope")
    assert down is not None, "Missing list item for /catalog/v1vault/entries/v1-down"
    assert nope is not None, "Missing list item for /catalog/v1vault/entries/v1-nope"
    assert normalized(down, "v1-down", "Down Title") != normalized(nope, "v1-nope", "Nope Title")


def v3_catalog(entries):
    return {
        "version": 3,
        "source": "https://example.org/feed.json",
        "episodes": entries,
        "streams": [],
        "clips": [],
    }


def test_v3_listing_downloaded_mark_on_list_item(workdir, hserve):
    vault = write_vault(workdir, "v3vault", v3_catalog(
        [v3_entry("ep-down", "Down Ep"), v3_entry("ep-nope", "Nope Ep")]))
    add_media(vault, "2024-ep-down.mkv")
    srv = hserve()
    status, _, body, _ = Client().request(srv.base + "/catalog/v3vault/episodes")
    assert status == 200
    down = list_item(body, "/catalog/v3vault/episodes/ep-down")
    nope = list_item(body, "/catalog/v3vault/episodes/ep-nope")
    assert down is not None, "Missing list item for /catalog/v3vault/episodes/ep-down"
    assert nope is not None, "Missing list item for /catalog/v3vault/episodes/ep-nope"
    assert normalized(down, "ep-down", "Down Ep") != normalized(nope, "ep-nope", "Nope Ep")


def test_v3_listing_removed_mark_on_list_item(workdir, hserve):
    write_vault(workdir, "v3vault", v3_catalog(
        [v3_entry("ep-active", "Active Ep"), v3_entry("ep-gone", "Gone Ep", removed=True)]))
    srv = hserve()
    status, _, body, _ = Client().request(srv.base + "/catalog/v3vault/episodes")
    assert status == 200
    active = list_item(body, "/catalog/v3vault/episodes/ep-active")
    gone = list_item(body, "/catalog/v3vault/episodes/ep-gone")
    assert active is not None, "Missing list item for /catalog/v3vault/episodes/ep-active"
    assert gone is not None, "Missing list item for /catalog/v3vault/episodes/ep-gone"
    assert normalized(active, "ep-active", "Active Ep") != normalized(gone, "ep-gone", "Gone Ep")


# ---------------------------------------------------------------- missing vault


@pytest.mark.parametrize("path", ["/catalog/missing", "/catalog/missing/episodes",
                                  "/catalog/missing/entries/x1"])
def test_missing_vault_redirects_to_bare_root(workdir, hserve, path):
    srv = hserve()
    client = Client()
    status, headers, _, _ = client.request(srv.base + path)
    assert status in (302, 303), status
    target = urllib.parse.urljoin(srv.base + path, headers.get("Location", ""))
    assert target.rstrip("/") == srv.base, target
    status, _, body, url = client.request(srv.base + path, follow=True)
    assert status == 200
    assert url.rstrip("/") == srv.base, url
    low = body.lower()
    assert "not found" in low or "not exist" in low or "no such" in low, body
    assert_no_traceback(body)
