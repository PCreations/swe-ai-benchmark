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
HTTP_TIMEOUT = 30


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    DEFAULT_ENV = "acceptance-default"

    def __init__(self, base):
        self.base = base
        self._default_env_ready = False

    def _ensure_default_env(self):
        # Since checkpoint 6 every execution requires a persistent environment.
        # Legacy tests run against a "base"-mode environment with no files, which
        # gives each execution a fresh, isolated working directory.
        if self._default_env_ready:
            return
        status, _, resp = self.create_environment(
            {"name": self.DEFAULT_ENV, "concurrency_mode": "base", "files": {}})
        assert status == 201, (status, resp)
        self._default_env_ready = True

    def request(self, method, path, body=None, raw=None, headers=None):
        data = None
        hdrs = dict(headers or {})
        if raw is not None:
            data = raw if isinstance(raw, bytes) else raw.encode()
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                status, rh, payload = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            status, rh, payload = e.code, e.headers, e.read()
        parsed = None
        try:
            parsed = json.loads(payload.decode("utf-8")) if payload else None
        except ValueError:
            parsed = None
        return status, rh, parsed

    def execute(self, body, auto_env=True):
        if auto_env and isinstance(body, dict) and "environment" not in body:
            self._ensure_default_env()
            body = dict(body, environment=self.DEFAULT_ENV)
        return self.request("POST", "/v1/execute", body=body)

    def create_environment(self, body):
        return self.request("POST", "/v1/environment", body=body)

    def stats(self):
        return self.request("GET", "/v1/stats/execution")


def _start(port, address="127.0.0.1", extra=None):
    args = [sys.executable, str(SERVER), "--port", str(port), "--address", address]
    if extra:
        args += extra
    proc = subprocess.Popen(
        args, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    client = Client(f"http://127.0.0.1:{port}")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return proc, client
        except OSError:
            time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=10)
    raise RuntimeError("server did not start listening")


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture
def server():
    """A fresh server process per test, so in-memory stats start at zero."""
    proc, client = _start(_free_port())
    try:
        yield client
    finally:
        _stop(proc)


@pytest.fixture
def start_server():
    procs = []

    def _factory(port, address="127.0.0.1"):
        proc, client = _start(port, address)
        procs.append(proc)
        return client

    yield _factory
    for p in procs:
        _stop(p)
