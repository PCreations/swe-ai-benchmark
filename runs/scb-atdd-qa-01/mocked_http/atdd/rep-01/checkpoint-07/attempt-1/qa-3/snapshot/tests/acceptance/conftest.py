"""Shared fixtures for hmock acceptance tests.

Each test starts `python hmock.py` as a subprocess with its own templates
directory and port, talks to it over HTTP using only the standard library,
and terminates it afterwards.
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
STARTUP_TIMEOUT = 20.0
REQUEST_TIMEOUT = 15.0


_fallback_port = [20000 + (os.getpid() % 20000)]


def _free_port():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]
    except OSError:
        # Environments that forbid probing: fall back to a pid-derived port.
        _fallback_port[0] += 1
        return _fallback_port[0]


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # http.client.HTTPMessage (case-insensitive)
        self.body = body

    @property
    def text(self):
        return self.body.decode("utf-8")


class Server:
    def __init__(self, tmp_path, files, env=None):
        self.tmp_path = tmp_path
        self.templates = tmp_path / "templates"
        self.templates.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            p = self.templates / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(content))
        self.port = _free_port()
        self.admin_port = _free_port()
        while self.admin_port == self.port:
            self.admin_port = _free_port()
        self.env = dict(os.environ)
        self.env.update(
            {
                "HM_TEMPLATES_DIR": str(self.templates),
                "HM_HTTP_PORT": str(self.port),
                "HM_HTTP_HOST": "127.0.0.1",
                "HM_ADMIN_HTTP_PORT": str(self.admin_port),
                "HM_ADMIN_HTTP_HOST": "127.0.0.1",
            }
        )
        self.env.pop("HM_LOG_LEVEL", None)
        if env:
            self.env.update(env)
        self.stdout_path = tmp_path / "stdout.log"
        self.stderr_path = tmp_path / "stderr.log"
        self.proc = None

    def start(self, expect_ready=True):
        self._out = open(self.stdout_path, "wb")
        self._err = open(self.stderr_path, "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(HMOCK)],
            cwd=str(self.tmp_path),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=self._out,
            stderr=self._err,
        )
        if not expect_ready:
            return self
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(
                    "hmock exited early (code %s)\n%s"
                    % (self.proc.returncode, self.logs())
                )
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return self
            except OSError:
                time.sleep(0.1)
        raise AssertionError("hmock did not start listening\n" + self.logs())

    def wait_ready_or_exit(self):
        """Return True if listening, False if the process exited."""
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                return False
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return True
            except OSError:
                time.sleep(0.1)
        raise AssertionError("hmock neither listened nor exited\n" + self.logs())

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        for f in (getattr(self, "_out", None), getattr(self, "_err", None)):
            if f is not None and not f.closed:
                f.close()

    def logs(self):
        out = self.stdout_path.read_bytes().decode("utf-8", "replace") if self.stdout_path.exists() else ""
        err = self.stderr_path.read_bytes().decode("utf-8", "replace") if self.stderr_path.exists() else ""
        return out + "\n" + err

    def json_logs(self):
        entries = []
        for line in self.logs().splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
        return entries

    def wait_admin(self):
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError("hmock exited early\n" + self.logs())
            try:
                with socket.create_connection(("127.0.0.1", self.admin_port), timeout=0.5):
                    return self
            except OSError:
                time.sleep(0.1)
        raise AssertionError("admin server did not start listening\n" + self.logs())

    def admin(self, method, path, body=None, headers=None):
        if body is not None and not isinstance(body, (bytes, str)):
            body = json.dumps(body)
            headers = dict(headers or {})
            headers.setdefault("Content-Type", "application/json")
        return self.request(method, path, headers=headers, body=body, port=self.admin_port)

    def request(self, method, path, headers=None, body=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=REQUEST_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return Response(resp.status, resp.headers, data)
        finally:
            conn.close()


@pytest.fixture
def hmock(tmp_path):
    servers = []

    def factory(files, env=None, start=True):
        srv = Server(tmp_path / ("srv%d" % len(servers)), files, env)
        servers.append(srv)
        if start:
            srv.start()
        return srv

    yield factory
    for srv in servers:
        srv.stop()
