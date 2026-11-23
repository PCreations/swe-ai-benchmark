"""QA round 1 (checkpoint 4) findings.

Reading QA's DeepDiff report: ``old_value``/``old_type`` is OUR response and
``new_value``/``new_type`` is the EXPECTED one. This is certain from
haul_jita: our ``sell_price`` is always a Python float, and the diff reports
``old_type: float, new_type: int``. Likewise our trade competition counts are
ints and the diff reports ``old_type: int, new_type: float``. Earlier QA
rounds (checkpoints 2 and 3) read the diff the other way round. The tests
built on that reading were removed or corrected; each removal is marked
"removed in QA cp4 round 1".

Checkpoint 4:
1. haul_jita: the expected ``sell_price`` is a JSON integer (we send a float
   such as 11990.0).
2. trade_jita_basic / trade_amarr / trade_rens: the expected
   ``buy_competition``/``sell_competition`` are floats (e.g. 0.0, 1.0).
3. trade_amarr / trade_rens: the expected answer has Marshal with
   ``margin`` 577.79. A margin above 100% means margin is measured against
   the buy price (ppu / buy_price), not the sell price. Our sell-relative
   margin is smaller, so the margin filter drops items the reference keeps.
4. reprocess_jita / reprocess_amarr / reprocess_dodixie: the totals differ.
   The spec stresses twice that the remaining volume of buy orders must be
   respected. We value every item against the full buy book on its own, so
   two items that yield the same material sell into the same buy orders
   twice.

Checkpoint 2 (/v1/reprocess) regressions:
5. drill_down_base, reproc_base, multiple_items, ...: the expected
   ``inputs.buy`` is null and ours is a number. A request that names no hub
   (``market`` omitted or null) is not priced: every pricing key is null even
   when market data is loaded.
6. reproc_with_price, scrap_with_config, scrap_drill_with_config: the
   expected ``buy_5pct`` is the hub's top order times the quantity
   (e.g. 1000000000.0). Ours (1007.36) comes from every loaded order,
   low-ball outliers included. The 5% depth is the hub station's own
   outlier-filtered book.
"""
import json

import pytest

from conftest import JITA_SYSTEM, PERIMETER_SYSTEM, TRITANIUM, order, prices_gz
from test_profit import (PYE, TRIT, haul, haul_book, haul_history, post_json, trade,
                         trade_book, trade_history, ts, upload_volumes)
from test_qa_cp3_round3 import chunked_post

RADIO_S = 239
SILVER_SCULPTURE = 17759  # scrap -> 5000 Pyerite per unit
JITA_STRUCTURE = 1035466617946
PERIMETER_STRUCTURE = 1035466617948


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=1e-2)


def reprocess(server, payload):
    return server.request("POST", "/v1/reprocess",
                          body=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


# ------------------------------------------------------- 1. haul sell_price

def test_haul_sell_price_is_integer(server):
    assert server.upload_prices(haul_book())[0] == 200
    assert upload_volumes(server, haul_history())[0] == 200
    status, body = haul(server)
    assert status == 200, body
    sp = body["sales"]["Tritanium"]["sell_price"]
    assert sp == 11990
    assert isinstance(sp, int), body


# ---------------------------------------------- 2. trade competition floats

def test_trade_competition_counts_are_floats(server):
    assert server.upload_prices(trade_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    item = body["Tritanium"]
    assert item["buy_competition"] == 1 and item["sell_competition"] == 2
    assert isinstance(item["buy_competition"], float), item
    assert isinstance(item["sell_competition"], float), item


# --------------------------------------------- 3. trade margin vs buy price

def wide_spread_book():
    return [
        order(1, TRIT, 10000.0, 1000, True, issued=ts(10)),
        order(2, TRIT, 30000.0, 1000, False, issued=ts(0)),
    ]


def test_trade_margin_is_relative_to_buy_price(server):
    assert server.upload_prices(wide_spread_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server)
    assert status == 200, body
    item = body["Tritanium"]
    assert item["buy_price"] == approx(10010.0)
    assert item["sell_price"] == approx(29990.0)
    # QA cp4 round 2: ppu is net of tax: 29990 * 0.96 - 10010 * 1.04.
    assert item["ppu"] == approx(18380.0)
    # 19980 / 10010 = 199.60% (sell-relative would be 66.62%).
    assert item["margin"] == pytest.approx(199.6, abs=0.01), item


def test_trade_margin_filter_accepts_margins_above_100(server):
    assert server.upload_prices(wide_spread_book())[0] == 200
    assert upload_volumes(server, trade_history())[0] == 200
    status, body = trade(server, margin=150)
    assert status == 200, body
    assert set(body) == {"Tritanium"}, body


# ------------------------------- 4. reprocess shares buy-order volume

def test_profit_reprocess_items_share_material_buy_orders(server):
    book = [
        order(1, RADIO_S, 10.0, 10, False, issued=ts(0)),        # -> 40 Pyerite
        order(2, SILVER_SCULPTURE, 1000.0, 1, False, issued=ts(1)),  # -> 2500 Pyerite
        # Only 2000 Pyerite can be sold in total.
        order(3, PYE, 10.0, 2000, True, issued=ts(2)),
    ]
    assert server.upload_prices(book)[0] == 200
    status, body = post_json(server, "/v1/profit/reprocess", {
        "k": 5, "hub": "jita", "sort_by": "profit", "sales_tax": 0.0,
        "scrap_efficiency": 0.5})
    assert status == 200, body
    capacity = 2000 * 10.0
    assert body["items"], body
    assert sum(i["value"] for i in body["items"]) <= capacity + 0.01, body
    assert body["revenue"] <= capacity + 0.01, body


# ------------------------------- 5. /v1/reprocess without market: null

def jita_station_book():
    return [order(1, TRITANIUM, 5.0, 1000, False),
            order(2, TRITANIUM, 4.0, 1000, True)]


@pytest.mark.parametrize("payload", [
    {"items": {"Tritanium": 100}},
    {"items": {"Tritanium": 100}, "market": None},
    {"items": {"Tritanium": 100}, "market": None, "drill_down": True,
     "efficiency": {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}},
])
def test_reprocess_without_market_is_not_priced(server, payload):
    assert server.upload_prices(jita_station_book())[0] == 200
    status, body = reprocess(server, payload)
    assert status == 201, body
    for section in ("inputs", "outputs"):
        for k in ("buy", "sell", "buy_5pct", "sell_5pct"):
            assert body[section][k] is None, (section, k, body)
        assert body[section]["volume"] == approx(1.0), body
    assert body["products"]["Tritanium"]["buy"] is None, body
    assert body["products"]["Tritanium"]["sell"] is None, body


def test_reprocess_named_market_priced_after_chunked_upload(server):
    status, body = chunked_post(server, "/v1/prices", prices_gz(jita_station_book()))
    assert status == 200, body
    status, body = reprocess(server, {"items": {"Tritanium": 100}, "market": "Jita"})
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        assert body[section]["buy_5pct"] == approx(400.0), body
        assert body[section]["sell_5pct"] == approx(500.0), body


# -------------------------------- 6. /v1/reprocess 5% = hub station depth

def deep_mixed_book():
    return [
        # Jita 4-4 station: top orders are much bigger than 5% of the station.
        order(1, TRITANIUM, 5.0, 1000, False),
        order(2, TRITANIUM, 4.0, 1000, True),
        # Low-ball / high-ball outliers at the station.
        order(3, TRITANIUM, 0.1, 3000, True),
        order(4, TRITANIUM, 100.0, 3000, False),
        # Huge books elsewhere in the region. QA cp4 round 2: the 5% depth
        # covers the hub *system* (test_qa_cp4_round2.py), so these orders,
        # first placed in a Jita-system structure, now sit in Perimeter.
        order(5, TRITANIUM, 6.0, 100_000, False, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(6, TRITANIUM, 3.0, 100_000, True, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(7, TRITANIUM, 7.0, 100_000, False, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
        order(8, TRITANIUM, 2.0, 100_000, True, location_id=PERIMETER_STRUCTURE,
              system_id=PERIMETER_SYSTEM),
    ]


@pytest.mark.parametrize("extra", [{}, {"drill_down": True}])
def test_reprocess_5pct_is_hub_station_top_of_book(server, extra):
    assert server.upload_prices(deep_mixed_book())[0] == 200
    payload = {"items": {"Tritanium": 100}, "market": "Jita"}
    payload.update(extra)
    status, body = reprocess(server, payload)
    assert status == 201, body
    for section in ("inputs", "outputs"):
        assert body[section]["buy"] == approx(400.0), body
        assert body[section]["sell"] == approx(500.0), body
        assert body[section]["buy_5pct"] == approx(400.0), body
        assert body[section]["sell_5pct"] == approx(500.0), body
