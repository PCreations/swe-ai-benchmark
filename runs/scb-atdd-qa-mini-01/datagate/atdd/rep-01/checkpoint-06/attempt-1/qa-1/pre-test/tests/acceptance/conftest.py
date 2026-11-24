import contextlib
import functools
import http.server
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

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
ENTRY = os.path.join(ROOT, "datagate.py")


def free_port():
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def file_server():
    handler = functools.partial(_QuietHandler, directory=DATA_DIR)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base
    httpd.shutdown()
    httpd.server_close()


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class DatagateServer:
    def __init__(self, port):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self.proc = None

    def start(self):
        if not os.path.exists(ENTRY):
            raise RuntimeError(f"entry point not found: {ENTRY}")
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("datagate exited early with code %s" % self.proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def request(self, path, method="GET", headers=None):
        req = urllib.request.Request(self.base + path, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return Response(r.status, r.headers, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, e.headers, e.read())

    def get(self, path, **params):
        if params:
            path = path + "?" + urllib.parse.urlencode(params)
        return self.request(path)

    def convert(self, **params):
        return self.get("/convert", **params)

    def load(self, source, **params):
        r = self.convert(source=source, **params)
        assert r.status == 200, r.body
        body = r.json()
        d = self.get(body["endpoint"])
        assert d.status == 200, d.body
        return d.json()


@pytest.fixture(scope="session")
def server():
    srv = DatagateServer(free_port())
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def make_server():
    started = []

    def _make():
        srv = DatagateServer(free_port())
        srv.start()
        started.append(srv)
        return srv

    yield _make
    for s in started:
        s.stop()
