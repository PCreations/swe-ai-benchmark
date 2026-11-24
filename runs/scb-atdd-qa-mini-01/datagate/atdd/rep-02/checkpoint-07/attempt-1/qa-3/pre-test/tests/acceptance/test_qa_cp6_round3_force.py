"""QA round 3 (checkpoint 6): valued ``force`` regressions from checkpoint 5.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" still failed with ``AssertionError`` on the forced
body ``{"ok": true, "endpoint": "/datasets/<id>"}``.  The current code only
moves a valued force to a new endpoint when the re-downloaded content
*changed*; when the source serves the same bytes it answers with the original
endpoint.  QA's sources are not modified between requests, so a valued force
of an unchanged source must still trigger a refresh observable as a new
endpoint (as the checkpoint-6 round-1 delivery, which passed these scenarios,
did), serving the re-ingested data, and later un-forced requests return that
same response from the cache.

Existing tests are unaffected: bare/empty ``force`` keeps the deterministic
endpoint (test_cache, test_qa_cp6_round1_force), and valued forces with
changed content already require a new endpoint (test_qa_cp6_round2_force).
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, cached, convert, hits, mremote, ok, rows, set_content,
)


def _check(cached, mremote, path, value):
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert hits(path) == 2
    assert set(forced) == {"ok", "endpoint"}
    assert forced["endpoint"] != first["endpoint"], forced
    assert forced["endpoint"].startswith("/datasets/"), forced
    assert rows(cached, forced["endpoint"]) == V1_ROWS
    after = ok(convert(cached, mremote + path))
    assert hits(path) == 2
    assert after == forced, after


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_trigger_refresh_unchanged_source(cached, mremote, value):
    _check(cached, mremote, "/qa6r3/variant_%s.csv" % value, value)


@pytest.mark.parametrize("value", ["abc", "whatever-123"])
def test_arbitrary_force_triggers_refresh_unchanged_source(cached, mremote, value):
    path = "/qa6r3/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    _check(cached, mremote, path, value)
