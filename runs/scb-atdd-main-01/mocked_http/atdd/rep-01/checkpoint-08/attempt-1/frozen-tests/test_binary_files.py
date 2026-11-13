"""Acceptance tests: binary file payloads for reply_http and send_http."""
import email.parser
import email.policy
import http.client
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import start_server

BINARY = bytes(range(256)) + b"\x00\xff{{ .HTTPBody }}\r\n\x89PNG" + bytes(range(255, -1, -1))


def raw_request(server, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, resp.getheaders(), data
    finally:
        conn.close()


def _hdr(headers, name):
    vals = [v for k, v in headers if k.lower() == name.lower()]
    return vals


def _reply_mock(key, path, reply, method="GET"):
    r = {"status_code": 200}
    r.update(reply)
    return {"key": key, "expect": {"http": {"method": method, "path": path}},
            "actions": [{"reply_http": r}]}


@pytest.fixture
def binsrv(tmp_path):
    servers = []

    def _start(mocks, binaries, env_extra=None):
        tdir = tmp_path / "templates"
        for name, data in binaries.items():
            p = tdir / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        s = start_server(tmp_path, {"mocks.yaml": json.dumps(mocks)}, env_extra)
        servers.append(s)
        return s

    yield _start
    for s in servers:
        s.stop()


# ---------------------------------------------------------------------------
# reply_http
# ---------------------------------------------------------------------------

def test_reply_binary_file_bytes_as_is(binsrv):
    s = binsrv([_reply_mock("bin", "/bin", {
        "headers": {"Content-Type": "application/octet-stream"},
        "body_from_binary_file": "files/blob.bin",
    }, method="POST")], {"files/blob.bin": BINARY})
    status, headers, data = raw_request(s, "POST", "/bin", body=b"injected")
    assert status == 200
    assert data == BINARY  # not template-rendered, not re-encoded
    assert _hdr(headers, "Content-Length") == [str(len(BINARY))]
    assert _hdr(headers, "Content-Type") == ["application/octet-stream"]
    assert _hdr(headers, "Content-Disposition") == []


def test_reply_binary_file_name_sets_content_disposition(binsrv):
    s = binsrv([_reply_mock("bin", "/report", {
        "headers": {"Content-Type": "application/pdf"},
        "body_from_binary_file": "report.pdf",
        "binary_file_name": "my-report.pdf",
    })], {"report.pdf": b"%PDF-1.4\n\x00\x01\x02\xfe\xff"})
    status, headers, data = raw_request(s, "GET", "/report")
    assert status == 200
    assert data == b"%PDF-1.4\n\x00\x01\x02\xfe\xff"
    assert _hdr(headers, "Content-Disposition") == ['inline; filename="my-report.pdf"']
    assert _hdr(headers, "Content-Length") == [str(len(data))]


def test_reply_body_takes_precedence_over_binary_file(binsrv):
    s = binsrv([
        _reply_mock("inline", "/inline", {
            "headers": {"Content-Type": "text/plain"},
            "body": "inline body", "body_from_binary_file": "b.bin"}),
        _reply_mock("empty", "/empty", {
            "headers": {"Content-Type": "application/octet-stream"},
            "body": "", "body_from_binary_file": "b.bin"}),
    ], {"b.bin": b"\x00\x01BIN\xff"})
    status, _, data = raw_request(s, "GET", "/inline")
    assert (status, data) == (200, b"inline body")
    status, headers, data = raw_request(s, "GET", "/empty")
    assert (status, data) == (200, b"\x00\x01BIN\xff")
    assert _hdr(headers, "Content-Length") == ["6"]


def test_reply_binary_file_snapshot_stable_without_hot_reload(binsrv, tmp_path):
    s = binsrv([_reply_mock("bin", "/bin", {
        "headers": {"Content-Type": "application/octet-stream"},
        "body_from_binary_file": "snap.bin",
    })], {"snap.bin": b"\x01original\x02"},
        env_extra={"HM_TEMPLATES_DIR_HOT_RELOAD": "false",
                   "HM_ADMIN_RELOAD_INTERVAL": "0.2"})
    assert raw_request(s, "GET", "/bin")[2] == b"\x01original\x02"
    (tmp_path / "templates" / "snap.bin").write_bytes(b"\x03changed-and-longer\x04")
    time.sleep(2)
    status, headers, data = raw_request(s, "GET", "/bin")
    assert (status, data) == (200, b"\x01original\x02")
    assert _hdr(headers, "Content-Length") == [str(len(b"\x01original\x02"))]


# ---------------------------------------------------------------------------
# send_http
# ---------------------------------------------------------------------------

class Receiver:
    def __init__(self):
        self.requests = []
        self.cond = threading.Condition()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _any(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n > 0 else b""
                with outer.cond:
                    outer.requests.append({
                        "method": self.command, "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    })
                    outer.cond.notify_all()
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _any

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def wait(self, n, timeout=10):
        deadline = time.monotonic() + timeout
        with self.cond:
            while len(self.requests) < n:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return list(self.requests)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def _send_mock(url, method, extra, headers=None):
    spec = {"url": url, "method": method}
    if headers:
        spec["headers"] = headers
    spec.update(extra)
    return {"key": "trigger", "expect": {"http": {"method": "POST", "path": "/go"}},
            "actions": [{"send_http": spec},
                        {"reply_http": {"status_code": 200,
                                        "headers": {"Content-Type": "text/plain"},
                                        "body": "done"}}]}


def _parse_multipart(req):
    ctype = req["headers"]["content-type"]
    assert ctype.lower().startswith("multipart/form-data")
    raw = b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + req["body"]
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    assert msg.is_multipart()
    return list(msg.iter_parts())


def _file_part(parts):
    for p in parts:
        if p.get_param("name", header="content-disposition") == "file":
            return p
    raise AssertionError("no form field named 'file': %r" % [str(p) for p in parts])


def test_send_http_post_binary_multipart_with_name(binsrv, receiver):
    s = binsrv([_send_mock("http://127.0.0.1:%d/upload" % receiver.port, "POST", {
        "body_from_binary_file": "up/data.bin",
        "binary_file_name": "custom.dat",
    })], {"up/data.bin": BINARY})
    status, _, data = raw_request(s, "POST", "/go", body=b"")
    assert (status, data) == (200, b"done")
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["method"] == "POST"
    assert reqs[0]["path"] == "/upload"
    part = _file_part(_parse_multipart(reqs[0]))
    assert part.get_param("filename", header="content-disposition") == "custom.dat"
    assert part.get_content_type() == "application/octet-stream"
    assert part.get_payload(decode=True) == BINARY


def test_send_http_post_binary_multipart_default_filename(binsrv, receiver):
    s = binsrv([_send_mock("http://127.0.0.1:%d/upload" % receiver.port, "POST", {
        "body_from_binary_file": "nested/dir/image.png",
    })], {"nested/dir/image.png": b"\x89PNG\r\n\x1a\n\x00\x00binary"})
    assert raw_request(s, "POST", "/go", body=b"")[0] == 200
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    part = _file_part(_parse_multipart(reqs[0]))
    assert part.get_param("filename", header="content-disposition") == "image.png"
    assert part.get_payload(decode=True) == b"\x89PNG\r\n\x1a\n\x00\x00binary"


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_send_http_non_post_binary_raw_body(binsrv, receiver, method):
    s = binsrv([_send_mock("http://127.0.0.1:%d/raw" % receiver.port, method, {
        "body_from_binary_file": "raw.bin",
        "binary_file_name": "ignored.bin",
    }, headers={"Content-Type": "application/octet-stream"})], {"raw.bin": BINARY})
    assert raw_request(s, "POST", "/go", body=b"")[0] == 200
    reqs = receiver.wait(1)
    assert len(reqs) == 1
    assert reqs[0]["method"] == method
    assert reqs[0]["path"] == "/raw"
    assert reqs[0]["body"] == BINARY
    assert not reqs[0]["headers"].get("content-type", "").startswith("multipart/")
