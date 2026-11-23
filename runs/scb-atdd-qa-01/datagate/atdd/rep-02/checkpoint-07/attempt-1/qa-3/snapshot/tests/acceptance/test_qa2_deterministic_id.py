"""QA regressions: dataset id is deterministic per source URL.

An unforced conversion of a URL yields the URL-derived id, and a fresh server
instance yields the same id for the same URL even if the content changed in
between (QA checkpoint 6 round 1). After a forced refresh, the endpoint
returned by the force request serves the refreshed data, and unforced
requests return it from cache. These tests do not check whether that endpoint
equals the first one. QA checkpoint 7 round 1 rejected the same-endpoint
behaviour for `force=<value>` (see test_qa_force_refresh.py).
"""

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    cached, origin, ok_convert, q, rows_of, start,
)
from conftest import stop_datagate  # noqa: E402

A1 = b"k,v\na,1\n"
A2 = b"k,v\na,2\n"
A5 = b"k,v\na,5\n"


def test_qa2_dataset_id_url_deterministic(cached, origin):
    base, state = origin
    path = "/qa2_det.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    again = ok_convert(cached, q(src))
    assert again["endpoint"] == first["endpoint"]
    # Same URL on a fresh server instance yields the same id, even though the
    # content changed in the meantime.
    state.set(path, A2)
    other = start(None)
    try:
        fresh = ok_convert(other, q(src))
        assert fresh["endpoint"] == first["endpoint"]
        assert rows_of(other, fresh["endpoint"]) == [["a", 2]]
    finally:
        stop_datagate(other.proc)


def test_qa2_force_updates_dataset(cached, origin):
    base, state = origin
    path = "/qa2_force_updates.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    assert rows_of(cached, first["endpoint"]) == [["a", 1]]
    state.set(path, A2)
    forced = ok_convert(cached, q(src, "force"))
    # Endpoint identity after a cached forced refresh is covered by
    # test_qa_force_refresh.py (QA checkpoint 7 round 1); check the data only.
    assert rows_of(cached, forced["endpoint"]) == [["a", 2]]


def test_qa2_force_then_cache_source_down(cached, origin):
    base, state = origin
    path = "/qa2_force_down.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    assert rows_of(cached, first["endpoint"]) == [["a", 1]]
    state.set(path, A2)
    forced = ok_convert(cached, q(src, "force=1"))
    assert rows_of(cached, forced["endpoint"]) == [["a", 2]]
    state.set(path, 500)  # source down: must be served from cache
    again = ok_convert(cached, q(src))
    # Unforced requests return the original URL-derived endpoint (QA cp7 r2).
    assert again == first
    assert rows_of(cached, again["endpoint"]) == [["a", 2]]


def test_qa2_no_force_after_refresh_updated(cached, origin):
    base, state = origin
    path = "/qa2_after_refresh.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    state.set(path, A5)
    forced = ok_convert(cached, q(src, "force"))
    state.set(path, A1)
    again = ok_convert(cached, q(src))
    # Unforced requests return the original URL-derived endpoint (QA cp7 r2).
    assert again == first
    assert rows_of(cached, forced["endpoint"]) == [["a", 5]]
    assert rows_of(cached, first["endpoint"]) == [["a", 5]]
