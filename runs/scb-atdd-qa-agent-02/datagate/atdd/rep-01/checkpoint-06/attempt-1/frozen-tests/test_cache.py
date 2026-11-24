"""Checkpoint: /convert caching, CACHE_ENABLED and the `force` flag."""
import itertools
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ENTRY, REPO_ROOT, Client, _free_port

V1 = b"name,value\nalpha,1\nbeta,2\n"
V2 = b"name,value\ngamma,3\ndelta,4\nepsilon,5\n"
V1_ROWS = [["alpha", 1], ["beta", 2]]
V2_ROWS = [["gamma", 3], ["delta", 4], ["epsilon", 5]]

_counter = itertools.count()


class MutableSource:
    """In-memory HTTP source whose content can change between requests."""

    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}  # path -> (status, body)
        self.hits = {}
        src = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with src.lock:
                    src.hits[path] = src.hits.get(path, 0) + 1
                    status, body = src.content.get(path, (404, b"missing"))
                self.send_response(status)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def new_url(self, body=V1, status=200):
        path = "/src%d.csv" % next(_counter)
        self.set(path, body, status)
        return path, self.base + path

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def source():
    s = MutableSource()
    yield s
    s.close()


def _start(cache_value=None, unset=False):
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=str(REPO_ROOT), stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return proc, None
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return proc, Client("http://127.0.0.1:%d" % port)
        except OSError:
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


@pytest.fixture
def server_factory():
    procs = []

    def make(cache_value=None):
        proc, client = _start(cache_value)
        procs.append(proc)
        if client is None:
            pytest.fail("datagate did not start with CACHE_ENABLED=%r"
                        % cache_value)
        return client

    yield make
    for p in procs:
        _stop(p)


@pytest.fixture
def default_client(server_factory):
    return server_factory(None)


def convert_raw(client, query):
    """GET /convert with a raw query string (to control `force` presence)."""
    return client.get("/convert?" + query)


def q(url, extra=""):
    s = "source=" + urllib.parse.quote(url, safe="")
    return s + ("&" + extra if extra else "")


def rows_of(client, endpoint):
    status, _, body = client.get(endpoint)
    assert status == 200, body
    assert body["ok"] is True
    return body["rows"]


def assert_error(status, body, expected):
    assert status == expected, body
    assert isinstance(body, dict), body
    assert body.get("ok") is False
    assert isinstance(body.get("error"), str) and body["error"]


# ------------------------------------------------------------ default cache

def test_default_cache_reuses_dataset_without_redownload(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    assert source.count(path) == 1
    source.set(path, V2)
    s2, _, b2 = default_client.convert(url)
    assert s2 == 200, b2
    assert source.count(path) == 1
    assert rows_of(default_client, b2["endpoint"]) == V1_ROWS


def test_cached_response_identical_to_fresh(default_client, source):
    _, url = source.new_url(V1)
    s1, h1, b1 = default_client.convert(url)
    s2, h2, b2 = default_client.convert(url)
    assert s1 == s2 == 200
    assert b1 == b2
    assert b1 == {"ok": True, "endpoint": b1["endpoint"]}
    assert h1.get("Content-Type") == h2.get("Content-Type")


def test_cache_hit_after_source_goes_away(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, b"gone", status=500)
    s2, _, b2 = default_client.convert(url)
    assert s2 == 200, b2
    assert b2 == b1
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


# ------------------------------------------------------------ force flag

def test_force_reingests_and_replaces(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, V2)
    s2, _, b2 = convert_raw(default_client, q(url, "force"))
    assert s2 == 200, b2
    assert b2 == b1
    assert source.count(path) == 2
    assert rows_of(default_client, b1["endpoint"]) == V2_ROWS
    # Subsequent non-forced request serves the replaced cached data.
    s3, _, b3 = default_client.convert(url)
    assert s3 == 200 and b3 == b1
    assert source.count(path) == 2
    assert rows_of(default_client, b1["endpoint"]) == V2_ROWS


def test_force_with_empty_value_is_presence(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, V2)
    s2, _, b2 = convert_raw(default_client, q(url, "force="))
    assert s2 == 200, b2
    assert rows_of(default_client, b1["endpoint"]) == V2_ROWS


def test_force_on_first_request_succeeds(default_client, source):
    path, url = source.new_url(V1)
    s, _, b = convert_raw(default_client, q(url, "force"))
    assert s == 200, b
    assert b["ok"] is True and b["endpoint"].startswith("/datasets/")
    assert rows_of(default_client, b["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("extra", ["force&force", "force=&force=",
                                   "force=1&force=2", "force&force&force"])
def test_duplicate_force_is_400(default_client, source, extra):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, V2)
    s, _, b = convert_raw(default_client, q(url, extra))
    assert_error(s, b, 400)
    # Rejected request did not re-ingest.
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


def test_forced_failure_keeps_prior_dataset_remote_500(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, b"boom", status=500)
    s2, _, b2 = convert_raw(default_client, q(url, "force"))
    assert_error(s2, b2, 404)
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


def test_forced_failure_keeps_prior_dataset_non_tabular(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, b"name,value\n")
    s2, _, b2 = convert_raw(default_client, q(url, "force"))
    assert_error(s2, b2, 400)
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


def test_forced_failure_then_cached_request_serves_prior(default_client, source):
    path, url = source.new_url(V1)
    s1, _, b1 = default_client.convert(url)
    assert s1 == 200, b1
    source.set(path, b"boom", status=500)
    s2, _, b2 = convert_raw(default_client, q(url, "force"))
    assert_error(s2, b2, 404)
    source.set(path, V2)
    s3, _, b3 = default_client.convert(url)
    assert s3 == 200 and b3 == b1
    assert rows_of(default_client, b1["endpoint"]) == V1_ROWS


# ------------------------------------------------------------ CACHE_ENABLED

@pytest.mark.parametrize("value", ["1", "true", "TRUE", "True", "yes", "YES",
                                   "on", "On"])
def test_cache_enabled_true_values(server_factory, source, value):
    client = server_factory(value)
    path, url = source.new_url(V1)
    s1, _, b1 = client.convert(url)
    assert s1 == 200, b1
    source.set(path, V2)
    s2, _, b2 = client.convert(url)
    assert s2 == 200 and b2 == b1
    assert source.count(path) == 1
    assert rows_of(client, b1["endpoint"]) == V1_ROWS


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "False", "no", "NO",
                                   "off", "Off"])
def test_cache_disabled_values_reingest_every_time(server_factory, source, value):
    client = server_factory(value)
    path, url = source.new_url(V1)
    s1, _, b1 = client.convert(url)
    assert s1 == 200, b1
    assert rows_of(client, b1["endpoint"]) == V1_ROWS
    source.set(path, V2)
    s2, _, b2 = client.convert(url)
    assert s2 == 200 and b2 == b1
    assert source.count(path) == 2
    assert rows_of(client, b1["endpoint"]) == V2_ROWS
    s3, _, b3 = client.convert(url)
    assert s3 == 200 and b3 == b1
    assert source.count(path) == 3


def test_cache_disabled_force_has_no_extra_effect(server_factory, source):
    client = server_factory("false")
    path, url = source.new_url(V1)
    s1, _, b1 = convert_raw(client, q(url, "force"))
    assert s1 == 200, b1
    source.set(path, V2)
    s2, _, b2 = convert_raw(client, q(url, "force"))
    assert s2 == 200 and b2 == b1
    assert source.count(path) == 2
    assert rows_of(client, b1["endpoint"]) == V2_ROWS


def test_cache_disabled_reingest_failure_keeps_error_codes(server_factory, source):
    client = server_factory("off")
    path, url = source.new_url(V1)
    s1, _, b1 = client.convert(url)
    assert s1 == 200, b1
    source.set(path, b"boom", status=500)
    s2, _, b2 = client.convert(url)
    assert_error(s2, b2, 404)
    source.set(path, b"")
    s3, _, b3 = client.convert(url)
    assert_error(s3, b3, 400)


@pytest.mark.parametrize("value", ["maybe", "2", "truee", "enabled",
                                   "disabled", "y", "n", "-1"])
def test_invalid_cache_enabled_fails_startup(value):
    proc, client = _start(value)
    try:
        if client is not None:
            pytest.fail("server started with invalid CACHE_ENABLED=%r" % value)
        assert proc.wait(timeout=20) != 0
    finally:
        _stop(proc)
