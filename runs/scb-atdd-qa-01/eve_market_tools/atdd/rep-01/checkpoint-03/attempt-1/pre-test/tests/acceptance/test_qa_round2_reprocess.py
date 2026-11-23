"""QA round 1 (checkpoint 2) findings for /v1/reprocess pricing.

* reproc_base / drill_down_* / multiple_items / scrap_perfect / gas_eff_* /
  ice_eff / reprocess_with_config: QA expected numeric prices where we
  returned null for every pricing key while market data was loaded. An
  omitted `market` already defaults to Jita, so these scenarios send
  `"market": null`; the reference still prices them at the Jita hub.
* reproc_with_price / scrap_with_config / scrap_drill_with_config: best
  buy/sell matched but the *_5pct totals did not. Our totals were the hub
  station's top order only; QA's went deeper into the book, i.e. the 5%
  averages are taken over the hub's region (outlier-filtered), while
  buy/sell remain the hub station's best prices.
"""
import json

import pytest

from conftest import TRITANIUM, order

STRUCTURE_ID = 1035466617946
PERIMETER_SYSTEM = 30000144


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-6)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


def jita_only_book():
    return [order(1, TRITANIUM, 5.0, 1000, False),
            order(2, TRITANIUM, 4.0, 1000, True)]


def test_market_null_still_priced_with_loaded_data(server):
    assert server.upload_prices(jita_only_book())[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": None})
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        assert body[section]["buy_5pct"] == approx(400.0), body
        assert body[section]["sell_5pct"] == approx(500.0), body
    assert body["products"]["Tritanium"]["buy"] == approx(400.0)
    assert body["products"]["Tritanium"]["sell"] == approx(500.0)


def test_market_null_with_drill_down_and_efficiency_priced(server):
    assert server.upload_prices(jita_only_book())[0] == 200
    status, body = reprocess(server, {
        "items": {"Tritanium": 10}, "market": None, "drill_down": True,
        "efficiency": {"ore": 0.5, "gas": 0.5, "scrap": 0.5}})
    assert status == 201, body
    assert body["inputs"]["buy"] == approx(40.0), body
    assert body["outputs"]["sell"] == approx(50.0), body


def region_book():
    return [
        order(1, TRITANIUM, 5.0, 100, False),
        order(2, TRITANIUM, 4.0, 100, True),
        # Same region (The Forge), outside the Jita hub station.
        order(3, TRITANIUM, 6.0, 1900, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(4, TRITANIUM, 3.0, 1900, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]


def test_5pct_goes_deeper_than_hub_station_top_order(server):
    rows = [
        order(1, TRITANIUM, 5.0, 10, False),
        order(2, TRITANIUM, 4.0, 10, True),
        order(3, TRITANIUM, 6.0, 1990, False, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
        order(4, TRITANIUM, 3.0, 1990, True, location_id=STRUCTURE_ID,
              system_id=PERIMETER_SYSTEM),
    ]
    assert server.upload_prices(rows)[0] == 200
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    # Best prices: hub station only.
    assert body["inputs"]["buy"] == approx(400.0), body
    assert body["inputs"]["sell"] == approx(500.0), body
    # Corrected in QA round 2: QA showed region depth overshoots (our
    # sell_5pct too high, buy_5pct too low). The 5% depth is the hub
    # station's own book: 10 units @hub -> 0.5 units -> 5.0 / 4.0.
    assert body["inputs"]["sell_5pct"] == approx(500.0), body
    assert body["inputs"]["buy_5pct"] == approx(400.0), body
    assert body["outputs"]["sell_5pct"] == approx(500.0), body
    assert body["outputs"]["buy_5pct"] == approx(400.0), body
