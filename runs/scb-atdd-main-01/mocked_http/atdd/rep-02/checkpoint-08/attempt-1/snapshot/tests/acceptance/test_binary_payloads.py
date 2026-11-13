"""Acceptance tests: binary file payloads on reply_http and send_http."""
import email.parser
import email.policy
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

# Contains NUL, high bytes, invalid UTF-8 and template-looking text.
BLOB = b"\x89PNG\r\n\x1a\n\x00\x01\x02\xff\xfe{{ .HTTPPath }}\x80\x81 end\x00"


def yaml_of(*behaviors):
    return json.dumps(list(behaviors), indent=2) + "\n"


def boot(start_server, tmp_path, mocks, binaries, env=None):
    """Write binary files into the templates dir before the server starts."""
    base = tmp_path / "bin_run"
    tdir = base / "mocks"
    tdir.mkdir(parents=True)
    for rel, data in binaries.items():
        p = tdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return start_server({"m.yaml": yaml_of(*mocks)}, env=env, reuse_base=base)


def reply_mock(key, path, **reply):
    r = {"status_code": 200}
    r.update(reply)
    return {"key": key, "expect": {"http": {"method": "GET", "path": path}},
            "actions": [{"reply_http": r}]}


# ---------------------------------------------------------------------------
# reply_http
# ---------------------------------------------------------------------------


def test_reply_binary_file_bytes_as_is(start_server, tmp_path):
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/bin", body_from_binary_file="files/blob.bin",
                         headers={"Content-Type": "application/octet-stream"})],
             {"files/blob.bin": BLOB})
    r = s.get("/bin")
    assert r.status == 200
    assert r.body == BLOB  # not template-rendered, not re-encoded
    assert r.headers.get("content-length") == str(len(BLOB))
    assert r.headers.get("content-type") == "application/octet-stream"
    assert "content-disposition" not in r.headers


def test_reply_binary_file_with_filename(start_server, tmp_path):
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/img", body_from_binary_file="img.png",
                         binary_file_name="picture.png",
                         headers={"Content-Type": "image/png"})],
             {"img.png": BLOB})
    r = s.get("/img")
    assert r.status == 200
    assert r.body == BLOB
    assert r.headers.get("content-length") == str(len(BLOB))
    assert r.headers.get("content-disposition") == 'inline; filename="picture.png"'


def test_reply_body_wins_over_binary_when_non_empty(start_server, tmp_path):
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/b", body="text-body", body_from_binary_file="blob.bin",
                         headers={"Content-Type": "text/plain"})],
             {"blob.bin": BLOB})
    r = s.get("/b")
    assert r.status == 200
    assert r.text == "text-body"


def test_reply_binary_used_when_body_empty(start_server, tmp_path):
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/b", body="", body_from_binary_file="blob.bin")],
             {"blob.bin": BLOB})
    r = s.get("/b")
    assert r.status == 200
    assert r.body == BLOB


def test_reply_binary_snapshot_stable_without_reload(start_server, tmp_path):
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/b", body_from_binary_file="blob.bin")],
             {"blob.bin": BLOB}, env={"HM_TEMPLATES_DIR_HOT_RELOAD": "false"})
    assert s.get("/b").body == BLOB
    (s.base / "mocks" / "blob.bin").write_bytes(b"changed-content")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        r = s.get("/b")
        assert r.body == BLOB
        assert r.headers.get("content-length") == str(len(BLOB))
        time.sleep(0.2)


def test_reply_binary_large_file(start_server, tmp_path):
    data = bytes(range(256)) * 4096  # 1 MiB
    s = boot(start_server, tmp_path,
             [reply_mock("b", "/big", body_from_binary_file="big.bin")],
             {"big.bin": data})
    r = s.get("/big")
    assert r.status == 200
    assert r.headers.get("content-length") == str(len(data))
    assert r.body == data


# ---------------------------------------------------------------------------
# send_http
# ---------------------------------------------------------------------------


class RawReceiver:
    def __init__(self):
        self.q = queue.Queue()
        rq = self.q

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
                out = b"ack"
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def next(self, timeout=10.0):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            pytest.fail("no outbound request received")

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def raw_receiver():
    r = RawReceiver()
    yield r
    r.close()


def send_mock(send):
    return {"key": "t", "expect": {"http": {"method": "POST", "path": "/t"}},
            "actions": [{"send_http": send},
                        {"reply_http": {"status_code": 200, "body": "sent"}}]}


def parse_multipart(got):
    ctype = got["headers"].get("content-type", "")
    assert ctype.lower().startswith("multipart/form-data"), ctype
    raw = b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + got["body"]
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
    assert msg.is_multipart()
    return list(msg.iter_parts())


def file_part(parts):
    for p in parts:
        if p.get_param("name", header="content-disposition") == "file":
            return p
    pytest.fail("no multipart part named 'file'")


def test_send_http_post_binary_multipart_with_name(start_server, tmp_path, raw_receiver):
    s = boot(start_server, tmp_path,
             [send_mock({"url": raw_receiver.base + "/upload", "method": "POST",
                         "body_from_binary_file": "files/blob.bin",
                         "binary_file_name": "report.pdf"})],
             {"files/blob.bin": BLOB})
    assert s.request("POST", "/t", body=b"x").text == "sent"
    got = raw_receiver.next()
    assert got["method"] == "POST"
    assert got["path"] == "/upload"
    p = file_part(parse_multipart(got))
    assert p.get_filename() == "report.pdf"
    assert p.get_content_type() == "application/octet-stream"
    assert p.get_payload(decode=True) == BLOB


def test_send_http_post_binary_multipart_default_name(start_server, tmp_path, raw_receiver):
    s = boot(start_server, tmp_path,
             [send_mock({"url": raw_receiver.base + "/upload", "method": "POST",
                         "body_from_binary_file": "files/data.bin"})],
             {"files/data.bin": BLOB})
    assert s.request("POST", "/t", body=b"x").text == "sent"
    got = raw_receiver.next()
    p = file_part(parse_multipart(got))
    assert p.get_filename() == "data.bin"
    assert p.get_payload(decode=True) == BLOB


@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_send_http_non_post_binary_raw_body(start_server, tmp_path, raw_receiver, method):
    s = boot(start_server, tmp_path,
             [send_mock({"url": raw_receiver.base + "/raw", "method": method,
                         "headers": {"Content-Type": "application/octet-stream"},
                         "body_from_binary_file": "blob.bin",
                         "binary_file_name": "ignored.bin"})],
             {"blob.bin": BLOB})
    assert s.request("POST", "/t", body=b"x").text == "sent"
    got = raw_receiver.next()
    assert got["method"] == method
    assert got["path"] == "/raw"
    assert got["body"] == BLOB
    assert not got["headers"].get("content-type", "").startswith("multipart/")
