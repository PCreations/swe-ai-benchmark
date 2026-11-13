"""Acceptance tests for POST /v1/compress.

SDE facts used (from ``sde/``):
  Compressed Veldspar           62516  portion 100, 0.001 m3, Tritanium 400
  Compressed Concentrated Veld. 62517  portion 100, 0.001 m3, Tritanium 420 (+5%)
  Compressed Dense Veldspar     62518  portion 100, 0.001 m3, Tritanium 440 (+10%)
  Compressed Stable Veldspar    62519  portion 100, 0.001 m3, Tritanium 460 (+15%)
  Compressed Scordite           62520  portion 100, 0.0015 m3, Tritanium 150, Pyerite 99
  Compressed Fullerite-C50      62399  portion 1, 0.1 m3, Fullerite-C50 1 (1 m3)
  Tritanium / Pyerite: 0.01 m3
"""

import json

import pytest

from conftest import (
    AMARR_STATION,
    AMARR_SYSTEM,
    JITA_STATION,
    JITA_SYSTEM,
    PYERITE,
    TRITANIUM,
    Server,
    order,
    prices_gz,
)

C_VELD, C_CONC_VELD, C_DENSE_VELD, C_STABLE_VELD = 62516, 62517, 62518, 62519
C_SCORDITE = 62520
C_FULLERITE_C50, FULLERITE_C50 = 62399, 30370

JITA_NAME = "Jita IV - Moon 4 - Caldari Navy Assembly Plant"
AMARR_NAME = "Amarr VIII (Oris) - Emperor Family Academy"

MONEY = dict(abs=0.011)

ALL_VARIANTS = {"base": True, "plus5": True, "plus10": True, "plus15": True}
EFF = {"ore": 0.9063, "gas": 0.95, "scrap": 0.55}


@pytest.fixture
def srv():
    s = Server().start()
    try:
        yield s
    finally:
        s.stop()


class _Ids:
    def __init__(self):
        self.n = 1000

    def __call__(self):
        self.n += 1
        return self.n


def jita(ids, type_id, price, volume, is_buy=False):
    return order(ids(), type_id, price, volume, is_buy, JITA_STATION, JITA_SYSTEM)


def amarr(ids, type_id, price, volume, is_buy=False):
    return order(ids(), type_id, price, volume, is_buy, AMARR_STATION, AMARR_SYSTEM)


def materials(ids, where):
    """Single-order material books so every 5% price equals the order price."""
    return [
        where(ids, TRITANIUM, 4.0, 10_000_000),
        where(ids, TRITANIUM, 3.9, 10_000_000, True),
        where(ids, PYERITE, 10.0, 10_000_000),
        where(ids, PYERITE, 9.0, 10_000_000, True),
        where(ids, FULLERITE_C50, 50.0, 10_000_000),
        where(ids, FULLERITE_C50, 45.0, 10_000_000, True),
    ]


def upload(server, market, orders):
    r = server.post_bytes(f"/v1/prices?market={market}", prices_gz(orders))
    assert r.status == 200, r.body


def compress(server, payload):
    return server.request(
        "POST",
        "/v1/compress",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        timeout=50,
    )


def req(mats, hubs=("jita",), cost_per_m3=0.0, collateral=0.0, variants=None, eff=None):
    return {
        "materials": mats,
        "hubs": list(hubs),
        "cost_per_m3": cost_per_m3,
        "collateral_tax": collateral,
        "efficiencies": eff or EFF,
        "ore_variants": variants or ALL_VARIANTS,
    }


# ------------------------------------------------------------ worked example


def test_single_ore_full_response(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1_000_000)])
    r = compress(
        srv,
        req(
            {"Tritanium": 1000},
            cost_per_m3=350.0,
            collateral=0.01,
            variants={"base": True, "plus5": False, "plus10": False, "plus15": False},
        ),
    )
    assert r.status == 200, r.body
    b = r.json()
    # 362.52 per portion -> ceil(1000/362.52) = 3 portions = 300 units
    assert set(b["buy_list"]) == {"Compressed Veldspar"}
    item = b["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == pytest.approx(3900.0, **MONEY)
    assert item["volume"] == pytest.approx(0.3, abs=1e-6)
    assert item["category"] == "ore"
    assert set(item["purchases"]) == {JITA_NAME}
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == pytest.approx(3900.0, **MONEY)
    assert p["avg_price"] == pytest.approx(13.0, **MONEY)

    assert b["items"] == pytest.approx(3900.0, **MONEY)
    assert b["shipping"] == pytest.approx(105.0, **MONEY)  # 0.3 m3 * 350
    assert b["collateral_tax"] == pytest.approx(39.0, **MONEY)
    assert b["total"] == pytest.approx(4044.0, **MONEY)
    assert b["raw_ship"] == pytest.approx(3500.0, **MONEY)  # 1000 * 0.01 * 350
    assert b["material_value"] == pytest.approx(4000.0, **MONEY)  # 1000 * 4.0
    # floor(3 * 400 * 0.9063) = 1087 -> 87 excess * 4.0
    assert b["excess_value"] == pytest.approx(348.0, **MONEY)
    y = b["yields"]["Tritanium"]
    assert y["target"] == 1000
    assert y["actual"] == 1087
    assert y["buy"] == pytest.approx(1087 * 3.9, **MONEY)
    assert y["sell"] == pytest.approx(1087 * 4.0, **MONEY)


def test_worked_example_scale(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 200_000_000)])
    r = compress(
        srv,
        req(
            {"Tritanium": 500_000_000},
            cost_per_m3=350.0,
            variants={"base": True, "plus5": False, "plus10": False, "plus15": False},
        ),
    )
    assert r.status == 200, r.body
    b = r.json()
    item = b["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 137_923_500
    assert item["volume"] == pytest.approx(137_923.5, abs=1e-3)
    assert b["shipping"] == pytest.approx(48_273_225.0, **MONEY)
    assert b["items"] == pytest.approx(137_923_500 * 13.0, **MONEY)
    assert b["raw_ship"] == pytest.approx(1_750_000_000.0, **MONEY)
    assert b["yields"]["Tritanium"]["actual"] == 500_000_272
    assert b["excess_value"] == pytest.approx(272 * 4.0, **MONEY)


# ------------------------------------------------------------ optimisation


def test_picks_cheapest_dominating_variant(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita)
        + [
            jita(ids, C_VELD, 20.0, 1_000_000),
            jita(ids, C_DENSE_VELD, 10.0, 1_000_000),
        ],
    )
    r = compress(srv, req({"Tritanium": 100_000}))
    assert r.status == 200, r.body
    b = r.json()
    # Dense: 440 * 0.9063 = 398.772 per portion -> ceil(100000/398.772) = 251
    assert set(b["buy_list"]) == {"Compressed Dense Veldspar"}
    item = b["buy_list"]["Compressed Dense Veldspar"]
    assert item["quantity"] == 25_100
    assert item["cost"] == pytest.approx(251_000.0, **MONEY)
    assert b["yields"]["Tritanium"]["actual"] == 100_091  # floor(251*398.772)
    assert b["total"] == pytest.approx(251_000.0, **MONEY)


def test_variant_flags_restrict_candidates(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita)
        + [
            jita(ids, C_VELD, 1.0, 1_000_000),
            jita(ids, C_DENSE_VELD, 1.0, 1_000_000),
            jita(ids, C_STABLE_VELD, 30.0, 1_000_000),
        ],
    )
    r = compress(
        srv,
        req(
            {"Tritanium": 1000},
            variants={"base": False, "plus5": False, "plus10": False, "plus15": True},
        ),
    )
    assert r.status == 200, r.body
    b = r.json()
    # Stable: 460 * 0.9063 = 416.898 per portion -> 3 portions
    assert set(b["buy_list"]) == {"Compressed Stable Veldspar"}
    assert b["buy_list"]["Compressed Stable Veldspar"]["quantity"] == 300
    assert b["yields"]["Tritanium"]["actual"] == 1250
    assert b["items"] == pytest.approx(9000.0, **MONEY)


def test_no_candidates_when_all_variants_disabled_for_available_ore(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1_000_000)])
    r = compress(
        srv,
        req(
            {"Tritanium": 1000},
            variants={"base": False, "plus5": True, "plus10": True, "plus15": True},
        ),
    )
    assert r.status == 404, r.body
    assert r.json()["error"] == "NO_CANDIDATES"


def test_respects_order_volume_and_fills_with_second_ore(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita)
        + [
            jita(ids, C_DENSE_VELD, 10.0, 10_000),  # only 100 portions
            jita(ids, C_VELD, 20.0, 1_000_000),
        ],
    )
    r = compress(srv, req({"Tritanium": 100_000}))
    assert r.status == 200, r.body
    b = r.json()
    assert b["buy_list"]["Compressed Dense Veldspar"]["quantity"] == 10_000
    # floor(100*398.772)=39877; remaining needs ceil(60123/362.52)=166 portions
    assert b["buy_list"]["Compressed Veldspar"]["quantity"] == 16_600
    assert b["items"] == pytest.approx(100_000.0 + 332_000.0, **MONEY)
    assert b["yields"]["Tritanium"]["actual"] >= 100_000


def test_walks_order_book_cheapest_first(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita)
        + [
            jita(ids, C_VELD, 10.0, 100),
            jita(ids, C_VELD, 12.0, 100_000),
        ],
    )
    r = compress(srv, req({"Tritanium": 1000}))
    assert r.status == 200, r.body
    item = r.json()["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == pytest.approx(100 * 10.0 + 200 * 12.0, **MONEY)
    p = item["purchases"][JITA_NAME]
    assert p["quantity"] == 300
    assert p["total"] == pytest.approx(3400.0, **MONEY)
    assert p["avg_price"] == pytest.approx(3400.0 / 300, **MONEY)


def test_multiple_hubs_case_insensitive(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 12.0, 100_000)])
    upload(srv, "amarr", materials(ids, amarr) + [amarr(ids, C_VELD, 10.0, 200)])
    r = compress(srv, req({"Tritanium": 1000}, hubs=["Jita", "AMARR"]))
    assert r.status == 200, r.body
    item = r.json()["buy_list"]["Compressed Veldspar"]
    assert item["quantity"] == 300
    assert item["cost"] == pytest.approx(200 * 10.0 + 100 * 12.0, **MONEY)
    assert set(item["purchases"]) == {JITA_NAME, AMARR_NAME}
    assert item["purchases"][AMARR_NAME]["quantity"] == 200
    assert item["purchases"][AMARR_NAME]["total"] == pytest.approx(2000.0, **MONEY)
    assert item["purchases"][AMARR_NAME]["avg_price"] == pytest.approx(10.0, **MONEY)
    assert item["purchases"][JITA_NAME]["quantity"] == 100
    assert item["purchases"][JITA_NAME]["total"] == pytest.approx(1200.0, **MONEY)


def test_unselected_hub_is_ignored(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 12.0, 100_000)])
    upload(srv, "amarr", materials(ids, amarr) + [amarr(ids, C_VELD, 1.0, 100_000)])
    r = compress(srv, req({"Tritanium": 1000}, hubs=["jita"]))
    assert r.status == 200, r.body
    item = r.json()["buy_list"]["Compressed Veldspar"]
    assert set(item["purchases"]) == {JITA_NAME}
    assert item["cost"] == pytest.approx(3600.0, **MONEY)


def _scordite_vs_veldspar(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita)
        + [
            jita(ids, C_SCORDITE, 1.0, 1_000_000),  # 100 ISK / 150 Trit, 0.15 m3
            jita(ids, C_VELD, 4.0, 1_000_000),  # 400 ISK / 400 Trit, 0.1 m3
        ],
    )


def test_without_shipping_cheapest_items_win(srv):
    _scordite_vs_veldspar(srv)
    r = compress(srv, req({"Tritanium": 1200}, eff={"ore": 1.0, "gas": 1.0}))
    assert r.status == 200, r.body
    b = r.json()
    assert set(b["buy_list"]) == {"Compressed Scordite"}
    assert b["buy_list"]["Compressed Scordite"]["quantity"] == 800
    assert b["items"] == pytest.approx(800.0, **MONEY)
    assert b["shipping"] == pytest.approx(0.0, **MONEY)
    assert b["total"] == pytest.approx(800.0, **MONEY)


def test_shipping_cost_affects_choice(srv):
    _scordite_vs_veldspar(srv)
    r = compress(
        srv,
        req({"Tritanium": 1200}, eff={"ore": 1.0, "gas": 1.0}, cost_per_m3=10_000.0),
    )
    assert r.status == 200, r.body
    b = r.json()
    # Scordite: (100 + 1500) / 150 Trit; Veldspar: (400 + 1000) / 400 Trit
    assert set(b["buy_list"]) == {"Compressed Veldspar"}
    assert b["buy_list"]["Compressed Veldspar"]["quantity"] == 300
    assert b["items"] == pytest.approx(1200.0, **MONEY)
    assert b["shipping"] == pytest.approx(3000.0, **MONEY)
    assert b["total"] == pytest.approx(4200.0, **MONEY)
    assert b["yields"]["Tritanium"]["actual"] == 1200
    assert b["excess_value"] == pytest.approx(0.0, **MONEY)


# ------------------------------------------------------------ byproducts & gas


def test_byproducts_reported_with_null_target(srv):
    ids = _Ids()
    upload(
        srv, "jita", materials(ids, jita) + [jita(ids, C_SCORDITE, 5.0, 1_000_000)]
    )
    r = compress(
        srv,
        req(
            {"Tritanium": 300},
            eff={"ore": 1.0, "gas": 1.0, "scrap": 0.5},
            cost_per_m3=1000.0,
        ),
    )
    assert r.status == 200, r.body
    b = r.json()
    item = b["buy_list"]["Compressed Scordite"]
    assert item["quantity"] == 200
    assert item["volume"] == pytest.approx(0.3, abs=1e-6)
    assert b["shipping"] == pytest.approx(300.0, **MONEY)
    assert b["yields"]["Tritanium"]["target"] == 300
    assert b["yields"]["Tritanium"]["actual"] == 300
    pye = b["yields"]["Pyerite"]
    assert pye["target"] is None
    assert pye["actual"] == 198
    assert pye["buy"] == pytest.approx(198 * 9.0, **MONEY)
    assert pye["sell"] == pytest.approx(198 * 10.0, **MONEY)
    assert b["excess_value"] == pytest.approx(198 * 10.0, **MONEY)
    assert b["material_value"] == pytest.approx(300 * 4.0, **MONEY)
    assert b["raw_ship"] == pytest.approx(300 * 0.01 * 1000.0, **MONEY)


def test_multiple_targets(srv):
    ids = _Ids()
    upload(
        srv, "jita", materials(ids, jita) + [jita(ids, C_SCORDITE, 5.0, 1_000_000)]
    )
    r = compress(
        srv,
        req({"Tritanium": 300, "Pyerite": 990}, eff={"ore": 1.0, "gas": 1.0}),
    )
    assert r.status == 200, r.body
    b = r.json()
    # Pyerite drives it: 10 portions -> 1500 Tritanium, 990 Pyerite
    assert b["buy_list"]["Compressed Scordite"]["quantity"] == 1000
    assert b["yields"]["Tritanium"] == {
        "target": 300,
        "actual": 1500,
        "buy": pytest.approx(1500 * 3.9, **MONEY),
        "sell": pytest.approx(1500 * 4.0, **MONEY),
    }
    assert b["yields"]["Pyerite"]["target"] == 990
    assert b["yields"]["Pyerite"]["actual"] == 990
    assert b["material_value"] == pytest.approx(300 * 4.0 + 990 * 10.0, **MONEY)
    assert b["excess_value"] == pytest.approx(1200 * 4.0, **MONEY)


def test_gas_candidate(srv):
    ids = _Ids()
    upload(
        srv,
        "jita",
        materials(ids, jita) + [jita(ids, C_FULLERITE_C50, 100.0, 1_000_000)],
    )
    r = compress(srv, req({"Fullerite-C50": 100}, cost_per_m3=10.0))
    assert r.status == 200, r.body
    b = r.json()
    item = b["buy_list"]["Compressed Fullerite-C50"]
    # 0.95 per unit -> ceil(100/0.95) = 106 units -> floor(100.7) = 100
    assert item["category"] == "gas"
    assert item["quantity"] == 106
    assert item["volume"] == pytest.approx(10.6, abs=1e-6)
    assert item["cost"] == pytest.approx(10_600.0, **MONEY)
    assert b["shipping"] == pytest.approx(106.0, **MONEY)
    assert b["yields"]["Fullerite-C50"]["actual"] == 100
    assert b["raw_ship"] == pytest.approx(100 * 1.0 * 10.0, **MONEY)


def test_ore_buy_orders_are_not_candidates(srv):
    ids = _Ids()
    upload(
        srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1_000_000, True)]
    )
    r = compress(srv, req({"Tritanium": 1000}))
    assert r.status == 404, r.body
    assert r.json()["error"] == "NO_CANDIDATES"


# ------------------------------------------------------------ errors


def test_unknown_materials(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1_000_000)])
    r = compress(srv, req({"Zzz Bogus": 5, "Tritanium": 10, "Aaa Bogus": 1}))
    assert r.status == 404, r.body
    body = r.json()
    assert body["error"] == "UNKNOWN_ITEMS"
    assert body["details"] == ["Aaa Bogus", "Zzz Bogus"]


def test_no_candidates_for_material(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1_000_000)])
    r = compress(srv, req({"Fullerite-C50": 10}))
    assert r.status == 404, r.body
    body = r.json()
    assert body["error"] == "NO_CANDIDATES"
    assert "details" in body


def test_infeasible_volume(srv):
    ids = _Ids()
    upload(srv, "jita", materials(ids, jita) + [jita(ids, C_VELD, 13.0, 1000)])
    r = compress(srv, req({"Tritanium": 100_000}))
    assert r.status == 400, r.body
    body = r.json()
    assert body["error"] == "INFEASIBLE"
    assert "details" in body
