"""Checkpoint 7, QA round 2: forced refresh and enrichment state.

QA's failures show that, with caching enabled, a forced ``/convert`` must
keep the URL-derived dataset id (the one any instance issues for the source)
and replace the data and enrichment metadata stored behind it:

* ``test dataset id url deterministic`` / ``test force then cache source
  down``: the endpoint after a forced refresh is the URL-derived one;
* ``test force updates dataset`` / ``test no force after refresh updated``:
  the original endpoint serves the refreshed data;
* ``test force variants trigger refresh`` / ``test arbitrary force triggers
  refresh``: every ``force`` value re-downloads and returns that endpoint;
* ``test force removes metadata``: a forced re-ingestion without
  ``enrich=yes`` stores the dataset non-enriched (metadata disappears);
* ``test force enrich recomputes``: ``force`` + ``enrich=yes`` recomputes
  metadata from the current source bytes, visible at the same endpoint.

Checkpoint 7 QA round 3: QA failed the force variants again with the
cached endpoint in the forced response. A forced refresh (caching enabled,
changed content) answers with a refreshed endpoint distinct from the cached
one; the URL-derived endpoint also serves the refreshed data and stays the
cache entry for later non-forced requests. Assertions updated accordingly.
"""

import pytest

from conftest import http_get
from test_cache import (ROWS_V1, ROWS_V2, V1, V2, convert_raw,  # noqa: F401
                        ingest, launch, mutable, rows)

V3 = b"name,score\nZed,9\n"
META_KEYS = ("dataset_summary", "column_details")


def _query(base, endpoint):
    resp = http_get(base + endpoint)
    assert resp.status == 200, resp.raw
    return resp.json()


def _setup(launch, mutable, suffix=""):
    dg = launch()
    src = mutable.base + "/d.csv"
    mutable.set("/d.csv", V1)
    ep1 = ingest(dg.base, src, suffix)
    assert rows(dg.base, ep1) == ROWS_V1
    return dg, src, ep1


def test_dataset_id_url_deterministic(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    forced = ingest(dg.base, src, "force=1")
    assert forced != ep1
    assert ingest(launch("false").base, src) == ep1


def test_force_updates_dataset(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    ingest(dg.base, src, "force=true")
    assert rows(dg.base, ep1) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "banana"])
def test_force_variants_trigger_refresh(launch, mutable, value):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    hits = mutable.hit_count("/d.csv")
    resp = convert_raw(dg.base, src, f"force={value}")
    assert resp.status == 200, resp.raw
    body = resp.json()
    assert set(body) == {"ok", "endpoint"} and body["ok"] is True, body
    assert body["endpoint"] != ep1, body
    assert rows(dg.base, body["endpoint"]) == ROWS_V2
    assert mutable.hit_count("/d.csv") == hits + 1
    assert rows(dg.base, ep1) == ROWS_V2


def test_force_then_cache_source_down(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    ingest(dg.base, src, "force=1")
    mutable.set("/d.csv", b"boom", status=500)
    resp = convert_raw(dg.base, src)
    assert resp.status == 200, resp.raw
    assert resp.json()["endpoint"] == ep1
    assert rows(dg.base, ep1) == ROWS_V2


def test_no_force_after_refresh_updated(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable)
    mutable.set("/d.csv", V2)
    ingest(dg.base, src, "force=yes")
    mutable.set("/d.csv", V3)
    hits = mutable.hit_count("/d.csv")
    assert ingest(dg.base, src) == ep1
    assert mutable.hit_count("/d.csv") == hits
    assert rows(dg.base, ep1) == ROWS_V2


def test_force_removes_metadata(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable, "enrich=yes")
    assert "dataset_summary" in _query(dg.base, ep1)
    assert ingest(dg.base, src, "force=1") != ep1
    body = _query(dg.base, ep1)
    for key in META_KEYS:
        assert key not in body, body
    assert body["rows"] == ROWS_V1


def test_force_enrich_recomputes(launch, mutable):
    dg, src, ep1 = _setup(launch, mutable, "enrich=yes")
    assert _query(dg.base, ep1)["dataset_summary"]["row_count"] == 2
    mutable.set("/d.csv", V2)
    assert ingest(dg.base, src, "enrich=yes&force=1") != ep1
    body = _query(dg.base, ep1)
    assert body["rows"] == ROWS_V2
    assert body["dataset_summary"]["row_count"] == 3
    assert body["column_details"]["name"]["distinct_count"] == 3
