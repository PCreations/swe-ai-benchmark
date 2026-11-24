"""QA round 2 (checkpoint 7): checkpoint-5 regressions, valued ``force``.

QA scenarios "force variants trigger refresh [1|on|true|yes]" and "arbitrary
force triggers refresh" again failed on the forced body
``{"ok": true, "endpoint": "/datasets/<id>"}``.  The current code publishes a
valued force under a new endpoint only when the source was *already ingested*
by this service (in its in-memory cache or its STORAGE_DIR).  When the valued
force is the first request for a source on a server instance, it answers with
the plain deterministic endpoint, exactly what an un-forced convert of that
source returns -- i.e. the forced request is indistinguishable from a plain
one.  The rule established in checkpoint-6 QA round 3 / checkpoint-7 QA round
1 (a valued force answers with an endpoint other than the plain convert
endpoint, serving the re-ingested rows, and later un-forced requests return
that same response) must also hold on a fresh instance.

Bare/empty ``force`` keeps the deterministic endpoint (test_cache,
test_qa_cp6_round1_force) and is not affected.
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-used from test_cache)
    V1, V1_ROWS, convert, hits, mremote, ok, rows, set_content,
)
from test_qa_cp6_round1_force import _start, _stop


@pytest.mark.parametrize("value", ["1", "on", "true", "yes", "abc"])
def test_valued_force_on_fresh_instance_triggers_refresh(mremote, tmp_path, value):
    path = "/qa7r2/fresh_%s.csv" % urllib.parse.quote(value, safe="")
    set_content(path, V1)
    # Reference: the endpoint a plain convert of this source yields.
    proc, client = _start(str(tmp_path / "plain"))
    try:
        plain = ok(convert(client, mremote + path))
        assert rows(client, plain["endpoint"]) == V1_ROWS
    finally:
        _stop(proc)
    # A separate, fresh instance whose first request is a valued force.
    proc, client = _start(str(tmp_path / "forced"))
    try:
        before = hits(path)
        forced = ok(convert(client, mremote + path, [("force", value)]))
        assert hits(path) == before + 1, forced
        assert set(forced) == {"ok", "endpoint"}, forced
        assert forced["endpoint"].startswith("/datasets/"), forced
        assert forced["endpoint"] != plain["endpoint"], forced
        assert rows(client, forced["endpoint"]) == V1_ROWS
        after = ok(convert(client, mremote + path))
        assert after == forced, after
        assert hits(path) == before + 1
    finally:
        _stop(proc)
