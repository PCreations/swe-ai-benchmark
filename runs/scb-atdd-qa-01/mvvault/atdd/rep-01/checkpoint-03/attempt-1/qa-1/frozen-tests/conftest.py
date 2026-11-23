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


def run_mvault(*args, cwd):
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    # Make sure local test servers are never routed through a proxy.
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    return subprocess.run(
        [sys.executable, str(MVAULT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
        env=env,
    )


class SourceServer:
    """Local HTTP server that serves a mutable JSON payload."""

    def __init__(self):
        self.payload = {"episodes": [], "streams": [], "clips": []}
        self.status = 200
        self.raw_body = None
        self.requests = []
        self.closed = False
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                server.requests.append(("GET", self.path))
                if server.raw_body is not None:
                    body = server.raw_body
                else:
                    body = json.dumps(server.payload).encode("utf-8")
                self.send_response(server.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a, **k):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/feed.json"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def set(self, episodes=(), streams=(), clips=()):
        self.raw_body = None
        self.status = 200
        self.payload = {
            "episodes": list(episodes),
            "streams": list(streams),
            "clips": list(clips),
        }

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def source():
    srv = SourceServer()
    try:
        yield srv
    finally:
        srv.close()


@pytest.fixture
def workdir(tmp_path):
    return tmp_path


def make_entry(id, published="2024-01-01T10:00:00", **over):
    e = {
        "id": id,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": f"Title {id}",
        "description": f"Description {id}",
        "views": 100,
        "likes": 10,
        "preview": f"hash-{id}",
    }
    e.update(over)
    return e


def load_catalog(workdir, name="vault"):
    return json.loads((Path(workdir) / name / "catalog.json").read_text(encoding="utf-8"))


def current(history):
    """Value at the latest datetime key."""
    return history[max(history)]


def find(catalog, category, id):
    for e in catalog[category]:
        if e["id"] == id:
            return e
    raise AssertionError(f"{id} not found in {category}")
