"""QA round 1: `force` is a presence flag, so any single value triggers refresh.

QA reported that `force=1`, `force=true`, `force=yes`, `force=on` and an
arbitrary value (e.g. `force=banana`) did not refresh the cached dataset.
Per the specification, `force` present once (whatever its value) forces
re-ingestion and replaces the cached dataset.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)


def _forced_refresh(srv, upstream, query_for):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    r1, b1 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 1
    upstream.set(path, CSV_V2)
    r2 = srv.request("/convert?" + query_for(src))
    assert r2.status == 200, (r2.status, r2.body)
    b2 = r2.json()
    # refresh must have re-downloaded the source
    assert upstream.count(path) == 2, b2
    # QA round 2: the dataset id is deterministic per source URL, so the
    # refresh replaces the dataset under the same endpoint
    assert b2 == b1, b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS
    # the refreshed dataset is now the cached one
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2, b3
    assert b3 == b2
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, upstream, value):
    srv = launch()
    _forced_refresh(srv, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_before_source_trigger_refresh(launch, upstream, value):
    srv = launch()
    _forced_refresh(srv, upstream, lambda src: urllib.parse.urlencode(
        [("force", value), ("source", src)]))


@pytest.mark.parametrize("value", ["banana", "0", "false", "no", "off", "anything at all"])
def test_arbitrary_force_triggers_refresh(launch, upstream, value):
    srv = launch()
    _forced_refresh(srv, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["1", "yes", "banana"])
def test_force_value_with_explicit_cache_enabled(launch, upstream, value):
    srv = launch("true")
    _forced_refresh(srv, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))
