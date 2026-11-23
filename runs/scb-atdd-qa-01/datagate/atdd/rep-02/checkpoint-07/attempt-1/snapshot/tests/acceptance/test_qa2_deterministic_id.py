"""QA regressions: dataset id is deterministic per source URL.

An unforced conversion of a URL yields the URL-derived id, and a fresh server
instance yields the same id for the same URL even if the content changed in
between (QA checkpoint 6 round 1). A forced refresh keeps that URL-derived
endpoint and replaces the data behind it (QA checkpoint 6 round 3: "dataset id
url deterministic", "force updates dataset", "force then cache source down",
"no force after refresh updated"). Round 2 had changed these tests to expect
a new endpoint per forced refresh; QA round 3 shows that contradicts the
expected behaviour, so they were reverted to the same-endpoint expectation.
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
    # A forced refresh does not change the id either.
    state.set(path, A5)
    forced = ok_convert(cached, q(src, "force"))
    assert forced["endpoint"] == first["endpoint"]
    after = ok_convert(cached, q(src))
    assert after["endpoint"] == first["endpoint"]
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
    assert forced["endpoint"] == first["endpoint"]
    assert rows_of(cached, first["endpoint"]) == [["a", 2]]


def test_qa2_force_then_cache_source_down(cached, origin):
    base, state = origin
    path = "/qa2_force_down.csv"
    state.set(path, A1)
    src = base + path
    first = ok_convert(cached, q(src))
    first_id = first["endpoint"].rsplit("/", 1)[1]
    state.set(path, A2)
    forced = ok_convert(cached, q(src, "force=1"))
    assert forced["endpoint"].rsplit("/", 1)[1] == first_id
    state.set(path, 500)  # source down: must be served from cache
    again = ok_convert(cached, q(src))
    assert again["endpoint"].rsplit("/", 1)[1] == first_id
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
    assert again == forced
    assert forced["endpoint"] == first["endpoint"]
    assert rows_of(cached, first["endpoint"]) == [["a", 5]]
