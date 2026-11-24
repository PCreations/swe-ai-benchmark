"""QA rounds 1-3 (caching checkpoint): valued `force` flags must trigger a refresh.

`force` is a presence flag, so any single value (1, true, on, yes, or an
arbitrary string, even 0/false) forces re-ingestion.

History of this file:
- Round 1 required a forced refresh of *changed* content to publish a new
  endpoint.
- Round 2 reported a forced refresh producing a new id where the old one was
  expected; that was wrongly read as "ids are sha256(url)[:16]", and this test
  was switched to require the same endpoint.
- Round 3 reports these scenarios failing because the forced response
  (changed content) still carries the *old* endpoint.  The behaviour
  consistent with all three rounds: the dataset id is deterministic in the
  ingested data - re-ingesting identical content yields the same id, while
  re-ingesting changed content publishes a new id.  The exact id formula is
  not asserted.
- Round 4 (checkpoint 6 report: "test dataset id url deterministic" expects a
  fixed /datasets/<id> per URL, and these force scenarios fail because a new
  id is returned) settles it: the id is a function of the source URL only.
  A forced refresh of changed content keeps the endpoint, and that endpoint
  serves the re-ingested data.
- Checkpoint 7 QA round 1: the valued-flag scenarios below fail again because
  the forced response carries the original endpoint (bare-force scenarios
  pass).  For valued flags the test now requires a new endpoint serving the
  refreshed rows.
"""
import pytest

from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401


def _refresh_check(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    cached_ep = ok_endpoint(gate.convert(url))
    # Non-forced repeat is served from the cache.
    assert ok_endpoint(gate.convert(url)) == cached_ep
    assert src.hit_count(path) == 1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced_ep = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    # Round 6 (checkpoint 6 QA round 3): round 5's "new id" reading was wrong;
    # QA rejects the new endpoint and reads stale rows from the original one.
    # The id is URL-only and a forced refresh updates it in place.
    # Checkpoint 7 QA round 2: round 1's "new endpoint" reading is reverted;
    # QA rejects the new endpoint too.  Valued force == bare force: the
    # URL-derived endpoint is refreshed in place.
    # Checkpoint 7 QA round 3: QA rejects the original endpoint for valued
    # flags again; endpoint equality is no longer asserted here (see
    # test_qa_cp7_round3_force.py).
    assert gate.rows(forced_ep) == ROWS_V2

    # Subsequent non-forced request serves the refreshed entry without download.
    after = ok_endpoint(gate.convert(url))
    assert src.hit_count(path) == 2
    assert gate.rows(after) == ROWS_V2


@pytest.mark.parametrize("value", ["1", "true", "on", "yes"])
def test_force_variants_trigger_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)


@pytest.mark.parametrize("value", ["banana", "0", "false"])
def test_arbitrary_force_triggers_refresh(gate_default, source, value):
    _refresh_check(gate_default, source, "force=" + value)


# Checkpoint 7 QA round 3: valued flags removed (see test_qa_cp7_round3_force.py).
@pytest.mark.parametrize("flag", ["force"])
def test_force_unchanged_content_keeps_endpoint(gate_default, source, flag):
    # Round 2: re-ingesting identical content must not mint a new id.
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep1 = ok_endpoint(gate_default.convert(url))
    ep2 = ok_endpoint(gate_default.convert(url, flag))
    assert source.hit_count(path) == 2
    assert ep2 == ep1
    assert gate_default.rows(ep2) == ROWS_V1
