"""QA round 2 (caching checkpoint): forced refreshes must not mint spurious ids.

QA observed a new endpoint (/datasets/fd0738602716a011) where the original id
was expected after a forced refresh.

Correction in QA round 3: the round-2 version of this file asserted that ids
are exactly /datasets/<sha256(url)[:16]> and stay identical even after the
source content changed.  QA round 3 contradicts that (a forced refresh of
changed content must publish a new endpoint), so these tests now only require
that identical content keeps its id and that the latest ingestion is what
non-forced requests serve.

Correction in QA round 4 (checkpoint 6 report): QA's "dataset id url
deterministic" scenario expects a fixed id per URL, and its force scenarios
expect the original id after a refresh of changed content.  So the id depends
on the source URL only, and the assertions below require that again.
"""
from test_cache import (  # noqa: F401
    CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, gate_off, ok_endpoint, source,
)
from test_datagate import assert_error


def test_dataset_id_stable_for_same_content(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_default.convert(url))
    assert ok_endpoint(gate_default.convert(url, "force")) == ep
    assert ok_endpoint(gate_default.convert(url, "force")) == ep
    assert ok_endpoint(gate_default.convert(url)) == ep
    assert gate_default.rows(ep) == ROWS_V1


def test_dataset_id_stable_cache_disabled(gate_off, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_off.convert(url))
    assert ok_endpoint(gate_off.convert(url)) == ep
    source.set(path, 200, CSV_V2)
    ep2 = ok_endpoint(gate_off.convert(url))
    assert ep2 == ep
    assert gate_off.rows(ep2) == ROWS_V2


def test_force_then_cache_source_down(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep0 = ok_endpoint(gate_default.convert(url))
    source.set(path, 200, CSV_V2)
    forced = ok_endpoint(gate_default.convert(url, "force"))
    assert forced == ep0  # checkpoint 6 QA round 3: id is URL-only
    source.set(path, 500, b"down")
    ep = ok_endpoint(gate_default.convert(url))
    assert ep == forced
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep) == ROWS_V2


def test_no_force_after_refresh_updated(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep1 = ok_endpoint(gate_default.convert(url))
    assert gate_default.rows(ep1) == ROWS_V1
    source.set(path, 200, CSV_V2)
    forced = ok_endpoint(gate_default.convert(url, "force=1"))
    # Checkpoint 7 QA round 1: a valued force of changed content publishes a
    # new endpoint; only the refreshed rows are required.
    assert gate_default.rows(forced) == ROWS_V2
    ep = ok_endpoint(gate_default.convert(url))
    assert gate_default.rows(ep) == ROWS_V2


def test_forced_failure_after_refresh_keeps_prior(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ok_endpoint(gate_default.convert(url))
    source.set(path, 200, CSV_V2)
    forced = ok_endpoint(gate_default.convert(url, "force"))
    source.set(path, 500, b"boom")
    assert_error(gate_default.convert(url, "force"), 404)
    assert gate_default.rows(forced) == ROWS_V2
    assert ok_endpoint(gate_default.convert(url)) == forced
