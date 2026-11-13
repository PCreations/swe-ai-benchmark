"""Acceptance tests: omctl admin CLI (push / delete)."""
import json
import subprocess
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from conftest import ROOT, HMOCK

RELOAD_WINDOW = 20


def omctl_cmd():
    script = ROOT / "omctl.py"
    if script.exists():
        return [sys.executable, str(script)]
    return [sys.executable, str(HMOCK), "omctl"]


def run_omctl(args, cwd):
    return subprocess.run(omctl_cmd() + list(args), cwd=str(cwd), capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=30)


class FakeAdmin:
    def __init__(self, status=200):
        self.requests = []
        self.lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                with outer.lock:
                    outer.requests.append({
                        "method": self.command, "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    })
                code = 204 if self.command == "DELETE" else status
                self.send_response(code)
                if code == 204:
                    self.end_headers()
                    return
                data = b"[]"
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.port

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def fake_admin():
    f = FakeAdmin()
    yield f
    f.close()


def _mock(key, path, body):
    return {"key": key, "expect": {"http": {"method": "GET", "path": path}},
            "actions": [{"reply_http": {"status_code": 200,
                                        "headers": {"Content-Type": "text/plain"},
                                        "body": body}}]}


def _write_dir(d, files):
    for name, content in files.items():
        p = d / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)


DIR_FILES = {
    "one.yaml": yaml.safe_dump([_mock("p1", "/p1", "pushed-one")]),
    "nested/deeper/two.yml": yaml.safe_dump([_mock("p2", "/p2", "pushed-two")]),
    "nested/three.yaml": yaml.safe_dump(_mock("p3", "/p3", "pushed-three")),
}


def _payload_keys(body):
    keys = []
    for doc in yaml.safe_load_all(body.decode("utf-8")):
        if doc is None:
            continue
        for item in (doc if isinstance(doc, list) else [doc]):
            keys.append(item["key"])
    return sorted(keys)


def _wait_until(fn, timeout=RELOAD_WINDOW):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fn():
            return True
        time.sleep(0.1)
    return fn()


# ---------------------------------------------------------------------------
# Wire-level behavior against a fake admin server
# ---------------------------------------------------------------------------

def test_push_base_request_shape(tmp_path, fake_admin):
    d = tmp_path / "mydir"
    _write_dir(d, DIR_FILES)
    r = run_omctl(["push", "-d", str(d), "-u", fake_admin.url], tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(fake_admin.requests) == 1
    req = fake_admin.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/api/v1/templates"
    assert req["headers"]["content-type"].split(";")[0].strip() == "application/yaml"
    assert _payload_keys(req["body"]) == ["p1", "p2", "p3"]


def test_push_set_key_long_flags(tmp_path, fake_admin):
    d = tmp_path / "mydir"
    _write_dir(d, DIR_FILES)
    r = run_omctl(["push", "--directory", str(d), "--url", fake_admin.url,
                   "--set-key", "myset"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(fake_admin.requests) == 1
    req = fake_admin.requests[0]
    assert req["method"] == "POST"
    assert req["path"] == "/api/v1/template_sets/myset"
    assert req["headers"]["content-type"].split(";")[0].strip() == "application/yaml"
    assert _payload_keys(req["body"]) == ["p1", "p2", "p3"]


def test_push_default_directory(tmp_path, fake_admin):
    _write_dir(tmp_path / "demo_templates", {"x.yaml": yaml.safe_dump([_mock("dx", "/dx", "x")])})
    r = run_omctl(["push", "-u", fake_admin.url], tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(fake_admin.requests) == 1
    assert fake_admin.requests[0]["path"] == "/api/v1/templates"
    assert _payload_keys(fake_admin.requests[0]["body"]) == ["dx"]


def test_delete_request_shape(tmp_path, fake_admin):
    r = run_omctl(["delete", "-u", fake_admin.url, "-k", "myset"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert len(fake_admin.requests) == 1
    assert fake_admin.requests[0]["method"] == "DELETE"
    assert fake_admin.requests[0]["path"] == "/api/v1/template_sets/myset"


def test_delete_long_flags(tmp_path, fake_admin):
    r = run_omctl(["delete", "--url", fake_admin.url, "--set-key", "other"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert [(q["method"], q["path"]) for q in fake_admin.requests] == [
        ("DELETE", "/api/v1/template_sets/other")]


def test_delete_requires_set_key(tmp_path, fake_admin):
    r = run_omctl(["delete", "-u", fake_admin.url], tmp_path)
    assert r.returncode != 0
    assert fake_admin.requests == []


# ---------------------------------------------------------------------------
# End-to-end against a running hmock admin API
# ---------------------------------------------------------------------------

def test_push_base_end_to_end(hmock, tmp_path):
    s = hmock({"fs.yaml": json.dumps([_mock("fs", "/fs", "filesystem")])})
    assert s.wait_admin()
    d = tmp_path / "push_src"
    _write_dir(d, DIR_FILES)
    r = run_omctl(["push", "-d", str(d), "-u", "http://127.0.0.1:%d" % s.admin_port], tmp_path)
    assert r.returncode == 0, r.stderr
    for path, body in (("/p1", "pushed-one"), ("/p2", "pushed-two"), ("/p3", "pushed-three")):
        assert _wait_until(lambda: s.request("GET", path)[::2] == (200, body)), path
    assert s.request("GET", "/fs")[::2] == (200, "filesystem")


def test_push_set_then_delete_end_to_end(hmock, tmp_path):
    s = hmock({"fs.yaml": json.dumps([_mock("fs", "/fs", "filesystem")])})
    assert s.wait_admin()
    url = "http://127.0.0.1:%d" % s.admin_port
    d = tmp_path / "set_src"
    _write_dir(d, {"s.yaml": textwrap.dedent("""\
        - key: s1
          expect:
            http:
              method: GET
              path: /s1
          actions:
            - reply_http:
                status_code: 201
                headers:
                  Content-Type: text/plain
                body: from-set
        """)})
    r = run_omctl(["push", "-d", str(d), "-u", url, "-k", "demo"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert _wait_until(lambda: s.request("GET", "/s1")[::2] == (201, "from-set"))
    r = run_omctl(["delete", "-u", url, "-k", "demo"], tmp_path)
    assert r.returncode == 0, r.stderr
    assert _wait_until(lambda: s.request("GET", "/s1")[0] == 404)
    assert s.request("GET", "/fs")[::2] == (200, "filesystem")
