"""QA round 1 (reprocessing checkpoint): hub pricing of reprocess totals.

CORRECTED in QA round 3 of the compress checkpoint. This file used to assert
that totals are quantity * the hub's 2-decimal unit price. QA's diffs
(DeepDiff old_value = expected, new_value = ours) contradict that:
  scrap_drill_with_config outputs.buy_5pct expected 213,838,058.16, ours
  214,059,640.0; scrap_with_config expected 426,144,540.99, ours 426,178,490.0.
Our totals are round numbers because 2-decimal unit prices times round
quantities give round numbers. QA's totals are not round, so QA multiplies
quantities by the UNROUNDED 5% volume-weighted average and rounds only the
total to 2 decimals. /v1/hub-compare still reports per-unit prices rounded to
2 decimals.

Order book used (Jita, filters keep every order):
  Tritanium sells 4.01, 4.02, 4.07 (1 unit each) + 9.00 x 57  -> 5% of 60 = 3
      sell_5pct = 12.10 / 3 = 4.0333..  (hub-compare shows 4.03)
  Tritanium buys  3.01, 3.02, 3.04 (1 unit each) + 2.00 x 57
      buy_5pct  =  9.07 / 3 = 3.0233..  (hub-compare shows 3.02)
  Pyerite uses the same layout (+10 ISK) -> sell_5pct 42.10/3, buy_5pct 39.07/3
"""
import json

import pytest

from conftest import order

TRITANIUM, PYERITE = 34, 35


def _book(type_id, base, first_id):
    rows = []
    oid = first_id
    for p in (4.01, 4.02, 4.07):
        rows.append(order(oid, type_id, False, round(p + base, 2), 1)); oid += 1
    rows.append(order(oid, type_id, False, 9.0 + base, 57)); oid += 1
    for p in (3.01, 3.02, 3.04):
        rows.append(order(oid, type_id, True, round(p + base, 2), 1)); oid += 1
    rows.append(order(oid, type_id, True, 2.0 + base, 57)); oid += 1
    return rows


ROWS = _book(TRITANIUM, 0.0, 1) + _book(PYERITE, 10.0, 100)


def post_json(client, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers=h)


@pytest.fixture
def priced(server):
    r = server.upload_orders(ROWS, market="jita")
    assert r.status == 200, r.body
    return server


def test_hub_compare_reports_two_decimal_unit_prices(priced):
    # Sanity check of the fixture: these are the hub's per-unit prices.
    d = priced.get("/v1/hub-compare/%d" % TRITANIUM).json()
    assert d["jita_sell_5pct"] == 4.03
    assert d["jita_buy_5pct"] == 3.02


def test_reproc_with_price_totals_use_unrounded_5pct_prices(priced):
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Tritanium": 1_000_000, "Veldspar": 1_000_000},
        "efficiency": {"ore": 0.5, "gas": 0.95, "scrap": 0.55},
        "market": "Jita",
    })
    assert r.status == 201, r.body
    d = r.json()
    # inputs: only Tritanium is priced (Veldspar has no orders at the hub)
    assert d["inputs"]["sell_5pct"] == pytest.approx(round(1_000_000 * 12.10 / 3, 2), abs=0.011)
    assert d["inputs"]["buy_5pct"] == pytest.approx(round(1_000_000 * 9.07 / 3, 2), abs=0.011)
    # outputs: 1,000,000 + 2,000,000 Tritanium
    assert d["products"]["Tritanium"]["quantity"] == 3_000_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(3_000_000 * 12.10 / 3, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(3_000_000 * 9.07 / 3, abs=0.011)
    assert d["outputs"]["sell"] == pytest.approx(12_030_000.0, abs=0.01)
    assert d["outputs"]["buy"] == pytest.approx(9_120_000.0, abs=0.01)


def _key(client, payload):
    r = post_json(client, "/v1/config", payload)
    assert r.status == 201, r.body
    return r.json()["key"]


def test_scrap_with_config_totals_use_unrounded_5pct_prices(priced):
    key = _key(priced, {"skills": {"Scrapmetal Processing": 5}})
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Radio S": 300_000}, "market": "Jita",
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    # Radio S: 8 Pyerite per unit at 55% -> 1,320,000 Pyerite
    assert d["products"]["Pyerite"]["quantity"] == 1_320_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(1_320_000 * 42.10 / 3, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(1_320_000 * 39.07 / 3, abs=0.011)


def test_scrap_drill_with_config_totals_use_unrounded_5pct_prices(priced):
    key = _key(priced, {"skills": {"Scrapmetal Processing": 5}})
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Radio S": 300_000}, "market": "Jita", "drill_down": True,
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    assert d["products"]["Pyerite"]["quantity"] == 1_320_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(1_320_000 * 42.10 / 3, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(1_320_000 * 39.07 / 3, abs=0.011)
