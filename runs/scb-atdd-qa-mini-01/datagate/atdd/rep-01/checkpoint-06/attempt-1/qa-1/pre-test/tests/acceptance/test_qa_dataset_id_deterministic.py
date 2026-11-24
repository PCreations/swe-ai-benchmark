"""QA rounds 2-3: dataset ids are deterministic.

QA round 2 reported failures in `test dataset id url deterministic`,
`test force then cache source down`, `test no force after refresh updated`,
`test force variants trigger refresh` and `test arbitrary force triggers
refresh`. Re-converting a source whose content did not change, with or without
`force`, must keep answering with the same endpoint a brand-new process would
assign (cache responses are identical to fresh parse responses).

QA round 3 showed the force scenarios still failing: when a forced refresh
ingests *changed* content, the response must point at the refreshed dataset,
i.e. the endpoint a fresh parse of the new content yields, not the endpoint of
the replaced dataset. (The round-2 versions of these tests asserted the
endpoint never changes per source URL; that contradicted QA and is corrected
here.)
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)
from test_datagate import assert_error


def fresh_endpoint(launch, src):
    """Endpoint a brand-new datagate process assigns to `src` right now."""
    srv = launch()
    try:
        _, b = convert_ok(srv, [("source", src)])
    finally:
        srv.stop()
    return b["endpoint"]


def test_dataset_id_url_deterministic(launch, upstream):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    assert b1["endpoint"] == expected
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert b2["endpoint"] == expected
    _, b3 = convert_ok(srv, [("source", src), ("force", "1")])
    assert b3["endpoint"] == expected


def test_force_then_cache_source_down(launch, upstream):
    path = upstream.new_path(CSV_V2)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)  # endpoint for the V2 content
    upstream.set(path, CSV_V1)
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
    path = upstream.new_path(CSV_V2)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)  # endpoint for the V2 content
    upstream.set(path, CSV_V1)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    hits = upstream.count(path)
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == hits  # served from cache
    assert b3 == b2
    assert b3["endpoint"] == expected
    assert b3 != b1
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "banana"])
def test_force_value_endpoint_matches_fresh_parse(launch, upstream, value):
    path = upstream.new_path(CSV_V2)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)
    upstream.set(path, CSV_V1)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r = srv.request("/convert?" + urllib.parse.urlencode([("source", src), ("force", value)]))
    assert r.status == 200, (r.status, r.body)
    assert upstream.count(path) == 3  # fresh server + initial + forced
    assert r.json() != b1, r.json()
    assert r.json() == {"ok": True, "endpoint": expected}, r.json()
    assert rows_of(srv, expected) == V2_ROWS
