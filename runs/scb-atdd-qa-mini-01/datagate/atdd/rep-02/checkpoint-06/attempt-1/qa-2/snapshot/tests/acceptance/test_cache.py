"""Acceptance tests for checkpoint 5: /convert caching and cache controls."""
import os
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ROOT, Client, free_port, http_get

# ----------------------------------------------------------------- mutable remote

# path -> (status, body bytes); hits counts GET requests per path.
_CONTENT = {}
_HITS = {}
_LOCK = threading.Lock()


def set_content(path, body, status=200):
    with _LOCK:
        _CONTENT[path] = (status, body)


def hits(path):
    with _LOCK:
        return _HITS.get(path, 0)


class _MutableHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        with _LOCK:
            _HITS[path] = _HITS.get(path, 0) + 1
            status, body = _CONTENT.get(path, (404, b"not found"))
        self.send_response(status)
        self.send_header("Content-Type", "text/csv" if status == 200 else "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def mremote():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MutableHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()
    server.server_close()


# ----------------------------------------------------------------- datagate launcher

def _env(cache_value):
    env = dict(os.environ)
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    return env


def _start(cache_value):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=_env(cache_value),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:%d" % port
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return proc, None
        try:
            http_get(base + "/__ready_probe__", timeout=1)
            return proc, Client(base)
        except Exception:
            time.sleep(0.1)
    return proc, None


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def _server_fixture(cache_value):
    proc, client = _start(cache_value)
    if client is None:
        _stop(proc)
        pytest.fail("datagate did not start with CACHE_ENABLED=%r" % (cache_value,))
    return proc, client


@pytest.fixture(scope="module")
def cached():
    proc, client = _server_fixture(None)
    yield client
    _stop(proc)


@pytest.fixture(scope="module")
def uncached():
    proc, client = _server_fixture("false")
    yield client
    _stop(proc)


# ----------------------------------------------------------------- helpers

V1 = b"id,name\n1,alpha\n2,bravo\n"
V2 = b"id,name\n1,ALPHA\n2,BRAVO\n3,CHARLIE\n"
V1_ROWS = [[1, "alpha"], [2, "bravo"]]
V2_ROWS = [[1, "ALPHA"], [2, "BRAVO"], [3, "CHARLIE"]]


def convert(client, source, extra=()):
    pairs = [("source", source)] + list(extra)
    return client.get("/convert", pairs)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def rows(client, endpoint):
    return ok(client.get(endpoint))["rows"]


# ----------------------------------------------------------------- default caching

def test_cache_default_returns_cached_dataset(cached, mremote):
    path = "/c5/default_cached.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert hits(path) == 1
    set_content(path, V2)
    second_resp = convert(cached, mremote + path)
    second = ok(second_resp)
    assert second == first
    assert hits(path) == 1  # not re-downloaded
    assert rows(cached, second["endpoint"]) == V1_ROWS


def test_cache_response_identical_to_fresh(cached, mremote):
    path = "/c5/identical.csv"
    set_content(path, V1)
    fresh = convert(cached, mremote + path)
    again = convert(cached, mremote + path)
    assert fresh.status == again.status == 200
    assert fresh.json() == again.json()
    assert set(fresh.json().keys()) == {"ok", "endpoint"}


def test_cache_serves_when_remote_goes_down(cached, mremote):
    path = "/c5/remote_down.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, b"gone", status=500)
    second = ok(convert(cached, mremote + path))
    assert second == first
    assert rows(cached, second["endpoint"]) == V1_ROWS


# ----------------------------------------------------------------- force

@pytest.mark.parametrize("value", [""])
def test_force_reingests_and_replaces(cached, mremote, value):
    path = "/c5/force_%s.csv" % (value or "blank")
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    # CP6 QA round 1: refresh replaces the dataset under the same deterministic endpoint.
    assert forced["endpoint"] == first["endpoint"]
    assert hits(path) == 2
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    # Subsequent un-forced request returns the replaced cached dataset.
    set_content(path, V1)
    after = ok(convert(cached, mremote + path))
    assert after == forced
    assert rows(cached, after["endpoint"]) == V2_ROWS


def test_force_bare_flag_in_query(cached, mremote):
    path = "/c5/force_bare.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    url = "/convert?source=%s&force" % urllib.parse.quote(mremote + path, safe="")
    forced = ok(cached.get(url))
    assert forced["endpoint"] == first["endpoint"]
    assert rows(cached, forced["endpoint"]) == V2_ROWS


def test_force_on_first_request(cached, mremote):
    path = "/c5/force_first.csv"
    set_content(path, V1)
    body = ok(convert(cached, mremote + path, [("force", "")]))
    assert rows(cached, body["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("extra", [
    [("force", ""), ("force", "")],
    [("force", "1"), ("force", "1")],
    [("force", ""), ("force", "true")],
])
def test_force_repeated_is_400(cached, mremote, extra):
    path = "/c5/force_repeat.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    assert_error(convert(cached, mremote + path, extra), 400)
    # Rejected request does not replace the cached dataset.
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V1)


def test_force_repeated_is_400_uncached(uncached, mremote):
    path = "/c5/force_repeat_uncached.csv"
    set_content(path, V1)
    assert_error(convert(uncached, mremote + path, [("force", ""), ("force", "")]), 400)


def test_forced_failure_http_error_keeps_prior_dataset(cached, mremote):
    path = "/c5/force_fail_http.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, b"nope", status=404)
    assert_error(convert(cached, mremote + path, [("force", "")]), 404)
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, b"boom", status=500)
    assert_error(convert(cached, mremote + path, [("force", "")]), 404)
    assert rows(cached, first["endpoint"]) == V1_ROWS


def test_forced_failure_unparseable_keeps_prior_dataset(cached, mremote):
    path = "/c5/force_fail_parse.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, b"")
    assert_error(convert(cached, mremote + path, [("force", "")]), 400)
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, b"only_header\n")
    assert_error(convert(cached, mremote + path, [("force", "")]), 400)
    assert rows(cached, first["endpoint"]) == V1_ROWS


def test_forced_failure_bad_charset_keeps_prior_dataset(cached, mremote):
    path = "/c5/force_fail_charset.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    assert_error(convert(cached, mremote + path,
                         [("force", ""), ("charset", "no-such-charset")]), 400)
    assert rows(cached, first["endpoint"]) == V1_ROWS


def test_force_does_not_bypass_source_validation(cached):
    assert_error(cached.get("/convert", [("force", "")]), 400)
    assert_error(cached.get("/convert", [("source", "ftp://x/y.csv"), ("force", "")]), 400)


# ----------------------------------------------------------------- CACHE_ENABLED=false

def test_disabled_always_redownloads(uncached, mremote):
    path = "/c5/disabled.csv"
    set_content(path, V1)
    first = ok(convert(uncached, mremote + path))
    assert rows(uncached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    second = ok(convert(uncached, mremote + path))
    assert second == first
    assert hits(path) == 2
    assert rows(uncached, second["endpoint"]) == V2_ROWS


def test_disabled_force_has_no_additional_effect(uncached, mremote):
    path = "/c5/disabled_force.csv"
    set_content(path, V1)
    first = ok(convert(uncached, mremote + path, [("force", "")]))
    assert rows(uncached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    second = ok(convert(uncached, mremote + path, [("force", "1")]))
    assert second == first
    assert rows(uncached, second["endpoint"]) == V2_ROWS
    assert hits(path) == 2


def test_disabled_failure_keeps_error_codes(uncached, mremote):
    path = "/c5/disabled_fail.csv"
    set_content(path, V1)
    ok(convert(uncached, mremote + path))
    set_content(path, b"x", status=404)
    assert_error(convert(uncached, mremote + path), 404)
    set_content(path, b"")
    assert_error(convert(uncached, mremote + path), 400)


# ----------------------------------------------------------------- CACHE_ENABLED parsing

@pytest.mark.parametrize("value,enabled", [
    ("1", True), ("true", True), ("TRUE", True), ("Yes", True), ("on", True), ("ON", True),
    ("0", False), ("false", False), ("False", False), ("NO", False), ("off", False), ("oFF", False),
])
def test_cache_enabled_values(mremote, value, enabled):
    proc, client = _start(value)
    try:
        assert client is not None, "datagate did not start with CACHE_ENABLED=%r" % value
        path = "/c5/env_" + value + ".csv"
        set_content(path, V1)
        first = ok(convert(client, mremote + path))
        set_content(path, V2)
        second = ok(convert(client, mremote + path))
        assert second == first
        expected = V1_ROWS if enabled else V2_ROWS
        assert rows(client, second["endpoint"]) == expected
    finally:
        _stop(proc)
        set_content("/c5/env_" + value + ".csv", V1)


@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "truee", "y", "n", "-1"])
def test_cache_enabled_invalid_fails_startup(value):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=_env(value),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        code = None
    finally:
        _stop(proc)
    assert code is not None, "datagate kept running with CACHE_ENABLED=%r" % value
    assert code != 0
