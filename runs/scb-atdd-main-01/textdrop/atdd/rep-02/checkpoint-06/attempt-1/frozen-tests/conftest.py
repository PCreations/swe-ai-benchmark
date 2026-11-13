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
REQUEST_TIMEOUT = 10.0


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_in_use(port, host="127.0.0.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(1.0)
        return s.connect_ex((host, port)) == 0


class Server:
    def __init__(self, args=(), env_overrides=None, connect_port=None, connect_host="127.0.0.1"):
        self.args = list(args)
        self.env_overrides = env_overrides or {}
        self.port = connect_port
        self.host = connect_host
        self.proc = None

    def start(self):
        env = dict(os.environ)
        env.pop("TEXTDROP_HOST", None)
        env.pop("TEXTDROP_PORT", None)
        env.pop("TEXTDROP_STORE", None)
        env.update(self.env_overrides)
        self.proc = subprocess.Popen(
            [sys.executable, str(ENTRY), *self.args],
            cwd=str(self.workdir),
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
                with socket.create_connection((self.host, self.port), timeout=0.5):
                    return self
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("server did not start listening in time")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=REQUEST_TIMEOUT)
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


@pytest.fixture
def launch(tmp_path):
    servers = []

    def _launch(args=(), env=None, connect_port=None, connect_host="127.0.0.1"):
        s = Server(args, env, connect_port, connect_host)
        s.workdir = tmp_path
        servers.append(s)
        return s.start()

    yield _launch
    for s in servers:
        s.stop()


@pytest.fixture
def server(launch):
    port = free_port()
    return launch(["--host", "127.0.0.1", "--port", str(port)], connect_port=port)
