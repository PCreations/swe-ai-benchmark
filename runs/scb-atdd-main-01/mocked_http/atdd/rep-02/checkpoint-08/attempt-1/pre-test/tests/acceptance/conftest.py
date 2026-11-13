import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HMOCK = ROOT / "hmock.py"
STARTUP_TIMEOUT = 15.0
REQUEST_TIMEOUT = 10.0


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # dict lower-case name -> value
        self.body = body  # bytes

    @property
    def text(self):
        return self.body.decode("utf-8", errors="replace")


class Server:
    def __init__(self, proc, port, log_path, admin_port=None, base=None):
        self.proc = proc
        self.port = port
        self.log_path = log_path
        self.admin_port = admin_port
        self.base = base

    def alive(self):
        return self.proc.poll() is None

    def request(self, method, path, headers=None, body=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=REQUEST_TIMEOUT)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            data = r.read()
            hdrs = {k.lower(): v for k, v in r.getheaders()}
            return Response(r.status, hdrs, data)
        finally:
            conn.close()

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def admin(self, method, path, payload=None, raw=None):
        headers = {}
        body = None
        if raw is not None:
            body = raw if isinstance(raw, bytes) else raw.encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        return self.request(method, path, headers=headers, body=body, port=self.admin_port)

    def log_text(self):
        try:
            return Path(self.log_path).read_text(errors="replace")
        except FileNotFoundError:
            return ""

    def json_logs(self):
        out = []
        for line in self.log_text().splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
        return out

    def wait_logs(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while True:
            logs = self.json_logs()
            if predicate(logs):
                return logs
            if time.monotonic() > deadline:
                return logs
            time.sleep(0.05)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def _wait_ready(proc, port, timeout=STARTUP_TIMEOUT):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.05)
    return False


@pytest.fixture
def start_server(tmp_path):
    """start_server(files={relpath: yaml_text}, env={}, use_default_dir=False, require_ready=True,
    reuse_base=None, wait_admin=False)

    reuse_base: base directory of a previous run to restart in (same cwd and templates dir).
    """
    servers = []

    def _start(files, env=None, use_default_dir=False, require_ready=True, reuse_base=None,
               wait_admin=False):
        if reuse_base is not None:
            base = Path(reuse_base)
        else:
            base = tmp_path / f"run{len(servers)}"
            base.mkdir()
        tdir = base / "templates" if use_default_dir else base / "mocks"
        tdir.mkdir(exist_ok=True)
        for rel, content in files.items():
            p = tdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        port = free_port()
        admin_port = free_port()
        while admin_port == port:
            admin_port = free_port()
        e = dict(os.environ)
        for k in list(e):
            if k.startswith("HM_"):
                del e[k]
        e["HM_HTTP_PORT"] = str(port)
        e["HM_HTTP_HOST"] = "127.0.0.1"
        e["HM_ADMIN_HTTP_PORT"] = str(admin_port)
        e["HM_ADMIN_HTTP_HOST"] = "127.0.0.1"
        e["PYTHONUNBUFFERED"] = "1"
        if not use_default_dir:
            e["HM_TEMPLATES_DIR"] = str(tdir)
        if env:
            e.update(env)
        log_path = base / f"output{len(servers)}.log"
        logf = open(log_path, "wb")
        proc = subprocess.Popen(
            [sys.executable, str(HMOCK)],
            cwd=str(base),
            env=e,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
        )
        logf.close()
        srv = Server(proc, port, log_path, admin_port=admin_port, base=base)
        servers.append(srv)
        ready = _wait_ready(proc, port)
        if ready and wait_admin:
            ready = _wait_ready(proc, admin_port, timeout=5.0)
        if require_ready and not ready:
            srv.stop()
            pytest.fail("server did not start; output:\n" + srv.log_text())
        srv.ready = ready
        return srv

    yield _start
    for s in servers:
        s.stop()
