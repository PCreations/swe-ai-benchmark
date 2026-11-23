"""Checkpoint 6: pluggable storage backends (--store / TEXTDROP_STORE) and
creation timestamps.

The object backend is exercised against an in-process fake S3-compatible
service (path-style, localhost only) that records every request.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import ENTRY, Server, free_port

NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
TS_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z")
CONTAINER = "textdrop-notes"


# ---------------------------------------------------------------- helpers


def is_html_document(text):
    lower = text.lower()
    return "<!doctype html" in lower and "<html" in lower and "</html>" in lower


def assert_status_page(resp, code):
    assert resp.status == code, (resp.status, resp.body[:300])
    assert "text/html" in (resp.header("Content-Type") or "").lower()
    assert is_html_document(resp.text)


def submit(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form("/submit", urlencode(fields))


def submit_ok(server, content, mode=None):
    r = submit(server, content, mode)
    assert r.status == 302, r.body[:300]
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    return m.group(1)


def clean_env(extra=None):
    env = dict(os.environ)
    for k in ("TEXTDROP_STORE", "TEXTDROP_HOST", "TEXTDROP_PORT", "TEXTDROP_DATA_DIR"):
        env.pop(k, None)
    # talk to the local fake object store directly, never through a proxy
    for k in list(env):
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            env.pop(k)
    if extra:
        env.update(extra)
    return env


def start_server(cwd, store=None, env_store=None):
    port = free_port()
    args = ["--host", "127.0.0.1", "--port", str(port)]
    if store is not None:
        args += ["--store", store]
    extra = {"TEXTDROP_STORE": env_store} if env_store is not None else {}
    srv = Server(port, args=args, env=clean_env(extra), tmpdir=cwd)
    return srv.start()


def run_expect_failure(cwd, store=None, env_store=None, timeout=50):
    port = free_port()
    args = [sys.executable, str(ENTRY), "--host", "127.0.0.1", "--port", str(port)]
    if store is not None:
        args += ["--store", store]
    extra = {"TEXTDROP_STORE": env_store} if env_store is not None else {}
    proc = subprocess.Popen(
        args,
        cwd=str(cwd),
        env=clean_env(extra),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=5)
        pytest.fail("server did not exit on invalid storage configuration")
    assert proc.returncode != 0, (out, err)
    assert err.strip(), "expected an error message on stderr"
    return proc.returncode, err


def slow_get(srv, path):
    # backends may retry failing calls; allow generous time
    return srv.request("GET", path, timeout=50)


def slow_submit(srv, content):
    return srv.request(
        "POST", "/submit", body=urlencode({"content": content}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=50,
    )


def parse_display_ts(text):
    found = TS_RE.findall(text)
    assert found, "no ISO 8601 UTC timestamp found in note page"
    return [datetime(*map(int, f), tzinfo=timezone.utc) for f in found]


def parse_iso(value):
    v = value.strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    dt = datetime.fromisoformat(v)
    assert dt.utcoffset() is not None and dt.utcoffset().total_seconds() == 0, value
    return dt


def fmt(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- fake S3


def _read_chunked(rfile):
    out = b""
    while True:
        line = rfile.readline().strip()
        size = int(line.split(b";")[0], 16)
        if size == 0:
            # consume trailers
            while rfile.readline().strip():
                pass
            return out
        out += rfile.read(size)
        rfile.readline()


def _decode_aws_chunked(data):
    out = b""
    pos = 0
    while pos < len(data):
        end = data.index(b"\r\n", pos)
        size = int(data[pos:end].split(b";")[0], 16)
        pos = end + 2
        if size == 0:
            break
        out += data[pos:pos + size]
        pos += size + 2
    return out


class FakeS3:
    def __init__(self, containers=(CONTAINER,), head_status=None, put_status=None,
                 get_status=None):
        self.containers = set(containers)
        self.head_status = head_status
        self.put_status = put_status
        self.get_status = get_status
        self.objects = {}
        self.requests = []
        self.lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _reply(self, code, body=b"", ctype="application/xml"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def _body(self):
                if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                    data = _read_chunked(self.rfile)
                else:
                    n = int(self.headers.get("Content-Length") or 0)
                    data = self.rfile.read(n) if n else b""
                if "aws-chunked" in (self.headers.get("Content-Encoding") or "").lower() or \
                        self.headers.get("x-amz-decoded-content-length"):
                    data = _decode_aws_chunked(data)
                return data

            def _record(self, body=b""):
                path = urlsplit(self.path).path
                with fake.lock:
                    fake.requests.append(
                        {"method": self.command, "path": path,
                         "headers": dict(self.headers.items()), "body": body}
                    )
                return path

            def _split(self, path):
                parts = path.lstrip("/").split("/", 1)
                return parts[0], (parts[1] if len(parts) > 1 else "")

            def do_HEAD(self):
                path = self._record()
                bucket, key = self._split(path)
                if not key:
                    if fake.head_status is not None:
                        return self._reply(fake.head_status)
                    return self._reply(200 if bucket in fake.containers else 404)
                with fake.lock:
                    exists = (bucket, key) in fake.objects
                self._reply(200 if exists else 404)

            def do_GET(self):
                path = self._record()
                bucket, key = self._split(path)
                if key and fake.get_status is not None:
                    return self._reply(fake.get_status, b"<Error/>")
                if not key:
                    if bucket in fake.containers:
                        return self._reply(200, b"<ListBucketResult/>")
                    return self._reply(404, b"<Error><Code>NoSuchBucket</Code></Error>")
                with fake.lock:
                    data = fake.objects.get((bucket, key))
                if data is None:
                    return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                self._reply(200, data, "application/json")

            def do_PUT(self):
                body = self._body()
                path = self._record(body)
                bucket, key = self._split(path)
                if fake.put_status is not None:
                    return self._reply(fake.put_status, b"<Error/>")
                if bucket not in fake.containers or not key:
                    return self._reply(404, b"<Error><Code>NoSuchBucket</Code></Error>")
                with fake.lock:
                    fake.objects[(bucket, key)] = body
                self.send_response(200)
                self.send_header("ETag", '"0123456789abcdef0123456789abcdef"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                body = self._body()
                self._record(body)
                self._reply(501)

            do_DELETE = do_POST

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def put_object(self, note_id, record):
        # note records live at {container}/{noteID}.json
        self.objects[(CONTAINER, f"{note_id}.json")] = json.dumps(record).encode("utf-8")

    def get_record(self, key):
        return json.loads(self.objects[(CONTAINER, key)].decode("utf-8"))

    def reqs(self, method):
        with self.lock:
            return [r for r in self.requests if r["method"] == method]

    def close(self):
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self.httpd.shutdown()
        self.httpd.server_close()


def object_spec(url, container=CONTAINER, **overrides):
    cfg = {"url": url, "key_id": "AKID00123", "key_secret": "s3cr3t", "container": container}
    cfg.update(overrides)
    return "object:" + json.dumps(cfg)


@pytest.fixture
def fake_s3():
    fakes = []

    def _make(**kw):
        f = FakeS3(**kw)
        fakes.append(f)
        return f

    yield _make
    for f in fakes:
        f.close()


@pytest.fixture
def servers():
    started = []

    def _start(cwd, store=None, env_store=None):
        srv = start_server(cwd, store=store, env_store=env_store)
        started.append(srv)
        return srv

    yield _start
    for s in started:
        s.stop()


# ---------------------------------------------------------------- startup validation


@pytest.mark.parametrize(
    "spec",
    [
        "local",                       # no ':' separator
        "nothing-here",
        "file:./data",                 # unknown type
        "s3:{}",
        "LOCAL:./data",                # case-sensitive
        "Object:{}",
        ":./data",                     # empty type
    ],
)
def test_invalid_store_spec_fails_startup(tmp_path, spec):
    run_expect_failure(tmp_path, store=spec)


@pytest.mark.parametrize(
    "config",
    [
        "",
        "not json",
        "{",
        '{"url": "http://127.0.0.1:1", "key_id": "a", "key_secret": "b", "container": "c"',
        "[]",
        '"string"',
        "null",
    ],
)
def test_object_invalid_json_fails_startup(tmp_path, config):
    run_expect_failure(tmp_path, store="object:" + config)


@pytest.mark.parametrize("missing", ["url", "key_id", "key_secret", "container"])
def test_object_missing_key_fails_startup(tmp_path, fake_s3, missing):
    s3 = fake_s3()
    cfg = {"url": s3.url, "key_id": "a", "key_secret": "b", "container": CONTAINER}
    del cfg[missing]
    run_expect_failure(tmp_path, store="object:" + json.dumps(cfg))
    assert s3.reqs("HEAD") == []


@pytest.mark.parametrize("key", ["url", "key_id", "key_secret", "container"])
@pytest.mark.parametrize("bad", [123, None, True, ["x"], {"a": "b"}])
def test_object_non_string_value_fails_startup(tmp_path, fake_s3, key, bad):
    s3 = fake_s3()
    cfg = {"url": s3.url, "key_id": "a", "key_secret": "b", "container": CONTAINER}
    cfg[key] = bad
    run_expect_failure(tmp_path, store="object:" + json.dumps(cfg))


@pytest.mark.parametrize("extra", [{"region": "us-east-1"}, {"URL": "x"}, {"extra": 1}])
def test_object_unexpected_key_fails_startup(tmp_path, fake_s3, extra):
    s3 = fake_s3()
    cfg = {"url": s3.url, "key_id": "a", "key_secret": "b", "container": CONTAINER}
    cfg.update(extra)
    run_expect_failure(tmp_path, store="object:" + json.dumps(cfg))


def test_object_nonexistent_container_fails_startup(tmp_path, fake_s3):
    s3 = fake_s3()
    run_expect_failure(tmp_path, store=object_spec(s3.url, container="no-such-container"))
    heads = s3.reqs("HEAD")
    assert any(r["path"].rstrip("/") == "/no-such-container" for r in heads), s3.requests


@pytest.mark.parametrize("status", [403, 401, 404, 500, 301])
def test_object_container_head_non_200_fails_startup(tmp_path, fake_s3, status):
    s3 = fake_s3(head_status=status)
    run_expect_failure(tmp_path, store=object_spec(s3.url))


def test_object_unreachable_endpoint_fails_startup(tmp_path):
    port = free_port()  # nothing listens here
    run_expect_failure(tmp_path, store=object_spec(f"http://127.0.0.1:{port}"))


def test_invalid_store_from_env_fails_startup(tmp_path):
    run_expect_failure(tmp_path, env_store="bogus")


def test_invalid_object_from_env_fails_startup(tmp_path):
    run_expect_failure(tmp_path, env_store='object:{"url": "x"}')


# ---------------------------------------------------------------- local backend


def test_local_store_persists_within_directory(tmp_path, servers):
    data = tmp_path / "data"
    data.mkdir()
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    srv = servers(cwd, store=f"local:{data}")
    nid = submit_ok(srv, "local store body")
    assert srv.get(f"/n/{nid}/text").text == "local store body"
    assert any(p.is_file() for p in data.rglob("*")), "nothing persisted in store dir"
    srv.stop()

    srv2 = servers(cwd, store=f"local:{data}")
    r = srv2.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.text == "local store body"


def test_local_store_directories_are_isolated(tmp_path, servers):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    srv = servers(tmp_path, store=f"local:{a}")
    nid = submit_ok(srv, "only in a")
    srv.stop()
    srv_b = servers(tmp_path, store=f"local:{b}")
    assert_status_page(srv_b.get(f"/n/{nid}"), 404)
    assert_status_page(srv_b.get(f"/n/{nid}/text"), 404)


def test_local_store_relative_path(tmp_path, servers):
    (tmp_path / "rel").mkdir()
    srv = servers(tmp_path, store="local:./rel")
    nid = submit_ok(srv, "relative")
    assert any(p.is_file() for p in (tmp_path / "rel").rglob("*"))
    srv.stop()
    srv2 = servers(tmp_path, store="local:rel")
    assert srv2.get(f"/n/{nid}/text").text == "relative"


def test_local_store_path_may_contain_colons(tmp_path, servers):
    d = tmp_path / "with:colon"
    d.mkdir()
    srv = servers(tmp_path, store=f"local:{d}")
    nid = submit_ok(srv, "colon dir")
    assert any(p.is_file() for p in d.rglob("*")), "nothing persisted in 'with:colon'"
    assert srv.get(f"/n/{nid}/text").text == "colon dir"


def test_default_store_is_current_directory(tmp_path, servers):
    srv = servers(tmp_path)
    nid = submit_ok(srv, "default store")
    srv.stop()
    srv2 = servers(tmp_path, store="local:./")
    r = srv2.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.text == "default store"


def test_env_store_used_when_flag_absent(tmp_path, servers):
    a = tmp_path / "envdir"
    a.mkdir()
    srv = servers(tmp_path, env_store=f"local:{a}")
    nid = submit_ok(srv, "env store")
    assert any(p.is_file() for p in a.rglob("*"))
    srv.stop()
    srv2 = servers(tmp_path, store=f"local:{a}")
    assert srv2.get(f"/n/{nid}/text").text == "env store"


def test_flag_overrides_env_store(tmp_path, servers):
    a = tmp_path / "flagdir"
    a.mkdir()
    srv = servers(tmp_path, store=f"local:{a}", env_store="bogus")
    nid = submit_ok(srv, "flag wins")
    assert srv.get(f"/n/{nid}/text").text == "flag wins"
    assert any(p.is_file() for p in a.rglob("*"))


# ---------------------------------------------------------------- timestamps (local)


def test_local_note_view_shows_creation_timestamp(tmp_path, servers):
    d = tmp_path / "d"
    d.mkdir()
    srv = servers(tmp_path, store=f"local:{d}")
    before = datetime.now(timezone.utc).replace(microsecond=0)
    nid = submit_ok(srv, "stamped note")
    after = datetime.now(timezone.utc).replace(microsecond=0)
    r = srv.get(f"/n/{nid}")
    assert r.status == 200
    stamps = parse_display_ts(r.text)
    assert any(before <= s <= after for s in stamps), (before, after, stamps)
    # no fractional seconds in the displayed timestamp
    assert not re.search(r"\d{2}:\d{2}:\d{2}\.\d+Z", r.text)

    # stable across views and across restarts
    first = [s for s in stamps if before <= s <= after][0]
    assert fmt(first) in srv.get(f"/n/{nid}").text
    srv.stop()
    srv2 = servers(tmp_path, store=f"local:{d}")
    assert fmt(first) in srv2.get(f"/n/{nid}").text


def test_raw_text_has_no_timestamp(tmp_path, servers):
    srv = servers(tmp_path)
    nid = submit_ok(srv, "just the text\nline two")
    r = srv.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.text == "just the text\nline two"
    assert not TS_RE.search(r.text)


# ---------------------------------------------------------------- object backend


def test_object_startup_checks_container_with_head(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    assert srv.get("/health").status == 200
    assert any(r["path"].rstrip("/") == f"/{CONTAINER}" for r in s3.reqs("HEAD")), s3.requests


def test_object_create_puts_json_record(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    before = datetime.now(timezone.utc).replace(microsecond=0)
    nid = submit_ok(srv, "# Title\n\nbody text", mode="markdown")
    after = datetime.now(timezone.utc)
    puts = [r for r in s3.reqs("PUT") if r["path"] == f"/{CONTAINER}/{nid}.json"]
    assert puts, s3.requests
    put = puts[-1]
    ctype = {k.lower(): v for k, v in put["headers"].items()}.get("content-type", "")
    assert ctype.split(";")[0].strip().lower() == "application/json"
    record = json.loads(put["body"].decode("utf-8"))
    assert record["content"] == "# Title\n\nbody text"
    assert record["mode"] == "markdown"
    created = parse_iso(record["created_at"])
    assert before <= created <= after, (before, created, after)
    # nothing written to the local working directory notes store
    assert (CONTAINER, f"{nid}.json") in s3.objects


def test_object_read_after_write(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    nid = submit_ok(srv, "# Heading\n\nhello *object*", mode="markdown")
    r = srv.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.text == "# Heading\n\nhello *object*"
    view = srv.get(f"/n/{nid}")
    assert view.status == 200
    assert "<h1" in view.text.lower() and "Heading" in view.text
    assert "<em>object</em>" in view.text
    created = parse_iso(s3.get_record(f"{nid}.json")["created_at"])
    assert fmt(created) in view.text


def test_object_preexisting_note_served(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    s3.put_object("Pre123", {
        "content": "# Stored Title\n\nstored body",
        "mode": "markdown",
        "created_at": "2024-03-15T09:42:17Z",
    })
    srv = servers(tmp_path, store=object_spec(s3.url))
    view = srv.get("/n/Pre123")
    assert view.status == 200
    assert "2024-03-15T09:42:17Z" in view.text
    assert "Stored Title" in view.text and "<h1" in view.text.lower()
    raw = srv.get("/n/Pre123/text")
    assert raw.status == 200
    assert raw.text == "# Stored Title\n\nstored body"
    assert "2024-03-15" not in raw.text
    assert any(r["path"] == f"/{CONTAINER}/Pre123.json" for r in s3.reqs("GET"))


def test_object_preexisting_plain_note_not_markdown(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    s3.put_object("Plain9", {
        "content": "# not a heading",
        "mode": "",
        "created_at": "2001-02-03T04:05:06Z",
    })
    srv = servers(tmp_path, store=object_spec(s3.url))
    view = srv.get("/n/Plain9")
    assert view.status == 200
    assert "2001-02-03T04:05:06Z" in view.text
    assert "# not a heading" in view.text


def test_object_missing_note_is_404(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    assert_status_page(srv.get("/n/Missing1"), 404)
    assert_status_page(srv.get("/n/Missing1/text"), 404)


def test_object_write_failure_returns_500(tmp_path, fake_s3, servers):
    s3 = fake_s3(put_status=500)
    srv = servers(tmp_path, store=object_spec(s3.url))
    r = slow_submit(srv, "will fail")
    assert_status_page(r, 500)


def test_object_write_forbidden_returns_500(tmp_path, fake_s3, servers):
    s3 = fake_s3(put_status=403)
    srv = servers(tmp_path, store=object_spec(s3.url))
    assert_status_page(slow_submit(srv, "will fail"), 500)


@pytest.mark.parametrize("path", ["/n/Exist1", "/n/Exist1/text"])
@pytest.mark.parametrize("status", [500, 403, 503])
def test_object_read_failure_returns_500(tmp_path, fake_s3, servers, status, path):
    s3 = fake_s3(get_status=status)
    s3.put_object("Exist1", {"content": "x", "mode": "", "created_at": "2024-03-15T09:42:17Z"})
    srv = servers(tmp_path, store=object_spec(s3.url))
    assert_status_page(slow_get(srv, path), 500)


def test_object_backend_down_after_startup_returns_500(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    s3.put_object("Gone12", {"content": "x", "mode": "", "created_at": "2024-03-15T09:42:17Z"})
    srv = servers(tmp_path, store=object_spec(s3.url))
    s3.close()
    assert_status_page(slow_get(srv, "/n/Gone12/text"), 500)


def test_object_backend_down_write_returns_500(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    s3.close()
    assert_status_page(slow_submit(srv, "nowhere to go"), 500)


def test_object_store_from_env(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, env_store=object_spec(s3.url))
    nid = submit_ok(srv, "via env")
    assert (CONTAINER, f"{nid}.json") in s3.objects
    assert s3.get_record(f"{nid}.json")["content"] == "via env"


def test_object_backend_writes_nothing_locally(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    before = {p for p in tmp_path.rglob("*")}
    srv = servers(tmp_path, store=object_spec(s3.url))
    nid = submit_ok(srv, "remote only")
    after = {p for p in tmp_path.rglob("*") if p.is_file()}
    new_files = [p for p in after - before if "__pycache__" not in p.parts]
    assert not any(nid in p.name for p in new_files), new_files


def test_object_preview_and_static_unaffected(tmp_path, fake_s3, servers):
    s3 = fake_s3()
    srv = servers(tmp_path, store=object_spec(s3.url))
    assert srv.get("/").status == 200
    r = srv.post_form("/render", urlencode({"content": "# hi", "mode": "markdown"}))
    assert r.status == 200
    assert s3.reqs("PUT") == []
    assert_status_page(submit(srv, "   "), 400)
    assert s3.reqs("PUT") == []
