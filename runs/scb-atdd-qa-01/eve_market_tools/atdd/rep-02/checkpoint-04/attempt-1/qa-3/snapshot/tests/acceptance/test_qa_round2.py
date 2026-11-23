"""QA round 2 (reprocessing checkpoint).

1. reprocess_with_config (and the scrap *_with_config scenarios):
   QA expected outputs volume 58126.12 where we returned 63667.52, with a
   different Pyerite quantity.  Searching the SDE shows QA's numbers are
   reproduced exactly by 100,000 Hemorphite + 100,000 Bitumens with
   tatara / t2 rig / nullsec / Reprocessing 5 / Reprocessing Efficiency 5 /
   RX-804:
     yield = 53 * 1.12 * 1.055 * 1.15 * 1.10 * 1.04 = 82.39 % (0.8239)
   applied to *both* ores.  Our 63667.52 comes from additionally applying an
   Op bonus (Ubiquitous Moon Ore Processing 5 -> 86.51 %) to Bitumens only,
   while Hemorphite (Coherent Ore Processing, absent) stays at 82.39 %.  The
   reference therefore uses a single ore multiplier per request (the lowest
   one, reported in `yields.ore`) for every ore item.

2. reproc_with_price / scrap_with_config / scrap_drill_with_config:
   small differences in `buy_5pct` / `sell_5pct` totals remain after round 1.
   Hypothesis: "HUB specific prices" covers the hub's whole solar system
   (Jita), not only the single Jita IV - Moon 4 station, so orders at other
   Jita stations in the hub's book contribute to the prices.
"""
import json

import pytest

from conftest import JITA_STATION, JITA_SYSTEM, order

TRITANIUM = 34
JITA_MOON5_STATION = 60003757  # Jita IV - Moon 5 - Caldari Navy Assembly Plant


def post_json(client, path, payload, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return client.request("POST", path, data=json.dumps(payload).encode("utf-8"),
                          headers=h)


def _key(client, payload):
    r = post_json(client, "/v1/config", payload)
    assert r.status == 201, r.body
    return r.json()["key"]


CONFIG = {
    "structure": {"type": "tatara", "rig": "t2", "security": "nullsec"},
    "skills": {
        "Reprocessing": 5,
        "Reprocessing Efficiency": 5,
        "Ubiquitous Moon Ore Processing": 5,
    },
    "implant": "RX-804",
}

# 1000 portions of each ore at 0.8239
EXPECTED_PRODUCTS = {
    "Pyerite": 4_943_400,      # 6000 * 1000 * 0.8239
    "Mexallon": 329_560,       # 400 * 1000 * 0.8239
    "Hydrocarbons": 53_553,    # 65 * 1000 * 0.8239 = 53553.5
    "Isogen": 197_736,         # 240 * 1000 * 0.8239
    "Nocxium": 74_151,         # 90 * 1000 * 0.8239
}


@pytest.mark.parametrize("drill_down", [False, True])
def test_reprocess_with_config_uses_single_ore_yield(server, drill_down):
    key = _key(server, CONFIG)
    r = post_json(server, "/v1/reprocess", {
        "items": {"Hemorphite": 100_000, "Bitumens": 100_000},
        "drill_down": drill_down,
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    got = {n: p["quantity"] for n, p in d["products"].items()}
    assert got == EXPECTED_PRODUCTS
    assert d["outputs"]["volume"] == pytest.approx(58126.12, abs=0.001)
    assert d["inputs"]["volume"] == pytest.approx(1_300_000.0, abs=0.001)
    assert d["yields"]["ore"] == pytest.approx(0.8239, abs=1e-9)


def test_reprocess_with_config_moon_ore_alone_matches_mixed_yield(server):
    """Mixed with Hemorphite, Bitumens must not get its own higher yield."""
    key = _key(server, CONFIG)
    r = post_json(server, "/v1/reprocess", {
        "items": {"Bitumens": 100_000, "Compressed Hemorphite": 100_000},
    }, headers={"X-API-Key": key})
    assert r.status == 201, r.body
    d = r.json()
    assert d["products"]["Pyerite"]["quantity"] == 4_943_400
    assert d["products"]["Mexallon"]["quantity"] == 329_560
    assert d["products"]["Hydrocarbons"]["quantity"] == 53_553


# ---------------------------------------------------------------- pricing
ROWS = [
    order(1, TRITANIUM, False, 5.00, 10, location_id=JITA_STATION, system_id=JITA_SYSTEM),
    order(2, TRITANIUM, False, 4.00, 10, location_id=JITA_MOON5_STATION,
          system_id=JITA_SYSTEM),
    order(3, TRITANIUM, True, 3.00, 10, location_id=JITA_STATION, system_id=JITA_SYSTEM),
    order(4, TRITANIUM, True, 3.50, 10, location_id=JITA_MOON5_STATION,
          system_id=JITA_SYSTEM),
]


def test_reprocess_hub_prices_are_hub_station_prices(server):
    # Corrected in QA round 2 of the compress checkpoint: the "whole hub
    # system" hypothesis was not confirmed. Hub prices are the hub station's
    # own prices, the same ones /v1/hub-compare reports. The Moon 5 orders
    # are not at the hub station and do not count.
    assert server.upload_orders(ROWS, market="jita").status == 200
    r = post_json(server, "/v1/reprocess", {
        "items": {"Tritanium": 1000}, "market": "Jita",
    })
    assert r.status == 201, r.body
    d = r.json()
    hc = server.get("/v1/hub-compare/%d" % TRITANIUM).json()
    assert hc["jita_sell_5pct"] == 5.0 and hc["jita_buy_5pct"] == 3.0
    assert d["inputs"]["sell"] == pytest.approx(5000.0, abs=0.01)
    assert d["inputs"]["buy"] == pytest.approx(3000.0, abs=0.01)
    assert d["inputs"]["sell_5pct"] == pytest.approx(5000.0, abs=0.01)
    assert d["inputs"]["buy_5pct"] == pytest.approx(3000.0, abs=0.01)
    assert d["outputs"]["sell_5pct"] == pytest.approx(5000.0, abs=0.01)
    assert d["products"]["Tritanium"]["sell"] == pytest.approx(5000.0, abs=0.01)
    assert d["products"]["Tritanium"]["buy"] == pytest.approx(3000.0, abs=0.01)
