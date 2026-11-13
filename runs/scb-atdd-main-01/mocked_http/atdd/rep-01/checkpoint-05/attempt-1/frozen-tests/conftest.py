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


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    def __init__(self, proc, port, out_path, err_path, admin_port=None):
        self.proc = proc
        self.port = port
        self.admin_port = admin_port
        self.out_path = out_path
        self.err_path = err_path

    def admin(self, method, path, body=None, headers=None, timeout=10):
        if body is not None and not isinstance(body, (str, bytes)):
            body = json.dumps(body)
            headers = dict(headers or {})
            headers.setdefault("Content-Type", "application/json")
        return self.request(method, path, headers=headers, body=body,
                            timeout=timeout, port=self.admin_port)

    def wait_admin(self, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", self.admin_port), timeout=0.5):
                    return True
            except OSError:
                time.sleep(0.05)
        return False

    def request(self, method, path, headers=None, body=None, timeout=10, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data.decode("utf-8", "replace")
        finally:
            conn.close()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)

    def wait_for_log(self, pred, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            recs = self.logs()
            if any(pred(r) for r in recs):
                return recs
            if time.monotonic() > deadline or self.proc.poll() is not None:
                self.stop()
                recs = self.logs()
                assert any(pred(r) for r in recs), recs
                return recs
            time.sleep(0.05)

    def logs(self):
        """Return parsed JSON log records from stdout and stderr (stop first)."""
        records = []
        for p in (self.out_path, self.err_path):
            for line in Path(p).read_text(errors="replace").splitlines():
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


def level_of(rec):
    for k in ("level", "severity", "levelname", "lvl"):
        if k in rec:
            return str(rec[k]).lower()
    return ""


def start_server(tmp_path, files, env_extra=None, expect_up=True):
    tdir = tmp_path / "templates"
    tdir.mkdir(exist_ok=True)
    for name, content in files.items():
        p = tdir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(content))
    port = free_port()
    env = dict(os.environ)
    env.update({
        "HM_TEMPLATES_DIR": str(tdir),
        "HM_HTTP_PORT": str(port),
        "HM_HTTP_HOST": "127.0.0.1",
        "HM_LOG_LEVEL": "info",
        "HM_ADMIN_HTTP_PORT": str(free_port()),
        "HM_ADMIN_HTTP_HOST": "127.0.0.1",
    })
    if env_extra:
        env.update(env_extra)
    out_path = tmp_path / "stdout.log"
    err_path = tmp_path / "stderr.log"
    out = open(out_path, "wb")
    err = open(err_path, "wb")
    proc = subprocess.Popen(
        [sys.executable, str(HMOCK)], cwd=str(tmp_path), env=env,
        stdout=out, stderr=err, stdin=subprocess.DEVNULL,
    )
    out.close()
    err.close()
    try:
        admin_port = int(env.get("HM_ADMIN_HTTP_PORT", "9998"))
    except ValueError:
        admin_port = None
    server = Server(proc, port, out_path, err_path, admin_port)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return server
        except OSError:
            time.sleep(0.05)
    if expect_up:
        server.stop()
        raise RuntimeError(
            "server did not start: "
            + Path(err_path).read_text(errors="replace")[-2000:]
        )
    return server


@pytest.fixture
def hmock(tmp_path):
    servers = []

    def _start(files, env_extra=None, expect_up=True):
        s = start_server(tmp_path, files, env_extra, expect_up)
        servers.append(s)
        return s

    yield _start
    for s in servers:
        s.stop()
