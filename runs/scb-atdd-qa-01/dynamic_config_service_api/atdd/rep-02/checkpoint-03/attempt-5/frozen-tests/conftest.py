import http.client
import json
import os
import socket
import subprocess
import sys
import time

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SERVER = os.path.join(ROOT, "config_server.py")


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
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

    def __repr__(self):
        return "<Response %s %r>" % (self.status, self.raw[:500])


class Client:
    def __init__(self, host, port):
        self.host = host
        self.port = port

    def request(self, method, path, body=None, raw=None, headers=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=20)
        hdrs = {"Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            content = resp.read()
            return Response(resp.status, {k.lower(): v for k, v in resp.getheaders()}, content)
        finally:
            conn.close()

    def post(self, path, body=None, raw=None):
        return self.request("POST", path, body=body, raw=raw)

    def get(self, path):
        return self.request("GET", path)

    # convenience helpers
    def create(self, name, scope, config, includes=None, **extra):
        body = {"scope": scope, "config": config}
        if includes is not None:
            body["includes"] = includes
        body.update(extra)
        return self.post("/v1/configs/%s" % name, body)

    def resolve(self, name, scope, **extra):
        body = {"scope": scope}
        body.update(extra)
        return self.post("/v1/configs/%s:resolve" % name, body)


@pytest.fixture(scope="session")
def server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, SERVER, "--address", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = Client("127.0.0.1", port)
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            r = client.get("/healthz")
            if r.status == 200:
                ready = True
                break
        except OSError:
            pass
        time.sleep(0.1)
    if not ready:
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail("config_server.py did not become healthy")
    yield client
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


@pytest.fixture
def client(server):
    return server


@pytest.fixture
def uid(request):
    """Unique, deterministic name prefix per test (tests share one server)."""
    name = request.node.name
    return "".join(c if c.isalnum() else "_" for c in name)


# --------------------------------------------------------------------------
# Checkpoint 3: every new version is a draft; activation goes through an
# approved proposal.  These helpers drive that workflow through the public API.

HELPER_AUTHOR = "helper-author"
HELPER_REVIEWERS = ("helper-rev-1", "helper-rev-2")


def _active_version(client, name, scope):
    r = client.post("/v1/configs/%s:active" % name, {"scope": scope})
    if r.status == 200:
        return r.json["version"]
    return None


def _activate_via_proposal(client, name, scope, version):
    """Propose `version`, approve it with two distinct reviewers and merge it."""
    base = _active_version(client, name, scope)
    p = client.post(
        "/v1/configs/%s/%d:propose" % (name, version),
        {"scope": scope, "author": HELPER_AUTHOR, "base_version": base},
    )
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    for actor in HELPER_REVIEWERS:
        r = client.post("/v1/proposals/%d:review" % pid, {"actor": actor, "decision": "approve"})
        assert r.status == 200, r
    m = client.post("/v1/proposals/%d:merge" % pid, {})
    assert m.status == 200, m
    return m


def _publish(client, name, scope, config, includes=None, **extra):
    """Create a draft version and immediately activate it via the workflow.

    Returns the create response (a draft snapshot)."""
    r = client.create(name, scope, config, includes=includes, **extra)
    if r.status != 201:
        return r
    _activate_via_proposal(client, name, scope, r.json["version"])
    return r


Client.active_version = _active_version
Client.activate_via_proposal = _activate_via_proposal
Client.publish = _publish
