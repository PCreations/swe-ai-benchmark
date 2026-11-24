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
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE / "data"
REPO_ROOT = HERE.parent.parent
ENTRY = REPO_ROOT / "datagate.py"


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class _FixtureHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/status/"):
            self._send(int(path.rsplit("/", 1)[1]), b"error")
            return
        name = path.lstrip("/")
        target = DATA_DIR / name
        if not name or "/" in name or not target.is_file():
            self._send(404, b"not found")
            return
        ctype = {
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xls": "application/vnd.ms-excel",
            ".bin": "application/octet-stream",
        }.get(target.suffix, "text/csv")
        self._send(200, target.read_bytes(), ctype)


@pytest.fixture(scope="session")
def files_base():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


def wait_ready(port, proc, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def start_server(port, address=None):
    args = [sys.executable, str(ENTRY), "start", "--port", str(port)]
    if address is not None:
        args += ["--address", address]
    return subprocess.Popen(
        args,
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
    )


def stop_server(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture(scope="session")
def base_url():
    port = free_port()
    proc = start_server(port, "127.0.0.1")
    try:
        if not wait_ready(port, proc):
            pytest.fail("datagate server did not start on port %d" % port)
        yield "http://127.0.0.1:%d" % port
    finally:
        stop_server(proc)


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def http_get(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return Response(e.code, e.headers, e.read())


@pytest.fixture
def get(base_url):
    def _get(path, params=None, headers=None):
        url = base_url + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        return http_get(url, headers=headers)

    return _get


@pytest.fixture
def convert(get):
    def _convert(source, charset=None):
        params = {"source": source}
        if charset is not None:
            params["charset"] = charset
        return get("/convert", params)

    return _convert
