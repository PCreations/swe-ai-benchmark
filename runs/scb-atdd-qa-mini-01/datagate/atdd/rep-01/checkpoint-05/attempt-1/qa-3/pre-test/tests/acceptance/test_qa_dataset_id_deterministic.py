"""QA round 2: dataset ids are deterministic per source URL.

QA reported that after a forced refresh `/convert` answered with a new,
refresh-specific dataset id instead of the id the source URL always maps to
(`test dataset id url deterministic`, `test force then cache source down`,
`test no force after refresh updated`, `test force variants trigger refresh`,
`test arbitrary force triggers refresh`). Cache responses must be identical to
fresh parse responses, and a forced refresh replaces the cached dataset, so the
endpoint for a given source URL never changes.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)
from test_datagate import assert_error


def _fresh_endpoint(launch, src):
    """Endpoint a brand-new datagate process assigns to `src`."""
    srv = launch()
    _, b = convert_ok(srv, [("source", src)])
    return b["endpoint"]


def test_dataset_id_url_deterministic(launch, upstream):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = _fresh_endpoint(launch, src)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    assert b1["endpoint"] == expected
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert b2["endpoint"] == expected
    _, b3 = convert_ok(srv, [("source", src), ("force", "1")])
    assert b3["endpoint"] == expected


def test_force_then_cache_source_down(launch, upstream):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = _fresh_endpoint(launch, src)
    srv = launch()
    convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert b2["endpoint"] == expected
    # source goes down: the cached (refreshed) dataset is still served
    upstream.set(path, b"gone", status=500)
    _, b3 = convert_ok(srv, [("source", src)])
    assert b3["endpoint"] == expected
    assert rows_of(srv, expected) == V2_ROWS
    # a forced refresh that fails keeps the prior dataset queryable
    assert_error(srv.convert_pairs([("source", src), ("force", "")]), 404)
    assert rows_of(srv, expected) == V2_ROWS


def test_no_force_after_refresh_updated(launch, upstream):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = _fresh_endpoint(launch, src)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    convert_ok(srv, [("source", src), ("force", "")])
    hits = upstream.count(path)
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == hits  # served from cache
    assert b3 == b1
    assert b3["endpoint"] == expected
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "banana"])
def test_force_value_keeps_deterministic_endpoint(launch, upstream, value):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = _fresh_endpoint(launch, src)
    srv = launch()
    convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r = srv.request("/convert?" + urllib.parse.urlencode([("source", src), ("force", value)]))
    assert r.status == 200, (r.status, r.body)
    assert r.json() == {"ok": True, "endpoint": expected}
    assert upstream.count(path) == 3  # fresh server + initial + forced
    assert rows_of(srv, expected) == V2_ROWS
