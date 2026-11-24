"""QA round 1 (checkpoint 5): `force` with a value must trigger a refresh.

QA's failing scenarios ("force variants trigger refresh" for 1/on/true/yes and
"arbitrary force triggers refresh") reported the forced /convert response as
still pointing at the previously cached dataset endpoint.  A forced refresh of
changed remote content must yield a refreshed dataset endpoint holding the new
data, and later un-forced requests must return that refreshed endpoint.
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
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    after = ok(convert(cached, mremote + path))
    assert after == forced
    assert hits(path) == 2
