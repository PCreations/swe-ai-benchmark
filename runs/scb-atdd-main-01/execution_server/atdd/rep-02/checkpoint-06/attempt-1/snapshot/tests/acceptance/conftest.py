import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "execution_server.py"


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    # Since checkpoint 6 every /v1/execute call must name a persistent
    # environment.  Tests written for earlier checkpoints expect a fresh,
    # empty working directory per run, which is exactly what a "base"-mode
    # environment with no files provides, so they get one injected.
    LEGACY_ENV = "legacy-empty-base"

    def __init__(self, base):
        self.base = base
        self._legacy_env_ready = False
        self._legacy_lock = threading.Lock()

    def create_environment(self, body, **kw):
        return self.request("POST", "/v1/environment", body=body, **kw)

    def _ensure_legacy_env(self):
        with self._legacy_lock:
            if self._legacy_env_ready:
                return
            r = self.create_environment(
                {"name": self.LEGACY_ENV, "files": {}, "concurrency_mode": "base"}
            )
            if r.status != 201:
                pytest.fail(f"could not create legacy environment: {r.status} {r.payload!r}")
            self._legacy_env_ready = True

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
        return Response(status, hdrs, payload)

    def execute(self, body, auto_env=True, **kw):
        if auto_env and isinstance(body, dict) and "environment" not in body:
            self._ensure_legacy_env()
            body = dict(body, environment=self.LEGACY_ENV)
        return self.request("POST", "/v1/execute", body=body, **kw)

    def stats(self):
        return self.request("GET", "/v1/stats/execution")


class Response:
    def __init__(self, status, headers, payload):
        self.status = status
        self.headers = headers
        self.payload = payload

    @property
    def content_type(self):
        return self.headers.get("Content-Type", "")

    def json(self):
        return json.loads(self.payload.decode("utf-8"))


def _start_server():
    if not SERVER.exists():
        pytest.fail(f"{SERVER} does not exist")
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, str(SERVER), "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            pytest.fail(f"server exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                break
        except OSError:
            time.sleep(0.1)
    else:
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail("server did not start listening in time")
    return proc, Client(f"http://127.0.0.1:{port}")


def _stop(proc):
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture(scope="session")
def client():
    proc, c = _start_server()
    yield c
    _stop(proc)


@pytest.fixture()
def fresh_client():
    """A brand-new server process, so stats start from zero."""
    proc, c = _start_server()
    yield c
    _stop(proc)
