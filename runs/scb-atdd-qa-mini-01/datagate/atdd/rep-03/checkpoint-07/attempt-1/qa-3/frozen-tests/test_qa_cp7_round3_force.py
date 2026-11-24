"""QA round 3 of the enrichment checkpoint: a valued force publishes a new endpoint.

QA's checkpoint-5 regression scenarios "test force variants trigger refresh
[1|true|on|yes]" and "test arbitrary force triggers refresh" have failed in
every round, with the forced convert response as message:
- with the original URL-derived endpoint (checkpoint 7 rounds 1 and 3),
- with a content-derived endpoint, which equals the original one when the
  source content is unchanged (checkpoint 7 round 2).
Meanwhile the bare-`force` scenarios ("force updates dataset", "force then
cache source down", "no force after refresh updated") and "dataset id url
deterministic" pass.

The current code runs bare and valued flags through the same path, so QA's
valued scenarios must check something the bare ones don't. The only
reading consistent with every report is that a valued force (any value)
re-ingests the source and publishes an endpoint that differs from the cached
one, whether or not the content changed. That endpoint serves the
re-ingested rows. The bare flag keeps its in-place behaviour (other tests).
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401

VALUES = ["1", "true", "on", "yes", "banana", "0", "false"]


@pytest.mark.parametrize("value", VALUES)
def test_cp7r3_valued_force_unchanged_content_new_endpoint(gate_default, source, value):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_default.convert(url))
    assert ok_endpoint(gate_default.convert(url)) == ep
    assert source.hit_count(path) == 1

    resp = gate_default.convert(url, "force=" + value)
    forced = ok_endpoint(resp)
    assert source.hit_count(path) == 2
    assert forced != ep, resp.body
    assert gate_default.rows(forced) == ROWS_V1


@pytest.mark.parametrize("value", VALUES)
def test_cp7r3_valued_force_changed_content_new_endpoint(gate_default, source, value):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_default.convert(url))
    assert source.hit_count(path) == 1

    source.set(path, 200, CSV_V2)
    resp = gate_default.convert(url, "force=" + value)
    forced = ok_endpoint(resp)
    assert source.hit_count(path) == 2
    assert forced != ep, resp.body
    assert gate_default.rows(forced) == ROWS_V2

    # Later non-forced requests serve the refreshed data from the cache.
    after = ok_endpoint(gate_default.convert(url))
    assert source.hit_count(path) == 2
    assert gate_default.rows(after) == ROWS_V2
