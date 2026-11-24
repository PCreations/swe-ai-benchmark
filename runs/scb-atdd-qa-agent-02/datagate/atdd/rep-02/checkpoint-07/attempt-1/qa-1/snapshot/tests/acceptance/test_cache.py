"""Checkpoint 5: /convert result caching, CACHE_ENABLED and the `force` flag.

Uses its own *mutable* local file server (contents can be changed during a
test) and starts dedicated datagate processes with specific environments.
Every test uses source paths unique to itself so tests are order-independent.
"""

import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATAGATE, ROOT, http_get

V1 = b"name,n\nalpha,1\n"
V2 = b"name,n\nbeta,2\ngamma,3\n"
ROWS_V1 = [["alpha", 1]]
ROWS_V2 = [["beta", 2], ["gamma", 3]]
GARBAGE = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4


class _Content:
    def __init__(self):
        self.lock = threading.Lock()
        self.files = {}   # path -> (status, body)
        self.hits = {}

    def set(self, path, body, status=200):
        with self.lock:
            self.files[path] = (status, body)

    def remove(self, path):
        with self.lock:
            self.files.pop(path, None)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


CONTENT = _Content()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        with CONTENT.lock:
            CONTENT.hits[path] = CONTENT.hits.get(path, 0) + 1
            entry = CONTENT.files.get(path)
        if entry is None:
            status, body = 404, b"not found"
        else:
            status, body = entry
        self.send_response(status)
        self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def mutable_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env(cache_value):
    env = dict(os.environ)
    env.pop("HTTP_PROXY", None)
    env.pop("http_proxy", None)
    env.pop("CACHE_ENABLED", None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    return env


def _spawn(cache_value, port):
    return subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_env(cache_value),
    )


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


class _Servers:
    def __init__(self):
        self.procs = []

    def start(self, cache_value):
        port = _free_port()
        proc = _spawn(cache_value, port)
        self.procs.append(proc)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"datagate exited at startup with CACHE_ENABLED={cache_value!r}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    return f"http://127.0.0.1:{port}"
            except OSError:
                time.sleep(0.1)
        pytest.fail("datagate server did not start")

    def close(self):
        for p in self.procs:
            _stop(p)


@pytest.fixture
def start_datagate():
    servers = _Servers()
    yield servers.start
    servers.close()


@pytest.fixture
def cached(start_datagate):
    """A datagate started with no CACHE_ENABLED (caching on by default)."""
    return start_datagate(None)


@pytest.fixture
def uncached(start_datagate):
    return start_datagate("false")


# ---------------------------------------------------------------- helpers

def convert(base, source, extra=""):
    qs = urllib.parse.urlencode({"source": source})
    if extra:
        qs += "&" + extra
    return http_get(f"{base}/convert?{qs}")


def convert_ok(base, source, extra=""):
    r = convert(base, source, extra)
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")
    return r


def rows_of(base, endpoint):
    q = http_get(base + endpoint)
    assert q.status == 200, q.body
    p = q.json()
    assert p["ok"] is True
    return p["rows"]


def assert_error(resp, status):
    assert resp.status == status, resp.body
    data = resp.json()
    assert data["ok"] is False
    assert isinstance(data["error"], str) and data["error"]


# ---------------------------------------------------------------- default caching

def test_default_cache_serves_cached_dataset(cached, mutable_server):
    path = "/c_default.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    r1 = convert_ok(cached, src)
    ep = r1.json()["endpoint"]
    assert rows_of(cached, ep) == ROWS_V1
    CONTENT.set(path, V2)
    r2 = convert_ok(cached, src)
    assert r2.json()["endpoint"] == ep
    assert rows_of(cached, ep) == ROWS_V1


def test_cache_hit_response_identical_to_fresh(cached, mutable_server):
    path = "/c_identical.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    r1 = convert_ok(cached, src)
    r2 = convert_ok(cached, src)
    assert r2.status == r1.status
    assert r2.json() == r1.json()
    assert r2.body == r1.body
    assert r2.headers.get("Content-Type") == r1.headers.get("Content-Type")


def test_cache_hit_does_not_redownload(cached, mutable_server):
    path = "/c_nodownload.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    convert_ok(cached, src)
    first = CONTENT.hit_count(path)
    assert first >= 1
    convert_ok(cached, src)
    convert_ok(cached, src)
    assert CONTENT.hit_count(path) == first


def test_cache_does_not_store_failures(cached, mutable_server):
    path = "/c_fail_first.csv"
    CONTENT.remove(path)
    src = mutable_server + path
    assert_error(convert(cached, src), 404)
    CONTENT.set(path, V1)
    r = convert_ok(cached, src)
    assert rows_of(cached, r.json()["endpoint"]) == ROWS_V1


def test_cache_keyed_by_source_url(cached, mutable_server):
    CONTENT.set("/c_key_a.csv", V1)
    CONTENT.set("/c_key_b.csv", V2)
    ea = convert_ok(cached, mutable_server + "/c_key_a.csv").json()["endpoint"]
    eb = convert_ok(cached, mutable_server + "/c_key_b.csv").json()["endpoint"]
    assert ea != eb
    assert rows_of(cached, ea) == ROWS_V1
    assert rows_of(cached, eb) == ROWS_V2


# ---------------------------------------------------------------- force

# Only the bare presence form is a valid force flag. QA round 1 found that
# `force=<value>` must be rejected with 400, so "force=" and "force=1" were
# removed here (see test_qa_round1_force.py).
@pytest.mark.parametrize("flag", ["force"])
def test_force_reingests_and_replaces(cached, mutable_server, flag):
    path = f"/c_force_{flag.replace('=', '_eq_')}.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, V2)
    r = convert_ok(cached, src, flag)
    assert r.json()["endpoint"] == ep
    assert rows_of(cached, ep) == ROWS_V2
    # subsequent unforced request now serves the replaced dataset
    CONTENT.set(path, V1)
    r = convert_ok(cached, src)
    assert r.json()["endpoint"] == ep
    assert rows_of(cached, ep) == ROWS_V2


def test_force_redownloads(cached, mutable_server):
    path = "/c_force_download.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    convert_ok(cached, src)
    before = CONTENT.hit_count(path)
    convert_ok(cached, src, "force")
    assert CONTENT.hit_count(path) > before


def test_force_on_first_request(cached, mutable_server):
    path = "/c_force_first.csv"
    CONTENT.set(path, V1)
    r = convert_ok(cached, mutable_server + path, "force")
    assert rows_of(cached, r.json()["endpoint"]) == ROWS_V1


def test_force_response_identical_shape(cached, mutable_server):
    path = "/c_force_shape.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    r1 = convert_ok(cached, src)
    r2 = convert_ok(cached, src, "force")
    assert r2.json() == r1.json()


@pytest.mark.parametrize("extra", [
    "force&force", "force=1&force=1", "force&force=1", "force=&force=",
])
def test_repeated_force_is_400(cached, mutable_server, extra):
    path = "/c_force_repeat.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, V2)
    assert_error(convert(cached, src, extra), 400)
    # the rejected request did not re-ingest
    assert rows_of(cached, ep) == ROWS_V1
    CONTENT.set(path, V1)


def test_repeated_force_without_prior_dataset_is_400(cached, mutable_server):
    path = "/c_force_repeat_fresh.csv"
    CONTENT.set(path, V1)
    assert_error(convert(cached, mutable_server + path, "force&force"), 400)


def test_force_missing_source_still_400(cached):
    assert_error(http_get(cached + "/convert?force"), 400)


def test_force_failure_remote_404_keeps_prior(cached, mutable_server):
    path = "/c_force_fail404.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.remove(path)
    assert_error(convert(cached, src, "force"), 404)
    assert rows_of(cached, ep) == ROWS_V1


def test_force_failure_remote_500_keeps_prior(cached, mutable_server):
    path = "/c_force_fail500.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, b"boom", status=500)
    assert_error(convert(cached, src, "force"), 404)
    assert rows_of(cached, ep) == ROWS_V1


def test_force_failure_parse_error_keeps_prior(cached, mutable_server):
    path = "/c_force_failparse.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, GARBAGE)
    assert_error(convert(cached, src, "force"), 400)
    assert rows_of(cached, ep) == ROWS_V1


def test_force_failure_bad_charset_keeps_prior(cached, mutable_server):
    path = "/c_force_failcharset.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(cached, src).json()["endpoint"]
    CONTENT.set(path, V2)
    assert_error(convert(cached, src, "force&charset=no-such-charset-xyz"), 400)
    assert rows_of(cached, ep) == ROWS_V1


# ---------------------------------------------------------------- CACHE_ENABLED

def test_cache_disabled_reingests_every_time(uncached, mutable_server):
    path = "/u_reingest.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(uncached, src).json()["endpoint"]
    assert rows_of(uncached, ep) == ROWS_V1
    before = CONTENT.hit_count(path)
    CONTENT.set(path, V2)
    r = convert_ok(uncached, src)
    assert r.json()["endpoint"] == ep
    assert rows_of(uncached, ep) == ROWS_V2
    assert CONTENT.hit_count(path) > before


def test_cache_disabled_force_has_no_extra_effect(uncached, mutable_server):
    path = "/u_force.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(uncached, src, "force").json()["endpoint"]
    assert rows_of(uncached, ep) == ROWS_V1
    CONTENT.set(path, V2)
    r = convert_ok(uncached, src, "force")
    assert r.json()["endpoint"] == ep
    assert rows_of(uncached, ep) == ROWS_V2
    CONTENT.set(path, V1)
    convert_ok(uncached, src)
    assert rows_of(uncached, ep) == ROWS_V1


def test_cache_disabled_repeated_force_still_400(uncached, mutable_server):
    path = "/u_force_repeat.csv"
    CONTENT.set(path, V1)
    assert_error(convert(uncached, mutable_server + path, "force&force"), 400)


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "TRUE", "Yes", "On", "tRuE"])
def test_cache_enabled_true_values(start_datagate, mutable_server, value):
    base = start_datagate(value)
    path = "/t_true.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(base, src).json()["endpoint"]
    CONTENT.set(path, V2)
    convert_ok(base, src)
    assert rows_of(base, ep) == ROWS_V1
    CONTENT.set(path, V1)


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "FALSE", "No", "OFF", "fAlSe"])
def test_cache_enabled_false_values(start_datagate, mutable_server, value):
    base = start_datagate(value)
    path = "/t_false.csv"
    CONTENT.set(path, V1)
    src = mutable_server + path
    ep = convert_ok(base, src).json()["endpoint"]
    CONTENT.set(path, V2)
    convert_ok(base, src)
    assert rows_of(base, ep) == ROWS_V2
    CONTENT.set(path, V1)


@pytest.mark.parametrize("value", [
    "2", "maybe", "enabled", "tru", "y", "f", "truee", "-1",
])
def test_cache_enabled_invalid_fails_startup(value):
    port = _free_port()
    proc = _spawn(value, port)
    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        code = None
    finally:
        _stop(proc)
    assert code is not None, f"datagate kept running with CACHE_ENABLED={value!r}"
    assert code != 0
