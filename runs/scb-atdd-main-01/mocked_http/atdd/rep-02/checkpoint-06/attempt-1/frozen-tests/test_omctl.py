"""Acceptance tests: omctl admin CLI.

The CLI is reached through the program entry point: ``python hmock.py omctl <command> ...``.
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HMOCK = ROOT / "hmock.py"
CLI_TIMEOUT = 30
RELOAD_TIMEOUT = 15.0


def omctl(*args, cwd=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HM_")}
    return subprocess.run([sys.executable, str(HMOCK), "omctl", *args], cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=CLI_TIMEOUT)


def mock(key, path, body):
    return {"key": key, "expect": {"http": {"method": "GET", "path": path}},
            "actions": [{"reply_http": {"status_code": 200,
                                        "headers": {"Content-Type": "text/plain"},
                                        "body": body}}]}


def yaml_text(*mocks):
    # JSON is valid YAML; avoids a test-side YAML dependency.
    return json.dumps(list(mocks), indent=2) + "\n"


def write_dir(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root


ALL_KEYS = ["a", "b", "c", "x", "demo"]


def keys_in_payload(raw):
    """Keys (from ALL_KEYS, prefixed with 'omk_') whose marker appears in the payload."""
    text = raw.decode("utf-8")
    return [k for k in ALL_KEYS if f"omk_{k}_" in text]


class FakeAdmin:
    def __init__(self, status=None):
        self.q = queue.Queue()
        self.status = status
        rq, me = self.q, self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                rq.put({"method": self.command, "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body})
                st = me.status or (204 if self.command == "DELETE" else 200)
                out = b"" if st == 204 else b"[]"
                self.send_response(st)
                if st != 204:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = do_DELETE = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def next(self, timeout=5.0):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            pytest.fail("omctl sent no request")

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_admin():
    f = FakeAdmin()
    yield f
    f.close()


def wait_body(s, path, status, text=None):
    deadline = time.monotonic() + RELOAD_TIMEOUT
    while True:
        r = s.get(path)
        if r.status == status and (text is None or r.text == text):
            return r
        if time.monotonic() > deadline:
            assert (r.status, r.text) == (status, text), path
        time.sleep(0.1)


# ---------------------------------------------------------------------------
# Wire format against a fake admin server
# ---------------------------------------------------------------------------


def test_push_base_collection_request(tmp_path, fake_admin):
    d = write_dir(tmp_path / "tpl", {
        "a.yaml": yaml_text(mock("omk_a_", "/a", "A")),
        "nested/deeper/b.yml": yaml_text(mock("omk_b_", "/b", "B"), mock("omk_c_", "/c", "C")),
    })
    res = omctl("push", "-d", str(d), "-u", fake_admin.url)
    assert res.returncode == 0, res.stderr.decode()
    got = fake_admin.next()
    assert got["method"] == "POST"
    assert got["path"] == "/api/v1/templates"
    assert got["headers"].get("content-type", "").split(";")[0].strip() == "application/yaml"
    assert sorted(keys_in_payload(got["body"])) == ["a", "b", "c"]


def test_push_long_flags_and_set_key(tmp_path, fake_admin):
    d = write_dir(tmp_path / "tpl", {"x.yaml": yaml_text(mock("omk_x_", "/x", "X"))})
    res = omctl("push", "--directory", str(d), "--url", fake_admin.url, "--set-key", "team1")
    assert res.returncode == 0, res.stderr.decode()
    got = fake_admin.next()
    assert got["method"] == "POST"
    assert got["path"] == "/api/v1/template_sets/team1"
    assert got["headers"].get("content-type", "").split(";")[0].strip() == "application/yaml"
    assert keys_in_payload(got["body"]) == ["x"]


def test_push_short_set_key(tmp_path, fake_admin):
    d = write_dir(tmp_path / "tpl", {"x.yaml": yaml_text(mock("omk_x_", "/x", "X"))})
    res = omctl("push", "-d", str(d), "-u", fake_admin.url, "-k", "s2")
    assert res.returncode == 0, res.stderr.decode()
    assert fake_admin.next()["path"] == "/api/v1/template_sets/s2"


def test_push_default_directory(tmp_path, fake_admin):
    write_dir(tmp_path / "demo_templates", {"d.yaml": yaml_text(mock("omk_demo_", "/demo", "D"))})
    res = omctl("push", "-u", fake_admin.url, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr.decode()
    got = fake_admin.next()
    assert got["path"] == "/api/v1/templates"
    assert keys_in_payload(got["body"]) == ["demo"]


def test_delete_request(fake_admin):
    res = omctl("delete", "-u", fake_admin.url, "-k", "team1")
    assert res.returncode == 0, res.stderr.decode()
    got = fake_admin.next()
    assert got["method"] == "DELETE"
    assert got["path"] == "/api/v1/template_sets/team1"


def test_delete_long_flags(fake_admin):
    res = omctl("delete", "--url", fake_admin.url, "--set-key", "other")
    assert res.returncode == 0, res.stderr.decode()
    assert fake_admin.next()["path"] == "/api/v1/template_sets/other"


def test_delete_requires_set_key(fake_admin):
    res = omctl("delete", "-u", fake_admin.url)
    assert res.returncode != 0
    assert fake_admin.q.empty()


def test_delete_non_204_is_failure():
    f = FakeAdmin(status=500)
    try:
        res = omctl("delete", "-u", f.url, "-k", "team1")
        assert res.returncode != 0
        assert f.next()["method"] == "DELETE"
    finally:
        f.close()


# ---------------------------------------------------------------------------
# End to end against a running hmock
# ---------------------------------------------------------------------------


def test_push_base_end_to_end(start_server, tmp_path):
    s = start_server({}, wait_admin=True)
    d = write_dir(tmp_path / "tpl", {
        "one.yaml": yaml_text(mock("one", "/one", "first")),
        "sub/two.yaml": yaml_text(mock("two", "/two", "second")),
    })
    res = omctl("push", "-d", str(d), "-u", f"http://127.0.0.1:{s.admin_port}")
    assert res.returncode == 0, res.stderr.decode()
    wait_body(s, "/one", 200, "first")
    wait_body(s, "/two", 200, "second")
    r = s.request("GET", "/api/v1/templates", port=s.admin_port)
    keys = [m.get("key") for m in json.loads(r.body)]
    assert "one" in keys and "two" in keys


def test_push_set_then_delete_end_to_end(start_server, tmp_path):
    s = start_server({}, wait_admin=True)
    url = f"http://127.0.0.1:{s.admin_port}"
    d = write_dir(tmp_path / "tpl", {"s.yaml": yaml_text(mock("s", "/s", "in-set"))})
    res = omctl("push", "-d", str(d), "-u", url, "-k", "myset")
    assert res.returncode == 0, res.stderr.decode()
    wait_body(s, "/s", 200, "in-set")
    res = omctl("delete", "-u", url, "-k", "myset")
    assert res.returncode == 0, res.stderr.decode()
    wait_body(s, "/s", 404)
