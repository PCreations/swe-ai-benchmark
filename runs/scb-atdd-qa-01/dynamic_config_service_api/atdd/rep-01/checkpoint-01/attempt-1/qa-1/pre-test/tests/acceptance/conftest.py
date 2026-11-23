import http.client
import json
import os
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ENTRY = os.path.join(ROOT, "config_server.py")


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Response:
    def __init__(self, status, headers, raw):
        self.status = status
        self.headers = headers
        self.raw = raw
        try:
            self.json = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            self.json = None


class Client:
    def __init__(self, port):
        self.port = port

    def request(self, method, path, body=None, raw=None, timeout=20):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            data = raw if raw is not None else (
                json.dumps(body).encode("utf-8") if body is not None else None)
            headers = {"Content-Type": "application/json; charset=utf-8"}
            conn.request(method, path, body=data, headers=headers)
            r = conn.getresponse()
            return Response(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
        finally:
            conn.close()

    def post(self, path, body=None, raw=None):
        return self.request("POST", path, body=body, raw=raw)

    def get(self, path):
        return self.request("GET", path)


def _start_server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "--address", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    client = Client(port)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("server exited with code %s" % proc.returncode)
        try:
            r = client.request("GET", "/healthz", timeout=2)
            if r.status == 200:
                return proc, client
        except OSError:
            pass
        time.sleep(0.1)
    proc.kill()
    proc.wait(timeout=10)
    raise RuntimeError("server did not become healthy")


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
def uid(request):
    """Unique-per-test name prefix so tests sharing a server never collide."""
    return "t_" + "".join(ch if ch.isalnum() else "_" for ch in request.node.name)


def assert_error(resp, status, code=None):
    assert resp.status == status, (resp.status, resp.raw)
    assert isinstance(resp.json, dict), resp.raw
    err = resp.json.get("error")
    assert isinstance(err, dict), resp.json
    assert isinstance(err.get("code"), str)
    assert isinstance(err.get("message"), str)
    assert isinstance(err.get("details"), dict)
    if code is not None:
        assert err["code"] == code, err
    return err
