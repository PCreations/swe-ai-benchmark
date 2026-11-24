"""QA round 1 (checkpoint 6): regression of the checkpoint-5 cache/force rules.

QA rejected the content-addressed refresh introduced in cp5 QA round 3:
"dataset id url deterministic" got a different id than expected, and
"force updates dataset" / "no force after refresh updated" read the *old*
rows (``[['a', 1]]`` instead of ``[['a', 2]]`` / ``[['a', 5]]``) from the
dataset endpoint after a forced refresh.  The dataset id of a ``/convert``
source is deterministic (derived from the source), and ``force`` re-ingests
the source and replaces the dataset *under that same endpoint*.  The earlier
cp5 round tests asserting a new endpoint after a refresh were corrected
accordingly (``!=`` -> ``==``).
Corrected in checkpoint-6 QA round 2: QA rejected same-endpoint responses for
a *valued* force ("force variants trigger refresh [1|on|true|yes]",
"arbitrary force triggers refresh" failed on the forced body
``{"ok": true, "endpoint": "/datasets/<original id>"}``).  A valued force
whose re-ingestion yields changed data must answer with a different endpoint
serving the refreshed data (see test_qa_cp6_round2_force).
"""
import os
import subprocess
import sys
import time
import urllib.parse

import pytest

from conftest import ROOT, Client, free_port, http_get
from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    cached, convert, hits, mremote, ok, rows, set_content,
)


def kv(n):
    return ("k,v\na,%d\n" % n).encode("ascii")


def _start(storage_dir):
    port = free_port()
    env = dict(os.environ)
    for key in ("CACHE_ENABLED", "DATAGATE_CONFIG", "ORIGIN_ALLOWLIST",
                "REQUIRE_TLS", "MAX_SOURCE_SIZE"):
        env.pop(key, None)
    env["STORAGE_DIR"] = storage_dir
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:%d" % port
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        try:
            http_get(base + "/__ready_probe__", timeout=1)
            return proc, Client(base)
        except Exception:
            time.sleep(0.1)
    _stop(proc)
    pytest.fail("datagate did not start")


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def test_force_updates_dataset(cached, mremote):
    path = "/qa6r1/force_updates.csv"
    set_content(path, kv(1))
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == [["a", 1]]
    set_content(path, kv(2))
    forced = ok(convert(cached, mremote + path, [("force", "")]))
    assert forced == first, forced
    # The original endpoint now serves the refreshed data.
    assert rows(cached, first["endpoint"]) == [["a", 2]]


def test_no_force_after_refresh_updated(cached, mremote):
    path = "/qa6r1/no_force_after.csv"
    set_content(path, kv(1))
    first = ok(convert(cached, mremote + path))
    set_content(path, kv(5))
    forced = ok(convert(cached, mremote + path, [("force", "1")]))
    set_content(path, kv(9))
    after = ok(convert(cached, mremote + path))
    assert after == forced, after
    assert hits(path) == 2
    assert rows(cached, after["endpoint"]) == [["a", 5]]


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_trigger_refresh(cached, mremote, value):
    path = "/qa6r1/variant_%s.csv" % value
    set_content(path, kv(1))
    first = ok(convert(cached, mremote + path))
    set_content(path, kv(2))
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced["endpoint"] != first["endpoint"], forced
    assert hits(path) == 2
    assert rows(cached, forced["endpoint"]) == [["a", 2]]


@pytest.mark.parametrize("value", ["abc", "whatever-123"])
def test_arbitrary_force_triggers_refresh(cached, mremote, value):
    path = "/qa6r1/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, kv(1))
    first = ok(convert(cached, mremote + path))
    set_content(path, kv(3))
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced["endpoint"] != first["endpoint"], forced
    assert hits(path) == 2
    assert rows(cached, forced["endpoint"]) == [["a", 3]]


def test_force_then_cache_source_down(cached, mremote):
    path = "/qa6r1/force_then_down.csv"
    set_content(path, kv(1))
    first = ok(convert(cached, mremote + path))
    set_content(path, kv(2))
    ok(convert(cached, mremote + path, [("force", "")]))
    set_content(path, b"gone", status=500)
    after = ok(convert(cached, mremote + path))
    assert after["endpoint"] == first["endpoint"], after
    assert rows(cached, after["endpoint"]) == [["a", 2]]


def test_dataset_id_url_deterministic(mremote, tmp_path):
    """Same source gives the same endpoint, also after a forced refresh and
    on a different server instance with separate storage."""
    path = "/qa6r1/deterministic.csv"
    set_content(path, kv(1))
    proc, client = _start(str(tmp_path / "one"))
    try:
        first = ok(convert(client, mremote + path))
        set_content(path, kv(2))
        forced = ok(convert(client, mremote + path, [("force", "")]))
        assert forced["endpoint"] == first["endpoint"]
    finally:
        _stop(proc)
    proc, client = _start(str(tmp_path / "two"))
    try:
        again = ok(convert(client, mremote + path))
        assert again["endpoint"] == first["endpoint"]
        assert rows(client, again["endpoint"]) == [["a", 2]]
    finally:
        _stop(proc)


def test_forced_refresh_survives_restart(mremote, tmp_path):
    path = "/qa6r1/restart.csv"
    storage = str(tmp_path / "store")
    set_content(path, kv(1))
    proc, client = _start(storage)
    try:
        first = ok(convert(client, mremote + path))
        set_content(path, kv(7))
        forced = ok(convert(client, mremote + path, [("force", "on")]))
    finally:
        _stop(proc)
    proc, client = _start(storage)
    try:
        assert rows(client, forced["endpoint"]) == [["a", 7]]
    finally:
        _stop(proc)
