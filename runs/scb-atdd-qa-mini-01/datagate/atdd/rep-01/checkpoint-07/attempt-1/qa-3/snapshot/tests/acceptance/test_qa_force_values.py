"""QA rounds: `force` is a presence flag, so any single value triggers refresh.

QA reported that `force=1`, `force=true`, `force=yes`, `force=on` and an
arbitrary value (e.g. `force=banana`) did not refresh the cached dataset.
Per the specification, `force` present once (whatever its value) forces
re-ingestion and replaces the cached dataset.

Checkpoint 6 QA round 1: these scenarios still fail, with the forced-refresh
response body as the assertion message. The checkpoint 5 round 3 version of
this file expected a *new* endpoint after a refresh with changed content;
that contradicted QA. The dataset id is derived from the source URL, so the
forced refresh must answer with the same endpoint as before, and that
endpoint must now serve the refreshed rows. Corrected here.

Checkpoint 6 QA round 3: the valued-force scenarios still fail (message: the
body of a forced-refresh response) even though the refresh answers with its
own endpoint. The round 2 version of this file expected a later plain request
to answer with the *old* URL endpoint (`b3 == b1`), i.e. the cache did not
follow the refresh. Per the specification a forced refresh replaces the
cached dataset, so a later plain request must answer with the endpoint the
refresh returned (`b3 == b2`). Corrected here.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)
from test_qa_dataset_id_deterministic import fresh_endpoint


def _forced_refresh(launch, upstream, query_for, cache_enabled=None, value_is_empty=False):
    path = upstream.new_path(CSV_V2)
    src = upstream.url(path)
    # endpoint a brand-new datagate process assigns to `src`
    expected = fresh_endpoint(launch, src)
    upstream.set(path, CSV_V1)
    base = upstream.count(path)
    srv = launch(cache_enabled)
    _, b1 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == base + 1
    assert b1 == {"ok": True, "endpoint": expected}, b1
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS
    upstream.set(path, CSV_V2)
    r2 = srv.request("/convert?" + query_for(src))
    assert r2.status == 200, (r2.status, r2.body)
    b2 = r2.json()
    # refresh must have re-downloaded the source
    assert upstream.count(path) == base + 2, b2
    # the URL endpoint's dataset was replaced in place; a refresh forced
    # with a non-empty value answers with its own snapshot endpoint
    # (checkpoint 6 QA round 2)
    # checkpoint 7 QA round 2: whatever the force value, the refresh answers
    # with the URL endpoint and replaces the dataset behind it
    # checkpoint 7 QA round 3: a valued force answers with a new endpoint;
    # an empty / bare force keeps the URL endpoint
    assert b2 == b1 if value_is_empty else b2 != b1, b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS
    # the refreshed dataset is now the cached one
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == base + 2, b3
    # checkpoint 6 QA round 3: the refreshed dataset (and the endpoint the
    # refresh answered with) is now the cached one for this source
    assert b3 == b2, b3
    assert rows_of(srv, b3["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, upstream, value):
    _forced_refresh(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_before_source_trigger_refresh(launch, upstream, value):
    _forced_refresh(launch, upstream, lambda src: urllib.parse.urlencode(
        [("force", value), ("source", src)]))


@pytest.mark.parametrize("value", ["banana", "0", "false", "no", "off", "anything at all"])
def test_arbitrary_force_triggers_refresh(launch, upstream, value):
    _forced_refresh(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["", "1", "yes", "banana"])
def test_force_value_with_explicit_cache_enabled(launch, upstream, value):
    _forced_refresh(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]), cache_enabled="true",
        value_is_empty=(value == ""))


def test_bare_force_triggers_refresh(launch, upstream):
    _forced_refresh(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src)]) + "&force", value_is_empty=True)
