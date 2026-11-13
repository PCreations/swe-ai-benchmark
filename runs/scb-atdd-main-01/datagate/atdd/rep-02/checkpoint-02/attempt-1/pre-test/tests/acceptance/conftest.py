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
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
PROJECT_ROOT = HERE.parent.parent
ENTRY = PROJECT_ROOT / "datagate.py"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="session")
def file_server():
    """Local HTTP server serving the CSV fixtures in tests/acceptance/data."""
    handler = partial(_QuietHandler, directory=str(DATA_DIR))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class Client:
    def __init__(self, base):
        self.base = base

    def get(self, path, params=None, timeout=20):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET", headers={"Origin": "http://example.test"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body, status, headers = resp.read(), resp.status, resp.headers
        except urllib.error.HTTPError as e:
            body, status, headers = e.read(), e.code, e.headers
        try:
            data = json.loads(body.decode("utf-8")) if body else None
        except ValueError:
            data = None
        return status, data, headers


def _start_server(args):
    return subprocess.Popen(
        [sys.executable, str(ENTRY), "start"] + args,
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
    )


def _wait_ready(proc, base, deadline_s=20):
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            urllib.request.urlopen(base + "/__ready_probe__", timeout=1)
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            time.sleep(0.1)
    return False


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


@pytest.fixture(scope="session")
def datagate():
    port = free_port()
    proc = _start_server(["--port", str(port), "--address", "127.0.0.1"])
    base = f"http://127.0.0.1:{port}"
    try:
        if not _wait_ready(proc, base):
            pytest.fail("datagate server did not start")
        yield Client(base)
    finally:
        _stop(proc)


@pytest.fixture
def launch():
    """Start an extra datagate process with custom args; returns (Client, ready)."""
    procs = []

    def _launch(args, port):
        proc = _start_server(args)
        procs.append(proc)
        base = f"http://127.0.0.1:{port}"
        return Client(base), _wait_ready(proc, base)

    yield _launch
    for p in procs:
        _stop(p)
