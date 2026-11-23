"""QA regressions: `force=<value>` must trigger an observable refresh.

`force` is a presence flag: any single value (`1`, `true`, `yes`, `on`, or an
arbitrary value) forces re-ingestion. QA checkpoint 6 round 3 (checkpoint 5
regression scenarios "force variants trigger refresh" and "arbitrary force
triggers refresh") rejected a forced response returning a *new* endpoint:
the dataset id is derived from the source URL only, so a forced refresh
returns the same endpoint and replaces the data behind it; the refreshed
dataset is then served from cache to subsequent unforced requests.
(Round 2's reading, a new endpoint per forced refresh, was wrong and the
assertions were reversed.)
"""

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    V1, V2, V1_ROWS, V2_ROWS, cached, origin, ok_convert, q, rows_of,
)


def check_cached_refresh(dg, state, base, path, flag):
    state.set(path, V1)
    src = base + path
    first = ok_convert(dg, q(src))
    assert rows_of(dg, first["endpoint"]) == V1_ROWS
    state.set(path, V2)
    forced = ok_convert(dg, q(src, flag))
    assert state.count(path) == 2
    assert set(forced.keys()) == {"ok", "endpoint"}, forced
    assert forced["endpoint"] == first["endpoint"], forced
    assert rows_of(dg, first["endpoint"]) == V2_ROWS, forced
    # Subsequent unforced requests serve the refreshed dataset from cache.
    state.set(path, V1)
    again = ok_convert(dg, q(src))
    assert again == forced
    assert state.count(path) == 2
    assert rows_of(dg, forced["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_qa_force_variants_trigger_refresh(cached, origin, value):
    base, state = origin
    check_cached_refresh(cached, state, base, f"/qa_force_variant_{value}.csv",
                         "force=" + value)


def test_qa_arbitrary_force_triggers_refresh(cached, origin):
    base, state = origin
    check_cached_refresh(cached, state, base, "/qa_force_arbitrary.csv",
                         "force=whatever-value")
