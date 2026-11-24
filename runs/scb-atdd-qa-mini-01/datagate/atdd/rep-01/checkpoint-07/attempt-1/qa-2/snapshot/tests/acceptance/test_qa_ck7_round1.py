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
    # checkpoint 7 QA round 2: the snapshot-endpoint reading was rejected as
    # well; a valued force behaves exactly like `force=` (same URL endpoint,
    # replaced in place) -- see test_qa_ck7_round2.py.
    from test_qa_ck7_round2 import _refresh_like_empty_force
    _refresh_like_empty_force(launch, upstream, query)


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh_snapshot(launch, upstream, value):
    _valued_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))


@pytest.mark.parametrize("value", ["banana", "0", "anything at all"])
def test_arbitrary_force_triggers_refresh_snapshot(launch, upstream, value):
    _valued_force(launch, upstream, lambda src: urllib.parse.urlencode(
        [("source", src), ("force", value)]))
