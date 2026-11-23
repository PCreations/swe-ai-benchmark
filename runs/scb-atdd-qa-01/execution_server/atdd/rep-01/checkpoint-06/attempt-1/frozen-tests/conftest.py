import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "execution_server.py"
STARTUP_TIMEOUT = 15.0


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    DEFAULT_ENV = "acceptance-default-env"

    def __init__(self, base):
        self.base = base
        self._default_env_ready = False

    def request(self, method, path, body=None, raw=None, timeout=30):
        data = None
        headers = {}
        if raw is not None:
            data = raw if isinstance(raw, bytes) else raw.encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status, hdrs, payload = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, hdrs, payload = e.code, e.headers, e.read()
        parsed = None
        if payload:
            try:
                parsed = json.loads(payload)
            except ValueError:
                parsed = None
        return status, hdrs, parsed

    def create_environment(self, body, timeout=30):
        return self.request("POST", "/v1/environment", body=body, timeout=timeout)

    def _ensure_default_env(self):
        # Since the persistent-environment checkpoint, /v1/execute requires an
        # `environment`. Earlier tests expect a clean working directory per run,
        # which is exactly what a "base" mode environment with no files gives.
        if self._default_env_ready:
            return
        status, _, body = self.create_environment(
            {"name": self.DEFAULT_ENV, "concurrency_mode": "base", "files": {}}
        )
        assert status == 201, (status, body)
        self._default_env_ready = True

    def execute(self, body, timeout=30):
        if isinstance(body, dict) and "environment" not in body:
            self._ensure_default_env()
            body = dict(body, environment=self.DEFAULT_ENV)
        return self.request("POST", "/v1/execute", body=body, timeout=timeout)

    def execute_raw(self, body, timeout=30):
        """POST /v1/execute exactly as given (no default environment injected)."""
        return self.request("POST", "/v1/execute", body=body, timeout=timeout)

    def stats(self):
        return self.request("GET", "/v1/stats/execution")


def _start_server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=dict(os.environ),
    )
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, Client(f"http://127.0.0.1:{port}")
        except OSError:
            time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=5)
    raise RuntimeError("server did not start in time")


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


@pytest.fixture(scope="module")
def client():
    proc, c = _start_server()
    try:
        yield c
    finally:
        _stop(proc)


@pytest.fixture
def fresh_client():
    """A brand-new server process, so stats start empty."""
    proc, c = _start_server()
    try:
        yield c
    finally:
        _stop(proc)
