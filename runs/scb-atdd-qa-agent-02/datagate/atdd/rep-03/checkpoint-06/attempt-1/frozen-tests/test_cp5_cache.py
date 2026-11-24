"""Checkpoint 5: caching and cache controls for /convert."""
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATAGATE, ROOT, Datagate, free_port, stop_datagate

V1 = b"name,age\nalice,30\nbob,25\n"
V2 = b"name,age\ncarol,40\n"


class MutableFiles:
    """In-memory file server whose content can change and which counts hits."""

    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}   # path -> (status, body)
        self.hits = {}

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


@pytest.fixture(scope="module")
def mfiles():
    store = MutableFiles()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            with store.lock:
                store.hits[path] = store.hits.get(path, 0) + 1
                status, body = store.content.get(path, (404, b"not found"))
            self.send_response(status)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    store.base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield store
    srv.shutdown()
    srv.server_close()


def launch(cache_value=None):
    env = dict(os.environ)
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, Datagate(port)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture
def server_factory():
    procs = []

    def make(cache_value=None):
        proc, client = launch(cache_value)
        procs.append(proc)
        return client

    yield make
    for p in procs:
        stop_datagate(p)


def convert_raw(dg, query):
    return dg.request("/convert?" + query)


def q(source, extra=""):
    s = "source=" + urllib.parse.quote(source, safe="")
    return s + ("&" + extra if extra else "")


def rows_of(dg, endpoint):
    status, _, data = dg.request(endpoint)
    assert status == 200, (status, data)
    return data["rows"]


def assert_error(status, data, expected):
    assert status == expected, (status, data)
    assert isinstance(data, dict), data
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


# ---------- default: caching enabled ----------

def test_default_cache_serves_cached_dataset(server_factory, mfiles):
    dg = server_factory()
    path = "/c_default.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    assert mfiles.count(path) == 1
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src))
    assert s2 == 200, d2
    assert d2 == d1  # cached response identical to fresh one
    assert mfiles.count(path) == 1  # not re-downloaded
    assert rows_of(dg, d2["endpoint"]) == [["alice", 30], ["bob", 25]]


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", "ON"])
def test_cache_enabled_true_values(server_factory, mfiles, value):
    dg = server_factory(value)
    path = f"/c_true_{value}.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src))
    assert s2 == 200 and d2 == d1
    assert mfiles.count(path) == 1
    assert rows_of(dg, d1["endpoint"]) == [["alice", 30], ["bob", 25]]


# ---------- caching disabled ----------

@pytest.mark.parametrize("value", ["0", "false", "FALSE", "No", "off", "Off"])
def test_cache_disabled_redownloads_and_replaces(server_factory, mfiles, value):
    dg = server_factory(value)
    path = f"/c_false_{value}.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    assert rows_of(dg, d1["endpoint"]) == [["alice", 30], ["bob", 25]]
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src))
    assert s2 == 200, d2
    assert d2 == d1  # same dataset id/endpoint
    assert mfiles.count(path) == 2
    assert rows_of(dg, d2["endpoint"]) == [["carol", 40]]


def test_cache_disabled_force_has_no_extra_effect(server_factory, mfiles):
    dg = server_factory("false")
    path = "/c_false_force.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src, "force"))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src, "force"))
    assert s2 == 200 and d2 == d1
    assert mfiles.count(path) == 2
    assert rows_of(dg, d2["endpoint"]) == [["carol", 40]]


@pytest.mark.parametrize("value", ["2", "maybe", "enabled", "truee", "", "y", "n"])
def test_invalid_cache_enabled_fails_startup(value):
    env = dict(os.environ)
    env["CACHE_ENABLED"] = value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    try:
        rc = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        stop_datagate(proc)
        pytest.fail(f"datagate started despite invalid CACHE_ENABLED={value!r}")
    assert rc != 0


# ---------- force ----------

# Only the bare presence flag is valid (QA round 1: value-bearing force is 400).
@pytest.mark.parametrize("flag", ["force"])
def test_force_reingests_and_replaces(server_factory, mfiles, flag):
    dg = server_factory()
    path = f"/c_force_{flag.replace('=', '_eq_')}.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    s2, _, d2 = convert_raw(dg, q(src, flag))
    assert s2 == 200, d2
    assert d2 == d1
    assert mfiles.count(path) == 2
    assert rows_of(dg, d2["endpoint"]) == [["carol", 40]]
    # A subsequent unforced request uses the replaced cache entry.
    mfiles.set(path, V1)
    s3, _, d3 = convert_raw(dg, q(src))
    assert s3 == 200 and d3 == d1
    assert mfiles.count(path) == 2
    assert rows_of(dg, d3["endpoint"]) == [["carol", 40]]


@pytest.mark.parametrize("extra", ["force&force", "force=1&force=1", "force&force=", "force=1&force=2"])
def test_duplicate_force_is_400(server_factory, mfiles, extra):
    dg = server_factory()
    path = "/c_dupforce.csv"
    mfiles.set(path, V1)
    status, _, data = convert_raw(dg, q(mfiles.base + path, extra))
    assert_error(status, data, 400)


def test_duplicate_force_does_not_replace_cached(server_factory, mfiles):
    dg = server_factory()
    path = "/c_dupforce_keep.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, V2)
    status, _, data = convert_raw(dg, q(src, "force&force"))
    assert_error(status, data, 400)
    assert rows_of(dg, d1["endpoint"]) == [["alice", 30], ["bob", 25]]


# ---------- forced re-ingestion failures ----------

@pytest.mark.parametrize("status_code,body,expected", [
    (500, b"boom", 404),        # remote error -> existing 404 code
    (200, b"", 400),            # unparseable -> existing 400 code
    (200, b"a,b,c\n", 400),     # header only -> existing 400 code
])
def test_forced_failure_keeps_prior_dataset(server_factory, mfiles, status_code, body, expected):
    dg = server_factory()
    path = f"/c_forcefail_{status_code}_{len(body)}.csv"
    mfiles.set(path, V1)
    src = mfiles.base + path
    s1, _, d1 = convert_raw(dg, q(src))
    assert s1 == 200, d1
    mfiles.set(path, body, status=status_code)
    status, _, data = convert_raw(dg, q(src, "force"))
    assert_error(status, data, expected)
    assert rows_of(dg, d1["endpoint"]) == [["alice", 30], ["bob", 25]]


def test_failed_convert_is_not_cached(server_factory, mfiles):
    dg = server_factory()
    path = "/c_failfirst.csv"
    mfiles.set(path, b"boom", status=500)
    src = mfiles.base + path
    status, _, data = convert_raw(dg, q(src))
    assert_error(status, data, 404)
    mfiles.set(path, V1)
    s2, _, d2 = convert_raw(dg, q(src))
    assert s2 == 200, d2
    assert rows_of(dg, d2["endpoint"]) == [["alice", 30], ["bob", 25]]
