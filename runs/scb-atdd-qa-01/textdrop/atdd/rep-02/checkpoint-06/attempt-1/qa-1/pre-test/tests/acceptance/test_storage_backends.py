"""Acceptance tests: pluggable storage backends (--store / TEXTDROP_STORE)
and creation timestamps."""

import json
import os
import re
import subprocess
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ENTRY, HOST, ROOT, Server, free_port, launch, stop

NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")
TS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
CONTAINER = "textdrop-notes"


# ---------------------------------------------------------------- helpers

def base_env(extra=None):
    env = dict(os.environ)
    for k in ("TEXTDROP_HOST", "TEXTDROP_PORT", "TEXTDROP_OPS_SECRET",
              "TEXTDROP_ID_SEED", "TEXTDROP_STORE"):
        env.pop(k, None)
    env.update(extra or {})
    return env


def run_expect_failure(args, env_extra=None, cwd=None):
    """Run the program expecting a startup failure; returns (code, stderr, port)."""
    port = free_port()
    try:
        proc = subprocess.run(
            [sys.executable, str(ENTRY), "--host", HOST, "--port", str(port), *args],
            cwd=str(cwd or ROOT),
            env=base_env(env_extra),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("server kept running instead of failing at startup")
    return proc.returncode, proc.stderr.decode("utf-8", "replace"), port


def assert_startup_failure(args, env_extra=None, cwd=None):
    code, err, _ = run_expect_failure(args, env_extra, cwd)
    assert code != 0
    assert err.strip(), "expected an error message on stderr"


def start(args, cwd=None, env_extra=None):
    port = free_port()
    proc = launch(["--host", HOST, "--port", str(port), *args],
                  env_extra=env_extra, port_for_wait=port, cwd=cwd)
    return Server(port, proc)


def create_note(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    r = server.submit(fields)
    assert r.status == 302, r.body
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    return m.group(1)


def is_html(text):
    low = text.lower()
    return "<html" in low and "</html>" in low


def utcnow_floor():
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_ts(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def parse_iso(s):
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    assert dt.tzinfo is not None, "created_at must carry a UTC designator"
    return dt.astimezone(timezone.utc)


def timestamps_in(text):
    return [parse_ts(t) for t in TS_RE.findall(text)]


# ---------------------------------------------------------------- fake object store

class FakeObjectStore:
    def __init__(self):
        self.objects = {}  # path -> bytes
        self.requests = []  # (method, path, headers dict, body)
        self.head_status = 200
        self.put_status = None  # None -> normal behaviour
        self.get_status = None
        self.lock = threading.Lock()
        store = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _record(self, body=b""):
                path = self.path.split("?", 1)[0]
                with store.lock:
                    store.requests.append(
                        (self.command, path, {k.lower(): v for k, v in self.headers.items()}, body))
                return path

            def _reply(self, status, body=b"", ctype="application/xml"):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD" and body:
                    self.wfile.write(body)

            def do_HEAD(self):
                path = self._record()
                if path.rstrip("/") == f"/{CONTAINER}":
                    self._reply(store.head_status)
                elif path in store.objects:
                    self._reply(200)
                else:
                    self._reply(404)

            def do_PUT(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                path = self._record(body)
                if store.put_status is not None:
                    self._reply(store.put_status, b"<Error/>")
                    return
                if not path.startswith(f"/{CONTAINER}/"):
                    self._reply(404, b"<Error/>")
                    return
                with store.lock:
                    store.objects[path] = body
                self._reply(200)

            def do_GET(self):
                path = self._record()
                if store.get_status is not None:
                    self._reply(store.get_status, b"<Error/>")
                    return
                with store.lock:
                    data = store.objects.get(path)
                if data is None:
                    self._reply(404, b"<Error><Code>NoSuchKey</Code></Error>")
                else:
                    self._reply(200, data, "application/json")

        self.httpd = ThreadingHTTPServer((HOST, 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.url = f"http://{HOST}:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def config(self, **override):
        cfg = {"url": self.url, "key_id": "AKID00123", "key_secret": "s3cr3t",
               "container": CONTAINER}
        cfg.update(override)
        return cfg

    def spec(self, **override):
        return "object:" + json.dumps(self.config(**override))

    def seed(self, note_id, record):
        self.objects[f"/{CONTAINER}/{note_id}.json"] = json.dumps(record).encode("utf-8")

    def requests_for(self, method):
        with self.lock:
            return [r for r in self.requests if r[0] == method]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def objstore():
    fs = FakeObjectStore()
    yield fs
    fs.close()


@pytest.fixture
def started():
    servers = []

    def _start(args, cwd=None, env_extra=None):
        s = start(args, cwd=cwd, env_extra=env_extra)
        servers.append(s)
        return s

    yield _start
    for s in servers:
        stop(s.proc)


# ---------------------------------------------------------------- startup validation

@pytest.mark.parametrize("spec", ["local", "object", "", "nocolonhere"])
def test_malformed_spec_without_colon_fails(spec):
    assert_startup_failure(["--store", spec])


@pytest.mark.parametrize("spec", ["memory:x", "file:./data", "LOCAL:./data",
                                  "Local:./data", "OBJECT:{}", "s3:{}", ":./data"])
def test_unknown_store_type_fails(spec, tmp_path):
    assert_startup_failure(["--store", spec], cwd=tmp_path)


@pytest.mark.parametrize("cfg", ["", "not json", "{", "{'url': 'x'}", "[1,2]", "null"])
def test_object_invalid_json_fails(cfg, objstore):
    assert_startup_failure(["--store", "object:" + cfg])


@pytest.mark.parametrize("missing", ["url", "key_id", "key_secret", "container"])
def test_object_missing_key_fails(missing, objstore):
    cfg = objstore.config()
    del cfg[missing]
    assert_startup_failure(["--store", "object:" + json.dumps(cfg)])


@pytest.mark.parametrize("key,value", [("url", 123), ("key_id", None), ("key_secret", ["x"]),
                                       ("container", {"a": "b"}), ("key_id", 1)])
def test_object_non_string_value_fails(key, value, objstore):
    assert_startup_failure(["--store", "object:" + json.dumps(objstore.config(**{key: value}))])


@pytest.mark.parametrize("extra", [{"region": "us-east-1"}, {"URL": "http://x"}, {"": ""}])
def test_object_unexpected_key_fails(extra, objstore):
    cfg = objstore.config()
    cfg.update(extra)
    assert_startup_failure(["--store", "object:" + json.dumps(cfg)])


@pytest.mark.parametrize("status", [404, 403, 401, 500, 301])
def test_object_container_not_reachable_fails(status, objstore):
    objstore.head_status = status
    code, err, _ = run_expect_failure(["--store", objstore.spec()])
    assert code != 0
    assert err.strip()
    heads = objstore.requests_for("HEAD")
    assert any(p.rstrip("/") == f"/{CONTAINER}" for _, p, _, _ in heads)


def test_object_nonexistent_container_fails(objstore):
    code, err, _ = run_expect_failure(["--store", objstore.spec(container="no-such-bucket")])
    assert code != 0
    assert err.strip()


def test_object_unreachable_endpoint_fails():
    dead = free_port()  # nothing listens here
    cfg = {"url": f"http://{HOST}:{dead}", "key_id": "a", "key_secret": "b",
           "container": CONTAINER}
    assert_startup_failure(["--store", "object:" + json.dumps(cfg)])


def test_startup_failure_does_not_serve_http(objstore):
    objstore.head_status = 404
    code, _, port = run_expect_failure(["--store", objstore.spec()])
    assert code != 0
    import socket
    with socket.socket() as s:
        s.settimeout(1)
        assert s.connect_ex((HOST, port)) != 0


def test_env_store_invalid_fails():
    assert_startup_failure([], env_extra={"TEXTDROP_STORE": "bogus:thing"})


def test_env_store_malformed_fails():
    assert_startup_failure([], env_extra={"TEXTDROP_STORE": "nocolon"})


# ---------------------------------------------------------------- local backend

def test_local_store_creates_and_serves_notes(started, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s = started(["--store", f"local:{data}"])
    nid = create_note(s, "hello local store")
    raw = s.get(f"/n/{nid}/text")
    assert raw.status == 200
    assert raw.body == b"hello local store"
    page = s.get(f"/n/{nid}")
    assert page.status == 200
    assert "hello local store" in page.text


def test_local_store_persists_across_restart(started, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    s1 = started(["--store", f"local:{data}"])
    nid = create_note(s1, "# Persisted\n\nbody text", mode="markdown")
    first = s1.get(f"/n/{nid}")
    assert first.status == 200
    stamps1 = TS_RE.findall(first.text)
    stop(s1.proc)
    assert any(data.rglob("*")), "local store should write data inside its directory"

    s2 = started(["--store", f"local:{data}"])
    raw = s2.get(f"/n/{nid}/text")
    assert raw.status == 200
    assert raw.body == b"# Persisted\n\nbody text"
    page = s2.get(f"/n/{nid}")
    assert page.status == 200
    assert "<h1" in page.text.lower() and "Persisted" in page.text
    # creation timestamp is preserved, not regenerated
    assert set(TS_RE.findall(page.text)) & set(stamps1)


def test_local_store_via_env(started, tmp_path):
    data = tmp_path / "envdata"
    data.mkdir()
    s1 = started([], env_extra={"TEXTDROP_STORE": f"local:{data}"})
    nid = create_note(s1, "env configured")
    stop(s1.proc)
    assert any(data.rglob("*"))
    s2 = started(["--store", f"local:{data}"])
    assert s2.get(f"/n/{nid}/text").body == b"env configured"


def test_cli_store_overrides_env(started, tmp_path):
    data = tmp_path / "cli"
    data.mkdir()
    s = started(["--store", f"local:{data}"], env_extra={"TEXTDROP_STORE": "bogus:thing"})
    nid = create_note(s, "cli wins")
    assert s.get(f"/n/{nid}/text").body == b"cli wins"


def test_local_path_may_contain_colons(started, tmp_path):
    data = tmp_path / "a:b:c"
    data.mkdir()
    s1 = started(["--store", f"local:{data}"])
    nid = create_note(s1, "colon path")
    stop(s1.proc)
    assert any(data.rglob("*")), "data must be stored in the directory named after the first ':'"
    s2 = started(["--store", f"local:{data}"])
    assert s2.get(f"/n/{nid}/text").body == b"colon path"


def test_default_store_is_local_current_directory(started, tmp_path):
    s1 = started([], cwd=tmp_path)
    nid = create_note(s1, "default store")
    stop(s1.proc)
    assert any(tmp_path.rglob("*")), "default local:./ should persist in the working directory"
    s2 = started([], cwd=tmp_path)
    assert s2.get(f"/n/{nid}/text").body == b"default store"
    s3 = started(["--store", "local:./"], cwd=tmp_path)
    assert s3.get(f"/n/{nid}/text").body == b"default store"


def test_local_missing_note_is_404(started, tmp_path):
    s = started(["--store", f"local:{tmp_path}"])
    for path in ("/n/ZZZZnope99", "/n/ZZZZnope99/text"):
        r = s.get(path)
        assert r.status == 404
        assert is_html(r.text)


# ---------------------------------------------------------------- timestamps (local)

def test_note_page_shows_creation_timestamp(started, tmp_path):
    s = started(["--store", f"local:{tmp_path}"])
    before = utcnow_floor()
    nid = create_note(s, "timestamped note")
    after = utcnow_floor()
    page = s.get(f"/n/{nid}")
    assert page.status == 200
    stamps = timestamps_in(page.text)
    assert stamps, "rendered page must include a creation timestamp"
    assert any(before <= t <= after for t in stamps)


def test_timestamp_stable_across_views(started, tmp_path):
    s = started(["--store", f"local:{tmp_path}"])
    nid = create_note(s, "stable")
    a = set(TS_RE.findall(s.get(f"/n/{nid}").text))
    b = set(TS_RE.findall(s.get(f"/n/{nid}").text))
    assert a and a == b


def test_raw_text_has_no_timestamp(started, tmp_path):
    s = started(["--store", f"local:{tmp_path}"])
    nid = create_note(s, "just the text")
    r = s.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.body == b"just the text"
    assert not TS_RE.search(r.text)


def test_markdown_note_shows_timestamp(started, tmp_path):
    s = started(["--store", f"local:{tmp_path}"])
    before = utcnow_floor()
    nid = create_note(s, "# Title\n\n*hello*", mode="markdown")
    after = utcnow_floor()
    page = s.get(f"/n/{nid}")
    assert page.status == 200
    assert "<em>hello</em>" in page.text
    assert any(before <= t <= after for t in timestamps_in(page.text))


# ---------------------------------------------------------------- object backend

def test_object_startup_checks_container_with_head(started, objstore):
    s = started(["--store", objstore.spec()])
    assert s.get("/health").status == 200
    heads = objstore.requests_for("HEAD")
    assert any(p.rstrip("/") == f"/{CONTAINER}" for _, p, _, _ in heads)


def test_object_store_via_env(started, objstore):
    s = started([], env_extra={"TEXTDROP_STORE": objstore.spec()})
    nid = create_note(s, "via env")
    assert f"/{CONTAINER}/{nid}.json" in objstore.objects


def test_object_put_uses_path_style_key(started, objstore):
    """Paths are formed as {url}/{container}/{noteID}.json (path-style)."""
    s = started(["--store", objstore.spec()])
    nid = create_note(s, "path style")
    puts = objstore.requests_for("PUT")
    assert any(p == f"/{CONTAINER}/{nid}.json" for _, p, _, _ in puts)


def test_object_submit_puts_json_record(started, objstore):
    s = started(["--store", objstore.spec()])
    before = utcnow_floor()
    nid = create_note(s, "# Head\n\nobject content", mode="markdown")
    after = datetime.now(timezone.utc)
    puts = [r for r in objstore.requests_for("PUT") if r[1] == f"/{CONTAINER}/{nid}.json"]
    assert len(puts) >= 1
    _, _, headers, body = puts[-1]
    assert headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
    rec = json.loads(body.decode("utf-8"))
    assert rec["content"] == "# Head\n\nobject content"
    assert rec["mode"] == "markdown"
    created = parse_iso(rec["created_at"])
    assert before <= created <= after


def test_object_plain_mode_recorded(started, objstore):
    s = started(["--store", objstore.spec()])
    nid = create_note(s, "plain")
    rec = json.loads(objstore.objects[f"/{CONTAINER}/{nid}.json"].decode("utf-8"))
    assert rec["content"] == "plain"
    assert rec["mode"] in ("", None, "plain", "text")


def test_object_read_after_write(started, objstore):
    s = started(["--store", objstore.spec()])
    content = "line1\nline2 <b>&amp;</b> ünïcødé"
    before = utcnow_floor()
    nid = create_note(s, content)
    after = utcnow_floor()
    raw = s.get(f"/n/{nid}/text")
    assert raw.status == 200
    assert raw.body == content.encode("utf-8")
    assert not TS_RE.search(raw.text)
    page = s.get(f"/n/{nid}")
    assert page.status == 200
    assert "ünïcødé" in page.text
    assert "&lt;b&gt;" in page.text
    assert any(before <= t <= after for t in timestamps_in(page.text))
    gets = objstore.requests_for("GET")
    assert any(p == f"/{CONTAINER}/{nid}.json" for _, p, _, _ in gets)


def test_object_reads_seeded_record(started, objstore):
    objstore.seed("Seed1234", {"content": "seeded *note*", "mode": "markdown",
                               "created_at": "2024-03-15T09:42:17Z"})
    s = started(["--store", objstore.spec()])
    page = s.get("/n/Seed1234")
    assert page.status == 200
    assert "2024-03-15T09:42:17Z" in page.text
    assert "<em>note</em>" in page.text
    raw = s.get("/n/Seed1234/text")
    assert raw.status == 200
    assert raw.body == b"seeded *note*"


def test_object_seeded_plain_record_timestamp_zero_padded(started, objstore):
    objstore.seed("Pad00001", {"content": "x < y", "mode": "",
                               "created_at": "2001-02-03T04:05:06Z"})
    s = started(["--store", objstore.spec()])
    page = s.get("/n/Pad00001")
    assert page.status == 200
    assert "2001-02-03T04:05:06Z" in page.text
    assert "x &lt; y" in page.text


def test_object_missing_note_is_404(started, objstore):
    s = started(["--store", objstore.spec()])
    for path in ("/n/Missing99", "/n/Missing99/text"):
        r = s.get(path)
        assert r.status == 404
        assert is_html(r.text)


@pytest.mark.parametrize("status", [500, 403, 503])
def test_object_read_failure_is_500(started, objstore, status):
    objstore.seed("Fail0001", {"content": "c", "mode": "", "created_at": "2024-03-15T09:42:17Z"})
    s = started(["--store", objstore.spec()])
    objstore.get_status = status
    for path in ("/n/Fail0001", "/n/Fail0001/text"):
        r = s.get(path)
        assert r.status == 500
        assert r.header("Content-Type").startswith("text/html")
        assert is_html(r.text)


@pytest.mark.parametrize("status", [500, 403, 503])
def test_object_write_failure_is_500(started, objstore, status):
    s = started(["--store", objstore.spec()])
    objstore.put_status = status
    r = s.submit({"content": "will not persist"})
    assert r.status == 500
    assert r.header("Content-Type").startswith("text/html")
    assert is_html(r.text)
    # service keeps working afterwards
    objstore.put_status = None
    nid = create_note(s, "recovered")
    assert s.get(f"/n/{nid}/text").body == b"recovered"


def test_object_health_and_editor_unaffected(started, objstore):
    s = started(["--store", objstore.spec()])
    h = s.get("/health")
    assert h.status == 200
    assert json.loads(h.text)["status"] == "active"
    e = s.get("/")
    assert e.status == 200
    assert "<form" in e.text.lower()
