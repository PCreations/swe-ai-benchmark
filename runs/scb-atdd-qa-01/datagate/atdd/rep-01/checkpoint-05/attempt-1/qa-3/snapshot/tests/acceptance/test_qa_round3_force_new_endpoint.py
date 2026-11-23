"""QA round 3 (checkpoint 5): forced refresh returns a new dataset endpoint.

With caching enabled, ``force`` (a presence flag, any value) re-ingests the
source and replaces the cached dataset with a freshly ingested one, observable
as a different endpoint even when the source content did not change. Later
non-forced requests return the refreshed endpoint from the cache.
"""

import pytest

from test_cache import (ROWS_V1, V1, convert_raw, ingest,  # noqa: F401
                        launch, mutable, rows)


@pytest.mark.parametrize("suffix", ["force=1", "force=true", "force=yes",
                                    "force=on", "force=banana", "force"])
def test_force_unchanged_source_yields_new_endpoint(launch, mutable, suffix):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"].startswith("/datasets/"), body
    assert body["endpoint"] != ep1, body
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, body["endpoint"]) == ROWS_V1
    # The cache now serves the refreshed endpoint without re-downloading.
    assert ingest(dg.base, src) == body["endpoint"]
    assert mutable.hit_count("/d.csv") == hits + 1
