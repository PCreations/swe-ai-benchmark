"""Checkpoint 7 QA round 3.

`test force variants trigger refresh [1|on|true|yes]` and `test arbitrary
force triggers refresh` (checkpoint 5 regressions) still fail, with the body
of the forced-refresh response as the assertion message, now that a valued
`force` behaves exactly like `force=` (same URL endpoint, replaced in place).
The round 2 reading ("the value is irrelevant, keep the URL endpoint") is
therefore rejected: QA looks at the forced-refresh *response* and does not
accept the pre-refresh endpoint there. A refresh forced with a value that
picked up changed source content must answer with an endpoint different from
the one issued before the refresh, and that endpoint must serve the
refreshed rows.

Only these observations are asserted here; what happens to the old endpoint
is left open. The valued-force expectations in older files that required
`b2 == b1` contradict QA and were narrowed to empty / bare `force` (whose
scenarios QA reports as passing).
"""
import urllib.parse

import pytest

from test_cache import (  # noqa: F401  (fixtures re-exported for pytest)
    CSV_V1, CSV_V2, V1_ROWS, V2_ROWS, convert_ok, launch, rows_of, upstream,
)


def _valued_refresh(launch, upstream, value):
    srv = launch()
    path = upstream.new_path(CSV_V1)
    src = upstream.url(path)
    _, b1 = convert_ok(srv, [("source", src)])
    assert rows_of(srv, b1["endpoint"]) == V1_ROWS
    upstream.set(path, CSV_V2)
    r2 = srv.request("/convert?" + urllib.parse.urlencode([("source", src), ("force", value)]))
    assert r2.status == 200, (r2.status, r2.body)
    b2 = r2.json()
    assert upstream.count(path) == 2, b2
    assert b2.get("ok") is True and isinstance(b2.get("endpoint"), str), b2
    assert b2["endpoint"] != b1["endpoint"], b2
    assert rows_of(srv, b2["endpoint"]) == V2_ROWS, b2


@pytest.mark.parametrize("value", ["1", "true", "yes", "on"])
def test_force_variants_refresh_answers_new_endpoint(launch, upstream, value):
    _valued_refresh(launch, upstream, value)


@pytest.mark.parametrize("value", ["banana", "anything at all"])
def test_arbitrary_force_refresh_answers_new_endpoint(launch, upstream, value):
    _valued_refresh(launch, upstream, value)
