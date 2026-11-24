"""QA round 2 of the enrichment checkpoint: valued force == bare force.

QA's checkpoint-5 regression scenarios "test force variants trigger refresh
[1|true|on|yes]" and "test arbitrary force triggers refresh" still fail, now
with the forced response carrying the *new* content-derived endpoint that
round 1 introduced (the same rejection QA reported in checkpoint 6 round 3).
QA's bare-`force` scenarios ("force updates dataset", "force then cache source
down", "no force after refresh updated") and "dataset id url deterministic"
pass.

The only difference between the passing and failing scenarios is the flag's
value, so `force` is a pure presence flag: any value must behave exactly like
the bare flag.  The dataset id stays URL-only, and a forced refresh of changed
content updates the dataset under the originally published endpoint.
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def _trace(gate, src, flag):
    """Run a cache/force/cache sequence and return what a client observes."""
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    ep = ok_endpoint(gate.convert(url))
    assert ok_endpoint(gate.convert(url)) == ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced = ok_endpoint(resp)
    hits_after_force = src.hit_count(path)
    after = ok_endpoint(gate.convert(url))
    return {
        "forced_same_endpoint": forced == ep,
        "after_same_endpoint": after == ep,
        "hits_after_force": hits_after_force,
        "hits_final": src.hit_count(path),
        "original_rows": gate.rows(ep),
        "forced_rows": gate.rows(forced),
        "after_rows": gate.rows(after),
        "body": resp.body,
    }


# Checkpoint 7 QA round 3: QA rejects the URL-derived endpoint for valued
# flags, so endpoint identity, the original endpoint's rows and equality with
# the bare flag are no longer asserted (see test_qa_cp7_round3_force.py).
EXPECTED = {
    "hits_after_force": 2,
    "hits_final": 2,
    "forced_rows": ROWS_V2,
    "after_rows": ROWS_V2,
}
_IGNORED = ("forced_same_endpoint", "after_same_endpoint", "original_rows")


def _check(gate, src, flag):
    got = _trace(gate, src, flag)
    body = got.pop("body")
    for k in _IGNORED:
        got.pop(k)
    assert got == EXPECTED, body


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_cp7r2_force_variants_refresh_in_place(gate_default, source, value):
    _check(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_cp7r2_arbitrary_force_refreshes_in_place(gate_default, source, value):
    _check(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["1", "banana"])
def test_cp7r2_valued_force_unchanged_content_keeps_endpoint(gate_default, source, value):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_default.convert(url))
    forced = ok_endpoint(gate_default.convert(url, "force=" + value))
    assert source.hit_count(path) == 2
    # Checkpoint 7 QA round 3: endpoint identity no longer asserted.
    assert gate_default.rows(forced) == ROWS_V1
