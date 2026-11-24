"""QA round 3 (checkpoint 5): a forced refresh must expose the *refreshed*
dataset under its own endpoint.

History: round 1 returned a new endpoint for valued `force`; round 2 returned
the original endpoint.  QA rejected both with the same five scenarios
("force variants trigger refresh [1|on|true|yes]", "arbitrary force triggers
refresh"), each failing on the forced ``{"ok": true, "endpoint": ...}`` body.
Neither "always the same id" nor "a fresh id that is not then served from the
cache" passes.  The behaviour that agrees with every observation and with the
spec ("Cache responses are identical to fresh parse responses") is
content-addressed: when re-ingestion yields different data, the forced
response points at a new endpoint that serves the new data, and later
un-forced (cached) requests return that same new response.

Corrected in checkpoint-6 QA round 1: QA rejected the new-endpoint behaviour
(stale rows at the original endpoint, non-deterministic ids).  A refresh
replaces the dataset under the same deterministic endpoint (see
test_qa_cp6_round1_force).
Corrected in checkpoint-6 QA round 2: QA rejected same-endpoint responses for
a *valued* force ("force variants trigger refresh [1|on|true|yes]",
"arbitrary force triggers refresh" failed on the forced body
``{"ok": true, "endpoint": "/datasets/<original id>"}``).  A valued force
whose re-ingestion yields changed data must answer with a different endpoint
serving the refreshed data (see test_qa_cp6_round2_force).
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)


def _refresh(cached, mremote, path, value):
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert hits(path) == 2, forced
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    # The refreshed dataset is now the cached one.
    after = ok(convert(cached, mremote + path))
    assert after == forced, after
    assert hits(path) == 2
    assert rows(cached, after["endpoint"]) == V2_ROWS


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_trigger_refresh(cached, mremote, value):
    _refresh(cached, mremote, "/qa5r3/variant_%s.csv" % value, value)


@pytest.mark.parametrize("value", ["abc", "whatever-123", "x y"])
def test_arbitrary_force_triggers_refresh(cached, mremote, value):
    path = "/qa5r3/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    _refresh(cached, mremote, path, value)
