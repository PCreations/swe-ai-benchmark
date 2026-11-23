"""Acceptance tests for checkpoint 6: filesystem hot reload, CORS, binary
file payloads (``body_from_binary_file`` on ``reply_http``/``send_http``)
and the ``omctl`` admin CLI.

``omctl`` is invoked as ``python omctl.py ...`` when an ``omctl.py`` (or an
``omctl`` script) exists next to ``hmock.py``; otherwise as
``python hmock.py omctl ...``.
"""
import email.parser
import email.policy
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WAIT = 20.0
# How long to observe that a disabled hot reload really ignores fs edits.
QUIET = 4.0
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "*",
    "Access-Control-Allow-Headers": "*",
    "Access-Control-Allow-Credentials": "true",
}
BINARY = bytes(range(256)) + b"{{ .HTTPPath }}\r\n\x00end"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def _mock(key, path, body, method="GET", status=200, headers=None, extra=None):
    h = {"Content-Type": "text/plain"}
    if headers:
        h.update(headers)
    reply = {"status_code": status, "headers": h, "body": body}
    if extra:
        reply.update(extra)
    return {"key": key, "expect": {"http": {"method": method, "path": path}},
            "actions": [{"reply_http": reply}]}


def _file(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def _poll(srv, path, pred, method="GET", timeout=WAIT):
    deadline = time.monotonic() + timeout
    while True:
        r = srv.request(method, path)
        if pred(r) or time.monotonic() > deadline:
            return r
        time.sleep(0.2)


def _stays(srv, path, pred, duration=QUIET):
    """Assert pred(response) holds for every poll over `duration` seconds."""
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        r = srv.request("GET", path)
        assert pred(r), (r.status, r.body)
        time.sleep(0.25)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-write")
    tmp.write_text(text)
    os.replace(tmp, path)


class Capture:
    def __init__(self, status=200):
        self.requests = []
        self.cond = threading.Condition()
        cap = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                entry = {"method": self.command, "path": self.path,
                         "headers": {k.lower(): v for k, v in self.headers.items()},
                         "body": body}
                code = status
                self.send_response(code)
                self.send_header("Content-Length", "0")
                self.end_headers()
                with cap.cond:
                    cap.requests.append(entry)
                    cap.cond.notify_all()

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        ThreadingHTTPServer.daemon_threads = True
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def wait_for(self, count, timeout=WAIT):
        deadline = time.monotonic() + timeout
        with self.cond:
            while len(self.requests) < count:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return list(self.requests)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def capture():
    c = Capture()
    yield c
    c.close()


@pytest.fixture
def failing_capture():
    c = Capture(status=500)
    yield c
    c.close()


def _multipart_parts(headers, body):
    raw = ("Content-Type: %s\r\n\r\n" % headers["content-type"]).encode() + body
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    assert msg.is_multipart()
    return list(msg.iter_parts())


def _omctl(*args, cwd=None):
    if (ROOT / "omctl.py").exists():
        cmd = [sys.executable, str(ROOT / "omctl.py")]
    elif (ROOT / "omctl").exists():
        cmd = [sys.executable, str(ROOT / "omctl")]
    else:
        cmd = [sys.executable, str(ROOT / "hmock.py"), "omctl"]
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = env["no_proxy"] = "*"
    return subprocess.run(cmd + list(args), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=30)


# --------------------------------------------------------------------------
# Hot reload
# --------------------------------------------------------------------------

def test_hot_reload_default_picks_up_new_file(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))})
    assert srv.request("GET", "/new").status == 404
    _write(srv.templates / "sub" / "new.yaml", _file(_mock("n", "/new", "NEW")))
    r = _poll(srv, "/new", lambda r: r.status == 200)
    assert (r.status, r.text) == (200, "NEW")
    assert srv.request("GET", "/a").text == "A"


def test_hot_reload_picks_up_edit(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "v1"))},
                env={"HM_TEMPLATES_DIR_HOT_RELOAD": "true"})
    assert srv.request("GET", "/a").text == "v1"
    _write(srv.templates / "a.yaml", _file(_mock("a", "/a", "v2")))
    r = _poll(srv, "/a", lambda r: r.text == "v2")
    assert (r.status, r.text) == (200, "v2")


def test_hot_reload_picks_up_deletion(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A")),
                 "b.yaml": _file(_mock("b", "/b", "B"))})
    assert srv.request("GET", "/b").status == 200
    (srv.templates / "b.yaml").unlink()
    r = _poll(srv, "/b", lambda r: r.status == 404)
    assert r.status == 404
    assert srv.request("GET", "/a").text == "A"


def test_hot_reload_disabled_ignores_fs_edits(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "v1")),
                 "b.yaml": _file(_mock("b", "/b", "B"))},
                env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert srv.request("GET", "/a").text == "v1"
    _write(srv.templates / "a.yaml", _file(_mock("a", "/a", "v2")))
    _write(srv.templates / "c.yaml", _file(_mock("c", "/c", "C")))
    (srv.templates / "b.yaml").unlink()
    deadline = time.monotonic() + QUIET
    while time.monotonic() < deadline:
        assert srv.request("GET", "/a").text == "v1"
        assert srv.request("GET", "/b").text == "B"
        assert srv.request("GET", "/c").status == 404
        time.sleep(0.25)


def test_hot_reload_disabled_admin_mutation_still_visible(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))},
                env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    srv.wait_admin()
    r = srv.admin("POST", "/api/v1/templates", body=[_mock("api", "/api", "API")])
    assert r.status in (200, 201), r.body
    r = _poll(srv, "/api", lambda r: r.status == 200)
    assert (r.status, r.text) == (200, "API")
    assert srv.request("GET", "/a").text == "A"


# --------------------------------------------------------------------------
# CORS
# --------------------------------------------------------------------------

def _assert_cors(r):
    for k, v in CORS.items():
        assert r.headers.get_all(k) == [v], (k, r.headers.get_all(k))


def test_cors_disabled_by_default(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))})
    r = srv.request("GET", "/a")
    assert r.status == 200
    for k in CORS:
        assert r.headers.get(k) is None
    r = srv.request("OPTIONS", "/a")
    assert r.status == 404
    for k in CORS:
        assert r.headers.get(k) is None


def test_cors_headers_on_matched_response(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))}, env={"HM_CORS_ENABLED": "true"})
    r = srv.request("GET", "/a", headers={"Origin": "http://example.test"})
    assert (r.status, r.text) == (200, "A")
    _assert_cors(r)


def test_cors_headers_on_unmatched_non_options(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))}, env={"HM_CORS_ENABLED": "true"})
    r = srv.request("GET", "/nope")
    assert r.status == 404
    _assert_cors(r)


def test_cors_unmatched_options_is_preflight(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A", method="POST"))},
                env={"HM_CORS_ENABLED": "true"})
    r = srv.request("OPTIONS", "/a", headers={
        "Origin": "http://example.test",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type"})
    assert r.status == 200
    assert r.body == b""
    _assert_cors(r)
    r = srv.request("OPTIONS", "/anything/else")
    assert (r.status, r.body) == (200, b"")
    _assert_cors(r)


def test_cors_explicit_options_mock_wins(hmock):
    srv = hmock({"a.yaml": _file(_mock("opt", "/a", "custom-options", method="OPTIONS",
                                       status=202))},
                env={"HM_CORS_ENABLED": "true"})
    r = srv.request("OPTIONS", "/a")
    assert (r.status, r.text) == (202, "custom-options")
    _assert_cors(r)


def test_cors_mock_defined_header_wins(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A", headers={
        "Access-Control-Allow-Origin": "http://only.example",
        "Access-Control-Allow-Credentials": "false",
    }))}, env={"HM_CORS_ENABLED": "true"})
    r = srv.request("GET", "/a")
    assert r.status == 200
    assert r.headers.get_all("Access-Control-Allow-Origin") == ["http://only.example"]
    assert r.headers.get_all("Access-Control-Allow-Credentials") == ["false"]
    assert r.headers.get_all("Access-Control-Allow-Methods") == ["*"]
    assert r.headers.get_all("Access-Control-Allow-Headers") == ["*"]


def test_cors_mock_headers_kept_when_cors_disabled(hmock):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A", headers={
        "Access-Control-Allow-Origin": "http://only.example"}))})
    r = srv.request("GET", "/a")
    assert r.headers.get_all("Access-Control-Allow-Origin") == ["http://only.example"]
    assert r.headers.get("Access-Control-Allow-Methods") is None


# --------------------------------------------------------------------------
# Binary payloads: reply_http
# --------------------------------------------------------------------------

def _binary_server(hmock, mocks, env=None, data=BINARY, name="files/blob.bin"):
    srv = hmock({"m.yaml": _file(*mocks)}, env=env, start=False)
    p = srv.templates / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    srv.start()
    return srv


def test_reply_binary_file_sent_verbatim(hmock):
    srv = _binary_server(hmock, [_mock("bin", "/bin", "", headers={
        "Content-Type": "application/octet-stream"},
        extra={"body_from_binary_file": "files/blob.bin"})])
    r = srv.request("GET", "/bin")
    assert r.status == 200
    assert r.body == BINARY
    assert r.headers.get("Content-Length") == str(len(BINARY))
    assert r.headers.get("Content-Type") == "application/octet-stream"
    assert r.headers.get("Content-Disposition") is None


def test_reply_binary_file_with_filename(hmock):
    srv = _binary_server(hmock, [_mock("bin", "/dl", "", extra={
        "body_from_binary_file": "files/blob.bin", "binary_file_name": "report.pdf"})])
    r = srv.request("GET", "/dl")
    assert r.status == 200
    assert r.body == BINARY
    assert r.headers.get("Content-Disposition") == 'inline; filename="report.pdf"'


def test_reply_body_takes_precedence_over_binary(hmock):
    srv = _binary_server(hmock, [_mock("bin", "/both", "text wins", extra={
        "body_from_binary_file": "files/blob.bin"})])
    r = srv.request("GET", "/both")
    assert (r.status, r.text) == (200, "text wins")


def test_reply_binary_file_not_template_rendered(hmock):
    data = b"hello {{ .HTTPPath }} {{ nonexistentFunc }}"
    srv = _binary_server(hmock, [_mock("bin", "/raw", "", extra={
        "body_from_binary_file": "files/blob.bin"})], data=data)
    r = srv.request("GET", "/raw")
    assert (r.status, r.body) == (200, data)


def test_reply_binary_snapshot_stable_without_hot_reload(hmock):
    srv = _binary_server(hmock, [_mock("bin", "/snap", "", extra={
        "body_from_binary_file": "files/blob.bin"})],
        env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert srv.request("GET", "/snap").body == BINARY
    (srv.templates / "files" / "blob.bin").write_bytes(b"changed")
    _stays(srv, "/snap", lambda r: r.body == BINARY)


# --------------------------------------------------------------------------
# Binary payloads: send_http
# --------------------------------------------------------------------------

def _send_mock(url, method, extra, headers=None):
    spec = {"url": url, "method": method}
    if headers:
        spec["headers"] = headers
    spec.update(extra)
    return {"key": "s", "expect": {"http": {"method": "POST", "path": "/go"}},
            "actions": [{"send_http": spec},
                        {"reply_http": {"status_code": 200, "body": "ok"}}]}


def test_send_http_post_binary_as_multipart(hmock, capture):
    srv = _binary_server(hmock, [_send_mock(capture.base + "/upload", "POST",
                                            {"body_from_binary_file": "files/blob.bin"})])
    assert srv.request("POST", "/go").status == 200
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    req = reqs[0]
    assert (req["method"], req["path"]) == ("POST", "/upload")
    assert req["headers"]["content-type"].startswith("multipart/form-data")
    parts = _multipart_parts(req["headers"], req["body"])
    assert len(parts) == 1
    part = parts[0]
    assert part.get_param("name", header="content-disposition") == "file"
    assert part.get_filename() == "blob.bin"
    assert part.get_content_type() == "application/octet-stream"
    assert part.get_payload(decode=True) == BINARY


def test_send_http_post_binary_with_custom_filename(hmock, capture):
    srv = _binary_server(hmock, [_send_mock(capture.base + "/upload", "POST", {
        "body_from_binary_file": "files/blob.bin", "binary_file_name": "photo.png"})])
    assert srv.request("POST", "/go").status == 200
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    parts = _multipart_parts(reqs[0]["headers"], reqs[0]["body"])
    assert len(parts) == 1
    assert parts[0].get_param("name", header="content-disposition") == "file"
    assert parts[0].get_filename() == "photo.png"
    assert parts[0].get_payload(decode=True) == BINARY


def test_send_http_put_binary_raw_body(hmock, capture):
    srv = _binary_server(hmock, [_send_mock(capture.base + "/raw", "PUT",
                                            {"body_from_binary_file": "files/blob.bin"})])
    assert srv.request("POST", "/go").status == 200
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    assert (reqs[0]["method"], reqs[0]["path"]) == ("PUT", "/raw")
    assert reqs[0]["body"] == BINARY
    assert not reqs[0]["headers"].get("content-type", "").startswith("multipart/")


# --------------------------------------------------------------------------
# omctl
# --------------------------------------------------------------------------

def _write_local_templates(base):
    d = base / "local_templates"
    _write(d / "one.yaml", "- key: omctl-one\n  expect:\n    http:\n      method: GET\n"
           "      path: /omctl/one\n  actions:\n    - reply_http:\n        status_code: 200\n"
           "        body: one\n")
    _write(d / "nested" / "deep" / "two.yml",
           "- key: omctl-two\n  expect:\n    http:\n      method: GET\n"
           "      path: /omctl/two\n  actions:\n    - reply_http:\n        status_code: 200\n"
           "        body: two\n")
    return d


def _payload_keys(body):
    keys = set()
    for doc in yaml.safe_load_all(body.decode("utf-8")):
        if doc is None:
            continue
        for item in (doc if isinstance(doc, list) else [doc]):
            keys.add(item["key"])
    return keys


def test_omctl_push_base_request_shape(tmp_path, capture):
    d = _write_local_templates(tmp_path)
    res = _omctl("push", "-d", str(d), "-u", capture.base, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    req = reqs[0]
    assert (req["method"], req["path"]) == ("POST", "/api/v1/templates")
    assert req["headers"]["content-type"].split(";")[0].strip() == "application/yaml"
    assert _payload_keys(req["body"]) == {"omctl-one", "omctl-two"}


def test_omctl_push_set_request_shape_long_flags(tmp_path, capture):
    d = _write_local_templates(tmp_path)
    res = _omctl("push", "--directory", str(d), "--url", capture.base,
                 "--set-key", "myset", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    assert (reqs[0]["method"], reqs[0]["path"]) == ("POST", "/api/v1/template_sets/myset")
    assert reqs[0]["headers"]["content-type"].split(";")[0].strip() == "application/yaml"
    assert _payload_keys(reqs[0]["body"]) == {"omctl-one", "omctl-two"}


def test_omctl_push_default_directory(tmp_path, capture):
    d = _write_local_templates(tmp_path)
    os.rename(d, tmp_path / "demo_templates")
    res = _omctl("push", "-u", capture.base, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    reqs = capture.wait_for(1)
    assert len(reqs) == 1
    assert reqs[0]["path"] == "/api/v1/templates"
    assert _payload_keys(reqs[0]["body"]) == {"omctl-one", "omctl-two"}


def test_omctl_push_then_mocks_served(hmock, tmp_path):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))})
    srv.wait_admin()
    d = _write_local_templates(tmp_path)
    url = "http://127.0.0.1:%d" % srv.admin_port
    res = _omctl("push", "-d", str(d), "-u", url, cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert _poll(srv, "/omctl/one", lambda r: r.status == 200).text == "one"
    assert _poll(srv, "/omctl/two", lambda r: r.status == 200).text == "two"


def test_omctl_push_set_then_delete(hmock, tmp_path):
    srv = hmock({"a.yaml": _file(_mock("a", "/a", "A"))})
    srv.wait_admin()
    d = _write_local_templates(tmp_path)
    url = "http://127.0.0.1:%d" % srv.admin_port
    res = _omctl("push", "-d", str(d), "-u", url, "-k", "s1", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert _poll(srv, "/omctl/one", lambda r: r.status == 200).text == "one"
    r = srv.admin("GET", "/api/v1/template_sets")
    assert r.status == 200
    res = _omctl("delete", "-u", url, "-k", "s1", cwd=str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert _poll(srv, "/omctl/one", lambda r: r.status == 404).status == 404
    assert _poll(srv, "/omctl/two", lambda r: r.status == 404).status == 404
    assert srv.request("GET", "/a").text == "A"


def test_omctl_delete_request_shape(tmp_path):
    cap = Capture(status=204)
    try:
        res = _omctl("delete", "--url", cap.base, "--set-key", "gone", cwd=str(tmp_path))
        assert res.returncode == 0, res.stderr
        reqs = cap.wait_for(1)
        assert len(reqs) == 1
        assert (reqs[0]["method"], reqs[0]["path"]) == ("DELETE", "/api/v1/template_sets/gone")
    finally:
        cap.close()


def test_omctl_delete_unexpected_status_fails(tmp_path, failing_capture):
    res = _omctl("delete", "-u", failing_capture.base, "-k", "x", cwd=str(tmp_path))
    assert res.returncode != 0


def test_omctl_delete_requires_set_key(tmp_path, capture):
    res = _omctl("delete", "-u", capture.base, cwd=str(tmp_path))
    assert res.returncode != 0
    assert capture.requests == []
