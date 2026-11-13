"""Acceptance tests: pluggable storage backends (--store / TEXTDROP_STORE)
and note creation timestamps."""
import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode, urlsplit

import pytest

from conftest import ENTRY, free_port

NOTE_PATH_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
TS_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
CONTAINER = "textdrop-notes"


# ---------------------------------------------------------------- helpers

def now_floor():
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def start(launch, store=None, env_store=None, extra=()):
    port = free_port()
    args = ["--host", "127.0.0.1", "--port", str(port), *extra]
    if store is not None:
        args += ["--store", store]
    env = {"TEXTDROP_STORE": env_store} if env_store is not None else None
    return launch(args, env=env, connect_port=port)


def create_note(server, content, mode=""):
    status, headers, _ = server.post_form(
        "/submit", urlencode({"content": content, "mode": mode})
    )
    assert status == 302, status
    m = NOTE_PATH_RE.match(headers.get("location", ""))
    assert m, headers.get("location")
    return m.group(1)


def assert_html_status_page(headers, body, code):
    assert headers.get("content-type", "").lower().startswith("text/html")
    doc = body.decode("utf-8").lower()
    assert "<!doctype html" in doc and "</html>" in doc
    assert str(code) in doc


def run_expect_failure(tmp_path, args=(), env_store=None, timeout=10):
    """Run textdrop with an invalid store config; it must exit non-zero with
    a message on stderr and never start listening."""
    port = free_port()
    env = dict(os.environ)
    for k in ("TEXTDROP_HOST", "TEXTDROP_PORT", "TEXTDROP_STORE"):
        env.pop(k, None)
    if env_store is not None:
        env["TEXTDROP_STORE"] = env_store
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "--host", "127.0.0.1", "--port", str(port), *args],
        cwd=str(tmp_path), env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate(timeout=5)
        pytest.fail("server kept running despite invalid storage configuration")
    assert proc.returncode != 0
    assert err.strip(), "expected an error message on stderr"
    return err


# ------------------------------------------------------- fake object store

class FakeObjectStore:
    """Minimal path-style S3-like endpoint recording all requests."""

    def __init__(self, container=CONTAINER):
        self.container = container
        self.objects = {}
        self.requests = []
        self.head_status = 200
        self.put_status = 200
        self.get_status = None  # None = normal behaviour
        self.lock = threading.Lock()
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _body(self):
                if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                    data = b""
                    while True:
                        size = int(self.rfile.readline().strip().split(b";")[0], 16)
                        if size == 0:
                            while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                                pass
                            return data
                        data += self.rfile.read(size)
                        self.rfile.readline()
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def _reply(self, code, body=b"", ctype="application/xml", send_body=True):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if send_body and body:
                    self.wfile.write(body)

            def _record(self, body=b""):
                with fake.lock:
                    fake.requests.append({
                        "method": self.command,
                        "path": urlsplit(self.path).path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "body": body,
                    })

            def do_HEAD(self):
                self._record()
                path = urlsplit(self.path).path.rstrip("/")
                if path == "/" + fake.container:
                    self._reply(fake.head_status, send_body=False)
                else:
                    self._reply(404, send_body=False)

            def do_PUT(self):
                body = self._body()
                self._record(body)
                path = urlsplit(self.path).path
                if fake.put_status != 200:
                    return self._reply(fake.put_status, b"<Error/>")
                if not path.startswith("/" + fake.container + "/"):
                    return self._reply(404, b"<Error><Code>NoSuchBucket</Code></Error>")
                with fake.lock:
                    fake.objects[path] = body
                self._reply(200, b"")

            def do_GET(self):
                self._record()
                path = urlsplit(self.path).path
                if fake.get_status is not None:
                    return self._reply(fake.get_status, b"<Error/>")
                with fake.lock:
                    data = fake.objects.get(path)
                if data is None:
                    return self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                self._reply(200, data, "application/json")

        self.port = free_port()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), H)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"

    def config(self, **overrides):
        cfg = {"url": self.url, "key_id": "AKID00123", "key_secret": "s3cr3t",
               "container": self.container}
        cfg.update(overrides)
        return cfg

    def spec(self, **overrides):
        return "object:" + json.dumps(self.config(**overrides))

    def seed(self, note_id, record):
        self.objects[f"/{self.container}/{note_id}.json"] = json.dumps(record).encode("utf-8")

    def of(self, method):
        with self.lock:
            return [r for r in self.requests if r["method"] == method]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def fake_store():
    f = FakeObjectStore()
    yield f
    f.close()


# ------------------------------------------------------------ local store

def test_local_store_cli_persists_in_directory(launch, tmp_path):
    s = start(launch, store="local:./data")
    nid = create_note(s, "persist me please")
    data_dir = tmp_path / "data"
    assert data_dir.is_dir()
    assert any(p.is_file() for p in data_dir.rglob("*"))
    s.stop()
    s2 = start(launch, store="local:./data")
    status, _, body = s2.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "persist me please"


def test_local_store_via_env(launch, tmp_path):
    s = start(launch, env_store="local:./envdata")
    nid = create_note(s, "env stored")
    assert (tmp_path / "envdata").is_dir()
    assert any(p.is_file() for p in (tmp_path / "envdata").rglob("*"))
    s.stop()
    s2 = start(launch, store="local:./envdata")
    status, _, body = s2.get(f"/n/{nid}/text")
    assert status == 200 and body == b"env stored"


def test_local_store_absolute_path(launch, tmp_path):
    target = tmp_path / "abs" / "notes"
    target.mkdir(parents=True)
    s = start(launch, store=f"local:{target}")
    nid = create_note(s, "absolute path note")
    assert any(p.is_file() for p in target.rglob("*"))
    status, _, body = s.get(f"/n/{nid}/text")
    assert status == 200 and body == b"absolute path note"


def test_local_store_directories_are_isolated(launch):
    s = start(launch, store="local:./one")
    nid = create_note(s, "only in one")
    s.stop()
    s2 = start(launch, store="local:./two")
    assert s2.get(f"/n/{nid}")[0] == 404
    assert s2.get(f"/n/{nid}/text")[0] == 404


def test_local_config_may_contain_colons(launch, tmp_path):
    s = start(launch, store="local:./a:b")
    nid = create_note(s, "colon dir")
    assert (tmp_path / "a:b").is_dir()
    assert any(p.is_file() for p in (tmp_path / "a:b").rglob("*"))
    assert s.get(f"/n/{nid}/text")[2] == b"colon dir"


def test_default_store_equivalent_to_local_cwd(launch):
    s = start(launch)
    nid = create_note(s, "default store note")
    s.stop()
    s2 = start(launch, store="local:./")
    status, _, body = s2.get(f"/n/{nid}/text")
    assert status == 200 and body == b"default store note"


def test_cli_store_overrides_env(launch, tmp_path):
    s = start(launch, store="local:./cli", env_store="bogus-no-colon")
    nid = create_note(s, "cli wins")
    assert any(p.is_file() for p in (tmp_path / "cli").rglob("*"))
    assert s.get(f"/n/{nid}/text")[2] == b"cli wins"


# ------------------------------------------------------------ timestamps

def test_local_note_view_shows_creation_timestamp(launch):
    s = start(launch, store="local:./data")
    before = now_floor()
    nid = create_note(s, "# Stamp\n\nbody text", mode="markdown")
    status, _, body = s.get(f"/n/{nid}")
    after = datetime.now(timezone.utc)
    assert status == 200
    stamps = [parse_ts(t) for t in TS_RE.findall(body.decode("utf-8"))]
    assert any(before <= t <= after for t in stamps), stamps


def test_timestamp_stable_across_views_and_restart(launch):
    s = start(launch, store="local:./data")
    nid = create_note(s, "stable stamp")
    first = TS_RE.findall(s.get(f"/n/{nid}")[2].decode("utf-8"))
    assert first
    s.stop()
    s2 = start(launch, store="local:./data")
    second = TS_RE.findall(s2.get(f"/n/{nid}")[2].decode("utf-8"))
    assert first == second


def test_raw_text_has_no_timestamp(launch):
    s = start(launch, store="local:./data")
    nid = create_note(s, "just the raw text")
    status, headers, body = s.get(f"/n/{nid}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("text/plain")
    assert body == b"just the raw text"


# ------------------------------------------------------------ object store

def test_object_startup_checks_container(launch, fake_store):
    start(launch, store=fake_store.spec())
    heads = fake_store.of("HEAD")
    assert heads and heads[0]["path"].rstrip("/") == "/" + CONTAINER


def test_object_store_via_env(launch, fake_store):
    s = start(launch, env_store=fake_store.spec())
    assert fake_store.of("HEAD")
    nid = create_note(s, "env object note")
    assert f"/{CONTAINER}/{nid}.json" in fake_store.objects


def test_object_write_contract_and_read_after_write(launch, fake_store):
    s = start(launch, store=fake_store.spec())
    before = now_floor()
    nid = create_note(s, "# Hello Object\n\nsome *text*", mode="markdown")
    after = datetime.now(timezone.utc)
    puts = [r for r in fake_store.of("PUT") if r["path"] == f"/{CONTAINER}/{nid}.json"]
    assert puts, [r["path"] for r in fake_store.of("PUT")]
    put = puts[-1]
    assert put["headers"].get("content-type", "").split(";")[0].strip().lower() == "application/json"
    record = json.loads(put["body"].decode("utf-8"))
    assert record["content"] == "# Hello Object\n\nsome *text*"
    assert record["mode"] == "markdown"
    created = datetime.fromisoformat(record["created_at"])
    assert created.utcoffset() is not None and created.utcoffset().total_seconds() == 0
    assert before <= created <= after

    status, _, body = s.get(f"/n/{nid}")
    assert status == 200
    page = body.decode("utf-8")
    assert "Hello Object" in page and "<em>text</em>" in page
    assert parse_ts(created.strftime("%Y-%m-%dT%H:%M:%SZ")).strftime(
        "%Y-%m-%dT%H:%M:%SZ") in page
    gets = fake_store.of("GET")
    assert any(r["path"] == f"/{CONTAINER}/{nid}.json" for r in gets)

    status, headers, body = s.get(f"/n/{nid}/text")
    assert status == 200
    assert body.decode("utf-8") == "# Hello Object\n\nsome *text*"


def test_object_seeded_note_rendered_with_stored_timestamp(launch, fake_store):
    fake_store.seed("seed1234", {
        "content": "# Seeded Title\n\nseeded body",
        "mode": "markdown",
        "created_at": "2024-03-15T09:42:17Z",
    })
    s = start(launch, store=fake_store.spec())
    status, _, body = s.get("/n/seed1234")
    assert status == 200
    page = body.decode("utf-8")
    assert "2024-03-15T09:42:17Z" in page
    assert "Seeded Title" in page and "seeded body" in page
    status, _, body = s.get("/n/seed1234/text")
    assert status == 200
    assert body.decode("utf-8") == "# Seeded Title\n\nseeded body"


def test_object_timestamp_displayed_without_fraction(launch, fake_store):
    fake_store.seed("frac5678", {
        "content": "plain text note",
        "mode": "",
        "created_at": "2023-01-02T03:04:05.250Z",
    })
    s = start(launch, store=fake_store.spec())
    status, _, body = s.get("/n/frac5678")
    assert status == 200
    page = body.decode("utf-8")
    assert "2023-01-02T03:04:05Z" in page
    assert "03:04:05.25" not in page


def test_object_missing_note_is_404(launch, fake_store):
    s = start(launch, store=fake_store.spec())
    for path in ("/n/nothere1", "/n/nothere1/text"):
        status, headers, body = s.get(path)
        assert status == 404
        assert_html_status_page(headers, body, 404)


def test_object_write_failure_returns_500(launch, fake_store):
    s = start(launch, store=fake_store.spec())
    fake_store.put_status = 500
    status, headers, body = s.post_form("/submit", urlencode({"content": "x", "mode": ""}))
    assert status == 500
    assert_html_status_page(headers, body, 500)


def test_object_read_failure_returns_500(launch, fake_store):
    fake_store.seed("fail1234", {"content": "c", "mode": "", "created_at": "2024-03-15T09:42:17Z"})
    s = start(launch, store=fake_store.spec())
    fake_store.get_status = 500
    for path in ("/n/fail1234", "/n/fail1234/text"):
        status, headers, body = s.get(path)
        assert status == 500, path
        assert_html_status_page(headers, body, 500)


def test_object_backend_transparent_for_other_endpoints(launch, fake_store):
    s = start(launch, store=fake_store.spec())
    assert s.get("/")[0] == 200
    status, _, body = s.post_form("/render", urlencode({"content": "# Prev", "mode": "markdown"}))
    assert status == 200 and b"Prev" in body
    status, _, _ = s.post_form("/submit", urlencode({"content": "   ", "mode": ""}))
    assert status == 400


# ------------------------------------------------------ startup validation

@pytest.mark.parametrize("via", ["cli", "env"])
@pytest.mark.parametrize("spec", [
    "nocolonhere",
    "",
    "s3:bucket",
    "Local:./data",
    "LOCAL:./data",
    "file:./data",
])
def test_invalid_spec_rejected(tmp_path, spec, via):
    if via == "cli":
        run_expect_failure(tmp_path, args=["--store", spec])
    else:
        if spec == "":
            pytest.skip("empty env var may be treated as unset")
        run_expect_failure(tmp_path, env_store=spec)


@pytest.mark.parametrize("via", ["cli", "env"])
def test_object_uppercase_type_rejected(tmp_path, fake_store, via):
    spec = "OBJECT:" + json.dumps(fake_store.config())
    if via == "cli":
        run_expect_failure(tmp_path, args=["--store", spec])
    else:
        run_expect_failure(tmp_path, env_store=spec)


@pytest.mark.parametrize("bad", [
    "not json",
    "{",
    "",
    "[]",
    '"string"',
    "null",
])
def test_object_invalid_json_rejected(tmp_path, fake_store, bad):
    run_expect_failure(tmp_path, env_store="object:" + bad)


@pytest.mark.parametrize("missing", ["url", "key_id", "key_secret", "container"])
def test_object_missing_key_rejected(tmp_path, fake_store, missing):
    cfg = fake_store.config()
    del cfg[missing]
    run_expect_failure(tmp_path, env_store="object:" + json.dumps(cfg))


@pytest.mark.parametrize("key", ["url", "key_id", "key_secret", "container"])
@pytest.mark.parametrize("value", [5, None])
def test_object_non_string_value_rejected(tmp_path, fake_store, key, value):
    cfg = fake_store.config()
    cfg[key] = value
    run_expect_failure(tmp_path, env_store="object:" + json.dumps(cfg))


@pytest.mark.parametrize("extra", [{"region": "us-east-1"}, {"URL": "x"}, {"": ""}])
def test_object_unexpected_key_rejected(tmp_path, fake_store, extra):
    cfg = fake_store.config()
    cfg.update(extra)
    run_expect_failure(tmp_path, env_store="object:" + json.dumps(cfg))


def test_object_nonexistent_container_rejected(tmp_path, fake_store):
    run_expect_failure(tmp_path, env_store=fake_store.spec(container="does-not-exist"))
    assert any(r["method"] == "HEAD" for r in fake_store.requests)


@pytest.mark.parametrize("code", [403, 401, 500, 503, 301])
def test_object_container_head_non_200_rejected(tmp_path, fake_store, code):
    fake_store.head_status = code
    run_expect_failure(tmp_path, env_store=fake_store.spec())
    assert any(r["method"] == "HEAD" for r in fake_store.requests)


def test_object_unreachable_endpoint_rejected(tmp_path):
    port = free_port()  # nothing listening
    cfg = {"url": f"http://127.0.0.1:{port}", "key_id": "a", "key_secret": "b",
           "container": CONTAINER}
    run_expect_failure(tmp_path, env_store="object:" + json.dumps(cfg))


def test_object_cli_validation_failure(tmp_path, fake_store):
    cfg = fake_store.config()
    cfg["extra"] = "nope"
    run_expect_failure(tmp_path, args=["--store", "object:" + json.dumps(cfg)])
