"""QA round 2 (checkpoint 5): dataset ids are deterministic per source URL.

A ``/convert`` source maps to one dataset endpoint, derived from the source
URL only (not from the downloaded content). With caching disabled,
re-ingestion replaces the data stored behind that same endpoint.

Checkpoint 6 QA round 1: QA reported the round-3 "new endpoint on force"
behaviour as a regression. With caching enabled, a forced re-ingestion also
keeps the URL-derived endpoint and replaces the data behind it; the force
test below was corrected from ``!= ep1`` to ``== ep1``.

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
ROWS_V3 = [["Zed", 9]]


def test_dataset_id_url_deterministic_across_content_and_restarts(launch, mutable):
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep_a = ingest(launch().base, src)
    mutable.set("/d.csv", V2)
    dg_b = launch()
    ep_b = ingest(dg_b.base, src)
    assert ep_b == ep_a
    assert rows(dg_b.base, ep_b) == ROWS_V2
    dg_c = launch("false")
    assert ingest(dg_c.base, src) == ep_a


@pytest.mark.parametrize("value", ["false", "0", "off"])
def test_disabled_convert_replaces_same_endpoint(launch, mutable, value):
    dg = launch(value)
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    assert rows(dg.base, ep1) == ROWS_V1
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src)
    assert ep2 == ep1
    assert rows(dg.base, ep1) == ROWS_V2


@pytest.mark.parametrize("suffix", ["force", "force=", "force=1"])
def test_disabled_force_no_extra_effect(launch, mutable, suffix):
    dg = launch("no")
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src, suffix)
    assert ep2 == ep1
    assert rows(dg.base, ep1) == ROWS_V2
    mutable.set("/d.csv", V3)
    assert ingest(dg.base, src) == ep1
    assert rows(dg.base, ep1) == ROWS_V3


@pytest.mark.parametrize("suffix", ["force", "force=1", "force=true", "force=yes",
                                    "force=on", "force=banana", "force=0"])
def test_force_refreshed_endpoint_with_refreshed_data(launch, mutable, suffix):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert mutable.hit_count("/d.csv") > hits
    assert rows(dg.base, body["endpoint"]) == ROWS_V2


def test_no_force_after_refresh_serves_refreshed_data(launch, mutable):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src, "force")
    mutable.set("/d.csv", V3)
    hits = mutable.hit_count("/d.csv")
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits
    assert rows(dg.base, ep2) == ROWS_V2


def test_force_then_cache_with_source_down(launch, mutable):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    mutable.set("/d.csv", V2)
    ep2 = ingest(dg.base, src, "force")
    mutable.set("/d.csv", b"boom", status=500)
    resp = convert_raw(dg.base, src)
    assert resp.status == 200, resp.raw
    assert resp.json()["endpoint"] == ep1
    assert rows(dg.base, ep2) == ROWS_V2
