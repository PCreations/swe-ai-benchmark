"""POST /v1/compress -- cost-minimizing ore/gas buy list for material targets.

Yields: floor(portions * base_yield * efficiency) per bought type.
SDE facts used here:
  Compressed Veldspar (62516)              portion 100, 0.001 m3, 400 Tritanium
  Compressed Concentrated Veldspar (62517) portion 100, 0.001 m3, 420 Tritanium (+5%)
  Compressed Scordite (62520)              portion 100, 0.0015 m3, 150 Trit + 99 Pyerite
  Compressed Fullerite-C50 (62399)         portion 1,   0.1 m3,   1 Fullerite-C50
  Tritanium / Pyerite 0.01 m3, Fullerite-C50 1.0 m3
"""

import json

import pytest

from conftest import (
    AMARR_STATION,
    AMARR_SYSTEM,
    JITA_STATION,
    JITA_SYSTEM,
    Server,
    order,
)

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMARR_NAME = "Amarr VIII (Oris) - Emperor Family Academy"

TRIT, PYE = 34, 35
FULLERITE = 30370
C_VELD, C_CONC_VELD, C_SCORD, C_FULLERITE = 62516, 62517, 62520, 62399

EFF = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}
ALL_VARIANTS = {"base": True, "plus5": True, "plus10": True, "plus15": True}
APPROX = dict(abs=0.02)


def compress(srv, materials, hubs=("jita",), cost_per_m3=0.0, collateral=0.0,
             variants=None, efficiencies=None):
    payload = {
        "materials": materials,
        "hubs": list(hubs),
        "cost_per_m3": cost_per_m3,
        "collateral_tax": collateral,
        "efficiencies": efficiencies or dict(EFF),
        "ore_variants": variants or dict(ALL_VARIANTS),
    }
    return srv.request(
        "POST",
        "/v1/compress",
        body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def _start(jita_rows, amarr_rows=None):
    srv = Server().start()
    status, body = srv.upload_prices(jita_rows, market="jita")
    assert status == 200, body
    if amarr_rows:
        status, body = srv.upload_prices(amarr_rows, market="amarr")
        assert status == 200, body
    return srv


def _material_prices(start_id):
    J, JS = JITA_STATION, JITA_SYSTEM
    return [
        order(start_id + 0, TRIT, 5.0, 10_000_000, False, J, JS),
        order(start_id + 1, TRIT, 4.0, 10_000_000, True, J, JS),
        order(start_id + 2, PYE, 10.0, 10_000_000, False, J, JS),
        order(start_id + 3, PYE, 8.0, 10_000_000, True, J, JS),
        order(start_id + 4, FULLERITE, 200.0, 10_000_000, False, J, JS),
        order(start_id + 5, FULLERITE, 150.0, 10_000_000, True, J, JS),
    ]


@pytest.fixture(scope="module")
def volume_server():
    """Compressed Veldspar with limited order depth at Jita and Amarr."""
    J, JS = JITA_STATION, JITA_SYSTEM
    A, AS = AMARR_STATION, AMARR_SYSTEM
    jita = [
        order(1, C_VELD, 10.0, 500, False, J, JS),
        order(2, C_VELD, 12.0, 100_000, False, J, JS),
        order(3, C_VELD, 8.0, 100_000, True, J, JS),
    ] + _material_prices(100)
    amarr = [order(11, C_VELD, 11.0, 300, False, A, AS)]
    srv = _start(jita, amarr)
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture(scope="module")
def variant_server():
    J, JS = JITA_STATION, JITA_SYSTEM
    rows = [
        order(1, C_VELD, 10.0, 1_000_000, False, J, JS),
        order(2, C_CONC_VELD, 9.0, 1_000_000, False, J, JS),
    ] + _material_prices(100)
    srv = _start(rows)
    try:
        yield srv
    finally:
        srv.stop()


@pytest.fixture(scope="module")
def mixed_server():
    J, JS = JITA_STATION, JITA_SYSTEM
    rows = [
        order(1, C_SCORD, 20.0, 1_000_000, False, J, JS),
        order(2, C_FULLERITE, 100.0, 1_000_000, False, J, JS),
    ] + _material_prices(100)
    srv = _start(rows)
    try:
        yield srv
    finally:
        srv.stop()


# --------------------------------------------------------------- order depth
def test_single_hub_walks_order_book(volume_server):
    # 3625 Tritanium -> ceil(3625 / 362.52) = 10 portions = 1000 units
    status, body = compress(
        volume_server, {"Tritanium": 3625}, cost_per_m3=100.0, collateral=0.01
    )
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}
    entry = body["buy_list"]["Compressed Veldspar"]
    assert entry["quantity"] == 1000
    assert entry["category"] == "ore"
    # 500 @ 10 + 500 @ 12
    assert entry["cost"] == pytest.approx(11000.0, **APPROX)
    assert entry["volume"] == pytest.approx(1.0, abs=1e-6)
    assert set(entry["purchases"]) == {JITA_NAME}
    p = entry["purchases"][JITA_NAME]
    assert p["quantity"] == 1000
    assert p["total"] == pytest.approx(11000.0, **APPROX)
    assert p["avg_price"] == pytest.approx(11.0, **APPROX)

    assert body["items"] == pytest.approx(11000.0, **APPROX)
    assert body["shipping"] == pytest.approx(100.0, **APPROX)
    assert body["collateral_tax"] == pytest.approx(110.0, **APPROX)
    assert body["total"] == pytest.approx(11210.0, **APPROX)
    assert body["raw_ship"] == pytest.approx(3625.0, **APPROX)  # 3625*0.01*100
    assert body["material_value"] == pytest.approx(18125.0, **APPROX)  # 3625*5
    assert body["excess_value"] == pytest.approx(0.0, **APPROX)

    y = body["yields"]["Tritanium"]
    assert y["target"] == 3625
    assert y["actual"] == 3625  # floor(3625.2)
    assert y["buy"] == pytest.approx(14500.0, **APPROX)
    assert y["sell"] == pytest.approx(18125.0, **APPROX)


def test_multi_hub_splits_purchases_by_station(volume_server):
    status, body = compress(volume_server, {"Tritanium": 3625}, hubs=["JITA", "Amarr"])
    assert status == 200, body
    entry = body["buy_list"]["Compressed Veldspar"]
    assert entry["quantity"] == 1000
    # 500 @ 10 (Jita) + 300 @ 11 (Amarr) + 200 @ 12 (Jita)
    assert entry["cost"] == pytest.approx(10700.0, **APPROX)
    assert set(entry["purchases"]) == {JITA_NAME, AMARR_NAME}
    jp = entry["purchases"][JITA_NAME]
    ap = entry["purchases"][AMARR_NAME]
    assert jp["quantity"] == 700
    assert jp["total"] == pytest.approx(7400.0, **APPROX)
    assert jp["avg_price"] == pytest.approx(7400.0 / 700, **APPROX)
    assert ap["quantity"] == 300
    assert ap["total"] == pytest.approx(3300.0, **APPROX)
    assert ap["avg_price"] == pytest.approx(11.0, **APPROX)
    assert body["items"] == pytest.approx(10700.0, **APPROX)
    assert body["shipping"] == pytest.approx(0.0, **APPROX)
    assert body["collateral_tax"] == pytest.approx(0.0, **APPROX)
    assert body["total"] == pytest.approx(10700.0, **APPROX)


def test_only_selected_hubs_are_used(volume_server):
    # 1087 Tritanium -> 3 portions (1087.56) = 300 units, all of Amarr's depth
    status, body = compress(volume_server, {"Tritanium": 1087}, hubs=["amarr"])
    assert status == 200, body
    entry = body["buy_list"]["Compressed Veldspar"]
    assert entry["quantity"] == 300
    assert set(entry["purchases"]) == {AMARR_NAME}
    assert entry["cost"] == pytest.approx(3300.0, **APPROX)
    assert body["yields"]["Tritanium"]["actual"] == 1087


def test_infeasible_when_volume_insufficient(volume_server):
    status, body = compress(volume_server, {"Tritanium": 3625}, hubs=["amarr"])
    assert status == 400, body
    assert body["error"] == "INFEASIBLE"
    assert "details" in body


def test_infeasible_huge_target(volume_server):
    status, body = compress(volume_server, {"Tritanium": 1_000_000_000})
    assert status == 400, body
    assert body["error"] == "INFEASIBLE"


def test_no_candidates_for_material(volume_server):
    # No ore that yields Pyerite is sold in Jita in this dataset.
    status, body = compress(volume_server, {"Pyerite": 100})
    assert status == 404, body
    assert body["error"] == "NO_CANDIDATES"
    assert "details" in body


def test_no_candidates_in_empty_hub(volume_server):
    status, body = compress(volume_server, {"Tritanium": 100}, hubs=["dodixie"])
    assert status == 404, body
    assert body["error"] == "NO_CANDIDATES"


def test_unknown_materials(volume_server):
    status, body = compress(
        volume_server,
        {"Tritanium": 10, "Zzz Not A Mineral": 5, "Aaa Not A Mineral": 5},
    )
    assert status == 404, body
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body["details"] == ["Aaa Not A Mineral", "Zzz Not A Mineral"]


# --------------------------------------------------------------- variants
def test_cheaper_variant_chosen_when_enabled(variant_server):
    # Concentrated: 420 * 0.9063 = 380.646 / portion -> 10 portions (3806) at 9
    status, body = compress(variant_server, {"Tritanium": 3625})
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Concentrated Veldspar"}
    entry = body["buy_list"]["Compressed Concentrated Veldspar"]
    assert entry["quantity"] == 1000
    assert entry["cost"] == pytest.approx(9000.0, **APPROX)
    assert body["items"] == pytest.approx(9000.0, **APPROX)
    y = body["yields"]["Tritanium"]
    assert y["target"] == 3625
    assert y["actual"] == 3806
    assert body["excess_value"] == pytest.approx(181 * 5.0, **APPROX)


def test_disabled_variant_is_excluded(variant_server):
    variants = {"base": True, "plus5": False, "plus10": True, "plus15": True}
    status, body = compress(variant_server, {"Tritanium": 3625}, variants=variants)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Veldspar"}
    entry = body["buy_list"]["Compressed Veldspar"]
    assert entry["quantity"] == 1000
    assert entry["cost"] == pytest.approx(10000.0, **APPROX)
    assert body["yields"]["Tritanium"]["actual"] == 3625


def test_base_disabled_uses_plus5_only(variant_server):
    variants = {"base": False, "plus5": True, "plus10": False, "plus15": False}
    status, body = compress(variant_server, {"Tritanium": 3000}, variants=variants)
    assert status == 200, body
    # ceil(3000 / 380.646) = 8 portions -> floor(3045.168) = 3045
    assert set(body["buy_list"]) == {"Compressed Concentrated Veldspar"}
    assert body["buy_list"]["Compressed Concentrated Veldspar"]["quantity"] == 800
    assert body["yields"]["Tritanium"]["actual"] == 3045


def test_all_variants_disabled_no_candidates(variant_server):
    variants = {"base": False, "plus5": False, "plus10": False, "plus15": False}
    status, body = compress(variant_server, {"Tritanium": 3625}, variants=variants)
    assert status == 404, body
    assert body["error"] == "NO_CANDIDATES"


# --------------------------------------------------------------- byproducts / gas
def test_byproducts_reported_and_valued(mixed_server):
    # Scordite: 99 Pyerite * 0.9063 = 89.7237 / portion -> 10 portions -> 897
    status, body = compress(mixed_server, {"Pyerite": 897}, cost_per_m3=200.0)
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Scordite"}
    entry = body["buy_list"]["Compressed Scordite"]
    assert entry["quantity"] == 1000
    assert entry["category"] == "ore"
    assert entry["cost"] == pytest.approx(20000.0, **APPROX)
    assert entry["volume"] == pytest.approx(1.5, abs=1e-6)
    assert body["shipping"] == pytest.approx(300.0, **APPROX)
    assert body["total"] == pytest.approx(20300.0, **APPROX)
    assert body["raw_ship"] == pytest.approx(897 * 0.01 * 200.0, **APPROX)
    assert body["material_value"] == pytest.approx(8970.0, **APPROX)

    pye = body["yields"]["Pyerite"]
    assert pye["target"] == 897
    assert pye["actual"] == 897
    assert pye["buy"] == pytest.approx(897 * 8.0, **APPROX)
    assert pye["sell"] == pytest.approx(897 * 10.0, **APPROX)
    trit = body["yields"]["Tritanium"]
    assert trit["target"] is None
    assert trit["actual"] == 1359  # floor(1500 * 0.9063)
    assert trit["buy"] == pytest.approx(1359 * 4.0, **APPROX)
    assert trit["sell"] == pytest.approx(1359 * 5.0, **APPROX)
    # all excess: 0 Pyerite + 1359 Tritanium at sell_5pct
    assert body["excess_value"] == pytest.approx(1359 * 5.0, **APPROX)


def test_gas_uses_gas_efficiency(mixed_server):
    # 100 units * 1 * 0.95 = 95; 99 units -> 94
    status, body = compress(
        mixed_server, {"Fullerite-C50": 95}, cost_per_m3=10.0, collateral=0.02
    )
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Fullerite-C50"}
    entry = body["buy_list"]["Compressed Fullerite-C50"]
    assert entry["quantity"] == 100
    assert entry["category"] == "gas"
    assert entry["cost"] == pytest.approx(10000.0, **APPROX)
    assert entry["volume"] == pytest.approx(10.0, abs=1e-6)
    assert body["items"] == pytest.approx(10000.0, **APPROX)
    assert body["shipping"] == pytest.approx(100.0, **APPROX)
    assert body["collateral_tax"] == pytest.approx(200.0, **APPROX)
    assert body["total"] == pytest.approx(10300.0, **APPROX)
    assert body["raw_ship"] == pytest.approx(95 * 1.0 * 10.0, **APPROX)
    assert body["material_value"] == pytest.approx(95 * 200.0, **APPROX)
    y = body["yields"]["Fullerite-C50"]
    assert y["target"] == 95
    assert y["actual"] == 95
    assert body["excess_value"] == pytest.approx(0.0, **APPROX)


def test_gas_efficiency_parameter_respected(mixed_server):
    eff = {"ore": 0.9063, "gas": 0.5, "scrap": 0.55}
    status, body = compress(mixed_server, {"Fullerite-C50": 95}, efficiencies=eff)
    assert status == 200, body
    assert body["buy_list"]["Compressed Fullerite-C50"]["quantity"] == 190
    assert body["yields"]["Fullerite-C50"]["actual"] == 95


def test_ore_and_gas_targets_together(mixed_server):
    status, body = compress(mixed_server, {"Pyerite": 897, "Fullerite-C50": 95})
    assert status == 200, body
    assert set(body["buy_list"]) == {"Compressed Scordite", "Compressed Fullerite-C50"}
    assert body["buy_list"]["Compressed Scordite"]["quantity"] == 1000
    assert body["buy_list"]["Compressed Fullerite-C50"]["quantity"] == 100
    assert body["items"] == pytest.approx(30000.0, **APPROX)
    assert body["total"] == pytest.approx(30000.0, **APPROX)
    assert body["material_value"] == pytest.approx(8970.0 + 19000.0, **APPROX)
    assert body["yields"]["Pyerite"]["target"] == 897
    assert body["yields"]["Fullerite-C50"]["target"] == 95
    assert body["yields"]["Tritanium"]["target"] is None
