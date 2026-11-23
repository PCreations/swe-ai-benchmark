"""QA round 1 regressions for the `serve` viewer.

1. `serve --host=<host>` must open the browser at the overridden bind host
   (QA observed 127.0.0.1 being used when --host=0.0.0.0 was given).
2. A non-existent vault on a /catalog route must redirect to `/` itself
   (no query string such as `?notfound=...`); the landing page must still
   show a vault-not-found indication.
"""

import http.client
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from conftest import MVAULT

RECORDER = """
import sys
with open(sys.argv[1], "a", encoding="utf-8") as fh:
    fh.write(sys.argv[2] + "\\n")
"""


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, cwd, host, args=()):
        self.cwd = Path(cwd)
        self.port = free_port()
        self.browser_log = self.cwd / ".browser-log.txt"
        recorder = self.cwd / ".recorder.py"
        recorder.write_text(RECORDER, encoding="utf-8")
        home = self.cwd / ".home"
        home.mkdir(exist_ok=True)
        env = dict(os.environ)
        env["HOME"] = str(home)
        env["BROWSER"] = " ".join(
            shlex.quote(p) for p in (sys.executable, str(recorder), str(self.browser_log))
        ) + " %s"
        env["PYTHONUNBUFFERED"] = "1"
        self.log = open(self.cwd / ".serve-log.txt", "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(MVAULT), "serve", *args,
             f"--host={host}", f"--port={self.port}"],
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

    def browser_urls(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.browser_log.exists():
                lines = [l.strip() for l in
                         self.browser_log.read_text(encoding="utf-8").splitlines() if l.strip()]
                if lines:
                    return lines
            time.sleep(0.1)
        return []

    def get(self, path, cookies=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            headers = {}
            if cookies:
                headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", "replace")
            if cookies is not None:
                for raw in resp.msg.get_all("Set-Cookie") or []:
                    first = raw.split(";", 1)[0]
                    if "=" in first:
                        k, v = first.split("=", 1)
                        cookies[k.strip()] = v.strip()
            return resp.status, resp.msg, body
        finally:
            conn.close()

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
def server(tmp_path):
    started = []

    def _start(host="127.0.0.1", *args):
        s = Server(tmp_path, host, args)
        started.append(s)
        return s

    yield _start
    for s in started:
        s.close()


def test_serve_custom_host_opens_browser_on_that_host(server):
    s = server("0.0.0.0")
    urls = s.browser_urls()
    assert urls, "browser was not opened"
    assert urls[0] == f"http://0.0.0.0:{s.port}/", urls


@pytest.mark.parametrize(
    "path",
    ["/catalog/missing", "/catalog/missing/episodes", "/catalog/missing/episodes/e1"],
)
def test_missing_vault_redirects_to_plain_root(server, path):
    s = server()
    cookies = {}
    status, headers, body = s.get(path, cookies=cookies)
    assert status in (302, 303), (status, body[:500])
    loc = headers.get("Location")
    assert loc is not None
    parts = urlsplit(loc)
    assert parts.path == "/", loc
    assert parts.query == "", f"redirect must target `/` exactly, got {loc!r}"
    assert parts.fragment == "", loc
    if parts.netloc:
        assert parts.netloc == f"127.0.0.1:{s.port}", loc

    status, _, home = s.get("/", cookies=cookies)
    assert status == 200
    assert "Traceback" not in home
    assert re.search(r"not\s+(be\s+)?found|does\s*n[o']t\s+exist|no\s+such", home, re.I), home
