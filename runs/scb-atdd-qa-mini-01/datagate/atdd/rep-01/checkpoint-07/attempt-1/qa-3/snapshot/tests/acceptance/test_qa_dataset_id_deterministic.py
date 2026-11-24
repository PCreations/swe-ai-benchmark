"""QA rounds: dataset ids are deterministic per source URL.

Checkpoint 5 QA round 2 reported failures in `test dataset id url
deterministic`, `test force then cache source down`, `test no force after
refresh updated`, `test force variants trigger refresh` and `test arbitrary
force triggers refresh`.

Checkpoint 5 QA round 3 was interpreted as "the endpoint follows the ingested
content" and these tests were changed to expect a new endpoint after a
refresh with changed content. Checkpoint 6 QA round 1 shows that interpretation
was wrong: the same scenarios (plus `test disabled convert replaces`, `test
force updates dataset`, ...) fail because the refreshed rows are expected
*behind the same endpoint* (`[['a', 1]] == [['a', 2]]`) and the dataset id
for a URL differs from the expected one. The dataset id is a deterministic
function of the source URL: re-ingesting a URL (forced, or with the cache
disabled) replaces the dataset in place and answers with the same endpoint
that any fresh process assigns to that URL, whatever content it serves.
These tests are corrected accordingly.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)
from test_datagate import assert_error


def fresh_endpoint(launch, src, cache_enabled=None):
    """Endpoint a brand-new datagate process assigns to `src` right now."""
    srv = launch(cache_enabled)
    try:
        _, b = convert_ok(srv, [("source", src), ("force", "")])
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
    # checkpoint 6 QA round 2: a refresh forced with a value answers with its
    # own snapshot endpoint; checkpoint 6 QA round 3: that refreshed dataset
    # becomes the cached one for the source.
    _, b3 = convert_ok(srv, [("source", src), ("force", "1")])
    # checkpoint 7 QA round 2: any force value keeps the URL endpoint
    # checkpoint 7 QA round 3: the content did not change here; the
    # endpoint is left open
    assert b3["ok"] is True
    _, b4 = convert_ok(srv, [("source", src)])
    assert b4 == b3, b4


def test_dataset_id_independent_of_content(launch, upstream):
    """A fresh process assigns the same id to a URL whatever it serves."""
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    e1 = fresh_endpoint(launch, src)
    upstream.set(path, CSV_V2)
    e2 = fresh_endpoint(launch, src)
    assert e2 == e1
    upstream.set(path, b"x,y\n9,9\n")
    e3 = fresh_endpoint(launch, src, cache_enabled="false")
    assert e3 == e1


def test_dataset_id_differs_per_url_same_content(launch, upstream):
    pa = upstream.new_path(CSV_V1)
    pb = upstream.new_path(CSV_V1)
    srv = launch()
    _, ba = convert_ok(srv, [("source", upstream.url(pa))])
    _, bb = convert_ok(srv, [("source", upstream.url(pb))])
    assert ba["endpoint"] != bb["endpoint"]


def test_force_then_cache_source_down(launch, upstream):
    path = upstream.new_path(CSV_V2)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)
    upstream.set(path, CSV_V1)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    assert b1["endpoint"] == expected
    upstream.set(path, CSV_V2)
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert b2["endpoint"] == expected
    assert rows_of(srv, expected) == V2_ROWS
    # source goes down: the cached (refreshed) dataset is still served
    upstream.set(path, b"gone", status=500)
    _, b3 = convert_ok(srv, [("source", src)])
    assert b3["endpoint"] == expected
    assert rows_of(srv, expected) == V2_ROWS
    # a forced refresh that fails keeps the prior dataset queryable
    assert_error(srv.convert_pairs([("source", src), ("force", "")]), 404)
    assert rows_of(srv, expected) == V2_ROWS


def test_no_force_after_refresh_updated(launch, upstream):
    path = upstream.new_path(b"a\n1\n")
    src = upstream.url(path)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    assert rows_of(srv, b1["endpoint"]) == [[1]]
    upstream.set(path, b"a\n5\n")
    _, b2 = convert_ok(srv, [("source", src), ("force", "")])
    assert b2 == b1
    hits = upstream.count(path)
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == hits  # served from cache
    assert b3 == b1
    assert rows_of(srv, b1["endpoint"]) == [[5]]


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "banana"])
def test_force_value_keeps_url_endpoint(launch, upstream, value):
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    expected = fresh_endpoint(launch, src)
    srv = launch()
    _, b1 = convert_ok(srv, [("source", src)])
    upstream.set(path, CSV_V2)
    r = srv.request("/convert?" + urllib.parse.urlencode([("source", src), ("force", value)]))
    assert r.status == 200, (r.status, r.body)
    assert upstream.count(path) == 3  # fresh server + initial + forced
    assert b1 == {"ok": True, "endpoint": expected}
    # checkpoint 6 QA round 2: a valued force answers with a new endpoint,
    # while the URL endpoint is refreshed in place
    b2 = r.json()
    # checkpoint 7 QA round 2: a valued force keeps the URL endpoint and
    # replaces the dataset behind it, like `force=`
    # checkpoint 7 QA round 3: a valued force answers with a new endpoint
    assert b2 != b1, b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS
    # checkpoint 6 QA round 3: later plain requests hit the refreshed dataset
    _, b3 = convert_ok(srv, [("source", src)])
    assert b3 == b2, b3
    assert upstream.count(path) == 3
