"""Shared fixtures: a local CSV file server and a running datagate instance."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

# In-memory files served by the fake remote server: path -> (bytes, content-type)
FILES = {}


def _load_data_files():
    for name in os.listdir(DATA_DIR):
        with open(os.path.join(DATA_DIR, name), "rb") as fh:
            FILES["/files/" + name] = (fh.read(), "text/csv")


def register(path, content, content_type="text/csv"):
    FILES[path] = (content, content_type)
    return path


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path.startswith("/status/"):
            code = int(path.rsplit("/", 1)[1])
            body = b"error"
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        entry = FILES.get(path)
        if entry is None:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        body, ctype = entry
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="session")
def remote():
    """Base URL of a local HTTP server that serves CSV fixtures."""
    _load_data_files()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def http_get(url, timeout=20):
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(resp.status, resp.headers, resp.read())
    except urllib.error.HTTPError as err:
        body = err.read()
        return Response(err.code, err.headers, body)


class Client:
    def __init__(self, base):
        self.base = base

    def get(self, path, params=None):
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        return http_get(url)

    def convert(self, source=None, charset=None):
        params = {}
        if source is not None:
            params["source"] = source
        if charset is not None:
            params["charset"] = charset
        return self.get("/convert", params)

    def load(self, source, charset=None):
        """Convert then fetch the dataset; asserts both succeed."""
        r = self.convert(source, charset)
        assert r.status == 200, (r.status, r.body)
        body = r.json()
        assert body["ok"] is True
        d = self.get(body["endpoint"])
        assert d.status == 200, (d.status, d.body)
        return d.json()


@pytest.fixture(scope="session")
def server():
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:%d" % port
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            http_get(base + "/__ready_probe__", timeout=1)
            ready = True
            break
        except Exception:
            time.sleep(0.1)
    if not ready:
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail("datagate server did not start")
    yield Client(base)
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture
def client(server):
    return server
