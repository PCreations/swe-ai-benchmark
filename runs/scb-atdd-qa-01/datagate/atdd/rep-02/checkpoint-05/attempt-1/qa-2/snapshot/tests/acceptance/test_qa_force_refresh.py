"""QA regressions: `force=<value>` must trigger an observable refresh.

`force` is a presence flag: any single value forces re-ingestion. QA round 2
showed the dataset id is deterministic per source URL, so the refreshed data
must be served behind the *same* endpoint (round 1's test wrongly required a
new endpoint; corrected here). The response is identical to the original and
the endpoint now serves the new content; later unforced requests hit the cache.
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
    assert forced == first, forced
    assert rows_of(dg, first["endpoint"]) == V2_ROWS, forced
    # Subsequent unforced requests serve the refreshed dataset from cache.
    state.set(path, V1)
    again = ok_convert(dg, q(src))
    assert again == first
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
