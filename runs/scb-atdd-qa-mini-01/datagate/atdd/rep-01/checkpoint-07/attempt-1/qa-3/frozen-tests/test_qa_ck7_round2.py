"""Checkpoint 7 QA round 2.

`test force variants trigger refresh [1|on|true|yes]` and `test arbitrary
force triggers refresh` (checkpoint 5 regressions) still fail with the
forced-refresh response body as the assertion message, while every scenario
using an empty / bare `force` passes. The only behavioural difference between
the two is that a valued `force` answered with a separate snapshot endpoint.
Per the checkpoint 5 specification `force` is a presence flag: its value is
irrelevant. A refresh forced with any value must therefore behave exactly
like `force=` -- re-download the source, answer with the same endpoint the
URL always maps to, and replace the dataset behind that endpoint.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)


def _refresh_like_empty_force(launch, upstream, query):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS
    upstream.set(path, CSV_V2)
    r2 = srv.request("/convert?" + query(src))
    assert r2.status == 200, (r2.status, r2.body)
    b2 = r2.json()
    assert upstream.count(path) == 2, b2
    # checkpoint 7 QA round 3: a valued force answers with a new endpoint
    assert b2 != b1, b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS, b2
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2, b3
    assert b3 == b2, b3
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_refresh_same_endpoint(launch, upstream, value):
    _refresh_like_empty_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["banana", "0", "false", "anything at all"])
def test_arbitrary_force_refresh_same_endpoint(launch, upstream, value):
    _refresh_like_empty_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["", "1", "banana"])
def test_force_value_does_not_change_endpoint(launch, upstream, value):
    """The endpoint after a forced refresh matches a plain conversion's."""
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    srv = launch()
    _, plain = convert_ok(srv, [("source", src)])
    _, forced = convert_ok(srv, [("source", src), ("force", value)])
    assert forced == plain, forced
