"""QA round 1/2 (caching checkpoint): valued `force` flags must trigger a refresh.

`force` is a presence flag, so any single value (1, true, on, yes, or an
arbitrary string, even 0/false) forces re-ingestion.

Correction in QA round 2: the round-1 version of this test required the forced
refresh to publish a *new* endpoint distinct from the cached one.  QA round 2
shows that contradicts the expected behaviour: dataset ids are deterministic per
source URL, so the re-ingested data replaces the cached dataset under the same
endpoint (`/datasets/<sha256(url)[:16]>`).
"""
import hashlib

import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def expected_endpoint(url):
    return "/datasets/" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def _refresh_check(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    cached_ep = ok_endpoint(gate.convert(url))
    assert cached_ep == expected_endpoint(url)
    # Non-forced repeat is served from the cache.
    assert ok_endpoint(gate.convert(url)) == cached_ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced_ep = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    assert forced_ep == cached_ep, resp.body
    assert gate.rows(forced_ep) == ROWS_V2

    # Subsequent non-forced request serves the refreshed entry without download.
    after = ok_endpoint(gate.convert(url))
    assert after == cached_ep
    assert src.hit_count(path) == 2
    assert gate.rows(after) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_force_variants_trigger_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_arbitrary_force_triggers_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)
