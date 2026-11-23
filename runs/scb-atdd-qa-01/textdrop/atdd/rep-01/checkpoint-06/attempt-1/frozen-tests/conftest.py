import http.client
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "textdrop.py"
STARTUP_TIMEOUT = 15.0


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    @property
    def text(self):
        return self.body.decode("utf-8")


class Server:
    def __init__(self, port, host="127.0.0.1", args=None, env=None, tmpdir=None):
        self.port = port
        self.host = host
        self.args = args or []
        self.env = env
        self.tmpdir = tmpdir
        self.proc = None

    def start(self):
        env = dict(os.environ)
        env.pop("TEXTDROP_HOST", None)
        env.pop("TEXTDROP_PORT", None)
        if self.env:
            env.update(self.env)
        self.proc = subprocess.Popen(
            [sys.executable, str(ENTRY), *self.args],
            cwd=str(self.tmpdir or ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"server exited early with code {self.proc.returncode}")
            try:
                r = self.request("GET", "/health", timeout=1)
                if r.status == 200:
                    return self
            except OSError:
                pass
            time.sleep(0.1)
        self.stop()
        raise RuntimeError("server did not become ready in time")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def request(self, method, path, body=None, headers=None, timeout=10):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return Response(resp.status, resp.getheaders(), data)
        finally:
            conn.close()

    def get(self, path):
        return self.request("GET", path)

    def post_form(self, path, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        return self.request(
            "POST",
            path,
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )


@pytest.fixture
def server(tmp_path):
    port = free_port()
    srv = Server(port, args=["--host", "127.0.0.1", "--port", str(port)], tmpdir=tmp_path)
    srv.start()
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture
def make_server(tmp_path):
    started = []

    def _make(port, args=None, env=None, host="127.0.0.1"):
        srv = Server(port, host=host, args=args, env=env, tmpdir=tmp_path)
        started.append(srv)
        return srv.start()

    yield _make
    for s in started:
        s.stop()
