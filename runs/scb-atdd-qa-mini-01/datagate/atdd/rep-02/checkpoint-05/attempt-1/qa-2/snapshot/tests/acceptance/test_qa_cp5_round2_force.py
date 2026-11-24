"""QA round 2 (checkpoint 5): valued `force` must refresh *in place*.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" failed with the forced response pointing at a new
``/datasets/<id>`` endpoint.  `force` is a presence flag whose value carries no
meaning: re-ingestion replaces the cached dataset, and the response is the
same as a fresh parse of that source (identical to the earlier response).
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_refresh_same_endpoint(cached, mremote, value):
    path = "/qa5r2/variant_%s.csv" % value
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced == first, forced
    assert hits(path) == 2
    assert rows(cached, first["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["abc", "0", "false", "x y"])
def test_arbitrary_force_refreshes_same_endpoint(cached, mremote, value):
    path = "/qa5r2/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced == first, forced
    assert hits(path) == 2
    assert rows(cached, first["endpoint"]) == V2_ROWS


def test_repeated_valued_force_keeps_endpoint(cached, mremote):
    path = "/qa5r2/repeated.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    second = ok(convert(cached, mremote + path, [("force", "1")]))
    set_content(path, V1)
    third = ok(convert(cached, mremote + path, [("force", "yes")]))
    assert second == first, second
    assert third == first, third
    assert hits(path) == 3
    assert rows(cached, first["endpoint"]) == V1_ROWS
