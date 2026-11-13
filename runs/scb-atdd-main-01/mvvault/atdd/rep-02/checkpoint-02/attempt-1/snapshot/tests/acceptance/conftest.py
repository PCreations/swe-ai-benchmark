import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MVAULT = ROOT / "mvault.py"
TIMEOUT = 30

_PROXY_VARS = [
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
    "all_proxy", "FTP_PROXY", "ftp_proxy",
]


def run_cli(args, cwd):
    env = dict(os.environ)
    for k in _PROXY_VARS:
        env.pop(k, None)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    env["LC_ALL"] = "C"
    env["LANG"] = "C"
    return subprocess.run(
        [sys.executable, str(MVAULT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        env=env,
    )


class Source:
    """A local HTTP server whose response can be changed by tests."""

    def __init__(self):
        self.status = 200
        self.body = b'{"episodes": [], "streams": [], "clips": []}'
        self.requests = []
        source = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                source.requests.append(("GET", self.path))
                body = source.body
                self.send_response(source.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/feed.json" % self.server.server_address[1]

    def set(self, episodes=(), streams=(), clips=()):
        self.status = 200
        self.body = json.dumps(
            {"episodes": list(episodes), "streams": list(streams), "clips": list(clips)}
        ).encode("utf-8")

    def set_raw(self, body, status=200):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def source():
    s = Source()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def vault(tmp_path, source):
    """Initialised vault named 'v' in tmp_path; returns (tmp_path, source)."""
    r = run_cli(["init", "v", source.url], tmp_path)
    assert r.returncode == 0, r.stderr
    return tmp_path, source


def make_entry(id, published="2024-01-01T00:00:00", width=1920, height=1080,
               title="T", description="D", views=0, likes=0, preview="p0"):
    return {
        "id": id,
        "published": published,
        "width": width,
        "height": height,
        "title": title,
        "description": description,
        "views": views,
        "likes": likes,
        "preview": preview,
    }


def load_catalog(base, name="v"):
    with open(Path(base) / name / "catalog.json", encoding="utf-8") as f:
        return json.load(f)


def find(catalog, id):
    for cat in ("episodes", "streams", "clips"):
        for e in catalog[cat]:
            if e["id"] == id:
                return cat, e
    raise AssertionError("entry %r not found" % id)


def current(history):
    assert history, "empty history"
    return history[max(history)]


def snapshot(directory):
    out = {}
    for p in sorted(Path(directory).rglob("*")):
        if p.is_file():
            out[str(p.relative_to(directory))] = p.read_bytes()
    return out
