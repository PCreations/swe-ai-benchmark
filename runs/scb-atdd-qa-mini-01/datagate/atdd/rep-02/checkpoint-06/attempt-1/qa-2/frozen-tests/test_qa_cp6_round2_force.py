"""QA round 2 (checkpoint 6): valued ``force`` regressions from checkpoint 5.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" failed with ``AssertionError`` on the forced body
``{"ok": true, "endpoint": "/datasets/<id>"}`` where ``<id>`` was the
*original* dataset id.  In checkpoint-6 QA round 1 (where these scenarios
passed) the forced response pointed at a new endpoint that serves the
re-ingested data; the in-place, same-endpoint behaviour is what QA rejects.

These tests require: a forced refresh with a non-empty value whose source
content changed returns a different endpoint, that endpoint serves the new
rows, and a later un-forced request returns the same response from the cache.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)


def _check(cached, mremote, path, value):
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert hits(path) == 2
    assert set(forced) == {"ok", "endpoint"}
    assert forced["endpoint"] != first["endpoint"], forced
    assert forced["endpoint"].startswith("/datasets/"), forced
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    after = ok(convert(cached, mremote + path))
    assert hits(path) == 2
    assert after == forced, after


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_trigger_refresh(cached, mremote, value):
    _check(cached, mremote, "/qa6r2/variant_%s.csv" % value, value)


@pytest.mark.parametrize("value", ["abc", "whatever-123", "x y"])
def test_arbitrary_force_triggers_refresh(cached, mremote, value):
    path = "/qa6r2/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    _check(cached, mremote, path, value)
