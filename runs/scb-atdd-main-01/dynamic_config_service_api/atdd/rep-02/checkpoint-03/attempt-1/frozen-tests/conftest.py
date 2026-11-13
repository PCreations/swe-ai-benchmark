import hashlib
import http.client
import re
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

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    def __repr__(self):
        return "Response(%d, %r)" % (self.status, self.raw[:500])


class Client:
    def __init__(self, host, port):
        self.host = host
        self.port = port

    def request(self, method, path, body=None, raw=None, timeout=15):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            headers = {}
            data = None
            if raw is not None:
                data = raw
            elif body is not None:
                data = json.dumps(body).encode("utf-8")
            if data is not None:
                headers["Content-Type"] = "application/json; charset=utf-8"
                headers["Content-Length"] = str(len(data))
            conn.request(method, path, body=data, headers=headers)
            resp = conn.getresponse()
            payload = resp.read()
            return Response(resp.status, resp.getheaders(), payload)
        finally:
            conn.close()

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.request("POST", path, body=body, **kw)

    # convenience wrappers
    def create_draft(self, name, scope, config, includes=None, **extra):
        """Plain version creation: since checkpoint 3 this only creates a draft."""
        body = {"scope": scope, "config": config}
        if includes is not None:
            body["includes"] = includes
        body.update(extra)
        return self.post("/v1/configs/%s" % name, body)

    def active_version(self, name, scope):
        r = self.active(name, scope)
        if r.status == 200 and r.json:
            return r.json.get("version")
        return None

    def propose(self, name, version, scope, author="author", base_version="current", **extra):
        if base_version == "current":
            base_version = self.active_version(name, scope)
        body = {"scope": scope, "author": author, "base_version": base_version}
        body.update(extra)
        return self.post("/v1/configs/%s/%s:propose" % (name, version), body)

    def review(self, pid, actor, decision="approve", **extra):
        body = {"actor": actor, "decision": decision}
        body.update(extra)
        return self.post("/v1/proposals/%s:review" % pid, body)

    def merge(self, pid):
        return self.post("/v1/proposals/%s:merge" % pid, {})

    def approved_proposal(self, name, version, scope):
        """Open a proposal for a draft and approve it with the default quorum (2)."""
        r = self.propose(name, version, scope)
        if r.status != 201 or not r.json or "proposal_id" not in r.json:
            return None, r
        pid = r.json["proposal_id"]
        self.review(pid, "reviewer-a")
        r = self.review(pid, "reviewer-b")
        return pid, r

    def publish(self, name, version, scope):
        """Drive a draft through the workflow so that it becomes active."""
        pid, r = self.approved_proposal(name, version, scope)
        if pid is None:
            return r
        return self.merge(pid)

    def create(self, name, scope, config, includes=None, **extra):
        """Create a draft and, when possible, publish it (propose/approve/merge).

        Returns the creation response."""
        r = self.create_draft(name, scope, config, includes=includes, **extra)
        if r.status == 201 and r.json and isinstance(r.json.get("version"), int):
            self.publish(name, r.json["version"], scope)
        return r

    def versions(self, name, scope):
        return self.post("/v1/configs/%s:versions" % name, {"scope": scope})

    def get_version(self, name, version, scope):
        return self.post("/v1/configs/%s/%s" % (name, version), {"scope": scope})

    def active(self, name, scope):
        return self.post("/v1/configs/%s:active" % name, {"scope": scope})

    def activate(self, name, version, scope):
        """Activate a draft through an approved proposal via the :activate endpoint."""
        pid, r = self.approved_proposal(name, version, scope)
        if pid is None:
            return r
        return self.post(
            "/v1/configs/%s/%s:activate" % (name, version), {"scope": scope, "proposal_id": pid}
        )

    def rollback(self, name, scope, to_version, **extra):
        body = {"scope": scope, "to_version": to_version}
        body.update(extra)
        return self.post("/v1/configs/%s:rollback" % name, body)

    def resolve(self, name, scope, **extra):
        body = {"scope": scope}
        body.update(extra)
        return self.post("/v1/configs/%s:resolve" % name, body)


@pytest.fixture(scope="session")
def server():
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "--address", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )
    client = Client("127.0.0.1", port)
    deadline = time.monotonic() + 20
    ready = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            r = client.get("/healthz", timeout=2)
            if r.status == 200:
                ready = True
                break
        except (OSError, http.client.HTTPException):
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
def c(server, request):
    return server


@pytest.fixture
def uniq(request):
    """Unique name prefix per test so tests never interfere."""
    name = request.node.name
    base = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
    if base != name.replace("[", "_").replace("]", "_"):
        # parametrize ids may contain spaces/newlines/quotes that are not valid
        # in a URL path; keep names unique with a short digest of the raw id.
        base += hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return lambda suffix="": "t_%s_%s" % (base, suffix) if suffix else "t_%s" % base
