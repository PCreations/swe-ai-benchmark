"""Checkpoint 7 QA round 1.

1. `test duplicate enrich params do not enable metadata [yes-then-no]`:
   `/convert?source=...&enrich=yes&enrich=no` produced an enriched dataset.
   Only an exact, single `enrich=yes` enables enrichment; any other state
   (including a repeated parameter) keeps enrichment off.

2. `test force variants trigger refresh [1|on|true|yes]` and `test arbitrary
   force triggers refresh` (checkpoint 5 regressions) still fail with the
   forced-refresh response body as the assertion message. Answering with the
   URL endpoint (checkpoint 6 round 1) and answering with a new endpoint
   while also overwriting the URL endpoint (rounds 2/3) were both rejected.
   The remaining consistent reading: a refresh forced with a value answers
   with a new endpoint for the refreshed snapshot, and the endpoint returned
   before the refresh keeps serving the dataset it was issued for (it is not
   overwritten). Later plain requests follow the refreshed snapshot.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)

META_KEYS = ("dataset_summary", "column_details")
CSV = b"name,val\na,1\n"


@pytest.mark.parametrize("values", [("yes", "no"), ("no", "yes"), ("yes", "")],
                         ids=["yes-then-no", "no-then-yes", "yes-then-empty"])
def test_duplicate_enrich_params_do_not_enable_metadata(launch, upstream, values):
    srv = launch()
    src = upstream.url(upstream.new_path(CSV))
    pairs = [("source", src)] + [("enrich", v) for v in values]
    _, b = convert_ok(srv, pairs)
    assert set(b) == {"ok", "endpoint"}, b
    d = srv.get(b["endpoint"])
    assert d.status == 200, (d.status, d.body)
    body = d.json()
    for k in META_KEYS:
        assert k not in body, body
    assert body["rows"] == [["a", 1]], body


def _valued_force(launch, upstream, query):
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
    assert b2["ok"] is True and b2["endpoint"] != b1["endpoint"], b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS, b2
    # the endpoint issued before the refresh is not overwritten
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS, b2
    _, b3 = convert_ok(srv, [("source", src)])
    assert upstream.count(path) == 2, b3
    assert b3 == b2, b3


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh_snapshot(launch, upstream, value):
    _valued_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["banana", "0", "anything at all"])
def test_arbitrary_force_triggers_refresh_snapshot(launch, upstream, value):
    _valued_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))
