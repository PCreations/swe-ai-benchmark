"""Acceptance tests for checkpoint 6: filesystem hot reload, CORS middleware
and binary file payloads (`body_from_binary_file` / `binary_file_name`) on
`reply_http` and `send_http`."""
import email.parser
import email.policy
import http.client
import http.server
import os
import threading
import time

import pytest

NO_PROXY_ENV = {
    "HTTP_PROXY": "", "http_proxy": "",
    "HTTPS_PROXY": "", "https_proxy": "",
    "ALL_PROXY": "", "all_proxy": "",
    "NO_PROXY": "*", "no_proxy": "*",
}
MEM_ENV = dict(NO_PROXY_ENV, HM_REDIS_TYPE="memory")
RELOAD_TIMEOUT = 20.0

# Invalid UTF-8, NUL bytes and template markers: must be sent untouched.
BINARY = b"\x89PNG\r\n\x1a\n\x00\x01\xff\xfe{{ .HTTPPath }}\x00\x80tail\xc3"


def _mock(key, method, path, body):
    return (
        "- key: %s\n"
        "  kind: Behavior\n"
        "  expect:\n"
        "    http:\n"
        "      method: %s\n"
        "      path: %s\n"
        "  actions:\n"
        "    - reply_http:\n"
        "        status_code: 200\n"
        "        headers:\n"
        "          Content-Type: text/plain\n"
        "        body: '%s'\n" % (key, method, path, body)
    )


def _eventually(fn, timeout=RELOAD_TIMEOUT):
    deadline = time.monotonic() + timeout
    while True:
        val = fn()
        if val or time.monotonic() > deadline:
            return val
        time.sleep(0.2)


def _write_atomic(path, content):
    """Replace a file atomically so the server never sees a partial write."""
    path = str(path)
    tmp = os.path.join(os.path.dirname(os.path.dirname(path)), ".tmp-write")
    data = content if isinstance(content, bytes) else content.encode("utf-8")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _tdir(srv):
    return srv.base_dir / "templates"


# ------------------------------------------------------------------ hot reload


def test_hot_reload_default_picks_up_edit(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "v1")}, env=MEM_ENV)
    assert srv.get("/a").text == "v1"
    _write_atomic(_tdir(srv) / "mocks.yaml", _mock("a", "GET", "/a", "v2"))
    assert _eventually(lambda: srv.get("/a").text == "v2"), srv.log_text()


def test_hot_reload_explicit_true_picks_up_new_file(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "v1")},
                       env=dict(MEM_ENV, HM_TEMPLATES_DIR_HOT_RELOAD="true"))
    assert srv.get("/b").status == 404
    sub = _tdir(srv) / "nested"
    sub.mkdir()
    _write_atomic(sub / "more.yaml", _mock("b", "GET", "/b", "new-file"))
    assert _eventually(lambda: srv.get("/b").text == "new-file"), srv.log_text()
    assert srv.get("/a").text == "v1"


def test_hot_reload_picks_up_deletion(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "v1"),
                        "other.yaml": _mock("b", "GET", "/b", "bee")}, env=MEM_ENV)
    assert srv.get("/b").text == "bee"
    os.remove(_tdir(srv) / "other.yaml")
    assert _eventually(lambda: srv.get("/b").status == 404), srv.log_text()
    assert srv.get("/a").text == "v1"


def test_hot_reload_picks_up_body_file_edit(start_server):
    yaml = (
        "- key: f\n  kind: Behavior\n  expect:\n    http:\n      method: GET\n"
        "      path: /f\n  actions:\n    - reply_http:\n        status_code: 200\n"
        "        body_from_file: bodies/f.txt\n"
    )
    srv = start_server({"mocks.yaml": yaml, "bodies/f.txt": "old-body"}, env=MEM_ENV)
    assert srv.get("/f").text == "old-body"
    _write_atomic(_tdir(srv) / "bodies" / "f.txt", "new-body")
    assert _eventually(lambda: srv.get("/f").text == "new-body"), srv.log_text()


def test_hot_reload_disabled_ignores_fs_edits(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "v1"),
                        "other.yaml": _mock("b", "GET", "/b", "bee")},
                       env=dict(MEM_ENV, HM_TEMPLATES_DIR_HOT_RELOAD="false"))
    assert srv.get("/a").text == "v1"
    _write_atomic(_tdir(srv) / "mocks.yaml", _mock("a", "GET", "/a", "v2"))
    os.remove(_tdir(srv) / "other.yaml")
    _write_atomic(_tdir(srv) / "new.yaml", _mock("c", "GET", "/c", "sea"))
    time.sleep(5)
    assert srv.get("/a").text == "v1"
    assert srv.get("/b").text == "bee"
    assert srv.get("/c").status == 404


def test_hot_reload_disabled_admin_api_still_works(start_server):
    import json
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "v1")},
                       env=dict(MEM_ENV, HM_TEMPLATES_DIR_HOT_RELOAD="false"))
    payload = json.dumps([{
        "key": "api-one", "kind": "Behavior",
        "expect": {"http": {"method": "GET", "path": "/api-one"}},
        "actions": [{"reply_http": {"status_code": 200, "body": "from-api"}}],
    }])
    deadline = time.monotonic() + 15
    status = None
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", srv.admin_port, timeout=10)
            conn.request("POST", "/api/v1/templates", body=payload,
                         headers={"Content-Type": "application/json"})
            status = conn.getresponse().status
            conn.close()
            break
        except OSError:
            time.sleep(0.2)
    assert status == 200
    assert _eventually(lambda: srv.get("/api-one").text == "from-api"), srv.log_text()
    assert srv.get("/a").text == "v1"


# ------------------------------------------------------------------ CORS

CORS = {
    "access-control-allow-origin": "*",
    "access-control-allow-methods": "*",
    "access-control-allow-headers": "*",
    "access-control-allow-credentials": "true",
}
CORS_ON = dict(MEM_ENV, HM_CORS_ENABLED="true")


def _raw_headers(port, method, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, resp.getheaders(), body
    finally:
        conn.close()


def _values(headers, name):
    return [v for k, v in headers if k.lower() == name.lower()]


def test_cors_disabled_by_default(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "x")}, env=MEM_ENV)
    r = srv.get("/a")
    assert r.status == 200
    for h in CORS:
        assert h not in r.headers
    assert srv.request("OPTIONS", "/a").status == 404
    assert srv.request("OPTIONS", "/nothing").status == 404


def test_cors_headers_on_matched_response(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "hello")}, env=CORS_ON)
    r = srv.get("/a")
    assert r.status == 200
    assert r.text == "hello"
    for k, v in CORS.items():
        assert r.headers.get(k) == v, (k, r.headers)


def test_cors_headers_on_unmatched_404(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "hello")}, env=CORS_ON)
    r = srv.get("/missing")
    assert r.status == 404
    for k, v in CORS.items():
        assert r.headers.get(k) == v, (k, r.headers)


def test_cors_unmatched_options_is_preflight(start_server):
    srv = start_server({"mocks.yaml": _mock("a", "GET", "/a", "hello")}, env=CORS_ON)
    for path in ("/a", "/anything/else"):
        r = srv.request("OPTIONS", path, headers={
            "Origin": "http://example.test",
            "Access-Control-Request-Method": "POST"})
        assert r.status == 200
        assert r.body == b""
        for k, v in CORS.items():
            assert r.headers.get(k) == v, (k, r.headers)


def test_cors_explicit_options_mock_wins(start_server):
    srv = start_server({"mocks.yaml": _mock("o", "OPTIONS", "/opt", "custom-options")},
                       env=CORS_ON)
    r = srv.request("OPTIONS", "/opt")
    assert r.status == 200
    assert r.text == "custom-options"
    assert r.headers.get("access-control-allow-origin") == "*"


def test_cors_mock_defined_headers_take_precedence(start_server):
    yaml = (
        "- key: c\n  kind: Behavior\n  expect:\n    http:\n      method: GET\n"
        "      path: /c\n  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n"
        "          Access-Control-Allow-Origin: https://only.example\n"
        "          Access-Control-Allow-Methods: GET\n"
        "          X-Other: keep\n"
        "        body: ok\n"
    )
    srv = start_server({"mocks.yaml": yaml}, env=CORS_ON)
    status, headers, body = _raw_headers(srv.port, "GET", "/c")
    assert status == 200 and body == b"ok"
    assert _values(headers, "Access-Control-Allow-Origin") == ["https://only.example"]
    assert _values(headers, "Access-Control-Allow-Methods") == ["GET"]
    assert _values(headers, "Access-Control-Allow-Headers") == ["*"]
    assert _values(headers, "Access-Control-Allow-Credentials") == ["true"]
    assert _values(headers, "X-Other") == ["keep"]


def test_cors_mock_headers_kept_when_disabled(start_server):
    yaml = (
        "- key: c\n  kind: Behavior\n  expect:\n    http:\n      method: GET\n"
        "      path: /c\n  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n"
        "          Access-Control-Allow-Origin: https://only.example\n"
        "        body: ok\n"
    )
    srv = start_server({"mocks.yaml": yaml}, env=MEM_ENV)
    status, headers, _ = _raw_headers(srv.port, "GET", "/c")
    assert status == 200
    assert _values(headers, "Access-Control-Allow-Origin") == ["https://only.example"]
    assert _values(headers, "Access-Control-Allow-Credentials") == []


# ------------------------------------------------------------------ binary reply


def _bin_server(start_server, tmp_path, yaml, binfiles, env=None):
    """Start hmock with a templates dir that also holds binary files."""
    tdir = tmp_path / "bintemplates"
    tdir.mkdir(exist_ok=True)
    (tdir / "mocks.yaml").write_text(yaml, encoding="utf-8")
    for rel, data in binfiles.items():
        p = tdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    srv = start_server({}, env=dict(MEM_ENV, HM_TEMPLATES_DIR=str(tdir), **(env or {})))
    return srv, tdir


def _bin_reply_yaml(path="/bin", file="files/data.bin", name=None, body=None,
                    content_type="application/octet-stream"):
    out = (
        "- key: bin\n  kind: Behavior\n  expect:\n    http:\n      method: GET\n"
        "      path: %s\n  actions:\n    - reply_http:\n        status_code: 200\n"
        "        headers:\n          Content-Type: %s\n"
        "        body_from_binary_file: %s\n" % (path, content_type, file)
    )
    if name is not None:
        out += "        binary_file_name: %s\n" % name
    if body is not None:
        out += "        body: '%s'\n" % body
    return out


def test_reply_binary_bytes_as_is(start_server, tmp_path):
    srv, _ = _bin_server(start_server, tmp_path, _bin_reply_yaml(),
                         {"files/data.bin": BINARY})
    r = srv.get("/bin")
    assert r.status == 200
    assert r.body == BINARY
    assert r.headers.get("content-length") == str(len(BINARY))
    assert r.headers.get("content-type") == "application/octet-stream"
    assert "content-disposition" not in r.headers


def test_reply_binary_with_file_name(start_server, tmp_path):
    srv, _ = _bin_server(start_server, tmp_path,
                         _bin_reply_yaml(name="report.pdf", content_type="application/pdf"),
                         {"files/data.bin": BINARY})
    r = srv.get("/bin")
    assert r.status == 200
    assert r.body == BINARY
    assert r.headers.get("content-disposition") == 'inline; filename="report.pdf"'


def test_reply_binary_ignored_when_body_set(start_server, tmp_path):
    srv, _ = _bin_server(start_server, tmp_path, _bin_reply_yaml(body="text-wins"),
                         {"files/data.bin": BINARY})
    r = srv.get("/bin")
    assert r.status == 200
    assert r.text == "text-wins"


def test_reply_binary_large_file(start_server, tmp_path):
    data = bytes(range(256)) * 1024  # 256 KiB
    srv, _ = _bin_server(start_server, tmp_path, _bin_reply_yaml(),
                         {"files/data.bin": data})
    r = srv.get("/bin")
    assert r.status == 200
    assert r.headers.get("content-length") == str(len(data))
    assert r.body == data


def test_reply_binary_snapshot_stable_without_hot_reload(start_server, tmp_path):
    srv, tdir = _bin_server(start_server, tmp_path, _bin_reply_yaml(),
                            {"files/data.bin": BINARY},
                            env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert srv.get("/bin").body == BINARY
    (tdir / "files" / "data.bin").write_bytes(b"changed-on-disk")
    time.sleep(3)
    r = srv.get("/bin")
    assert r.body == BINARY
    assert r.headers.get("content-length") == str(len(BINARY))


# ------------------------------------------------------------------ binary send_http


class RawReceiver:
    def __init__(self):
        self.requests = []
        rec = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _read(self):
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    out = b""
                    while True:
                        size = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                        if size == 0:
                            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                                pass
                            return out
                        out += self.rfile.read(size)
                        self.rfile.readline()
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _any(self):
                body = self._read()
                rec.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                })
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def __getattr__(self, name):
                if name.startswith("do_"):
                    return self._any
                raise AttributeError(name)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def wait(self, count=1, timeout=10.0):
        deadline = time.monotonic() + timeout
        while len(self.requests) < count and time.monotonic() < deadline:
            time.sleep(0.05)
        return list(self.requests)

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def raw_receiver():
    r = RawReceiver()
    yield r
    r.close()


def _send_yaml(port, method, file="files/up.bin", name=None, headers=None):
    out = (
        "- key: s\n  kind: Behavior\n  expect:\n    http:\n      method: POST\n"
        "      path: /trigger\n  actions:\n"
        "    - send_http:\n        url: 'http://127.0.0.1:%d/upload'\n"
        "        method: %s\n        body_from_binary_file: %s\n" % (port, method, file)
    )
    if name is not None:
        out += "        binary_file_name: %s\n" % name
    if headers:
        out += "        headers:\n"
        for k, v in headers.items():
            out += "          %s: '%s'\n" % (k, v)
    out += "    - reply_http:\n        status_code: 200\n        body: done\n"
    return out


def _file_parts(req):
    ctype = req["headers"].get("content-type", "")
    assert ctype.lower().startswith("multipart/form-data"), ctype
    raw = b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + req["body"]
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    assert msg.is_multipart()
    return [p for p in msg.iter_parts() if p.get_param("name", header="content-disposition") == "file"]


def test_send_http_post_binary_multipart_with_name(start_server, tmp_path, raw_receiver):
    srv, _ = _bin_server(start_server, tmp_path,
                         _send_yaml(raw_receiver.port, "POST", name="photo.png"),
                         {"files/up.bin": BINARY})
    assert srv.request("POST", "/trigger", body=b"x").text == "done"
    reqs = raw_receiver.wait(1)
    assert len(reqs) == 1, srv.log_text()
    assert reqs[0]["method"] == "POST"
    assert reqs[0]["path"] == "/upload"
    parts = _file_parts(reqs[0])
    assert len(parts) == 1
    part = parts[0]
    assert part.get_filename() == "photo.png"
    assert part.get_content_type() == "application/octet-stream"
    assert part.get_payload(decode=True) == BINARY


def test_send_http_post_binary_default_filename(start_server, tmp_path, raw_receiver):
    srv, _ = _bin_server(start_server, tmp_path,
                         _send_yaml(raw_receiver.port, "POST", file="files/deep/blob.dat"),
                         {"files/deep/blob.dat": BINARY})
    assert srv.request("POST", "/trigger", body=b"x").text == "done"
    reqs = raw_receiver.wait(1)
    assert len(reqs) == 1, srv.log_text()
    parts = _file_parts(reqs[0])
    assert len(parts) == 1
    assert parts[0].get_filename() == "blob.dat"
    assert parts[0].get_payload(decode=True) == BINARY


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_send_http_non_post_binary_raw_body(start_server, tmp_path, raw_receiver, method):
    srv, _ = _bin_server(start_server, tmp_path,
                         _send_yaml(raw_receiver.port, method, name="ignored.bin"),
                         {"files/up.bin": BINARY})
    assert srv.request("POST", "/trigger", body=b"x").text == "done"
    reqs = raw_receiver.wait(1)
    assert len(reqs) == 1, srv.log_text()
    assert reqs[0]["method"] == method
    assert reqs[0]["body"] == BINARY
    assert not reqs[0]["headers"].get("content-type", "").startswith("multipart/")
