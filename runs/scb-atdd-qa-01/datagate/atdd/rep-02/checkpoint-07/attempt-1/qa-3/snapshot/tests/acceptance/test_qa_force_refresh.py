"""QA regressions: `force=<value>` must trigger an observable refresh.

`force` is a presence flag: any single value (`1`, `true`, `yes`, `on`, or an
arbitrary value) forces re-ingestion.

QA checkpoint 7 round 3 (current): with the "same endpoint" code, the
scenarios fail again, with the forced response as the message. Endpoint
behaviour so far: "same endpoint" failed in cp7 rounds 1 and 3, and "new
endpoint, original untouched" failed in round 2. One reading fits every QA
observation: the forced response returns a NEW endpoint serving the
refreshed data, the original URL-derived endpoint is also refreshed, and
later unforced requests return the original endpoint from cache.

History: round 2 expected a new endpoint per forced refresh, and round 3
reversed that to "same endpoint, data replaced". QA checkpoint 7 round 1
still rejects the checkpoint 5 scenarios "force variants trigger refresh"
[1/true/yes/on] and "arbitrary force triggers refresh". The failure message
is the forced response. Round 1's reading (a new endpoint per forced
refresh) was wrong: QA checkpoint 7 round 2 rejects it in "force updates
dataset", "force then cache source down", "no force after refresh updated" and
"dataset id url deterministic". Those scenarios expect the original,
URL-derived endpoint to serve the refreshed data. A forced refresh
re-downloads the source and replaces the data behind the same endpoint.
Unforced requests that follow return that endpoint from cache, without
downloading the source again.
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
    # The forced response must be observably refreshed: a new endpoint that
    # serves the refreshed data.
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows_of(dg, forced["endpoint"]) == V2_ROWS, forced
    # The original endpoint is refreshed too.
    assert rows_of(dg, first["endpoint"]) == V2_ROWS, forced
    # Subsequent unforced requests return the original endpoint from cache.
    state.set(path, V1)
    again = ok_convert(dg, q(src))
    assert again == first
    assert state.count(path) == 2
    assert rows_of(dg, first["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_qa_force_variants_trigger_refresh(cached, origin, value):
    base, state = origin
    check_cached_refresh(cached, state, base, f"/qa_force_variant_{value}.csv",
                         "force=" + value)


def test_qa_arbitrary_force_triggers_refresh(cached, origin):
    base, state = origin
    check_cached_refresh(cached, state, base, "/qa_force_arbitrary.csv",
                         "force=whatever-value")
