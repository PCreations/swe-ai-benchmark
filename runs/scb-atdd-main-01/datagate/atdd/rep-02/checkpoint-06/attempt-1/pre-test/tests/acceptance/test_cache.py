"""Acceptance tests: /convert caching, CACHE_ENABLED, and the `force` bypass flag."""

import itertools
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ENTRY, PROJECT_ROOT, Client, _stop, _wait_ready, free_port

CSV_V1 = b"id,name\n1,alpha\n2,beta\n"
CSV_V2 = b"id,name\n10,gamma\n20,delta\n30,epsilon\n"
ROWS_V1 = [[1, "alpha"], [2, "beta"]]
ROWS_V2 = [[10, "gamma"], [20, "delta"], [30, "epsilon"]]

_counter = itertools.count(1)


# ---------------------------------------------------------------- mutable origin

class Origin:
    """HTTP origin whose content per path can be changed; counts GET hits."""

    def __init__(self):
        self.content = {}
        self.hits = {}
        self.lock = threading.Lock()
        origin = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with origin.lock:
                    origin.hits[path] = origin.hits.get(path, 0) + 1
                    status, body = origin.content.get(path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def new_path(self, body=CSV_V1, status=200):
        path = f"/data_{next(_counter)}.csv"
        self.set(path, body, status)
        return path

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def origin():
    o = Origin()
    yield o
    o.close()


# ---------------------------------------------------------------- server control

def start_with_env(cache_value):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(PROJECT_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    return proc, f"http://127.0.0.1:{port}"


@pytest.fixture
def run_server():
    procs = []

    def _run(cache_value):
        proc, base = start_with_env(cache_value)
        procs.append(proc)
        if not _wait_ready(proc, base):
            pytest.fail(f"datagate did not start with CACHE_ENABLED={cache_value!r}")
        return Client(base)

    yield _run
    for p in procs:
        _stop(p)


@pytest.fixture(scope="module")
def default_dg():
    proc, base = start_with_env(None)
    try:
        if not _wait_ready(proc, base):
            pytest.fail("datagate did not start")
        yield Client(base)
    finally:
        _stop(proc)


@pytest.fixture(scope="module")
def disabled_dg():
    proc, base = start_with_env("false")
    try:
        if not _wait_ready(proc, base):
            pytest.fail("datagate did not start with CACHE_ENABLED=false")
        yield Client(base)
    finally:
        _stop(proc)


# ---------------------------------------------------------------- helpers

def convert(dg, source, extra_query="", timeout=20):
    """GET /convert with a raw extra query suffix (e.g. 'force', 'force=1&force=1')."""
    q = "source=" + urllib.parse.quote(source, safe="")
    if extra_query:
        q += "&" + extra_query
    req = urllib.request.Request(dg.base + "/convert?" + q, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body, status = resp.read(), resp.status
    except urllib.error.HTTPError as e:
        body, status = e.read(), e.code
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except ValueError:
        data = None
    return status, data


def convert_ok(dg, source, extra_query=""):
    status, data = convert(dg, source, extra_query)
    assert status == 200, data
    assert data["ok"] is True
    assert isinstance(data["endpoint"], str)
    return data


def rows_of(dg, endpoint):
    status, data, _ = dg.get(endpoint)
    assert status == 200, data
    return data["rows"]


def assert_error(status, data, expected):
    assert status == expected, data
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


# ---------------------------------------------------------------- default caching

def test_cache_enabled_by_default_no_refetch(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    assert origin.hit_count(path) == 1
    origin.set(path, CSV_V2)
    second = convert_ok(default_dg, src)
    assert second == first
    assert origin.hit_count(path) == 1
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1


def test_cached_response_identical_to_fresh(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    fresh = convert_ok(default_dg, src)
    cached = convert_ok(default_dg, src)
    assert cached == fresh
    assert set(fresh.keys()) == {"ok", "endpoint"}


def test_cache_serves_even_when_origin_gone(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, b"gone", status=404)
    assert convert_ok(default_dg, src) == first
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1


# ---------------------------------------------------------------- CACHE_ENABLED values

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "True", "yes", "YES", "on", "On"])
def test_cache_enabled_true_values(run_server, origin, value):
    dg = run_server(value)
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(dg, src)
    origin.set(path, CSV_V2)
    assert convert_ok(dg, src) == first
    assert origin.hit_count(path) == 1
    assert rows_of(dg, first["endpoint"]) == ROWS_V1


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "False", "no", "NO", "off", "Off"])
def test_cache_enabled_false_values(run_server, origin, value):
    dg = run_server(value)
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(dg, src)
    assert rows_of(dg, first["endpoint"]) == ROWS_V1
    origin.set(path, CSV_V2)
    second = convert_ok(dg, src)
    assert second == first
    assert origin.hit_count(path) == 2
    assert rows_of(dg, second["endpoint"]) == ROWS_V2


@pytest.mark.parametrize("value", ["maybe", "2", "tru", "enabled", "y", "n", "nope", "-1", "true1"])
def test_invalid_cache_enabled_fails_startup(value):
    proc, base = start_with_env(value)
    try:
        try:
            code = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail(f"datagate kept running with invalid CACHE_ENABLED={value!r}")
        assert code != 0
    finally:
        _stop(proc)


# ---------------------------------------------------------------- disabled caching

def test_disabled_refetches_every_request(disabled_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    for i in range(1, 4):
        convert_ok(disabled_dg, src)
        assert origin.hit_count(path) == i


def test_disabled_replaces_stored_data(disabled_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    ep = convert_ok(disabled_dg, src)["endpoint"]
    assert rows_of(disabled_dg, ep) == ROWS_V1
    origin.set(path, CSV_V2)
    assert convert_ok(disabled_dg, src)["endpoint"] == ep
    assert rows_of(disabled_dg, ep) == ROWS_V2
    origin.set(path, CSV_V1)
    assert convert_ok(disabled_dg, src)["endpoint"] == ep
    assert rows_of(disabled_dg, ep) == ROWS_V1


@pytest.mark.parametrize("extra", ["force", "force=1", "force="])
def test_disabled_force_has_no_additional_effect(disabled_dg, origin, extra):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    plain = convert_ok(disabled_dg, src)
    origin.set(path, CSV_V2)
    forced = convert_ok(disabled_dg, src, extra)
    assert forced == plain
    assert origin.hit_count(path) == 2
    assert rows_of(disabled_dg, forced["endpoint"]) == ROWS_V2


def test_disabled_reingestion_failure_keeps_error_codes(disabled_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    convert_ok(disabled_dg, src)
    origin.set(path, b"missing", status=404)
    status, data = convert(disabled_dg, src)
    assert_error(status, data, 404)
    origin.set(path, b"\x00\x01\x02\x03\x04\x05binary\x00\x00")
    status, data = convert(disabled_dg, src)
    assert_error(status, data, 400)


def test_disabled_repeated_force_rejected(disabled_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    status, data = convert(disabled_dg, src, "force&force")
    assert_error(status, data, 400)


# ---------------------------------------------------------------- force flag

@pytest.mark.parametrize("extra", ["force", "force=", "force=1", "force=true", "force=yes"])
def test_force_reingests_and_replaces(default_dg, origin, extra):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1
    origin.set(path, CSV_V2)
    forced = convert_ok(default_dg, src, extra)
    assert forced == first
    assert origin.hit_count(path) == 2
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V2


def test_force_replacement_is_then_cached(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, CSV_V2)
    convert_ok(default_dg, src, "force")
    assert origin.hit_count(path) == 2
    origin.set(path, CSV_V1)
    assert convert_ok(default_dg, src) == first
    assert origin.hit_count(path) == 2
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V2


def test_force_on_uncached_source(default_dg, origin):
    path = origin.new_path(CSV_V2)
    src = origin.base + path
    data = convert_ok(default_dg, src, "force")
    assert origin.hit_count(path) == 1
    assert rows_of(default_dg, data["endpoint"]) == ROWS_V2
    assert convert_ok(default_dg, src) == data
    assert origin.hit_count(path) == 1


def test_forced_response_identical_shape(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    fresh = convert_ok(default_dg, src)
    forced = convert_ok(default_dg, src, "force")
    assert forced == fresh
    assert set(forced.keys()) == {"ok", "endpoint"}


@pytest.mark.parametrize("extra", ["force&force", "force=1&force=1", "force=&force=1",
                                   "force&force&force"])
def test_repeated_force_is_400(default_dg, origin, extra):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, CSV_V2)
    status, data = convert(default_dg, src, extra)
    assert_error(status, data, 400)
    # cached dataset untouched
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1


def test_repeated_force_is_400_uncached(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    status, data = convert(default_dg, src, "force&force")
    assert_error(status, data, 400)


# ---------------------------------------------------------------- forced failure

def test_forced_failure_http_error_keeps_prior(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, b"missing", status=404)
    status, data = convert(default_dg, src, "force")
    assert_error(status, data, 404)
    assert origin.hit_count(path) == 2
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1


def test_forced_failure_server_error_keeps_prior(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, b"boom", status=500)
    status, data = convert(default_dg, src, "force")
    assert_error(status, data, 404)
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1


@pytest.mark.parametrize("body", [
    b"\x00\x01\x02\x03\x04\x05binary\x00\x00",  # unrecognized format
    b"",                                         # empty -> not tabular
    b"just_a_header\n",                          # header only -> not tabular
    b"<html><body>hi</body></html>",             # html -> not tabular
])
def test_forced_failure_parse_error_keeps_prior(default_dg, origin, body):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, body)
    status, data = convert(default_dg, src, "force")
    assert_error(status, data, 400)
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1
    # and the cache still serves the prior dataset afterwards
    assert convert_ok(default_dg, src) == first


def test_forced_failure_then_success(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    origin.set(path, b"missing", status=404)
    status, data = convert(default_dg, src, "force")
    assert_error(status, data, 404)
    origin.set(path, CSV_V2)
    assert convert_ok(default_dg, src, "force") == first
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V2


def test_force_with_bad_charset_still_400(default_dg, origin):
    path = origin.new_path(CSV_V1)
    src = origin.base + path
    first = convert_ok(default_dg, src)
    status, data = convert(default_dg, src, "force&charset=not-a-charset")
    assert_error(status, data, 400)
    assert rows_of(default_dg, first["endpoint"]) == ROWS_V1
