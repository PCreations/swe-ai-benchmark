import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
MVAULT = REPO_ROOT / "mvault.py"
TIMEOUT = 30


def run_mvault(*args, cwd):
    return subprocess.run(
        [sys.executable, str(MVAULT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


class SourceServer:
    """Local HTTP server serving a configurable metadata payload."""

    def __init__(self):
        self.status = 200
        self.body = b'{"episodes": [], "streams": [], "clips": []}'
        self.requests = []
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                server_ref.requests.append(("GET", self.path))
                body = server_ref.body
                self.send_response(server_ref.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.url = f"http://127.0.0.1:{port}/meta.json"

    def set_payload(self, episodes=(), streams=(), clips=()):
        self.status = 200
        self.body = json.dumps(
            {"episodes": list(episodes), "streams": list(streams), "clips": list(clips)}
        ).encode("utf-8")

    def set_raw(self, body, status=200):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def source():
    srv = SourceServer()
    try:
        yield srv
    finally:
        srv.close()


@pytest.fixture
def mv(tmp_path):
    def _run(*args):
        return run_mvault(*args, cwd=tmp_path)

    return _run


def make_entry(id_, published="2024-01-01T10:00:00", **overrides):
    entry = {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": f"Title {id_}",
        "description": f"Description {id_}",
        "views": 100,
        "likes": 10,
        "preview": f"hash-{id_}",
    }
    entry.update(overrides)
    return entry


def load_catalog(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
