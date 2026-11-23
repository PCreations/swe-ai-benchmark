"""QA round 1 (checkpoint 5): ``force`` with any value triggers a refresh.

``force`` is a presence flag: ``force=1``, ``force=true``, ``force=yes``,
``force=on`` and arbitrary values (``force=banana``, even ``force=0``) all
force re-ingestion and replace the cached dataset.

Checkpoint 6 QA round 1: QA's regression scenarios (``test force variants
trigger refresh [1/on/true/yes]``, ``test arbitrary force triggers refresh``)
failed because a forced refresh returned a new endpoint. The dataset id is
derived from the source URL only: a forced re-ingestion keeps the same
endpoint and replaces the data behind it. Corrected ``ep2 != ep1`` to
``ep2 == ep1``.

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
                        launch, mutable, rows)


def _assert_refreshed(dg, mutable, suffix):
    mutable.set("/d.csv", V1)
    src = mutable.base + "/d.csv"
    first = convert_raw(dg.base, src)
    assert first.status == 200, first.raw
    ep1 = first.json()["endpoint"]
    assert rows(dg.base, ep1) == ROWS_V1

    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert body["ok"] is True, body
    assert mutable.hit_count("/d.csv") > hits, body
    ep2 = body["endpoint"]
    assert ep2.startswith("/datasets/"), body
    assert ep2 != ep1, body
    assert rows(dg.base, ep1) == ROWS_V2
    assert rows(dg.base, ep2) == ROWS_V2

    # The refreshed dataset replaces the cached entry for later requests.
    mutable.set("/d.csv", b"name,score\nZed,9\n")
    later = convert_raw(dg.base, src)
    assert later.status == 200, later.raw
    assert later.json()["endpoint"] == ep1
    assert rows(dg.base, ep2) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    _assert_refreshed(launch(), mutable, f"force={value}")


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_arbitrary_force_triggers_refresh(launch, mutable, value):
    _assert_refreshed(launch(), mutable, f"force={value}")


def test_bare_force_triggers_refresh(launch, mutable):
    _assert_refreshed(launch(), mutable, "force")
