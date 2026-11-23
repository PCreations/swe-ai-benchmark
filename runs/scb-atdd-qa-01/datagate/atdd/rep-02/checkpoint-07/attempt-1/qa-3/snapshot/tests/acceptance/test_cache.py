"""Acceptance tests for /convert caching, CACHE_ENABLED and the `force` flag."""

import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

import pytest

from conftest import ENTRY, ROOT, Datagate, free_port, stop_datagate
from test_datagate import assert_error

V1 = b"name,age\nAlice,30\nBob,25\n"
V2 = b"name,age\nCarol,40\nDave,50\nEve,60\n"
V1_ROWS = [["Alice", 30], ["Bob", 25]]
V2_ROWS = [["Carol", 40], ["Dave", 50], ["Eve", 60]]


# ---------------------------------------------------------------- mutable origin

class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}  # path -> bytes or int status
        self.hits = {}

    def set(self, path, value):
        with self.lock:
            self.content[path] = value

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


@pytest.fixture(scope="module")
def origin():
    state = _State()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            with state.lock:
                state.hits[path] = state.hits.get(path, 0) + 1
                value = state.content.get(path, 404)
            if isinstance(value, int):
                self.send_response(value)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(value)))
            self.end_headers()
            self.wfile.write(value)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    yield base, state
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------- datagate launch

def _env(cache_value):
    env = dict(os.environ)
    env.pop("CACHE_ENABLED", None)
    env.pop("DATAGATE_CONFIG", None)
    # Isolated storage per instance: datasets persisted by a previous test run
    # must not leak into this one (ids are deterministic per source URL).
    env["STORAGE_DIR"] = tempfile.mkdtemp(prefix="dg_cache_")
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    return env


def start(cache_value=None):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT,
        env=_env(cache_value),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return Datagate(port, proc)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture(scope="module")
def cached():
    inst = start(None)
    yield inst
    stop_datagate(inst.proc)


@pytest.fixture(scope="module")
def uncached():
    inst = start("false")
    yield inst
    stop_datagate(inst.proc)


def convert_raw(dg, query):
    """GET /convert with a pre-built query string (allows repeated/blank keys)."""
    status, _, raw = dg.request("GET", "/convert?" + query)
    import json
    try:
        body = json.loads(raw.decode("utf-8"))
    except Exception:
        body = None
    return status, body


def q(source, *extra):
    parts = ["source=" + urllib.parse.quote(source, safe="")]
    parts.extend(extra)
    return "&".join(parts)


def rows_of(dg, endpoint):
    status, _, body = dg.get(endpoint)
    assert status == 200, body
    return body["rows"]


def ok_convert(dg, query):
    status, body = convert_raw(dg, query)
    assert status == 200, body
    assert body["ok"] is True
    return body


# ---------------------------------------------------------------- default caching

def test_default_cache_does_not_redownload(cached, origin):
    base, state = origin
    path = "/c_default.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src))
    assert state.count(path) == 1
    state.set(path, V2)
    second = ok_convert(cached, q(src))
    assert second == first
    assert state.count(path) == 1
    assert rows_of(cached, first["endpoint"]) == V1_ROWS


def test_cache_response_identical_to_fresh(cached, origin):
    base, state = origin
    path = "/c_identical.csv"
    state.set(path, V1)
    src = base + path
    s1, b1 = convert_raw(cached, q(src))
    s2, b2 = convert_raw(cached, q(src))
    assert s1 == s2 == 200
    assert b1 == b2
    assert set(b2.keys()) == {"ok", "endpoint"}


def test_cache_is_per_source(cached, origin):
    base, state = origin
    state.set("/c_a.csv", V1)
    state.set("/c_b.csv", V2)
    a = ok_convert(cached, q(base + "/c_a.csv"))
    b = ok_convert(cached, q(base + "/c_b.csv"))
    assert a["endpoint"] != b["endpoint"]
    assert rows_of(cached, a["endpoint"]) == V1_ROWS
    assert rows_of(cached, b["endpoint"]) == V2_ROWS
    assert state.count("/c_a.csv") == 1
    assert state.count("/c_b.csv") == 1


def test_failed_convert_is_not_cached(cached, origin):
    base, state = origin
    path = "/c_fail_then_ok.csv"
    state.set(path, 500)
    status, body = convert_raw(cached, q(base + path))
    assert_error(status, body, 404)
    state.set(path, V1)
    ok = ok_convert(cached, q(base + path))
    assert rows_of(cached, ok["endpoint"]) == V1_ROWS


# ---------------------------------------------------------------- force

@pytest.mark.parametrize("flag", ["force", "force=", "force=1", "force=true", "force=no"])
def test_force_reingests_and_replaces(cached, origin, flag):
    base, state = origin
    path = "/c_force_" + flag.replace("=", "_") + ".csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, V2)
    forced = ok_convert(cached, q(src, flag))
    assert state.count(path) == 2
    assert set(forced.keys()) == {"ok", "endpoint"}
    # Endpoint identity after a cached forced refresh is covered by
    # test_qa_force_refresh.py (QA checkpoint 7 round 1); check the data only.
    assert rows_of(cached, forced["endpoint"]) == V2_ROWS
    # The refreshed dataset is now the cached one, served from the original
    # URL-derived endpoint (QA cp7 round 2 "no force after refresh updated").
    state.set(path, V1)
    again = ok_convert(cached, q(src))
    assert again == first
    assert rows_of(cached, again["endpoint"]) == V2_ROWS
    assert state.count(path) == 2
    assert rows_of(cached, forced["endpoint"]) == V2_ROWS


def test_force_on_first_request(cached, origin):
    base, state = origin
    path = "/c_force_first.csv"
    state.set(path, V1)
    body = ok_convert(cached, q(base + path, "force"))
    assert rows_of(cached, body["endpoint"]) == V1_ROWS
    assert state.count(path) == 1


@pytest.mark.parametrize("extra", [
    ("force=1", "force=1"),
    ("force", "force"),
    ("force=", "force=true"),
    ("force=1", "force=0", "force=2"),
])
def test_repeated_force_is_400(cached, origin, extra):
    base, state = origin
    path = "/c_dupforce.csv"
    state.set(path, V1)
    status, body = convert_raw(cached, q(base + path, *extra))
    assert_error(status, body, 400)


def test_repeated_force_does_not_replace(cached, origin):
    base, state = origin
    path = "/c_dupforce_keep.csv"
    state.set(path, V1)
    first = ok_convert(cached, q(base + path))
    state.set(path, V2)
    status, body = convert_raw(cached, q(base + path, "force", "force"))
    assert_error(status, body, 400)
    assert rows_of(cached, first["endpoint"]) == V1_ROWS


def test_forced_failure_keeps_prior_dataset_http_error(cached, origin):
    base, state = origin
    path = "/c_force_fail_http.csv"
    state.set(path, V1)
    first = ok_convert(cached, q(base + path))
    state.set(path, 500)
    status, body = convert_raw(cached, q(base + path, "force"))
    assert_error(status, body, 404)
    assert rows_of(cached, first["endpoint"]) == V1_ROWS


def test_forced_failure_keeps_prior_dataset_parse_error(cached, origin):
    base, state = origin
    path = "/c_force_fail_empty.csv"
    state.set(path, V1)
    first = ok_convert(cached, q(base + path))
    state.set(path, b"")
    status, body = convert_raw(cached, q(base + path, "force"))
    assert_error(status, body, 400)
    assert rows_of(cached, first["endpoint"]) == V1_ROWS
    # Still served from cache afterwards.
    state.set(path, V2)
    again = ok_convert(cached, q(base + path))
    assert again == first
    assert rows_of(cached, first["endpoint"]) == V1_ROWS


def test_force_validation_errors_unchanged(cached):
    status, body = convert_raw(cached, "force")
    assert_error(status, body, 400)
    status, body = convert_raw(cached, "source=ftp%3A%2F%2Fexample.com%2Fa.csv&force")
    assert_error(status, body, 400)


# ---------------------------------------------------------------- CACHE_ENABLED

def test_disabled_cache_redownloads_every_time(uncached, origin):
    base, state = origin
    path = "/u_redownload.csv"
    state.set(path, V1)
    first = ok_convert(uncached, q(base + path))
    assert rows_of(uncached, first["endpoint"]) == V1_ROWS
    state.set(path, V2)
    second = ok_convert(uncached, q(base + path))
    assert state.count(path) == 2
    # Re-ingestion replaces the dataset behind the same (URL-derived) endpoint.
    assert second == first
    assert rows_of(uncached, first["endpoint"]) == V2_ROWS
    third = ok_convert(uncached, q(base + path))
    assert state.count(path) == 3
    assert third == first
    assert rows_of(uncached, first["endpoint"]) == V2_ROWS


def test_disabled_cache_force_no_additional_effect(uncached, origin):
    base, state = origin
    path = "/u_force.csv"
    state.set(path, V1)
    first = ok_convert(uncached, q(base + path, "force"))
    state.set(path, V2)
    second = ok_convert(uncached, q(base + path, "force"))
    assert state.count(path) == 2
    assert second == first
    assert rows_of(uncached, first["endpoint"]) == V2_ROWS


def test_disabled_cache_reingest_error_codes(uncached, origin):
    base, state = origin
    path = "/u_err.csv"
    state.set(path, V1)
    ok_convert(uncached, q(base + path))
    state.set(path, 500)
    status, body = convert_raw(uncached, q(base + path))
    assert_error(status, body, 404)
    state.set(path, b"")
    status, body = convert_raw(uncached, q(base + path))
    assert_error(status, body, 400)


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "No", "off", "OFF"])
def test_cache_enabled_false_values(origin, value):
    base, state = origin
    path = "/u_val_" + value + ".csv"
    state.set(path, V1)
    dg = start(value)
    try:
        ok_convert(dg, q(base + path))
        ok_convert(dg, q(base + path))
        assert state.count(path) == 2
    finally:
        stop_datagate(dg.proc)


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", "On"])
def test_cache_enabled_true_values(origin, value):
    base, state = origin
    path = "/e_val_" + value + ".csv"
    state.set(path, V1)
    dg = start(value)
    try:
        first = ok_convert(dg, q(base + path))
        state.set(path, V2)
        second = ok_convert(dg, q(base + path))
        assert second == first
        assert state.count(path) == 1
        assert rows_of(dg, first["endpoint"]) == V1_ROWS
    finally:
        stop_datagate(dg.proc)


@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "t", "y", "nope", "truee", "-1"])
def test_cache_enabled_invalid_fails_startup(value):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT,
        env=_env(value),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        stop_datagate(proc)
        pytest.fail(f"datagate started with invalid CACHE_ENABLED={value!r}")
    assert code != 0
