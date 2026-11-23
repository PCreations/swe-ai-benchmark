"""QA round 2 (compress checkpoint).

1. Reprocess regressions (reproc_with_price, scrap_with_config,
   scrap_drill_with_config). `inputs.sell` came back as 56,810,000 where QA
   expected 81,686,400, and the 5% totals were also off. Since round 1,
   /v1/reprocess prices a hub from the whole uploaded market book (a region
   dump), so cheaper sell orders and higher buy orders at other stations in the
   region set the hub's prices. Hub prices must come from orders at the hub
   station, which is what /v1/hub-compare reports.

2. Compress `material_value` mismatches in every multi-hub scenario. The
   single-hub "jita only" scenario passes. QA's expected value is 4-22% above
   ours, and ours comes from pooling the order books of all selected hubs into
   one 5% average. The test below uses books where each hub's own sell_5pct is
   3.00 but the pooled 5% average is about 2.81. So any way of combining
   per-hub prices gives 3.00, and only pooling gives a different value.

3. Compress `raw_ship` mismatches occur only in the scenarios with a nonzero
   collateral tax. QA's value is target volume x cost_per_m3 plus collateral
   tax on the materials' value (target x sell_5pct x rate). Two different
   scenarios give the same implied Tritanium price, about 4.05 ISK. So
   shipping the raw materials also pays collateral on their value.
"""
import json

import pytest

from conftest import (AMARR_STATION, AMARR_SYSTEM, PERIMETER_STATION,
                      PERIMETER_SYSTEM, order)

TRITANIUM, PYERITE, ISOGEN = 34, 35, 37
RADIO_S = 12608
C_VELDSPAR = 62516
BASE_ONLY = {"base": True, "plus5": False, "plus10": False, "plus15": False}

AT_AMARR = {"location_id": AMARR_STATION, "system_id": AMARR_SYSTEM}
OFF_HUB = {"location_id": PERIMETER_STATION, "system_id": PERIMETER_SYSTEM}


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=0.011)


def post_json(client, path, payload):
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json"})


# ------------------------------------------------------- reprocess regressions
# Jita 4-4 prices (the hub) vs Perimeter (same region, other station): the
# off-station orders are cheaper to buy from and pay more, within outlier cuts.
HUB_PRICES = {TRITANIUM: (4.0, 3.9), PYERITE: (10.0, 9.0), ISOGEN: (50.0, 40.0),
              RADIO_S: (100.0, 80.0)}            # (sell, buy) at Jita 4-4
OFF_PRICES = {TRITANIUM: (2.0, 5.0), PYERITE: (5.0, 12.0), ISOGEN: (25.0, 60.0),
              RADIO_S: (50.0, 120.0)}            # (sell, buy) at Perimeter


def _region_book():
    rows, oid = [], 1
    for tid, (s, b) in HUB_PRICES.items():
        rows.append(order(oid, tid, False, s, 10_000_000)); oid += 1
        rows.append(order(oid, tid, True, b, 10_000_000)); oid += 1
    for tid, (s, b) in OFF_PRICES.items():
        rows.append(order(oid, tid, False, s, 10_000_000, **OFF_HUB)); oid += 1
        rows.append(order(oid, tid, True, b, 10_000_000, **OFF_HUB)); oid += 1
    return rows


@pytest.fixture
def region_book(server):
    r = server.upload_orders(_region_book(), market="jita")
    assert r.status == 200, r.body
    return server


def test_hub_compare_anchor_reports_station_prices(region_book):
    d = region_book.get("/v1/hub-compare/%d" % TRITANIUM).json()
    assert d["jita_sell"] == approx(4.0)
    assert d["jita_buy"] == approx(3.9)
    assert d["jita_sell_5pct"] == approx(4.0)
    assert d["jita_buy_5pct"] == approx(3.9)


def test_reproc_with_price_inputs_use_hub_station_orders(region_book):
    r = post_json(region_book, "/v1/reprocess", {
        "items": {"Tritanium": 1_000_000},
        "efficiency": {"ore": 0.5, "gas": 0.95, "scrap": 0.55},
        "market": "Jita",
    })
    assert r.status == 201, r.body
    d = r.json()
    assert d["inputs"]["sell"] == approx(4_000_000.0)
    assert d["inputs"]["buy"] == approx(3_900_000.0)
    assert d["inputs"]["sell_5pct"] == approx(4_000_000.0)
    assert d["inputs"]["buy_5pct"] == approx(3_900_000.0)


@pytest.mark.parametrize("drill", [False, True])
def test_scrap_outputs_use_hub_station_orders(region_book, drill):
    r = post_json(region_book, "/v1/reprocess", {
        "items": {"Radio S": 300_000},
        "efficiency": {"ore": 0.5, "gas": 0.95, "scrap": 0.55},
        "market": "Jita", "drill_down": drill,
    })
    assert r.status == 201, r.body
    d = r.json()
    prods = d["products"]
    assert prods["Pyerite"]["quantity"] == 1_320_000
    names = {"Tritanium": TRITANIUM, "Pyerite": PYERITE, "Isogen": ISOGEN}
    # products without orders anywhere (e.g. Nocxium) are worth 0 at the hub
    unit = {n: HUB_PRICES[names[n]] if n in names else (0.0, 0.0) for n in prods}
    sell = sum(p["quantity"] * unit[n][0] for n, p in prods.items())
    buy = sum(p["quantity"] * unit[n][1] for n, p in prods.items())
    assert d["outputs"]["sell_5pct"] == approx(sell)
    assert d["outputs"]["buy_5pct"] == approx(buy)
    assert d["outputs"]["sell"] == approx(sell)
    assert d["outputs"]["buy"] == approx(buy)
    assert prods["Pyerite"]["sell"] == approx(1_320_000 * 10.0)
    assert d["inputs"]["sell"] == approx(300_000 * 100.0)
    assert d["inputs"]["buy"] == approx(300_000 * 80.0)


# ------------------------------------------------- compress: multi-hub prices
def _two_hub_books():
    jita = [
        # Jita sell_5pct: 5% of 400 = 20 -> (10*1 + 10*5) / 20 = 3.00
        order(1, TRITANIUM, False, 1.0, 10),
        order(2, TRITANIUM, False, 5.0, 10),
        order(3, TRITANIUM, False, 9.0, 380),
        order(4, TRITANIUM, True, 2.0, 1000),
        order(5, C_VELDSPAR, False, 10.0, 10_000),
    ]
    amarr = [
        # Amarr sell_5pct: 5% of 1680 = 84 -> 3.00
        order(101, TRITANIUM, False, 3.0, 100, **AT_AMARR),
        order(102, TRITANIUM, False, 9.0, 1580, **AT_AMARR),
        order(103, TRITANIUM, True, 2.0, 1000, **AT_AMARR),
    ]
    # Pooled book: 5% of 2080 = 104 -> (10*1 + 94*3) / 104 = 2.81 (wrong)
    return jita, amarr


@pytest.fixture
def two_hubs(server):
    jita, amarr = _two_hub_books()
    assert server.upload_orders(jita, market="jita").status == 200
    assert server.upload_orders(amarr, market="amarr").status == 200
    return server


def _compress(client, hubs, tax=0.0):
    r = post_json(client, "/v1/compress", {
        "materials": {"Tritanium": 1000},
        "hubs": hubs,
        "cost_per_m3": 350.0,
        "collateral_tax": tax,
        "efficiencies": {"ore": 0.9063, "gas": 0.95},
        "ore_variants": BASE_ONLY,
    })
    assert r.status == 200, r.body
    return r.json()


def test_two_hub_anchor_each_hub_reports_same_sell_5pct(two_hubs):
    d = two_hubs.get("/v1/hub-compare/%d" % TRITANIUM).json()
    assert d["jita_sell_5pct"] == approx(3.0)
    assert d["amarr_sell_5pct"] == approx(3.0)


@pytest.mark.parametrize("hubs", [["jita", "amarr"], ["Amarr", "JITA"]])
def test_compress_multi_hub_material_value_uses_hub_prices(two_hubs, hubs):
    d = _compress(two_hubs, hubs)
    # 3 portions of Compressed Veldspar -> 1087 Tritanium
    assert d["buy_list"]["Compressed Veldspar"]["quantity"] == 300
    assert d["yields"]["Tritanium"]["actual"] == 1087
    assert d["material_value"] == approx(1000 * 3.0)


def test_compress_multi_hub_excess_and_yield_sell_use_hub_prices(two_hubs):
    d = _compress(two_hubs, ["jita", "amarr"])
    assert d["excess_value"] == approx(87 * 3.0)
    assert d["yields"]["Tritanium"]["sell"] == approx(1087 * 3.0)
    assert d["yields"]["Tritanium"]["buy"] == approx(1087 * 2.0)


# --------------------------------------------- compress: raw_ship + collateral
@pytest.fixture
def jita_simple(server):
    rows = [
        order(1, TRITANIUM, False, 4.0, 1_000_000),
        order(2, TRITANIUM, True, 3.9, 1_000_000),
        order(3, C_VELDSPAR, False, 10.0, 10_000),
    ]
    assert server.upload_orders(rows, market="jita").status == 200
    return server


def test_raw_ship_includes_collateral_tax_on_material_value(jita_simple):
    d = _compress(jita_simple, ["jita"], tax=0.05)
    assert d["material_value"] == approx(4000.0)
    # 1000 Trit * 0.01 m3 * 350 + 4000 ISK * 5%
    assert d["raw_ship"] == approx(3500.0 + 200.0)
    # buy side keeps its own collateral: 300 * 10 ISK * 5%
    assert d["items"] == approx(3000.0)
    assert d["collateral_tax"] == approx(150.0)


def test_raw_ship_without_tax_is_volume_only(jita_simple):
    d = _compress(jita_simple, ["jita"], tax=0.0)
    assert d["raw_ship"] == approx(3500.0)
