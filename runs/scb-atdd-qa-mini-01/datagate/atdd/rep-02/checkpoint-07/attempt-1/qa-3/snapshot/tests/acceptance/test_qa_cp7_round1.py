"""QA round 1 (checkpoint 7).

1. "duplicate enrich params do not enable metadata [yes-then-no]": with
   ``enrich=yes&enrich=no`` the dataset was stored enriched (the first value
   was used).  Only an *exact*, unambiguous ``enrich=yes`` enables
   enrichment; every other state -- including a repeated parameter whose
   values are not all a single ``yes`` -- keeps enrichment off.  The convert
   itself still succeeds with the standard ``{"ok", "endpoint"}`` body.

2. Checkpoint-5 regressions "force variants trigger refresh [1|on|true|yes]"
   and "arbitrary force triggers refresh" failed on the forced body
   ``{"ok": true, "endpoint": "/datasets/<id>"}``.  The current code only
   publishes a valued force under a new endpoint when its *in-memory* cache
   still holds an entry for the source; when that entry is missing (e.g. the
   service restarted on the same STORAGE_DIR, so the dataset is still stored
   and served) the valued force answers with the original endpoint.  The
   rule established in checkpoint-6 QA round 3 (a valued force of an
   already-ingested source answers with a new endpoint serving the
   re-ingested rows, and later un-forced requests return that response) must
   hold regardless of process restarts.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, V2, V2_ROWS, cached, convert, hits, mremote, ok, rows,
    set_content,
)
from test_qa_cp6_round1_force import _start, _stop

META_KEYS = ("dataset_summary", "column_details")
SRC = b"name,val\na,1\n"


def _dataset(client, endpoint):
    resp = client.get(endpoint)
    assert resp.status == 200, (resp.status, resp.body)
    return resp.json()


# ------------------------------------------------------- duplicate enrich

@pytest.mark.parametrize("values", [
    pytest.param(["yes", "no"], id="yes-then-no"),
    pytest.param(["no", "yes"], id="no-then-yes"),
])
def test_duplicate_enrich_params_do_not_enable_metadata(cached, mremote, values):
    path = "/qa7r1/dup_%s.csv" % "_".join(v or "empty" for v in values)
    set_content(path, SRC)
    body = ok(convert(cached, mremote + path, [("enrich", v) for v in values]))
    assert set(body) == {"ok", "endpoint"}, body
    data = _dataset(cached, body["endpoint"])
    assert data["rows"] == [["a", 1]], data
    for key in META_KEYS:
        assert key not in data, data


# --------------------------------------------- valued force after restart

@pytest.mark.parametrize("value", ["1", "on", "true", "yes", "abc"])
def test_valued_force_after_restart_triggers_refresh(mremote, tmp_path, value):
    path = "/qa7r1/restart_%s.csv" % urllib.parse.quote(value, safe="")
    storage = str(tmp_path / "store")
    set_content(path, V1)
    proc, client = _start(storage)
    try:
        first = ok(convert(client, mremote + path))
        assert rows(client, first["endpoint"]) == V1_ROWS
    finally:
        _stop(proc)
    proc, client = _start(storage)
    try:
        # The dataset survived the restart.
        assert rows(client, first["endpoint"]) == V1_ROWS
        set_content(path, V2)
        before = hits(path)
        forced = ok(convert(client, mremote + path, [("force", value)]))
        assert hits(path) == before + 1, forced
        assert set(forced) == {"ok", "endpoint"}, forced
        assert forced["endpoint"].startswith("/datasets/"), forced
        assert forced["endpoint"] != first["endpoint"], forced
        assert rows(client, forced["endpoint"]) == V2_ROWS
        after = ok(convert(client, mremote + path))
        assert after == forced, after
        assert hits(path) == before + 1
    finally:
        _stop(proc)
