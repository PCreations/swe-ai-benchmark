"""QA round 1 (reprocessing checkpoint): hub pricing of reprocess totals.

CORRECTED AGAIN in QA round 2 of the profit checkpoint. In QA round 3 of the
compress checkpoint, this file was switched to unrounded 5% prices. That
change read QA's diff as old_value = expected, which was wrong. In QA's diffs,
new_value is the expected value:
  compress round 3 report: scrap_drill_with_config outputs.buy_5pct
      old 213,838,058.16  new 214,059,640.0
  profit round 2 report (after we switched to unrounded prices):
      old 213,838,233.64  new 214,059,640.0
      (scrap_with_config: old 426,144,536.83, new 426,178,490.0)
new_value stays fixed across both reports while old_value moved when our code
changed, so new_value is QA's expected value. The profit-checkpoint diffs
confirm it: trade ppu new_value 4169.2 cannot be produced by our code. QA's
totals are round numbers: quantity x the hub's 2-decimal unit 5% price (as
/v1/hub-compare reports it).

Order book used (Jita, filters keep every order):
  Tritanium sells 4.01, 4.02, 4.07 (1 unit each) + 9.00 x 57  -> 5% of 60 = 3
      sell_5pct = 12.10 / 3 = 4.0333..  -> unit price 4.03
  Tritanium buys  3.01, 3.02, 3.04 (1 unit each) + 2.00 x 57
      buy_5pct  =  9.07 / 3 = 3.0233..  -> unit price 3.02
  Pyerite uses the same layout (+10 ISK) -> unit prices 14.03 / 13.02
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


def test_reproc_with_price_totals_use_rounded_unit_5pct_prices(priced):
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Tritanium": 1_000_000, "Veldspar": 1_000_000},
        "efficiency": {"ore": 0.5, "gas": 0.95, "scrap": 0.55},
        "market": "Jita",
    })
    assert r.status == 201, r.body
    d = r.json()
    # inputs: only Tritanium is priced (Veldspar has no orders at the hub)
    assert d["inputs"]["sell_5pct"] == pytest.approx(1_000_000 * 4.03, abs=0.011)
    assert d["inputs"]["buy_5pct"] == pytest.approx(1_000_000 * 3.02, abs=0.011)
    # outputs: 1,000,000 + 2,000,000 Tritanium
    assert d["products"]["Tritanium"]["quantity"] == 3_000_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(3_000_000 * 4.03, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(3_000_000 * 3.02, abs=0.011)
    assert d["outputs"]["sell"] == pytest.approx(12_030_000.0, abs=0.01)
    assert d["outputs"]["buy"] == pytest.approx(9_120_000.0, abs=0.01)


def _key(client, payload):
    r = post_json(client, "/v1/config", payload)
    assert r.status == 201, r.body
    return r.json()["key"]


def test_scrap_with_config_totals_use_rounded_unit_5pct_prices(priced):
    key = _key(priced, {"skills": {"Scrapmetal Processing": 5}})
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Radio S": 300_000}, "market": "Jita",
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    # Radio S: 8 Pyerite per unit at 55% -> 1,320,000 Pyerite
    assert d["products"]["Pyerite"]["quantity"] == 1_320_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(1_320_000 * 14.03, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(1_320_000 * 13.02, abs=0.011)


def test_scrap_drill_with_config_totals_use_rounded_unit_5pct_prices(priced):
    key = _key(priced, {"skills": {"Scrapmetal Processing": 5}})
    r = post_json(priced, "/v1/reprocess", {
        "items": {"Radio S": 300_000}, "market": "Jita", "drill_down": True,
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    assert d["products"]["Pyerite"]["quantity"] == 1_320_000
    assert d["outputs"]["sell_5pct"] == pytest.approx(1_320_000 * 14.03, abs=0.011)
    assert d["outputs"]["buy_5pct"] == pytest.approx(1_320_000 * 13.02, abs=0.011)
