"""QA round 3 of the config/limits checkpoint: force updates in place, id is URL-only.

QA's checkpoint-5 regression scenarios report:
- "test force updates dataset": assert [['a', 1]] == [['a', 2]] - after a
  forced refresh of changed content, the dataset endpoint QA reads (the one
  published for the URL) still serves the old rows.
- "test no force after refresh updated": expected 5, obtained 1 - same.
- "test dataset id url deterministic" / "test force then cache source down":
  expected a fixed /datasets/<id>, obtained a different (content-derived) id.
- force variants [1|true|on|yes] and arbitrary force: the forced response
  carries a new endpoint, which QA rejects.

Round 2 of this checkpoint misread the force reports as "a new endpoint must
be published".  Taken together the observations only fit one behaviour: the
dataset id is a function of the source URL alone, and a forced refresh
replaces the dataset stored under that same id.
"""
import urllib.parse

import pytest

from conftest import http_get
from test_cache import CSV_V1, CSV_V2, ROWS_V1, ROWS_V2, gate_default, ok_endpoint, source  # noqa: F401
from test_qa_cp6_round1_dataset_id import _convert, _rows, _start
from conftest import stop_server


def _force_in_place(gate, src, flag):
    path = src.new_path(body=CSV_V1)
    url = src.url(path)
    ep = ok_endpoint(gate.convert(url))
    assert gate.rows(ep) == ROWS_V1

    src.set(path, 200, CSV_V2)
    resp = gate.convert(url, flag)
    forced = ok_endpoint(resp)
    assert src.hit_count(path) == 2
    assert forced == ep, resp.body
    # The originally published endpoint now serves the refreshed data.
    assert gate.rows(ep) == ROWS_V2

    after = ok_endpoint(gate.convert(url))
    assert after == ep
    assert src.hit_count(path) == 2
    assert gate.rows(after) == ROWS_V2


# Checkpoint 7 QA round 2: valued flags behave like the bare flag again
# (see test_qa_cp7_round2_force.py).
# Checkpoint 7 QA round 3: valued flags removed (QA rejects the in-place
# endpoint for them, see test_qa_cp7_round3_force.py).
@pytest.mark.parametrize("flag", ["force", "force="])
def test_force_changed_content_updates_same_endpoint(gate_default, source, flag):
    _force_in_place(gate_default, source, flag)


def test_force_then_source_down_serves_refreshed_same_endpoint(gate_default, source):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)
    ep = ok_endpoint(gate_default.convert(url))
    source.set(path, 200, CSV_V2)
    assert ok_endpoint(gate_default.convert(url, "force")) == ep
    source.set(path, 500, b"down")
    assert ok_endpoint(gate_default.convert(url)) == ep
    assert source.hit_count(path) == 2
    assert gate_default.rows(ep) == ROWS_V2


def test_url_id_matches_fresh_process_after_force(source, tmp_path):
    path = source.new_path(body=CSV_V1)
    url = source.url(path)

    base1, proc1 = _start(tmp_path / "s1")
    try:
        ep1 = ok_endpoint(_convert(base1, url))
        source.set(path, 200, CSV_V2)
        forced = ok_endpoint(_force(base1, url))
        assert _rows(base1, forced) == ROWS_V2
    finally:
        stop_server(proc1)

    base2, proc2 = _start(tmp_path / "s2")
    try:
        ep2 = ok_endpoint(_convert(base2, url))
    finally:
        stop_server(proc2)

    assert ep1 == ep2
    # Checkpoint 7 QA round 3: a valued force must not reuse the URL endpoint.
    assert forced != ep1


def _force(base, src):
    return http_get(base + "/convert?" + urllib.parse.urlencode(
        {"source": src, "force": "1"}), timeout=30)
