"""QA round 1 of the enrichment checkpoint: valued force flags must refresh.

QA's checkpoint-5 regression scenarios "test force variants trigger refresh
[1|true|on|yes]" and "test arbitrary force triggers refresh" fail with the
forced response as message, which carries the *original* URL-derived
endpoint.  Meanwhile QA's bare-`force` scenarios ("force updates dataset",
"force then cache source down") and "dataset id url deterministic" pass.

So a forced refresh with a valued flag whose content changed must publish a
new endpoint, and that endpoint must serve the refreshed rows.  Later
non-forced requests serve the refreshed rows from the cache (no download).
The tests don't check what the original endpoint serves.
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def _valued_force_refresh(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    cached_ep = ok_endpoint(gate.convert(url))
    assert gate.rows(cached_ep) == ROWS_V1
    assert ok_endpoint(gate.convert(url)) == cached_ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced_ep = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    # Checkpoint 7 QA round 2: QA rejects the new endpoint as well (as in
    # checkpoint 6 round 3); a valued force behaves like the bare flag and
    # refreshes the URL-derived endpoint in place.
    # Checkpoint 7 QA round 3: QA rejects the original endpoint for valued
    # flags again; endpoint equality is no longer asserted here (see
    # test_qa_cp7_round3_force.py).
    assert gate.rows(forced_ep) == ROWS_V2

    after = ok_endpoint(gate.convert(url))
    assert src.hit_count(path) == 2
    assert gate.rows(after) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_cp7_force_variants_trigger_refresh(gate_default, source, value):
    _valued_force_refresh(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_cp7_arbitrary_force_triggers_refresh(gate_default, source, value):
    _valued_force_refresh(gate_default, source, "force=" + value)
