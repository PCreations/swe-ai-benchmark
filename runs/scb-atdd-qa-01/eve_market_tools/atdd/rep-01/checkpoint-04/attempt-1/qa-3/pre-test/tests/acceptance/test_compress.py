"""Acceptance tests for POST /v1/compress (checkpoint 3)."""
import json
import math

import pytest

from conftest import (AMARR_STATION, AMARR_SYSTEM, JITA_STATION, JITA_SYSTEM,
                      PYERITE, TRITANIUM, order)

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMARR_NAME = "Amarr VIII (Oris) - Emperor Family Academy"

VELDSPAR = 1230                 # 400 Tritanium / 100, 0.1 m3
COMPRESSED_VELDSPAR = 62516     # 400 Tritanium / 100, 0.001 m3
COMPRESSED_DENSE_VELDSPAR = 62518  # +10%: 440 Tritanium / 100, 0.001 m3
COMPRESSED_SCORDITE = 62520     # 150 Trit + 99 Pye / 100, 0.0015 m3
COMPRESSED_FULLERITE_C50 = 62399  # 1 Fullerite-C50 / 1, 0.1 m3
AUTOCANNON = 484                # scrap: 231 Trit + 220 Pye, 5 m3

EFF = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
ALL_VARIANTS = {"base": True, "plus5": True, "plus10": True, "plus15": True}
BASE_ONLY = {"base": True, "plus5": False, "plus10": False, "plus15": False}


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=0.011)


def jita_sell(oid, tid, price, vol):
    return order(oid, tid, price, vol, False)


def amarr_sell(oid, tid, price, vol):
    return order(oid, tid, price, vol, False, location_id=AMARR_STATION,
                 system_id=AMARR_SYSTEM)


def upload(server, rows):
    status, body = server.upload_prices(rows)
    assert status in (200, 201), body


def compress(server, materials, hubs=("jita",), cost_per_m3=0.0,
             collateral_tax=0.0, efficiencies=None, ore_variants=None):
    payload = {
        "materials": materials,
        "hubs": list(hubs),
        "cost_per_m3": cost_per_m3,
        "collateral_tax": collateral_tax,
        "efficiencies": efficiencies or EFF,
        "ore_variants": ore_variants or ALL_VARIANTS,
    }
    return server.request(
        "POST", "/v1/compress", body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})


# ------------------------------------------------------------ basic case

def test_single_ore_full_response(server):
    upload(server, [jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 1_000_000)])
    # 1000 Trit / (400 * 0.9063) -> 3 portions -> 300 units, yield 1087.
    status, body = compress(server, {"Tritanium": 1000}, cost_per_m3=350.0,
                            collateral_tax=0.01, ore_variants=BASE_ONLY)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}
    item = body["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == approx(3000.0)
    assert item["volume"] == approx(0.3)
    assert item["category"] == "ore"
    assert set(item["purchases"]) == {JITA_NAME}
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == approx(3000.0)
    assert p["avg_price"] == approx(10.0)
    assert body["items"] == approx(3000.0)
    assert body["shipping"] == approx(105.0)
    assert body["collateral_tax"] == approx(30.0)
    assert body["total"] == approx(3135.0)
    assert body["yields"]["Tritanium"]["target"] == 1000
    assert body["yields"]["Tritanium"]["actual"] == 1087


def test_hub_names_are_case_insensitive(server):
    upload(server, [jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 1_000_000)])
    status, body = compress(server, {"Tritanium": 1000}, hubs=["JiTa"],
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    assert body["buy_list"]["Compressed Veldspar"]["quantity"] == 300


def test_worked_example_scale(server):
    upload(server, [jita_sell(1, COMPRESSED_VELDSPAR, 13.0, 200_000_000)])
    status, body = compress(server, {"Tritanium": 500_000_000},
                            cost_per_m3=350.0, ore_variants=BASE_ONLY)
    assert status == 200, body
    item = body["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 137_923_500
    assert item["volume"] == approx(137_923.5)
    assert body["shipping"] == approx(48_273_225.0)
    assert body["items"] == approx(137_923_500 * 13.0)
    assert body["yields"]["Tritanium"]["actual"] == 500_000_272


# ------------------------------------------------------- order volumes

def test_respects_order_volumes_across_price_levels(server):
    upload(server, [
        jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 150),
        jita_sell(2, COMPRESSED_VELDSPAR, 12.0, 1000),
    ])
    status, body = compress(server, {"Tritanium": 1000}, ore_variants=BASE_ONLY)
    assert status == 200, body
    item = body["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == approx(150 * 10.0 + 150 * 12.0)
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == approx(3300.0)
    assert p["avg_price"] == approx(11.0)
    assert body["items"] == approx(3300.0)


def test_purchases_split_across_hubs(server):
    upload(server, [
        jita_sell(1, COMPRESSED_VELDSPAR, 12.0, 1000),
        amarr_sell(2, COMPRESSED_VELDSPAR, 10.0, 100),
    ])
    status, body = compress(server, {"Tritanium": 1000}, hubs=["jita", "amarr"],
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    item = body["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert set(item["purchases"]) == {JITA_NAME, AMARR_NAME}
    assert item["purchases"][AMARR_NAME]["quantity"] == 100
    assert item["purchases"][AMARR_NAME]["total"] == approx(1000.0)
    assert item["purchases"][JITA_NAME]["quantity"] == 200
    assert item["purchases"][JITA_NAME]["total"] == approx(2400.0)
    assert body["items"] == approx(3400.0)


def test_unselected_hub_orders_are_ignored(server):
    upload(server, [
        jita_sell(1, COMPRESSED_VELDSPAR, 12.0, 1000),
        amarr_sell(2, COMPRESSED_VELDSPAR, 10.0, 1000),
    ])
    status, body = compress(server, {"Tritanium": 1000}, hubs=["jita"],
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    item = body["buy_list"]["Compressed Veldspar"]
    assert set(item["purchases"]) == {JITA_NAME}
    assert body["items"] == approx(3600.0)


def test_infeasible_when_volume_insufficient(server):
    upload(server, [jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 100)])
    status, body = compress(server, {"Tritanium": 1_000_000})
    assert status == 400, body
    assert body["error"] == "INFEASIBLE"
    assert "details" in body


# ------------------------------------------------------- optimisation

def test_picks_cheapest_variant(server):
    upload(server, [
        jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
        jita_sell(2, COMPRESSED_DENSE_VELDSPAR, 9.0, 1_000_000),
    ])
    # Dense: 440*0.9063 = 398.772 / portion -> 26 portions (23400 ISK) is optimal.
    status, body = compress(server, {"Tritanium": 10000})
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Dense Veldspar"}
    assert body["buy_list"]["Compressed Dense Veldspar"]["quantity"] == 2600
    assert body["items"] == approx(23400.0)
    assert body["yields"]["Tritanium"]["actual"] == math.floor(26 * 440 * 0.9063)


def test_disabled_variant_is_not_used(server):
    upload(server, [
        jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
        jita_sell(2, COMPRESSED_DENSE_VELDSPAR, 9.0, 1_000_000),
    ])
    variants = {"base": True, "plus5": True, "plus10": False, "plus15": True}
    status, body = compress(server, {"Tritanium": 10000}, ore_variants=variants)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}
    # 10000 / 362.52 -> 28 portions
    assert body["buy_list"]["Compressed Veldspar"]["quantity"] == 2800
    assert body["items"] == approx(28000.0)
    assert body["yields"]["Tritanium"]["actual"] == 10150


def test_shipping_cost_drives_choice(server):
    upload(server, [
        jita_sell(1, VELDSPAR, 9.0, 1_000_000),
        jita_sell(2, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
    ])
    status, body = compress(server, {"Tritanium": 1000}, cost_per_m3=0.0,
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Veldspar"}
    assert body["buy_list"]["Veldspar"]["volume"] == approx(30.0)

    status, body = compress(server, {"Tritanium": 1000}, cost_per_m3=100.0,
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}
    assert body["shipping"] == approx(30.0)
    assert body["total"] == approx(3030.0)


def test_scrap_and_minerals_are_not_candidates(server):
    upload(server, [
        jita_sell(1, AUTOCANNON, 0.01, 1_000_000),
        jita_sell(2, TRITANIUM, 0.01, 1_000_000),
        jita_sell(3, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
    ])
    status, body = compress(server, {"Tritanium": 1000}, ore_variants=BASE_ONLY)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}


def test_gas_uses_gas_efficiency(server):
    upload(server, [jita_sell(1, COMPRESSED_FULLERITE_C50, 100.0, 10_000)])
    # 100 / 0.95 -> 106 units, floor(106 * 0.95) = 100
    status, body = compress(server, {"Fullerite-C50": 100}, cost_per_m3=10.0)
    assert status == 200, body
    item = body["buy_list"]["Compressed Fullerite-C50"]
    assert item["category"] == "gas"
    assert item["quantity"] == 106
    assert item["volume"] == approx(10.6)
    assert body["items"] == approx(10600.0)
    assert body["shipping"] == approx(106.0)
    assert body["yields"]["Fullerite-C50"]["actual"] == 100


# --------------------------------------------------------- value fields

def test_value_fields_and_byproduct_yields(server):
    upload(server, [
        jita_sell(1, COMPRESSED_SCORDITE, 20.0, 1_000_000),
        order(2, TRITANIUM, 4.0, 1_000_000, False),
        order(3, TRITANIUM, 3.0, 1_000_000, True),
        order(4, PYERITE, 8.0, 1_000_000, False),
        order(5, PYERITE, 6.0, 1_000_000, True),
    ])
    # 1000 / (150*0.9063) -> 8 portions: Trit floor(1087.56)=1087,
    # Pye floor(8*99*0.9063)=717.
    status, body = compress(server, {"Tritanium": 1000}, cost_per_m3=50.0,
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    assert body["buy_list"]["Compressed Scordite"]["quantity"] == 800
    trit = body["yields"]["Tritanium"]
    assert trit["target"] == 1000
    assert trit["actual"] == 1087
    assert trit["buy"] == approx(1087 * 3.0)
    assert trit["sell"] == approx(1087 * 4.0)
    pye = body["yields"]["Pyerite"]
    assert pye["target"] is None
    assert pye["actual"] == 717
    assert pye["buy"] == approx(717 * 6.0)
    assert pye["sell"] == approx(717 * 8.0)
    assert body["raw_ship"] == approx(1000 * 0.01 * 50.0)
    assert body["material_value"] == approx(1000 * 4.0)
    assert body["excess_value"] == approx(87 * 4.0 + 717 * 8.0)
    assert body["shipping"] == approx(800 * 0.0015 * 50.0)


# ---------------------------------------------------------------- errors

def test_unknown_materials(server):
    upload(server, [jita_sell(1, COMPRESSED_VELDSPAR, 10.0, 1_000_000)])
    status, body = compress(server, {"Zzz Fake": 10, "Aaa Fake": 5, "Tritanium": 1})
    assert status == 404, body
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body["details"] == ["Aaa Fake", "Zzz Fake"]


def test_no_candidates(server):
    upload(server, [
        jita_sell(1, TRITANIUM, 4.0, 1_000_000),
        amarr_sell(2, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
    ])
    status, body = compress(server, {"Tritanium": 1000}, hubs=["jita"])
    assert status == 404, body
    assert body["error"] == "NO_CANDIDATES"
    assert "details" in body


def test_combines_ores_for_multiple_targets(server):
    upload(server, [
        jita_sell(1, COMPRESSED_SCORDITE, 30.0, 1_000_000),
        jita_sell(2, COMPRESSED_VELDSPAR, 10.0, 1_000_000),
    ])
    # Pyerite needs 6 Scordite portions (6*99*0.9063 = 538.3); the remaining
    # Tritanium (2000 - 815.67) is cheapest from 4 Veldspar portions.
    status, body = compress(server, {"Tritanium": 2000, "Pyerite": 500},
                            ore_variants=BASE_ONLY)
    assert status == 200, body
    assert body["buy_list"]["Compressed Scordite"]["quantity"] == 600
    assert body["buy_list"]["Compressed Veldspar"]["quantity"] == 400
    assert body["items"] == approx(22000.0)
    assert body["yields"]["Tritanium"]["actual"] == math.floor(
        6 * 150 * 0.9063 + 4 * 400 * 0.9063)
    assert body["yields"]["Pyerite"]["actual"] == 538
