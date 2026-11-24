"""Acceptance tests: /convert caching, CACHE_ENABLED, and the `force` flag."""
import http.server
import itertools
import os
import subprocess
import sys
import threading
import time
import urllib.parse

import pytest

from conftest import DatagateServer, ENTRY, ROOT, free_port
from test_datagate import assert_error

CSV_V1 = b"id,name\n1,alpha\n2,beta\n"
CSV_V2 = b"id,name\n1,gamma\n2,delta\n3,epsilon\n"
V1_ROWS = [[1, "alpha"], [2, "beta"]]
V2_ROWS = [[1, "gamma"], [2, "delta"], [3, "epsilon"]]


# ---------------------------------------------------------------- upstream

class Upstream:
    """In-process HTTP server with mutable content and per-path hit counters."""

    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}  # path -> (status, body)
        self.hits = {}
        self._counter = itertools.count()
        upstream = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with upstream.lock:
                    upstream.hits[path] = upstream.hits.get(path, 0) + 1
                    status, body = upstream.content.get(path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def new_path(self, body=CSV_V1, status=200):
        path = "/src%d.csv" % next(self._counter)
        self.set(path, body, status)
        return path

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def url(self, path):
        return self.base + path

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture(scope="module")
def upstream():
    u = Upstream()
    yield u
    u.close()


# ---------------------------------------------------------------- datagate

class EnvServer(DatagateServer):
    def __init__(self, port, cache_enabled):
        super().__init__(port)
        self.cache_enabled = cache_enabled

    def start(self):
        env = dict(os.environ)
        env.pop("CACHE_ENABLED", None)
        if self.cache_enabled is not None:
            env["CACHE_ENABLED"] = self.cache_enabled
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        import socket
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("datagate exited early with code %s" % self.proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def convert_pairs(self, pairs):
        return self.request("/convert?" + urllib.parse.urlencode(pairs))


@pytest.fixture
def launch():
    started = []

    def _launch(cache_enabled=None):
        srv = EnvServer(free_port(), cache_enabled)
        started.append(srv)
        srv.start()
        return srv

    yield _launch
    for s in started:
        s.stop()


def convert_ok(srv, pairs):
    r = srv.convert_pairs(pairs)
    assert r.status == 200, (r.status, r.body)
    body = r.json()
    assert body["ok"] is True
    assert body["endpoint"].startswith("/datasets/")
    return r, body


def rows_of(srv, endpoint):
    d = srv.get(endpoint)
    assert d.status == 200, (d.status, d.body)
    return d.json()["rows"]


# ---------------------------------------------------------------- default caching

def test_cache_default_enabled_reuses_dataset(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 1
    upstream.set(path, CSV_V2)
    r2, b2 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 1  # not re-downloaded
    assert b2 == b1
    assert r2.body == r1.body
    assert rows_of(srv, b2["endpoint"]) == V1_ROWS


def test_cache_hit_response_identical_to_fresh(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    r2, b2 = convert_ok(srv, [("source", src)])
    assert r2.status == r1.status
    assert r2.body == r1.body
    assert r2.headers.get("Content-Type") == r1.headers.get("Content-Type")
    assert set(b2.keys()) == {"ok", "endpoint"}


def test_cache_distinct_sources_cached_separately(launch, upstream):
    srv = launch()
    pa = upstream.new_path(CSV_V1)
    pb = upstream.new_path(CSV_V2)
    _, ba = convert_ok(srv, [("source", upstream.url(pa))])
    _, bb = convert_ok(srv, [("source", upstream.url(pb))])
    assert ba["endpoint"] != bb["endpoint"]
    assert rows_of(srv, ba["endpoint"]) == V1_ROWS
    assert rows_of(srv, bb["endpoint"]) == V2_ROWS
    _, ba2 = convert_ok(srv, [("source", upstream.url(pa))])
    assert ba2 == ba
    assert upstream.count(pa) == 1 and upstream.count(pb) == 1


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "True", "yes", "YES", "on", "On"])
def test_cache_enabled_true_values(launch, upstream, value):
    srv = launch(value)
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    _, b2 = convert_ok(srv, [("source", src)])
    assert b2 == b1
    assert upstream.count(path) == 1
    assert rows_of(srv, b2["endpoint"]) == V1_ROWS


# ---------------------------------------------------------------- disabled

@pytest.mark.parametrize("value", ["0", "false", "FALSE", "False", "no", "NO", "off", "Off"])
def test_cache_disabled_redownloads_and_replaces(launch, upstream, value):
    srv = launch(value)
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS
    upstream.set(path, CSV_V2)
    _, b2 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2
    # checkpoint 6 QA round 1: the id is derived from the source URL, so the
    # re-parsed data replaces the dataset behind the same endpoint
    assert b2 == b1
    assert rows_of(srv, b1["endpoint"]) == V2_ROWS


def test_cache_disabled_every_request_downloads(launch, upstream):
    srv = launch("false")
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    for _ in range(3):
        convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 3


def test_cache_disabled_force_no_extra_effect(launch, upstream):
    srv = launch("off")
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r2, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert upstream.count(path) == 2
    assert b2 == b1
    assert rows_of(srv, b1["endpoint"]) == V2_ROWS


def test_cache_disabled_repeated_force_rejected(launch, upstream):
    srv = launch("0")
    path = upstream.new_path(CSV_V1)
    r = srv.convert_pairs([("source", upstream.url(path)), ("force", ""), ("force", "")])
    assert_error(r, 400)


# ---------------------------------------------------------------- invalid config

@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "y", "n", "t", "truee", "nope", "-1"])
def test_cache_enabled_invalid_fails_startup(value):
    env = dict(os.environ)
    env["CACHE_ENABLED"] = value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        pytest.fail("datagate started despite invalid CACHE_ENABLED=%r" % value)
    assert code != 0


# ---------------------------------------------------------------- force

@pytest.mark.parametrize("force_value", ["", "1"])
def test_force_reingests_and_replaces(launch, upstream, force_value):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r2, b2 = convert_ok(srv, [("source", src), ("force", force_value)])
    assert upstream.count(path) == 2
    # checkpoint 6 QA round 1: the endpoint is per source URL; the forced
    # refresh replaces the dataset behind it
    if force_value:
        # checkpoint 6 QA round 2: valued force answers with a new endpoint
        assert b2["endpoint"] != b1["endpoint"], b2
        assert rows_of(srv, b2["endpoint"]) == V2_ROWS
        # checkpoint 7 QA round 1: the pre-refresh endpoint is not overwritten
        assert rows_of(srv, b1["endpoint"]) == V1_ROWS
    else:
        assert b2 == b1
        assert rows_of(srv, b1["endpoint"]) == V2_ROWS
    _, b3 = convert_ok(srv, [("source", src)])
    # checkpoint 6 QA round 3: the refreshed dataset is the cached one, so a
    # later plain request answers with the endpoint the refresh returned
    assert b3 == b2, b3
    assert upstream.count(path) == 2


def test_force_bare_flag_without_equals(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r = srv.request("/convert?" + urllib.parse.urlencode([("source", src)]) + "&force")
    assert r.status == 200, (r.status, r.body)
    assert upstream.count(path) == 2
    assert rows_of(srv, r.json()["endpoint"]) == V2_ROWS


def test_force_updates_cache_for_later_requests(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    convert_ok(srv, [("source", src), ("force", "")])
    upstream.set(path, CSV_V1)
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


def test_force_on_first_request(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b = convert_ok(srv, [("source", src), ("force", "")])
    assert upstream.count(path) == 1
    assert rows_of(srv, b["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("values", [("", ""), ("1", "1"), ("", "1"), ("1", "2", "3")])
def test_force_repeated_is_400(launch, upstream, values):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r = srv.convert_pairs([("source", src)] + [("force", v) for v in values])
    assert_error(r, 400)
    assert upstream.count(path) == 1
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS


def test_force_repeated_is_400_bare(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r = srv.request("/convert?" + urllib.parse.urlencode([("source", src)]) + "&force&force")
    assert_error(r, 400)


# ---------------------------------------------------------------- failures

def test_forced_failure_unreachable_keeps_prior_dataset(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, b"gone", status=404)
    r = srv.convert_pairs([("source", src), ("force", "")])
    assert_error(r, 404)
    assert upstream.count(path) == 2
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS


def test_forced_failure_upstream_500_keeps_prior_dataset(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, b"boom", status=500)
    r = srv.convert_pairs([("source", src), ("force", "")])
    assert_error(r, 404)
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("bad", [b"", b"<html><body>nope</body></html>", b"just one line\n"])
def test_forced_failure_bad_content_keeps_prior_dataset(launch, upstream, bad):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, bad)
    r = srv.convert_pairs([("source", src), ("force", "")])
    assert_error(r, 400)
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS


def test_forced_failure_then_cached_request_still_served(launch, upstream):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, b"", status=200)
    assert_error(srv.convert_pairs([("source", src), ("force", "")]), 400)
    d = srv.get(b1["endpoint"], _size="1")
    assert d.status == 200
    assert d.json()["rows"] == V1_ROWS[:1]


def test_disabled_reingest_failure_keeps_error_codes(launch, upstream):
    srv = launch("no")
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    convert_ok(srv, [("source", src)])
    upstream.set(path, b"x", status=404)
    assert_error(srv.convert_pairs([("source", src)]), 404)
    upstream.set(path, b"")
    assert_error(srv.convert_pairs([("source", src)]), 400)


def test_force_with_missing_source_is_400(launch):
    srv = launch()
    assert_error(srv.convert_pairs([("force", "")]), 400)
