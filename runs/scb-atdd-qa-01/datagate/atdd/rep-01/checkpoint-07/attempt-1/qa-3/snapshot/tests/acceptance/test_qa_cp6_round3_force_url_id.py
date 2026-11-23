"""Checkpoint 6, QA round 3: checkpoint-5 ``force`` regressions.

QA's failing scenarios compared dataset ids: after a forced refresh (with
caching enabled) the delivered code returned a content-derived "refreshed"
id where QA expected the id derived from the source URL (the one a fresh
instance issues for that URL). A forced refresh therefore:

* returns the URL-derived endpoint (the same as before the refresh);
* re-downloads the source and serves the new data behind that endpoint;
* leaves the cache pointing at that endpoint for later non-forced requests,
  even when the source is down.

``force`` is a presence flag: ``1``/``true``/``yes``/``on`` and arbitrary
values all trigger the refresh.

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


def _url_id(launch, src):
    """Endpoint a fresh, cache-less instance issues for ``src``."""
    return ingest(launch("false").base, src)


def _setup(launch, mutable):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1
    return dg, src, ep1


def test_dataset_id_url_deterministic(launch, mutable):
    """[test dataset id url deterministic]"""
    dg, src, ep1 = _setup(launch, mutable)
    assert ep1 == _url_id(launch, src)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=1")
    assert forced != ep1
    assert ingest(dg.base, src) == ep1


def _assert_force_refresh(launch, mutable, suffix):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, body["endpoint"]) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    """[test force variants trigger refresh [1/true/yes/on]]"""
    _assert_force_refresh(launch, mutable, f"force={value}")


def test_arbitrary_force_triggers_refresh(launch, mutable):
    """[test arbitrary force triggers refresh]"""
    _assert_force_refresh(launch, mutable, "force=banana")


def test_force_then_cache_source_down(launch, mutable):
    """[test force then cache source down]"""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=1")
    mutable.set("/d.csv", b"boom", status=500)
    resp = convert_raw(dg.base, src)
    assert resp.status == 200, resp.raw
    assert resp.json()["endpoint"] == ep1
    assert rows(dg.base, forced) == ROWS_V2


def test_no_force_after_refresh_updated(launch, mutable):
    """[test no force after refresh updated]"""
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=yes")
    mutable.set("/d.csv", V3)
    hits = mutable.hit_count("/d.csv")
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits
    assert rows(dg.base, forced) == ROWS_V2
