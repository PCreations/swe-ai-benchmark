import http.client
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "textdrop.py"
HOST = "127.0.0.1"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    @property
    def text(self):
        return self.body.decode("utf-8")


class Server:
    def __init__(self, port, proc):
        self.port = port
        self.proc = proc

    def request(self, method, path, body=None, headers=None, timeout=10):
        conn = http.client.HTTPConnection(HOST, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse()
            data = r.read()
            return Response(r.status, r.getheaders(), data)
        finally:
            conn.close()

    def get(self, path):
        return self.request("GET", path)

    def submit(self, fields):
        body = urllib.parse.urlencode(fields).encode("utf-8")
        return self.request(
            "POST",
            "/submit",
            body=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    def submit_raw(self, raw_body):
        return self.request(
            "POST",
            "/submit",
            body=raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )


def wait_ready(proc, port, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = ""
            if getattr(proc, "logfile", None):
                proc.logfile.seek(0)
                out = proc.logfile.read().decode("utf-8", "replace")
            raise RuntimeError(f"server exited early (code {proc.returncode}): {out}")
        try:
            conn = http.client.HTTPConnection(HOST, port, timeout=2)
            conn.request("GET", "/health")
            conn.getresponse().read()
            conn.close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not become ready in time")


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def launch(args=(), env_extra=None, port_for_wait=None, cwd=None):
    env = dict(os.environ)
    env.pop("TEXTDROP_HOST", None)
    env.pop("TEXTDROP_PORT", None)
    env.pop("TEXTDROP_OPS_SECRET", None)
    env.pop("TEXTDROP_ID_SEED", None)
    env.pop("TEXTDROP_STORE", None)
    env.update(env_extra or {})
    log = tempfile.TemporaryFile()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), *args],
        cwd=str(cwd or ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    proc.logfile = log
    try:
        wait_ready(proc, port_for_wait)
    except Exception:
        stop(proc)
        raise
    return proc


@pytest.fixture(scope="session")
def server():
    port = free_port()
    proc = launch(["--host", HOST, "--port", str(port)], port_for_wait=port)
    s = Server(port, proc)
    yield s
    stop(proc)


@pytest.fixture
def launcher():
    procs = []

    def _launch(args=(), env_extra=None, port_for_wait=None):
        p = launch(args, env_extra, port_for_wait)
        procs.append(p)
        return Server(port_for_wait, p)

    yield _launch
    for p in procs:
        stop(p)
