"""QA round 1 (checkpoint 5), corrected in QA round 2.

`force` is a presence flag: any single value (``1``, ``on``, ``true``,
``yes``, or an arbitrary string) forces re-ingestion and *replaces the cached
dataset*.  The round-1 version of this test asserted that a valued force yields
a *different* endpoint; QA round 2 still rejected that behaviour, and it
contradicts the specification ("Cache responses are identical to fresh parse
responses"; force "replaces the cached dataset") as well as the bare-flag
behaviour checked in ``test_cache.test_force_reingests_and_replaces``.  The
forced response must therefore be identical to the original one, while the
dataset behind it holds the re-downloaded content.
"""
import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)


@pytest.mark.parametrize("value", ["1", "on", "true", "yes", "whatever-123"])
def test_force_value_triggers_refresh(cached, mremote, value):
    path = "/qa5r1/force_value_%s.csv" % value
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert hits(path) == 2, forced
    assert forced == first, forced
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    after = ok(convert(cached, mremote + path))
    assert after == first
    assert hits(path) == 2
    assert rows(cached, after["endpoint"]) == V2_ROWS
