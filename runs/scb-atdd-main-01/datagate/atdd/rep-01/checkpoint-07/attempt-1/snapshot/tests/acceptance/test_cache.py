"""Acceptance tests: /convert caching, CACHE_ENABLED and the 'force' flag."""

import http.server
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

import pytest

from conftest import ENTRY, ROOT, _clean_env, free_port, http_get, stop_server

V1 = b"name,qty\nalpha,1\nbeta,2\n"
V2 = b"name,qty\ngamma,3\ndelta,4\nepsilon,5\n"
V1_ROWS = [["alpha", 1], ["beta", 2]]
V2_ROWS = [["gamma", 3], ["delta", 4], ["epsilon", 5]]
NOT_TABULAR = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"


# ---------------------------------------------------------------- mutable origin

class _Origin:
    """HTTP origin whose content per path can be changed during a test."""

    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}  # path -> (status, body)
        self.hits = {}

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


def _make_handler(origin):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            with origin.lock:
                origin.hits[path] = origin.hits.get(path, 0) + 1
                status, body = origin.content.get(path, (404, b"missing"))
            self.send_response(status)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return H


@pytest.fixture(scope="module")
def origin():
    o = _Origin()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(o))
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    o.base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield o
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------- datagate helpers

def _env(cache_value):
    env = _clean_env()
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    return env


def _start(cache_value, timeout=20.0):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=_env(cache_value),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, f"http://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.1)
    stop_server(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture
def gate():
    procs = []

    def _gate(cache_value=None):
        proc, base = _start(cache_value)
        procs.append(proc)
        return base

    yield _gate
    for p in procs:
        stop_server(p)


def convert(base, source, force=0, extra=""):
    qs = "source=" + urllib.parse.quote(source, safe="")
    qs += "&force" * force
    qs += extra
    return http_get(f"{base}/convert?{qs}")


def rows_of(base, endpoint):
    r = http_get(base + endpoint)
    assert r.status == 200, r.body
    return r.json()["rows"]


def _ok(r):
    assert r.status == 200, r.body
    body = r.json()
    assert body["ok"] is True
    return body


# ---------------------------------------------------------------- default caching

def test_default_cache_returns_cached_data(gate, origin):
    base = gate()
    path = "/default_cached.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    assert rows_of(base, first["endpoint"]) == V1_ROWS
    origin.set(path, V2)
    second = _ok(convert(base, src))
    assert second["endpoint"] == first["endpoint"]
    assert rows_of(base, second["endpoint"]) == V1_ROWS


def test_default_cache_does_not_redownload(gate, origin):
    base = gate()
    path = "/default_nodl.csv"
    origin.set(path, V1)
    src = origin.base + path
    _ok(convert(base, src))
    hits = origin.hit_count(path)
    assert hits >= 1
    _ok(convert(base, src))
    _ok(convert(base, src))
    assert origin.hit_count(path) == hits


def test_cached_response_identical_to_fresh(gate, origin):
    base = gate()
    path = "/identical.csv"
    origin.set(path, V1)
    src = origin.base + path
    fresh = convert(base, src)
    cached = convert(base, src)
    assert fresh.status == cached.status == 200
    assert fresh.json() == cached.json()
    assert fresh.headers.get("Content-Type") == cached.headers.get("Content-Type")


def test_cache_is_per_source(gate, origin):
    base = gate()
    origin.set("/per_a.csv", V1)
    origin.set("/per_b.csv", V2)
    a = _ok(convert(base, origin.base + "/per_a.csv"))
    b = _ok(convert(base, origin.base + "/per_b.csv"))
    assert a["endpoint"] != b["endpoint"]
    assert rows_of(base, a["endpoint"]) == V1_ROWS
    assert rows_of(base, b["endpoint"]) == V2_ROWS


def test_failed_convert_is_not_cached(gate, origin):
    base = gate()
    path = "/fails_then_ok.csv"
    origin.set(path, b"boom", status=500)
    src = origin.base + path
    r = convert(base, src)
    assert r.status == 404
    assert r.json()["ok"] is False
    origin.set(path, V1)
    body = _ok(convert(base, src))
    assert rows_of(base, body["endpoint"]) == V1_ROWS


# ---------------------------------------------------------------- force

def test_force_reingests_and_replaces(gate, origin):
    base = gate()
    path = "/force_replace.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, V2)
    hits = origin.hit_count(path)
    forced = _ok(convert(base, src, force=1))
    assert forced["endpoint"] == first["endpoint"]
    assert origin.hit_count(path) == hits + 1
    assert rows_of(base, forced["endpoint"]) == V2_ROWS
    # Subsequent non-forced request returns the replaced cached dataset.
    origin.set(path, V1)
    again = _ok(convert(base, src))
    assert again["endpoint"] == first["endpoint"]
    assert rows_of(base, again["endpoint"]) == V2_ROWS


def test_force_response_identical_shape(gate, origin):
    base = gate()
    path = "/force_shape.csv"
    origin.set(path, V1)
    src = origin.base + path
    plain = _ok(convert(base, src))
    forced = _ok(convert(base, src, force=1))
    assert plain == forced


def test_force_on_uncached_source(gate, origin):
    base = gate()
    path = "/force_first.csv"
    origin.set(path, V1)
    body = _ok(convert(base, origin.base + path, force=1))
    assert rows_of(base, body["endpoint"]) == V1_ROWS


def test_force_repeated_is_400(gate, origin):
    base = gate()
    path = "/force_twice.csv"
    origin.set(path, V1)
    src = origin.base + path
    r = convert(base, src, force=2)
    assert r.status == 400
    body = r.json()
    assert body["ok"] is False
    assert isinstance(body.get("error"), str) and body["error"]


def test_force_repeated_with_values_is_400(gate, origin):
    base = gate()
    path = "/force_twice_vals.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, V2)
    r = convert(base, src, extra="&force=1&force=1")
    assert r.status == 400
    assert r.json()["ok"] is False
    # Rejected request does not replace stored data.
    assert rows_of(base, first["endpoint"]) == V1_ROWS


def test_forced_failure_http_error_keeps_prior(gate, origin):
    base = gate()
    path = "/force_fail_http.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, b"boom", status=500)
    r = convert(base, src, force=1)
    assert r.status == 404
    body = r.json()
    assert body["ok"] is False
    assert isinstance(body.get("error"), str)
    assert rows_of(base, first["endpoint"]) == V1_ROWS


def test_forced_failure_not_tabular_keeps_prior(gate, origin):
    base = gate()
    path = "/force_fail_parse.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, NOT_TABULAR)
    r = convert(base, src, force=1)
    assert r.status == 400
    assert r.json()["ok"] is False
    assert rows_of(base, first["endpoint"]) == V1_ROWS
    # A later non-forced convert still serves the prior cached dataset.
    again = _ok(convert(base, src))
    assert again["endpoint"] == first["endpoint"]
    assert rows_of(base, first["endpoint"]) == V1_ROWS


# ---------------------------------------------------------------- CACHE_ENABLED

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", "ON"])
def test_cache_enabled_true_values(gate, origin, value):
    base = gate(value)
    path = f"/enabled_{value}.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, V2)
    second = _ok(convert(base, src))
    assert second["endpoint"] == first["endpoint"]
    assert rows_of(base, second["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("value", ["0", "false", "False", "NO", "off", "Off"])
def test_cache_disabled_values_reingest(gate, origin, value):
    base = gate(value)
    path = f"/disabled_{value}.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    assert rows_of(base, first["endpoint"]) == V1_ROWS
    hits = origin.hit_count(path)
    origin.set(path, V2)
    second = _ok(convert(base, src))
    assert second["endpoint"] == first["endpoint"]
    assert origin.hit_count(path) == hits + 1
    assert rows_of(base, second["endpoint"]) == V2_ROWS


def test_cache_disabled_force_no_extra_effect(gate, origin):
    base = gate("false")
    path = "/disabled_force.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, V2)
    forced = _ok(convert(base, src, force=1))
    assert forced == first
    assert rows_of(base, forced["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "truee", "y", "n", "-1"])
def test_invalid_cache_enabled_fails_startup(value):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=_env(value),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        stop_server(proc)
        pytest.fail(f"datagate kept running with CACHE_ENABLED={value!r}")
    assert code != 0
