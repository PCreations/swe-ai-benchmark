"""QA round 1 (caching checkpoint): valued `force` flags must trigger a visible refresh.

QA observed that `/convert?...&force=<value>` (values 1, true, on, yes and an
arbitrary string) answered with the same cached dataset endpoint instead of a
refreshed one.  `force` is a presence flag, so any single value forces
re-ingestion; the response must point at the freshly ingested dataset, which is
a new endpoint distinct from the cached one, serving the re-downloaded data.
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def _refresh_check(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    cached_ep = ok_endpoint(gate.convert(src.url(path)))
    # Non-forced repeat is served from the cache.
    assert ok_endpoint(gate.convert(src.url(path))) == cached_ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(src.url(path), flag)
    forced_ep = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    assert forced_ep != cached_ep, resp.body
    assert gate.rows(forced_ep) == ROWS_V2

    # Subsequent non-forced request serves the refreshed entry without download.
    after = ok_endpoint(gate.convert(src.url(path)))
    assert after == forced_ep
    assert src.hit_count(path) == 2
    assert gate.rows(after) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_force_variants_trigger_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_arbitrary_force_triggers_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)
