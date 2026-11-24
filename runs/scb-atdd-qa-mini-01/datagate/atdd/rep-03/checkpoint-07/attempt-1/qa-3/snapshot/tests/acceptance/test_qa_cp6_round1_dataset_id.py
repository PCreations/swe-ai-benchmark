"""QA round 1 of the config/limits checkpoint: dataset ids are URL-deterministic.

QA's checkpoint-5 regression scenario "dataset id url deterministic" expected
a fixed /datasets/<id> for a source URL and obtained a different one, because
the current id also hashes the downloaded bytes.  The id must be a function of
the source URL alone: independent server processes (separate storage
directories, no shared state) serving different content for the same URL must
publish the same endpoint, and distinct URLs must get distinct endpoints.
"""
import os
import subprocess
import sys
import urllib.parse

import pytest

from conftest import ENTRY, REPO_ROOT, free_port, http_get, stop_server, wait_ready
from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, ok_endpoint, source  # noqa: F401


def _start(storage_dir):
    env = dict(os.environ, PYTHONUNBUFFERED="1", STORAGE_DIR=str(storage_dir))
    for key in ("DATAGATE_CONFIG", "CACHE_ENABLED", "MAX_SOURCE_SIZE",
                "ORIGIN_ALLOWLIST", "REQUIRE_TLS"):
        env.pop(key, None)
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
    )
    if not wait_ready(port, proc):
        stop_server(proc)
        pytest.fail("datagate did not start")
    return "http://127.0.0.1:%d" % port, proc


def _convert(base, src):
    return http_get(base + "/convert?" + urllib.parse.urlencode({"source": src}), timeout=30)


def _rows(base, endpoint):
    r = http_get(base + endpoint, timeout=30)
    assert r.status == 200, r.body
    return r.json()["rows"]


def test_dataset_id_depends_only_on_url(source, tmp_path):
    path = source.new_path(body=CSV_V1)
    other = source.new_path(body=CSV_V1)
    url = source.url(path)

    base1, proc1 = _start(tmp_path / "store1")
    try:
        ep1 = ok_endpoint(_convert(base1, url))
        assert _rows(base1, ep1) == ROWS_V1
        ep_other = ok_endpoint(_convert(base1, source.url(other)))
    finally:
        stop_server(proc1)

    # Same URL, different content, fresh process and empty storage.
    source.set(path, 200, CSV_V2)
    base2, proc2 = _start(tmp_path / "store2")
    try:
        ep2 = ok_endpoint(_convert(base2, url))
        assert _rows(base2, ep2) == ROWS_V2
    finally:
        stop_server(proc2)

    assert ep1.startswith("/datasets/")
    assert ep2 == ep1
    assert ep_other != ep1
