"""Acceptance tests for /convert caching and cache controls."""
import http.server
import itertools
import os
import subprocess
import sys
import threading
import urllib.parse

import pytest

from conftest import ENTRY, REPO_ROOT, free_port, http_get, stop_server, wait_ready
from test_datagate import assert_error

CSV_V1 = b"name,value\nalpha,1\nbeta,2\n"
CSV_V2 = b"name,value\ngamma,3\ndelta,4\nepsilon,5\n"
ROWS_V1 = [["alpha", 1], ["beta", 2]]
ROWS_V2 = [["gamma", 3], ["delta", 4], ["epsilon", 5]]
HEADER_ONLY = b"name,value\n"


class MutableSource:
    """Local HTTP server whose per-path responses can be changed, counting hits."""

    def __init__(self):
        self.lock = threading.Lock()
        self.routes = {}  # path -> (status, body)
        self.hits = {}
        self._counter = itertools.count()
        source = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = urllib.parse.urlparse(self.path).path
                with source.lock:
                    source.hits[path] = source.hits.get(path, 0) + 1
                    status, body = source.routes.get(path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def new_path(self, status=200, body=CSV_V1):
        path = "/src%d.csv" % next(self._counter)
        self.set(path, status, body)
        return path

    def set(self, path, status, body):
        with self.lock:
            self.routes[path] = (status, body)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def url(self, path):
        return self.base + path

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def source():
    s = MutableSource()
    yield s
    s.close()


def launch(cache_value):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    return port, proc


class Gate:
    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port

    def convert(self, src, extra=""):
        url = self.base + "/convert?" + urllib.parse.urlencode({"source": src})
        if extra:
            url += "&" + extra
        return http_get(url, timeout=30)

    def get(self, path):
        return http_get(self.base + path, timeout=30)

    def rows(self, endpoint):
        r = self.get(endpoint)
        assert r.status == 200, r.body
        return r.json()["rows"]


def _server(cache_value):
    port, proc = launch(cache_value)
    if not wait_ready(port, proc):
        stop_server(proc)
        pytest.fail("datagate did not start with CACHE_ENABLED=%r" % (cache_value,))
    return Gate(port), proc


@pytest.fixture(scope="module")
def gate_default():
    g, proc = _server(None)
    yield g
    stop_server(proc)


@pytest.fixture(scope="module")
def gate_off():
    g, proc = _server("false")
    yield g
    stop_server(proc)


def ok_endpoint(resp):
    assert resp.status == 200, resp.body
    data = resp.json()
    assert data["ok"] is True
    return data["endpoint"]


# ---------------------------------------------------------------- default (enabled)

def test_default_cache_returns_cached_without_redownload(gate_default, source):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_default.convert(source.url(path)))
    assert source.hit_count(path) == 1
    source.set(path, 200, CSV_V2)
    ep2 = ok_endpoint(gate_default.convert(source.url(path)))
    assert ep2 == ep1
    assert source.hit_count(path) == 1
    assert gate_default.rows(ep2) == ROWS_V1


def test_cached_response_identical_to_fresh(gate_default, source):
    path = source.new_path(body=CSV_V1)
    r1 = gate_default.convert(source.url(path))
    r2 = gate_default.convert(source.url(path))
    assert r1.status == r2.status == 200
    assert r1.json() == r2.json()
    assert r1.headers.get("Content-Type") == r2.headers.get("Content-Type")
    assert source.hit_count(path) == 1


@pytest.mark.parametrize("flag", ["force", "force="])
def test_force_reingests_and_replaces(gate_default, source, flag):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_default.convert(source.url(path)))
    source.set(path, 200, CSV_V2)
    r = gate_default.convert(source.url(path), flag)
    ep2 = ok_endpoint(r)
    # QA round 1: the spec does not require a re-ingested dataset to keep the
    # cached id, so the endpoint identity is not asserted here.
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep2) == ROWS_V2
    # Subsequent non-forced request serves the replaced cache entry.
    ep3 = ok_endpoint(gate_default.convert(source.url(path)))
    assert ep3 == ep2
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep3) == ROWS_V2


def test_force_response_shape_same_as_fresh(gate_default, source):
    path = source.new_path(body=CSV_V1)
    r1 = gate_default.convert(source.url(path))
    r2 = gate_default.convert(source.url(path), "force")
    assert r1.status == r2.status == 200
    # QA round 1: a forced refresh publishes a new dataset endpoint, so only
    # the envelope shape (not the endpoint value) matches the fresh response.
    j1, j2 = r1.json(), r2.json()
    assert set(j1) == set(j2) == {"ok", "endpoint"}
    assert j1["ok"] is j2["ok"] is True
    assert j2["endpoint"].startswith("/datasets/")
    assert r1.headers.get("Content-Type") == r2.headers.get("Content-Type")


@pytest.mark.parametrize("extra", ["force&force", "force=&force=", "force=1&force=1"])
def test_repeated_force_is_400(gate_default, source, extra):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_default.convert(source.url(path)))
    source.set(path, 200, CSV_V2)
    assert_error(gate_default.convert(source.url(path), extra), 400)
    # prior dataset untouched
    assert gate_default.rows(ep1) == ROWS_V1


def test_repeated_force_is_400_without_prior_cache(gate_default, source):
    path = source.new_path(body=CSV_V1)
    assert_error(gate_default.convert(source.url(path), "force&force"), 400)


def test_forced_failure_remote_error_keeps_prior_dataset(gate_default, source):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_default.convert(source.url(path)))
    source.set(path, 500, b"boom")
    assert_error(gate_default.convert(source.url(path), "force"), 404)
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep1) == ROWS_V1


def test_forced_failure_parse_error_keeps_prior_dataset(gate_default, source):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_default.convert(source.url(path)))
    source.set(path, 200, HEADER_ONLY)
    assert_error(gate_default.convert(source.url(path), "force"), 400)
    assert gate_default.rows(ep1) == ROWS_V1
    # The cached entry still serves the old data afterwards.
    ep2 = ok_endpoint(gate_default.convert(source.url(path)))
    assert ep2 == ep1
    assert gate_default.rows(ep2) == ROWS_V1


def test_failed_ingest_is_not_cached(gate_default, source):
    path = source.new_path(status=500, body=b"boom")
    assert_error(gate_default.convert(source.url(path)), 404)
    source.set(path, 200, CSV_V1)
    ep = ok_endpoint(gate_default.convert(source.url(path)))
    assert gate_default.rows(ep) == ROWS_V1


def test_cache_keyed_by_source_url(gate_default, source):
    p1 = source.new_path(body=CSV_V1)
    p2 = source.new_path(body=CSV_V2)
    ep1 = ok_endpoint(gate_default.convert(source.url(p1)))
    ep2 = ok_endpoint(gate_default.convert(source.url(p2)))
    assert ep1 != ep2
    assert gate_default.rows(ep1) == ROWS_V1
    assert gate_default.rows(ep2) == ROWS_V2


# ---------------------------------------------------------------- disabled

def test_disabled_redownloads_and_replaces(gate_off, source):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_off.convert(source.url(path)))
    assert gate_off.rows(ep1) == ROWS_V1
    source.set(path, 200, CSV_V2)
    ep2 = ok_endpoint(gate_off.convert(source.url(path)))
    # Endpoint identity across re-ingestion is unspecified (QA round 1).
    assert source.hit_count(path) == 2
    assert gate_off.rows(ep2) == ROWS_V2


def test_disabled_force_no_additional_effect(gate_off, source):
    path = source.new_path(body=CSV_V1)
    ep1 = ok_endpoint(gate_off.convert(source.url(path), "force"))
    source.set(path, 200, CSV_V2)
    ep2 = ok_endpoint(gate_off.convert(source.url(path), "force"))
    # Endpoint identity across re-ingestion is unspecified (QA round 1).
    assert source.hit_count(path) == 2
    assert gate_off.rows(ep2) == ROWS_V2


# ---------------------------------------------------------------- CACHE_ENABLED parsing

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", "ON"])
def test_cache_enabled_true_values(source, value):
    g, proc = _server(value)
    try:
        path = source.new_path(body=CSV_V1)
        ep = ok_endpoint(g.convert(source.url(path)))
        source.set(path, 200, CSV_V2)
        ok_endpoint(g.convert(source.url(path)))
        assert source.hit_count(path) == 1
        assert g.rows(ep) == ROWS_V1
    finally:
        stop_server(proc)


@pytest.mark.parametrize("value", ["0", "false", "False", "NO", "off", "Off"])
def test_cache_enabled_false_values(source, value):
    g, proc = _server(value)
    try:
        path = source.new_path(body=CSV_V1)
        ep = ok_endpoint(g.convert(source.url(path)))
        source.set(path, 200, CSV_V2)
        ok_endpoint(g.convert(source.url(path)))
        assert source.hit_count(path) == 2
        assert g.rows(ep) == ROWS_V2
    finally:
        stop_server(proc)


@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "truee", "y", "n"])
def test_cache_enabled_invalid_fails_startup(value):
    port, proc = launch(value)
    try:
        try:
            code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pytest.fail("server kept running with invalid CACHE_ENABLED=%r" % value)
        assert code != 0
    finally:
        stop_server(proc)
