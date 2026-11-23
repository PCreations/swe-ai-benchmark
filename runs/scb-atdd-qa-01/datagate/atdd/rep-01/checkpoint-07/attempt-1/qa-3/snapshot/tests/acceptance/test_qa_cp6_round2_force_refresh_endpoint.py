"""Checkpoint 6, QA round 2: checkpoint-5 ``force`` regressions.

QA's scenarios ``test force variants trigger refresh [1/true/yes/on]`` and
``test arbitrary force triggers refresh`` failed with the forced response
``{"ok": true, "endpoint": <the cached endpoint>}``: with caching enabled, a
forced refresh of a source whose content changed must return a refreshed
dataset endpoint, not the endpoint already cached for that source. The
refreshed endpoint serves the new data and replaces the cache entry for
later non-forced requests.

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
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert rows(dg.base, body["endpoint"]) == ROWS_V2

    # Later non-forced requests are served from the refreshed cache entry.
    mutable.set("/d.csv", V3)
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, body["endpoint"]) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    _forced_refresh(launch, mutable, f"force={value}")


@pytest.mark.parametrize("value", ["banana", "0"])
def test_arbitrary_force_triggers_refresh(launch, mutable, value):
    _forced_refresh(launch, mutable, f"force={value}")


def test_bare_force_triggers_refresh(launch, mutable):
    _forced_refresh(launch, mutable, "force")
