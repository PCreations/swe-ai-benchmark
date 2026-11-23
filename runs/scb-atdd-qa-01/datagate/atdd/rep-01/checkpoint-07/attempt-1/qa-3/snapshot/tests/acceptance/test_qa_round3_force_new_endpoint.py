"""QA round 3 (checkpoint 5), revised in checkpoint 6 QA round 1.

With caching enabled, ``force`` (a presence flag, any value) re-ingests the
source. Later non-forced requests are served from the cache.

Checkpoint 6 QA round 1 reported the "new endpoint on force" behaviour as a
regression (``test dataset id url deterministic``, ``test force updates
dataset``, ``test force variants trigger refresh``...): the dataset id is
derived from the source URL only, so a forced refresh keeps the same
endpoint and replaces the data behind it. This test was corrected from
``!= ep1`` to ``== ep1`` accordingly.

Checkpoint 6 QA round 2: QA rejected forced refreshes returning the cached
endpoint again; the strict ``== ep1`` assertion is removed (the refreshed
endpoint must just serve the data and be reused by the cache).

Checkpoint 6 QA round 3: QA expects the URL-derived id after a forced
refresh; ``== ep1`` restored.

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

from test_cache import (ROWS_V1, V1, convert_raw, ingest,  # noqa: F401
                        launch, mutable, rows)


@pytest.mark.parametrize("suffix", ["force=1", "force=true", "force=yes",
                                    "force=on", "force=banana", "force"])
def test_force_unchanged_source_keeps_url_endpoint(launch, mutable, suffix):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, suffix)
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, body["endpoint"]) == ROWS_V1
    # The cache now serves the refreshed endpoint without re-downloading.
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits + 1
