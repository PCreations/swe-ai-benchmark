"""Acceptance tests for checkpoint 6: the `omctl` admin CLI.

The CLI is reached through the program's entry point as
`python hmock.py omctl <push|delete> [flags]`.
"""
import http.client
import http.server
import json
import os
import socket
import subprocess
import sys
import threading
import time

import pytest
import yaml as pyyaml

from conftest import HMOCK

NO_PROXY_ENV = {
    "HTTP_PROXY": "", "http_proxy": "",
    "HTTPS_PROXY": "", "https_proxy": "",
    "ALL_PROXY": "", "all_proxy": "",
    "NO_PROXY": "*", "no_proxy": "*",
}
MEM_ENV = dict(NO_PROXY_ENV, HM_REDIS_TYPE="memory")
CLI_TIMEOUT = 15
RELOAD_TIMEOUT = 20.0


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def omctl(args, cwd, tmp_path):
    env = dict(os.environ)
    env.update(NO_PROXY_ENV)
    # If the CLI were not recognised and hmock started a server instead,
    # keep it off the fixed default ports; the timeout then fails the test.
    env["HM_HTTP_PORT"] = str(_free_port())
    env["HM_ADMIN_HTTP_PORT"] = str(_free_port())
    env["HM_HTTP_HOST"] = "127.0.0.1"
    env["HM_ADMIN_HTTP_HOST"] = "127.0.0.1"
    empty = tmp_path / "omctl-empty-templates"
    empty.mkdir(exist_ok=True)
    env["HM_TEMPLATES_DIR"] = str(empty)
    try:
        return subprocess.run([sys.executable, str(HMOCK), "omctl"] + list(args),
                              cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=CLI_TIMEOUT)
    except subprocess.TimeoutExpired as e:
        pytest.fail("omctl did not finish in %ss: %r" % (CLI_TIMEOUT, e.output))


def _mock(key, path, body):
    return (
        "- key: %s\n  kind: Behavior\n  expect:\n    http:\n      method: GET\n"
        "      path: %s\n  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n          Content-Type: text/plain\n"
        "        body: '%s'\n" % (key, path, body)
    )


def _make_dir(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def _eventually(fn, timeout=RELOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        val = fn()
        if val or time.monotonic() > deadline:
            return val
        time.sleep(0.2)


def _wait_port(port, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _admin_keys(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", "/api/v1/templates")
        resp = conn.getresponse()
        return [m.get("key") for m in json.loads(resp.read())]
    finally:
        conn.close()


# ------------------------------------------------------------------ fake admin


class FakeAdmin:
    def __init__(self, status=200):
        self.requests = []
        self.status = status
        rec = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                rec.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                })
                st = rec.status
                if st == 204:
                    self.send_response(204)
                    self.end_headers()
                    return
                out = b"[]"
                self.send_response(st)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def __getattr__(self, name):
                if name.startswith("do_"):
                    return self._any
                raise AttributeError(name)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = "http://127.0.0.1:%d" % self.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_admin():
    admins = []

    def make(status=200):
        a = FakeAdmin(status)
        admins.append(a)
        return a

    yield make
    for a in admins:
        a.close()


def _payload_keys(body):
    keys = []
    for doc in pyyaml.safe_load_all(body.decode("utf-8")):
        items = doc if isinstance(doc, list) else [doc]
        keys.extend(m.get("key") for m in items if isinstance(m, dict))
    return keys


# ------------------------------------------------------------------ push (fake server)


def test_push_base_request_shape(tmp_path, fake_admin):
    admin = fake_admin(200)
    d = _make_dir(tmp_path / "tpl", {
        "a.yaml": _mock("one", "/one", "1"),
        "sub/deeper/b.yml": _mock("two", "/two", "2"),
        "notes.txt": "not yaml at all: [",
    })
    r = omctl(["push", "-d", str(d), "-u", admin.url], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert len(admin.requests) == 1
    req = admin.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/api/v1/templates"
    assert req["headers"].get("content-type", "").split(";")[0].strip() == "application/yaml"
    assert sorted(_payload_keys(req["body"])) == ["one", "two"]


def test_push_set_key_request_shape(tmp_path, fake_admin):
    admin = fake_admin(200)
    d = _make_dir(tmp_path / "tpl", {"a.yaml": _mock("one", "/one", "1")})
    r = omctl(["push", "--directory", str(d), "--url", admin.url,
               "--set-key", "myset"], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert len(admin.requests) == 1
    req = admin.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/api/v1/template_sets/myset"
    assert req["headers"].get("content-type", "").split(";")[0].strip() == "application/yaml"
    assert _payload_keys(req["body"]) == ["one"]


def test_push_default_directory(tmp_path, fake_admin):
    admin = fake_admin(200)
    _make_dir(tmp_path / "demo_templates", {"x/demo.yaml": _mock("demo", "/demo", "d")})
    r = omctl(["push", "-u", admin.url], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert len(admin.requests) == 1
    assert admin.requests[0]["path"] == "/api/v1/templates"
    assert _payload_keys(admin.requests[0]["body"]) == ["demo"]


# ------------------------------------------------------------------ delete (fake server)


def test_delete_request_shape(tmp_path, fake_admin):
    admin = fake_admin(204)
    r = omctl(["delete", "-u", admin.url, "-k", "gone"], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert len(admin.requests) == 1
    assert admin.requests[0]["method"] == "DELETE"
    assert admin.requests[0]["path"] == "/api/v1/template_sets/gone"


def test_delete_long_flags(tmp_path, fake_admin):
    admin = fake_admin(204)
    r = omctl(["delete", "--url", admin.url, "--set-key", "s2"], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert [q["path"] for q in admin.requests] == ["/api/v1/template_sets/s2"]


def test_delete_non_204_fails(tmp_path, fake_admin):
    admin = fake_admin(500)
    r = omctl(["delete", "-u", admin.url, "-k", "x"], tmp_path, tmp_path)
    assert r.returncode != 0


def test_delete_requires_set_key(tmp_path, fake_admin):
    admin = fake_admin(204)
    r = omctl(["delete", "-u", admin.url], tmp_path, tmp_path)
    assert r.returncode != 0
    assert admin.requests == []


# ------------------------------------------------------------------ end to end


def test_push_and_delete_against_real_server(start_server, tmp_path):
    srv = start_server({"mocks.yaml": _mock("fs", "/fs", "from-fs")}, env=MEM_ENV)
    assert _wait_port(srv.admin_port), srv.log_text()
    url = "http://127.0.0.1:%d" % srv.admin_port

    base_dir = _make_dir(tmp_path / "base", {
        "a.yaml": _mock("pushed-a", "/pa", "A"),
        "nested/b.yaml": _mock("pushed-b", "/pb", "B"),
    })
    r = omctl(["push", "-d", str(base_dir), "-u", url], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _eventually(lambda: srv.get("/pa").text == "A"), srv.log_text()
    assert _eventually(lambda: srv.get("/pb").text == "B"), srv.log_text()
    keys = _admin_keys(srv.admin_port)
    assert "pushed-a" in keys and "pushed-b" in keys

    set_dir = _make_dir(tmp_path / "set", {"s.yaml": _mock("set-mock", "/sm", "S")})
    r = omctl(["push", "-d", str(set_dir), "-u", url, "-k", "team"], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _eventually(lambda: srv.get("/sm").text == "S"), srv.log_text()

    r = omctl(["delete", "-u", url, "-k", "team"], tmp_path, tmp_path)
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert _eventually(lambda: srv.get("/sm").status == 404), srv.log_text()
    assert srv.get("/pa").text == "A"
    assert srv.get("/fs").text == "from-fs"
