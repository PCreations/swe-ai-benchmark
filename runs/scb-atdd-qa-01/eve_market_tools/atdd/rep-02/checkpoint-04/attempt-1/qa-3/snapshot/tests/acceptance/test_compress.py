"""POST /v1/compress (compression / ore-buying optimiser checkpoint).

SDE facts used (bundled sde/):
  Compressed Veldspar (62516)         portion 100, 0.001 m3, 400 Tritanium
  Compressed Stable Veldspar (62519)  portion 100, 0.001 m3, 460 Tritanium (+15%)
  Veldspar (1230)                     portion 100, 0.1 m3,   400 Tritanium
  Compressed Scordite (62520)         portion 100, 0.0015 m3, 150 Trit / 99 Pye
  Compressed Fullerite-C50 (62399)    portion 1,   0.1 m3,   1 Fullerite-C50 (gas)
  Tritanium (34) / Pyerite (35)       0.01 m3
Veldspar variants are used for exact yield assertions because their SDE
quantities equal base x variant multiplier exactly (400/420/440/460).
"""
import json

import pytest

from conftest import AMARR_STATION, AMARR_SYSTEM, order

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMARR_NAME = "Amarr VIII (Oris) - Emperor Family Academy"

TRITANIUM, PYERITE = 34, 35
VELDSPAR = 1230
C_VELDSPAR = 62516
C_STABLE_VELDSPAR = 62519
C_SCORDITE = 62520
C_FULLERITE_C50 = 62399

ALL_VARIANTS = {"base": True, "plus5": True, "plus10": True, "plus15": True}
BASE_ONLY = {"base": True, "plus5": False, "plus10": False, "plus15": False}


def approx(v):
    return pytest.approx(v, rel=1e-6, abs=0.011)


def compress(client, payload):
    return client.request(
        "POST", "/v1/compress", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})


def payload(materials, hubs=("jita",), cost_per_m3=350.0, collateral_tax=0.0,
            variants=None):
    return {
        "materials": materials,
        "hubs": list(hubs),
        "cost_per_m3": cost_per_m3,
        "collateral_tax": collateral_tax,
        "efficiencies": {"ore": 0.9063, "gas": 0.95},
        "ore_variants": dict(variants or ALL_VARIANTS),
    }


def mineral_orders(start_id, loc=None, sys_=None):
    kw = {}
    if loc is not None:
        kw = {"location_id": loc, "system_id": sys_}
    return [
        order(start_id, TRITANIUM, False, 4.0, 1_000_000_000, **kw),
        order(start_id + 1, TRITANIUM, True, 3.9, 1_000_000_000, **kw),
        order(start_id + 2, PYERITE, False, 10.0, 1_000_000_000, **kw),
        order(start_id + 3, PYERITE, True, 9.0, 1_000_000_000, **kw),
    ]


def upload_jita(client, rows):
    r = client.upload_orders(mineral_orders(9000) + rows, market="jita")
    assert r.status == 200, r.body


# ------------------------------------------------------------- happy paths
def test_single_ore_full_response(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 10.0, 10_000)])
    r = compress(server, payload({"Tritanium": 1000}, variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    # 362.52 Trit per portion -> 3 portions -> 300 units -> floor(1087.56)=1087
    assert set(d["buy_list"]) == {"Compressed Veldspar"}
    item = d["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert isinstance(item["quantity"], int)
    assert item["cost"] == approx(3000.0)
    assert item["volume"] == approx(0.3)
    assert item["category"] == "ore"
    assert set(item["purchases"]) == {JITA_NAME}
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == approx(3000.0)
    assert p["avg_price"] == approx(10.0)

    assert d["items"] == approx(3000.0)
    assert d["shipping"] == approx(0.3 * 350.0)
    assert d["collateral_tax"] == approx(0.0)
    assert d["total"] == approx(3105.0)
    assert d["raw_ship"] == approx(1000 * 0.01 * 350.0)
    assert d["material_value"] == approx(1000 * 4.0)
    assert d["excess_value"] == approx(87 * 4.0)

    y = d["yields"]["Tritanium"]
    assert y["target"] == 1000
    assert y["actual"] == 1087
    assert y["buy"] == approx(1087 * 3.9)
    assert y["sell"] == approx(1087 * 4.0)


def test_spec_worked_example_large_quantities(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 13.08, 140_000_000)])
    r = compress(server, payload({"Tritanium": 500_000_000}, variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    item = d["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 137_923_500
    assert item["volume"] == approx(137_923.5)
    assert d["shipping"] == approx(48_273_225.0)
    assert d["items"] == approx(137_923_500 * 13.08)
    assert d["total"] == approx(137_923_500 * 13.08 + 48_273_225.0)
    assert d["raw_ship"] == approx(1_750_000_000.0)
    assert d["material_value"] == approx(500_000_000 * 4.0)
    assert d["yields"]["Tritanium"]["actual"] == 500_000_272
    assert d["excess_value"] == approx(272 * 4.0)


def test_collateral_tax_applies_to_items(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 10.0, 10_000)])
    r = compress(server, payload({"Tritanium": 1000}, collateral_tax=0.01,
                                 variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    assert d["items"] == approx(3000.0)
    assert d["collateral_tax"] == approx(30.0)
    assert d["shipping"] == approx(105.0)
    assert d["total"] == approx(3135.0)


def test_respects_order_volumes_and_walks_price_levels(server):
    upload_jita(server, [
        order(1, C_VELDSPAR, False, 10.0, 200),
        order(2, C_VELDSPAR, False, 12.0, 1000),
    ])
    r = compress(server, payload({"Tritanium": 1000}, variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    item = d["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == approx(200 * 10.0 + 100 * 12.0)
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == approx(3200.0)
    assert p["avg_price"] == pytest.approx(3200.0 / 300, abs=0.01)
    assert d["items"] == approx(3200.0)


def test_multiple_hubs_case_insensitive_split_purchases(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 12.0, 1000)])
    r = server.upload_orders(
        mineral_orders(8000, AMARR_STATION, AMARR_SYSTEM)
        + [order(2, C_VELDSPAR, False, 10.0, 200, location_id=AMARR_STATION,
                 system_id=AMARR_SYSTEM)],
        market="amarr")
    assert r.status == 200, r.body
    r = compress(server, payload({"Tritanium": 1000}, hubs=["Jita", "AMARR"],
                                 variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    item = d["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert set(item["purchases"]) == {JITA_NAME, AMARR_NAME}
    a = item["purchases"][AMARR_NAME]
    j = item["purchases"][JITA_NAME]
    assert a["quantity"] == 200 and a["total"] == approx(2000.0)
    assert a["avg_price"] == approx(10.0)
    assert j["quantity"] == 100 and j["total"] == approx(1200.0)
    assert j["avg_price"] == approx(12.0)
    assert d["items"] == approx(3200.0)


def test_unselected_hub_orders_are_ignored(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 12.0, 1000)])
    r = server.upload_orders(
        [order(2, C_VELDSPAR, False, 1.0, 100_000, location_id=AMARR_STATION,
               system_id=AMARR_SYSTEM)], market="amarr")
    assert r.status == 200, r.body
    d = compress(server, payload({"Tritanium": 1000}, hubs=["jita"],
                                 variants=BASE_ONLY)).json()
    item = d["buy_list"]["Compressed Veldspar"]
    assert set(item["purchases"]) == {JITA_NAME}
    assert d["items"] == approx(3600.0)


def test_cheaper_variant_is_chosen(server):
    # Stable (+15%): 416.898 Trit/portion at 900 ISK; base: 362.52 at 1000 ISK.
    upload_jita(server, [
        order(1, C_VELDSPAR, False, 10.0, 10_000),
        order(2, C_STABLE_VELDSPAR, False, 9.0, 10_000),
    ])
    r = compress(server, payload({"Tritanium": 1000}))
    assert r.status == 200, r.body
    d = r.json()
    assert set(d["buy_list"]) == {"Compressed Stable Veldspar"}
    assert d["buy_list"]["Compressed Stable Veldspar"]["quantity"] == 300
    assert d["items"] == approx(2700.0)
    # floor(3 * 460 * 0.9063) = floor(1250.694)
    assert d["yields"]["Tritanium"]["actual"] == 1250


def test_disabled_variants_are_not_candidates(server):
    upload_jita(server, [
        order(1, C_VELDSPAR, False, 1.0, 10_000),
        order(2, C_STABLE_VELDSPAR, False, 9.0, 10_000),
    ])
    r = compress(server, payload(
        {"Tritanium": 1000},
        variants={"base": False, "plus5": False, "plus10": False, "plus15": True}))
    assert r.status == 200, r.body
    d = r.json()
    assert set(d["buy_list"]) == {"Compressed Stable Veldspar"}
    assert d["items"] == approx(2700.0)


def test_shipping_cost_drives_choice_of_compressed_ore(server):
    # Uncompressed Veldspar is cheaper per unit but 100x bulkier.
    upload_jita(server, [
        order(1, VELDSPAR, False, 9.0, 10_000),
        order(2, C_VELDSPAR, False, 10.0, 10_000),
    ])
    d = compress(server, payload({"Tritanium": 1000}, variants=BASE_ONLY)).json()
    assert set(d["buy_list"]) == {"Compressed Veldspar"}
    assert d["total"] == approx(3105.0)


def test_cheap_bulky_ore_chosen_when_shipping_is_free(server):
    upload_jita(server, [
        order(1, VELDSPAR, False, 9.0, 10_000),
        order(2, C_VELDSPAR, False, 10.0, 10_000),
    ])
    d = compress(server, payload({"Tritanium": 1000}, cost_per_m3=0.0,
                                 variants=BASE_ONLY)).json()
    assert set(d["buy_list"]) == {"Veldspar"}
    item = d["buy_list"]["Veldspar"]
    assert item["quantity"] == 300
    assert item["volume"] == approx(30.0)
    assert d["shipping"] == approx(0.0)
    assert d["total"] == approx(2700.0)


def test_multiple_targets_and_byproducts(server):
    upload_jita(server, [order(1, C_SCORDITE, False, 5.0, 100_000)])
    r = compress(server, payload({"Tritanium": 1000, "Pyerite": 500},
                                 variants=BASE_ONLY))
    assert r.status == 200, r.body
    d = r.json()
    # 135.945 Trit / 89.7237 Pye per portion -> 8 portions (Trit binding)
    item = d["buy_list"]["Compressed Scordite"]
    assert item["quantity"] == 800
    assert item["volume"] == approx(1.2)
    assert d["yields"]["Tritanium"]["actual"] == 1087
    assert d["yields"]["Pyerite"]["target"] == 500
    assert d["yields"]["Pyerite"]["actual"] == 717
    assert d["material_value"] == approx(1000 * 4.0 + 500 * 10.0)
    assert d["raw_ship"] == approx(1500 * 0.01 * 350.0)
    assert d["excess_value"] == approx(87 * 4.0 + 217 * 10.0)


def test_untargeted_byproduct_reported_with_null_target(server):
    upload_jita(server, [order(1, C_SCORDITE, False, 5.0, 100_000)])
    d = compress(server, payload({"Tritanium": 1000}, variants=BASE_ONLY)).json()
    assert d["buy_list"]["Compressed Scordite"]["quantity"] == 800
    py = d["yields"]["Pyerite"]
    assert py["target"] is None
    assert py["actual"] == 717
    assert py["sell"] == approx(717 * 10.0)
    assert py["buy"] == approx(717 * 9.0)
    assert d["excess_value"] == approx(87 * 4.0 + 717 * 10.0)
    assert d["material_value"] == approx(1000 * 4.0)


def test_gas_candidate_uses_gas_efficiency(server):
    upload_jita(server, [order(1, C_FULLERITE_C50, False, 50.0, 1000)])
    r = compress(server, payload({"Fullerite-C50": 100}, cost_per_m3=10.0))
    assert r.status == 200, r.body
    d = r.json()
    item = d["buy_list"]["Compressed Fullerite-C50"]
    # ceil(100 / 0.95) = 106 -> floor(100.7) = 100
    assert item["quantity"] == 106
    assert item["category"] == "gas"
    assert item["volume"] == approx(10.6)
    assert d["items"] == approx(5300.0)
    assert d["shipping"] == approx(106.0)
    assert d["yields"]["Fullerite-C50"]["actual"] == 100
    assert d["yields"]["Fullerite-C50"]["target"] == 100


# ------------------------------------------------------------------ errors
def test_unknown_materials_sorted(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 10.0, 10_000)])
    r = compress(server, payload({"Tritanium": 10, "Zzzfakium": 5, "Abcfake": 1}))
    assert r.status == 404, r.body
    d = r.json()
    assert d["error"] == "UNKNOWN_ITEMS"
    assert d["details"] == ["Abcfake", "Zzzfakium"]


def test_no_candidates(server):
    upload_jita(server, [])  # minerals only, no ore sell orders
    r = compress(server, payload({"Tritanium": 1000}))
    assert r.status == 404, r.body
    d = r.json()
    assert d["error"] == "NO_CANDIDATES"
    assert "details" in d


def test_no_candidates_when_only_disabled_variants_on_market(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 10.0, 10_000)])
    r = compress(server, payload(
        {"Tritanium": 1000},
        variants={"base": False, "plus5": False, "plus10": False, "plus15": True}))
    assert r.status == 404, r.body
    assert r.json()["error"] == "NO_CANDIDATES"


def test_infeasible_when_volume_insufficient(server):
    upload_jita(server, [order(1, C_VELDSPAR, False, 10.0, 200)])
    r = compress(server, payload({"Tritanium": 1000}, variants=BASE_ONLY))
    assert r.status == 400, r.body
    d = r.json()
    assert d["error"] == "INFEASIBLE"
    assert "details" in d
