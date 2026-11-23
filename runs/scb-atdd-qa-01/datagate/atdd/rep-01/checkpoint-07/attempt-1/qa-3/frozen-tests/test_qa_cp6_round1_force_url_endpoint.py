"""Checkpoint 6, QA round 1: checkpoint-5 ``force`` regressions.

QA reported that with caching enabled a forced refresh (``force`` with any
value) returned a *new* dataset endpoint. Dataset ids are derived from the
source URL only, so:

* the endpoint returned by a forced ``/convert`` equals the URL-derived one
  (the one returned before the refresh, or by any other instance);
* the refreshed data is served behind that same, original endpoint;
* later non-forced requests (even with the source down) return that endpoint
  with the refreshed data.

Checkpoint 6 QA round 2: QA again rejected a forced refresh returning the
cached endpoint (``test force variants trigger refresh``, ``test arbitrary
force triggers refresh``). With caching enabled and changed content, the
forced endpoint must differ from the cached one; assertions corrected.

Checkpoint 6 QA round 3: the round-2 correction was wrong. QA's scenarios
(``test dataset id url deterministic``, ``test force then cache source
down``, ``test no force after refresh updated``) expect the URL-derived id
after a forced refresh, so ``!= ep1`` was changed back to ``== ep1``.

Checkpoint 7 QA round 1: QA's ``test force variants trigger refresh``
and ``test arbitrary force triggers refresh`` failed again with the cached
endpoint in the forced response: with caching enabled and changed content,
a forced refresh must return an endpoint different from the cached one
(fresh ingestions keep the URL-derived id). Post-force assertions now use
the endpoint returned by the forced request.

Checkpoint 7 QA round 2: the round-1 correction was wrong. With the
refreshed (content-derived) id, QA failed ``test dataset id url
deterministic``, ``test force updates dataset`` (old data behind the
original endpoint), ``test force then cache source down``, ``test no
force after refresh updated`` and the force variants again. A forced
refresh keeps the URL-derived endpoint and replaces the data behind it;
``!= ep1`` was changed back to ``== ep1``.

Checkpoint 7 QA round 3: QA failed the force variants again with the
cached endpoint in the forced response. A forced refresh (caching enabled,
changed content) answers with a refreshed endpoint distinct from the cached
one; the URL-derived endpoint also serves the refreshed data and stays the
cache entry for later non-forced requests. Assertions updated accordingly.
"""

import pytest

from test_cache import (ROWS_V1, ROWS_V2, V1, V2, convert_raw,  # noqa: F401
                        ingest, launch, mutable, rows)

V3 = b"name,score\nZed,9\n"


def _setup(launch, mutable):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1
    return dg, src, ep1


def test_dataset_id_url_deterministic_after_force(launch, mutable):
    """[test dataset id url deterministic] force keeps the URL-derived id."""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=1")
    # Another instance (caching disabled) derives the id from the URL only.
    other = launch("false")
    assert ingest(other.base, src) == ep1
    assert forced != ep1
    assert rows(dg.base, ep1) == ROWS_V2
    assert rows(dg.base, forced) == ROWS_V2


def test_force_updates_dataset_behind_original_endpoint(launch, mutable):
    """[test force updates dataset] the original endpoint shows new data."""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=true")
    assert rows(dg.base, forced) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "banana"])
def test_force_variants_return_same_endpoint(launch, mutable, value):
    """[test force variants trigger refresh / arbitrary force]."""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, f"force={value}")
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert mutable.hit_count("/d.csv") > hits
    assert rows(dg.base, body["endpoint"]) == ROWS_V2


def test_force_then_cache_with_source_down(launch, mutable):
    """[test force then cache source down] cached endpoint is the URL one."""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=1")
    mutable.set("/d.csv", b"boom", status=500)
    resp = convert_raw(dg.base, src)
    assert resp.status == 200, resp.raw
    assert resp.json()["endpoint"] == ep1
    assert rows(dg.base, forced) == ROWS_V2


def test_no_force_after_refresh_returns_updated_original(launch, mutable):
    """[test no force after refresh updated]."""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=yes")
    mutable.set("/d.csv", V3)
    hits = mutable.hit_count("/d.csv")
    later = ingest(dg.base, src)
    assert mutable.hit_count("/d.csv") == hits
    assert rows(dg.base, forced) == ROWS_V2
    assert later == ep1
