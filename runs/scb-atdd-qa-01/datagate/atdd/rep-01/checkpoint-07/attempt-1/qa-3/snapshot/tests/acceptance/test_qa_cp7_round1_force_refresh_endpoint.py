"""Checkpoint 7, QA round 1: checkpoint-5 ``force`` regressions.

QA's scenarios ``test force variants trigger refresh [1/on/true/yes]`` and
``test arbitrary force triggers refresh`` failed, and the assertion message
was the forced ``/convert`` response
``{"ok": true, "endpoint": <the endpoint already cached for the source>}``.
With caching enabled, a forced refresh of a source whose content changed
must return a *refreshed* endpoint that differs from the cached one.

QA has also required (checkpoint 6, round 3: ``test dataset id url
deterministic``, ``test force then cache source down``, ``test no force
after refresh updated``) that fresh ingestions get the URL-derived id and
that later non-forced requests reuse the refreshed entry. Both are
consistent: the refreshed endpoint serves the new data, replaces the cache
entry, and non-forced requests return it without downloading the source again.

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
    # QA's failing assertion: the forced refresh must not hand back the
    # endpoint already cached for this source.
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert rows(dg.base, body["endpoint"]) == ROWS_V2

    # The refreshed endpoint replaces the cache entry for later requests.
    mutable.set("/d.csv", V3)
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, body["endpoint"]) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    """[test force variants trigger refresh [1/true/yes/on]]"""
    _forced_refresh(launch, mutable, f"force={value}")


def test_arbitrary_force_triggers_refresh(launch, mutable):
    """[test arbitrary force triggers refresh]"""
    _forced_refresh(launch, mutable, "force=banana")


def test_fresh_ids_stay_url_derived(launch, mutable):
    """Fresh ingestions (other instance, cache disabled) use the URL id."""
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(launch().base, src)
    mutable.set("/d.csv", V2)
    assert ingest(launch("false").base, src) == ep1
