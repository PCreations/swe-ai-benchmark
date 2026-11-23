"""QA checkpoint 7 round 2: a forced refresh replaces data in place.

QA's report for round 2 shows (expected values on the right-hand side):

- "dataset id url deterministic" / "force then cache source down": the id
  returned after a forced refresh must equal the URL-derived id of the first
  conversion (the current code returns a new content-derived id).
- "force updates dataset" / "no force after refresh updated": after a forced
  refresh the *original* endpoint must serve the refreshed rows.
- "force variants trigger refresh" [1/true/yes/on] and "arbitrary force
  triggers refresh": the original endpoint must serve the refreshed data.
  Round 3 correction: QA rejects a forced response that *is* the original
  endpoint. The forced response must be a new endpoint, and the original
  endpoint is refreshed as well. That original endpoint is the "id returned
  after a forced refresh": unforced requests that follow return it.
- "force removes metadata": a forced refresh without enrich=yes re-ingests
  as non-enriched, so the original endpoint no longer carries metadata.
- "force enrich recomputes": a forced enriched refresh recomputes the metadata
  (row_count 3, not 1) of the dataset behind the original endpoint.
"""

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    V1, V2, V1_ROWS, V2_ROWS, cached, origin, ok_convert, q, rows_of, start,
)
from conftest import stop_datagate

A1 = b"k,v\na,1\n"
A2 = b"k,v\na,2\n"
A5 = b"k,v\na,5\n"
P1 = b"name,age,city\nAlice,30,Paris\n"
P3 = b"name,age,city\nAlice,30,Paris\nBob,25,Lyon\nCarol,30,Paris\n"
P3_ROWS = [["Alice", 30, "Paris"], ["Bob", 25, "Lyon"], ["Carol", 30, "Paris"]]


def body_of(dg, endpoint):
    status, _, body = dg.get(endpoint)
    assert status == 200, body
    return body


def test_qa7r2_forced_id_is_url_deterministic(cached, origin):
    base, state = origin
    path = "/qa7r2_det.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, A2)
    ok_convert(cached, q(src, "force"))
    # Unforced requests after the refresh return the URL-derived id.
    again = ok_convert(cached, q(src))
    assert again["endpoint"] == first["endpoint"]
    # A plain conversion on a fresh instance yields the same id.
    other = start(None)
    try:
        fresh = ok_convert(other, q(src))
        assert fresh["endpoint"] == first["endpoint"]
        assert rows_of(other, fresh["endpoint"]) == [["a", 2]]
    finally:
        stop_datagate(other.proc)


def test_qa7r2_force_updates_original_endpoint(cached, origin):
    base, state = origin
    path = "/qa7r2_updates.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, A2)
    ok_convert(cached, q(src, "force"))
    assert rows_of(cached, first["endpoint"]) == [["a", 2]]


def test_qa7r2_force_then_cache_source_down(cached, origin):
    base, state = origin
    path = "/qa7r2_down.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, A2)
    ok_convert(cached, q(src, "force=1"))
    state.set(path, 500)
    again = ok_convert(cached, q(src))
    assert again["endpoint"] == first["endpoint"]
    assert rows_of(cached, first["endpoint"]) == [["a", 2]]


def test_qa7r2_no_force_after_refresh_updated(cached, origin):
    base, state = origin
    path = "/qa7r2_after.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, A5)
    ok_convert(cached, q(src, "force"))
    state.set(path, A1)
    again = ok_convert(cached, q(src))
    assert again == first
    assert rows_of(cached, first["endpoint"]) == [["a", 5]]


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "whatever-value"])
def test_qa7r2_force_values_refresh_in_place(cached, origin, value):
    base, state = origin
    path = f"/qa7r2_variant_{value}.csv"
    state.set(path, V1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, V2)
    forced = ok_convert(cached, q(src, "force=" + value))
    assert state.count(path) == 2
    # QA cp7 round 3: the forced response is a new endpoint; the original
    # endpoint is refreshed as well.
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows_of(cached, forced["endpoint"]) == V2_ROWS, forced
    assert rows_of(cached, first["endpoint"]) == V2_ROWS, forced


def test_qa7r2_force_removes_metadata(cached, origin):
    base, state = origin
    path = "/qa7r2_force_plain.csv"
    state.set(path, P3)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    assert "dataset_summary" in body_of(cached, first["endpoint"])
    ok_convert(cached, q(src, "force"))
    body = body_of(cached, first["endpoint"])
    assert "dataset_summary" not in body, body
    assert "column_details" not in body, body
    assert body["rows"] == P3_ROWS


def test_qa7r2_force_enrich_recomputes(cached, origin):
    base, state = origin
    path = "/qa7r2_force_enrich.csv"
    state.set(path, P1)
    src = base + path
    first = ok_convert(cached, q(src, "enrich=yes"))
    assert body_of(cached, first["endpoint"])["dataset_summary"]["row_count"] == 1
    state.set(path, P3)
    ok_convert(cached, q(src, "force", "enrich=yes"))
    body = body_of(cached, first["endpoint"])
    assert body["dataset_summary"]["row_count"] == 3
    assert body["total"] == 3
