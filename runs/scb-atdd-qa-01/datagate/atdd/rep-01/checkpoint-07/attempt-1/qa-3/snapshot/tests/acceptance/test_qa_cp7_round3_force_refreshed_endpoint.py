"""Checkpoint 7, QA round 3: checkpoint-5 ``force`` regressions.

QA failed ``test force variants trigger refresh [1/on/true/yes]`` and
``test arbitrary force triggers refresh`` with the forced response
``{"ok": true, "endpoint": <the endpoint already cached for the source>}``.

Across the QA rounds, every observation is consistent with this behaviour
(caching enabled, source content changed):

* the forced ``/convert`` re-downloads the source and answers with a
  refreshed endpoint, distinct from the cached one (cp6 r2 / cp7 r1 / cp7 r3
  rejected handing back the cached endpoint), serving the new data;
* the original, URL-derived endpoint also serves the refreshed data
  (``test force updates dataset``);
* the cache keeps pointing at the URL-derived endpoint, so later non-forced
  requests (even with the source down) return it with the refreshed data
  (``test no force after refresh updated``, ``test force then cache source
  down``, ``test dataset id url deterministic``).
"""

import pytest

from test_cache import (ROWS_V1, ROWS_V2, V1, V2, convert_raw,  # noqa: F401
                        ingest, launch, mutable, rows)

V3 = b"name,score\nZed,9\n"


def _forced_refresh(launch, mutable, suffix):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1

    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"].startswith("/datasets/"), body
    assert mutable.hit_count("/d.csv") == hits + 1, body
    # QA's failing assertion: not the endpoint already cached for the source.
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, body["endpoint"]) == ROWS_V2
    # The original endpoint is refreshed as well.
    assert rows(dg.base, ep1) == ROWS_V2

    # Later non-forced requests: cache hit on the URL-derived endpoint.
    mutable.set("/d.csv", V3)
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, ep1) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    """[test force variants trigger refresh [1/true/yes/on]]"""
    _forced_refresh(launch, mutable, f"force={value}")


def test_arbitrary_force_triggers_refresh(launch, mutable):
    """[test arbitrary force triggers refresh]"""
    _forced_refresh(launch, mutable, "force=banana")
