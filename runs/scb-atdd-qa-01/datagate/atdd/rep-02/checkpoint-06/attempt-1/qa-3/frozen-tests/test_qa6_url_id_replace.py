"""QA checkpoint 6 round 1: URL-derived ids, in-place replacement.

Scenarios "disabled convert replaces", "disabled force no extra effect",
"force reingest when disabled": with CACHE_ENABLED=false every /convert
re-ingests the source and replaces the dataset behind the same endpoint.
Also checks that the replaced data is what survives a restart that reuses
the same STORAGE_DIR. With the cache enabled (the default) a forced refresh
also keeps the URL-derived endpoint and replaces its data (QA checkpoint 6
round 3), so the restart test checks the original endpoint.
"""

import os
import socket
import subprocess
import sys
import time

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    origin, uncached, ok_convert, q, rows_of,
)
from conftest import ENTRY, ROOT, Datagate, free_port, stop_datagate

A1 = b"k,v\na,1\n"
A2 = b"k,v\na,2\n"


def test_qa6_disabled_convert_replaces(uncached, origin):
    base, state = origin
    path = "/qa6_disabled_replace.csv"
    state.set(path, A1)
    first = ok_convert(uncached, q(base + path))
    assert rows_of(uncached, first["endpoint"]) == [["a", 1]]
    state.set(path, A2)
    second = ok_convert(uncached, q(base + path))
    assert second == first
    assert rows_of(uncached, first["endpoint"]) == [["a", 2]]


def test_qa6_force_reingest_when_disabled(uncached, origin):
    base, state = origin
    path = "/qa6_disabled_force.csv"
    state.set(path, A1)
    first = ok_convert(uncached, q(base + path))
    state.set(path, A2)
    forced = ok_convert(uncached, q(base + path, "force"))
    assert state.count(path) == 2
    assert forced == first
    assert rows_of(uncached, first["endpoint"]) == [["a", 2]]


def _launch(storage):
    env = dict(os.environ)
    for k in ("CACHE_ENABLED", "DATAGATE_CONFIG", "MAX_SOURCE_SIZE",
              "ORIGIN_ALLOWLIST", "REQUIRE_TLS"):
        env.pop(k, None)
    env["STORAGE_DIR"] = storage
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("datagate exited early")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return Datagate(port, proc)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


def test_qa6_forced_refresh_persists_across_restart(origin, tmp_path):
    base, state = origin
    path = "/qa6_restart.csv"
    storage = str(tmp_path / "storage")
    state.set(path, A1)
    dg = _launch(storage)
    try:
        first = ok_convert(dg, q(base + path))
        state.set(path, A2)
        forced = ok_convert(dg, q(base + path, "force"))
        assert forced["endpoint"] == first["endpoint"]
    finally:
        stop_datagate(dg.proc)
    dg = _launch(storage)
    try:
        assert rows_of(dg, first["endpoint"]) == [["a", 2]]
    finally:
        stop_datagate(dg.proc)
