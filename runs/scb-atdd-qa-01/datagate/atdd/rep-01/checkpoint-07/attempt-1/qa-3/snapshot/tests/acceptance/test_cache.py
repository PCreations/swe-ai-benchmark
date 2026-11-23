"""Acceptance tests for checkpoint 5: /convert caching and cache controls.

Uses only the public interface: ``python datagate.py start`` (with the
``CACHE_ENABLED`` environment variable) and HTTP. Sources are served by a
local in-process HTTP server whose content can be changed between requests,
so cached vs. re-downloaded data is observable.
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

from conftest import ENTRY, ROOT, STARTUP_TIMEOUT, free_port, http_get
from test_datagate import assert_error

V1 = b"name,score\nAlice,1\nBob,2\n"
V2 = b"name,score\nCarol,3\nDan,4\nEve,5\n"
ROWS_V1 = [["Alice", 1], ["Bob", 2]]
ROWS_V2 = [["Carol", 3], ["Dan", 4], ["Eve", 5]]

TRUE_VALUES = ["1", "true", "TRUE", "True", "yes", "YES", "Yes", "on", "ON", "On"]
FALSE_VALUES = ["0", "false", "FALSE", "False", "no", "NO", "No", "off", "OFF", "Off"]


# --------------------------------------------------------------------------
# Mutable source server
# --------------------------------------------------------------------------

class MutableSources:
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


def _make_handler(sources):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            path = urllib.parse.urlsplit(self.path).path
            with sources.lock:
                sources.hits[path] = sources.hits.get(path, 0) + 1
                status, body = sources.content.get(path, (404, b"not found"))
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


@pytest.fixture
def mutable():
    sources = MutableSources()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(sources))
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    sources.base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield sources
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------
# datagate launcher with controllable environment
# --------------------------------------------------------------------------

def _env(cache_enabled):
    env = dict(os.environ)
    env.pop("CACHE_ENABLED", None)
    if cache_enabled is not None:
        env["CACHE_ENABLED"] = cache_enabled
    return env


class Proc:
    def __init__(self, cache_enabled=None):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT, env=_env(cache_enabled),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"datagate exited early with code {self.proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)


@pytest.fixture
def launch():
    started = []

    def _launch(cache_enabled=None):
        p = Proc(cache_enabled)
        started.append(p)
        return p

    yield _launch
    for p in started:
        p.stop()


def convert_raw(base, source, suffix=""):
    """GET /convert with ``source`` plus a raw extra query-string ``suffix``."""
    qs = urllib.parse.urlencode({"source": source})
    if suffix:
        qs += "&" + suffix
    return http_get(f"{base}/convert?{qs}")


def ingest(base, source, suffix=""):
    resp = convert_raw(base, source, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    assert body["endpoint"].startswith("/datasets/")
    return body["endpoint"]


def rows(base, endpoint):
    resp = http_get(base + endpoint)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True
    return body["rows"]


# --------------------------------------------------------------------------
# Default caching
# --------------------------------------------------------------------------

def test_cache_enabled_by_default_returns_cached_data(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src)
    assert ep2 == ep1
    assert rows(dg.base, ep2) == ROWS_V1


def test_cached_convert_does_not_need_source(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", b"boom", status=500)
    ep2 = ingest(dg.base, src)
    assert ep2 == ep1
    assert rows(dg.base, ep1) == ROWS_V1


def test_cached_response_identical_to_fresh(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    fresh = convert_raw(dg.base, src)
    cached = convert_raw(dg.base, src)
    assert fresh.status == cached.status == 200
    assert cached.json() == fresh.json()
    assert cached.raw == fresh.raw
    assert (cached.headers.get("Content-Type")
            == fresh.headers.get("Content-Type"))


def test_cache_keyed_per_source_url(launch, mutable):
    dg = launch()
    mutable.set("/a.csv", V1)
    mutable.set("/b.csv", V2)
    ep_a = ingest(dg.base, mutable.base + "/a.csv")
    ep_b = ingest(dg.base, mutable.base + "/b.csv")
    assert ep_a != ep_b
    assert rows(dg.base, ep_a) == ROWS_V1
    assert rows(dg.base, ep_b) == ROWS_V2


@pytest.mark.parametrize("value", TRUE_VALUES)
def test_cache_enabled_true_values(launch, mutable, value):
    dg = launch(value)
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    assert ingest(dg.base, src) == ep
    assert rows(dg.base, ep) == ROWS_V1


# --------------------------------------------------------------------------
# Caching disabled
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", FALSE_VALUES)
def test_cache_disabled_reingests_every_time(launch, mutable, value):
    dg = launch(value)
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1
    hits = mutable.hit_count("/d.csv")
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src)
    # QA round 2: the re-ingested data replaces what was stored behind the
    # same (URL-deterministic) endpoint.
    assert mutable.hit_count("/d.csv") > hits
    assert ep2 == ep1
    assert rows(dg.base, ep1) == ROWS_V2


def test_cache_disabled_failure_keeps_error_code(launch, mutable):
    dg = launch("false")
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ingest(dg.base, src)
    mutable.set("/d.csv", b"boom", status=500)
    assert_error(convert_raw(dg.base, src), 404)


def test_cache_disabled_force_has_no_additional_effect(launch, mutable):
    dg = launch("off")
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src, "force")
    assert rows(dg.base, ep1) == ROWS_V1
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src, "force")
    assert rows(dg.base, ep2) == ROWS_V2


# --------------------------------------------------------------------------
# Invalid CACHE_ENABLED
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["maybe", "2", "truee", "enabled", "y", "n", "-1"])
def test_invalid_cache_enabled_fails_startup(value):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=_env(value),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail(f"datagate started with invalid CACHE_ENABLED={value!r}")
    assert code != 0


# --------------------------------------------------------------------------
# force
# --------------------------------------------------------------------------

@pytest.mark.parametrize("suffix", ["force", "force=", "force=1"])
def test_force_reingests_and_replaces_cache(launch, mutable, suffix):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    ep2 = ingest(dg.base, src, suffix)
    # Checkpoint 7 QA round 2: a forced refresh keeps the URL-derived
    # endpoint and replaces the data behind it (round-1 change reverted).
    # Checkpoint 7 QA round 3: refreshed endpoint, original refreshed too.
    assert ep2 != ep1
    assert mutable.hit_count("/d.csv") > hits
    assert rows(dg.base, ep2) == ROWS_V2
    assert rows(dg.base, ep1) == ROWS_V2


def test_force_replaces_cached_entry_for_later_requests(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    ingest(dg.base, src, "force")
    # Later non-forced requests: refreshed data behind the URL endpoint.
    mutable.set("/d.csv", b"name,score\nZed,9\n")
    assert ingest(dg.base, src) == ep
    assert rows(dg.base, ep) == ROWS_V2


def test_force_response_identical_to_fresh(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    fresh = convert_raw(dg.base, src)
    forced = convert_raw(dg.base, src, "force")
    assert forced.status == fresh.status == 200
    assert set(forced.json()) == set(fresh.json()) == {"ok", "endpoint"}
    assert forced.json()["ok"] is True
    assert (forced.headers.get("Content-Type")
            == fresh.headers.get("Content-Type"))
    assert rows(dg.base, forced.json()["endpoint"]) == ROWS_V1


def test_force_on_first_request(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src, "force")
    assert rows(dg.base, ep) == ROWS_V1


@pytest.mark.parametrize("suffix", ["force&force", "force=1&force=1", "force&force=", "force=1&force=0"])
def test_duplicate_force_is_400(launch, mutable, suffix):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    resp = convert_raw(dg.base, src, suffix)
    assert_error(resp, 400)
    # The rejected request must not have replaced the cached dataset.
    assert rows(dg.base, ep) == ROWS_V1


def test_forced_remote_error_keeps_code_and_prior_dataset(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", b"boom", status=500)
    assert_error(convert_raw(dg.base, src, "force"), 404)
    assert rows(dg.base, ep) == ROWS_V1
    # The cache still serves the prior dataset afterwards.
    assert ingest(dg.base, src) == ep
    assert rows(dg.base, ep) == ROWS_V1


def test_forced_missing_remote_keeps_prior_dataset(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", b"not found", status=404)
    assert_error(convert_raw(dg.base, src, "force"), 404)
    assert rows(dg.base, ep) == ROWS_V1


def test_forced_unparseable_content_keeps_code_and_prior_dataset(launch, mutable):
    dg = launch()
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    ep = ingest(dg.base, src)
    mutable.set("/d.csv", b"name,score\n")  # header only: not tabular data
    assert_error(convert_raw(dg.base, src, "force"), 400)
    assert rows(dg.base, ep) == ROWS_V1
