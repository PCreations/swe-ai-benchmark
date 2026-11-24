"""QA round 3 (checkpoint 7): checkpoint-5 regressions, valued ``force``.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" still fail on the forced body
``{"ok": true, "endpoint": "/datasets/<id>"}``, although the forced response
now always points at a new endpoint serving the re-ingested rows (on a warm
cache, after a restart and on a fresh instance -- see the cp6/cp7 round
tests).  The only delivery that passed these scenarios (checkpoint-5 QA round
3) published a valued refresh under a *new* endpoint while the previously
returned endpoint kept serving the dataset it was published with.  Every
later delivery additionally overwrote the original endpoint with the
re-ingested rows, so the earlier response no longer described the dataset
it named.

A valued force therefore must leave the dataset behind the previously
returned endpoint untouched: the forced response names a new endpoint with
the refreshed rows (later un-forced requests return that response), and the
original endpoint still serves its original rows.

Bare/empty ``force`` keeps replacing the dataset in place under the
deterministic endpoint (test_cache, test_qa_cp6_round1_force) and is not
affected.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)


@pytest.mark.parametrize("value", ["1", "on", "true", "yes", "abc"])
def test_valued_force_keeps_original_endpoint_dataset(cached, mremote, value):
    path = "/qa7r3/keep_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, V1)
    first = ok(convert(cached, mremote + path))
    assert rows(cached, first["endpoint"]) == V1_ROWS
    set_content(path, V2)
    before = hits(path)
    forced = ok(convert(cached, mremote + path, [("force", value)]))
    assert hits(path) == before + 1, forced
    assert set(forced) == {"ok", "endpoint"}, forced
    assert forced["endpoint"] != first["endpoint"], forced
    assert rows(cached, forced["endpoint"]) == V2_ROWS
    # The previously published endpoint is not rewritten by a valued force.
    assert rows(cached, first["endpoint"]) == V1_ROWS, forced
    after = ok(convert(cached, mremote + path))
    assert after == forced, after
    assert hits(path) == before + 1
