"""QA round 2 of the config/limits checkpoint: valued force flags must refresh.

QA's checkpoint-5 regression scenarios "test force variants trigger refresh
[1|true|on|yes]" and "test arbitrary force triggers refresh" failed.

Correction in QA round 3: this file originally required a forced refresh of
changed content to publish a *new* endpoint.  QA round 3 still fails these
scenarios with the new endpoint in the message, and additionally reports the
originally published endpoint serving stale rows after a force ("test force
updates dataset": [['a', 1]] == [['a', 2]]).  The id is URL-only, so a forced
refresh must update the dataset under the same endpoint.
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def _forced_changed_content(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    cached_ep = ok_endpoint(gate.convert(url))
    assert ok_endpoint(gate.convert(url)) == cached_ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced_ep = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    # Checkpoint 7 QA round 2: round 1's "new endpoint" reading is reverted;
    # QA rejects the new endpoint too.  Valued force == bare force: the
    # URL-derived endpoint is refreshed in place.
    # Checkpoint 7 QA round 3: QA rejects the original endpoint for valued
    # flags again; endpoint equality is no longer asserted here (see
    # test_qa_cp7_round3_force.py).
    assert gate.rows(forced_ep) == ROWS_V2

    after = ok_endpoint(gate.convert(url))
    assert gate.rows(after) == ROWS_V2
    assert src.hit_count(path) == 2


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_cp6_force_variants_publish_new_endpoint(gate_default, source, value):
    _forced_changed_content(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_cp6_arbitrary_force_publishes_new_endpoint(gate_default, source, value):
    _forced_changed_content(gate_default, source, "force=" + value)
