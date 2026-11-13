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


def run_mvault(cwd, *args):
    env = dict(os.environ)
    env["NO_PROXY"] = "*"
    env["no_proxy"] = "*"
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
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
    """Mutable fake media source served over HTTP."""

    def __init__(self):
        self.status = 200
        self.body = b""
        self.requests = []
        self.set_json({"episodes": [], "streams": [], "clips": []})

    def set_json(self, obj):
        self.status = 200
        self.body = json.dumps(obj).encode("utf-8")

    def set_raw(self, body, status=200):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")


@pytest.fixture
def source():
    src = Source()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            src.requests.append(("GET", self.path))
            self.send_response(src.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(src.body)))
            self.end_headers()
            self.wfile.write(src.body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    src.url = "http://127.0.0.1:%d/feed.json" % server.server_address[1]
    try:
        yield src
    finally:
        server.shutdown()
        server.server_close()
