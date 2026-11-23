"""Shared fixtures for hmock acceptance tests.

Each test starts `python hmock.py` as a subprocess with its own templates
directory and a free port, talks to it over plain HTTP, and stops it again.
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HMOCK = ROOT / "hmock.py"

STARTUP_TIMEOUT = 15.0
REQUEST_TIMEOUT = 10.0


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # dict with lower-cased names
        self.body = body  # bytes

    @property
    def text(self):
        return self.body.decode("utf-8")


class Server:
    def __init__(self, proc, port, log_path):
        self.proc = proc
        self.port = port
        self.log_path = log_path

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=REQUEST_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return Response(resp.status, hdrs, data)
        finally:
            conn.close()

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def log_text(self):
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    def log_records(self):
        records = []
        for line in self.log_text().splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                records.append(obj)
        return records

    def wait_for_log(self, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while True:
            matches = [r for r in self.log_records() if predicate(r)]
            if matches or time.monotonic() > deadline:
                return matches
            time.sleep(0.1)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def _wait_ready(proc, port):
    """Return True once the port accepts connections, False if process exits."""
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


@pytest.fixture
def start_server(tmp_path):
    """Factory: start_server({"file.yaml": "yaml text"}, env=..., cwd_templates=False).

    Returns a Server, or None when `allow_exit=True` and the process exited
    before listening (used for validation tests).
    """
    servers = []
    counter = [0]

    def _start(files, env=None, use_default_dir=False, log_level=None, allow_exit=False):
        counter[0] += 1
        base = tmp_path / f"run{counter[0]}"
        base.mkdir()
        tdir = base / "templates"
        tdir.mkdir()
        for rel, content in files.items():
            p = tdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(content), encoding="utf-8")

        port = _free_port()
        full_env = dict(os.environ)
        full_env.pop("HM_TEMPLATES_DIR", None)
        full_env["HM_HTTP_PORT"] = str(port)
        full_env["HM_HTTP_HOST"] = "127.0.0.1"
        if not use_default_dir:
            full_env["HM_TEMPLATES_DIR"] = str(tdir)
        if log_level is not None:
            full_env["HM_LOG_LEVEL"] = log_level
        else:
            full_env.pop("HM_LOG_LEVEL", None)
        full_env["PYTHONUNBUFFERED"] = "1"
        # Admin server (checkpoint 5): never use the fixed default port 9998.
        admin_port = _free_port()
        full_env["HM_ADMIN_HTTP_PORT"] = str(admin_port)
        full_env["HM_ADMIN_HTTP_HOST"] = "127.0.0.1"
        if env:
            full_env.update(env)

        log_path = base / "server.log"
        log_file = open(log_path, "wb")
        proc = subprocess.Popen(
            [sys.executable, str(HMOCK)],
            cwd=str(base),
            env=full_env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        log_file.close()
        server = Server(proc, port, log_path)
        server.admin_port = int(full_env["HM_ADMIN_HTTP_PORT"])
        server.base_dir = base
        servers.append(server)
        ready = _wait_ready(proc, port)
        if not ready:
            if allow_exit and proc.poll() is not None:
                return None
            server.stop()
            pytest.fail(
                "hmock did not start listening on port %d. Output:\n%s"
                % (port, server.log_text())
            )
        return server

    yield _start
    for s in servers:
        s.stop()
