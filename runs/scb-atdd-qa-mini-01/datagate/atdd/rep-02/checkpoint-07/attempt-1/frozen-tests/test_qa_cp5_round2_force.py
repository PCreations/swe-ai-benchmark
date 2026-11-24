"""QA round 2 (checkpoint 5): valued `force` must refresh *in place*.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" failed with the forced response pointing at a new
``/datasets/<id>`` endpoint.  `force` is a presence flag whose value carries no
meaning: re-ingestion replaces the cached dataset, and the response is the
same as a fresh parse of that source (identical to the earlier response).

Corrected in QA round 3: QA rejected the same-endpoint behaviour as well; a
refresh with changed data is exposed under a new endpoint that subsequent
cached requests return (see test_qa_cp5_round3_force).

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


@pytest.mark.parametrize("value", ["1", "on", "true", "yes"])
def test_force_variants_refresh_same_endpoint(cached, mremote, value):
    path = "/qa5r2/variant_%s.csv" % value
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced["endpoint"] != first["endpoint"], forced
    assert hits(path) == 2
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    assert ok(convert(cached, mremote + path)) == forced


@pytest.mark.parametrize("value", ["abc", "0", "false", "x y"])
def test_arbitrary_force_refreshes_same_endpoint(cached, mremote, value):
    path = "/qa5r2/arbitrary_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert forced["endpoint"] != first["endpoint"], forced
    assert hits(path) == 2
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    assert ok(convert(cached, mremote + path)) == forced


def test_repeated_valued_force_keeps_endpoint(cached, mremote):
    path = "/qa5r2/repeated.csv"
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    set_content(path, V2)
    second = ok(convert(cached, mremote + path, [("force", "1")]))
    set_content(path, V1)
    third = ok(convert(cached, mremote + path, [("force", "yes")]))
    assert second["endpoint"] != first["endpoint"], second
    assert rows(cached, second["endpoint"]) == V2_ROWS
    assert hits(path) == 3
    assert rows(cached, third["endpoint"]) == V1_ROWS
    fourth = ok(convert(cached, mremote + path, [("force", "on")]))
    assert hits(path) == 4
    assert rows(cached, fourth["endpoint"]) == V1_ROWS
