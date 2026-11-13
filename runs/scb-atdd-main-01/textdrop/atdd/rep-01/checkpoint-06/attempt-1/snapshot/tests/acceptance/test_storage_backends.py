"""Acceptance tests for pluggable storage backends (--store / TEXTDROP_STORE)
and note creation timestamps.

The object backend is exercised against an in-process fake S3-compatible
HTTP server bound to 127.0.0.1 (no external network access)."""
import html
import json
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import ROOT, SCRIPT, Server, _clean_env, free_port

NOTE_LOCATION = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
TS_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
EXIT_TIMEOUT = 30


# ------------------------------------------------------------------ helpers


class FakeObjectStore:
    """Minimal path-style S3-compatible service.

    Objects live in ``self.objects`` keyed by request path (e.g.
    ``/bucket/abc123.json``). Behaviour knobs let tests force failures."""

    def __init__(self, containers=("notes",)):
        self.containers = set(containers)
        self.objects = {}
        self.requests = []  # (method, path, headers(dict lower), body bytes)
        self.head_status = None  # override status for HEAD on container
        self.put_status = None  # override status for PUT
        self.get_status = None  # override status for GET
        self.lock = threading.Lock()
        store = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _reply(self, code, body=b"", ctype="application/xml"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)

            def _record(self, body=b""):
                path = urlsplit(self.path).path
                with store.lock:
                    store.requests.append(
                        (self.command, path, {k.lower(): v for k, v in self.headers.items()}, body)
                    )
                return path

            def do_HEAD(self):
                path = self._record()
                if store.head_status is not None:
                    return self._reply(store.head_status)
                name = path.strip("/")
                if "/" not in name and name in store.containers:
                    return self._reply(200)
                with store.lock:
                    if path in store.objects:
                        return self._reply(200)
                return self._reply(404)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                path = self._record(body)
                if store.put_status is not None:
                    return self._reply(store.put_status)
                container = path.strip("/").split("/", 1)[0]
                if container not in store.containers:
                    return self._reply(404)
                with store.lock:
                    store.objects[path] = body
                self.send_response(200)
                self.send_header("ETag", '"0"')
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                path = self._record()
                if store.get_status is not None:
                    return self._reply(store.get_status, b"<Error/>")
                with store.lock:
                    data = store.objects.get(path)
                if data is None:
                    return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                return self._reply(200, data, "application/json")

            def do_DELETE(self):
                self._record()
                self._reply(204)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                self._record(body)
                self._reply(400)

        ThreadingHTTPServer.daemon_threads = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def seed(self, container, note_id, record):
        self.objects[f"/{container}/{note_id}.json"] = json.dumps(record).encode("utf-8")

    def of_method(self, method):
        with self.lock:
            return [r for r in self.requests if r[0] == method]


@pytest.fixture
def fake_s3():
    s = FakeObjectStore()
    yield s
    s.close()


def object_spec(fake, container="notes", **overrides):
    cfg = {"url": fake.url, "key_id": "AKIDTEST", "key_secret": "s3cr3t", "container": container}
    cfg.update(overrides)
    return "object:" + json.dumps(cfg)


def start(make_server, store=None, env=None):
    port = free_port()
    args = ["--host", "127.0.0.1", "--port", str(port)]
    if store is not None:
        args += ["--store", store]
    return make_server(args=args, env=env, probe_port=port)


def run_expect_failure(args, env=None):
    """Run textdrop with args and expect it to exit non-zero with stderr output
    and never to serve HTTP."""
    port = free_port()
    try:
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--host", "127.0.0.1", "--port", str(port), *args],
            cwd=str(ROOT),
            env=_clean_env(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=EXIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("server did not exit on invalid storage configuration")
    assert proc.returncode != 0
    assert proc.stderr.strip(), "expected an error message on stderr"
    return proc


def submit(srv, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return srv.post_form("/submit", urlencode(fields))


def create_note(srv, content, mode=None):
    status, headers, _ = submit(srv, content, mode)
    assert status == 302
    m = NOTE_LOCATION.match(headers.get("location", ""))
    assert m, headers.get("location")
    return m.group(1)


def visible_text(body):
    text = body.decode("utf-8")
    text = re.sub(r"(?is)<head\b.*?</head>", " ", text)
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]*>", " ", text)
    return html.unescape(text)


def assert_html_status(headers, body, code):
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8").lower()
    assert "<!doctype html" in text
    assert "</html>" in text
    assert str(code) in text


def now_floor():
    return datetime.now(timezone.utc).replace(microsecond=0)


def page_timestamp(body):
    found = TS_RE.findall(visible_text(body))
    assert found, "no ISO 8601 UTC timestamp in visible text of note page"
    return found


def parse_ts(ts):
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


# ------------------------------------------------------- local backend


def test_local_store_persists_across_restart(make_server, tmp_path):
    spec = f"local:{tmp_path}"
    srv = start(make_server, spec)
    nid = create_note(srv, "persist me\nline 2")
    status, _, body = srv.get(f"/n/{nid}")
    assert status == 200
    ts1 = page_timestamp(body)
    srv.stop()

    srv2 = start(make_server, spec)
    status, headers, body = srv2.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "persist me\nline 2"
    status, _, body = srv2.get(f"/n/{nid}")
    assert status == 200
    assert "persist me" in body.decode("utf-8")
    # creation timestamp is stored, not recomputed on read
    assert page_timestamp(body) == ts1


def test_local_store_writes_within_directory(make_server, tmp_path):
    before = set(tmp_path.rglob("*"))
    srv = start(make_server, f"local:{tmp_path}")
    create_note(srv, "something to store")
    after = set(tmp_path.rglob("*"))
    assert after - before, "expected data to be written inside the store directory"


def test_local_store_from_env(make_server, tmp_path):
    srv = start(make_server, env={"TEXTDROP_STORE": f"local:{tmp_path}"})
    nid = create_note(srv, "env stored")
    srv.stop()
    srv2 = start(make_server, f"local:{tmp_path}")
    status, _, body = srv2.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "env stored"


def test_store_cli_flag_overrides_env(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}", env={"TEXTDROP_STORE": "bogus"})
    nid = create_note(srv, "cli wins")
    status, _, body = srv.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "cli wins"


def test_local_store_path_may_contain_colons(make_server, tmp_path):
    d = tmp_path / "a:b:c"
    d.mkdir()
    spec = f"local:{d}"
    srv = start(make_server, spec)
    nid = create_note(srv, "colon path")
    srv.stop()
    assert any(p.is_file() for p in d.rglob("*"))
    srv2 = start(make_server, spec)
    status, _, body = srv2.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "colon path"


def test_local_store_missing_note_404(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}")
    for path in ("/n/zzzzzzzz", "/n/zzzzzzzz/text"):
        status, headers, body = srv.get(path)
        assert status == 404
        assert_html_status(headers, body, 404)


def test_local_store_markdown_rendering(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}")
    nid = create_note(srv, "# Big Title\n\nSome *text*.", mode="markdown")
    srv.stop()
    srv2 = start(make_server, f"local:{tmp_path}")
    status, _, body = srv2.get(f"/n/{nid}")
    assert status == 200
    text = body.decode("utf-8")
    assert "<h1" in text and "Big Title" in text
    assert "<title>Big Title</title>" in text
    status, _, body = srv2.get(f"/n/{nid}/text")
    assert body.decode("utf-8") == "# Big Title\n\nSome *text*."


def test_default_store_works_without_flag(make_server):
    srv = start(make_server)
    nid = create_note(srv, "default store note")
    status, _, body = srv.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "default store note"


# --------------------------------------------------------- timestamps


def test_note_page_shows_creation_timestamp(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}")
    before = now_floor()
    nid = create_note(srv, "timestamped")
    after = now_floor()
    status, _, body = srv.get(f"/n/{nid}")
    assert status == 200
    stamps = [parse_ts(t) for t in page_timestamp(body)]
    assert any(before <= t <= after for t in stamps), (stamps, before, after)


def test_timestamp_has_no_fractional_seconds(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}")
    nid = create_note(srv, "no fractions")
    _, _, body = srv.get(f"/n/{nid}")
    text = visible_text(body)
    assert TS_RE.search(text)
    assert not re.search(r"\d{2}:\d{2}:\d{2}\.\d+", text)
    assert not re.search(r"\d{2}:\d{2}:\d{2}[+-]\d{2}:?\d{2}", text)


def test_raw_text_has_no_timestamp(make_server, tmp_path):
    srv = start(make_server, f"local:{tmp_path}")
    nid = create_note(srv, "just the text")
    status, headers, body = srv.get(f"/n/{nid}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("text/plain")
    assert body.decode("utf-8") == "just the text"


def test_timestamp_on_default_session_server(server):
    nid = create_note(server, "session default store")
    _, _, body = server.get(f"/n/{nid}")
    assert page_timestamp(body)


# ------------------------------------------------------ object backend


def test_object_store_startup_checks_container(make_server, fake_s3):
    start(make_server, object_spec(fake_s3))
    heads = fake_s3.of_method("HEAD")
    assert any(p.rstrip("/") == "/notes" for _, p, _, _ in heads)


def test_object_store_write_contract(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    before = now_floor()
    nid = create_note(srv, "# Heading\n\nbody text", mode="markdown")
    puts = [r for r in fake_s3.of_method("PUT") if r[1] == f"/notes/{nid}.json"]
    assert puts, [r[1] for r in fake_s3.of_method("PUT")]
    _, _, headers, body = puts[-1]
    assert headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
    record = json.loads(body.decode("utf-8"))
    assert record["content"] == "# Heading\n\nbody text"
    assert record["mode"] == "markdown"
    created = datetime.fromisoformat(record["created_at"].replace("Z", "+00:00"))
    assert created.utcoffset().total_seconds() == 0
    assert before <= created.replace(microsecond=0) <= now_floor()


def test_object_store_read_after_write(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    nid = create_note(srv, "hello <object> & store")
    status, _, body = srv.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "hello <object> & store"
    status, _, body = srv.get(f"/n/{nid}")
    assert status == 200
    assert "hello &lt;object&gt; &amp; store" in body.decode("utf-8")
    assert page_timestamp(body)


def test_object_store_reads_seeded_record(make_server, fake_s3):
    fake_s3.seed(
        "notes",
        "Seed1234",
        {"content": "# Seeded Note\n\nfrom the bucket", "mode": "markdown",
         "created_at": "2024-03-15T09:42:17Z"},
    )
    srv = start(make_server, object_spec(fake_s3))
    status, _, body = srv.get("/n/Seed1234")
    assert status == 200
    text = body.decode("utf-8")
    assert "<h1" in text and "Seeded Note" in text
    assert "2024-03-15T09:42:17Z" in visible_text(body)
    gets = fake_s3.of_method("GET")
    assert any(p == "/notes/Seed1234.json" for _, p, _, _ in gets)
    status, _, body = srv.get("/n/Seed1234/text")
    assert status == 200
    assert body.decode("utf-8") == "# Seeded Note\n\nfrom the bucket"


def test_object_store_seeded_plain_record(make_server, fake_s3):
    fake_s3.seed(
        "notes",
        "Plain999",
        {"content": "plain <b>text</b>", "mode": "", "created_at": "2001-02-03T04:05:06Z"},
    )
    srv = start(make_server, object_spec(fake_s3))
    status, _, body = srv.get("/n/Plain999")
    assert status == 200
    text = body.decode("utf-8")
    assert "plain &lt;b&gt;text&lt;/b&gt;" in text
    assert "2001-02-03T04:05:06Z" in visible_text(body)


def test_object_store_missing_note_404(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    for path in ("/n/Missing1", "/n/Missing1/text"):
        status, headers, body = srv.get(path)
        assert status == 404
        assert_html_status(headers, body, 404)


def test_object_store_write_failure_returns_500(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    fake_s3.put_status = 500
    status, headers, body = submit(srv, "will fail")
    assert status == 500
    assert_html_status(headers, body, 500)
    assert "location" not in headers


def test_object_store_write_forbidden_returns_500(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    fake_s3.put_status = 403
    status, headers, body = submit(srv, "will fail")
    assert status == 500
    assert_html_status(headers, body, 500)


@pytest.mark.parametrize("code", [500, 403])
def test_object_store_read_failure_returns_500(make_server, fake_s3, code):
    fake_s3.seed("notes", "Fail1234", {"content": "x", "mode": "", "created_at": "2024-03-15T09:42:17Z"})
    srv = start(make_server, object_spec(fake_s3))
    fake_s3.get_status = code
    for path in ("/n/Fail1234", "/n/Fail1234/text"):
        status, headers, body = srv.get(path)
        assert status == 500, path
        assert_html_status(headers, body, 500)


def test_object_store_via_env(make_server, fake_s3):
    srv = start(make_server, env={"TEXTDROP_STORE": object_spec(fake_s3)})
    nid = create_note(srv, "env object")
    assert f"/notes/{nid}.json" in fake_s3.objects


def test_object_store_other_features_still_work(make_server, fake_s3):
    srv = start(make_server, object_spec(fake_s3))
    status, _, _ = srv.get("/")
    assert status == 200
    status, _, body = srv.post_form("/render", urlencode({"content": "# Prev", "mode": "markdown"}))
    assert status == 200
    assert "Prev" in body.decode("utf-8")
    status, _, _ = submit(srv, "   ")
    assert status == 400


# ------------------------------------------------- startup validation


@pytest.mark.parametrize("spec", ["local", "object", "nocolon"])
def test_malformed_spec_fails(spec):
    run_expect_failure(["--store", spec])


@pytest.mark.parametrize("spec", ["Local:./", "LOCAL:./", "Object:{}", "s3:{}", "memory:x", ":./"])
def test_unknown_type_fails(spec):
    run_expect_failure(["--store", spec])


def test_malformed_spec_from_env_fails():
    run_expect_failure([], env={"TEXTDROP_STORE": "nocolon"})


def test_unknown_type_from_env_fails():
    run_expect_failure([], env={"TEXTDROP_STORE": "memory:x"})


def test_object_invalid_json_fails(fake_s3):
    run_expect_failure(["--store", "object:{not json"])
    run_expect_failure(["--store", "object:"])


@pytest.mark.parametrize("value", ["[]", '"str"', "42", "null"])
def test_object_non_object_json_fails(value):
    run_expect_failure(["--store", "object:" + value])


@pytest.mark.parametrize("missing", ["url", "key_id", "key_secret", "container"])
def test_object_missing_key_fails(fake_s3, missing):
    cfg = {"url": fake_s3.url, "key_id": "a", "key_secret": "b", "container": "notes"}
    del cfg[missing]
    run_expect_failure(["--store", "object:" + json.dumps(cfg)])


@pytest.mark.parametrize("key", ["url", "key_id", "key_secret", "container"])
@pytest.mark.parametrize("value", [5, None, True, ["x"], {"a": "b"}])
def test_object_non_string_value_fails(fake_s3, key, value):
    cfg = {"url": fake_s3.url, "key_id": "a", "key_secret": "b", "container": "notes"}
    cfg[key] = value
    run_expect_failure(["--store", "object:" + json.dumps(cfg)])


@pytest.mark.parametrize("extra", [{"region": "us-east-1"}, {"URL": "x"}, {"": ""}])
def test_object_unexpected_key_fails(fake_s3, extra):
    cfg = {"url": fake_s3.url, "key_id": "a", "key_secret": "b", "container": "notes"}
    cfg.update(extra)
    run_expect_failure(["--store", "object:" + json.dumps(cfg)])


def test_object_nonexistent_container_fails(fake_s3):
    run_expect_failure(["--store", object_spec(fake_s3, container="does-not-exist")])
    assert any(p.rstrip("/") == "/does-not-exist" for _, p, _, _ in fake_s3.of_method("HEAD"))


@pytest.mark.parametrize("code", [403, 401, 404, 500, 301])
def test_object_container_head_non_200_fails(fake_s3, code):
    fake_s3.head_status = code
    run_expect_failure(["--store", object_spec(fake_s3)])


def test_object_unreachable_endpoint_fails():
    port = free_port()  # nothing listening here
    cfg = {"url": f"http://127.0.0.1:{port}", "key_id": "a", "key_secret": "b", "container": "notes"}
    run_expect_failure(["--store", "object:" + json.dumps(cfg)])


def test_object_container_failure_from_env(fake_s3):
    run_expect_failure([], env={"TEXTDROP_STORE": object_spec(fake_s3, container="nope")})


def test_failed_startup_does_not_serve_http(fake_s3):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "--host", "127.0.0.1", "--port", str(port),
         "--store", object_spec(fake_s3, container="nope")],
        cwd=str(ROOT),
        env=_clean_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _, err = proc.communicate(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=10)
        pytest.fail("server did not exit")
    assert proc.returncode != 0
    assert err.strip()
    srv = Server(probe_port=port)
    with pytest.raises(OSError):
        srv.get("/health")
