import http.client
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "textdrop.py"
STARTUP_TIMEOUT = 20.0


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _clean_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("TEXTDROP_")}
    env["PYTHONUNBUFFERED"] = "1"
    if extra:
        env.update(extra)
    return env


def wait_for_health(host, port, proc, timeout=STARTUP_TIMEOUT):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}")
        try:
            conn = http.client.HTTPConnection(host, port, timeout=2)
            conn.request("GET", "/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            if resp.status == 200:
                return
        except OSError as e:
            last = e
        time.sleep(0.1)
    raise RuntimeError(f"server did not become healthy on {host}:{port}: {last}")


class Server:
    def __init__(self, args=None, env=None, probe_host="127.0.0.1", probe_port=None):
        self.args = args or []
        self.env = _clean_env(env)
        self.host = probe_host
        self.port = probe_port
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), *self.args],
            cwd=str(ROOT),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_for_health(self.host, self.port, self.proc)
        except Exception:
            self.stop()
            raise
        return self

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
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


@pytest.fixture(scope="session")
def server():
    port = free_port()
    srv = Server(args=["--host", "127.0.0.1", "--port", str(port)], probe_port=port)
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture
def make_server():
    started = []

    def _make(**kwargs):
        srv = Server(**kwargs)
        started.append(srv)
        return srv.start()

    yield _make
    for s in started:
        s.stop()
