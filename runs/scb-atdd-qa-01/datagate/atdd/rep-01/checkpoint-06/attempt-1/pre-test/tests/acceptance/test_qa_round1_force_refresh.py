"""QA round 1 (checkpoint 5): ``force`` with any value triggers a refresh.

``force`` is a presence flag: ``force=1``, ``force=true``, ``force=yes``,
``force=on`` and arbitrary values (``force=banana``, even ``force=0``) all
force re-ingestion and replace the cached dataset.

QA round 3: QA rejected the round-2 change (a forced refresh returning the
same URL-derived endpoint) for every valued ``force``. With caching enabled,
a forced re-ingestion returns a new dataset endpoint serving the refreshed
data, and that endpoint replaces the cached entry for later requests.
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
    assert rows(dg.base, ep2) == ROWS_V2

    # The refreshed dataset replaces the cached entry for later requests.
    mutable.set("/d.csv", b"name,score\nZed,9\n")
    later = convert_raw(dg.base, src)
    assert later.status == 200, later.raw
    assert later.json()["endpoint"] == ep2
    assert rows(dg.base, ep2) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    _assert_refreshed(launch(), mutable, f"force={value}")


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_arbitrary_force_triggers_refresh(launch, mutable, value):
    _assert_refreshed(launch(), mutable, f"force={value}")


def test_bare_force_triggers_refresh(launch, mutable):
    _assert_refreshed(launch(), mutable, "force")
