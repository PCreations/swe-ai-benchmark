"""QA regressions: `force=<value>` must trigger an observable refresh.

`force` is a presence flag: any single value forces re-ingestion and replaces
the cached dataset. QA round 3 rejected (again) the scenarios
"force variants trigger refresh [1|true|yes|on]" and "arbitrary force triggers
refresh", printing the forced /convert response: after the round-2 change that
made the dataset id depend on the source URL only, a forced refresh of changed
content returns the very same endpoint as before, so the refresh is not
observable in the response. Round 1's expectation was right: when the source
content changed, the forced response must point to a new endpoint that serves
the new content, and that new dataset becomes the cached one.
(Re-ingesting *identical* content may still yield the same id, see
test_qa2_deterministic_id.)
"""

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    V1, V2, V1_ROWS, V2_ROWS, cached, origin, ok_convert, q, rows_of,
)


def _check_refresh(dg, state, base, path, flag):
    state.set(path, V1)
    src = base + path
    first = ok_convert(dg, q(src))
    assert rows_of(dg, first["endpoint"]) == V1_ROWS
    state.set(path, V2)
    forced = ok_convert(dg, q(src, flag))
    assert state.count(path) == 2
    assert set(forced.keys()) == {"ok", "endpoint"}, forced
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows_of(dg, forced["endpoint"]) == V2_ROWS, forced
    # Subsequent unforced requests serve the refreshed dataset from cache.
    state.set(path, V1)
    again = ok_convert(dg, q(src))
    assert again == forced
    assert state.count(path) == 2
    assert rows_of(dg, again["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_qa_force_variants_trigger_refresh(cached, origin, value):
    base, state = origin
    _check_refresh(cached, state, base, f"/qa_force_variant_{value}.csv",
                   "force=" + value)


def test_qa_arbitrary_force_triggers_refresh(cached, origin):
    base, state = origin
    _check_refresh(cached, state, base, "/qa_force_arbitrary.csv",
                   "force=whatever-value")
