"""QA round 1 regressions: `force=<value>` must trigger an observable refresh.

QA observed that after the source content changed, `/convert?...&force=<v>`
returned the very same `{"ok": true, "endpoint": ...}` as the original
conversion, i.e. the refresh was not reflected in the response. A forced
re-ingestion of changed content must yield a dataset endpoint serving the
new content, distinct from the stale one, and that becomes the cached result.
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
    assert forced != first, forced
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows_of(dg, forced["endpoint"]) == V2_ROWS
    # Subsequent unforced requests serve the refreshed dataset from cache.
    state.set(path, V1)
    again = ok_convert(dg, q(src))
    assert again == forced
    assert state.count(path) == 2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_qa_force_variants_trigger_refresh(cached, origin, value):
    base, state = origin
    _check_refresh(cached, state, base, f"/qa_force_variant_{value}.csv",
                   "force=" + value)


def test_qa_arbitrary_force_triggers_refresh(cached, origin):
    base, state = origin
    _check_refresh(cached, state, base, "/qa_force_arbitrary.csv",
                   "force=whatever-value")
