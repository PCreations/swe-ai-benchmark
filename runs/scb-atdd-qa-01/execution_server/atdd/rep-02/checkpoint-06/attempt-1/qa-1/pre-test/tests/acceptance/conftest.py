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
STARTUP_TIMEOUT = 20.0


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


DEFAULT_ENV = "acceptance-default"


class Server:
    def __init__(self, port):
        self.port = port
        self.base = f"http://127.0.0.1:{port}"
        self._default_env = None  # None = not attempted, False = unsupported

    def _ensure_default_env(self):
        """Checkpoint 6 made `environment` mandatory on /v1/execute.

        Earlier-checkpoint tests rely on a throwaway working directory, which a
        `base`-mode environment with no files provides (every run starts from
        the clean, empty base and nothing is committed).
        """
        if self._default_env is None:
            status, _, _ = self.request(
                "POST",
                "/v1/environment",
                body={"name": DEFAULT_ENV, "concurrency_mode": "base", "files": {}},
            )
            self._default_env = DEFAULT_ENV if status == 201 else False
        return self._default_env

    def request(self, method, path, body=None, raw=None, timeout=30):
        data = None
        headers = {}
        if raw is not None:
            data = raw if isinstance(raw, bytes) else raw.encode()
            headers["Content-Type"] = "application/json"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status, hdrs, payload = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, hdrs, payload = e.code, e.headers, e.read()
        try:
            parsed = json.loads(payload.decode("utf-8")) if payload else None
        except ValueError:
            parsed = None
        return status, hdrs, parsed

    def execute(self, body, timeout=30):
        """Execute; injects the default environment when the body has none."""
        if isinstance(body, dict) and "environment" not in body:
            env = self._ensure_default_env()
            if env:
                body = dict(body, environment=env)
        return self.request("POST", "/v1/execute", body=body, timeout=timeout)

    def execute_raw(self, body, timeout=30):
        """Execute without injecting a default environment."""
        return self.request("POST", "/v1/execute", body=body, timeout=timeout)

    def create_env(self, body, timeout=30):
        return self.request("POST", "/v1/environment", body=body, timeout=timeout)

    def stats(self):
        return self.request("GET", "/v1/stats/execution")


def _start_server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"server exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, Server(port)
        except OSError:
            time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=10)
    pytest.fail("server did not start listening in time")


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture(scope="module")
def server():
    proc, srv = _start_server()
    try:
        yield srv
    finally:
        _stop(proc)


@pytest.fixture
def fresh_server():
    """A dedicated server instance so stats start from zero."""
    proc, srv = _start_server()
    try:
        yield srv
    finally:
        _stop(proc)
