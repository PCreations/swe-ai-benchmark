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


# ---------- checkpoint 3 workflow helpers ----------

REVIEWERS = ("reviewer_a", "reviewer_b")


def active_version(client, name, scope):
    r = client.post("/v1/configs/%s:active" % name, {"scope": scope})
    if r.status == 200:
        return r.json["version"]
    assert r.status == 404, (r.status, r.raw)
    return None


def propose(client, name, scope, version, author="author", base_version="current", **extra):
    if base_version == "current":
        base_version = active_version(client, name, scope)
    body = {"scope": scope, "author": author, "base_version": base_version}
    body.update(extra)
    return client.post("/v1/configs/%s/%s:propose" % (name, version), body)


def review(client, pid, actor, decision, message=None):
    body = {"actor": actor, "decision": decision}
    if message is not None:
        body["message"] = message
    return client.post("/v1/proposals/%s:review" % pid, body)


def promote(client, name, scope, version):
    """Activate a draft through the full proposal workflow (default policy:
    two approvals from non-authors). Returns the merge response."""
    r = propose(client, name, scope, version)
    assert r.status == 201, (r.status, r.raw)
    pid = r.json["proposal_id"]
    for actor in REVIEWERS:
        rr = review(client, pid, actor, "approve")
        assert rr.status == 200, (rr.status, rr.raw)
    assert rr.json["status"] == "approved", rr.json
    m = client.post("/v1/proposals/%s:merge" % pid, {})
    assert m.status == 200, (m.status, m.raw)
    return m
